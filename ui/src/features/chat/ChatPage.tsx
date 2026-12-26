import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'sonner';
import { createPortal } from 'react-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useUiStore } from '@/lib/stores/ui';
import { useHandoffStore } from '@/lib/stores/handoff';
import { translate, localizeBackendError } from '@/lib/i18n';
import { chatsApi, systemApi } from '@/lib/api';
import { pickPath } from '@/lib/api/client';
import type {
  AgentArtifactMetadata,
  ChatMessage,
  ChatToolCall,
  Conversation,
  Instance,
} from '@/lib/api/types';
import { ChatSidebarList } from '@/features/chat/ChatSidebarList';
import { ChatThread } from '@/features/chat/ChatThread';
import {
  resolveChatSettings,
  enabledToolsParam,
  applyParamChanges,
  type ResolvedChatSettings,
} from '@/features/chat/settings';
import { agentApi, followRun, type AgentRunSummary } from '@/lib/agent/client';
import {
  dispatchRunEvent,
  findResumableRun,
  runsAsAgent,
  toRunMessages,
  upsertPlanMessage,
  upsertToolResultMessage,
} from '@/features/chat/projectRun';
import {
  normalizeKnowledgeIds,
  primaryKnowledgeBaseId,
} from '@/features/chat/knowledgeSelection';
import { classifyAttachmentContent } from '@/lib/ported/attachments';
import { createRequestGate } from '@/lib/requestGate';
import { CHAT_TOOLS_NEEDING_ROOT, TOOL_RISK } from '@/lib/ported/chatTools';
import {
  normalizePermissionLevel,
  requiresApproval,
  type PermissionLevel,
} from '@/features/chat/permissions';
import { ComposerPills } from '@/components/chat/ComposerPills';
import { ChatInspector } from '@/features/chat/ChatInspector';
import { useChatStream, type StreamOutcome } from '@/features/chat/useChatStream';
import {
  agentKeys,
  chatKeys,
  useAgentCacheStatus,
  useAgentNotifications,
  useAgentRuns,
  useChatInstances,
} from '@/features/chat/queries';
import { selectChatInstance } from '@/features/chat/instanceSelection';
import { boundModelAvailable, selectAgentRunTarget } from '@/features/chat/agentRunTarget';
import { aggregateUnreadByConversation } from '@/features/chat/agentNotifications';
import { formatGibibytes } from '@/features/chat/agentCache';
import { AgentCacheBanner } from '@/components/chat/AgentCacheBanner';
import { Button } from '@/components/ui/Button';

/**
 * Safety cap for the session-allowed auto-execution loop.
 *
 * "本会话总是允许此工具" means the model may keep calling that tool without a
 * fresh answer **for this turn** — but a misbehaving model looping on a tool must
 * hit a wall, not spin forever. Eight executions per user-initiated send is
 * generous for any legitimate chain (read → grep → read) while bounded; the loop
 * simply stops offering results past the cap and the model finishes without them.
 */
const MAX_AUTO_TOOL_EXECUTIONS = 8;

/**
 * Whether a tool changes something (write or command class).
 *
 * `TOOL_RISK` is the mirror of `agent_tools.RISK_LEVELS` for the 16 builtins.
 * Dynamic names (`mcp__*`, `tool_*`) are not in the table and are treated as
 * writes: an unknown third-party tool must never be assumed read-only.
 */
function isWriteTool(name: string): boolean {
  const risk = TOOL_RISK[name];
  return risk === undefined ? true : risk !== 'normal';
}

/**
 * The chat page.
 *
 * Layout: the conversation list lives in the sidebar (mounted through the sidebar
 * portal), the transcript and composer own the main pane, and the inspector is an
 * optional right column.
 *
 * State ownership:
 * - `activeId` — which conversation. Session state, not persisted: reopening the
 *   app lands on the most recent conversation, which is what "continue where I
 *   left off" means.
 * - `messages` — the transcript of the active conversation. Held here (not in a
 *   query cache) because streaming mutates it on every frame; a cache write per
 *   token would thrash every subscriber.
 * - everything else — derived.
 */
