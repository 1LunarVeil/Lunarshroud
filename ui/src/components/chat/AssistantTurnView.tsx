import { AlertCircle, CheckCircle2, ChevronRight, ShieldAlert, Sparkles } from 'lucide-react';
import { useState } from 'react';
import type { AgentArtifactMetadata, ChatMessage, ChatToolCall } from '@/lib/api/types';
import { localizeBackendError, translate } from '@/lib/i18n';
import { cn } from '@/lib/utils';
import { Markdown } from '@/components/chat/Markdown';
import { MessageBoundary } from '@/components/chat/MessageBoundary';
import { AuthorChip, KnowledgeNotes, MessageActions, MessageStats } from '@/components/chat/MessageRow';
import { ThinkingRun } from '@/components/chat/ThinkingRun';
import { Citations } from '@/components/chat/ToolBlocks';
import { parseToolCallArguments } from '@/lib/ported/chatTools';
import { turnSegments, type TurnPart } from '@/features/chat/turnSegments';
import { summarizeTimeline } from '@/features/chat/toolTimeline';
import { useToolPreviews, type ToolPreview } from '@/features/chat/useToolPreviews';
import type { ChatIdentity } from '@/components/chat/MessageRow';
import { normalizePermissionLevel } from '@/features/chat/permissions';

/**
 * One user question and the entire assistant/tool exchange it produced.
 *
 * The backend records one assistant row per model iteration, so a single
 * question with three tool batches used to render as three independent cards —
 * three author chips, three stats lines, three action bars (the "回复设计差"
 * complaint). This component folds those rows into one turn:
 *
 *   1. compact one-line reasoning fold (never mixed into the tool cards)
 *   2. one aggregated tool timeline row, expanded only on demand or when a
 *      decision is pending
 *   3. answer prose interleaved in its original chronological order
 *   4. one tail: knowledge notes, citations, status, stats, actions
 *
 * Storage is untouched. §2.75's hard rules still hold: a pending decision is
 * never folded away, a call with a result is never asked about again, `stats.ok`
 * is the source of truth, and no pseudo shell command is assembled.
 */
export interface AssistantTurnViewProps {
  rows: ChatMessage[];
  /** Index of the first row in the whole transcript, for stable segment keys. */
  startIndex: number;
  streaming?: boolean;
  reasoningMode?: string;
  toolRoot?: string | null;
  toolResults?: Record<
    string,
    { ok: boolean; content: string; unknown?: boolean; artifact?: AgentArtifactMetadata }
  >;
  identity?: ChatIdentity;
  showStats?: boolean;
  streamingStatsHidden?: boolean;
  showTimestamp?: boolean;
  showReplyTime?: boolean;
  showModelName?: boolean;
  modelName?: string | null;
  onCopy?: (message: ChatMessage, includeReasoning: boolean) => void;
  onBranch?: (message: ChatMessage) => void;
  onRegenerate?: (message: ChatMessage) => void;
  onDelete?: (message: ChatMessage) => void;
  onApproveTool?: (call: ChatToolCall) => void;
  onDenyTool?: (call: ChatToolCall) => void;
  sessionAllowedNames?: ReadonlySet<string>;
  canSessionAllowTool?: (name: string) => boolean;
  onSessionAllowTool?: (call: ChatToolCall) => void;
  permissionLevel?: string;
  serverRunManaged?: boolean;
  busyToolCallIds?: ReadonlySet<string>;
  toolPreviews?: Record<string, ToolPreview>;
  canRegenerate?: boolean;
}

function sumNumber(rows: readonly ChatMessage[], key: string): number | null {
  let total = 0;
  let seen = false;
  for (const row of rows) {
    const value = row.stats?.[key];
    if (typeof value === 'number' && Number.isFinite(value)) {
      total += value;
      seen = true;
    }
  }
  return seen ? total : null;
}

function maxNumber(rows: readonly ChatMessage[], key: string): number | null {
  let max: number | null = null;
  for (const row of rows) {
    const value = row.stats?.[key];
    if (typeof value === 'number' && Number.isFinite(value)) {
      max = max === null ? value : Math.max(max, value);
    }
  }
  return max;
}

