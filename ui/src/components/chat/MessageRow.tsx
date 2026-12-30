import { Check, Copy, Pencil, RefreshCw, Sparkles, Split, Trash2, UserRound } from 'lucide-react';
import { memo, useState } from 'react';
import type {
  AgentArtifactMetadata,
  ChatAttachment,
  ChatMessage,
  ChatToolCall,
} from '@/lib/api/types';
import { classifyAttachmentContent, formatAttachmentSize } from '@/lib/ported/attachments';
import { localizeBackendError, translate } from '@/lib/i18n';
import { cn } from '@/lib/utils';
import { Markdown } from '@/components/chat/Markdown';
import { Button } from '@/components/ui/Button';
import { MessageBoundary } from '@/components/chat/MessageBoundary';
import { ThinkingRun } from '@/components/chat/ThinkingRun';
import { Citations } from '@/components/chat/ToolBlocks';
import { ToolResultBlock } from '@/components/chat/ToolBlocks';
import { parseToolCallArguments } from '@/lib/ported/chatTools';
import { turnSegments, type TurnPart } from '@/features/chat/turnSegments';
import { useToolPreviews, type ToolPreview } from '@/features/chat/useToolPreviews';
import { readArtifactMetadata } from '@/features/chat/projectRun';

/**
 * One row in the transcript.
 *
 * Three roles get three visually distinct treatments. That separation is the point
 * — 1.0 rendered a user message as a bright bubble and the assistant's answer as
 * bare text, so the two halves of one exchange did not look like the same product,
 * and tool output looked like the assistant talking.
 *
 * | role | treatment |
 * |---|---|
 * | user | right-aligned tinted bubble, max 80% width |
 * | assistant | full-width prose on the well, no bubble |
 * | tool | data block, collapsed, monospaced |
 * | system | muted aside |
 *
 * Actions are revealed on hover **and** on keyboard focus within the row. Hiding
 * them behind hover only would make them unreachable by keyboard.
 */
export interface MessageRowProps {
  message: ChatMessage;
  streaming?: boolean;
  reasoningMode?: 'auto' | 'expand' | 'collapse' | string;
  toolRoot?: string | null;
  toolResults?: Record<
    string,
    { ok: boolean; content: string; unknown?: boolean; artifact?: AgentArtifactMetadata }
  >;
  toolNamesByCallId?: Record<string, string>;
  /**
   * Display identity (config `chat_user_name` / `chat_assistant_name` and the two
   * avatar values). Passed in rather than read here so one fetch serves every row
   * and a settings change repaints immediately.
   */
  identity?: ChatIdentity;
  /** Show the stats row (config `chat_show_stats`). Defaults to on. */
  showStats?: boolean;
  /**
   * Hide the stats row while the reply is still streaming.
   *
   * Defaults to `true`; `chat_stats_mode: 'live'` passes `false` so the counters
   * appear during generation instead of only when the turn settles.
   */
  streamingStatsHidden?: boolean;
  /** Show when the message was created (config `chat_show_timestamps`). */
  showTimestamp?: boolean;
  /** Show the completion time under an assistant reply (`chat_show_reply_time`). */
  showReplyTime?: boolean;
  /** Show which model answered (`chat_show_model_name`). */
  showModelName?: boolean;
  /**
   * The model label for this row, supplied by the transcript.
   *
   * A message row cannot derive it: the conversation stores `model_key` and the
   * live instance carries `runtime_label`/`model_path`, but which one answered
   * *this* message is only meaningful relative to the conversation's binding. So
   * the value is passed in and `showModelName` decides whether it is shown.
   */
  modelName?: string | null;
  onCopy?: (message: ChatMessage, includeReasoning: boolean) => void;
  onEdit?: (message: ChatMessage) => void;
  onBranch?: (message: ChatMessage) => void;
  onRegenerate?: (message: ChatMessage) => void;
  onDelete?: (message: ChatMessage) => void;
  onApproveTool?: (call: ChatToolCall) => void;
  onDenyTool?: (call: ChatToolCall) => void;
  /** Tools allowed for this session — their calls render without decisions. */
  sessionAllowedNames?: ReadonlySet<string>;
  /** Whether the "always allow this session" decision is offered for a tool name. */
  canSessionAllowTool?: (name: string) => boolean;
  /** Consent level for this run; forwards to the tool card's preview + auto state. */
  permissionLevel?: string;
  onSessionAllowTool?: (call: ChatToolCall) => void;
  /** Server-run tool calls render status only; decisions live in `RunApprovalPanel`. */
  serverRunManaged?: boolean;
  /** Call ids currently executing; approval buttons disable for them. */
  busyToolCallIds?: ReadonlySet<string>;
  /** Server previews already resolved by the page (risk gate), keyed by call id. */
  toolPreviews?: Record<string, ToolPreview>;
  canRegenerate?: boolean;
  /** Render this row as an editor (user messages only). */
  editing?: boolean;
  onEditCancel?: () => void;
  /** Called with the new text; the parent persists it and regenerates. */
  onEditSubmit?: (content: string) => void;
}

