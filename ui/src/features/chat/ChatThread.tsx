import { useEffect, useMemo, useRef, useState } from 'react';
import { ArrowDown, MessageSquarePlus, Server } from 'lucide-react';
import type {
  AgentArtifactMetadata,
  ChatMessage,
  ChatToolCall,
  Instance,
} from '@/lib/api/types';
import { translate } from '@/lib/i18n';
import { basename, cn } from '@/lib/utils';
import { contextUsage } from '@/lib/ported/chatStream';
import { MessageRow, type ChatIdentity } from '@/components/chat/MessageRow';
import { AssistantTurnView } from '@/components/chat/AssistantTurnView';
import { groupTranscript } from '@/features/chat/turnGroups';
import { RunApprovalPanel, type RunApprovalDecisionInput } from '@/components/chat/RunApprovalPanel';
import type { RunApprovalItem } from '@/features/chat/projectRun';
import type { ToolPreview } from '@/features/chat/useToolPreviews';
import { Composer, type ComposerHandle, type PendingAttachment } from '@/components/chat/Composer';
import { ToolActivityStrip } from '@/components/chat/ToolActivityStrip';
import { useToolActivity } from '@/features/chat/toolActivity';
import { RagServicesNotice } from '@/features/chat/RagServicesNotice';
import { EmptyState, LoadingState } from '@/components/ui/Feedback';

interface LiveStreamShape {
  content: string;
  reasoning: string;
  toolCalls: unknown[];
  /**
   * The `usage` frame from the stream, when the server sent one.
   *
   * Optional because a reply can end before any usage frame arrives (cancelled
   * turn, engine without usage reporting). `chat_stats_mode: 'live'` renders
   * whatever is present and omits the rest, rather than printing zeros.
   */
  usage?: Record<string, number> | null;
}

/**
 * The transcript column.
 *
 * Scrolling policy, which is the whole reason this is its own component:
 * - autoscroll follows the stream only while the reader is **at the bottom**.
 *   Scrolling up during generation must not be yanked back — that is the single
 *   most complained-about behaviour in chat UIs, and "always scroll to bottom on
 *   chunk" is the usual cause.
 * - when the reader has scrolled up, a "jump to latest" button appears.
 * - switching conversations resets to the bottom instantly (no smooth scroll from
 *   the previous conversation's position).
 */

/**
 * `chat_tool_display` → the reasoning panel's own vocabulary.
 *
 * The panel already speaks `auto` / `expand` / `collapse`; the config key uses
 * `streaming` for the same thing `auto` means ("open while thinking, collapse
 * when done"). Translating here keeps both names meaningful in their own layer
 * instead of forcing one to adopt the other's spelling.
 */
function mapToolDisplay(
  value: 'collapse' | 'expand' | 'streaming',
): 'auto' | 'expand' | 'collapse' {
  if (value === 'expand') return 'expand';
  if (value === 'collapse') return 'collapse';
  return 'auto';
}

