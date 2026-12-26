import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'sonner';
import { createPortal } from 'react-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useUiStore } from '@/lib/stores/ui';
import { useHandoffStore } from '@/lib/stores/handoff';
import { translate, localizeBackendError } from '@/lib/i18n';
import { chatApi, chatsApi, systemApi } from '@/lib/api';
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
  canSessionAllowToolName,
  unansweredToolCallIds,
  findToolResultMessage,
  sanitizeOutboundMessages,
  appendUniqueMessage,
  type ResolvedChatSettings,
} from '@/features/chat/settings';
import {
  agentApi,
  followRun,
  type AgentRunSummary,
} from '@/lib/agent/client';
import {
  clearRunApprovalItems,
  dispatchRunEvent,
  findResumableRun,
  removeRunApprovals,
  replaceRunApprovalItems,
  runsAsAgent,
  toRunMessages,
  upsertPlanMessage,
  upsertRunApprovalItem,
  upsertToolResultMessage,
  type RunApprovalItem,
} from '@/features/chat/projectRun';
import { parseToolCallArguments } from '@/lib/ported/chatTools';
import type { ToolPreview } from '@/features/chat/useToolPreviews';
import type { RunApprovalDecisionInput } from '@/components/chat/RunApprovalPanel';
import {
  normalizeKnowledgeIds,
  primaryKnowledgeBaseId,
} from '@/features/chat/knowledgeSelection';
import { classifyAttachmentContent } from '@/lib/ported/attachments';
import { createRequestGate } from '@/lib/requestGate';
import { CHAT_TOOLS_NEEDING_ROOT, TOOL_RISK } from '@/lib/ported/chatTools';
import type { StreamRequest } from '@/features/chat/useChatStream';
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

/** Key in `inlineErrors` for a brand-new (not yet persisted) conversation. */
const NEW_CHAT_INLINE_KEY = '__new_chat__';

/** Per-conversation context override used when a queued turn drains to its own chat. */
interface TurnContext {
  settings?: ResolvedChatSettings;
  toolRoot?: string | null;
  instance?: Instance | null;
  /** Internal marker for an already-locked auto-continuation chain. */
  chainedContinuation?: boolean;
}