/** Display identity shared by every row. Empty fields fall back to the defaults. */
export interface ChatIdentity {
  userName: string;
  assistantName: string;
  userAvatar: string;
  assistantAvatar: string;
}

/**
 * The author chip above a message.
 *
 * Rendered for user and assistant only: tool output and system notices are not
 * "someone speaking", and giving them a face would suggest otherwise.
 *
 * The avatar is deliberately `<img>` for a data URL and a letter otherwise —
 * `classifyAvatar` in the backend already refuses remote URLs, so there is no
 * path here where a missing image turns into a network request.
 */
export function AuthorChip({ role, identity }: { role: 'user' | 'assistant'; identity?: ChatIdentity }) {
  if (!identity) return null;
  const isUser = role === 'user';
  const name = (isUser ? identity.userName : identity.assistantName).trim();
  const avatar = (isUser ? identity.userAvatar : identity.assistantAvatar).trim();
  const fallback = translate(isUser ? 'chat.you' : 'chat.assistant');
  const label = name || fallback;
  // Default config uses "你"/"你" for both avatar letter and name. Use a glyph
  // instead of repeating the same character twice in one chip.
  const defaultAvatar = !avatar && label === fallback;

  return (
    <div className="mb-1 flex items-center gap-1.5" data-testid={`author-${role}`}>
      {avatar.startsWith('data:image/') ? (
        <img
          src={avatar}
          alt=""
          aria-hidden="true"
          draggable={false}
          className="size-[18px] shrink-0 rounded-full object-cover"
        />
      ) : (
        <span
          aria-hidden="true"
          className={cn(
            'grid size-[18px] shrink-0 place-items-center rounded-full text-[length:var(--text-2xs)] font-medium',
            isUser
              ? 'bg-[var(--accent-subtle)] text-[var(--accent-text)]'
              : 'bg-[var(--surface-sunken)] text-[var(--text-secondary)]',
          )}
        >
          {defaultAvatar ? (
            isUser ? <UserRound size={11} /> : <Sparkles size={11} />
          ) : (
            (avatar || label).slice(0, 1)
          )}
        </span>
      )}
      <span className="truncate text-[length:var(--text-2xs)] font-medium text-[var(--text-secondary)]">
        {label}
      </span>
    </div>
  );
}

function AttachmentChips({ attachments }: { attachments: ChatAttachment[] }) {  if (!attachments.length) return null;
  return (
    <div className="mb-1.5 flex flex-wrap gap-1.5">
      {attachments.map((attachment, index) => {
        const kind = classifyAttachmentContent(attachment.content);
        return (
          <span
            key={`${attachment.name}-${index}`}
            title={attachment.name}
            className={cn(
              'inline-flex max-w-[16rem] items-center gap-1.5 rounded-[var(--radius-sm)] border px-1.5 py-1',
              'text-[length:var(--text-2xs)]',
              kind === 'image'
                ? 'border-[var(--accent)]/30 bg-[var(--accent-subtle)] text-[var(--accent-text)]'
                : 'border-[var(--border)] bg-[var(--surface)] text-[length:var(--text-sm)] text-[var(--text-secondary)]',
            )}
          >
            <span className="truncate">{attachment.name || 'attachment'}</span>
            {kind === 'text' ? (
              <span className="shrink-0 tnum text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
                {formatAttachmentSize(attachment.size)}
              </span>
            ) : null}
          </span>
        );
      })}
    </div>
  );
}

