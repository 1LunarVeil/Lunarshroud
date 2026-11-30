import { useEffect, useMemo, useRef, useState } from 'react';
import { ArrowDown, MessageSquarePlus, Server, Sparkles } from 'lucide-react';
import type { ChatMessage, ChatToolCall, Instance } from '@/lib/api/types';
import { translate } from '@/lib/i18n';
import { basename, cn } from '@/lib/utils';
import { contextUsage } from '@/lib/ported/chatStream';
import { MessageRow, type ChatIdentity } from '@/components/chat/MessageRow';
import { Composer, type ComposerHandle, type PendingAttachment } from '@/components/chat/Composer';
import { ToolActivityStrip } from '@/components/chat/ToolActivityStrip';
import { useToolActivity } from '@/features/chat/toolActivity';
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
  reasoningMode,
  toolRoot,
  toolResults,
  identity,
  draft,
  onDraftChange,
  onSend,
  onStop,
  composerRef,
  onNewConversation,
  onNavigate,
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
  onToggleDictation,
  dictationState = 'idle',
  dictationError = null,
  onTranscribeAudio,
  onSpeak,
  speaking = false,
}: {
  messages: ChatMessage[];
  live: LiveStreamShape;
  streaming: boolean;
  loading: boolean;
  instance: Instance | null;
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
  /** Omitted when no speech engine is configured; the microphone then does not render. */
  onToggleDictation?: () => void;
  dictationState?: 'idle' | 'recording' | 'transcribing';
  /** A readable reason the last dictation attempt failed (mic denied, dead engine). */
  dictationError?: string | null;
  /** Transcribe an attached audio file; omitted when no engine is configured. */
  onTranscribeAudio?: (file: File) => Promise<string | null>;
  /** Read one assistant reply aloud; omitted when TTS is off or unavailable. */
  onSpeak?: (message: ChatMessage) => void;
  speaking?: boolean;
  toolRoot: string | null;
  toolResults: Record<string, { ok: boolean; content: string }>;
  identity?: ChatIdentity;
  draft: string;
  onDraftChange: (value: string) => void;
  onSend: (attachments: PendingAttachment[]) => void | Promise<void>;
  onStop: () => void;
  composerRef: React.RefObject<ComposerHandle | null>;
  onNewConversation: () => void;
  onNavigate: (page: 'params' | 'observability') => void;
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
}) {
  const scrollerRef = useRef<HTMLDivElement | null>(null);
  const stickToBottom = useRef(true);
  /** Which message is currently being edited in place, if any. */
  const [editingId, setEditingId] = useState<string | number | null>(null);

  const usage = useMemo(
    () => contextUsage(messages as never, instance?.context_size ?? 0),
    [messages, instance?.context_size],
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
    const fromPath = instance?.model_path ? basename(instance.model_path) : '';
    if (fromPath) return fromPath;
    return instance?.name || instance?.runtime_label || null;
  }, [instance?.model_path, instance?.name, instance?.runtime_label]);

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
   * Which calls already have a result.
   *
   * In-memory results cover the current session; persisted `role: "tool"` rows cover
   * everything from before a reload. Both are needed: without the persisted half, a
   * conversation reopened tomorrow shows an "Allow" button for a call that already
   * ran, and pressing it executes the read a second time (and appends a second
   * result row that no longer pairs cleanly). Measured as a follow-on of the H5 fix.
   */
  const resolvedToolResults = useMemo(() => {
    const map: Record<string, { ok: boolean; content: string }> = { ...toolResults };
    for (const message of messages) {
      if (message.role !== 'tool' || !message.tool_call_id) continue;
      if (message.tool_call_id in map) continue;
      map[message.tool_call_id] = { ok: true, content: message.content };
    }
    return map;
  }, [messages, toolResults]);

  const showEmpty = !loading && messages.length === 0 && !streaming;

  /*
    Live tool-status strip. Sourced from the same buffer the streaming row renders
    from (`live.toolCalls`, accumulated by `useChatStream`), debounced by the hook
    so a sub-300 ms call never flashes. Rendered inside the composer's sticky
    container (the `statusStrip` slot) — it must stay visible while the transcript
    scrolls, which is the Unsloth contract's whole point.
  */
  const activity = useToolActivity(live.toolCalls, streaming);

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
      className="relative isolate flex min-h-0 flex-1 flex-col"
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
        className="min-h-0 flex-1 overflow-y-auto"
      >
        {loading ? (
          <LoadingState />
        ) : showEmpty ? (
          <div className="flex h-full items-center justify-center">
            {instance ? (
              <EmptyState
                icon={<MessageSquarePlus size={20} />}
                title={translate('chat.newChat')}
                description={translate('chat.emptyHint2')}
                action={
                  <button
                    type="button"
                    onClick={onNewConversation}
                    className="inline-flex h-[var(--control-h)] items-center gap-1.5 rounded-[var(--radius-md)] fill-primary px-3 text-[length:var(--text-sm)] font-medium"
                  >
                    <Sparkles size={14} aria-hidden="true" />
                    {translate('chat.newChat')}
                  </button>
                }
              />
            ) : (
              // "No instance yet" is the **normal** first-run state, not an error:
              // a red warning triangle on a fresh install tells a new user their
              // app is broken. It offers the one action that fixes it.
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
            )}
          </div>
        ) : (
          <div className="pb-2 pt-4">
            {messages.map((message, index) => (
              <MessageRow
                key={message.id}
                message={message}
                toolRoot={toolRoot}
                toolResults={resolvedToolResults}
                identity={identity}
                toolNamesByCallId={toolNamesByCallId}
                /*
                  `chat_tool_display` supersedes the reasoning-only `chat_reasoning`
                  for *default open state*, because two settings that both claim to
                  control the same block would disagree the moment one changed.
                  `chat_reasoning` still wins when set to an explicit
                  expand/collapse, since that is the older, more specific choice.
                */
                reasoningMode={
                  reasoningMode === 'auto' ? mapToolDisplay(toolDisplay) : reasoningMode
                }
                showStats={showStats}
                showTimestamp={showTimestamps}
                showReplyTime={showReplyTime}
                showModelName={showModelName}
                modelName={modelLabel}
                onSpeak={onSpeak}
                speaking={speaking}
                canRegenerate={index === lastAssistantIndex && !streaming}
                onDelete={(item) => void onDeleteMessage(item)}
                onBranch={(item) => void onBranchMessage(item)}
                onEdit={(item) => setEditingId(item.id)}
                onRegenerate={() => void onRegenerateMessage()}
                onApproveTool={(call) => void onApproveTool(call)}
                onDenyTool={(call) => void onDenyTool(call)}
                sessionAllowedNames={sessionAllowedNames}
                canSessionAllowTool={canSessionAllowTool}
                onSessionAllowTool={(call) => void onSessionAllowTool?.(call)}
                permissionLevel={permissionLevel}
                editing={editingId === message.id}
                onEditCancel={() => setEditingId(null)}
                onEditSubmit={(content) => {
                  setEditingId(null);
                  void onEditMessage(message, content);
                }}
              />
            ))}

            {streaming ? (
              <MessageRow
                message={{
                  id: 'streaming',
                  conversation_id: '',
                  role: 'assistant',
                  content: live.content,
                  reasoning: live.reasoning,
                  tool_call_id: null,
                  /*
                    `chat_stats_mode` decides whether the stats row ticks *during*
                    generation (`live`) or only once the turn settles (`done`).
                    The switch existed in Settings with no consumer at all; the
                    `live` half needs real counters here, so they come from the
                    stream's own `usage` frame rather than from a synthetic
                    estimate. With `done`, this stays `{}` and the row appears
                    when the message is persisted — the previous behaviour.
                  */
                  stats:
                    statsMode === 'live'
                      ? {
                          ...(live.usage ?? {}),
                          // `elapsed` from `useChatStream` is already milliseconds
                          // (`performance.now() - startedAt`), so it is used as-is.
                          elapsed_ms: Math.round(liveElapsed),
                        }
                      : {},
                  created_at: Date.now() / 1000,
                  attachments: [],
                }}
                streaming
                /* `live` keeps the row visible while text arrives. */
                showStats
                streamingStatsHidden={statsMode !== 'live'}
                reasoningMode={
                  reasoningMode === 'auto' ? mapToolDisplay(toolDisplay) : reasoningMode
                }
                toolRoot={toolRoot}
                toolResults={resolvedToolResults}
                identity={identity}
              />
            ) : null}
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

      <Composer
        ref={composerRef}
        value={draft}
        onValueChange={onDraftChange}
        onSend={(attachments) => void onSend(attachments)}
        onStop={onStop}
        streaming={streaming}
        disabled={!instance}
        supportsVision={Boolean(instance?.supports_vision)}
        contextLabel={translate('chat.contextMeter', {
          percent: Math.round(usage.ratio * 100),
        })}
        contextPercent={usage.used === null ? null : Math.round(usage.ratio * 100)}
        sendKey={sendKey}
        position={composerPosition}
        pasteThreshold={pasteThreshold}
        onToggleDictation={onToggleDictation}
        dictationState={dictationState}
        dictationError={dictationError}
        onTranscribeAudio={onTranscribeAudio}
        pills={composerPills}
        statusStrip={activity.visible ? <ToolActivityStrip activity={activity} /> : null}
      />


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