export function ChatThread({
  messages,
  live,
  streaming,
  loading,
  instance,
  modelReady = false,
  boundModelLabel = null,
  reasoningMode,
  toolRoot,
  toolResults,
  identity,
  draft,
  onDraftChange,
  onSend,
  onStop,
  composerRef,
  onNavigate,
  onOpenModel,
  onDeleteMessage,
  onBranchMessage,
  onEditMessage,
  onRegenerateMessage,
  onApproveTool,
  onDenyTool,
  sessionAllowedNames,
  canSessionAllowTool,
  onSessionAllowTool,
  permissionLevel,
  composerPills,
  sendKey = 'enter',
  showStats = true,
  showTimestamps = false,
  autoScroll = 'auto',
  showModelName = false,
  showReplyTime = false,
  toolDisplay = 'collapse',
  statsMode = 'done',
  liveElapsed = 0,
  threadWidth = 'default',
  composerPosition = 'bottom',
  pasteThreshold = 4000,
  showFirstRunGuide = false,
  onDismissIntro,
  serverRunManaged = false,
  busyToolCallIds,
  toolPreviews,
  runApprovalItems,
  runApprovalBusy = false,
  onRunApprovalDecide,
  onCancelRun,
  inlineError = null,
  onDismissInlineError,
  onRetryInlineError,
  inlineErrorActionLabel,
  onInlineErrorAction,
}: {
  messages: ChatMessage[];
  live: LiveStreamShape;
  streaming: boolean;
  loading: boolean;
  instance: Instance | null;
  /**
   * The composer may send even without a running instance: an Agent
   * conversation with an explicit model binding lets the backend acquire it
   * through residency. Plain chats still require `instance`.
   */
  modelReady?: boolean;
  /** Bound model path shown before any instance is loaded for this run. */
  boundModelLabel?: string | null;
  reasoningMode: 'auto' | 'expand' | 'collapse' | string;
  /** Which key combo sends. See `AppConfig.chat_send_key`. */
  sendKey?: 'enter' | 'ctrl-enter';
  /** Show the per-message stats row. */
  showStats?: boolean;
  showTimestamps?: boolean;
  /** `manual` stops following the stream even at the bottom. See `AppConfig`. */
  autoScroll?: 'auto' | 'manual';
  /** Show which model produced each assistant reply. */
  showModelName?: boolean;
  /** Show the completion time under a reply. */
  showReplyTime?: boolean;
  /** Default open state for tool and reasoning blocks. */
  toolDisplay?: 'collapse' | 'expand' | 'streaming';
  /** `chat_stats_mode`: refresh counters during generation or only when done. */
  statsMode?: 'done' | 'live';
  /** Elapsed milliseconds of the in-flight turn; only used by `statsMode: 'live'`. */
  liveElapsed?: number;
  /** Conversation column width from `chat_width`. */
  threadWidth?: 'narrow' | 'default' | 'wide' | 'full';
  /** `chat_composer_position`: the composer docks above the transcript when `top`. */
  composerPosition?: 'bottom' | 'top';
  /** `chat_paste_threshold`: a longer paste becomes a `.txt` attachment; `0` disables. */
  pasteThreshold?: number;
  /**
   * Show the numbered first-run guide under the "no instance" empty state.
   *
   * Gated by the caller on `onboarding_dismissed`, because the guide is about this
   * machine's setup and should survive a WebView storage reset.
   */
  showFirstRunGuide?: boolean;
  /** Persists the dismissal so the guide does not return on the next launch. */
  onDismissIntro?: () => void;
  toolRoot: string | null;
  toolResults: Record<
    string,
    { ok: boolean; content: string; artifact?: AgentArtifactMetadata }
  >;
  identity?: ChatIdentity;
  draft: string;
  onDraftChange: (value: string) => void;
  onSend: (attachments: PendingAttachment[]) => void | Promise<void>;
  onStop: () => void;
  composerRef: React.RefObject<ComposerHandle | null>;
  onNewConversation: () => void;
  onNavigate: (page: 'params' | 'observability') => void;
  /** Opens the real ModelPicker dialog; never routes to the parameters page. */
  onOpenModel?: () => void;
  onDeleteMessage: (message: ChatMessage) => void | Promise<void>;
  onBranchMessage: (message: ChatMessage) => void | Promise<void>;
  onEditMessage: (message: ChatMessage, content: string) => void | Promise<void>;
  onRegenerateMessage: () => void | Promise<void>;
  onApproveTool: (call: ChatToolCall) => void | Promise<void>;
  onDenyTool: (call: ChatToolCall) => void | Promise<void>;
  /** Tools allowed for this session; their approval cards render without decisions. */
  sessionAllowedNames?: ReadonlySet<string>;
  /** Consent level (`agent_tool_permission`) for this run. */
  permissionLevel?: string;
  canSessionAllowTool?: (name: string) => boolean;
  onSessionAllowTool?: (call: ChatToolCall) => void;
  /** The composer's capability pill row; the page owns the state it writes. */
  composerPills?: React.ReactNode;
  /** Project server-run mode: tool calls never render local Allow/Deny buttons. */
  serverRunManaged?: boolean;
  busyToolCallIds?: ReadonlySet<string>;
  toolPreviews?: Record<string, ToolPreview>;
  /** Pending approvals for the active server run, rendered above the composer. */
  runApprovalItems?: RunApprovalItem[];
  runApprovalBusy?: boolean;
  onRunApprovalDecide?: (decisions: RunApprovalDecisionInput[]) => Promise<void> | void;
  onCancelRun?: () => void;
  /** Persistent inline error banner (send/stream failure), survives toast expiry. */
  inlineError?: string | null;
  onDismissInlineError?: () => void;
  onRetryInlineError?: () => void;
  inlineErrorActionLabel?: string;
  onInlineErrorAction?: () => void;
}) {
  const scrollerRef = useRef<HTMLDivElement | null>(null);
  const stickToBottom = useRef(true);
  /** Which message is currently being edited in place, if any. */
  const [editingId, setEditingId] = useState<string | number | null>(null);

  // Prefer the effective window (`--fit` may have shrunk the requested ctx_size):
  // the context meter must use the denominator the model actually runs with.
  const contextWindow = instance?.effective_ctx_size ?? instance?.context_size ?? 0;
  const usage = useMemo(
    () => contextUsage(messages as never, contextWindow),
    [messages, contextWindow],
  );

  /**
   * The label shown when `chat_show_model_name` is on.
   *
   * Prefers the file name over the instance nickname: a nickname is user-chosen
   * and says nothing about which weights answered, while the GGUF name does. Falls
   * back to the runtime label, then to nothing (in which case the row omits the
   * part rather than printing "unknown").
   */
  const modelLabel = useMemo(() => {
    // An Agent conversation with an explicit binding shows that bound model,
    // even while a different instance is running: the run targets the binding
    // (through residency), not the mismatched instance.
    if (boundModelLabel) {
      const bound = basename(boundModelLabel);
      if (bound) return bound;
    }
    const fromPath = instance?.model_path ? basename(instance.model_path) : '';
    if (fromPath) return fromPath;
    return instance?.name || instance?.runtime_label || null;
  }, [instance?.model_path, instance?.name, instance?.runtime_label, boundModelLabel]);

  // Track whether the reader is at the bottom, with a small tolerance so a 1px
  // rounding difference does not disable autoscroll.
  const [awayFromBottom, setAwayFromBottom] = useState(false);
  const onScroll = () => {
    const node = scrollerRef.current;
    if (!node) return;
    const distance = node.scrollHeight - node.scrollTop - node.clientHeight;
    const atBottom = distance < 48;
    stickToBottom.current = atBottom;
    /*
      This state exists only to show the "back to bottom" affordance. It is a hook
      rather than a ref because it drives rendering — the previous version tracked
      `stickToBottom` in a ref and the docstring promised a button that was never
      built.
    */
    setAwayFromBottom(!atBottom);
  };

  /** Jump to the newest message and re-arm autoscroll for the rest of the stream. */
  const jumpToLatest = () => {
    const node = scrollerRef.current;
    if (!node) return;
    stickToBottom.current = true;
    setAwayFromBottom(false);
    node.scrollTop = node.scrollHeight;
  };

  // Follow the stream.
  useEffect(() => {
    const node = scrollerRef.current;
    if (!node || !stickToBottom.current) return;
    /*
      `chat_auto_scroll = manual` means "never pull the view down while tokens
      arrive". The at-the-bottom check above already covers the common case (a
      reader who scrolled up is left alone); `manual` additionally keeps the view
      still even when the reader *is* at the bottom, which is what someone reading
      the tail of a long answer while new text streams actually wants.
    */
    if (autoScroll === 'manual') return;
    node.scrollTop = node.scrollHeight;
  }, [messages.length, live.content, live.reasoning, autoScroll]);

  // A conversation switch always lands at the bottom — regardless of the setting:
  // opening a conversation anywhere but its newest message is disorienting, and
  // "manual" is about following a stream, not about where a conversation opens.
  useEffect(() => {
    const node = scrollerRef.current;
    if (!node) return;
    stickToBottom.current = true;
    node.scrollTop = node.scrollHeight;
  }, [messages]);

  const lastAssistantIndex = useMemo(() => {
    for (let index = messages.length - 1; index >= 0; index -= 1) {
      if (messages[index]?.role === 'assistant') return index;
    }
    return -1;
  }, [messages]);

  const toolNamesByCallId = useMemo(() => {
    const map: Record<string, string> = {};
    for (const message of messages) {
      const calls = Array.isArray(message.stats?.tool_calls)
        ? (message.stats.tool_calls as Array<{ id: string; function: { name: string } }>)
        : [];
      for (const call of calls) {
        if (call.id) map[call.id] = call.function?.name ?? '';
      }
    }
    return map;
  }, [messages]);

  /**
   * Which calls already have a result, and whether that result succeeded.
   *
   * In-memory results cover the current session; persisted `role: "tool"` rows cover
   * everything from before a reload. Both are needed: without the persisted half, a
   * conversation reopened tomorrow shows an "Allow" button for a call that already
   * ran, and pressing it executes the read a second time (and appends a second
   * result row that no longer pairs cleanly). Measured as a follow-on of the H5 fix.
   *
   * **`ok` comes from the row, and an unmarked row is not assumed successful.**
   * This used to be a hardcoded `{ ok: true, content }`, which meant every reload
   * repainted every tool result green — including denials, whose content is the
   * literal "用户拒绝执行此工具。" banner. Combined with the red preview line the
   * card then showed "该调用被拒绝" and a green `ok` side by side (2026-12-09
   * screenshots). `stats.ok` is written by both persistence paths in `ChatPage`;
   * rows written before that change carry no flag, so they read as `undefined`
   * and the card renders a neutral state instead of inventing a verdict.
   */
  const resolvedToolResults = useMemo(() => {
    const map: Record<
      string,
      { ok: boolean; content: string; unknown?: boolean; artifact?: AgentArtifactMetadata }
    > = {
      ...toolResults,
    };
    for (const message of messages) {
      if (message.role !== 'tool' || !message.tool_call_id) continue;
      if (message.tool_call_id in map) continue;
      const stored = message.stats?.ok;
      const storedArtifact = message.stats?.artifact;
      const artifact =
        storedArtifact && typeof storedArtifact === 'object'
          ? (storedArtifact as AgentArtifactMetadata)
          : undefined;
      map[message.tool_call_id] =
        typeof stored === 'boolean'
          ? { ok: stored, content: message.content, ...(artifact ? { artifact } : {}) }
          : // Pre-2026-12-09 row: the outcome was never recorded. Report it as
            // unknown rather than claiming success.
            { ok: false, content: message.content, unknown: true, ...(artifact ? { artifact } : {}) };
    }
    return map;
  }, [messages, toolResults]);

  /**
   * Tool results whose requesting call is not in this transcript.
   *
   * Normal case has a matching `stats.tool_calls` entry, and the result is drawn
   * inside its run — so the standalone row is skipped to avoid printing it twice.
   * These are the exceptions, and they must stay visible or the output is lost:
   * a row whose assistant message was deleted, a conversation persisted by a build
   * that stored results but not calls (project runs now persist both the assistant
   * `stats.tool_calls` and the paired `role: 'tool'` row, so their results pair
   * normally), and UI-only rows such as plan cards (`role: 'tool'` without a
   * `tool_call_id`), which have no owning call and render as their own disclosure.
   */
  const orphanToolRows = useMemo(() => {
    const known = new Set(Object.keys(toolNamesByCallId));
    return messages.filter(
      (message) =>
        message.role === 'tool' &&
        (!message.tool_call_id || !known.has(message.tool_call_id)),
    );
  }, [messages, toolNamesByCallId]);

  /**
   * One render unit per user question: all assistant/tool rows up to the next
   * user or system message become a single `AssistantTurnView` (§2.75), so a
   * multi-iteration run draws one author chip, one timeline and one action bar.
   * The in-flight stream is appended to the last assistant turn instead of
   * mounting a second floating row.
   */
  const transcriptGroups = useMemo(() => {
    const groups = groupTranscript(messages);
    if (!streaming) return groups;
    const liveRow: ChatMessage = {
      id: 'streaming',
      conversation_id: '',
      role: 'assistant',
      content: live.content,
      reasoning: live.reasoning,
      tool_call_id: null,
      stats:
        statsMode === 'live'
          ? {
              ...(live.usage ?? {}),
              elapsed_ms: Math.round(liveElapsed),
            }
          : {},
      created_at: Date.now() / 1000,
      attachments: [],
    };
    const last = groups[groups.length - 1];
    if (last?.kind === 'assistant') {
      return [...groups.slice(0, -1), { ...last, rows: [...last.rows, liveRow] }];
    }
    return [...groups, { kind: 'assistant' as const, key: 'assistant-streaming', startIndex: groups.length, rows: [liveRow] }];
  }, [messages, streaming, live.content, live.reasoning, live.usage, statsMode, liveElapsed]);

  const showEmpty = !loading && messages.length === 0 && !streaming;

  /**
   * The home composition (Task 5.4).
   *
   * With a model available and no transcript yet, the page is the reference's
   * landing state: a centred greeting above a wide rounded composer card, rather
   * than a generic empty-state box. It is gated on `instance` so the first-run
   * "start a model" state keeps its own, more useful screen.
   */
  const homeMode = showEmpty && Boolean(instance);
  const composerEnabled = Boolean(instance) || modelReady;

  /*
    Live tool-status strip. Sourced from the same buffer the streaming row renders
    from (`live.toolCalls`, accumulated by `useChatStream`), debounced by the hook
    so a sub-300 ms call never flashes. Rendered inside the composer's sticky
    container (the `statusStrip` slot) — it must stay visible while the transcript
    scrolls, which is the Unsloth contract's whole point.
  */
  const activity = useToolActivity(live.toolCalls, streaming);

  /*
    **One Composer node, mounted at one fixed slot in the root flex column.**

    Moving the JSX element between the scroller's `homeMode` branch and a sibling
    slot below the scroller changes its parent in the React tree, so React unmounts
    and remounts `Composer` — destroying local state (`Composer.attachments`,
    text area focus/selection, popover state). Keeping it at a single JSX position
    and switching only CSS classes (`justify-center` on the root, `order-first` on
    the dock for `composerPosition === 'top'`) preserves the mounted instance across
    first-message send, conversation switches, and `loading` transitions.
  */
  const composerNode = (
    <Composer
      ref={composerRef}
      value={draft}
      onValueChange={onDraftChange}
      onSend={(attachments) => void onSend(attachments)}
      onStop={onStop}
      streaming={streaming}
      disabled={!composerEnabled}
      supportsVision={Boolean(instance?.supports_vision)}
      contextLabel={translate('chat.contextMeter', {
        percent: Math.round(usage.ratio * 100),
      })}
      contextPercent={usage.used === null ? null : Math.round(usage.ratio * 100)}
      sendKey={sendKey}
      position={composerPosition}
      pasteThreshold={pasteThreshold}
      pills={composerPills}
      statusStrip={activity.visible ? <ToolActivityStrip activity={activity} /> : null}
      variant={homeMode ? 'hero' : 'docked'}
      /* The model selector moved into the composer (Task 5.4): the reference apps
         put it beside the input, and the toolbar capsule remains a second route to
         the same place. */
      modelLabel={modelLabel}
      onOpenModel={onOpenModel ?? (() => onNavigate('params'))}
    />
  );

  return (
    /*
      `chat_width` is applied by overriding `--thread-max` on the transcript's own
      subtree rather than by adding width classes to every message row. The token
      is the single source of the column width (messages and the composer both read
      it), so one override moves both and nothing can drift out of alignment.
      `full` is deliberately a very large value, not `none`: `max-w-none` would
      also drop the centring margins that keep a narrow window readable.
    */
    <div
      className={cn(
        'relative isolate flex min-h-0 flex-1 flex-col',
        homeMode && 'justify-center',
      )}
      style={
        threadWidth === 'default'
          ? undefined
          : ({
              ['--thread-max' as string]:
                threadWidth === 'narrow'
                  ? '38rem'
                  : threadWidth === 'wide'
                    ? '64rem'
                    : '200rem',
            } as React.CSSProperties)
      }
    >
      {/*
        **No background layer is mounted here any more** (2026-11-30).

        The transcript used to paint its own copy of the image plus a `--canvas`
        scrim at `1 - conversation_visibility`. That is two faults at once: a second
        copy of the same picture at a different `cover` geometry (so its edges never
        matched the page-level one — half of "同一张壁纸在我们这又是另一种效果"), and a
        full-bleed canvas layer that at the default `0` was **fully opaque**. That was
        the "不透明浮层" the user kept reporting, and it looked like it vanished only
        while the parameter dialog unmounted this page.

        There is one picture (`body::before`) and one scrim, both decided in
        `App.tsx` from the settings. Readability over it comes from the opaque
        `--surface` behind message bubbles and the composer — not from veiling the
        picture.
      */}
      <div
        ref={scrollerRef}
        onScroll={onScroll}
        data-testid="chat-thread"
        className={cn(
          'min-h-0',
          // In homeMode the scroller only wraps the greeting (`flex-none`), and the
          // root's `justify-center` centres [greeting + fixed composer dock] as one
          // group. In conversation mode the scroller takes the remaining height.
          homeMode ? 'flex-none overflow-visible' : 'flex-1 overflow-y-auto',
        )}
      >
        {loading ? (
          <LoadingState />
        ) : homeMode ? (
          /* Home greeting sits directly above the fixed composer dock below. */
          <div className="flex flex-col items-center px-[var(--thread-pad)]">
            <div className="mb-6 flex w-full max-w-[var(--thread-max)] flex-col items-center gap-3 text-center">
              <span
                aria-hidden="true"
                className="grid size-12 place-items-center rounded-[var(--radius-lg)] bg-[var(--surface-sunken)] text-[var(--text-tertiary)]"
              >
                <MessageSquarePlus size={20} />
              </span>
              <h2 className="text-[length:var(--text-2xl)] font-semibold tracking-[var(--tracking-tight)] text-[var(--text)]">
                {translate('chat.greeting')}
              </h2>
            </div>
          </div>
        ) : showEmpty ? (
          // "No instance yet" is the **normal** first-run state, not an error:
          // a red warning triangle on a fresh install tells a new user their
          // app is broken. It offers the one action that fixes it.
          //
          // **First-run guide** (2026-12-06). Reported as "on first launch there is
          // no guide at all, so it is easy to have no idea what to do". The empty
          // state answered "no instance" and offered two buttons, which assumes the
          // user already knows that a model has to exist on disk, that a directory
          // has to point at it, and that llama-server is a separate download. None of
          // that is discoverable from this screen.
          //
          // Three numbered steps, in the order the app actually needs them, and the
          // whole block is dismissible — a permanent tutorial is its own kind of
          // noise, and this one is only about the first launch.
          <div className="flex h-full items-center justify-center px-4">
            <div className="w-full max-w-[var(--thread-max)]">
              <EmptyState
                icon={<Server size={20} />}
                title={translate('chat.emptyTitle')}
                description={translate('chat.emptyHint')}
                action={
                  <div className="flex flex-wrap justify-center gap-2">
                    <button
                      type="button"
                      data-testid="chat-empty-load-model"
                      onClick={() => onNavigate('params')}
                      className="inline-flex h-[var(--control-h)] items-center gap-1.5 rounded-[var(--radius-md)] fill-primary px-3 text-[length:var(--text-sm)] font-medium"
                    >
                      {translate('app.pickModel')}
                    </button>
                    <button
                      type="button"
                      onClick={() => onNavigate('observability')}
                      className="inline-flex h-[var(--control-h)] items-center gap-1.5 rounded-[var(--radius-md)] border border-[var(--border-control)] px-3 text-[length:var(--text-sm)] text-[var(--text-secondary)] hover:bg-[var(--hover)]"
                    >
                      {translate('nav.observability')}
                    </button>
                  </div>
                }
              />
              {showFirstRunGuide ? (
                <div
                  data-testid="first-run-guide"
                  className="mt-4 rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--surface)] px-4 py-3 text-left"
                >
                  <div className="mb-2 flex items-start justify-between gap-3">
                    <p className="text-[length:var(--text-xs)] font-medium text-[var(--text-secondary)]">
                      {translate('chat.firstRunTitle')}
                    </p>
                    <button
                      type="button"
                      data-testid="first-run-dismiss"
                      onClick={onDismissIntro}
                      className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)] hover:underline"
                    >
                      {translate('chat.firstRunDismiss')}
                    </button>
                  </div>
                  <ol className="flex flex-col gap-1.5 text-[length:var(--text-xs)] text-[var(--text-secondary)]">
                    <li>{translate('chat.firstRunStep1')}</li>
                    <li>{translate('chat.firstRunStep2')}</li>
                    <li>{translate('chat.firstRunStep3')}</li>
                    <li>{translate('chat.firstRunStep4')}</li>
                  </ol>
                </div>
              ) : null}
            </div>
          </div>
        ) : (
          <div className="pb-2 pt-4">
            {/*
              **A tool result row is not drawn on its own.** Its content is already
              inside the run that owns the call, attached by `tool_call_id`, so
              rendering the `role: 'tool'` row as well printed every result twice:
              once inside the folded run, and again as a bare `> kb_search call_…`
              disclosure below the answer (measured 2026-12-09 in the transcript
              screenshots, where six such rows sat under the reply).

              The row still exists and still feeds `resolvedToolResults` — dropping
              it would break pairing on reload. It just has nothing of its own left
              to say. A result with **no** matching assistant row keeps its own
              disclosure, so nothing can become unreachable: `orphanToolRows` below
              holds exactly those.
            */}
            {/*
              `chat_tool_display` supersedes the reasoning-only `chat_reasoning`
              for *default open state*, because two settings that both claim to
              control the same block would disagree the moment one changed.
              `chat_reasoning` still wins when set to an explicit
              expand/collapse, since that is the older, more specific choice.
            */}
            {(() => {
              const effectiveReasoningMode =
                reasoningMode === 'auto' ? mapToolDisplay(toolDisplay) : reasoningMode;
              return transcriptGroups.map((group) => {
                if (group.kind !== 'assistant') {
                  return (
                    <MessageRow
                      key={group.key}
                      message={group.message}
                      toolRoot={toolRoot}
                      toolResults={resolvedToolResults}
                      identity={identity}
                      reasoningMode={effectiveReasoningMode}
                      showStats={showStats}
                      showTimestamp={showTimestamps}
                      showReplyTime={showReplyTime}
                      showModelName={showModelName}
                      modelName={modelLabel}
                      onDelete={(item) => void onDeleteMessage(item)}
                      onBranch={(item) => void onBranchMessage(item)}
                      onEdit={(item) => setEditingId(item.id)}
                      editing={editingId === group.message.id}
                      onEditCancel={() => setEditingId(null)}
                      onEditSubmit={(content) => {
                        setEditingId(null);
                        void onEditMessage(group.message, content);
                      }}
                    />
                  );
                }
                const isLastAssistant =
                  lastAssistantIndex >= 0 &&
                  group.startIndex + group.rows.length - 1 >= lastAssistantIndex;
                const isStreamingTurn = streaming && group.rows.some((row) => row.id === 'streaming');
                return (
                  <AssistantTurnView
                    key={group.key}
                    rows={group.rows}
                    startIndex={group.startIndex}
                    streaming={isStreamingTurn}
                    reasoningMode={effectiveReasoningMode}
                    toolRoot={toolRoot}
                    toolResults={resolvedToolResults}
                    identity={identity}
                    showStats={isStreamingTurn ? true : showStats}
                    streamingStatsHidden={statsMode !== 'live'}
                    showTimestamp={showTimestamps}
                    showReplyTime={showReplyTime}
                    showModelName={showModelName}
                    modelName={modelLabel}
                    canRegenerate={isLastAssistant && !streaming}
                    onDelete={(item) => void onDeleteMessage(item)}
                    onBranch={(item) => void onBranchMessage(item)}
                    onRegenerate={() => void onRegenerateMessage()}
                    onApproveTool={(call) => void onApproveTool(call)}
                    onDenyTool={(call) => void onDenyTool(call)}
                    sessionAllowedNames={sessionAllowedNames}
                    canSessionAllowTool={canSessionAllowTool}
                    onSessionAllowTool={(call) => void onSessionAllowTool?.(call)}
                    permissionLevel={permissionLevel}
                    serverRunManaged={serverRunManaged}
                    busyToolCallIds={busyToolCallIds}
                    toolPreviews={toolPreviews}
                  />
                );
              });
            })()}

            {/* Results with no owning call keep their own disclosure. */}
            {orphanToolRows.map((message) => (
              <MessageRow
                key={message.id}
                message={message}
                toolResults={resolvedToolResults}
                toolNamesByCallId={toolNamesByCallId}
                showStats={false}
              />
            ))}
          </div>
        )}
      </div>

      {/*
        "Back to bottom". Only while the reader has scrolled away — a permanently
        visible button would sit over the transcript for no reason. The docstring
        at the top of this file has promised this since 2.0; it now exists.
      */}
      {awayFromBottom ? (
        <button
          type="button"
          data-testid="chat-jump-latest"
          onClick={jumpToLatest}
          aria-label={translate('chat.scrollBottom')}
          title={translate('chat.scrollBottom')}
          className="absolute bottom-[7.5rem] end-4 z-[var(--z-sticky)] flex items-center gap-1 rounded-full border border-[var(--border)] bg-[var(--surface)] px-2.5 py-1 text-[length:var(--text-2xs)] text-[var(--text-secondary)] shadow-[var(--shadow-pop)] hover:text-[var(--text)]"
        >
          <ArrowDown size={12} aria-hidden="true" />
          {translate('chat.scrollBottom')}
        </button>
      ) : null}

      {/*
        Fixed React mount slot for the composer. CSS classes alone decide whether
        it renders centred under the home greeting, docked at the bottom, or
        (`composerPosition === 'top'`) ordered above the transcript.
      */}
      <div
        className={cn(
          'w-full',
          homeMode
            ? 'max-w-[var(--thread-max)] self-center'
            : cn('shrink-0', composerPosition === 'top' && 'order-first'),
        )}
      >
        {/*
          Resident RAG services live OUTSIDE the transcript scroller, in the
          fixed composer dock: the notice must stay reachable regardless of
          scroll position and across the loading / empty / home branches. It
          renders nothing when no service is running. It sits above the composer
          (and above approvals/errors) rather than overlapping the input.
        */}
        <RagServicesNotice />
        {runApprovalItems && runApprovalItems.length > 0 && onRunApprovalDecide ? (
          <div className="px-[var(--thread-pad)]">
            <RunApprovalPanel
              items={runApprovalItems}
              busy={runApprovalBusy}
              onDecide={onRunApprovalDecide}
              onCancelRun={onCancelRun}
            />
          </div>
        ) : null}
        {inlineError ? (
          <div className="px-[var(--thread-pad)]">
            <div
              data-testid="chat-inline-error"
              role="alert"
              className="mx-auto mb-2 flex w-full max-w-[var(--thread-max)] flex-wrap items-center justify-between gap-2 rounded-[var(--radius-md)] border border-[var(--danger)]/40 bg-[var(--danger-subtle)] px-3 py-2"
            >
              <p className="min-w-0 flex-1 whitespace-pre-wrap break-anywhere text-[length:var(--text-xs)] text-[var(--danger)]">
                {inlineError}
              </p>
              <div className="flex shrink-0 items-center gap-1.5">
                {onInlineErrorAction && inlineErrorActionLabel ? (
                  <button
                    type="button"
                    data-testid="chat-inline-error-action"
                    onClick={onInlineErrorAction}
                    className="rounded-[var(--radius-sm)] border border-[var(--border-control)] bg-[var(--surface)] px-2 py-1 text-[length:var(--text-2xs)] text-[var(--accent-text)]"
                  >
                    {inlineErrorActionLabel}
                  </button>
                ) : null}
                {onRetryInlineError && !streaming ? (
                  <button
                    type="button"
                    data-testid="chat-inline-error-retry"
                    onClick={onRetryInlineError}
                    className="rounded-[var(--radius-sm)] border border-[var(--border-control)] bg-[var(--surface)] px-2 py-1 text-[length:var(--text-2xs)] text-[var(--text)]"
                  >
                    {translate('common.retry')}
                  </button>
                ) : null}
                {onDismissInlineError ? (
                  <button
                    type="button"
                    data-testid="chat-inline-error-dismiss"
                    onClick={onDismissInlineError}
                    className="rounded-[var(--radius-sm)] px-2 py-1 text-[length:var(--text-2xs)] text-[var(--text-secondary)] hover:bg-[var(--hover)]"
                  >
                    {translate('common.close')}
                  </button>
                ) : null}
              </div>
            </div>
          </div>
        ) : null}
        {composerNode}
      </div>


      {/* Reasoning-mode hint: the inspector owns the full control; this states which
          mode is active so the value is visible from the transcript too. */}
      <span className="sr-only" data-testid="chat-mode">
        {reasoningMode}
      </span>
    </div>
  );
}

/**
 * **The tool-folder bar is gone** (2026-11-30).
 *
 * It was a full-width strip under the transcript that merged three unrelated
 * things: a prompt-library button (a feature nobody wanted), a status sentence
 * about the authorized folder, and a folder picker. The user's words: *"界面下栏
 * 包括提示词库与工具目录设定提醒可以取消了…工具目录提醒更是云里雾里"*.
 *
 * All three had a better home or no reason to exist:
 * - the prompt library was removed entirely;
 * - authorizing a folder is a **capability decision**, so it belongs in the tool
 *   pill's popover next to the tool list it enables, not in a permanent strip that
 *   repeats the same sentence in every conversation;
 * - the instance's own `--tools` state is reported by the tools pill too.
 *
 * Removing the strip does not remove the capability: `toolRoot` still comes from
 * the project's working folder or the pill's picker, and the backend still refuses
 * filesystem tools without one.
 */

export { elapsedDuration };
function elapsedDuration(ms: number): string {
  const seconds = Math.max(0, Math.round(ms / 1000));
  if (seconds < 60) return `${seconds}s`;
  return `${Math.floor(seconds / 60)}m${seconds % 60}s`;
}

export { cn };