function MessageImages({ attachments }: { attachments: ChatAttachment[] }) {
  const images = attachments.filter((attachment) => classifyAttachmentContent(attachment.content) === 'image');
  if (!images.length) return null;
  return (
    <div className="mb-1.5 flex flex-wrap gap-1.5">
      {images.map((image, index) => (
        <img
          key={`${image.name}-${index}`}
          src={image.content}
          alt={image.name || 'Attached image'}
          loading="lazy"
          className="max-h-56 max-w-[min(22rem,100%)] rounded-[var(--radius-md)] border border-[var(--border)] object-contain"
        />
      ))}
    </div>
  );
}

function IconAction({
  label,
  onClick,
  children,
  danger = false,
  testId,
}: {
  label: string;
  onClick: () => void;
  children: React.ReactNode;
  danger?: boolean;
  testId?: string;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      title={label}
      aria-label={label}
      data-testid={testId}
      className={cn(
        'grid size-6 place-items-center rounded-[var(--radius-xs)] transition-colors',
        'text-[length:var(--text-xs)] text-[var(--text-tertiary)]',
        danger
          ? 'hover:bg-[var(--danger-subtle)] hover:text-[var(--danger)]'
          : 'hover:bg-[var(--hover)] hover:text-[var(--text)]',
        'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
      )}
    >
      {children}
    </button>
  );
}

/** One global action bar, shared by user rows and the assistant turn view. */
export function MessageActions({
  message,
  isUser = false,
  canRegenerate = false,
  onCopy,
  onEdit,
  onBranch,
  onRegenerate,
  onDelete,
}: {
  message: ChatMessage;
  isUser?: boolean;
  canRegenerate?: boolean;
  onCopy?: (message: ChatMessage, includeReasoning: boolean) => void;
  onEdit?: (message: ChatMessage) => void;
  onBranch?: (message: ChatMessage) => void;
  onRegenerate?: (message: ChatMessage) => void;
  onDelete?: (message: ChatMessage) => void;
}) {
  const [copied, setCopied] = useState(false);

  const copy = async (includeReasoning: boolean) => {
    if (onCopy) {
      onCopy(message, includeReasoning);
    } else if (typeof navigator !== 'undefined') {
      const reasoning = includeReasoning ? String(message.reasoning ?? '').trim() : '';
      const label = translate('chat.thinking');
      const text = reasoning
        ? `${label}\n\n${reasoning}\n\n${message.content}`
        : message.content;
      await navigator.clipboard.writeText(text);
    }
    setCopied(true);
    setTimeout(() => setCopied(false), 1400);
  };

  return (
    <div
      className={cn(
        'mt-1 flex items-center gap-0.5 opacity-0 transition-opacity duration-100',
        'group-hover:opacity-100 group-focus-within:opacity-100',
        isUser && 'justify-end',
      )}
    >
      <IconAction label={translate('chat.copy')} onClick={() => void copy(false)}>
        {copied ? <Check size={13} aria-hidden="true" /> : <Copy size={13} aria-hidden="true" />}
      </IconAction>
      {message.reasoning ? (
        <IconAction label={translate('chat.copyWithThinking')} onClick={() => void copy(true)}>
          <Copy size={13} aria-hidden="true" />
        </IconAction>
      ) : null}
      {isUser && onEdit ? (
        <IconAction label={translate('chat.edit')} onClick={() => onEdit(message)}>
          <Pencil size={13} aria-hidden="true" />
        </IconAction>
      ) : null}
      {onBranch ? (
        <IconAction label={translate('chat.branch')} onClick={() => onBranch(message)}>
          <Split size={13} aria-hidden="true" />
        </IconAction>
      ) : null}
      {!isUser && canRegenerate && onRegenerate ? (
        <IconAction label={translate('chat.regenerate')} onClick={() => onRegenerate(message)}>
          <RefreshCw size={13} aria-hidden="true" />
        </IconAction>
      ) : null}
      {onDelete ? (
        <IconAction label={translate('common.delete')} onClick={() => onDelete(message)} danger>
          <Trash2 size={13} aria-hidden="true" />
        </IconAction>
      ) : null}
    </div>
  );
}

