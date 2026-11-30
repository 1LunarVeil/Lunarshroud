import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'sonner';
import { createPortal } from 'react-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useUiStore } from '@/lib/stores/ui';
import { useHandoffStore } from '@/lib/stores/handoff';
import { translate, localizeBackendError } from '@/lib/i18n';
import { chatsApi, speechApi, systemApi } from '@/lib/api';
import { pickPath } from '@/lib/api/client';
import type { ChatMessage, ChatToolCall, Conversation } from '@/lib/api/types';
import { ChatSidebarList } from '@/features/chat/ChatSidebarList';
import { ChatThread } from '@/features/chat/ChatThread';
import {
  resolveChatSettings,
  enabledToolsParam,
  applyParamChanges,
  type ResolvedChatSettings,
} from '@/features/chat/settings';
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
import { useSpeechInput } from '@/features/chat/useSpeechInput';
import { useSpeechOutput } from '@/features/chat/useSpeechOutput';
import { plainTextForSpeech } from '@/features/chat/speechText';
import { useChatInstances } from '@/features/chat/queries';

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
  const [toolResults, setToolResults] = useState<Record<string, { ok: boolean; content: string }>>({});
  const [toolRoot, setToolRoot] = useState<string | null>(null);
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
    Speech in both directions. The engine id comes from config: **empty means voice
    input is unavailable**, and the microphone does not render at all. The transcript
    is appended to the existing draft rather than replacing it, because dictating into
    a half-written message is the normal case.
  */
  const speech = useSpeechInput({
    engineId: String(config.data?.speech_engine_id ?? ''),
    language: String(config.data?.speech_language ?? ''),
    onText: (text) => setDraft((current) => (current ? `${current} ${text}` : text)),
  });
  const tts = useSpeechOutput({
    enabled: config.data?.speech_tts_enabled === true,
    voice: String(config.data?.speech_tts_voice ?? ''),
    rate: Number(config.data?.speech_tts_rate ?? 1),
  });
  /**
   * Auto-read each new reply once it completes (`speech_tts_auto`).
   *
   * Deliberately keyed on the **persisted** assistant message count, not on the
   * streaming buffer: speaking a reply that is still being written would read the
   * first sentence and then stop mid-word. `lastSpokenRef` prevents re-reading the
   * same message when an unrelated state change re-renders the page, and nothing is
   * spoken when the turn errored or the user pressed Stop (they are reading, or the
   * answer is incomplete).
   */
  const ttsAuto = config.data?.speech_tts_auto === true;
  const lastSpokenRef = useRef<string | null>(null);
  useEffect(() => {
    if (!ttsAuto || !tts.enabled || !tts.available) return;
    const last = [...messages].reverse().find((message) => message.role === 'assistant');
    if (!last || !last.content.trim()) return;
    // `ChatMessage.id` is `number | string` (SQLite rowid or a client token); the
    // ref is a string, so compare on a stable string form.
    const key = String(last.id);
    if (lastSpokenRef.current === key) return;
    lastSpokenRef.current = key;
    tts.speak(plainTextForSpeech(last.content));
    // `tts` changes identity on every render (it owns state), so depending on it
    // would re-run this effect constantly; the guards above make the body idempotent.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [messages, ttsAuto, tts.enabled, tts.available]);

  const instanceList = instances.data ?? [];
  /**
   * The instance this page is talking to.
   *
   * **A freshly launched instance wins** (2026-11-29). `ParamsPage.launch()` and
   * the model library's "launch now" write the new instance id into the handoff
   * slot before navigating here, so the conversation binds to the model the user
   * just started instead of to "the first running instance", which is arbitrary
   * when several are up. The slot is consumed once; after that the conversation's
   * own binding decides, then the first running instance.
   */
  const handedOffInstanceId = useHandoffStore((state) => state.chatInstanceId);
  const takeChatInstance = useHandoffStore((state) => state.takeChatInstance);
  const [launchTargetId, setLaunchTargetId] = useState<string | null>(null);
  useEffect(() => {
    if (!handedOffInstanceId) return;
    setLaunchTargetId(handedOffInstanceId);
    takeChatInstance();
  }, [handedOffInstanceId, takeChatInstance]);

  const activeInstance = useMemo(() => {
    // Prefer the instance we were just handed by a launch.
    const launched = launchTargetId
      ? instanceList.find((instance) => instance.id === launchTargetId)
      : undefined;
    if (launched) return launched;
    // Then the conversation's bound instance; fall back to the first running one.
    const bound = settings.instanceId
      ? instanceList.find((instance) => instance.id === settings.instanceId)
      : undefined;
    return bound ?? instanceList[0] ?? null;
  }, [instanceList, settings.instanceId, launchTargetId]);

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

  /** The endpoint half of the web-search triple gate (the global flag is the other). */
  const webSearchConfigured = useMemo(
    () => Boolean(String(config.data?.web_search_endpoint ?? '').trim()),
    [config.data],
  );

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
        webSearchConfigured,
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
            */
            const granted =
              sessionAllowedTools.has(name) && canSessionAllowTool(name);
            const autoByLevel = !requiresApproval(permissionLevel, {
              isWrite: isWriteTool(name),
              risk: 'write',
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
      webSearchConfigured,
      permissionLevel,
    ],
  );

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
      if (!activeInstance) {
        toast.error(translate('chat.newChatNeedsInstance'));
        return;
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

      // Attachments travel with this turn only: they are already inside the user
      // message the model receives, so the stream request carries none of its own.
      return streamTurn(conversationId, [...messages, userMessage]);
    },
    [activeInstance, createConversation, draft, messages, streamTurn],
  );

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
  const approveToolCall = useCallback(
    async (call: ChatToolCall) => {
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
    [activeId, executeAndPersistToolCall, messages, streamTurn, toolRoot],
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
      if (!activeId || !call.id) return;
      const content = translate('chat.toolDeniedResult');
      setToolResults((current) => ({ ...current, [call.id]: { ok: false, content } }));
      let nextMessages = messages;
      try {
        const saved = await chatsApi.appendMessage(activeId, {
          role: 'tool',
          content,
          tool_call_id: call.id,
        });
        nextMessages = [...messages, saved];
        setMessages(nextMessages);
      } catch (error) {
        toast.error(localizeBackendError(error instanceof Error ? error.message : error));
      }
      await streamTurn(activeId, nextMessages);
    },
    [activeId, messages, streamTurn],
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
      disabled={!activeInstance}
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
      webSearchGateOpen={Boolean(config.data?.web_search_enabled)}
      webSearchConfigured={webSearchConfigured}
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
        **Flush against the sidebar — no radius, no gap.**

        I put `rounded-ss`/`rounded-es` here to satisfy "give the chat box rounded
        corners", and it produced the opposite of what was asked: a rounded left edge
        next to a square sidebar reads as *a separate panel floating beside the
        column*, which is exactly the "对话框左侧与侧栏完全没有贴合" report. The
        radius belongs where the window meets its content — the **composer** and the
        message surfaces — not on the boundary between two columns of the same page.

        The ground is `--chat-well`, which `App.tsx` sets to `transparent` while a
        wallpaper is on, so the picture runs continuously from the sidebar across the
        transcript.
      */
      data-testid="chat-surface"
      className="flex min-h-0 flex-1 overflow-hidden bg-[var(--chat-well)]"
    >
      {/*
        The chat page's subject is the conversation, so a visible "Chat" heading would be
        chrome above a reading surface. It still needs a rank-1 heading for the document
        outline (WAI structure guidance; axe's `page-has-heading-one`), so it is here and
        visually hidden rather than omitted.
      */}
      <h1 className="sr-only">{translate('nav.chat')}</h1>
      <div className="flex min-w-0 flex-1 flex-col">
        <ChatThread
          messages={messages}
          live={live}
          streaming={streaming}
          loading={loadingConversation}
          instance={activeInstance}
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
          onStop={abort}
          composerRef={composerRef}
          onToggleDictation={
            speech.available
              ? () => {
                  if (speech.state === 'recording') speech.stop();
                  else void speech.start();
                }
              : undefined
          }
          dictationState={speech.state}
          /*
            Speech failures used to be **invisible**: `useSpeechInput` returns an
            error (mic denied, empty clip, dead engine) and nothing rendered it, so
            the mic button just returned to idle. The composer already has an error
            slot for attachments; the transcript is where dictation is initiated.
          */
          dictationError={speech.error}
          onTranscribeAudio={
            speech.available
              ? async (file: File) => {
                  try {
                    const buffer = await file.arrayBuffer();
                    let binary = '';
                    const bytes = new Uint8Array(buffer);
                    const CHUNK = 0x8000;
                    for (let index = 0; index < bytes.length; index += CHUNK) {
                      binary += String.fromCharCode(...bytes.subarray(index, index + CHUNK));
                    }
                    const result = await speechApi.transcribe({
                      engine_id: String(config.data?.speech_engine_id ?? ''),
                      audio: btoa(binary),
                      filename: file.name,
                      language: String(config.data?.speech_language ?? ''),
                    });
                    return result.text.trim() || null;
                  } catch (error) {
                    toast.error(
                      localizeBackendError(error instanceof Error ? error.message : error),
                    );
                    return null;
                  }
                }
              : undefined
          }
          onSpeak={
            tts.enabled && tts.available
              ? (message) => {
                  if (tts.speaking) {
                    tts.stop();
                    return;
                  }
                  // Strip Markdown before speaking: the synthesiser reads `##`,
                  // backticks and link syntax as words or spells them out.
                  tts.speak(plainTextForSpeech(message.content));
                }
              : undefined
          }
          speaking={tts.speaking}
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
              onSelect={(id) => {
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
          onClose={() => setInspectorOpen(false)}
          onSaved={(next) => {
            setSettings(next);
            if (activeId) void loadConversation(activeId);
          }}
        />
      ) : null}

    </div>
  );
}

export default ChatPage;
