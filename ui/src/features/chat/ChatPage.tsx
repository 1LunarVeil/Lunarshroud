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
  ChatMessage,
  Conversation,
  Instance,
} from '@/lib/api/types';
import { ChatSidebarList } from '@/features/chat/ChatSidebarList';
import { ChatThread } from '@/features/chat/ChatThread';
import type { PendingAttachment } from '@/components/chat/Composer';
import {
  resolveChatSettings,
  applyParamChanges,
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
  reconcileSettledRunMessages,
  removeRunApprovals,
  replaceRunApprovalItems,
  toRunMessages,
  upsertPlanMessage,
  upsertRunApprovalItem,
  upsertToolResultMessage,
  type RunApprovalItem,
} from '@/features/chat/projectRun';
import type { RunApprovalDecisionInput } from '@/components/chat/RunApprovalPanel';
import {
  normalizeKnowledgeIds,
  primaryKnowledgeBaseId,
} from '@/features/chat/knowledgeSelection';
import { createRequestGate } from '@/lib/requestGate';
import {
  normalizePermissionLevel,
  type PermissionLevel,
} from '@/features/chat/permissions';
import { ComposerPills } from '@/components/chat/ComposerPills';
import { ChatInspector } from '@/features/chat/ChatInspector';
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

/** Key in `inlineErrors` for a brand-new (not yet persisted) conversation. */
const NEW_CHAT_INLINE_KEY = '__new_chat__';

/** Per-conversation context override used when a queued turn drains to its own chat. */
interface TurnContext {
  settings?: ResolvedChatSettings;
  toolRoot?: string | null;
  instance?: Instance | null;
}

type QueuedTurnItem = {
  text: string;
  conversationId: string;
  attachments: PendingAttachment[];
};