export function ChatPage() {
  const instances = useChatInstances();
  const client = useQueryClient();
  // The reasoning panel's default open/close policy is a user setting
  // (`config.chat_reasoning`). `ChatThread` used to hard-code "auto" for every
  // row, so changing the setting had no visible effect anywhere.
  const config = useQuery({ queryKey: ['system', 'config'], queryFn: systemApi.getConfig });
  const reasoningMode =
    config.data?.chat_reasoning === 'expand' || config.data?.chat_reasoning === 'collapse'
      ? config.data.chat_reasoning
      : 'auto';
  // Display identity and background come from the same config read, so a settings
  // save repaints the transcript without a reload (the 1.0 lesson: page modules
  // read this once at init and never again).
  const identity = useMemo(
    () => ({
      userName: config.data?.chat_user_name ?? '',
      assistantName: config.data?.chat_assistant_name ?? '',
      userAvatar: config.data?.chat_user_avatar ?? '',
      assistantAvatar: config.data?.chat_assistant_avatar ?? '',
    }),
    [config.data],
  );
  const [activeId, setActiveId] = useState<string | null>(null);
  /*
    Agent-workbench server state. Notifications poll only while the page is
    visible; cache status and run history are refreshed after a run settles.
    All three queries fail softly (no toast): a transient backend restart must
    never interrupt the transcript that is already on screen.
  */
  const agentNotifications = useAgentNotifications();
  const agentCache = useAgentCacheStatus();
  const agentRuns = useAgentRuns(activeId);
  const unreadByConversation = useMemo(
    () => aggregateUnreadByConversation(agentNotifications.data),
    [agentNotifications.data],
  );
  const [clearingCache, setClearingCache] = useState(false);
  const cacheClearInFlight = useRef(false);
  const [resumableRun, setResumableRun] = useState<AgentRunSummary | null>(null);
  const [resumingRunId, setResumingRunId] = useState<string | null>(null);
  const [modelLoadNotice, setModelLoadNotice] = useState<{
    phase: 'loading';
    model: string;
  } | null>(null);
  useEffect(() => {
    setResumableRun(findResumableRun(agentRuns.data?.runs ?? []));
  }, [agentRuns.data]);
  const refreshAgentState = useCallback(
    (conversationId?: string | null) => {
      void client.invalidateQueries({ queryKey: agentKeys.notifications() });
      void client.invalidateQueries({ queryKey: agentKeys.cacheStatus() });
      if (conversationId) {
        void client.invalidateQueries({ queryKey: agentKeys.runs(conversationId) });
      }
    },
    [client],
  );
  const markNotificationsRead = useCallback(
    async (conversationId: string) => {
      try {
        await agentApi.readNotifications({ conversationId });
        await client.invalidateQueries({ queryKey: agentKeys.notifications() });
      } catch {
        // Best-effort: the next poll/refetch retries; a failed read never
        // interrupts the chat or raises an unhandled rejection.
      }
    },
    [client],
  );
  useEffect(() => {
    if (activeId) void markNotificationsRead(activeId);
  }, [activeId, markNotificationsRead]);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  /**
   * Draft text.
   *
   * With `chat_share_draft` on (default off) this single value is the composer
   * content everywhere — the behaviour before the setting existed. With it off,
   * each conversation keeps its own draft in `draftsByConversation`, and switching
   * back restores what was typed there. The map is deliberately memory-only: a
   * draft is not saved content, and persisting it would put half-written prompts
   * into the config file.
   */
  const [draft, setDraft] = useState('');
  const [draftsByConversation, setDraftsByConversation] = useState<Record<string, string>>({});
  const [loadingConversation, setLoadingConversation] = useState(false);
  const [settings, setSettings] = useState<ResolvedChatSettings>(() => resolveChatSettings(null));
  const [toolResults, setToolResults] = useState<
    Record<string, { ok: boolean; content: string; artifact?: AgentArtifactMetadata }>
  >({});
  const [toolRoot, setToolRoot] = useState<string | null>(null);
  /**
   * The id of the Agent run currently driving this conversation, if any.
   *
   * Non-null means the composer should show "stop the run" rather than "send", and
   * that a second send would queue behind a live run. Kept in state (not a ref)
   * because the UI renders from it.
   */
  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  /**
   * The detach function for the active event subscription.
   *
   * A ref, not state: it is only ever called, never rendered, and putting it in
   * state would re-render the page on every run start.
   */
  const activeRunDetach = useRef<(() => void) | null>(null);
  /**
   * The live buffer for a project run, kept **separate** from `useChatStream`'s.
   *
   * Two paths, two buffers, on purpose: the chat hook's `live` is fed by its own SSE
   * parser and reset by its own `stop()`. Sharing one would mean a project run and a
   * chat turn could overwrite each other's partial reply — and since the two can
   * never be active at once, the only effect of sharing is that bug.
   */
  const [runLive, setRunLive] = useState<{ content: string; reasoning: string }>({
    content: '',
    reasoning: '',
  });
  /** Full conversation row, needed by the inspector (params, instance, knowledge). */
  const [activeConversation, setActiveConversation] = useState<Conversation | null>(null);
  /**
   * Tools the user approved **for this conversation session** (the third
   * decision on an approval card).
   *
   * Deliberately in-memory and deliberately per conversation:
   * - Reset when `activeId` changes — a grant made in one chat must not carry
   *   into another; the workbench's `allow_session` has the same scope.
   * - Reset when the page reloads (a browser refresh is a new session). This is
   *   **not** a persistence bug: the grant says "I trust this tool *right now, in
   *   this sitting*", and persisting it would silently age a one-off decision
   *   into a standing authorization. The durable knob (per-conversation
   *   `enabled_tools`, per-call approval) lives in the tools pill and the card.
   * - Only skips the per-call approval UI; every call still goes through
   *   `chatApi.executeTool`, whose backend gate re-checks the path sandbox, so
   *   the human's grant cannot widen what the call itself may touch.
   */
  const [sessionAllowedTools, setSessionAllowedTools] = useState<ReadonlySet<string>>(new Set());
  /**
   * The consent dial, read from config and **frozen for this render pass**.
   *
   * It decides, per call, whether an approval card appears at all: `request` asks
   * for every write and command, `delegate` only about risky ones, `auto`/`full`
   * never ask (`full` additionally lifts the folder boundary, which the backend
   * enforces). Before this the chat page ignored the setting entirely, so picking
   * a level in Settings changed nothing a user could observe.
   *
   * `web_search` / `web_fetch` are exempt from the dial by `requiresApproval`:
   * the product's only outbound channel keeps per-call consent at every level.
   */
  const permissionLevel = normalizePermissionLevel(config.data?.agent_tool_permission);
  useEffect(() => {
    // New conversation ⇒ new session. Also covers the branch path, which swaps
    // `activeId` and must not inherit the old chat's grants.
    setSessionAllowedTools(new Set());
  }, [activeId]);
  /**
   * Messages typed while a reply was streaming, in order.
   *
   * `chat_queue_mode = queue` promises "send after this turn", so the queue has to
   * be drained somewhere the page controls — the effect below — rather than by the
   * composer, which does not know when `run()` settles. Each entry keeps its own
   * attachments: a queued message with an image is not the same message once the
   * image is dropped.
   */
  const [queued, setQueued] = useState<
    Array<{ text: string; attachments: Parameters<typeof run>[0]['attachments'] }>
  >([]);
  const inspectorOpen = useUiStore((state) => state.inspectorOpen);
  const setInspectorOpen = useUiStore((state) => state.setInspectorOpen);
  const inspectorWidth = useUiStore((state) => state.inspectorWidth);
  const navigate = useUiStore((state) => state.navigate);
  const composerRef = useRef<{ focus: () => void; clear: () => void; insertText: (text: string) => void } | null>(null);
  const { streaming, live, elapsed, run, stop, executeTool } = useChatStream();

  /*
    `send` is declared far below (it closes over `activeInstance`, the settings and
    the streaming hook), so a callback created here cannot capture it directly.
    2026-12-07：语音（听写/朗读/连续对话）随多引擎一起移除，这个 ref 仍被
    Agent 运行的发送路径复用（`startProjectRun` 之后的自动发送）。
  */
  const sendDictatedTurnRef = useRef<(text: string) => Promise<void>>(async () => {});
  /**
   * Re-attach to a live run after a reload.
   *
   * A ref because the implementation (which needs `subscribeToRun`) is declared below
   * `loadConversation`, and the load path that calls it is declared above. A reload
   * happens after the first render, so the ref is always assigned by the time anything
   * calls it — same reasoning as the send ref above.
   */
  const attachRunRef = useRef<(conversationId: string) => Promise<void>>(async () => {});

  // `instances.data` is undefined while the first request is in flight; `?? []`
  // created a new array on every render and made `activeInstance` recompute.
  const instanceList = useMemo(() => instances.data ?? [], [instances.data]);
  /**
   * The instance this page is talking to.
   *
   * **A freshly launched instance wins** (2026-11-29). `ParamsPage.launch()` and
   * the model library's "launch now" hand over the created instance (id, model
   * path, address) before navigating here, so the conversation binds to the model
   * the user just started instead of to "the first running instance", which is
   * arbitrary when several are up.
   *
   * The launch response is read straight from the store during this render and
   * consumed by the effect below, so there is no frame where the page resolves to
   * a stale conversation binding or `instanceList[0]`. **Never call
   * `takeChatInstance()` during render**: StrictMode runs the render twice and the
   * first pass would clear the slot the second pass needs.
   */
  const handedOffInstance = useHandoffStore((state) => state.chatInstance);
  const takeChatInstance = useHandoffStore((state) => state.takeChatInstance);
  const [consumedLaunch, setConsumedLaunch] = useState<Instance | null>(null);
  const launchTarget = handedOffInstance ?? consumedLaunch;
  useEffect(() => {
    if (!handedOffInstance) return;
    setConsumedLaunch(handedOffInstance);
    takeChatInstance();
  }, [handedOffInstance, takeChatInstance]);
  /**
   * A launch stops outranking the conversation once the user makes an explicit
   * choice (selecting a conversation or saving an instance in the inspector).
   * Without this, the page would stay pinned to the launched instance forever and
   * the inspector's instance picker would look broken.
   */
  const clearLaunchTarget = useCallback(() => setConsumedLaunch(null), []);

  const activeInstance = useMemo(
    () =>
      selectChatInstance({
        instances: instanceList,
        launched: launchTarget,
        conversationInstanceId: settings.instanceId,
      }),
    [instanceList, launchTarget, settings.instanceId],
  );
  /**
   * Whether the composer may send without a running local instance.
   *
   * Only a project (Agent) conversation with an explicit model binding may:
   * its run carries `model`/`model_key` and the backend acquires the instance
   * through residency. A plain chat still needs a live instance, and a brand-new
   * empty chat keeps the original first-run state.
   */
  const hasBoundModel = boundModelAvailable({ model: settings.model });
  const agentModelReady =
    Boolean(activeId) && hasBoundModel && runsAsAgent({ projectId: settings.projectId, toolRoot });
  const agentRunTarget = agentModelReady
    ? selectAgentRunTarget({
        binding: { model: settings.model, modelKey: settings.modelKey },
        activeInstance,
      })
    : null;
  /** True when this Agent run will be served through residency (no matching instance). */
  const agentUsesResidency = agentModelReady && !agentRunTarget?.instanceId;
  const composerModelReady = Boolean(activeInstance) || agentModelReady;

  /**
   * The registered engine this conversation talks to, if any (2026-12-06).
   *
   * Empty means "use the spawned instance above", which is the pre-existing
   * behaviour. When set, chat turns go to
   * `POST /api/engines/{id}/chat/completions` instead of
   * `POST /api/instances/{id}/chat/completions` — same SSE contract, different
   * process owner. Without this a registered vLLM/SGLang server could be probed
   * and "tested" from Settings but never selected as a conversation's model, which
   * is what made the old "external engine" wording untrue in practice.
   *
   * 2026-12-07：多引擎通道移除。会话不再有 `engine_id` 绑定，模型来源只有
   * 本机正在运行的 llama-server 实例（`activeInstance`）。
   */

  /**
   * Publish "is a conversation open" for `wallpaper_scope`.
   *
   * The wallpaper layer is `body::before`, painted by `App.tsx`, and the scope has
   * to be decided there — but only this page knows whether the new-chat home or an
   * open conversation is on screen. Writing it here keeps one source of truth and
   * lets the effect re-run on the transition (the user's report was that all three
   * scope values looked identical).
   */
  const setChatInConversation = useUiStore((state) => state.setChatInConversation);
  useEffect(() => {
    setChatInConversation(Boolean(activeId));
  }, [activeId, setChatInConversation]);

  /**
   * 联网搜索可用性来自**后端**（Task 1.1），前端不再看「端点是否非空」。
   *
   * `web_search_available` 已包含全局开关与服务商前置条件（searxng/custom 需
   * 端点、tavily 需 key、wikipedia 免端点），判定与后端 `gate_reason()` 同源。
   * 不可用时把后端原因作为图标提示。
   */
  const webSearchAvailable = config.data?.web_search_available === true;
  const webSearchUnavailableReason = config.data?.web_search_unavailable_reason ?? null;

  /**
   * Guards "last response wins" for the conversation detail load.
   *
   * Without it, clicking conversation A and then B while A's request is still in
   * flight could display A's messages under B's title (audit M20). The gate lives in
   * a ref because it must survive re-renders; the ticket is checked **after** the
   * await, which is the only place the race is observable.
   */
  const loadGate = useRef(createRequestGate());

  // Load a conversation's transcript.
  const loadConversation = useCallback(async (id: string) => {
    const ticket = loadGate.current.begin();
    setLoadingConversation(true);
    try {
      const detail = await chatsApi.detail(id);
      if (!loadGate.current.isCurrent(ticket)) return;
      setMessages(detail.messages ?? []);
      setSettings(resolveChatSettings(detail));
      setActiveConversation(detail);
      setToolRoot(detail.tool_root ?? null);
      setToolResults({});
      /*
        Read the conversation's latest persisted plan **after** the transcript, and
        append it as the same stable `agent-plan-${run_id}` row live plan events
        upsert. The plan is supplementary: a failed read must never hide the
        conversation, so the error is swallowed and the transcript stays usable.
      */
      try {
        const latest = await agentApi.latestPlan(id);
        if (!loadGate.current.isCurrent(ticket)) return;
        if (latest.plan) {
          const plan = latest.plan;
          setMessages((current) =>
            upsertPlanMessage(
              current,
              {
                runId: plan.run_id,
                goal: plan.goal,
                steps: plan.steps,
                status: plan.status,
                done: plan.done,
                total: plan.total,
                updatedAt: plan.updated_at,
              },
              id,
            ),
          );
        }
      } catch {
        // Plan is supplementary; the transcript is still complete without it.
      }
      if (!loadGate.current.isCurrent(ticket)) return;
      /*
        **Re-attach to a run that is still going** (2026-12-06).

        The loop runs in a backend worker thread, so a page reload does not stop it —
        it keeps spending the model's time and the run's 900 s budget. Before this,
        `activeRunId` lived only in React state, so a refresh lost every trace of a
        live run: the UI showed nothing running and offered no way to stop it.

        Attaching is a **subscribe with a cursor**, not a restart: `attachExistingRun`
        passes the live summary's `last_seq`, so the stream only delivers events the
        page has not already loaded from the persisted transcript/plan.

        Declared far below (it needs the subscriber), so it is reached through a ref —
        the same pattern as `sendDictatedTurnRef`. A reload happens after the first
        render, never during it, so the ref is always assigned by then.
      */
      void attachRunRef.current(id);
    } catch (error) {
      // A superseded request must not toast about a conversation the user already
      // navigated away from, nor blank the transcript the newer one just loaded.
      if (!loadGate.current.isCurrent(ticket)) return;
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
      setMessages([]);
    } finally {
      // Same rule for the spinner: the older request finishing must not clear the
      // "loading" state the newer one is still holding.
      if (loadGate.current.isCurrent(ticket)) setLoadingConversation(false);
    }
  }, []);

  useEffect(() => {
    if (activeId) void loadConversation(activeId);
    else {
      // Nothing selected: invalidate any in-flight detail load so it cannot write
      // into the page the user just emptied.
      loadGate.current.cancel();
      setMessages([]);
    }
  }, [activeId, loadConversation]);

  /**
   * Save the outgoing conversation's draft and restore the incoming one, but only
   * when `chat_share_draft` is off. With sharing on, the draft simply survives the
   * switch, which is the pre-existing behaviour.
   */
  const shareDraft = config.data?.chat_share_draft === true;
  const previousConversation = useRef<string | null>(null);
  useEffect(() => {
    if (shareDraft) return;
    const from = previousConversation.current;
    if (from && from !== activeId) {
      setDraftsByConversation((current) => ({ ...current, [from]: draft }));
    }
    previousConversation.current = activeId;
    // Restoring reads the map directly rather than through a dependency: making
    // `draftsByConversation` a dependency would re-run this effect every time the
    // map is written and immediately overwrite the draft it just saved.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeId, shareDraft]);

  useEffect(() => {
    if (shareDraft || !activeId) return;
    setDraft(draftsByConversation[activeId] ?? '');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeId, shareDraft]);

  // Expose the sidebar list through a portal target inside the sidebar.
  const [sidebarHost, setSidebarHost] = useState<HTMLElement | null>(null);
  useEffect(() => {
    setSidebarHost(document.getElementById('sidebar-list-slot'));
  }, []);

  /**
   * The sidebar's first row is a **new-conversation action**, not a destination.
   *
   * It writes a request into the handoff slot instead of assuming the page can be
   * remounted: `navigate('chat')` while already on chat is a no-op, so a route
   * write alone would leave the current conversation open and the click would look
   * dead. Consuming it here (once) is what makes the plus work from anywhere.
   */
  const newChatRequested = useHandoffStore((state) => state.newChat);
  const takeNewChat = useHandoffStore((state) => state.takeNewChat);
  useEffect(() => {
    if (!newChatRequested) return;
    takeNewChat();
    setActiveId(null);
    setMessages([]);
    setToolResults({});
    setDraft('');
    composerRef.current?.focus();
  }, [newChatRequested, takeNewChat]);

  const createConversation = useCallback(
    /**
     * Create a conversation, optionally **inside a project**.
     *
     * `projectId` is not a label: the backend resolves that project's
     * `working_folder` and stores it as this chat's `tool_root`, so "created in
     * the project" is what makes the file tools available. Creating a chat
     * elsewhere and dragging it in used to grant nothing, which is why the Agent
     * capability was unreachable from the product.
     */
    async (projectId?: string | null): Promise<Conversation | null> => {
      try {
        const conversation = await chatsApi.create({
          title: '',
          instance_id: activeInstance?.id ?? null,
          model: activeInstance?.model_path ?? null,
          model_key: activeInstance?.model_key ?? null,
          ...(projectId ? { project_id: projectId } : {}),
        });
        // The sidebar reads its own query; without this the brand-new conversation
        // exists on the server and the sidebar still says "No conversations yet"
        // until a navigation happens to refetch. `useCreateConversation` already
        // does this — this path creates directly, so it has to do the same. The
        // key carries the limit, so invalidate by the shared prefix.
        void client.invalidateQueries({ queryKey: ['chats', 'list'] });
        setActiveId(conversation.id);
        setMessages([]);
        setSettings(resolveChatSettings(conversation));
        // The created chat may carry an inherited root; keeping the previous
        // conversation's would make `tool_root` disagree with what the backend
        // just stored for this one.
        setToolRoot(conversation.tool_root ?? null);
        setActiveConversation(conversation);
        composerRef.current?.focus();
        return conversation;
      } catch (error) {
        toast.error(localizeBackendError(error instanceof Error ? error.message : error));
        return null;
      }
    },
    [activeInstance, client],
  );

  /**
   * Whether the third decision ("always allow this session") may be **offered**
   * for a tool name.
   *
   * Conservative by construction, because the UI must never promise more than it
   * can verify:
   * - Builtin tools only — `TOOL_RISK` is exactly the 16-entry builtin catalogue,
   *   so an unknown name fails this check by falling out of it.
   * - `mcp__*` names are **never** eligible. The server's
   *   `disabled_auto_approve_tools` is the forced-approval list that must
   *   override any session grant, and the catalog deliberately does not carry it
   *   (it lives on the server record, reachable only through the edit prefill) —
   *   there is no way to positively clear an MCP tool here, so MCP calls keep
   *   per-call approval unconditionally.
   * - `tool_*` pack tools are equally not positively identifiable → excluded.
   * - `web_search` / `web_fetch` are the app's only network egress; their consent
   *   contract is **per call**, and a standing grant would contradict it.
   */
  const canSessionAllowTool = useCallback((name: string) => {
    if (!name) return false;
    if (name === 'web_search' || name === 'web_fetch') return false;
    // The read-only sub-agent still spends a nested model loop on the user's
    // behalf; it is high-risk and must be answered per call, never session-wide.
    if (name === 'sub_agent') return false;
    return Object.hasOwn(TOOL_RISK, name);
  }, []);

  /**
   * Execute one call and persist its result as a `role: "tool"` message.
   *
   * Shared by every path that runs a chat tool — the manual approval card, the
   * session-allow grant, and the auto-run continuation — so "executed" and
   * "persisted" can never drift apart again. Returns the **transcript to keep
   * using**, built from the caller's base rather than from React state: the
   * auto-run loop chains calls within one turn, and reading `messages` between
   * two executions would see the closure's stale snapshot.
   */
  const executeAndPersistToolCall = useCallback(
    async (
      conversationId: string,
      base: ChatMessage[],
      call: ChatToolCall,
      options: { permissionLevel?: PermissionLevel } = {},
    ): Promise<ChatMessage[]> => {
      // The conversation's MCP binding travels with the call: `mcp__*` execution
      // enforces the triple gate against it, and absent/empty keeps the legacy
      // semantics for builtin tools.
      const mcpBinding = Array.isArray(settings.params.enabled_mcp_servers)
        ? (settings.params.enabled_mcp_servers as string[]).filter(
            (item) => typeof item === 'string',
          )
        : null;
      const result = await executeTool(call, toolRoot ?? '', {
        enabledMcpServers: mcpBinding,
        permissionLevel: options.permissionLevel ?? permissionLevel,
      });
      if (call.id) setToolResults((current) => ({ ...current, [call.id]: result }));
      let next = base;
      try {
        const saved = await chatsApi.appendMessage(conversationId, {
          role: 'tool',
          content: result.content,
          tool_call_id: call.id,
          /*
            **Persist the outcome, not just the text.** A `role: 'tool'` row used to
            carry only `content`, so after a reload `ChatThread` had no way to tell a
            successful read from a refusal and defaulted every persisted row to
            `ok: true`. Measured 2026-12-09 in the user's own screenshots: a denied
            call came back with a green `ok` pill *beside* its "该调用被拒绝" line.
            `stats` is already a passthrough column on the append route
            (`backend/api/chats.py`), so the flag rides there — no schema change.
          */
          stats: { ok: result.ok },
        });
        next = [...base, saved];
        setMessages((current) => [...current, saved]);
      } catch (error) {
        // A persistence failure is not an execution failure: the tool did run, and
        // telling the user it failed would make them approve it again.
        toast.error(
          translate('chat.toolSaveFailed') +
            ': ' +
            localizeBackendError(error instanceof Error ? error.message : error),
        );
      }
      return next;
    },
    [executeTool, settings.params.enabled_mcp_servers, toolRoot, permissionLevel],
  );

  /**
   * Send the transcript to the model.
   *
   * Shared by "send" and by "continue after a tool result". The transcript is
   * passed in rather than read from state so a caller that just appended a tool
   * message can send the exact list it wrote, without waiting a render.
   *
   * **Attachments are read from the transcript, not from a parameter.** The
   * previous version passed `attachments: []` and said in a comment that "the
   * pictures already live in the user message". They did live in the *database*,
   * but this mapper only copied `content` — so no image ever reached
   * `buildMessagePayloadContent`, and vision chat was dead end to end while the
   * backend accepted content blocks all along. Deriving them here means a
   * reloaded conversation and a fresh send take exactly the same path.
   */
  const streamTurn = useCallback(
    async (
      conversationId: string,
      transcript: ChatMessage[],
      /**
       * Remaining budget for session-allowed auto-executions on THIS turn chain.
       * The first call gets the full cap; the recursive continuation inherits
       * whatever is left, so the cap counts executions, not rounds.
       */
      autoBudget: number = MAX_AUTO_TOOL_EXECUTIONS,
    ): Promise<StreamOutcome> => {
      // `stats.tool_calls` is what makes a tool result pairable: llama-server's
      // template matches `role: "tool"` rows to the call id from the assistant
      // message that requested them. Dropping it (2.0 did until this fix) sends a
      // result with no originating call, and the model sees an unexplained blob of
      // file content instead of a completed call.
      const history = transcript.map((message) => {
        const calls = Array.isArray(message.stats?.tool_calls)
          ? (message.stats.tool_calls as ChatToolCall[])
          : [];
        return {
          role: message.role,
          content: message.content,
          ...(message.reasoning ? { reasoning: message.reasoning } : {}),
          ...(message.tool_call_id ? { tool_call_id: message.tool_call_id } : {}),
          ...(calls.length ? { tool_calls: calls } : {}),
        };
      });

      /*
        The **last user turn** carries its own attachments. Earlier turns keep
        their text only: re-sending every historical image would double the vision
        payload on each round trip, and the model already answered from them.
        `kind` is derived from content, because the backend stores no kind column
        (a client-declared kind can lie) — see `ChatAttachment` in `types.ts`.
      */
      const lastUser = [...transcript].reverse().find((message) => message.role === 'user');
      const attachments = (lastUser?.attachments ?? []).map((attachment) => ({
        name: attachment.name,
        content: attachment.content,
        kind: classifyAttachmentContent(attachment.content),
      }));

      const outcome = await run({
        conversationId,
        instanceId: activeInstance?.id ?? '',
        messages: history,
        attachments,
        params: settings.params,
        systemPrompt: settings.systemPrompt,
        knowledgeBaseIds: settings.knowledgeBaseIds,
        toolRoot,
        declaredTools: activeInstance?.declared_tools ?? [],
        supportsVision: Boolean(activeInstance?.supports_vision),
        thinking: settings.thinking,
        locale: useUiStore.getState().locale,
        // Write/command tools follow the authorized folder, not a mode switch
        // (2026-11-28): a chat inside a project carries the project's folder, a
        // plain chat carries none.
        // The conversation's own tool allow-list: null = every gated tool, [] = none.
        enabledTools: enabledToolsParam(settings.params),
        webSearchEnabled:
          Boolean(config.data?.web_search_enabled) && settings.params.web_search === true,
        webSearchAvailable,
        memory: settings.params.memory === true,
        memoryScope:
          typeof settings.params.memory_scope === 'string'
            ? settings.params.memory_scope
            : undefined,
        skillId:
          typeof settings.params.skill_id === 'string' ? settings.params.skill_id : null,
      });

      if (outcome.error) toast.error(localizeBackendError(outcome.error));
      if (outcome.droppedTurns > 0) {
        toast.warning(translate('chat.droppedTurns', { count: outcome.droppedTurns }));
      }
      if (outcome.contextNotes.length > 0) {
        // Trimming is the floor, not a silent failure: say *why* the earlier
        // turns are gone (today: no compression model is configured).
        const reason = outcome.contextNotes
          .map((note) =>
            note === 'no-compression-model'
              ? translate('chat.contextNoCompressModel')
              : note,
          )
          .join('; ');
        toast.warning(translate('chat.contextDegraded', { reason }));
      }
      if (outcome.thinkingExhausted) {
        toast.warning(translate('chat.thinkingExhaustedShort'));
      }

      // Persist whatever was produced, even a partial answer after Stop.
      if (outcome.content || outcome.reasoning || outcome.toolCalls.length) {
        let assistant: ChatMessage | null = null;
        try {
          assistant = await chatsApi.appendMessage(conversationId, {
            role: 'assistant',
            content: outcome.content,
            reasoning: outcome.reasoning,
            stats: outcome.stats,
          });
          setMessages((current) => [...current, assistant as ChatMessage]);
        } catch (error) {
          toast.error(localizeBackendError(error instanceof Error ? error.message : error));
        }

        /*
          Session-allowed tools run **without another human answer** — that is
          what the grant promised. The call still goes through the same executor
          and the result is persisted as a `role: "tool"` row, exactly like a
          hand-approved one; then the turn continues, because the model asked for
          that result in order to keep going. Skipped when the user pressed Stop
          (an intervention beats a grant) or the stream errored (the calls may be
          partial). The budget caps the loop so a looping model terminates.
        */
        if (assistant && !outcome.stopped && !outcome.error && autoBudget > 0) {
          let extended = transcript;
          let budget = autoBudget;
          for (const call of outcome.toolCalls) {
            if (budget <= 0) break;
            const name = call.function?.name ?? '';
            if (!name) continue;
            /*
              Two reasons a call may run without another answer:
              - the user granted this tool for the session, or
              - the **configured level** does not require approval for it (and it
                is not one of the always-ask network tools).
              Both go through the same executor and persist the same `tool` row;
              the only difference is what the human was shown beforehand, and the
              transcript still renders the card with its result.

              **`risk` is the conservative answer, not a literal `'write'`.**
              This loop runs before any server preview exists, so the real
              classification (`agent_preview.describe`) is not in hand. Passing
              `'write'` made `delegate` treat every command as routine: measured
              2026-12-08, `run_command(["python","x.py"])` is `high` on the
              backend and `delegate` asks for it, while this loop computed "no
              approval" and executed it. `'high'` makes the unknown fail closed —
              at `delegate` it asks, which is what a call whose risk nobody has
              classified must do.
            */
            const granted =
              sessionAllowedTools.has(name) && canSessionAllowTool(name);
            const autoByLevel = !requiresApproval(permissionLevel, {
              isWrite: isWriteTool(name),
              risk: 'high',
              tool: name,
            });
            if (!granted && !autoByLevel) continue;
            budget -= 1;
            extended = await executeAndPersistToolCall(conversationId, extended, call, {
              permissionLevel,
            });
          }
          if (extended !== transcript) {
            return streamTurnRef.current(conversationId, extended, budget);
          }
        }
      }
      return outcome;
    },
    [
      activeInstance,
      run,
      settings,
      toolRoot,
      sessionAllowedTools,
      executeAndPersistToolCall,
      canSessionAllowTool,
      webSearchAvailable,
      // The global switch lives on the same config query as availability; without
      // this the callback keeps the flag from the render that created it, so a
      // toggle in Settings would not reach the next message.
      config.data?.web_search_enabled,
      permissionLevel,
    ],
  );

  /*
    **The Agent-workbench driver for a project conversation** (2026-12-06).

    Starts a server-side run and relays its events into the same page state the
    chat path uses, so the transcript, tool cards and approval cards render from one
    model of the world rather than two.

    What the page does NOT do here: execute tools. The run's worker thread does
    that; this only forwards the two human decisions (approve / cancel). That split
    is what makes the run survive a tab reload — the loop keeps going and the page
    re-attaches with a cursor.

    The system prompt travels separately because the loop re-attaches it per turn;
    passing it inside `messages` would duplicate it on every round.
  */
  /*
    **One event subscriber, two entry points** (2026-12-06).

    Extracted because a run can now be reached two ways: started from this page, or
    found again after a reload (`attachExistingRun`). Both need the identical mapping
    from loop events into page state — two copies would drift, and the symptom would
    be a reloaded page that renders approvals but not text (or the reverse).

    The buffers live in this closure, not in state: deltas arrive in bursts, and a
    `setState` per fragment would re-render the transcript hundreds of times a second.
    `setRunLive` is called once per fragment only because the render is cheap here;
    the accumulated text is what the bubble shows.
  */
  const subscribeToRun = useCallback(
    (runId: string, conversationId: string, after = 0) => {
      let buffer = '';
      let reasoningBuffer = '';
      const pendingApprovals = new Map<string, { tool: string; summary: string }>();

      const detach = followRun(
        runId,
        {
        onEvent: (event) =>
          dispatchRunEvent(event as unknown as Record<string, unknown> & { type: string }, {
            onDelta: (kind, text) => {
              if (kind === 'reasoning') reasoningBuffer += text;
              else buffer += text;
              setRunLive({ content: buffer, reasoning: reasoningBuffer });
            },
            onAssistant: (content, reasoning, toolCalls) => {
              buffer = content;
              reasoningBuffer = reasoning;
              /*
                **Append the finished turn to the transcript here.** The loop persists
                it (`persist=True` on the route), so this must not POST it again — but
                it MUST land in `messages`. Before 2026-12-06 this only wrote
                `runLive`, and `onEnd` then cleared that buffer: the reply appeared
                for as long as the run was live and vanished the moment it finished.
                Switching conversations looked like it "brought the reply back"
                because `loadConversation` re-read the persisted row — the data was
                always there, only the render path lost it.

                The local id is optimistic and stable for this render; a reload
                replaces it with the store's row via `loadConversation`.

                A turn that only requested tools has empty `content` but non-empty
                `toolCalls`. It must still land in the transcript: its
                `stats.tool_calls` is what pairs the live tool-result rows with the
                cards, and what `toRunMessages` sends as history to the next run.
              */
              if (content.trim().length > 0 || toolCalls.length > 0) {
                setMessages((current) => [
                  ...current,
                  {
                    id: `agent-reply-${Date.now()}-${current.length}`,
                    conversation_id: conversationId,
                    role: 'assistant',
                    content,
                    reasoning: reasoning || '',
                    tool_call_id: null,
                    stats: toolCalls.length > 0 ? { tool_calls: toolCalls } : {},
                    created_at: Date.now(),
                  } as ChatMessage,
                ]);
              }
              setRunLive({ content: '', reasoning: '' });
            },
            onApprovalRequested: (request) => {
              pendingApprovals.set(request.approvalId, {
                tool: request.tool,
                summary: request.summary,
              });
              /*
                **The approval row must be a tool-call row, not a plain tool result.**

                It used to be `role: 'tool'` with the request JSON in `content`.
                `MessageRow` routes every `role: 'tool'` message to
                `ToolResultBlock` — a read-only `<details>` — while the
                Allow/Deny buttons live in `ToolCallBlock`, which renders only
                when `stats.tool_calls` is non-empty. The row had no `stats`, so
                no button was ever drawn, `approveToolCall`/`denyToolCall` were
                unreachable, and `pendingApprovals` was written and never read.

                Net effect (measured by tracing, 2026-12-08): every project-mode
                write or command parked for the backend's 600 s timeout and was
                then auto-denied, with a raw JSON blob on screen.

                So the request is published as a **tool call** whose `arguments`
                carry the `awaitingApproval` marker `parseProjectApproval` already
                looks for. That makes the existing card, the three decisions and
                the existing resolve path all work without a second UI.
              */
              setMessages((current) => [
                ...current,
                {
                  id: `agent-approval-${request.approvalId}`,
                  conversation_id: conversationId,
                  role: 'assistant',
                  content: '',
                  reasoning: '',
                  tool_call_id: null,
                  stats: {
                    // UI-only approval preview: toRunMessages skips this row so the
                    // next run never replays the synthetic approval call as a real
                    // tool call. The persisted assistant row carries the real calls.
                    approvalPreview: true,
                    tool_calls: [
                      {
                        id: `agent-approval-${request.approvalId}`,
                        type: 'function',
                        function: {
                          name: request.tool,
                          arguments: JSON.stringify({
                            awaitingApproval: true,
                            approvalId: request.approvalId,
                            summary: request.summary,
                            arguments: request.arguments,
                            risk: request.risk,
                          }),
                        },
                      },
                    ],
                  },
                  created_at: Date.now(),
                  attachments: [],
                } as ChatMessage,
              ]);
            },
            onPlanProposed: (plan) => {
              /*
                Render the plan as its own transcript row, keyed by the run id so a
                later `plan_updated` (or a reload of the latest plan) replaces this
                row instead of adding a second card.

                `role: 'assistant'` with a structured block would need a new message
                kind the store does not have; a `tool` row is the closest existing
                shape and renders through the same card path. The JSON in `content`
                is rebuilt from the persisted latest plan on reload, with the same
                stable id and fields as this live row. The step list is what the
                user actually approves, so it is stored as data rather than prose.
              */
              setMessages((current) =>
                upsertPlanMessage(
                  current,
                  {
                    runId,
                    goal: plan.goal,
                    steps: plan.steps,
                    status: plan.status,
                    done: plan.done,
                    total: plan.total,
                    updatedAt: Date.now(),
                  },
                  conversationId,
                ),
              );
            },
            onPlanUpdated: (plan) => {
              // Same run id ⇒ same row: progress replaces the proposed plan in
              // place, keeping the transcript's user/assistant/tool order intact.
              setMessages((current) =>
                upsertPlanMessage(
                  current,
                  {
                    runId,
                    goal: plan.goal,
                    steps: plan.steps,
                    status: plan.status,
                    done: plan.done,
                    total: plan.total,
                    updatedAt: Date.now(),
                  },
                  conversationId,
                ),
              );
            },
            onToolResult: (result) => {
              /*
                Append/update the paired tool row for this call. A live run used to
                have no `role: 'tool'` row at all — the old code only searched for an
                existing row whose content mentioned the call id — so the result was
                invisible until a reload and absent from the next run's messages.
                The row uses the same `tool_call_id` + `stats.ok` shape the database
                reload produces, so the live card and the reloaded card match.
              */
              setMessages((current) =>
                upsertToolResultMessage(current, conversationId, {
                  callId: result.callId,
                  tool: result.tool,
                  ok: result.ok,
                  output: result.output,
                  artifact: result.artifact,
                }),
              );
            },
            onToolDenied: (result) => {
              // A denial is a failed, paired result too (the backend persists the
              // same row); without it the card would never get its outcome live.
              setMessages((current) =>
                upsertToolResultMessage(current, conversationId, {
                  callId: result.callId,
                  tool: result.tool,
                  ok: false,
                  output: translate('chat.piBlocked'),
                }),
              );
            },
            onGap: () => {
              // Events were trimmed before our cursor. Tell the user the transcript
              // may be missing incremental output, but keep handling the retained
              // approvals and plan updates that follow this frame.
              toast.error(translate('chat.agentEventsGap'));
            },
            onModelLoading: (info) =>
              setModelLoadNotice({ phase: 'loading', model: info.model }),
            onModelLoaded: () => {
              setModelLoadNotice(null);
              // Residency just created or reused an instance; refresh the list
              // so the page can see it without a reload.
              void client.invalidateQueries({ queryKey: chatKeys.instances() });
            },
            onError: (message) => toast.error(localizeBackendError(message)),
            /*
              A retry is a status, not an error: the loop is waiting out a backoff
              before trying again, and staying silent would look like a hang. The
              toast is `info` rather than `error` because the attempt may succeed.
            */
            onRetry: (info) =>
              toast.info(
                translate('chat.agentRetrying', {
                  attempt: info.attempt,
                  seconds: info.delaySeconds,
                }),
              ),
            onEnd: () => {
              setActiveRunId(null);
              setRunLive({ content: '', reasoning: '' });
              setModelLoadNotice(null);
              refreshAgentState(conversationId);
            },
          }),
        onEnd: () => {
          setActiveRunId(null);
          setRunLive({ content: '', reasoning: '' });
          setModelLoadNotice(null);
          refreshAgentState(conversationId);
        },
        onTransportError: (message) => {
          setActiveRunId(null);
          setRunLive({ content: '', reasoning: '' });
          setModelLoadNotice(null);
          refreshAgentState(conversationId);
          toast.error(localizeBackendError(message));
        },
        },
        { after },
      );

      activeRunDetach.current = detach;
      return detach;
    },
    [client, refreshAgentState],
  );

  /*
    **Re-attach to a run this page did not start.**

    `subscribeToRun` is cursor-based, so the same call serves "I just started this" and
    "I reloaded while it was running". After a reload the transcript and latest plan
    already came from the database, so the stream attaches at the summary's
    `last_seq`: replaying from 0 would duplicate every rendered turn and, once the
    server has trimmed its 400-event log, produce a spurious gap notice.

    Only the newest live run is attached and the previous subscription is detached
    first — one conversation has at most one run (`_running_for_conversation`), so a
    second subscription would render the same deltas twice.
  */
  const attachExistingRun = useCallback(
    async (conversationId: string): Promise<void> => {
      if (activeRunId) return; // already attached
      try {
        const { runs } = await agentApi.list({ conversationId, activeOnly: true });
        const live = runs.find((run) => run.status === 'running');
        if (!live) return;
        activeRunDetach.current?.();
        setActiveRunId(live.id);
        setRunLive({ content: '', reasoning: '' });
        subscribeToRun(live.id, conversationId, live.last_seq);
      } catch {
        // Re-attaching is a convenience: a failure here must not turn "open a
        // conversation" into an error toast. The run is still visible in history.
      }
    },
    [activeRunId, subscribeToRun],
  );
  attachRunRef.current = attachExistingRun;

  const startProjectRun = useCallback(
    async (conversationId: string, history: ChatMessage[]): Promise<void> => {
      /*
        The run targets the conversation's explicit model binding when present.
        A matching running instance is named only when it really is that model;
        otherwise `instance_id` is omitted and the backend residency worker loads
        the bound model on demand. Without a binding the legacy instance-only
        shape is kept.
      */
      if (!toolRoot) {
        toast.error(translate('chat.newChatNeedsInstance'));
        return;
      }
      const target = selectAgentRunTarget({
        binding: { model: settings.model, modelKey: settings.modelKey },
        activeInstance,
      });
      if (!target) {
        toast.error(translate('chat.agentNeedsModel'));
        return;
      }

      let runId: string;
      try {
        const started = await agentApi.start({
          conversationId,
          ...(target.instanceId ? { instanceId: target.instanceId } : {}),
          ...(target.model ? { model: target.model } : {}),
          ...(target.modelKey ? { modelKey: target.modelKey } : {}),
          root: toolRoot,
          messages: toRunMessages(history),
          params: settings.params,
          // The conversation's own prompt; the loop merges it with the global /
          // skill / memory / knowledge sources on the server.
          systemPrompt: settings.systemPrompt,
          mcpServerIds: Array.isArray(settings.params.enabled_mcp_servers)
            ? (settings.params.enabled_mcp_servers as string[]).filter(
                (item) => typeof item === 'string',
              )
            : undefined,
          permissionLevel,
          /*
            The same context sources the chat path sends (`streamTurn` above). The
            server resolves knowledge/memory/skill/thinking injection and the
            authoritative tool allow-list from these fields plus the conversation
            record; the client never builds `allowed_tools` itself.
          */
          knowledgeBaseIds: settings.knowledgeBaseIds,
          memory: settings.params.memory === true,
          memoryScope:
            typeof settings.params.memory_scope === 'string'
              ? settings.params.memory_scope
              : undefined,
          skillId:
            typeof settings.params.skill_id === 'string' ? settings.params.skill_id : null,
          thinking: settings.thinking,
        });
        runId = started.run_id;
      } catch (error) {
        toast.error(localizeBackendError(error instanceof Error ? error.message : error));
        return;
      }

      setActiveRunId(runId);
      setResumableRun(null);
      void client.invalidateQueries({ queryKey: agentKeys.runs(conversationId) });

      /*
        The streamed text accumulates locally and is flushed as one bubble. The
        loop also emits a complete `assistant_message`; when it arrives it replaces
        the buffer, so a lost delta (transport hiccup) cannot leave the page showing
        less than the run actually produced.
      */
      subscribeToRun(runId, conversationId);
    },
    [
      activeInstance,
      client,
      settings.model,
      settings.modelKey,
      toolRoot,
      settings.knowledgeBaseIds,
      settings.params,
      settings.systemPrompt,
      settings.thinking,
      permissionLevel,
      // The subscriber owns the event mapping; without it in the list this callback
      // keeps a stale one and a second run in the same page session would render
      // through the first render's closures.
      subscribeToRun,
    ],
  );

  /** Manually clear the artifact cache after the user confirmed the dialog. */
  const clearAgentCache = useCallback(async (): Promise<boolean> => {
    if (clearingCache || cacheClearInFlight.current) return false;
    cacheClearInFlight.current = true;
    setClearingCache(true);
    try {
      const result = await agentApi.clearCache();
      toast.success(
        translate('chat.agentCacheCleared', {
          count: result.deleted,
          freed: formatGibibytes(result.freed_bytes),
        }),
      );
      await client.invalidateQueries({ queryKey: agentKeys.cacheStatus() });
      return true;
    } catch (error) {
      toast.error(
        `${translate('chat.agentCacheClearFailed')}: ${localizeBackendError(
          error instanceof Error ? error.message : error,
        )}`,
      );
      return false;
    } finally {
      cacheClearInFlight.current = false;
      setClearingCache(false);
    }
  }, [clearingCache, client]);

  /**
   * Resume the latest failed run as a new run and attach through the same
   * cursor-based subscription every other run uses. No local run id is invented
   * on failure; the banner simply stays available for a retry.
   */
  const resumeRun = useCallback(async () => {
    if (!resumableRun || resumingRunId !== null || activeRunId !== null) return;
    const run = resumableRun;
    setResumingRunId(run.id);
    try {
      const resumed = await agentApi.resume(run.id);
      setResumableRun(null);
      setModelLoadNotice(null);
      setActiveRunId(resumed.run_id);
      setRunLive({ content: '', reasoning: '' });
      subscribeToRun(resumed.run_id, run.conversation_id);
      void client.invalidateQueries({ queryKey: agentKeys.runs(run.conversation_id) });
      void client.invalidateQueries({ queryKey: agentKeys.notifications() });
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
      void client.invalidateQueries({ queryKey: agentKeys.runs(run.conversation_id) });
    } finally {
      setResumingRunId(null);
    }
  }, [activeRunId, client, resumableRun, resumingRunId, subscribeToRun]);

  /*
    Self-reference for the auto-run continuation. `streamTurn` is a `useCallback`
    and cannot close over itself; the ref is refreshed after every render, and
    every continuation call happens after at least one `await`, so it always
    reads the identity of the render that owns the current settings.
  */
  const streamTurnRef = useRef(streamTurn);
  useEffect(() => {
    streamTurnRef.current = streamTurn;
  }, [streamTurn]);

  const send = useCallback(
    /**
     * Send one turn.
     *
     * `explicitText` exists for the **queue drain**, and its absence was a silent
     * data-loss bug (found by audit, 2026-11-29): `send` is a closure over the
     * `draft` of the render that created it, so the drain's
     * `setDraft(next.text); await send(...)` re-read the *previous* value — the one
     * the last turn had already cleared to `''`. The queued message went out with
     * its attachments only, an empty `role: "user"` row was persisted, and nothing
     * reported an error.
     *
     * A caller that already holds the text passes it here instead of relying on
     * state that has not rendered yet.
     */
    async (
      attachments: Parameters<typeof run>[0]['attachments'],
      explicitText?: string,
    ) => {
      // Plain chats still need a running local instance. A project (Agent)
      // conversation may instead rely on its explicit model binding, which the
      // backend acquires through residency; only "no binding at all" is an error.
      if (!activeInstance) {
        const agentContext =
          Boolean(activeId) && runsAsAgent({ projectId: settings.projectId, toolRoot });
        if (!agentContext || !agentModelReady) {
          toast.error(
            translate(agentContext ? 'chat.agentNeedsModel' : 'chat.newChatNeedsInstance'),
          );
          return;
        }
      }

      let conversationId = activeId;
      if (!conversationId) {
        const created = await createConversation();
        if (!created) return;
        conversationId = created.id;
      }

      const text = (explicitText ?? draft).trim();
      setDraft('');

      // Persist the user turn first so a crash mid-stream keeps the question.
      let userMessage: ChatMessage;
      try {
        userMessage = await chatsApi.appendMessage(conversationId, {
          role: 'user',
          content: text,
          ...(attachments.length
            ? {
                attachments: attachments.map((attachment) => ({
                  name: attachment.name,
                  content: attachment.content,
                })),
              }
            : {}),
        });
      } catch (error) {
        toast.error(localizeBackendError(error instanceof Error ? error.message : error));
        setDraft(text);
        return;
      }
      setMessages((current) => [...current, userMessage]);

      /*
        **Project conversations run on the Agent loop** (2026-12-06).

        This is the product's mode switch, not an optimisation: a conversation
        inside a project with a working folder is the "Agent workbench" half —
        24 turns, plans, approval cards, turns persisted by the loop. An ungrouped
        conversation stays a chatbox: one streamed reply, no run budget.

        `runsAsAgent` owns the predicate (`ui/src/features/chat/projectRun.ts`) so
        this call site cannot disagree with any future one.

        **Attachments are refused here rather than silently dropped.** The run route
        takes text-only messages (`api/agent.py` rejects non-string content), so a
        project chat with an image would reach the model without it — the model
        would answer about a picture it never saw. Saying so is the lesser defect.
      */
      if (runsAsAgent({ projectId: settings.projectId, toolRoot })) {
        if (attachments.length > 0) {
          toast.error(translate('chat.agentAttachmentsUnsupported'));
          return;
        }
        return startProjectRun(conversationId, [...messages, userMessage]);
      }

      // Attachments travel with this turn only: they are already inside the user
      // message the model receives, so the stream request carries none of its own.
      return streamTurn(conversationId, [...messages, userMessage]);
    },
    [
      activeId,
      activeInstance,
      agentModelReady,
      createConversation,
      draft,
      messages,
      streamTurn,
      settings.projectId,
      toolRoot,
      startProjectRun,
    ],
  );

  /*
    Hand `send` to the dictation callback declared above.

    `send` takes `(attachments, explicitText)`; a dictation result has no
    attachments, and passing the text explicitly is required — the closure would
    otherwise read the pre-render `draft`, which is empty in continuous mode.
  */
  sendDictatedTurnRef.current = async (text: string) => {
    await send([], text);
  };

  /**
   * Drain the queue once the current turn settles.
   *
   * Deliberately one message per pass: `send` appends to `messages`, so draining
   * two in the same tick would build the second one's history from a stale
   * transcript and lose the first answer. The `streaming` guard also covers the
   * self-triggered re-run — `send` sets `streaming` synchronously, so the effect
   * that fires after it will see `true` and stop.
   */
  useEffect(() => {
    if (streaming || queued.length === 0) return;
    const [next, ...rest] = queued;
    setQueued(rest);
    if (!next) return;
    void (async () => {
      // Pass the text explicitly: `setDraft` has not rendered yet, so `send` would
      // otherwise read the stale closure value (see its `explicitText` note).
      await send(next.attachments, next.text);
      if (rest.length) {
        toast.info(translate('chat.queuedToast', { count: rest.length }));
      }
    })();
    // `send` is intentionally not a dependency: it changes identity on every
    // draft/keystroke, and re-running this effect on that would dequeue early.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [streaming, queued]);

  /**
   * Run one tool call after the user pressed "Allow" in the transcript.
   *
   * Separate from `send` because the flow happens on a human timescale: the user
   * may read the arguments, switch conversations, and come back. The result is
   * persisted as a `role: "tool"` message so it survives a reload and stays
   * pairable with its call id.
   *
   * **This is the only path that executes a chat tool.** 2.0 ran every requested
   * call inline right after the reply, which made the approval bar decoration: a
   * model could read any file in the authorized folder without a human seeing the
   * call. Audit finding H5, 2026-11-23.
   *
   * The root gate is **per tool class**, not blanket: only the path tools need
   * the authorized folder (the executor's own pre-flight refuses them without
   * one). Web, memory, thinking and MCP calls are scoped by their own gates —
   * refusing them here would make an MCP call unapprovable in a conversation
   * that never authorized a folder.
   */
  /*
    Turn a run approval card back into the decision the worker thread is waiting for.

    The card's content is the JSON `startProjectRun` wrote (`{awaitingApproval,
    approvalId, …}`), so the page can tell a run approval from an ordinary tool call
    without a second store. Returns null for anything that is not a project approval,
    which is how the chat path stays unchanged.
  */
  const parseProjectApproval = useCallback(
    (call: ChatToolCall): { approvalId: string } | null => {
      const raw = call.function?.arguments;
      if (typeof raw !== 'string' || !raw.includes('awaitingApproval')) return null;
      try {
        const parsed = JSON.parse(raw) as { awaitingApproval?: boolean; approvalId?: string };
        if (parsed.awaitingApproval && typeof parsed.approvalId === 'string') {
          return { approvalId: parsed.approvalId };
        }
      } catch {
        return null;
      }
      return null;
    },
    [],
  );

  const resolveProjectApproval = useCallback(
    async (approvalId: string, decision: 'allow_once' | 'allow_session' | 'deny') => {
      if (!activeRunId) return;
      try {
        await agentApi.approve(activeRunId, approvalId, decision);
      } catch (error) {
        toast.error(localizeBackendError(error instanceof Error ? error.message : error));
      }
    },
    [activeRunId],
  );

  const approveToolCall = useCallback(
    async (call: ChatToolCall) => {
      /*
        **A project run's approval is answered on the run, not executed here**
        (2026-12-06).

        The run's approval card carries the `approval_id` inside its tool-call
        `arguments` (see `onApprovalRequested`), and the decision must travel to the
        worker thread that is parked waiting for it. Executing the tool in the page
        would run it twice — once here, once when the loop resumes.
      */
      const projectApproval = parseProjectApproval(call);
      if (projectApproval) {
        await resolveProjectApproval(projectApproval.approvalId, 'allow_once');
        return;
      }
      if (!activeId) return;
      if (CHAT_TOOLS_NEEDING_ROOT.has(call.function?.name ?? '') && !toolRoot) {
        toast.error(translate('chat.toolNoRoot'));
        return;
      }
      const nextMessages = await executeAndPersistToolCall(activeId, messages, call);
      // Keep the answer going: the model asked for this result in order to
      // continue, and making the user press send again reads as "approve did
      // nothing".
      await streamTurn(activeId, nextMessages);
    },
    [
      activeId,
      executeAndPersistToolCall,
      messages,
      streamTurn,
      toolRoot,
      // Both are needed: the first classifies the card, the second sends the
      // decision. Leaving either out keeps the callback from the render that
      // created it, so an approval after a run restart would target the old run id.
      parseProjectApproval,
      resolveProjectApproval,
    ],
  );

  /**
   * The third decision: "always allow this tool for this session".
   *
   * Grants the **tool** (by name) for the rest of this in-memory session —
   * subsequent calls skip the approval card and auto-execute inside
   * `streamTurn` — and then runs this call now, exactly like "Allow": the user
   * who pressed it asked for the call to proceed, not merely to be remembered.
   */
  const allowToolForSession = useCallback(
    async (call: ChatToolCall) => {
      const name = call.function?.name ?? '';
      if (!name || !canSessionAllowTool(name)) return;
      setSessionAllowedTools((current) => {
        const next = new Set(current);
        next.add(name);
        return next;
      });
      await approveToolCall(call);
    },
    [approveToolCall, canSessionAllowTool],
  );

  /**
   * Write capability-param changes from the composer pills.
   *
   * The single write path the pills use, and the one the inspector's Save also
   * lands on (PATCH `/api/chats/{id}` with `params`). The optimistic local write
   * comes first so the pill reflects the intent immediately; the request then
   * carries the **full merged record** — params are stored wholesale, so a
   * partial body would silently wipe `thinking` / the system prompt / sampling
   * (the exact keys this record also holds). A refused write rolls back by
   * re-reading the server's row, because a pill showing a state the backend
   * rejected is a lie the user will act on.
   */
  const patchConversationParams = useCallback(
    async (changes: Record<string, unknown>, explicitId?: string) => {
      const targetId = explicitId ?? activeId;
      if (!targetId) {
        toast.error(translate('chat.toolNeedConversation'));
        return;
      }
      setSettings((current) => ({ ...current, params: applyParamChanges(current.params, changes) }));
      setActiveConversation((current) =>
        current ? { ...current, params: applyParamChanges(current.params, changes) } : current,
      );
      const merged = applyParamChanges(settings.params, changes);
      if (settings.systemPrompt.trim()) merged.system = settings.systemPrompt;
      merged.thinking = settings.thinking;
      try {
        await chatsApi.update(targetId, { params: merged });
      } catch (error) {
        toast.error(localizeBackendError(error instanceof Error ? error.message : error));
        void loadConversation(targetId);
      }
    },
    [activeId, settings, loadConversation],
  );

  /**
   * Bind (or clear) the conversation's knowledge bases — **the single writer**.
   *
   * The composer pill and the inspector both land here, which is why
   * `knowledge_base_ids` and the mirrored `knowledge_base_id` cannot diverge: one
   * call patches three places from one normalised array — the local settings state
   * (what the next request sends), the active conversation row (what the
   * inspector's draft re-seeds from), and the server column, once, with the array.
   *
   * Normalising here rather than in each surface means the optimistic local state
   * is exactly what the backend will store. A refused PATCH rolls back by
   * re-reading the server's row: a pill showing a binding the backend rejected is a
   * lie the user will act on.
   */
  const setKnowledgeBases = useCallback(
    async (ids: string[], explicitId?: string) => {
      const targetId = explicitId ?? activeId;
      if (!targetId) {
        toast.error(translate('chat.toolNeedConversation'));
        return;
      }
      const next = normalizeKnowledgeIds(ids);
      const primary = primaryKnowledgeBaseId(next);
      setSettings((current) => ({ ...current, knowledgeBaseIds: next }));
      setActiveConversation((current) =>
        current
          ? { ...current, knowledge_base_ids: next, knowledge_base_id: primary }
          : current,
      );
      try {
        // The array is authoritative; the backend writes the mirrored scalar from
        // `ids[0]` itself. Sending both would put a second opinion about the
        // primary on the wire, which is the one thing the server cannot arbitrate.
        await chatsApi.update(targetId, { knowledge_base_ids: next });
      } catch (error) {
        toast.error(localizeBackendError(error instanceof Error ? error.message : error));
        void loadConversation(targetId);
      }
    },
    [activeId, loadConversation],
  );

  /** A denial is persisted too, so the model can choose another approach. */
  const denyToolCall = useCallback(
    async (call: ChatToolCall) => {
      // A project run's denial is a decision on the run, same as approval: the
      // worker thread is parked and must be told, or the run waits forever.
      const projectApproval = parseProjectApproval(call);
      if (projectApproval) {
        await resolveProjectApproval(projectApproval.approvalId, 'deny');
        return;
      }
      if (!activeId || !call.id) return;
      const content = translate('chat.toolDeniedResult');
      setToolResults((current) => ({ ...current, [call.id]: { ok: false, content } }));
      let nextMessages = messages;
      try {
        const saved = await chatsApi.appendMessage(activeId, {
          role: 'tool',
          content,
          tool_call_id: call.id,
          // A denial is a failed call, and the persisted row has to say so or a
          // reload paints it green. See the note on the execution path above.
          stats: { ok: false },
        });
        nextMessages = [...messages, saved];
        setMessages(nextMessages);
      } catch (error) {
        toast.error(localizeBackendError(error instanceof Error ? error.message : error));
      }
      await streamTurn(activeId, nextMessages);
    },
    [activeId, messages, streamTurn, parseProjectApproval, resolveProjectApproval],
  );

  const abort = useCallback(() => stop(), [stop]);

  /*
    The composer's pill row. Built here because every prop is page state: the
    params record, the knowledge binding, the tool root and the two global gates.
    Rendering it as a slot keeps the composer a pure text surface and keeps one
    writer per piece of state — the same `patchConversationParams` /
    `setKnowledgeBases` the inspector flows through, so a pill and the inspector
    can never disagree (AGENTS §2.27).
  */
  /*
    **The pill row must work before the first message** (2026-11-29).

    Every pill writes into the conversation's own record, so with no conversation
    the row used to be `pointer-events-none` — and a brand-new chat has no
    conversation until the first send. The result was that four of the composer's
    five controls (permission, tools, web search, knowledge) could not be clicked
    at all in the state a user starts in; only the attachment button, which lives
    outside the row, worked.

    The fix materialises the conversation on first use instead of refusing the
    action: a pill click creates the empty conversation (the same call the send
    path makes) and then applies the change to it. "Configure this chat" is not a
    write that needs content, and refusing it until the user typed something made
    the whole panel look dead.
  */
  const ensureConversation = useCallback(async (): Promise<string | null> => {
    if (activeId) return activeId;
    const created = await createConversation();
    return created?.id ?? null;
  }, [activeId, createConversation]);

  /**
   * Authorize (or revoke) the folder the filesystem tools resolve against.
   *
   * Persisted on the conversation rather than held in a component: the authorization
   * is a property of "what this chat may touch", and losing it on a page switch
   * would silently disable the tools mid-conversation. The dialog is the Tauri
   * directory picker; in browser dev mode it falls back to a typed path, which is
   * what makes this testable without a packaged build.
   *
   * **Declared before `composerPills`** because that JSX tree uses both callbacks;
   * they used to sit further down the component, which is a temporal-dead-zone error
   * the moment the control moves into the composer.
   */
  const chooseToolRoot = useCallback(async () => {
    /*
      **Pick the folder first, create the conversation if needed.**
      The picker now lives in the composer's tools popover, which is reachable from
      a brand-new chat. The old order (refuse without a conversation, then open the
      picker) made the control look broken in exactly the state where a user is most
      likely to press it. Cancelling the dialog must not create an empty
      conversation, so the conversation is created only after a path comes back.
    */
    const path = await pickPath('dir', {
      current: toolRoot ?? undefined,
      prompt: translate('chat.toolRootTitle'),
    });
    if (!path) return;
    try {
      const id = await ensureConversation();
      if (!id) return;
      const updated = await chatsApi.update(id, { tool_root: path });
      if (id === activeId) setToolRoot(updated.tool_root ?? path);
      toast.success(translate('chat.toolRootSet'));
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    }
  }, [activeId, ensureConversation, toolRoot]);

  const clearToolRoot = useCallback(async () => {
    if (!activeId) return;
    try {
      await chatsApi.update(activeId, { tool_root: '' });
      setToolRoot(null);
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    }
  }, [activeId]);

  const composerPills = (
    <ComposerPills
      disabled={!composerModelReady}
      params={settings.params}
      knowledgeBaseIds={settings.knowledgeBaseIds}
      onPatchParams={async (changes) => {
        const id = await ensureConversation();
        if (!id) return;
        // `patchConversationParams` reads `activeId` from this render's closure;
        // right after creation it is still null, so the patch is applied through
        // the same writer with the fresh id instead of being dropped.
        await patchConversationParams(changes, id);
      }}
      onSetKnowledgeBases={async (ids) => {
        const id = await ensureConversation();
        if (!id) return;
        await setKnowledgeBases(ids, id);
      }}
      toolRoot={toolRoot}
      onChooseToolRoot={chooseToolRoot}
      onClearToolRoot={clearToolRoot}
      webSearchAvailable={webSearchAvailable}
      webSearchUnavailableReason={webSearchUnavailableReason}
      permissionLevel={permissionLevel}
      onSetPermissionLevel={(level: PermissionLevel) => {
        // Written through the ordinary config PUT, optimistically: the pill has to
        // reflect the choice immediately, and `useChatStream` reads the same query
        // cache on the next turn. A failure re-reads the server's value.
        void systemApi
          .updateConfig({ agent_tool_permission: level })
          .then(() => client.invalidateQueries({ queryKey: ['system', 'config'] }))
          .catch((error: unknown) =>
            toast.error(localizeBackendError(error instanceof Error ? error.message : error)),
          );
      }}
    />
  );

  /**
   * Edit a user turn, drop everything after it, and regenerate from there.
   *
   * `truncate_after: true` is deliberate: keeping the later assistant reply would
   * leave a transcript that answers a question nobody asked. The backend flag
   * exists so an assistant-only fix can skip the truncation, but the *user* edit
   * path in this UI always regenerates — that is what editing a prompt means.
   *
   * The edit is persisted **before** the stream starts, so a failed generation
   * leaves the corrected question in place instead of silently reverting the fix.
   */
  const editMessage = useCallback(
    async (message: ChatMessage, content: string) => {
      if (!activeId) return;
      try {
        await chatsApi.updateMessage(activeId, message.id, {
          content,
          truncate_after: true,
          // The stored reasoning belonged to the old prompt; keeping it would
          // contradict the new one (the backend documents this exact case).
          reasoning: '',
        });
        const detail = await chatsApi.detail(activeId);
        const transcript = detail.messages ?? [];
        setMessages(transcript);
        await streamTurn(activeId, transcript);
      } catch (error) {
        toast.error(localizeBackendError(error instanceof Error ? error.message : error));
      }
    },
    [activeId, streamTurn],
  );

  /**
   * Regenerate the last assistant reply.
   *
   * Editing a message and regenerating are the same operation from two directions:
   * drop the assistant turn, then re-run the transcript that precedes it. Doing
   * it as "delete + insert" instead would leave an empty row if the model failed,
   * whereas this leaves the previous answer in the database until a new one lands.
   */
  const regenerate = useCallback(async () => {
    if (!activeId) return;
    try {
      const detail = await chatsApi.detail(activeId);
      const transcript = detail.messages ?? [];
      let lastUser = -1;
      for (let index = transcript.length - 1; index >= 0; index -= 1) {
        if (transcript[index]?.role === 'user') {
          lastUser = index;
          break;
        }
      }
      if (lastUser < 0) {
        toast.error(translate('chat.noInstance'));
        return;
      }
      // Re-send up to and including the last user turn; everything after it is the
      // answer being replaced.
      const prefix = transcript.slice(0, lastUser + 1);
      await streamTurn(activeId, prefix);
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    }
  }, [activeId, streamTurn]);

  return (
    <div
      /*
        **The rounded material lives on the shell's content pane** (2026-12-05).

        `AppShell` now paints the chat area as a rounded, inset `.material-pane`
        card, which is the macOS arc the user asked for where the transcript meets
        the sidebar. This surface therefore paints **no ground of its own**: a
        second `--chat-well` fill here would stack another translucent layer over
        the picture and turn the frosted pane into a heavier veil.

        The picture still runs continuously: the pane is translucent, not opaque,
        so the wallpaper is visible through the chat area — what
        `wallpaper_visibility` / `wallpaper_conversation_visibility` control.
      */
      data-testid="chat-surface"
      className="flex min-h-0 flex-1 overflow-hidden bg-transparent"
    >
      {/*
        The chat page's subject is the conversation, so a visible "Chat" heading would be
        chrome above a reading surface. It still needs a rank-1 heading for the document
        outline (WAI structure guidance; axe's `page-has-heading-one`), so it is here and
        visually hidden rather than omitted.
      */}
      <h1 className="sr-only">{translate('nav.chat')}</h1>
      <div className="flex min-w-0 flex-1 flex-col">
        {/*
          **There is no second transcript** (pi removed 2026-12-08).

          `PiSessionPanel` used to render above the native transcript whenever
          `pi_enabled` was on, which put a second, external-process conversation
          *above* the app's own one — two Agent runtimes in one pane with different
          failure modes and no way to tell which one answered.

          The integration is now gone end to end: the panel stopped being mounted on
          2026-12-07, and the backend service, protocol module, ten `/api/agent/pi/*`
          routes, nine config keys, the shutdown hook and the `pi_*` config type
          followed on 2026-12-08. The native loop covers what pi was kept for: plans,
          per-call approval, streaming deltas and persisted history.

          AGENTS §4 records the removal so it is not re-proposed. A future external
          agent binary starts from that section, not from this comment.
        */}
        <AgentCacheBanner
          status={agentCache.data}
          clearing={clearingCache}
          onClear={clearAgentCache}
        />
        {resumableRun && !activeRunId ? (
          <div
            data-testid="agent-resume-banner"
            role="region"
            aria-label={translate('chat.agentResumeButton')}
            className="flex flex-wrap items-center gap-2 border-b border-[var(--border)] bg-[var(--surface-sunken)] px-3 py-2"
          >
            <div className="min-w-[14rem] flex-1">
              <p className="text-[length:var(--text-xs)] font-medium text-[var(--text)]">
                {translate('chat.agentResumeTitle')}
              </p>
              <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                {translate('chat.agentResumeHint')}
              </p>
            </div>
            <Button
              variant="primary"
              size="sm"
              data-testid="agent-resume-button"
              loading={resumingRunId === resumableRun.id}
              disabled={resumingRunId !== null}
              onClick={() => void resumeRun()}
            >
              {resumingRunId === resumableRun.id
                ? translate('chat.agentResuming')
                : translate('chat.agentResumeButton')}
            </Button>
          </div>
        ) : null}
        {modelLoadNotice ? (
          <div
            data-testid="agent-model-loading"
            role="status"
            aria-live="polite"
            className="border-b border-[var(--border)] bg-[var(--surface-sunken)] px-3 py-1.5 text-[length:var(--text-2xs)] text-[var(--text-secondary)]"
          >
            {translate('chat.agentModelLoading')}
          </div>
        ) : null}
        {agentUsesResidency ? (
          <div
            data-testid="agent-model-binding-note"
            role="status"
            className="border-b border-[var(--border)] bg-[var(--accent-subtle)] px-3 py-1.5 text-[length:var(--text-2xs)] text-[var(--accent-text)]"
          >
            {translate('chat.modelBindingResidencyHint')}
          </div>
        ) : null}
        <ChatThread
          messages={messages}
          /*
            One live slot for whichever path is active. A project run and a chat turn
            can never run at once (the composer is disabled while a run is live), so
            the page shows the buffer that belongs to the active one — the run's wins
            because a stale chat buffer can still hold the previous turn's text.
          */
          live={
            activeRunId
              ? {
                  ...live,
                  content: runLive.content,
                  reasoning: runLive.reasoning,
                  toolCalls: [],
                }
              : live
          }
          streaming={streaming || activeRunId !== null}
          loading={loadingConversation}
          instance={activeInstance}
          modelReady={composerModelReady}
          boundModelLabel={agentModelReady ? settings.model : null}
          reasoningMode={reasoningMode}
          sendKey={config.data?.chat_send_key === 'ctrl-enter' ? 'ctrl-enter' : 'enter'}
          showStats={config.data?.chat_show_stats !== 'never'}
          showTimestamps={config.data?.chat_show_timestamps === true}
          showReplyTime={config.data?.chat_show_reply_time === true}
          showModelName={config.data?.chat_show_model_name === true}
          autoScroll={config.data?.chat_auto_scroll === 'manual' ? 'manual' : 'auto'}
          composerPosition={config.data?.chat_composer_position === 'top' ? 'top' : 'bottom'}
          pasteThreshold={Number(config.data?.chat_paste_threshold ?? 4000)}
          /*
            `chat_tool_display` was editable in Settings and accepted by
            `ChatThread`, but this call site never passed it — so the prop always
            took its `collapse` default and the setting had no effect at all. A
            switch that writes to `config.json` and changes nothing is worse than a
            missing switch: the user concludes the app ignored them.
          */
          toolDisplay={
            config.data?.chat_tool_display === 'expand' ||
            config.data?.chat_tool_display === 'streaming'
              ? config.data.chat_tool_display
              : 'collapse'
          }
          /* `chat_stats_mode`: `live` ticks during generation, `done` after. */
          statsMode={config.data?.chat_stats_mode === 'live' ? 'live' : 'done'}
          liveElapsed={elapsed}
          threadWidth={
            config.data?.chat_width === 'narrow' ||
            config.data?.chat_width === 'wide' ||
            config.data?.chat_width === 'full'
              ? config.data.chat_width
              : 'default'
          }
          toolRoot={toolRoot}
          /*
            The tool folder bar must know whether Agent 模式 is on: its single most
            important job is to say "Agent 模式 is checked but no folder is selected,
            so **no tools at all are declared**" — the exact trap reported on
            2026-11-27 (the checkbox was on, the folder empty, and nothing hinted
            that the two are connected).
          */
          toolResults={toolResults}
          identity={identity}
          draft={draft}
          onDraftChange={setDraft}
          onSend={async (attachments) => {
            /*
              Sending while a reply streams. `chat_queue_mode` decides:
              - `steer`  — abort now, then send; the partial answer is still
                           persisted by `streamTurn` (it saves whatever was
                           produced), so nothing is lost.
              - `queue`  — hold it and send once this turn settles. Two queued
                           messages are concatenated in order; the composer stops
                           accepting a third only because the list is capped at 8.

              Before this, `onSend` was reachable only when not streaming, and
              the button was disabled — the user's typed follow-up simply could
              not be sent until they pressed Stop.
            */
            const mode = config.data?.chat_queue_mode === 'steer' ? 'steer' : 'queue';
            if (streaming) {
              if (mode === 'steer') {
                abort();
                await send(attachments);
                return;
              }
              setQueued((current) =>
                current.length >= 8 ? current : [...current, { text: draft.trim(), attachments }],
              );
              setDraft('');
              toast.info(translate('chat.queuedToast', { count: queued.length + 1 }));
              return;
            }
            await send(attachments);
          }}
          /*
            One stop button, two backends. A chat turn aborts its fetch; a project
            run must be cancelled **on the server**, because the loop keeps running
            in its own worker thread — aborting the page's subscription would leave
            it going, and the next reload would re-attach to a run the user thought
            they had stopped.
          */
          onStop={() => {
            if (activeRunId) {
              void agentApi
                .cancel(activeRunId)
                .catch((error: unknown) =>
                  toast.error(
                    localizeBackendError(
                      error instanceof Error ? error.message : error,
                    ),
                  ),
                );
              return;
            }
            abort();
          }}
          composerRef={composerRef}
          /*
            语音输入/朗读/实时语音已全部撤下。这里不再传 `onToggleDictation` /
            `onTranscribeAudio`，`ChatThread` 也不渲染麦克风——界面不提供做不到的按钮。
          */
          /*
            First-run guide: shown only while the backend says it has not been
            dismissed. The flag lives in `config.json`, so it belongs to this
            installation rather than to the WebView's storage — otherwise clearing
            the cache would make an experienced user read the tutorial again, and
            the source-run and packaged channels would disagree.
          */
          showFirstRunGuide={config.data?.onboarding_dismissed !== true}
          onDismissIntro={() => {
            // Optimistic: the guide is cosmetic, so a failed write must not keep it
            // on screen while an error toast explains itself. The invalidation puts
            // the real value back if the write was rejected.
            void systemApi
              .updateConfig({ onboarding_dismissed: true })
              .then(() => client.invalidateQueries({ queryKey: ['system', 'config'] }))
              .catch(() =>
                toast.error(translate('chat.firstRunDismissFailed')),
              );
          }}
          onNewConversation={() => void createConversation()}
          onNavigate={(page) => navigate(page)}
          onDeleteMessage={async (message) => {
            if (!activeId) return;
            try {
              await chatsApi.deleteMessage(activeId, message.id);
              setMessages((current) => current.filter((item) => item.id !== message.id));
            } catch (error) {
              toast.error(localizeBackendError(error instanceof Error ? error.message : error));
            }
          }}
          onApproveTool={approveToolCall}
          onDenyTool={denyToolCall}
          sessionAllowedNames={sessionAllowedTools}
          canSessionAllowTool={canSessionAllowTool}
          permissionLevel={permissionLevel}
          onSessionAllowTool={allowToolForSession}
          composerPills={composerPills}
          onBranchMessage={async (message) => {
            if (!activeId) return;
            try {
              const branch = await chatsApi.branch(activeId, { message_id: message.id });
              setActiveId(branch.id);
              toast.success(translate('chat.branchCreated'));
            } catch (error) {
              toast.error(localizeBackendError(error instanceof Error ? error.message : error));
            }
          }}
          onEditMessage={editMessage}
          onRegenerateMessage={regenerate}
        />
      </div>

      {sidebarHost
        ? createPortal(
            <ChatSidebarList
              activeId={activeId}
              unreadByConversation={unreadByConversation}
              onSelect={(id) => {
                clearLaunchTarget();
                if (id === activeId) {
                  void markNotificationsRead(id);
                  return;
                }
                setActiveId(id);
              }}
              onNew={() => void createConversation()}
              onNewInProject={(projectId) => void createConversation(projectId)}
            />,
            sidebarHost,
          )
        : null}

      {inspectorOpen ? (
        <ChatInspector
          conversation={activeConversation}
          instances={instanceList}
          activeInstanceId={activeInstance?.id ?? null}
          toolRoot={toolRoot}
          width={inspectorWidth}
          webSearchAvailable={webSearchAvailable}
          onClose={() => setInspectorOpen(false)}
          onSaved={(next) => {
            clearLaunchTarget();
            setSettings(next);
            if (activeId) void loadConversation(activeId);
          }}
        />
      ) : null}

    </div>
  );
}

export default ChatPage;