export const MessageRow = memo(function MessageRow({
  message,
  streaming = false,
  reasoningMode = 'auto',
  toolRoot = null,
  toolResults,
  toolNamesByCallId,
  onCopy,
  onEdit,
  onBranch,
  onRegenerate,
  onDelete,
  onApproveTool,
  onDenyTool,
  sessionAllowedNames,
  canSessionAllowTool,
  onSessionAllowTool,
  permissionLevel,
  serverRunManaged = false,
  busyToolCallIds,
  toolPreviews,
  canRegenerate = false,
  identity,
  showStats = true,
  streamingStatsHidden = true,
  showTimestamp = false,
  showReplyTime = false,
  showModelName = false,
  modelName = null,
  editing = false,
  onEditCancel,
  onEditSubmit,
}: MessageRowProps) {
  const [editDraft, setEditDraft] = useState(message.content);
  const isUser = message.role === 'user';
  const isTool = message.role === 'tool';
  const isSystem = message.role === 'system';

  const toolCalls = Array.isArray(message.stats?.tool_calls) ? (message.stats.tool_calls as ChatToolCall[]) : [];

  /*
    **All hooks run before any early return.** The three role branches below
    (`isTool` / `isSystem` / `isUser`) each return their own tree, so a hook called
    after them would change call order between renders — `eslint`'s
    `rules-of-hooks` caught exactly that when this moved here. The preview request
    is a no-op for a row with no calls, so running it for every role costs nothing.
  */
  const { planFor } = useToolPreviews(toolCalls, toolRoot, permissionLevel ?? 'request');

  const sources = Array.isArray(message.stats?.sources)
    ? (message.stats.sources as Array<{
        index: number;
        title: string;
        page?: number | null;
        heading?: string | null;
        snippet: string;
        ocr?: boolean;
        base_id?: string;
        base_name?: string;
      }>)
    : [];
  /*
    Bases the backend skipped for this turn (`X-LunarShroud-Knowledge-Notes`,
    persisted into `stats.knowledge_notes`). The notes are prose produced by the
    backend (it names the base id and the reason), so they are rendered **as-is**
    inside a localised frame — translating the reason would mean inventing a
    mapping for text that can also carry upstream error detail.
  */
  const knowledgeNotes = Array.isArray(message.stats?.knowledge_notes)
    ? (message.stats.knowledge_notes as unknown[])
        .filter((note): note is string => typeof note === 'string' && note.trim().length > 0)
        .slice(0, 16)
    : [];
  const droppedTurns =
    typeof message.stats?.dropped_turns === 'number' && message.stats.dropped_turns > 0
      ? Math.floor(message.stats.dropped_turns)
      : 0;
  // §2.75: the thinking duration is `reasoning_ms`, not the whole turn's
  // `elapsed_ms` — labelling answer-generation time as "thinking" would
  // overstate it. No reasoning_ms means no duration, never a substituted clock.
  const durationMs =
    typeof message.stats?.reasoning_ms === 'number'
      ? (message.stats.reasoning_ms as number)
      : null;

  const actions = (
    <MessageActions
      message={message}
      isUser={isUser}
      canRegenerate={canRegenerate}
      onCopy={onCopy}
      onEdit={onEdit}
      onBranch={onBranch}
      onRegenerate={onRegenerate}
      onDelete={onDelete}
    />
  );


  if (isTool) {
    const resolved = message.tool_call_id ? toolResults?.[message.tool_call_id] : undefined;
    const artifact =
      readArtifactMetadata(message.stats?.artifact) ?? readArtifactMetadata(resolved?.artifact);
    return (
      <article data-testid="message-tool" data-role="tool" className="group px-[var(--thread-pad)] py-1">
        <div className="mx-auto w-full max-w-[var(--thread-max)]">
          <ToolResultBlock
            name={toolNamesByCallId?.[message.tool_call_id ?? ''] ?? null}
            content={message.content}
            toolCallId={message.tool_call_id}
            status={resolved ? (resolved.unknown ? 'unknown' : resolved.ok ? 'ok' : 'error') : undefined}
            artifact={artifact}
          />
        </div>
      </article>
    );
  }

  if (isSystem) {
    return (
      <article data-testid="message-system" data-role="system" className="group px-[var(--thread-pad)] py-1.5">
        <div className="mx-auto w-full max-w-[var(--thread-max)]">
          <div className="rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--surface-sunken)] px-3 py-2 text-[length:var(--text-xs)] text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
            <MessageBoundary fallbackText={message.content}>
              <Markdown text={message.content} />
            </MessageBoundary>
          </div>
        </div>
      </article>
    );
  }

  if (isUser) {
    if (editing && onEditSubmit) {
      return (
        <article data-testid="message-user-editing" data-role="user" className="group px-[var(--thread-pad)] py-1.5">
          <div className="mx-auto flex w-full max-w-[var(--thread-max)] flex-col items-end gap-1.5">
            <textarea
              autoFocus
              aria-label={translate('chat.edit')}
              value={editDraft}
              onChange={(event) => setEditDraft(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Escape') {
                  event.preventDefault();
                  setEditDraft(message.content);
                  onEditCancel?.();
                }
                // Enter saves, Shift+Enter is a newline — the same contract as the
                // composer, so editing does not require relearning the keyboard.
                if (event.key === 'Enter' && !event.shiftKey) {
                  event.preventDefault();
                  if (editDraft.trim()) onEditSubmit(editDraft);
                }
              }}
              rows={Math.min(14, Math.max(3, editDraft.split('\n').length))}
              className={cn(
                'w-full resize-y rounded-[var(--radius-lg)] border border-[var(--border-focus)] bg-[var(--surface)]',
                'px-3 py-2 text-[length:var(--text-md)] leading-[var(--leading-cjk)]',
              )}
            />
            <div className="flex items-center gap-2">
              <span className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                {translate('chat.editHelp')}
              </span>
              <Button
                variant="ghost"
                size="sm"
                onClick={() => {
                  setEditDraft(message.content);
                  onEditCancel?.();
                }}
              >
                {translate('common.cancel')}
              </Button>
              <Button
                variant="primary"
                size="sm"
                disabled={!editDraft.trim() || editDraft === message.content}
                onClick={() => onEditSubmit(editDraft)}
              >
                {translate('chat.editSave')}
              </Button>
            </div>
          </div>
        </article>
      );
    }

    return (
      <article
        data-testid="message-user"
        data-role="user"
        className="group px-[var(--thread-pad)] py-1.5"
      >
        <div className="mx-auto flex w-full max-w-[var(--thread-max)] flex-col items-end">
          <AuthorChip role="user" identity={identity} />
          <div
            className={cn(
              'max-w-[80%] rounded-[var(--radius-xl)] px-3.5 py-2',
              'bg-[var(--bubble-user)] text-[var(--text)]',
              'whitespace-pre-wrap break-anywhere text-[length:var(--text-md)] leading-[var(--leading-cjk)]',
            )}
          >
            <MessageImages attachments={message.attachments} />
            <AttachmentChips attachments={message.attachments} />
            {message.content}
          </div>
          {actions}
        </div>
      </article>
    );
  }

  // Assistant.
  /*
    **One turn, drawn as the sequence it actually was.** Thinking and tool calls are
    folded into `ThinkingRun` blocks and answer text stays as prose, in the order it
    happened. Before this, the row rendered `ReasoningPanel` and `ToolCallBlock`
    side by side regardless of what the model did, so a turn with six searches became
    six full-width JSON cards above the answer (measured 2026-12-09 against the
    user's own screenshots). `turnSegments` owns the rule; this only maps segments to
    components.

    The server preview lives in `useToolPreviews` (called above, before the early
    returns) so the card's `risk` is the backend's classification — never a guess
    (AGENTS §2.54).
  */
  /*
    A single assistant row that carries both prose and `tool_calls` is the model's
    preamble ("I'll read the file now") followed by the calls — not an answer that
    came after them. Putting `content` before `toolCalls` keeps that intro above
    the tool cards instead of dropping it underneath them.
  */
  const parts: TurnPart[] = [];
  if (message.reasoning) parts.push({ type: 'reasoning', text: message.reasoning });
  if (message.content) parts.push({ type: 'text', text: message.content });
  for (const call of toolCalls) {
    const cached = call.id && toolPreviews ? toolPreviews[call.id] : undefined;
    parts.push({
      type: 'tool',
      call: {
        call,
        args: parseToolCallArguments(call.function.arguments),
        plan: cached ? { ...cached } : planFor(call),
        result: call.id ? toolResults?.[call.id] : undefined,
      },
    });
  }
  const segments = turnSegments(parts);
  const errorText =
    typeof message.stats?.error === 'string' && message.stats.error.trim().length > 0
      ? message.stats.error
      : null;
  const stopped = message.stats?.stopped === true;

  return (
    <article data-testid="message-assistant" data-role="assistant" className="group px-[var(--thread-pad)] py-1.5">
      <div className="mx-auto w-full max-w-[var(--thread-max)]">
        <AuthorChip role="assistant" identity={identity} />
        {segments.map((segment) =>
          segment.kind === 'run' ? (
            <ThinkingRun
              key={segment.key}
              reasoning={segment.reasoning}
              calls={segment.calls}
              streaming={streaming}
              mode={reasoningMode}
              pending={!streaming}
              sessionAllowedNames={sessionAllowedNames}
              canSessionAllow={canSessionAllowTool}
              onApprove={onApproveTool}
              onDeny={onDenyTool}
              onSessionAllow={onSessionAllowTool}
              permissionLevel={permissionLevel ?? 'request'}
              durationMs={durationMs}
              serverRunManaged={serverRunManaged}
              busyToolCallIds={busyToolCallIds}
            />
          ) : (
            <MessageBoundary key={segment.key} fallbackText={segment.text}>
              <Markdown text={segment.text} />
            </MessageBoundary>
          ),
        )}
        {errorText ? (
          <div
            data-testid="message-error-card"
            role="alert"
            className="mt-2 rounded-[var(--radius-md)] border border-[var(--danger)]/40 bg-[var(--danger-subtle)] px-3 py-2"
          >
            <p className="whitespace-pre-wrap break-anywhere text-[length:var(--text-xs)] text-[var(--danger)]">
              {localizeBackendError(errorText)}
            </p>
            {onRegenerate && !streaming ? (
              <Button
                variant="secondary"
                size="sm"
                className="mt-2"
                data-testid="message-error-retry"
                onClick={() => onRegenerate(message)}
              >
                {translate('common.retry')}
              </Button>
            ) : null}
          </div>
        ) : null}
        {stopped ? (
          <span
            data-testid="message-stopped-badge"
            className="mt-1.5 inline-flex items-center rounded-[var(--radius-pill)] bg-[var(--surface-sunken)] px-2 py-[1px] text-[length:var(--text-2xs)] text-[var(--text-tertiary)]"
          >
            {translate('badge.stopped')}
          </span>
        ) : null}
        {!message.content && !toolCalls.length && !message.reasoning && streaming ? (
          <div className="flex items-center gap-1 py-1" aria-live="polite" aria-label={translate('chat.sending')}>
            <span className="size-1.5 animate-bounce rounded-full bg-[var(--text-quaternary)] [animation-delay:-0.3s]" />
            <span className="size-1.5 animate-bounce rounded-full bg-[var(--text-quaternary)] [animation-delay:-0.15s]" />
            <span className="size-1.5 animate-bounce rounded-full bg-[var(--text-quaternary)]" />
          </div>
        ) : null}
        {knowledgeNotes.length ? <KnowledgeNotes notes={knowledgeNotes} /> : null}
        {sources.length ? <Citations sources={sources} /> : null}
        {droppedTurns > 0 ? (
          <div className="mt-1 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
            {translate('chat.droppedTurns', { count: droppedTurns })}
          </div>
        ) : null}
        {/*
          Per-message statistics, restored from 1.0: tokens · tok/s · elapsed.
          The keys already existed in both dictionaries (`chat.statsTokens`,
          `chat.statsTime`) with no call site, and the values were already being
          persisted into `stats` on every reply — the only missing piece was this
          line. Only rendered when a number is actually present, so an aborted or
          usage-less reply does not show "0 tokens · — tok/s".
        */}
        <MessageStats
          stats={message.stats}
          streaming={streaming}
          /*
            `chat_stats_mode: 'live'` is the only case where the row shows while
            the reply is still arriving. Everything else keeps the 1.0 behaviour:
            no counters until the turn is persisted, because a half-filled row
            ("12 tokens · — tok/s") reads as a defect rather than as progress.
          */
          streamingStatsHidden={streamingStatsHidden ?? true}
          show={showStats}
          createdAt={message.created_at}
          showTimestamp={showTimestamp}
          showReplyTime={showReplyTime}
          showModelName={showModelName}
          modelName={modelName}
        />
        {actions}
      </div>
    </article>
  );
});

