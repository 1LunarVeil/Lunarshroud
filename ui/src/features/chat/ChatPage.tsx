import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'sonner';
import { createPortal } from 'react-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useUiStore } from '@/lib/stores/ui';
import { useHandoffStore } from '@/lib/stores/handoff';
import { useChatPresetHandoff } from '@/lib/stores/chatPreset';
import { translate, localizeBackendError } from '@/lib/i18n';
import { chatsApi, modelsApi, projectsApi, systemApi } from '@/lib/api';
import { pickPath } from '@/lib/api/client';
import type {
  ChatMessage,
  Conversation,
  Instance,
} from '@/lib/api/types';
import { ChatSidebarList } from '@/features/chat/ChatSidebarList';
import { ChatThread } from '@/features/chat/ChatThread';
import { ChatWorkspaceBanner } from '@/features/chat/ChatWorkspaceBanner';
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
  findRetryableRun,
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
import { applyPresetToConversationParams } from '@/features/chat/presetParams';
import {
  agentKeys,
  chatKeys,
  useAgentCacheStatus,
  useAgentNotifications,
  useAgentRuns,
  useChatInstances,
} from '@/features/chat/queries';
import { resolveInstanceChain, selectChatInstance } from '@/features/chat/instanceSelection';
import {
  boundModelAvailable,
  buildModelBindingUpdate,
  instanceMatchesBinding,
  libraryModelKey,
  sameModelPath,
  selectAgentRunTarget,
  selectChatRunInstance,
  type AgentRunInstanceSource,
  type ChatModelChoice,
} from '@/features/chat/agentRunTarget';
import { aggregateUnreadByConversation } from '@/features/chat/agentNotifications';
import { formatGibibytes } from '@/features/chat/agentCache';
import { AgentCacheBanner } from '@/components/chat/AgentCacheBanner';
import { Button } from '@/components/ui/Button';

/** Key in `inlineErrors` for a brand-new (not yet persisted) conversation. */
const NEW_CHAT_INLINE_KEY = '__new_chat__';
/**
 * Capped backoff for re-subscribing to a run whose event stream gave up while the
 * server run is still alive. A live connection resets the index.
 */
const RUN_RECONNECT_DELAYS_MS = [1000, 2000, 5000, 10000, 30000] as const;

/** Last path segment of a model path, for compact option labels. */
function modelFileName(path: string | null | undefined): string {
  if (typeof path !== 'string' || !path.trim()) return '';
  const parts = path.trim().split(/[\\/]/);
  return parts[parts.length - 1] || path;
}

/** The user-facing name of a running instance, falling back to its model file. */
function instanceLabel(instance: AgentRunInstanceSource & { name?: string | null }): string {
  return instance.name?.trim() || modelFileName(instance.model_path);
}