const EMPTY_TOOL_RESULTS: Record<string, { ok: boolean; content: string }> = {};
const noopToolAction = (): void => {};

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
  const activeRunSubscriptionsRef = useRef<Map<string, () => void>>(new Map());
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
  /** Live text buffer fed by the active conversation's server-run `assistant_delta` events. */
  const [runLive, setRunLive] = useState<{ content: string; reasoning: string }>({
    content: '',
    reasoning: '',
  });
  /** Full conversation row, needed by the inspector (params, instance, knowledge). */
  const [activeConversation, setActiveConversation] = useState<Conversation | null>(null);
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
  const setModelPickerOpen = useUiStore((state) => state.setModelPickerOpen);
  const composerRef = useRef<{ focus: () => void; clear: () => void; insertText: (text: string) => void } | null>(null);
  const [runElapsed, setRunElapsed] = useState(0);
  useEffect(() => {
    if (!activeRunId) {
      setRunElapsed(0);
      return;
    }
    const startedAt = Date.now();
    setRunElapsed(0);
    const timer = setInterval(() => setRunElapsed(Date.now() - startedAt), 1000);
    return () => clearInterval(timer);
  }, [activeRunId]);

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
  const agentModelReady = Boolean(activeId) && hasBoundModel;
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
    if (activeId) void loadConversation(activeId);
    else {
      // Nothing selected: invalidate any in-flight detail load so it cannot write
      // into the page the user just emptied.
      loadGate.current.cancel();
      convMessagesRef.current.set(activeIdRef.current ?? NEW_CHAT_INLINE_KEY, []);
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
  /* All tool execution and multi-turn continuation run on the server loop. */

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
  const updateConvList = useCallback(
    (
      conversationId: string,
      compute: (current: ChatMessage[]) => ChatMessage[],
    ): ChatMessage[] => {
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

  /**
   * Align the finished run's live echo rows with persisted rows from
   * `GET /api/chats/{id}` so ids, tool pairing and `stats` usage tokens are real.
   * Never overwrites a newer run that has already started on this conversation.
   */
  const syncSettledTranscript = useCallback(
    async (conversationId: string, localEchoIds: ReadonlySet<string>) => {
      try {
        const detail = await chatsApi.detail(conversationId);
        if (runIdsByConvRef.current[conversationId]) return;
        const current =
          convMessagesRef.current.get(conversationId) ??
          (activeIdRef.current === conversationId ? messagesRef.current : []);
        const merged = reconcileSettledRunMessages(
          current,
          detail.messages ?? [],
          localEchoIds,
        );
        if (!merged) return;
        convMessagesRef.current.set(conversationId, merged);
        if (activeIdRef.current === conversationId) setMessages(merged);
      } catch {
        // Keep the live echo transcript; reopening the chat refetches detail.
      }
    },
    [],
  );

  const subscribeToRun = useCallback(
    (runId: string, conversationId: string, after = 0) => {
      const already = activeRunSubscriptionsRef.current.get(runId);
      if (already) {
        if (activeIdRef.current === conversationId) {
          activeRunDetach.current = already;
          attachedViewRunId.current = runId;
        }
        return already;
      }
      let buffer = '';
      let reasoningBuffer = '';
      let currentTurnNumber = 0;
      let activeTurnEpoch = 1;
      let committedTurnEpoch = 0;
      let localRowCounter = 0;
      const localEchoIds = new Set<string>();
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
        activeRunSubscriptionsRef.current.delete(runId);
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
        void syncSettledTranscript(conversationId, localEchoIds);
      };

      const rawDetach = followRun(
        runId,
        {
          onEvent: (event) =>
            dispatchRunEvent(event as unknown as Record<string, unknown> & { type: string }, {
              onTurnStart: (turn) => {
                activeTurnEpoch += 1;
                currentTurnNumber = turn > 0 ? turn : currentTurnNumber + 1;
                buffer = '';
                reasoningBuffer = '';
                if (isForeground()) setRunLive({ content: '', reasoning: '' });
              },
              onDelta: (kind, text) => {
                if (kind === 'reasoning') reasoningBuffer += text;
                else buffer += text;
                if (isForeground()) setRunLive({ content: buffer, reasoning: reasoningBuffer });
              },
              onAssistant: (content, reasoning, toolCalls) => {
                // One persisted row per turn: a replayed assistant_message for the
                // same turn must not append a second bubble, and the next turn's
                // deltas must NOT start from this turn's text.
                const duplicateTurn = committedTurnEpoch === activeTurnEpoch;
                committedTurnEpoch = activeTurnEpoch;
                buffer = '';
                reasoningBuffer = '';
                if (duplicateTurn) {
                  if (isForeground()) setRunLive({ content: '', reasoning: '' });
                  return;
                }
                const rowId = `agent-reply-${runId}-${++localRowCounter}`;
                localEchoIds.add(rowId);
                const prevList = convMessagesRef.current.get(conversationId) ?? [];
                const row = {
                  id: rowId,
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
              },
              onPlanUpdated: (plan) => {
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
              },
              onToolResult: (result) => {
                if (result.callId) {
                  setRunApprovals((prev) =>
                    removeRunApprovals(prev, runId, (item) => item.callId === result.callId),
                  );
                }
                updateConvList(conversationId, (current) =>
                  upsertToolResultMessage(current, conversationId, {
                    callId: result.callId,
                    tool: result.tool,
                    ok: result.ok,
                    output: result.output,
                    artifact: result.artifact,
                  }),
                );
                scheduleHydrate();
              },
              onToolDenied: (result) => {
                if (result.callId) {
                  setRunApprovals((prev) =>
                    removeRunApprovals(prev, runId, (item) => item.callId === result.callId),
                  );
                }
                updateConvList(conversationId, (current) =>
                  upsertToolResultMessage(current, conversationId, {
                    callId: result.callId,
                    tool: result.tool,
                    ok: false,
                    output: translate('chat.piBlocked'),
                  }),
                );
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
      const rawFn = typeof rawDetach === 'function' ? rawDetach : () => {};
      let detached = false;
      detachStream = () => {
        if (detached) return;
        detached = true;
        activeRunSubscriptionsRef.current.delete(runId);
        subscriptionsRef.current.delete(detachStream);
        rawFn();
      };

      subscriptionsRef.current.add(detachStream);
      activeRunSubscriptionsRef.current.set(runId, detachStream);
      if (isForeground()) {
        activeRunDetach.current?.();
        activeRunDetach.current = detachStream;
        attachedViewRunId.current = runId;
      }
      void hydrateRunApprovals(runId);
      return detachStream;
    },
    [client, hydrateRunApprovals, refreshAgentState, reportInlineError, setRunIdForConversation, syncSettledTranscript, updateConvList],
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

  /** Unified server-run entry for every chat (project folder or rootless chat). */
  const startProjectRun = useCallback(
    async (
      conversationId: string,
      history: ChatMessage[],
      turnContext?: TurnContext,
    ): Promise<void> => {
      const rawRoot = turnContext?.toolRoot !== undefined ? turnContext.toolRoot : toolRoot;
      const root = typeof rawRoot === 'string' && rawRoot.trim() ? rawRoot : '';
      const s = turnContext?.settings ?? settings;
      const inst = turnContext?.instance !== undefined ? turnContext.instance : runningInstance;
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
      markStreamStart(conversationId);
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
      } finally {
        markStreamEnd(conversationId);
      }

      setRunIdForConversation(conversationId, runId);
      setResumableRun(null);
      void client.invalidateQueries({ queryKey: agentKeys.runs(conversationId) });

      if (activeIdRef.current === conversationId) {
        activeRunDetach.current?.();
        activeRunDetach.current = null;
        attachedViewRunId.current = null;
        setRunLive({ content: '', reasoning: '' });
      }
      subscribeToRun(runId, conversationId, 0);
    },
    [
      client,
      markStreamEnd,
      markStreamStart,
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
    async (attachments: PendingAttachment[], explicitText?: string) => {
      // Dead-instance guard: block BEFORE persisting the user row so a non-running
      // instance never swallows a user message with a fake ready state. A bound
      // model with no instance object at all may start via server residency.
      if (!runningInstance) {
        if (activeInstance && activeInstance.status !== 'running') {
          const message = translate('chat.instanceNotRunning');
          reportInlineError(activeId, message);
          toast.error(message);
          return;
        }
        if (!hasBoundModel) {
          const message = translate('chat.agentNeedsModel');
          reportInlineError(activeId, message);
          toast.error(message);
          return;
        }
      }

      let conversationId = activeId;
      let createdConversation: Conversation | null = null;
      if (!conversationId) {
        const created = await createConversation();
        if (!created) return;
        createdConversation = created;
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
            ? { attachments: attachments.map(({ name, content }) => ({ name, content })) }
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

      if (createdConversation) {
        return startProjectRun(conversationId, nextHistory, {
          settings: resolveChatSettings(createdConversation),
          toolRoot: createdConversation.tool_root ?? null,
          instance: runningInstance,
        });
      }
      return startProjectRun(conversationId, nextHistory);
    },
    [
      activeId,
      activeInstance,
      createConversation,
      dismissInlineError,
      draft,
      hasBoundModel,
      reportInlineError,
      runningInstance,
      startProjectRun,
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
        if (!inst && !boundModelAvailable({ model: s.model })) {
          const message = translate('chat.instanceNotRunning');
          reportInlineError(targetConversationId, message);
          toast.error(message);
          return;
        }
        const userMessage = await chatsApi.appendMessage(targetConversationId, {
          role: 'user',
          content: item.text,
          ...(item.attachments.length
            ? {
                attachments: item.attachments.map(({ name, content }) => ({
                  name,
                  content,
                })),
              }
            : {}),
        });
        const base = convMessagesRef.current.get(targetConversationId) ?? detail.messages ?? [];
        const nextHistory = updateConvList(targetConversationId, (current) => [
          ...(current.length ? current : base),
          ...(current.some((row) => row.id === userMessage.id) ? [] : [userMessage]),
        ]);
        await startProjectRun(targetConversationId, nextHistory, {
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
    [instanceList, reportInlineError, startProjectRun, updateConvList],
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
        // reflect the choice immediately, and the run/start path reads the same query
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
          reasoning: '',
        });
        const detail = await chatsApi.detail(activeId);
        const transcript = detail.messages ?? [];
        updateConvList(activeId, () => transcript);
        await startProjectRun(activeId, transcript);
      } catch (error) {
        toast.error(localizeBackendError(error instanceof Error ? error.message : error));
      }
    },
    [activeId, startProjectRun, updateConvList],
  );

  /** Regenerate the last assistant reply via a fresh server run on its prefix. */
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
      const lastUserRow = transcript[lastUser]!;
      await chatsApi.updateMessage(activeId, lastUserRow.id, {
        content: typeof lastUserRow.content === 'string' ? lastUserRow.content : '',
        truncate_after: true,
      });
      const prefix = transcript.slice(0, lastUser + 1);
      updateConvList(activeId, () => prefix);
      await startProjectRun(activeId, prefix);
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    }
  }, [activeId, startProjectRun, updateConvList]);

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
          live={{ content: runLive.content, reasoning: runLive.reasoning, toolCalls: [] }}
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
          liveElapsed={runElapsed}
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
          toolResults={EMPTY_TOOL_RESULTS}
          identity={identity}
          draft={draft}
          onDraftChange={setDraft}
          onSend={async (attachments) => {
            // A server run owns its own loop: in `queue` mode follow-ups queue behind
            // the active run; in `steer` mode the active run is cancelled first and
            // the new message starts immediately once the slot is released.
            const convKey = activeId ?? NEW_CHAT_INLINE_KEY;
            if (activeId && isConvBusy(activeId)) {
              if (config.data?.chat_queue_mode === 'steer') {
                const busyRunId = runIdsByConvRef.current[activeId];
                if (busyRunId) {
                  try {
                    await agentApi.cancel(busyRunId);
                    const deadline = Date.now() + 8000;
                    while (Date.now() < deadline) {
                      try {
                        const snap = await agentApi.getRun(busyRunId);
                        if (snap.status !== 'running') break;
                      } catch {
                        break;
                      }
                      await new Promise((resolve) => setTimeout(resolve, 100));
                    }
                  } catch (error) {
                    toast.error(localizeBackendError(error instanceof Error ? error.message : error));
                    return;
                  }
                }
                await send(attachments);
                return;
              }
              setQueuedByConv((current) => {
                const list = current[convKey] ?? [];
                if (list.length >= 8) return current;
                const item: QueuedTurnItem = {
                  text: draft.trim(),
                  attachments,
                  conversationId: activeId,
                };
                return { ...current, [convKey]: [...list, item] };
              });
              setDraft('');
              toast.info(translate('chat.queuedToast'));
              return;
            }
            await send(attachments);
          }}
          onStop={() => {
            if (!activeRunId) return;
            void agentApi
              .cancel(activeRunId)
              .catch((error: unknown) =>
                toast.error(
                  localizeBackendError(error instanceof Error ? error.message : error),
                ),
              );
          }}
          serverRunManaged={true}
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
          onOpenModel={() => setModelPickerOpen(true)}
          onDeleteMessage={async (message) => {
            if (!activeId) return;
            try {
              await chatsApi.deleteMessage(activeId, message.id);
              setMessages((current) => current.filter((item) => item.id !== message.id));
            } catch (error) {
              toast.error(localizeBackendError(error instanceof Error ? error.message : error));
            }
          }}
          onApproveTool={noopToolAction}
          onDenyTool={noopToolAction}
          permissionLevel={permissionLevel}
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