/**
 * Which bound knowledge bases the backend skipped for this turn.
 *
 * A **notice**, not an error: the answer still came from the remaining bases, so
 * this must not read like a failure of the turn. It is a `<p>` (not a dialog, not
 * `role="alert"`) because nothing needs to be acknowledged — replacing the reply
 * with a warning would hide the very answer the user asked for.
 *
 * The note text itself is backend prose (base id + reason, possibly with upstream
 * detail). It is rendered verbatim inside a localised frame rather than
 * pattern-matched into a translation: a "reason" the UI half-translated would be
 * worse than the original sentence, and `localizeBackendError` is for errors, not
 * for notices.
 */
export function KnowledgeNotes({ notes }: { notes: string[] }) {
  return (
    <p
      data-testid="knowledge-notes"
      className="mt-1 flex flex-wrap items-baseline gap-x-1.5 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]"
    >
      <span className="shrink-0 font-medium">
        {translate('chat.knowledgeNotesTitle', { count: notes.length })}
      </span>
      <span className="min-w-0 break-anywhere">{notes.join('；')}</span>
    </p>
  );
}

export function MessageStats({
  stats,
  streaming,
  streamingStatsHidden = true,
  show = true,
  createdAt,
  showTimestamp = false,
  showReplyTime = false,
  showModelName = false,
  modelName,
}: {
  stats?: Record<string, unknown>;
  streaming?: boolean;
  /**
   * Suppress the row while streaming. Defaults to `true` (the 1.0 behaviour);
   * `chat_stats_mode: 'live'` passes `false` so counters tick during generation.
   */
  streamingStatsHidden?: boolean;
  /** `chat_show_stats === 'never'` hides the whole row. */
  show?: boolean;
  createdAt?: number | string | null;
  showTimestamp?: boolean;
  /** `chat_show_reply_time`: the completion time, distinct from the sent-at stamp. */
  showReplyTime?: boolean;
  /** `chat_show_model_name`: which model answered. */
  showModelName?: boolean;
  /** The model label to show; omitted means "unknown", and nothing is rendered. */
  modelName?: string | null;
}) {
  if (streaming && streamingStatsHidden) return null;
  const number = (key: string): number | null => {
    const value = stats?.[key];
    return typeof value === 'number' && Number.isFinite(value) ? value : null;
  };

  const parts: string[] = [];
  if (show && stats) {
    const total = number('total_tokens');
    const completion = number('completion_tokens');
    const prefillSpeed = number('prompt_per_second');
    const decodeSpeed = number('predicted_per_second');
    const elapsed = number('elapsed_ms');
    const tokens = total ?? completion;
    if (tokens !== null) {
      parts.push(translate('chat.statsTokens', { count: Math.round(tokens) }));
    }
    // Native llama-server timings: prefill is the prompt pass, decode is the
    // generated reply. Each is shown only when the upstream actually reported
    // it, so old rows without timings keep the plain token/elapsed line.
    if (prefillSpeed !== null && prefillSpeed > 0) {
      parts.push(translate('chat.statsPrefill', { speed: prefillSpeed.toFixed(1) }));
    }
    if (decodeSpeed !== null && decodeSpeed > 0) {
      parts.push(translate('chat.statsDecode', { speed: decodeSpeed.toFixed(1) }));
    }
    if (elapsed !== null) {
      const seconds = Math.max(0, elapsed / 1000);
      parts.push(translate('chat.statsTime', { seconds: seconds.toFixed(1) }));
    }
  }

  // The timestamp honours its own setting independently: someone who hides token
  // counts may still want "when was this said".
  if (showTimestamp) {
    const seconds =
      typeof createdAt === 'number'
        ? createdAt
        : typeof createdAt === 'string' && createdAt
          ? Number(createdAt)
          : Number.NaN;
    if (Number.isFinite(seconds) && seconds > 0) {
      parts.push(new Date(seconds * 1000).toLocaleString());
    }
  }

  /*
    Reply time: `stats.completed_at` when the backend recorded one, otherwise the
    send time + elapsed. Both are real values; nothing is invented when neither is
    available, because a made-up clock reading is worse than a missing one.
  */
  if (showReplyTime) {
    const completed = number('completed_at');
    const elapsed = number('elapsed_ms');
    const sent = typeof createdAt === 'number' ? createdAt : Number(createdAt);
    const at =
      completed ?? (Number.isFinite(sent) && elapsed !== null ? sent + elapsed / 1000 : null);
    if (at !== null) {
      parts.push(translate('chat.repliedAt', { time: new Date(at * 1000).toLocaleTimeString() }));
    }
  }

  // Model name: labelled, so "MiMo-V2.6" in a stats line is not mistaken for a
  // token count.
  if (showModelName && modelName) {
    parts.push(translate('chat.repliedBy', { model: modelName }));
  }

  if (!parts.length) return null;

  return (
    <p
      className="mt-1 text-[length:var(--text-2xs)] tnum text-[var(--text-tertiary)]"
      data-testid="message-stats"
    >
      {parts.join(' · ')}
    </p>
  );
}

export { Markdown };