/** Per-conversation context override used when a queued turn drains to its own chat. */
interface TurnContext {
  settings?: ResolvedChatSettings;
  toolRoot?: string | null;
  instance?: Instance | null;
  /**
   * A newly typed user message for the backend to persist as part of starting
   * the run. Omitted for regenerate/edit/retry (the trailing persisted row is
   * adopted by the backend).
   */
  userMessage?: { content: string; attachments?: Array<{ name: string; content: string }> };
  /** Optimistic local row id replaced by the stored row / removed on failure. */
  pendingUserRowId?: string;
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
  /**
   * Project a **not-yet-persisted** new chat will be created in.
   *
   * The sidebar's "New chat" keeps the project context of the conversation the
   * user was just reading (see the handoff effect below): a project chat opened
   * from "aimisi" must not silently turn into a rootless plain chat on the next
   * "New chat" click — that is exactly how the reported test conversation ended
   * up with `project_id = null, tool_root = null`. The home banner names the
   * project and offers an explicit switch to a plain chat.
   */
  const [pendingProjectId, setPendingProjectId] = useState<string | null>(null);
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
  const [retryableRun, setRetryableRun] = useState<AgentRunSummary | null>(null);
  const [resumingRunId, setResumingRunId] = useState<string | null>(null);
  const [retryingRunId, setRetryingRunId] = useState<string | null>(null);
  const [modelLoadNotice, setModelLoadNotice] = useState<{
    phase: 'loading';
    model: string;
  } | null>(null);
  useEffect(() => {
    const runs = agentRuns.data?.runs ?? [];
    const resumable = findResumableRun(runs);
    setResumableRun(resumable);
    // A failed run without a durable boundary must not offer Resume (it would
    // answer 409); offer Retry instead — a fresh run on the existing transcript.
    setRetryableRun(resumable ? null : findRetryableRun(runs));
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
  /**
   * Synchronous mirrors of `settings` / `activeConversation`.
   *
   * Async handlers (a pill click waiting on `createConversation`, a model PATCH)
   * read these instead of the render closure. The old closure carried the
   * pre-creation factory defaults into the first pill PATCH and overwrote the
   * default preset the backend had just injected (audit D4-1). Every write to the
   * state also updates the ref before awaiting anything.
   */
  const settingsRef = useRef<ResolvedChatSettings>(settings);
  settingsRef.current = settings;
  /** The single in-flight `POST /api/chats`, so concurrent clicks share one conversation. */
  const creatingConversationRef = useRef<Promise<Conversation | null> | null>(null);
  /** Disambiguates optimistic user rows before the stored row comes back. */
  const pendingUserRowCounter = useRef(0);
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
  const activeConversationRef = useRef<Conversation | null>(activeConversation);
  activeConversationRef.current = activeConversation;
  /**
   * Immediate per-conversation model switch state.
   *
   * The switch is a PATCH of `instance_id`/`model`/`model_key`, not a new run
   * setting: the conversation row is the authority every later run reads. While
   * the PATCH is in flight, `modelBindingPromiseRef` is awaited by `send` so a
   * message sent right after picking a model cannot be answered by the previous
   * binding (the page re-reads the conversation before starting a run).
   */
  const [modelBindingSaving, setModelBindingSaving] = useState(false);
  const modelBindingPromiseRef = useRef<Promise<void> | null>(null);
  /**
   * Project list for the workspace banner. Shares `['projects']` with the sidebar
   * so a create/rename/delete there repaints the banner from the same cache.
   */
  const projectsQuery = useQuery({
    queryKey: ['projects'],
    queryFn: async () => {
      if (typeof projectsApi?.list !== 'function') return { projects: [] };
      return projectsApi.list();
    },
    staleTime: 15_000,
    enabled: Boolean(activeId ? activeConversation?.project_id : pendingProjectId),
  });
  /**
   * Chat models available to bind on demand from the conversation's model
   * switcher. `withManifest` supplies the manifest `model_key` so the switch
   * writes the same identity a launched instance would carry; capability flags
   * keep mmproj/draft companions out of the list (they are not chat models).
   */
  const modelLibrary = useQuery({
    queryKey: ['models', 'scan', 'conversation-binding'],
    queryFn: async () => {
      if (typeof modelsApi?.scan !== 'function') return { directory: '', models: [] };
      return modelsApi.scan(undefined, true, true);
    },
    enabled: Boolean(activeId),
    staleTime: 60_000,
    retry: false,
  });
  const currentConversation =
    activeConversation && activeConversation.id === activeId ? activeConversation : null;
  const contextProjectId = activeId
    ? (currentConversation?.project_id ?? null)
    : pendingProjectId;
  const contextProject = contextProjectId
    ? ((projectsQuery.data?.projects ?? []).find((project) => project.id === contextProjectId) ??
      null)
    : null;
  /**
   * `tool_root` is the folder the run actually receives; fall back to the project's
   * working folder while a freshly created chat's detail is still in flight.
   */
  const contextWorkspace = activeId
    ? (currentConversation?.tool_root ?? contextProject?.working_folder ?? null)
    : (contextProject?.working_folder ?? null);
  /**
   * The consent dial, read from config and **frozen for this render pass**.
   *
   * It decides, per call, whether an approval card appears at all: `request` asks
   * for every write and command, `delegate` only about risky ones, `auto`/`full`
   * never ask (`full` additionally lifts the folder boundary, which the backend
   * enforces). Before this the chat page ignored the setting entirely, so picking
   * a level in Settings changed nothing a user could observe.
   *
   * `web_search` / `web_fetch` run silently by default through the separate
   * `web_tools_auto_approve` switch; `requiresApproval` mirrors the strict mode
   * when that switch is off.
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

  /**
   * Switch **this conversation's** model binding and persist it immediately.
   *
   * This is the one operation the old page lacked: launching another model only
   * moved the page's active instance (or opened the parameter editor), while the
   * conversation row kept its original `instance_id`/`model`/`model_key`. Every
   * later run is built from the conversation row (and the backend also treats it
   * as authoritative), so without this PATCH the old model kept answering.
   */
  const switchConversationModel = useCallback(
    (conversationId: string, choice: ChatModelChoice): Promise<void> => {
      if (modelBindingPromiseRef.current) return modelBindingPromiseRef.current;
      const label =
        choice.kind === 'instance' ? instanceLabel(choice.instance) : modelFileName(choice.model);
      const run = (async () => {
        setModelBindingSaving(true);
        try {
          const updated = await chatsApi.update(conversationId, buildModelBindingUpdate(choice));
          // The user's explicit pick outranks a launch handoff parked in the store.
          clearLaunchTarget();
          if (activeIdRef.current === conversationId) {
            const resolved = resolveChatSettings(updated);
            settingsRef.current = resolved;
            setSettings(resolved);
            activeConversationRef.current = updated;
            setActiveConversation(updated);
          }
          void client.invalidateQueries({ queryKey: ['chats'] });
          toast.success(translate('chat.modelSwitched', { model: label }));
        } catch (error) {
          toast.error(localizeBackendError(error instanceof Error ? error.message : error));
        } finally {
          setModelBindingSaving(false);
        }
      })();
      modelBindingPromiseRef.current = run;
      // `run` never rejects (the catch above reports it); this only clears the
      // in-flight marker so the next switch is accepted.
      void run.finally(() => {
        if (modelBindingPromiseRef.current === run) modelBindingPromiseRef.current = null;
      });
      return run;
    },
    [clearLaunchTarget, client],
  );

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
  /**
   * The bound instance is still loading (spawned, waiting for llama-server `/health`).
   *
   * The composer must stay disabled until it is actually `running`, but the page
   * must say why: showing the "no instance" empty state during a normal load is
   * what made users think the launch had failed and hunt for a pill to click.
   */
  const startingInstance = activeInstance && activeInstance.status === 'starting' ? activeInstance : null;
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

  /*
   * The conversation's model switcher (rendered above the transcript).
   *
   * Options are exactly the two things a run can target:
   *  1. a **running chat instance** (`serves_chat`, status `running`), which binds
   *     that instance id plus its path/key, and
   *  2. a **library model** not currently running, which clears `instance_id` and
   *     leaves only `model`/`model_key` so residency acquires it on the next send.
   * The top-bar Ctrl+L picker still only routes to the parameter page; this is the
   * control that changes which model the *open conversation* will use.
   */
  const libraryModels = useMemo(
    () =>
      (modelLibrary.data?.models ?? []).filter(
        (entry) => !entry.capabilities?.is_mmproj && !entry.capabilities?.is_draft,
      ),
    [modelLibrary.data],
  );
  const runningChatInstances = useMemo(
    () =>
      instanceList.filter(
        (instance) => instance.status === 'running' && instance.serves_chat !== false,
      ),
    [instanceList],
  );
  /** Library entries not already represented by a running instance. */
  const libraryModelsForBinding = useMemo(
    () =>
      libraryModels.filter(
        (entry) =>
          !runningChatInstances.some((instance) =>
            instanceMatchesBinding(instance, {
              model: entry.path,
              modelKey: libraryModelKey(entry.path, entry.manifest?.model_key),
            }),
          ),
      ),
    [libraryModels, runningChatInstances],
  );
  const currentModelBinding = useMemo(
    () => ({ model: settings.model, modelKey: settings.modelKey }),
    [settings.model, settings.modelKey],
  );
  /**
   * The instance that represents the conversation's current binding, if any.
   * Prefers the bound id (it may still be `starting`), then any running instance
   * that demonstrably matches the bound path/key.
   */
  const currentBoundInstance = useMemo(() => {
    if (settings.instanceId) {
      // Follow the restart chain: the conversation keeps the id it was created
      // with while a restarted instance lives under a new id (audit D-01).
      const tail = resolveInstanceChain(instanceList, settings.instanceId);
      const byId =
        tail && (!settings.model || instanceMatchesBinding(tail, currentModelBinding))
          ? tail
          : null;
      if (byId) return byId;
    }
    if (!settings.model) return null;
    return (
      instanceList.find(
        (instance) =>
          instance.status === 'running' &&
          instance.serves_chat !== false &&
          instanceMatchesBinding(instance, currentModelBinding),
      ) ?? null
    );
  }, [instanceList, currentModelBinding, settings.instanceId, settings.model]);
  const currentModelSelectValue = useMemo(() => {
    if (settings.model) {
      if (settings.instanceId) {
        const tail = resolveInstanceChain(runningChatInstances, settings.instanceId);
        const running =
          tail && instanceMatchesBinding(tail, currentModelBinding) ? tail : null;
        if (running) return `instance:${running.id}`;
      }
      return `model:${settings.model}`;
    }
    const legacy = resolveInstanceChain(runningChatInstances, settings.instanceId);
    return legacy ? `instance:${legacy.id}` : '';
  }, [
    currentModelBinding,
    runningChatInstances,
    settings.instanceId,
    settings.model,
  ]);
  const libraryModelOptions = useMemo(() => {
    const options = libraryModelsForBinding.map((entry) => ({
      path: entry.path,
      modelKey: libraryModelKey(entry.path, entry.manifest?.model_key),
      name: modelFileName(entry.path),
    }));
    // A binding to a stopped model that no longer appears in the scan still needs
    // an option so the controlled select can show what the conversation uses.
    if (
      currentModelSelectValue === `model:${settings.model ?? ''}` &&
      settings.model &&
      !options.some((option) => sameModelPath(option.path, settings.model))
    ) {
      options.unshift({
        path: settings.model,
        modelKey: settings.modelKey ?? '',
        name: modelFileName(settings.model),
      });
    }
    return options;
  }, [currentModelSelectValue, libraryModelsForBinding, settings.model, settings.modelKey]);
  const modelBindingSource = settings.model
    ? currentBoundInstance?.status === 'running'
      ? translate('chat.modelSourceRunning', { name: instanceLabel(currentBoundInstance) })
      : currentBoundInstance?.status === 'starting'
        ? translate('chat.modelSourceStarting', { name: instanceLabel(currentBoundInstance) })
        : translate('chat.modelSourceOnDemand')
    : currentBoundInstance
      ? translate('chat.modelSourceRunning', { name: instanceLabel(currentBoundInstance) })
      : translate('chat.modelSourceUnbound');
  const modelSwitchBlocked =
    Boolean(activeId) &&
    (activeRunId !== null || runningConvIds.has(activeId ?? '') || resumingRunId !== null);
  const residencyLoadingOff =
    config.data !== undefined && Number(config.data.resident_max) <= 0;
  const showModelSwitcher = Boolean(activeId && currentConversation);

  /**
   * Light safety net for on-demand (residency) loads: while a conversation binds a
   * model but no instance is running yet, refresh the instance list every 2.5 s so
   * a model the Agent loaded behind the scenes appears without any user click.
   * (`onModelLoaded` also invalidates; this covers a missed event.)
   */
  const waitingForAgentModel = agentModelReady && !runningInstance;
  useEffect(() => {
    if (!waitingForAgentModel) return;
    const timer = setInterval(() => {
      if (document.visibilityState === 'visible') {
        void client.invalidateQueries({ queryKey: chatKeys.instances() });
      }
    }, 2500);
    return () => clearInterval(timer);
  }, [waitingForAgentModel, client]);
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
   * 端点、tavily 需 key、bing 等内置源免端点），判定与后端 `gate_reason()` 同源。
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
      const resolvedDetail = resolveChatSettings(detail);
      settingsRef.current = resolvedDetail;
      setSettings(resolvedDetail);
      activeConversationRef.current = detail;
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
    if (activeId) {
      // Selecting a real conversation leaves the new-chat draft state; its project
      // context now comes from the conversation row, not from a pending id.
      setPendingProjectId(null);
      void loadConversation(activeId);
    }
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
    /*
      **"New chat" keeps the project context of what is on screen.**

      A project chat is an Agent workspace session; pressing the sidebar's top
      "New chat" while reading one must not drop the user into a rootless plain
      chat without saying so. The source conversation is read from state rather
      than guessed: if the detail is still loading it is null, and the banner
      truthfully says "plain chat" instead of inheriting a stale project. The home
      banner names the project + working folder and offers "use a plain chat".
    */
    const source =
      activeConversation && activeConversation.id === activeId ? activeConversation : null;
    setPendingProjectId(source?.project_id ?? null);
    setActiveId(null);
    activeIdRef.current = null;
    convMessagesRef.current.set(NEW_CHAT_INLINE_KEY, []);
    setMessages([]);
    setDraft('');
    setToolRoot(null);
    const freshSettings = resolveChatSettings(null);
    settingsRef.current = freshSettings;
    setSettings(freshSettings);
    activeConversationRef.current = null;
    setActiveConversation(null);
    composerRef.current?.focus();
  }, [newChatRequested, takeNewChat, activeConversation, activeId]);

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
      // A pill click while the preset's create is still in flight must join that
      // request instead of starting a second conversation (audit D4-3): two POSTs
      // meant two rows, the preset on the first, and the user left on the second.
      if (creatingConversationRef.current) return creatingConversationRef.current;
      const run = (async (): Promise<Conversation | null> => {
      /*
        A preset chosen from the sidebar while no conversation is open parks its
        payload in the one-shot handoff. It must be sent **explicitly** here: the
        backend only injects the default preset/global defaults when the create
        body has no `params`, and an explicitly chosen preset has to win over that
        default. With no pending preset we omit `params` entirely so the backend's
        default inheritance is the single source of truth for a fresh chat.
      */
      const pendingPreset = useChatPresetHandoff.getState().takePreset();
      const presetParams = pendingPreset
        ? applyPresetToConversationParams({}, pendingPreset)
        : null;
      try {
        const conversation = await chatsApi.create({
          title: '',
          instance_id: activeInstance?.id ?? null,
          model: activeInstance?.model_path ?? null,
          model_key: activeInstance?.model_key ?? null,
          ...(projectId ? { project_id: projectId } : {}),
          ...(presetParams ? { params: presetParams } : {}),
        });
        // The sidebar reads its own query; without this the brand-new conversation
        // exists on the server and the sidebar still says "No conversations yet"
        // until a navigation happens to refetch. `useCreateConversation` already
        // does this — this path creates directly, so it has to do the same. The
        // key carries the limit, so invalidate by the shared prefix.
        void client.invalidateQueries({ queryKey: ['chats'] });
        // The project's conversation count and the workspace banner both read this.
        void client.invalidateQueries({ queryKey: ['projects'] });
        setPendingProjectId(null);
        setActiveId(conversation.id);
        activeIdRef.current = conversation.id;
        convMessagesRef.current.set(conversation.id, []);
        setMessages([]);
        const resolvedConversation = resolveChatSettings(conversation);
        settingsRef.current = resolvedConversation;
        setSettings(resolvedConversation);
        // The created chat may carry an inherited root; keeping the previous
        // conversation's would make `tool_root` disagree with what the backend
        // just stored for this one.
        setToolRoot(conversation.tool_root ?? null);
        activeConversationRef.current = conversation;
        setActiveConversation(conversation);
        setResumableRun(null);
        composerRef.current?.focus();
        return conversation;
      } catch (error) {
        // The handoff was consumed and this attempt failed: abandon it. Re-queueing
        // the preset made the next unrelated chat/pill silently inherit it (D4-6);
        // the user can pick the preset again when they retry.
        toast.error(localizeBackendError(error instanceof Error ? error.message : error));
        return null;
      }
      })();
      creatingConversationRef.current = run;
      void run.finally(() => {
        if (creatingConversationRef.current === run) creatingConversationRef.current = null;
      });
      return run;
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
   * - `web_search` / `web_fetch` are the app's only network egress. Read-only
   *   retrieval runs silently by default; strict mode (`web_tools_auto_approve=false`)
   *   asks every time and must not accept a standing grant.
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
    (
      runId: string,
      conversationId: string,
      after = 0,
      partial: { content?: string; reasoning?: string } = {},
    ) => {
      const already = activeRunSubscriptionsRef.current.get(runId);
      if (already) {
        if (activeIdRef.current === conversationId) {
          activeRunDetach.current = already;
          attachedViewRunId.current = runId;
        }
        return already;
      }
      // A reloaded page re-subscribes at `after=last_seq`, so the deltas already
      // streamed are not replayed. Seed the buffers from the run's in-flight
      // snapshot; otherwise the prefix stays missing until the final message, and
      // new deltas would start a visibly truncated answer (audit D9-4).
      let buffer = partial.content ?? '';
      let reasoningBuffer = partial.reasoning ?? '';
      if (buffer || reasoningBuffer) {
        setRunLive({ content: buffer, reasoning: reasoningBuffer });
      }
      let currentTurnNumber = 0;
      let activeTurnEpoch = 1;
      let committedTurnEpoch = 0;
      let localRowCounter = 0;
      const localEchoIds = new Set<string>();
      let ended = false;
      let detachStream: () => void = () => {};
      let hydrateTimer: ReturnType<typeof setTimeout> | null = null;
      /**
       * Bounded reconnection after the SSE transport gives up.
       *
       * `followEventStream` retries three *consecutive* failures itself and resets
       * that budget whenever a connection delivered events. When it still reports
       * a transport error while the server run is alive, the old code left a dead
       * subscription in the map and only toasted (audit D9-1): approvals after that
       * point never reached the page. This subscription keeps its buffers and
       * cursor and reconnects with capped backoff, polling approvals meanwhile.
       */
      let lastCursor = after;
      let reconnectAttempt = 0;
      let unknownSnapshotAttempts = 0;
      let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
      let approvalPollTimer: ReturnType<typeof setInterval> | null = null;
      let rawFn: (() => void) | null = null;
      let detached = false;
      let reconnectingNotice = false;
      const clearReconnectTimers = () => {
        if (reconnectTimer !== null) {
          clearTimeout(reconnectTimer);
          reconnectTimer = null;
        }
        if (approvalPollTimer !== null) {
          clearInterval(approvalPollTimer);
          approvalPollTimer = null;
        }
      };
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
        clearReconnectTimers();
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

      const startFollowing = (afterCursor: number) => {
        rawFn?.();
        const rawDetach = followRun(
          runId,
          {
          onEvent: (event) => {
            if (typeof event.seq === 'number' && Number.isFinite(event.seq)) {
              lastCursor = event.seq;
            }
            // A live connection again: reset the reconnect budget, stop the
            // approval fallback poll and clear the "reconnecting" notice.
            if (reconnectAttempt > 0) reconnectAttempt = 0;
            if (approvalPollTimer !== null) {
              clearInterval(approvalPollTimer);
              approvalPollTimer = null;
            }
            if (reconnectingNotice) {
              reconnectingNotice = false;
              dismissInlineError(conversationId);
            }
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
            });
          },
          onEnd: (status) => settleRun(status),
          onTransportError: (message) => {
            if (ended) return;
            void hydrateRunApprovals(runId).then((snap) => {
              if (ended) return;
              if (snap && snap.status !== 'running') {
                // The run reached a terminal state while the stream was down.
                settleRun(snap.status);
                const reason = snap.error
                  ? localizeBackendError(String(snap.error))
                  : localizeBackendError(message);
                reportInlineError(conversationId, reason);
                if (isForeground()) toast.error(localizeBackendError(message));
                return;
              }
              if (!snap) {
                // Snapshot unreadable: the backend may be restarting. Give it a
                // bounded number of reconnect attempts before declaring failure.
                unknownSnapshotAttempts += 1;
                if (unknownSnapshotAttempts > 5) {
                  settleRun('failed');
                  reportInlineError(conversationId, localizeBackendError(message));
                  if (isForeground()) toast.error(localizeBackendError(message));
                  return;
                }
              } else {
                unknownSnapshotAttempts = 0;
              }
              /*
                The server run is still alive (or its state is temporarily
                unreadable). Keep the Stop button and approvals visible, show a
                reconnecting notice, re-subscribe from the last cursor with capped
                backoff, and poll approvals meanwhile so a pending approval is never
                silently lost. The old code only returned here and left a dead
                subscription in the map (audit D9-1).
              */
              reconnectingNotice = true;
              reportInlineError(conversationId, translate('chat.agentReconnecting'));
              const delay =
                RUN_RECONNECT_DELAYS_MS[
                  Math.min(reconnectAttempt, RUN_RECONNECT_DELAYS_MS.length - 1)
                ]!;
              reconnectAttempt += 1;
              if (reconnectTimer !== null) clearTimeout(reconnectTimer);
              reconnectTimer = setTimeout(() => {
                reconnectTimer = null;
                if (ended) return;
                void hydrateRunApprovals(runId);
                startFollowing(lastCursor);
              }, delay);
              if (approvalPollTimer === null) {
                approvalPollTimer = setInterval(() => {
                  if (!ended) void hydrateRunApprovals(runId);
                }, 3000);
              }
            });
          },
          onReconnect: () => {
            void hydrateRunApprovals(runId);
          },
          },
          { after: afterCursor },
        );
        rawFn = typeof rawDetach === 'function' ? rawDetach : () => {};
      };
      detachStream = () => {
        if (detached) return;
        detached = true;
        clearReconnectTimers();
        if (hydrateTimer !== null) {
          clearTimeout(hydrateTimer);
          hydrateTimer = null;
        }
        activeRunSubscriptionsRef.current.delete(runId);
        subscriptionsRef.current.delete(detachStream);
        rawFn?.();
        rawFn = null;
      };

      startFollowing(after);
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
    [client, dismissInlineError, hydrateRunApprovals, refreshAgentState, reportInlineError, setRunIdForConversation, syncSettledTranscript, updateConvList],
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
        setRunLive({
          content: live.partial_content ?? '',
          reasoning: live.partial_reasoning ?? '',
        });
        if (Array.isArray(live.pending_approvals)) {
          setRunApprovals((prev) =>
            replaceRunApprovalItems(prev, live.id, live.pending_approvals ?? []),
          );
        }
        subscribeToRun(live.id, conversationId, live.last_seq, {
          content: live.partial_content ?? '',
          reasoning: live.partial_reasoning ?? '',
        });
      } catch {
        // Re-attaching is a convenience; a failed read never breaks the transcript.
      }
    },
    [hydrateRunApprovals, setRunIdForConversation, subscribeToRun],
  );
  attachRunRef.current = attachExistingRun;

  /**
   * Drop page state for a conversation that no longer exists.
   *
   * Used when the sidebar deletes/clears the active chat and as the fallback
   * after a "conversation not found" response. It returns to a clean new-chat
   * state and clears the view's run/subscription state so the next send creates
   * a fresh conversation instead of answering 404 against a ghost id (D9-3).
   */
  const clearActiveConversation = useCallback(
    (removedId?: string) => {
      const id = removedId ?? activeIdRef.current;
      if (!id) return;
      if (activeIdRef.current && activeIdRef.current !== id) return;
      activeRunDetach.current?.();
      activeRunDetach.current = null;
      attachedViewRunId.current = null;
      if (runIdsByConvRef.current[id]) setRunIdForConversation(id, null);
      setRunApprovals((prev) => clearRunApprovalItems(prev, id));
      setRunLive({ content: '', reasoning: '' });
      setModelLoadNotice(null);
      setResumableRun(null);
      setRetryableRun(null);
      setQueuedByConv((current) => {
        if (!(id in current)) return current;
        const next = { ...current };
        delete next[id];
        return next;
      });
      loadGate.current.cancel();
      setActiveId(null);
      activeIdRef.current = null;
      activeConversationRef.current = null;
      setActiveConversation(null);
      convMessagesRef.current.delete(id);
      setMessages([]);
      const fresh = resolveChatSettings(null);
      settingsRef.current = fresh;
      setSettings(fresh);
      setToolRoot(null);
      setPendingProjectId(null);
      setDraft('');
    },
    [setRunIdForConversation],
  );

  /** Unified server-run entry for every chat (project folder or rootless chat). */
  const startProjectRun = useCallback(
    async (
      conversationId: string,
      history: ChatMessage[],
      turnContext?: TurnContext,
    ): Promise<{ ok: boolean; conversationGone?: boolean }> => {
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
        return { ok: false };
      }

      let runId: string;
      let storedUserMessage: ChatMessage | null = null;
      markStreamStart(conversationId);
      try {
        const started = await agentApi.start({
          conversationId,
          ...(target.instanceId ? { instanceId: target.instanceId } : {}),
          ...(target.model ? { model: target.model } : {}),
          ...(target.modelKey ? { modelKey: target.modelKey } : {}),
          root,
          messages: toRunMessages(history),
          ...(turnContext?.userMessage ? { userMessage: turnContext.userMessage } : {}),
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
        storedUserMessage = started.user_message ?? null;
      } catch (error) {
        const rawMessage = error instanceof Error ? error.message : String(error);
        const conversationGone = /conversation not found/i.test(rawMessage);
        const message = localizeBackendError(rawMessage);
        reportInlineError(conversationId, message);
        toast.error(message);
        return { ok: false, ...(conversationGone ? { conversationGone: true } : {}) };
      } finally {
        markStreamEnd(conversationId);
      }

      // The backend persisted the user row itself and returned the stored row:
      // swap it in for the optimistic echo, or drop the echo when an older
      // backend did not return one (the transcript refetch below settles it).
      if (turnContext?.pendingUserRowId) {
        const pendingId = turnContext.pendingUserRowId;
        const stored = storedUserMessage;
        if (stored && stored.id !== undefined && stored.id !== null) {
          updateConvList(conversationId, (current) =>
            current.map((row) => (row.id === pendingId ? { ...row, ...stored } : row)),
          );
        }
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
      return { ok: true };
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
      updateConvList,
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

  /**
   * Retry a failed run that has no durable transcript to resume.
   *
   * Never calls `/resume` (which answers 409 for `last_message_id === null`).
   * Re-sends the existing transcript as a brand-new run: the trailing persisted
   * user message is adopted by the backend, so no duplicate user bubble appears.
   */
  const retryRun = useCallback(async () => {
    if (!retryableRun || retryingRunId !== null || activeRunId !== null) return;
    const run = retryableRun;
    const conversationId = run.conversation_id;
    if (activeIdRef.current !== conversationId) return;
    setRetryingRunId(run.id);
    try {
      const detail = await chatsApi.detail(conversationId);
      const transcript = detail.messages ?? [];
      if (!transcript.some((row) => row.role === 'user')) {
        toast.error(translate('chat.agentRetryNoMessage'));
        return;
      }
      const s = resolveChatSettings(detail);
      const inst = selectChatRunInstance(
        instanceList,
        { model: s.model, modelKey: s.modelKey },
        s.instanceId,
      );
      updateConvList(conversationId, () => transcript);
      const result = await startProjectRun(conversationId, transcript, {
        settings: s,
        toolRoot: detail.tool_root ?? null,
        instance: inst,
      });
      if (result.ok) setRetryableRun(null);
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
      void client.invalidateQueries({ queryKey: agentKeys.runs(conversationId) });
    } finally {
      setRetryingRunId(null);
    }
  }, [
    activeRunId,
    client,
    instanceList,
    retryableRun,
    retryingRunId,
    startProjectRun,
    updateConvList,
  ]);

  const send = useCallback(
    async (attachments: PendingAttachment[], explicitText?: string) => {
      // A message sent in the same breath as a model pick must not race the
      // binding PATCH: wait for it, then resolve the run from the freshly
      // persisted conversation row below.
      if (modelBindingPromiseRef.current) {
        await modelBindingPromiseRef.current;
      }
      // Dead-instance guard: block BEFORE persisting the user row so a non-running
      // instance never swallows a user message with a fake ready state. A bound
      // model with no instance object at all may start via server residency.
      if (!runningInstance) {
        // A `starting` instance only blocks when it is the conversation's own
        // bound instance. An unrelated instance that happens to be starting (the
        // first row of the list) must not override a bound model that residency
        // can acquire, or a switch to a stopped model would be blocked by an
        // unrelated startup.
        const boundToActive = Boolean(
          activeInstance && settingsRef.current.instanceId === activeInstance.id,
        );
        if (
          activeInstance &&
          activeInstance.status !== 'running' &&
          (!hasBoundModel || boundToActive)
        ) {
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
        // A pending project comes from the "New chat while reading a project chat"
        // handoff; the plain-chat "+" clears it explicitly.
        const created = await createConversation(pendingProjectId);
        if (!created) return;
        createdConversation = created;
        conversationId = created.id;
        activeIdRef.current = created.id;
      }

      const text = (explicitText ?? draft).trim();
      const attached = attachments.length
        ? attachments.map(({ name, content }) => ({ name, content }))
        : [];
      const attachedRows = attachments.map(({ name, content, size }) => ({ name, content, size }));
      setDraft('');

      /*
        The backend persists the user message as part of `POST /api/agent/runs`
        (`user_message`), validates first and rolls back if the run cannot start.
        Pre-writing it here left an orphan user row when the start failed and let
        the next send replay two user turns (audit D-03/D-06). The echo below is
        page state only; `startProjectRun` swaps in the stored row.
      */
      pendingUserRowCounter.current += 1;
      const pendingUserRowId = `agent-user-${Date.now()}-${pendingUserRowCounter.current}`;
      const optimisticRow: ChatMessage = {
        id: pendingUserRowId,
        conversation_id: conversationId,
        role: 'user',
        content: text,
        reasoning: '',
        tool_call_id: null,
        stats: {},
        created_at: Date.now(),
        attachments: attachedRows,
      };
      const runUserMessage = attached.length
        ? { content: text, attachments: attached }
        : { content: text };
      dismissInlineError(conversationId);
      const nextHistory = updateConvList(conversationId, (current) =>
        appendUniqueMessage(current, optimisticRow),
      );
      const rollbackSend = () => {
        updateConvList(conversationId, (current) =>
          current.filter((row) => row.id !== pendingUserRowId),
        );
        setDraft((current) => current || text);
      };

      if (createdConversation) {
        const createdSettings = resolveChatSettings(createdConversation);
        const result = await startProjectRun(conversationId, nextHistory, {
          settings: createdSettings,
          toolRoot: createdConversation.tool_root ?? null,
          instance: selectChatRunInstance(
            instanceList,
            { model: createdSettings.model, modelKey: createdSettings.modelKey },
            createdConversation.instance_id,
          ),
          userMessage: runUserMessage,
          pendingUserRowId,
        });
        if (!result.ok) rollbackSend();
        return;
      }
      /*
        **Resolve the folder from the conversation row, not from page state.**

        `toolRoot` is a view-state copy updated by the async `loadConversation`
        effect. Sending right after clicking a project chat (or after a reload)
        could beat that effect and start the run with the *previous* chat's root —
        or none at all — so the model answered "I have no filesystem access" while
        the sidebar said "project". One read of the persisted row makes the run's
        root agree with what the backend just stored as `tool_root`.
      */
      let runRoot: string | null =
        currentConversation?.id === conversationId ? (currentConversation.tool_root ?? null) : null;
      let runSettings = settingsRef.current;
      try {
        const latest = await chatsApi.detail(conversationId);
        runRoot = latest.tool_root ?? null;
        runSettings = resolveChatSettings(latest);
        if (activeIdRef.current === conversationId) {
          setToolRoot(runRoot);
          activeConversationRef.current = latest;
          setActiveConversation(latest);
          // Keep the page's binding view in step with the persisted row: a switch
          // made in another window (or just before this send) must show here too.
          settingsRef.current = runSettings;
          setSettings(runSettings);
        }
      } catch {
        // Keep the values derived above; the run route still falls back to the
        // conversation's stored `tool_root` server-side.
      }
      // Resolve the instance from the **persisted** binding, not from the render
      // that created this callback: when the send awaited an in-flight model
      // switch, the closure's `runningInstance` still names the previous model.
      // `selectAgentRunTarget` then drops any instance that does not match the
      // new binding, so a mismatched id is never sent.
      const runInstance = selectChatRunInstance(
        instanceList,
        { model: runSettings.model, modelKey: runSettings.modelKey },
        runSettings.instanceId,
      );
      const result = await startProjectRun(conversationId, nextHistory, {
        settings: runSettings,
        toolRoot: runRoot,
        instance: runInstance,
        userMessage: runUserMessage,
        pendingUserRowId,
      });
      if (!result.ok) {
        rollbackSend();
        if (result.conversationGone) {
          clearActiveConversation(conversationId);
          toast.info(translate('chat.conversationGone'));
        }
      }
    },
    [
      activeId,
      activeInstance,
      clearActiveConversation,
      createConversation,
      currentConversation,
      dismissInlineError,
      draft,
      hasBoundModel,
      instanceList,
      pendingProjectId,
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
        /*
          Never grab "the first running instance": a queued item belongs to a
          conversation with its own model binding, and answering it with another
          model silently wrote that model's reply into the history (audit D-05).
          Prefer the bound instance's restart-chain tail; otherwise a running chat
          instance that demonstrably matches the bound path/key. With no match the
          request carries only the binding so the backend's residency resolves it.
        */
        const inst = selectChatRunInstance(
          instanceList,
          { model: s.model, modelKey: s.modelKey },
          s.instanceId,
        );
        if (!inst && !boundModelAvailable({ model: s.model })) {
          const message = translate('chat.instanceNotRunning');
          reportInlineError(targetConversationId, message);
          toast.error(message);
          return;
        }
        const base = convMessagesRef.current.get(targetConversationId) ?? detail.messages ?? [];
        const attached = item.attachments.map(({ name, content }) => ({ name, content }));
        const attachedRows = item.attachments.map(({ name, content, size }) => ({
          name,
          content,
          size,
        }));
        pendingUserRowCounter.current += 1;
        const pendingUserRowId = `agent-user-${Date.now()}-${pendingUserRowCounter.current}`;
        const optimisticRow: ChatMessage = {
          id: pendingUserRowId,
          conversation_id: targetConversationId,
          role: 'user',
          content: item.text,
          reasoning: '',
          tool_call_id: null,
          stats: {},
          created_at: Date.now(),
          attachments: attachedRows,
        };
        const nextHistory = updateConvList(targetConversationId, (current) => [
          ...(current.length ? current : base),
          optimisticRow,
        ]);
        const result = await startProjectRun(targetConversationId, nextHistory, {
          settings: s,
          toolRoot: root,
          instance: inst,
          userMessage: attached.length
            ? { content: item.text, attachments: attached }
            : { content: item.text },
          pendingUserRowId,
        });
        if (!result.ok) {
          updateConvList(targetConversationId, (current) =>
            current.filter((row) => row.id !== pendingUserRowId),
          );
        }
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
      const targetId = explicitId ?? activeIdRef.current;
      if (!targetId) {
        toast.error(translate('chat.toolNeedConversation'));
        return;
      }
      /*
        Base the merge on the **latest** settings, never on this render's closure.
        The old code read `settings.params` here after awaiting `ensureConversation`;
        for a new chat that closure still held the factory defaults, so the PATCH
        wiped the default preset's system prompt / seed / temperature / max_tokens
        the backend had just injected (audit D4-1). `settingsRef` is updated
        synchronously by `createConversation` before this runs.
      */
      const base = settingsRef.current;
      const mergedLocalParams = applyParamChanges(base.params, changes);
      const merged: Record<string, unknown> = { ...mergedLocalParams };
      if (base.systemPrompt.trim()) merged.system = base.systemPrompt;
      else delete merged.system;
      merged.thinking = base.thinking;
      const nextSettings: ResolvedChatSettings = { ...base, params: mergedLocalParams };
      settingsRef.current = nextSettings;
      setSettings((current) =>
        current === base ? nextSettings : { ...current, params: mergedLocalParams },
      );
      setActiveConversation((current) =>
        current && current.id === targetId
          ? (() => {
              const nextConversation = {
                ...current,
                params: applyParamChanges(current.params, changes),
              };
              activeConversationRef.current = nextConversation;
              return nextConversation;
            })()
          : current,
      );
      try {
        await chatsApi.update(targetId, { params: merged });
      } catch (error) {
        toast.error(localizeBackendError(error instanceof Error ? error.message : error));
        void loadConversation(targetId);
      }
    },
    [loadConversation],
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
      const targetId = explicitId ?? activeIdRef.current;
      if (!targetId) {
        toast.error(translate('chat.toolNeedConversation'));
        return;
      }
      const next = normalizeKnowledgeIds(ids);
      const primary = primaryKnowledgeBaseId(next);
      settingsRef.current = { ...settingsRef.current, knowledgeBaseIds: next };
      setSettings((current) => ({ ...current, knowledgeBaseIds: next }));
      setActiveConversation((current) =>
        current && current.id === targetId
          ? (() => {
              const nextConversation = {
                ...current,
                knowledge_base_ids: next,
                knowledge_base_id: primary,
              };
              activeConversationRef.current = nextConversation;
              return nextConversation;
            })()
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
    [loadConversation],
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
    // Read the ref, not the render closure: a conversation just created by a
    // concurrent call is visible here before React re-renders.
    if (activeIdRef.current) return activeIdRef.current;
    // Pills clicked before the first message materialise the chat in the same
    // project the pending new-chat banner names. If a create is already in flight
    // (e.g. a preset selected from the sidebar), join it instead of POSTing again.
    if (creatingConversationRef.current) {
      const created = await creatingConversationRef.current;
      return created?.id ?? activeIdRef.current ?? null;
    }
    const created = await createConversation(pendingProjectId);
    return created?.id ?? activeIdRef.current ?? null;
  }, [createConversation, pendingProjectId]);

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
        // The explicit id is needed because this handler's closure predates the
        // creation; `patchConversationParams` reads the *latest* settings from
        // `settingsRef` (updated synchronously by `createConversation`), so the
        // default preset's params survive the merge.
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
        await startProjectRun(activeId, transcript, {
          settings: resolveChatSettings(detail),
          toolRoot: detail.tool_root ?? null,
        });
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
      await startProjectRun(activeId, prefix, {
        settings: resolveChatSettings(detail),
        toolRoot: detail.tool_root ?? null,
      });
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
          Which project / working folder this conversation will send to. Fixed
          above the thread (not inside the scrolling transcript, not in the
          composer dock where RagServicesNotice lives) so it is visible in the
          home state too — including "new chat will be created in project X".
        */}
        <ChatWorkspaceBanner
          project={contextProject}
          projectId={contextProjectId}
          workspace={contextWorkspace}
          pending={!activeId && Boolean(pendingProjectId)}
          onLocateProject={
            contextProjectId
              ? () =>
                  window.dispatchEvent(
                    new CustomEvent('lunarshroud:locate-project', {
                      detail: { projectId: contextProjectId },
                    }),
                  )
              : undefined
          }
          onUsePlain={() => setPendingProjectId(null)}
        />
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
        {retryableRun && !activeRunId && !resumableRun ? (
          <div
            data-testid="agent-retry-banner"
            role="region"
            aria-label={translate('chat.agentRetryButton')}
            className="flex flex-wrap items-center gap-2 border-b border-[var(--border)] bg-[var(--surface-sunken)] px-3 py-2"
          >
            <div className="min-w-[14rem] flex-1">
              <p className="text-[length:var(--text-xs)] font-medium text-[var(--text)]">
                {translate('chat.agentRetryTitle')}
              </p>
              <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                {translate('chat.agentRetryHint')}
              </p>
            </div>
            <Button
              variant="primary"
              size="sm"
              data-testid="agent-retry-button"
              loading={retryingRunId === retryableRun.id}
              disabled={retryingRunId !== null}
              onClick={() => void retryRun()}
            >
              {retryingRunId === retryableRun.id
                ? translate('chat.agentRetryInProgress')
                : translate('chat.agentRetryButton')}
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
        {startingInstance ? (
          <div
            data-testid="chat-model-starting"
            role="status"
            aria-live="polite"
            className="border-b border-[var(--border)] bg-[var(--surface-sunken)] px-3 py-1.5 text-[length:var(--text-2xs)] text-[var(--text-secondary)]"
          >
            {translate('dash.launching')}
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
        {showModelSwitcher ? (
          <div
            data-testid="conversation-model-switch"
            className="flex flex-wrap items-center gap-x-2 gap-y-1 border-b border-[var(--border)] bg-[var(--surface-sunken)] px-3 py-1.5 text-[length:var(--text-2xs)] text-[var(--text-secondary)]"
          >
            <label
              htmlFor="conversation-model-select"
              className="shrink-0 text-[var(--text-tertiary)]"
            >
              {translate('chat.modelSwitchLabel')}
            </label>
            <select
              id="conversation-model-select"
              data-testid="conversation-model-select"
              aria-label={translate('chat.modelSwitchLabel')}
              aria-busy={modelBindingSaving || undefined}
              value={currentModelSelectValue}
              disabled={modelBindingSaving || modelSwitchBlocked}
              onChange={(event) => {
                if (!activeId || modelSwitchBlocked || modelBindingSaving) return;
                const value = event.target.value;
                let choice: ChatModelChoice | null = null;
                if (value.startsWith('instance:')) {
                  const instance = runningChatInstances.find(
                    (row) => row.id === value.slice('instance:'.length),
                  );
                  if (instance) choice = { kind: 'instance', instance };
                } else if (value.startsWith('model:')) {
                  const path = value.slice('model:'.length);
                  const entry = libraryModelOptions.find(
                    (option) => option.path === path || sameModelPath(option.path, path),
                  );
                  choice = {
                    kind: 'model',
                    model: entry?.path ?? path,
                    modelKey: entry
                      ? entry.modelKey
                      : sameModelPath(path, settings.model)
                        ? settings.modelKey
                        : null,
                  };
                }
                if (choice) void switchConversationModel(activeId, choice);
              }}
              className="h-[var(--control-h-sm)] max-w-[min(24rem,60vw)] min-w-0 rounded-[var(--radius-sm)] border border-[var(--border-control)] bg-[var(--surface)] px-1.5 text-[length:var(--text-2xs)] text-[var(--text)] disabled:cursor-not-allowed"
            >
              <option value="" disabled>
                {translate('chat.modelSelectPlaceholder')}
              </option>
              {runningChatInstances.length ? (
                <optgroup label={translate('chat.modelGroupRunning')}>
                  {runningChatInstances.map((instance) => (
                    <option key={instance.id} value={`instance:${instance.id}`}>
                      {instanceLabel(instance)}
                    </option>
                  ))}
                </optgroup>
              ) : null}
              {libraryModelOptions.length ? (
                <optgroup label={translate('chat.modelGroupLibrary')}>
                  {libraryModelOptions.map((option) => (
                    <option key={`model:${option.path}`} value={`model:${option.path}`}>
                      {option.name}
                    </option>
                  ))}
                </optgroup>
              ) : null}
            </select>
            <span
              data-testid="conversation-model-source"
              className="min-w-0 truncate text-[var(--text-tertiary)]"
            >
              {modelBindingSource}
            </span>
            {modelBindingSaving ? (
              <span role="status" aria-live="polite" className="text-[var(--text-tertiary)]">
                {translate('chat.modelSwitching')}
              </span>
            ) : null}
            {modelSwitchBlocked ? (
              <span data-testid="conversation-model-switch-blocked" className="text-[var(--text-tertiary)]">
                {translate('chat.modelSwitchBlocked')}
              </span>
            ) : null}
            {residencyLoadingOff ? (
              <span
                data-testid="conversation-model-residency-off"
                className="text-[var(--warning)]"
              >
                {translate('chat.modelSwitchResidencyOff')}
              </span>
            ) : null}
            <Button
              variant="ghost"
              size="sm"
              className="ms-auto"
              data-testid="conversation-model-load-other"
              onClick={() => navigate('params')}
            >
              {translate('chat.loadOtherModel')}
            </Button>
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
          onNewConversation={() => void createConversation(activeId ? null : pendingProjectId)}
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
              // The branch is a new conversation row: refresh both the chat list
              // (including the active search results) and the project counts, or
              // the sidebar shows no highlighted row for the branch (audit D9-2).
              await Promise.all([
                client.invalidateQueries({ queryKey: ['chats'] }),
                client.invalidateQueries({ queryKey: ['projects'] }),
              ]);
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
                setPendingProjectId(null);
                if (id === activeId) {
                  void markNotificationsRead(id);
                  return;
                }
                setActiveId(id);
              }}
              onNew={() => {
                setPendingProjectId(null);
                return createConversation(null);
              }}
              onNewInProject={(projectId) => createConversation(projectId)}
              onPresetApplied={(id) => {
                if (id === activeIdRef.current) void loadConversation(id);
              }}
              onActiveRemoved={(id) => {
                if (id === activeIdRef.current) clearActiveConversation(id);
              }}
              onAllRemoved={() => {
                setQueuedByConv({});
                if (activeIdRef.current) clearActiveConversation(activeIdRef.current);
              }}
            />,
            sidebarHost,
          )
        : null}

      {inspectorOpen ? (
        <ChatInspector
          conversation={activeConversation}
          instances={instanceList}
          activeInstanceId={activeInstance?.id ?? null}
          width={inspectorWidth}
          libraryModels={libraryModelsForBinding}
          onLoadOtherModel={() => navigate('params')}
          modelSwitchBlocked={modelSwitchBlocked}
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