type QueuedTurnItem = {
  text: string;
  conversationId: string;
  attachments: StreamRequest['attachments'];
};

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
  const activeIdRef = useRef<string | null>(activeId);
  activeIdRef.current = activeId;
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
  const messagesRef = useRef<ChatMessage[]>(messages);
  messagesRef.current = messages;
  /** Authoritative per-conversation working lists so background runs never write activeId's list. */
  const convMessagesRef = useRef<Map<string, ChatMessage[]>>(new Map());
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
  const [runIdByConversation, setRunIdByConversation] = useState<Record<string, string>>({});
  const runIdsByConvRef = useRef<Record<string, string>>({});
  const setRunIdForConversation = useCallback((conversationId: string, runId: string | null) => {
    const next = { ...runIdsByConvRef.current };
    if (runId) next[conversationId] = runId;
    else delete next[conversationId];
    runIdsByConvRef.current = next;
    setRunIdByConversation(next);
  }, []);
  /** Server run currently active in the open conversation (never another chat's run). */
  const activeRunId = activeId ? (runIdByConversation[activeId] ?? null) : null;
  const attachedViewRunId = useRef<string | null>(null);
  const subscriptionsRef = useRef<Set<() => void>>(new Set());
  useEffect(() => {
    const subscriptions = subscriptionsRef.current;
    return () => {
      for (const detach of subscriptions) detach();
      subscriptions.clear();
    };
  }, []);

  /** Server-run pending approvals: runId -> (approvalId -> item). */
  const [runApprovals, setRunApprovals] = useState<Record<string, Record<string, RunApprovalItem>>>({});
  const [approvalBusyRunId, setApprovalBusyRunId] = useState<string | null>(null);
  const approvalBatchLockRef = useRef<string | null>(null);
  const [inlineErrors, setInlineErrors] = useState<Record<string, string>>({});
  const reportInlineError = useCallback((conversationId: string | null, message: string) => {
    const key = conversationId ?? NEW_CHAT_INLINE_KEY;
    setInlineErrors((current) => ({ ...current, [key]: message }));
  }, []);
  const dismissInlineError = useCallback((conversationId: string | null) => {
    const key = conversationId ?? NEW_CHAT_INLINE_KEY;
    setInlineErrors((current) => {
      if (!(key in current)) return current;
      const next = { ...current };
      delete next[key];
      return next;
    });
  }, []);

  /** Lightweight stream liveness per conversation (reference-counted for steer). */
  const [runningConvIds, setRunningConvIds] = useState<ReadonlySet<string>>(new Set());
  const runningConvIdsRef = useRef<Set<string>>(new Set());
  const streamCountsRef = useRef<Map<string, number>>(new Map());
  const markStreamStart = useCallback((conversationId: string) => {
    const counts = streamCountsRef.current;
    counts.set(conversationId, (counts.get(conversationId) ?? 0) + 1);
    if (!runningConvIdsRef.current.has(conversationId)) {
      runningConvIdsRef.current.add(conversationId);
      setRunningConvIds(new Set(runningConvIdsRef.current));
    }
  }, []);
  const markStreamEnd = useCallback((conversationId: string) => {
    const counts = streamCountsRef.current;
    const nextCount = (counts.get(conversationId) ?? 1) - 1;
    if (nextCount > 0) {
      counts.set(conversationId, nextCount);
      return;
    }
    counts.delete(conversationId);
    if (runningConvIdsRef.current.has(conversationId)) {
      runningConvIdsRef.current.delete(conversationId);
      setRunningConvIds(new Set(runningConvIdsRef.current));
    }
  }, []);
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
  const sessionAllowedRef = useRef<Set<string>>(new Set());
  const inFlightToolCallIds = useRef<Set<string>>(new Set());
  const [toolBusyIds, setToolBusyIds] = useState<ReadonlySet<string>>(new Set());
  const previewCacheRef = useRef<Map<string, { ok: boolean; summary: string; reason?: string; risk: string }>>(new Map());
  const [turnToolPreviews, setTurnToolPreviews] = useState<Record<string, ToolPreview>>({});
  const continuingTurnRef = useRef<Set<string>>(new Set());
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
    // New conversation ⇒ new session (ref and state cleared together so a turn
    // that starts immediately cannot read the previous chat's grant).
    sessionAllowedRef.current = new Set();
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
  const [queuedByConv, setQueuedByConv] = useState<Record<string, QueuedTurnItem[]>>({});
  const drainingQueueRef = useRef<Set<string>>(new Set());
  const inspectorOpen = useUiStore((state) => state.inspectorOpen);
  const setInspectorOpen = useUiStore((state) => state.setInspectorOpen);
  const inspectorWidth = useUiStore((state) => state.inspectorWidth);
  const navigate = useUiStore((state) => state.navigate);
  const composerRef = useRef<{ focus: () => void; clear: () => void; insertText: (text: string) => void } | null>(null);
  const { live, liveConversationId, elapsed, run, stop, executeTool } = useChatStream();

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
  /** Only an instance whose status is truly `running` can serve a lightweight chat turn. */
  const runningInstance = activeInstance && activeInstance.status === 'running' ? activeInstance : null;
  const hasBoundModel = boundModelAvailable({ model: settings.model });
  const agentModelReady =
    Boolean(activeId) && hasBoundModel && runsAsAgent({ projectId: settings.projectId, toolRoot });
  const agentRunTarget = agentModelReady
    ? selectAgentRunTarget({
        binding: { model: settings.model, modelKey: settings.modelKey },
        activeInstance: runningInstance,
      })
    : null;
  /** True when this Agent run will be served through residency (no matching instance). */
  const agentUsesResidency = agentModelReady && !agentRunTarget?.instanceId;
  const composerModelReady = Boolean(runningInstance) || agentModelReady;
  const activeRunApprovals = useMemo(
    () =>
      activeRunId
        ? Object.values(runApprovals[activeRunId] ?? {}).sort(
            (a, b) => (a.createdAt ?? 0) - (b.createdAt ?? 0),
          )
        : [],
    [activeRunId, runApprovals],
  );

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
      convMessagesRef.current.set(id, detail.messages ?? []);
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
          setMessages((current) => {
            const nextPlanMessages = upsertPlanMessage(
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
            );
            convMessagesRef.current.set(id, nextPlanMessages);
            return nextPlanMessages;
          });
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
    // Switching conversations detaches only the view's SSE subscription — never
    // the server run — and drops per-conversation view state before loading.
    activeRunDetach.current?.();
    activeRunDetach.current = null;
    attachedViewRunId.current = null;
    setRunLive({ content: '', reasoning: '' });
    setModelLoadNotice(null);
    setTurnToolPreviews({});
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
    activeIdRef.current = null;
    convMessagesRef.current.set(NEW_CHAT_INLINE_KEY, []);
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
        activeIdRef.current = conversation.id;
        convMessagesRef.current.set(conversation.id, []);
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
  /** Narrow session grant: routine directory file writes only, and only with a root. */
  const canSessionAllowTool = useCallback(
    (name: string) => canSessionAllowToolName(name, toolRoot),
    [toolRoot],
  );

  /** Synchronous per-conversation list updater so rapid tool clicks never read stale closures. */
  const updateConvList = useCallback(
    (conversationId: string, compute: (current: ChatMessage[]) => ChatMessage[]): ChatMessage[] => {
      const current =
        convMessagesRef.current.get(conversationId) ??
        (activeIdRef.current === conversationId ? messagesRef.current : []);
      const next = compute(current);
      convMessagesRef.current.set(conversationId, next);
      if (activeIdRef.current === conversationId) setMessages(next);
      return next;
    },
    [],
  );

  const appendToolRowOnce = useCallback(
    async (
      conversationId: string,
      base: ChatMessage[],
      callId: string,
      content: string,
      ok: boolean,
      extraStats: Record<string, unknown> = {},
    ): Promise<ChatMessage[]> => {
      const currentBase = convMessagesRef.current.get(conversationId) ?? base;
      if (findToolResultMessage(currentBase, callId)) return currentBase;
      let saved: ChatMessage;
      try {
        saved = await chatsApi.appendMessage(conversationId, {
          role: 'tool',
          content,
          tool_call_id: callId,
          stats: { ok, ...extraStats },
        });
      } catch (error) {
        toast.error(
          translate('chat.toolSaveFailed') +
            ': ' +
            localizeBackendError(error instanceof Error ? error.message : error),
        );
        saved = {
          id: `local-tool-${callId}`,
          conversation_id: conversationId,
          role: 'tool',
          content,
          reasoning: '',
          tool_call_id: callId,
          stats: { ok, ...extraStats },
          created_at: Date.now() / 1000,
          attachments: [],
        };
      }
      return updateConvList(conversationId, (current) => appendUniqueMessage(current, saved));
    },
    [updateConvList],
  );

  /**
   * Execute one call and persist its result as a paired `role: 'tool'` row.
   *
   * Idempotent per `call.id`: an existing result row is reused without executing
   * again, and an in-flight Set blocks concurrent double-clicks on the same card.
   */
  const executeAndPersistToolCall = useCallback(
    async (
      conversationId: string,
      base: ChatMessage[],
      call: ChatToolCall,
      options: {
        permissionLevel?: PermissionLevel;
        toolRoot?: string | null;
        params?: Record<string, unknown>;
      } = {},
    ): Promise<ChatMessage[]> => {
      const callId = call.id;
      if (!callId) return base;
      const currentBase = convMessagesRef.current.get(conversationId) ?? base;
      if (findToolResultMessage(currentBase, callId)) return currentBase;
      if (inFlightToolCallIds.current.has(callId)) return currentBase;
      inFlightToolCallIds.current.add(callId);
      setToolBusyIds(new Set(inFlightToolCallIds.current));
      try {
        const params = options.params ?? settings.params;
        const root = options.toolRoot !== undefined ? options.toolRoot : toolRoot;
        const mcpBinding = Array.isArray(params.enabled_mcp_servers)
          ? (params.enabled_mcp_servers as unknown[]).filter(
              (item): item is string => typeof item === 'string',
            )
          : null;
        const result = await executeTool(call, root ?? '', {
          enabledMcpServers: mcpBinding,
          permissionLevel: options.permissionLevel ?? permissionLevel,
          conversationId,
          enabledTools: enabledToolsParam(params),
        });
        setToolResults((current) => ({ ...current, [callId]: result }));
        return await appendToolRowOnce(conversationId, currentBase, callId, result.content, result.ok);
      } finally {
        inFlightToolCallIds.current.delete(callId);
        setToolBusyIds(new Set(inFlightToolCallIds.current));
      }
    },
    [appendToolRowOnce, executeTool, permissionLevel, settings.params, toolRoot],
  );

  const streamTurnRef = useRef<
    (
      conversationId: string,
      transcript: ChatMessage[],
      autoBudget?: number,
      turnContext?: TurnContext,
    ) => Promise<StreamOutcome | null>
  >(async () => null);

  /**
   * Continue the model turn **only** when every call of the latest tool-calling
   * assistant row has a paired `role: 'tool'` row (real result, denied or skipped).
   */
  const maybeContinueTurn = useCallback(
    async (
      conversationId: string,
      transcript: ChatMessage[],
      autoBudget: number = MAX_AUTO_TOOL_EXECUTIONS,
      turnContext?: TurnContext,
    ): Promise<StreamOutcome | null> => {
      if (unansweredToolCallIds(transcript).length > 0) return null;
      // Internal steps of one continuation chain share the outer lock; only an
      // independent human-triggered continuation must be rejected while busy.
      if (turnContext?.chainedContinuation) {
        return streamTurnRef.current(conversationId, transcript, autoBudget, turnContext);
      }
      if (continuingTurnRef.current.has(conversationId)) return null;
      continuingTurnRef.current.add(conversationId);
      try {
        return await streamTurnRef.current(conversationId, transcript, autoBudget, {
          ...turnContext,
          chainedContinuation: true,
        });
      } finally {
        continuingTurnRef.current.delete(conversationId);
      }
    },
    [],
  );

  /**
   * Stream one lightweight chat completion, then settle its tool calls.
   *
   * Pairing rule: when only part of a turn's calls are auto-allowed, execute and
   * persist those results but do NOT recurse `streamTurn` — `maybeContinueTurn`
   * stops until the remaining calls are approved or denied by the human.
   */
  const streamTurn = useCallback(
    async (
      conversationId: string,
      transcript: ChatMessage[],
      autoBudget: number = MAX_AUTO_TOOL_EXECUTIONS,
      turnContext?: TurnContext,
    ): Promise<StreamOutcome | null> => {
      const inst =
        turnContext?.instance !== undefined ? turnContext.instance : runningInstance;
      const root = turnContext?.toolRoot !== undefined ? turnContext.toolRoot : toolRoot;
      const turnSettings = turnContext?.settings ?? settings;
      if (!inst || inst.status !== 'running') {
        const message = translate('chat.instanceNotRunning');
        reportInlineError(conversationId, message);
        toast.error(message);
        return null;
      }

      markStreamStart(conversationId);
      try {
        // Protocol-valid history: never send orphan tool rows or unanswered tool_calls.
        const history = sanitizeOutboundMessages(transcript);
        const lastUser = [...transcript].reverse().find((message) => message.role === 'user');
        const attachments = (lastUser?.attachments ?? []).map((attachment) => ({
          name: attachment.name,
          content: attachment.content,
          kind: classifyAttachmentContent(attachment.content),
        }));

        const outcome = await run({
          conversationId,
          instanceId: inst.id,
          messages: history,
          attachments,
          params: turnSettings.params,
          systemPrompt: turnSettings.systemPrompt,
          knowledgeBaseIds: turnSettings.knowledgeBaseIds,
          toolRoot: root,
          declaredTools: inst.declared_tools ?? [],
          supportsVision: Boolean(inst.supports_vision),
          thinking: turnSettings.thinking,
          locale: useUiStore.getState().locale,
          enabledTools: enabledToolsParam(turnSettings.params),
          webSearchEnabled:
            Boolean(config.data?.web_search_enabled) &&
            (turnContext?.settings
              ? turnContext.settings.params.web_search === true
              : settings.params.web_search === true),
          webSearchAvailable,
          memory: turnSettings.params.memory === true,
          memoryScope:
            typeof turnSettings.params.memory_scope === 'string'
              ? turnSettings.params.memory_scope
              : undefined,
          skillId:
            typeof turnSettings.params.skill_id === 'string'
              ? turnSettings.params.skill_id
              : null,
        });

        if (outcome.error) {
          reportInlineError(conversationId, localizeBackendError(outcome.error));
          toast.error(localizeBackendError(outcome.error));
        } else {
          dismissInlineError(conversationId);
        }
        if (outcome.droppedTurns > 0) {
          toast.warning(translate('chat.droppedTurns', { count: outcome.droppedTurns }));
        }
        if (outcome.contextNotes.length > 0) {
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

        // Persist partial output on Stop and an explicit error row on failure.
        if (
          outcome.content ||
          outcome.reasoning ||
          outcome.toolCalls.length ||
          outcome.stopped ||
          outcome.error
        ) {
          const stats: Record<string, unknown> = { ...outcome.stats };
          // Unexecuted tool_calls on stop/error must not be persisted as orphans.
          if (outcome.stopped || outcome.error) delete stats.tool_calls;
          else if (outcome.toolCalls.length > 0) stats.tool_calls = outcome.toolCalls;
          if (outcome.stopped) stats.stopped = true;
          if (outcome.error) stats.error = outcome.error;
          if (outcome.stopped || outcome.error) stats.partial = Boolean(outcome.content);

          let assistant: ChatMessage;
          try {
            assistant = await chatsApi.appendMessage(conversationId, {
              role: 'assistant',
              content: outcome.content,
              reasoning: outcome.reasoning,
              stats,
            });
          } catch (error) {
            const message = localizeBackendError(error instanceof Error ? error.message : error);
            reportInlineError(conversationId, message);
            toast.error(message);
            assistant = {
              id: `local-assistant-${Date.now()}`,
              conversation_id: conversationId,
              role: 'assistant',
              content: outcome.content,
              reasoning: outcome.reasoning,
              tool_call_id: null,
              stats: { ...stats },
              created_at: Date.now() / 1000,
              attachments: []
            };
          }
          const persistedList = updateConvList(conversationId, (current) =>
            appendUniqueMessage(current, assistant),
          );

          if (assistant && !outcome.stopped && !outcome.error && outcome.toolCalls.length > 0) {
            let extended = persistedList;
            let budget = autoBudget;
            const serverPreviews: Record<string, ToolPreview> = {};
            const risks = await Promise.all(
              outcome.toolCalls.map(async (call) => {
                const name = call.function?.name ?? '';
                const cached = call.id ? previewCacheRef.current.get(call.id) : undefined;
                if (cached) return cached;
                let preview: { ok: boolean; summary: string; reason?: string; risk: string };
                try {
                  if (typeof chatApi?.previewTool !== 'function') {
                    preview = { ok: false, summary: '', risk: 'high' };
                  } else {
                    const res = await chatApi.previewTool({
                      name,
                      arguments: parseToolCallArguments(call.function.arguments) ?? {},
                      root: root ?? '',
                      permission_level: permissionLevel,
                    });
                    preview = {
                      ok: Boolean(res.ok),
                      summary: String(res.summary ?? res.target ?? ''),
                      ...(res.reason ? { reason: res.reason } : {}),
                      risk: typeof res.risk === 'string' ? res.risk : 'high',
                    };
                  }
                } catch {
                  // Preview unreachable: fail closed to 'high' (never guess 'write'/'normal').
                  preview = { ok: false, summary: '', risk: 'high' };
                }
                if (call.id) previewCacheRef.current.set(call.id, preview);
                return preview;
              }),
            );
            outcome.toolCalls.forEach((call, index) => {
              const p = risks[index];
              if (call.id && p) {
                serverPreviews[call.id] = {
                  ok: p.ok,
                  summary: p.summary,
                  risk: p.risk,
                  ...(p.reason ? { reason: p.reason } : {}),
                };
              }
            });
            if (activeIdRef.current === conversationId) {
              setTurnToolPreviews((current) => ({ ...current, ...serverPreviews }));
            }

            for (let index = 0; index < outcome.toolCalls.length; index += 1) {
              const call = outcome.toolCalls[index]!;
              const name = call.function?.name ?? '';
              if (!name || !call.id) continue;
              const risk = risks[index]?.risk ?? 'high';
              const granted =
                sessionAllowedRef.current.has(name) && canSessionAllowToolName(name, root);
              const autoByLevel = !requiresApproval(permissionLevel, {
                isWrite: isWriteTool(name),
                risk,
                tool: name,
              });
              if (!granted && !autoByLevel) continue; // leave for human approval card
              if (budget <= 0) {
                // Budget exhausted: close pairing with a skipped tool result row.
                extended = await appendToolRowOnce(
                  conversationId,
                  extended,
                  call.id,
                  JSON.stringify({ skipped: true, reason: 'turn tool budget exhausted' }),
                  false,
                  { skipped: true },
                );
                continue;
              }
              budget -= 1;
              extended = await executeAndPersistToolCall(conversationId, extended, call, {
                permissionLevel,
                toolRoot: root,
                params: turnSettings.params,
              });
            }
            // Continue only when ALL calls (including manual ones) have results.
            // When this round started with zero budget, stop after closing rows so a
            // looping model cannot spin forever.
            if (autoBudget > 0) {
              return maybeContinueTurn(conversationId, extended, budget, turnContext);
            }
          }
        }
        return outcome;
      } finally {
        markStreamEnd(conversationId);
      }
    },
    [
      config.data?.web_search_enabled,
      dismissInlineError,
      executeAndPersistToolCall,
      appendToolRowOnce,
      markStreamEnd,
      markStreamStart,
      maybeContinueTurn,
      permissionLevel,
      reportInlineError,
      run,
      runningInstance,
      settings,
      toolRoot,
      updateConvList,
      webSearchAvailable,
    ],
  );
  useEffect(() => {
    streamTurnRef.current = streamTurn;
  }, [streamTurn]);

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
  const hydrateRunApprovals = useCallback(async (runId: string) => {
    try {
      const snap = await agentApi.getRun(runId);
      if (snap && Array.isArray(snap.pending_approvals)) {
        setRunApprovals((prev) =>
          replaceRunApprovalItems(prev, runId, snap.pending_approvals ?? []),
        );
      }
      return snap ?? null;
    } catch {
      // Snapshot hydration is best effort; SSE events continue to upsert items.
      return null;
    }
  }, []);

  const subscribeToRun = useCallback(
    (runId: string, conversationId: string, after = 0) => {
      let buffer = '';
      let reasoningBuffer = '';
      let ended = false;
      let detachStream: () => void = () => {};
      let hydrateTimer: ReturnType<typeof setTimeout> | null = null;
      const isForeground = () => activeIdRef.current === conversationId;

      const scheduleHydrate = () => {
        if (hydrateTimer !== null) return;
        hydrateTimer = setTimeout(() => {
          hydrateTimer = null;
          void hydrateRunApprovals(runId);
        }, 120);
      };

      const settleRun = (status = 'done') => {
        if (ended) return;
        ended = true;
        if (hydrateTimer !== null) clearTimeout(hydrateTimer);
        setRunApprovals((prev) => clearRunApprovalItems(prev, runId));
        if (runIdsByConvRef.current[conversationId] === runId) {
          setRunIdForConversation(conversationId, null);
        }
        subscriptionsRef.current.delete(detachStream);
        if (attachedViewRunId.current === runId) {
          attachedViewRunId.current = null;
          activeRunDetach.current = null;
        }
        if (isForeground()) {
          setRunLive({ content: '', reasoning: '' });
          setModelLoadNotice(null);
          if (status === 'failed') {
            void hydrateRunApprovals(runId).then((snap) => {
              if (snap?.error) reportInlineError(conversationId, localizeBackendError(String(snap.error)));
            });
          }
        }
        refreshAgentState(conversationId);
        detachStream();
      };

      const rawDetach = followRun(
        runId,
        {
          onEvent: (event) =>
            dispatchRunEvent(event as unknown as Record<string, unknown> & { type: string }, {
              onDelta: (kind, text) => {
                if (kind === 'reasoning') reasoningBuffer += text;
                else buffer += text;
                if (isForeground()) setRunLive({ content: buffer, reasoning: reasoningBuffer });
              },
              onAssistant: (content, reasoning, toolCalls) => {
                buffer = content;
                reasoningBuffer = reasoning;
                const prevList = convMessagesRef.current.get(conversationId) ?? [];
                const row = {
                  id: `agent-reply-${Date.now()}-${prevList.length}`,
                  conversation_id: conversationId,
                  role: 'assistant',
                  content,
                  reasoning: reasoning || '',
                  tool_call_id: null,
                  stats: toolCalls.length > 0 ? { tool_calls: toolCalls } : {},
                  created_at: Date.now(),
                  attachments: [],
                } as ChatMessage;
                const nextList = [...prevList, row];
                convMessagesRef.current.set(conversationId, nextList);
                if (isForeground()) setMessages(nextList);
                if (isForeground()) setRunLive({ content: '', reasoning: '' });
              },
              onApprovalRequested: (request) => {
                // Server run approvals live ONLY in runApprovals (never fake transcript rows).
                setRunApprovals((prev) =>
                  upsertRunApprovalItem(prev, {
                    approvalId: request.approvalId,
                    runId,
                    tool: request.tool,
                    summary: request.summary || request.tool,
                    arguments: request.arguments,
                    risk: request.risk,
                    ...(request.callId ? { callId: request.callId } : {}),
                    ...(request.preview ? { preview: request.preview } : {}),
                    createdAt: Date.now(),
                  }),
                );
              },
              onPlanProposed: (plan) => {
                if (isForeground()) {
                  updateConvList(conversationId, (current) =>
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
                }
              },
              onPlanUpdated: (plan) => {
                if (isForeground()) {
                  updateConvList(conversationId, (current) =>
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
                }
              },
              onToolResult: (result) => {
                if (result.callId) {
                  setRunApprovals((prev) =>
                    removeRunApprovals(prev, runId, (item) => item.callId === result.callId),
                  );
                }
                if (isForeground()) {
                  updateConvList(conversationId, (current) =>
                    upsertToolResultMessage(current, conversationId, {
                      callId: result.callId,
                      tool: result.tool,
                      ok: result.ok,
                      output: result.output,
                      artifact: result.artifact,
                    }),
                  );
                }
                scheduleHydrate();
              },
              onToolDenied: (result) => {
                if (result.callId) {
                  setRunApprovals((prev) =>
                    removeRunApprovals(prev, runId, (item) => item.callId === result.callId),
                  );
                }
                if (isForeground()) {
                  updateConvList(conversationId, (current) =>
                    upsertToolResultMessage(current, conversationId, {
                      callId: result.callId,
                      tool: result.tool,
                      ok: false,
                      output: translate('chat.piBlocked'),
                    }),
                  );
                }
                scheduleHydrate();
              },
              onGap: () => {
                if (isForeground()) toast.error(translate('chat.agentEventsGap'));
                void hydrateRunApprovals(runId);
              },
              onModelLoading: (info) => {
                if (isForeground()) setModelLoadNotice({ phase: 'loading', model: info.model });
              },
              onModelLoaded: () => {
                if (isForeground()) setModelLoadNotice(null);
                void client.invalidateQueries({ queryKey: chatKeys.instances() });
              },
              onError: (message) => {
                reportInlineError(conversationId, localizeBackendError(message));
                if (isForeground()) toast.error(localizeBackendError(message));
              },
              onRetry: (info) => {
                if (isForeground()) {
                  toast.info(
                    translate('chat.agentRetrying', {
                      attempt: info.attempt,
                      seconds: info.delaySeconds,
                    }),
                  );
                }
              },
              onEnd: (status) => settleRun(status),
            }),
          onEnd: (status) => settleRun(status),
          onTransportError: (message) => {
            void hydrateRunApprovals(runId).then((snap) => {
              if (snap && snap.status === 'running') {
                // Server run is still alive; keep its Stop button and approvals visible.
                reportInlineError(conversationId, localizeBackendError(message));
                if (isForeground()) toast.error(localizeBackendError(message));
                return;
              }
              settleRun(snap?.status ?? 'failed');
              const reason = snap?.error
                ? localizeBackendError(String(snap.error))
                : localizeBackendError(message);
              reportInlineError(conversationId, reason);
              if (isForeground()) toast.error(localizeBackendError(message));
            });
          },
          onReconnect: () => {
            void hydrateRunApprovals(runId);
          },
        },
        { after },
      );
      detachStream = typeof rawDetach === 'function' ? rawDetach : () => {};

      subscriptionsRef.current.add(detachStream);
      if (isForeground()) {
        activeRunDetach.current?.();
        activeRunDetach.current = detachStream;
        attachedViewRunId.current = runId;
      }
      void hydrateRunApprovals(runId);
      return detachStream;
    },
    [client, hydrateRunApprovals, refreshAgentState, reportInlineError, setRunIdForConversation, updateConvList],
  );

  const attachExistingRun = useCallback(
    async (conversationId: string): Promise<void> => {
      try {
        const { runs } = await agentApi.list({ conversationId, activeOnly: true });
        if (activeIdRef.current !== conversationId) return;
        const live = runs.find((run) => run.status === 'running');
        if (!live) {
          if (runIdsByConvRef.current[conversationId]) {
            setRunIdForConversation(conversationId, null);
          }
          return;
        }
        if (attachedViewRunId.current === live.id && activeRunDetach.current) {
          void hydrateRunApprovals(live.id);
          return;
        }
        activeRunDetach.current?.();
        activeRunDetach.current = null;
        attachedViewRunId.current = null;
        setRunIdForConversation(conversationId, live.id);
        setRunLive({ content: '', reasoning: '' });
        if (Array.isArray(live.pending_approvals)) {
          setRunApprovals((prev) =>
            replaceRunApprovalItems(prev, live.id, live.pending_approvals ?? []),
          );
        }
        subscribeToRun(live.id, conversationId, live.last_seq);
      } catch {
        // Re-attaching is a convenience; a failed read never breaks the transcript.
      }
    },
    [hydrateRunApprovals, setRunIdForConversation, subscribeToRun],
  );
  attachRunRef.current = attachExistingRun;

  const startProjectRun = useCallback(
    async (
      conversationId: string,
      history: ChatMessage[],
      turnContext?: TurnContext,
    ): Promise<void> => {
      const root = turnContext?.toolRoot !== undefined ? turnContext.toolRoot : toolRoot;
      const s = turnContext?.settings ?? settings;
      const inst = turnContext?.instance !== undefined ? turnContext.instance : runningInstance;
      if (!root) {
        toast.error(translate('chat.newChatNeedsInstance'));
        reportInlineError(conversationId, translate('chat.newChatNeedsInstance'));
        return;
      }
      const target = selectAgentRunTarget({
        binding: { model: s.model, modelKey: s.modelKey },
        activeInstance: inst,
      });
      if (!target) {
        toast.error(translate('chat.agentNeedsModel'));
        reportInlineError(conversationId, translate('chat.agentNeedsModel'));
        return;
      }

      let runId: string;
      try {
        const started = await agentApi.start({
          conversationId,
          ...(target.instanceId ? { instanceId: target.instanceId } : {}),
          ...(target.model ? { model: target.model } : {}),
          ...(target.modelKey ? { modelKey: target.modelKey } : {}),
          root,
          messages: toRunMessages(history),
          params: s.params,
          systemPrompt: s.systemPrompt,
          mcpServerIds: Array.isArray(s.params.enabled_mcp_servers)
            ? (s.params.enabled_mcp_servers as string[]).filter(
                (item) => typeof item === 'string',
              )
            : undefined,
          permissionLevel,
          knowledgeBaseIds: s.knowledgeBaseIds,
          memory: s.params.memory === true,
          memoryScope:
            typeof s.params.memory_scope === 'string' ? s.params.memory_scope : undefined,
          skillId: typeof s.params.skill_id === 'string' ? s.params.skill_id : null,
          thinking: s.thinking,
        });
        runId = started.run_id;
      } catch (error) {
        const message = localizeBackendError(error instanceof Error ? error.message : error);
        reportInlineError(conversationId, message);
        toast.error(message);
        return;
      }

      setRunIdForConversation(conversationId, runId);
      setResumableRun(null);
      void client.invalidateQueries({ queryKey: agentKeys.runs(conversationId) });

      if (activeIdRef.current === conversationId) {
        activeRunDetach.current?.();
        activeRunDetach.current = null;
        attachedViewRunId.current = null;
        setRunLive({ content: '', reasoning: '' });
        subscribeToRun(runId, conversationId, 0);
      }
    },
    [
      client,
      permissionLevel,
      reportInlineError,
      runningInstance,
      setRunIdForConversation,
      settings,
      subscribeToRun,
      toolRoot,
    ],
  );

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

  const resumeRun = useCallback(async () => {
    if (!resumableRun || resumingRunId !== null || activeRunId !== null) return;
    const run = resumableRun;
    setResumingRunId(run.id);
    try {
      const resumed = await agentApi.resume(run.id);
      setResumableRun(null);
      setModelLoadNotice(null);
      setRunIdForConversation(run.conversation_id, resumed.run_id);
      if (activeIdRef.current === run.conversation_id) {
        setRunLive({ content: '', reasoning: '' });
        subscribeToRun(resumed.run_id, run.conversation_id);
      }
      void client.invalidateQueries({ queryKey: agentKeys.runs(run.conversation_id) });
      void client.invalidateQueries({ queryKey: agentKeys.notifications() });
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
      void client.invalidateQueries({ queryKey: agentKeys.runs(run.conversation_id) });
    } finally {
      setResumingRunId(null);
    }
  }, [activeRunId, client, resumableRun, resumingRunId, setRunIdForConversation, subscribeToRun]);

  const send = useCallback(
    async (
      attachments: Parameters<typeof run>[0]['attachments'],
      explicitText?: string,
    ) => {
      const agentContext = runsAsAgent({ projectId: settings.projectId, toolRoot });
      // Dead-instance guard: block BEFORE persisting the user row so a non-running
      // instance never swallows a user message with a fake ready state.
      if (!runningInstance) {
        if (agentContext) {
          if (!agentModelReady) {
            const message = translate('chat.agentNeedsModel');
            reportInlineError(activeId, message);
            toast.error(message);
            return;
          }
        } else {
          const message = translate('chat.instanceNotRunning');
          reportInlineError(activeId, message);
          toast.error(message);
          return;
        }
      }

      let conversationId = activeId;
      if (!conversationId) {
        const created = await createConversation();
        if (!created) return;
        conversationId = created.id;
        activeIdRef.current = created.id;
      }

      const text = (explicitText ?? draft).trim();
      setDraft('');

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
        const message = localizeBackendError(error instanceof Error ? error.message : error);
        reportInlineError(conversationId, message);
        toast.error(message);
        setDraft(text);
        return;
      }
      dismissInlineError(conversationId);
      const nextHistory = updateConvList(conversationId, (current) =>
        appendUniqueMessage(current, userMessage),
      );

      if (runsAsAgent({ projectId: settings.projectId, toolRoot })) {
        if (attachments.length > 0) {
          toast.error(translate('chat.agentAttachmentsUnsupported'));
          return;
        }
        return startProjectRun(conversationId, nextHistory);
      }

      return streamTurn(conversationId, nextHistory);
    },
    [
      activeId,
      agentModelReady,
      createConversation,
      dismissInlineError,
      draft,
      reportInlineError,
      runningInstance,
      settings.projectId,
      streamTurn,
      startProjectRun,
      toolRoot,
      updateConvList,
    ],
  );

  sendDictatedTurnRef.current = async (text: string) => {
    await send([], text);
  };

  /** Deliver a queued item into its OWN conversation, never the current activeId. */
  const sendQueuedToConversation = useCallback(
    async (targetConversationId: string, item: QueuedTurnItem): Promise<void> => {
      try {
        const detail = await chatsApi.detail(targetConversationId);
        const s = resolveChatSettings(detail);
        const root = detail.tool_root ?? null;
        const inst = instanceList.find((row) => row.status === 'running') ?? null;
        const agentContext = runsAsAgent({ projectId: s.projectId, toolRoot: root });
        if (!agentContext && !inst) {
          const message = translate('chat.instanceNotRunning');
          reportInlineError(targetConversationId, message);
          toast.error(message);
          return;
        }
        if (agentContext && !inst && !boundModelAvailable({ model: s.model })) {
          reportInlineError(targetConversationId, translate('chat.agentNeedsModel'));
          toast.error(translate('chat.agentNeedsModel'));
          return;
        }
        if (agentContext && item.attachments.length > 0) {
          toast.error(translate('chat.agentAttachmentsUnsupported'));
          return;
        }
        const userMessage = await chatsApi.appendMessage(targetConversationId, {
          role: 'user',
          content: item.text,
          ...(item.attachments.length
            ? {
                attachments: item.attachments.map((attachment) => ({
                  name: attachment.name,
                  content: attachment.content,
                })),
              }
            : {}),
        });
        const base = convMessagesRef.current.get(targetConversationId) ?? detail.messages ?? [];
        const nextHistory = updateConvList(targetConversationId, (current) => [
          ...(current.length ? current : base),
          ...(current.some((row) => row.id === userMessage.id) ? [] : [userMessage]),
        ]);
        if (runsAsAgent({ projectId: s.projectId, toolRoot: root })) {
          await startProjectRun(targetConversationId, nextHistory, {
            settings: s,
            toolRoot: root,
            instance: inst,
          });
          return;
        }
        await streamTurn(targetConversationId, nextHistory, MAX_AUTO_TOOL_EXECUTIONS, {
          settings: s,
          toolRoot: root,
          instance: inst,
        });
      } catch (error) {
        const message = localizeBackendError(error instanceof Error ? error.message : error);
        reportInlineError(targetConversationId, message);
        toast.error(message);
      }
    },
    [instanceList, reportInlineError, startProjectRun, streamTurn, updateConvList],
  );

  const isConvBusy = useCallback((conversationId: string): boolean => {
    return (
      runningConvIdsRef.current.has(conversationId) ||
      Boolean(runIdsByConvRef.current[conversationId])
    );
  }, []);

  /*
    Drain one queued item at a time to the conversation it was typed in. The
    foreground branch keeps the explicit-text `send` path; a background item goes
    through `sendQueuedToConversation` with its own stored conversationId.
  */
  const [queueDrainTick, setQueueDrainTick] = useState(0);
  useEffect(() => {
    const order = activeId
      ? [activeId, ...Object.keys(queuedByConv).filter((id) => id !== activeId)]
      : Object.keys(queuedByConv);
    const targetConvId = order.find(
      (id) =>
        Boolean(queuedByConv[id]?.length) &&
        !isConvBusy(id) &&
        !drainingQueueRef.current.has(id),
    );
    if (!targetConvId) return;
    const list = queuedByConv[targetConvId] ?? [];
    const [next, ...rest] = list;
    if (!next) return;
    drainingQueueRef.current.add(targetConvId);
    setQueuedByConv((current) => ({
      ...current,
      [targetConvId]: (current[targetConvId] ?? []).slice(1),
    }));
    void (async () => {
      try {
        if (targetConvId === activeIdRef.current) {
          await send(next.attachments, next.text);
        } else {
          await sendQueuedToConversation(targetConvId, next);
        }
        if (rest.length) {
          toast.info(translate('chat.queuedToast', { count: rest.length }));
        }
      } finally {
        drainingQueueRef.current.delete(targetConvId);
        setQueueDrainTick((tick) => tick + 1);
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeId, queuedByConv, runningConvIds, runIdByConversation, queueDrainTick, isConvBusy]);

  /** Server-run batch decision: ONLY talks to the server run approval route. */
  const decideRunApprovals = useCallback(
    async (decisions: RunApprovalDecisionInput[]) => {
      const targetRunId = activeId ? (runIdsByConvRef.current[activeId] ?? null) : null;
      if (!targetRunId || decisions.length === 0) return;
      if (approvalBatchLockRef.current) return;
      approvalBatchLockRef.current = targetRunId;
      setApprovalBusyRunId(targetRunId);
      try {
        const response = await agentApi.approveBatch(targetRunId, decisions);
        const results = Array.isArray(response?.results) ? response.results : [];
        const byId = new Map(results.map((item) => [item.approval_id, item]));
        const resolvedIds = new Set<string>();
        let fallbackToast = false;
        let unresolvedCount = 0;
        for (const decision of decisions) {
          const result = byId.get(decision.approval_id);
          if (result?.resolved === true) {
            resolvedIds.add(decision.approval_id);
            if (
              decision.decision === 'allow_session' &&
              result.applied_decision === 'allow_once'
            ) {
              fallbackToast = true;
            }
          } else {
            unresolvedCount += 1;
          }
        }
        if (resolvedIds.size > 0) {
          setRunApprovals((prev) =>
            removeRunApprovals(prev, targetRunId, (item) => resolvedIds.has(item.approvalId)),
          );
        }
        if (fallbackToast) toast.info(translate('chat.toolAllowSessionFallback'));
        if (unresolvedCount > 0) {
          toast.warning(translate('chat.runApprovalUnresolved', { count: unresolvedCount }));
          await hydrateRunApprovals(targetRunId);
        }
              } catch (error) {
                // Fallback for a single decision against a server without batch support.
                if (decisions.length === 1 && decisions[0]) {
                  const single = decisions[0];
                  try {
                    const one = await agentApi.approve(
                      targetRunId,
                      single.approval_id,
                      single.decision,
                    );
                    if (one && (one as { resolved?: boolean }).resolved !== false) {
                      setRunApprovals((prev) =>
                        removeRunApprovals(
                          prev,
                          targetRunId,
                          (item) => item.approvalId === single.approval_id,
                        ),
                      );
                      if (
                        single.decision === 'allow_session' &&
                        (one as { applied_decision?: string }).applied_decision === 'allow_once'
                      ) {
                        toast.info(translate('chat.toolAllowSessionFallback'));
                      }
                      return;
                    }
                  } catch {
                    // Report the original batch failure below.
                  }
                }
                const message = localizeBackendError(error instanceof Error ? error.message : error);
                toast.error(message);
                await hydrateRunApprovals(targetRunId);
              } finally {
        approvalBatchLockRef.current = null;
        setApprovalBusyRunId((current) => (current === targetRunId ? null : current));
      }
    },
    [activeId, hydrateRunApprovals],
  );

  /** Lightweight path ONLY: run one approved call, continue only when all paired. */
  const approveToolCall = useCallback(
    async (call: ChatToolCall) => {
      if (!activeId) return;
      if (runIdsByConvRef.current[activeId]) return; // server runs use RunApprovalPanel
      if (CHAT_TOOLS_NEEDING_ROOT.has(call.function?.name ?? '') && !toolRoot) {
        toast.error(translate('chat.toolNoRoot'));
        return;
      }
      const base = convMessagesRef.current.get(activeId) ?? messages;
      const nextMessages = await executeAndPersistToolCall(activeId, base, call, {
        toolRoot,
        params: settings.params,
      });
      await maybeContinueTurn(activeId, nextMessages);
    },
    [activeId, executeAndPersistToolCall, maybeContinueTurn, messages, settings.params, toolRoot],
  );

  /** Lightweight session grant: update ref first (no stale closure), narrow scope. */
  const allowToolForSession = useCallback(
    async (call: ChatToolCall) => {
      const name = call.function?.name ?? '';
      if (!canSessionAllowTool(name)) return;
      sessionAllowedRef.current.add(name);
      setSessionAllowedTools(new Set(sessionAllowedRef.current));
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

  /** Lightweight denial: persist a paired denied tool row, then maybe continue. */
  const denyToolCall = useCallback(
    async (call: ChatToolCall) => {
      if (!activeId || !call.id) return;
      if (runIdsByConvRef.current[activeId]) return; // server runs use RunApprovalPanel
      const payload = JSON.stringify({
        denied: true,
        reason: 'the user denied this call',
        instruction:
          'This action was denied by the user and was NOT executed. Tell the user honestly that it did not run; never claim a file was created, modified, or a command ran.',
      });
      const base = convMessagesRef.current.get(activeId) ?? messages;
      const nextMessages = await appendToolRowOnce(
        activeId,
        base,
        call.id,
        payload,
        false,
        { denied: true },
      );
      setToolResults((current) => ({
        ...current,
        [call.id]: { ok: false, content: translate('chat.toolDeniedResult') },
      }));
      await maybeContinueTurn(activeId, nextMessages);
    },
    [activeId, appendToolRowOnce, maybeContinueTurn, messages],
  );

  const abort = useCallback(() => {
    stop(activeId ?? undefined);
  }, [activeId, stop]);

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
              : !liveConversationId || liveConversationId === activeId
                ? live
                : { ...live, content: '', reasoning: '', toolCalls: [] }
          }
          streaming={Boolean(activeId && (runningConvIds.has(activeId) || activeRunId !== null))}
          loading={loadingConversation}
          instance={runningInstance}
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
            const convKey = activeId ?? NEW_CHAT_INLINE_KEY;
            if (activeId && isConvBusy(activeId)) {
              if (mode === 'steer') {
                if (runIdsByConvRef.current[activeId]) {
                  // A server run owns its own loop: queue rather than kill it via SSE abort.
                  setQueuedByConv((current) => {
                    const list = current[convKey] ?? [];
                    const item: QueuedTurnItem = { text: draft.trim(), attachments, conversationId: activeId };
                    return list.length >= 8 ? current : { ...current, [convKey]: [...list, item] };
                  });
                  setDraft('');
                  toast.info(translate('chat.queuedToast'));
                  return;
                }
                stop(activeId);
                await send(attachments);
                return;
              }
              setQueuedByConv((current) => {
                const list = current[convKey] ?? [];
                if (list.length >= 8) return current;
                const item: QueuedTurnItem = { text: draft.trim(), attachments, conversationId: activeId };
                return { ...current, [convKey]: [...list, item] };
              });
              setDraft('');
              toast.info(translate('chat.queuedToast'));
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
          serverRunManaged={runsAsAgent({ projectId: settings.projectId, toolRoot }) || activeRunId !== null}
          busyToolCallIds={toolBusyIds}
          toolPreviews={turnToolPreviews}
          runApprovalItems={activeRunApprovals}
          runApprovalBusy={approvalBusyRunId !== null && approvalBusyRunId === activeRunId}
          onRunApprovalDecide={(decisions) => void decideRunApprovals(decisions)}
          onCancelRun={() => {
            if (!activeRunId) return;
            void agentApi.cancel(activeRunId).catch((error: unknown) =>
              toast.error(localizeBackendError(error instanceof Error ? error.message : error)),
            );
          }}
          inlineError={
            activeId
              ? (inlineErrors[activeId] ?? null)
              : (inlineErrors[NEW_CHAT_INLINE_KEY] ?? null)
          }
          onDismissInlineError={() => dismissInlineError(activeId)}
          inlineErrorActionLabel={
            (activeId ? inlineErrors[activeId] : inlineErrors[NEW_CHAT_INLINE_KEY]) ===
            translate('chat.instanceNotRunning')
              ? translate('chat.instanceNotRunningAction')
              : undefined
          }
          onInlineErrorAction={
            (activeId ? inlineErrors[activeId] : inlineErrors[NEW_CHAT_INLINE_KEY]) ===
            translate('chat.instanceNotRunning')
              ? () => navigate('serving')
              : undefined
          }
          onRetryInlineError={() => {
            dismissInlineError(activeId);
            if (activeId) void regenerate();
            else void send([], draft.trim() || undefined);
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