export function AssistantTurnView({
  rows,
  startIndex,
  streaming = false,
  reasoningMode = 'auto',
  toolRoot = null,
  toolResults,
  identity,
  showStats = true,
  streamingStatsHidden = true,
  showTimestamp = false,
  showReplyTime = false,
  showModelName = false,
  modelName = null,
  onCopy,
  onBranch,
  onRegenerate,
  onDelete,
  onApproveTool,
  onDenyTool,
  sessionAllowedNames,
  canSessionAllowTool,
  onSessionAllowTool,
  permissionLevel = 'request',
  serverRunManaged = false,
  busyToolCallIds,
  toolPreviews,
  canRegenerate = false,
}: AssistantTurnViewProps) {
  const assistantRows = rows.filter((row) => row.role === 'assistant');
  const allCalls: ChatToolCall[] = [];
  for (const row of assistantRows) {
    const calls = Array.isArray(row.stats?.tool_calls)
      ? (row.stats.tool_calls as ChatToolCall[])
      : [];
    allCalls.push(...calls);
  }

  // Hooks before any early return: the server preview is the one gate for risk.
  const { planFor } = useToolPreviews(allCalls, toolRoot, permissionLevel ?? 'request');
  const [detailsOpen, setDetailsOpen] = useState(false);
  const [reasoningOpen, setReasoningOpen] = useState(false);

  const parts: TurnPart[] = [];
  const reasoningChunks: string[] = [];
  for (const row of assistantRows) {
    if (row.reasoning) {
      reasoningChunks.push(row.reasoning);
      parts.push({ type: 'reasoning', text: row.reasoning });
    }
    if (row.content) parts.push({ type: 'text', text: row.content });
    const calls = Array.isArray(row.stats?.tool_calls)
      ? (row.stats.tool_calls as ChatToolCall[])
      : [];
    for (const call of calls) {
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
  }
  const segments = turnSegments(parts, startIndex);
  const runs = segments.filter((segment) => segment.kind === 'run');
  const allSegmentCalls = runs.flatMap((segment) => (segment.kind === 'run' ? segment.calls : []));
  const timeline = summarizeTimeline(allSegmentCalls);
  const reasoning = reasoningChunks.join('\n\n');

  // A decision must never be folded away (§2.75).
  const awaiting = allSegmentCalls.filter(({ call, result }) => {
    if (result || serverRunManaged) return false;
    const name = call.function.name || '';
    if (sessionAllowedNames?.has(name)) return false;
    return !streaming;
  }).length;
  const forceDetails = awaiting > 0;
  const showDetails = forceDetails || detailsOpen;

  const reasoningMs = maxNumber(assistantRows, 'reasoning_ms');
  const elapsedMs = maxNumber(assistantRows, 'elapsed_ms');
  const reasoningDuration =
    typeof reasoningMs === 'number' && reasoningMs > 0
      ? (reasoningMs / 1000).toFixed(1)
      : null;
  const reasoningTail = reasoning.trim().split('\n').filter(Boolean).pop() ?? '';
  const reasoningPreview = reasoningTail.length > 40 ? `${reasoningTail.slice(0, 39)}…` : reasoningTail;

  const aggregatedStats: Record<string, unknown> = {};
  for (const row of assistantRows) {
    for (const [key, value] of Object.entries(row.stats ?? {})) {
      if (value !== undefined && value !== null) aggregatedStats[key] = value;
    }
  }
  const totalTokens = sumNumber(assistantRows, 'total_tokens');
  const promptTokens = sumNumber(assistantRows, 'prompt_tokens');
  const completionTokens = sumNumber(assistantRows, 'completion_tokens');
  if (totalTokens !== null) aggregatedStats.total_tokens = totalTokens;
  if (promptTokens !== null) aggregatedStats.prompt_tokens = promptTokens;
  if (completionTokens !== null) aggregatedStats.completion_tokens = completionTokens;
  if (elapsedMs !== null) aggregatedStats.elapsed_ms = elapsedMs;
  const speed = maxNumber(assistantRows, 'predicted_per_second');
  if (speed !== null) aggregatedStats.predicted_per_second = speed;
  const promptSpeed = maxNumber(assistantRows, 'prompt_per_second');
  if (promptSpeed !== null) aggregatedStats.prompt_per_second = promptSpeed;

  const errorText = assistantRows.reduce<string | null>((last, row) => {
    const value = row.stats?.error;
    return typeof value === 'string' && value.trim() ? value : last;
  }, null);
  const stopped = assistantRows.some((row) => row.stats?.stopped === true);
  const sources = Array.isArray(aggregatedStats.sources)
    ? (aggregatedStats.sources as Array<{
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
  const knowledgeNotes = Array.isArray(aggregatedStats.knowledge_notes)
    ? (aggregatedStats.knowledge_notes as unknown[])
        .filter((note): note is string => typeof note === 'string' && note.trim().length > 0)
        .slice(0, 16)
    : [];
  const droppedTurns =
    typeof aggregatedStats.dropped_turns === 'number' && aggregatedStats.dropped_turns > 0
      ? Math.floor(aggregatedStats.dropped_turns)
      : 0;
  const lastRow = assistantRows[assistantRows.length - 1];

  return (
    <article
      data-testid="message-assistant"
      data-role="assistant"
      className="group px-[var(--thread-pad)] py-1.5"
    >
      <div className="mx-auto w-full max-w-[var(--thread-max)]">
        <AuthorChip role="assistant" identity={identity} />

        {reasoning ? (
          <div data-testid="turn-reasoning" className="my-1">
            <button
              type="button"
              data-testid="turn-reasoning-toggle"
              aria-expanded={reasoningOpen}
              onClick={() => setReasoningOpen((open) => !open)}
              className="flex w-full items-center gap-1.5 rounded-[var(--radius-sm)] px-1 py-0.5 text-start text-[length:var(--text-xs)] text-[var(--text-tertiary)] hover:bg-[var(--hover)] hover:text-[var(--text-secondary)] focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]"
            >
              <ChevronRight
                size={12}
                aria-hidden="true"
                className={cn('shrink-0 transition-transform duration-100', reasoningOpen && 'rotate-90')}
              />
              <Sparkles size={11} aria-hidden="true" className="shrink-0 text-[var(--text-tertiary)]" />
              {streaming ? (
                <span className="shrink-0 shimmer-text">{translate('chat.thinkingLive')}</span>
              ) : reasoningDuration ? (
                <span className="shrink-0 tnum">
                  {translate('chat.reasoningDone', { seconds: reasoningDuration })}
                </span>
              ) : (
                <span className="shrink-0">{translate('chat.turnReasoning')}</span>
              )}
              {!reasoningOpen && streaming && reasoningPreview ? (
                <span className="min-w-0 truncate text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                  {reasoningPreview}
                </span>
              ) : null}
            </button>
            {reasoningOpen ? (
              <div
                className="trace mt-1 max-h-[240px] overflow-y-auto pe-2"
                data-testid="turn-reasoning-body"
              >
                <MessageBoundary fallbackText={reasoning}>
                  <Markdown text={reasoning} className="markdown" />
                </MessageBoundary>
              </div>
            ) : null}
          </div>
        ) : null}

        {allSegmentCalls.length ? (
          <div data-testid="tool-timeline" className="my-1.5">
            <button
              type="button"
              data-testid="tool-timeline-toggle"
              aria-expanded={showDetails}
              onClick={() => {
                if (forceDetails) return;
                setDetailsOpen((open) => !open);
              }}
              className={cn(
                'flex w-full items-center gap-1.5 rounded-[var(--radius-sm)] border border-[var(--tool-run-border)] bg-[var(--tool-run-bg)] px-2.5 py-1.5 text-start',
                'text-[length:var(--text-xs)] text-[var(--text-secondary)]',
                forceDetails
                  ? 'cursor-default'
                  : 'hover:bg-[var(--hover)] focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
              )}
            >
              <ChevronRight
                size={13}
                aria-hidden="true"
                className={cn('shrink-0 transition-transform duration-100', showDetails && 'rotate-90')}
              />
              {timeline.failed || timeline.denied ? (
                <AlertCircle size={12} aria-hidden="true" className="shrink-0 text-[var(--danger)]" />
              ) : (
                <CheckCircle2 size={12} aria-hidden="true" className="shrink-0 text-[var(--success)]" />
              )}
              <span className="min-w-0 truncate">{timeline.phrase}</span>
              {timeline.failed ? (
                <span className="shrink-0 rounded-[var(--radius-pill)] bg-[var(--danger-subtle)] px-1.5 py-[1px] text-[length:var(--text-2xs)] text-[var(--danger)]">
                  {translate('chat.turnFailedCount', { count: timeline.failed })}
                </span>
              ) : null}
              {timeline.denied ? (
                <span className="shrink-0 rounded-[var(--radius-pill)] bg-[var(--danger-subtle)] px-1.5 py-[1px] text-[length:var(--text-2xs)] text-[var(--danger)]">
                  {translate('chat.turnDeniedCount', { count: timeline.denied })}
                </span>
              ) : null}
              {forceDetails ? (
                <span
                  data-testid="thinking-run-awaiting"
                  className="ms-auto flex shrink-0 items-center gap-1 rounded-[var(--radius-pill)] bg-[var(--warning-subtle)] px-1.5 py-[1px] text-[length:var(--text-2xs)] text-[var(--warning)]"
                >
                  <ShieldAlert size={10} aria-hidden="true" />
                  {translate('chat.toolAwaitingDecision', { count: awaiting })}
                </span>
              ) : timeline.pending ? (
                <span className="ms-auto shrink-0 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                  {translate('chat.turnPendingCount', { count: timeline.pending })}
                </span>
              ) : null}
            </button>

            {showDetails ? (
              <div className="mt-1.5 flex flex-col gap-1.5 border-s border-[var(--tool-run-border)] ps-2">
                {runs.map((segment) =>
                  segment.kind === 'run' ? (
                    <ThinkingRun
                      key={segment.key}
                      /*
                        The turn-level reasoning fold owns the thinking text and
                        its independent `reasoning_ms` duration; passing either
                        again here would print the same reasoning twice and stamp
                        every tool row with the whole turn's elapsed time.
                      */
                      reasoning=""
                      calls={segment.calls}
                      streaming={streaming}
                      mode={showDetails ? 'expand' : reasoningMode}
                      pending={!streaming}
                      sessionAllowedNames={sessionAllowedNames}
                      canSessionAllow={canSessionAllowTool}
                      onApprove={onApproveTool}
                      onDeny={onDenyTool}
                      onSessionAllow={onSessionAllowTool}
                      permissionLevel={normalizePermissionLevel(permissionLevel)}
                      durationMs={null}
                      serverRunManaged={serverRunManaged}
                      busyToolCallIds={busyToolCallIds}
                    />
                  ) : null,
                )}
              </div>
            ) : null}
          </div>
        ) : null}

        {segments.map((segment) =>
          segment.kind === 'answer' ? (
            <MessageBoundary key={segment.key} fallbackText={segment.text}>
              <Markdown text={segment.text} />
            </MessageBoundary>
          ) : null,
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
            {onRegenerate && !streaming && (lastRow ?? rows[0]) ? (
              <button
                type="button"
                data-testid="message-error-retry"
                onClick={() => onRegenerate((lastRow ?? rows[0]) as ChatMessage)}
                className="mt-2 rounded-[var(--radius-sm)] border border-[var(--border-control)] px-2 py-1 text-[length:var(--text-xs)] text-[var(--text)]"
              >
                {translate('common.retry')}
              </button>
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
        {!assistantRows.some((row) => row.content) && !allSegmentCalls.length && !reasoning && streaming ? (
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
        <MessageStats
          stats={aggregatedStats}
          streaming={streaming}
          streamingStatsHidden={streamingStatsHidden ?? true}
          show={showStats}
          createdAt={lastRow?.created_at}
          showTimestamp={showTimestamp}
          showReplyTime={showReplyTime}
          showModelName={showModelName}
          modelName={modelName}
        />
        {lastRow ? (
          <MessageActions
            message={lastRow}
            canRegenerate={canRegenerate}
            onCopy={onCopy}
            onBranch={onBranch}
            onRegenerate={onRegenerate}
            onDelete={onDelete}
          />
        ) : null}
      </div>
    </article>
  );
}
