import { AlertCircle, CheckCircle2, ChevronRight, Clock, ShieldAlert } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { translate } from '@/lib/i18n';
import { cn } from '@/lib/utils';
import { Markdown } from '@/components/chat/Markdown';
import { MessageBoundary } from '@/components/chat/MessageBoundary';
import { ToolCallCard } from '@/components/chat/ToolBlocks';
import { ArtifactLink } from '@/components/chat/ArtifactDialog';
import { ToolGlyph, ToolView, summaryOf, toolViewKind } from '@/components/chat/toolViews';
import { describeCallAction, summarizeTimeline } from '@/features/chat/toolTimeline';
import type { SegmentCall } from '@/features/chat/turnSegments';
import { normalizePermissionLevel, requiresApproval } from '@/features/chat/permissions';
import { reasoningPanelOpen } from '@/lib/ported/chatStream';
import { TOOL_RISK } from '@/lib/ported/chatTools';
import type { ChatToolCall } from '@/lib/api/types';

/**
 * One thinking-and-tooling run, drawn as a single collapsible block.
 *
 * **This replaces two separate blocks that used to be rendered side by side**: a
 * `ReasoningPanel` holding only the thinking text, and a `ToolCallBlock` holding
 * one full-width card per call. On a real question that produced six calls, the
 * transcript became six white cards of JSON with the answer pushed off screen.
 *
 * The header is the whole summary — `思考了 1s · 6 个工具调用` plus the tool names —
 * so a collapsed run is still informative. Expanding reveals the thinking, then one
 * compact row per call, each with its own type-specific view.
 *
 * **A run that needs an answer is never collapsed.** If any call inside is awaiting
 * Allow/Deny, the block forces itself open: hiding the buttons behind a folded
 * header would bury the one interaction the turn is blocked on. That is a hard rule
 * here rather than a preference, because the alternative is a run that looks idle
 * while it is actually parked waiting for a human.
 *
 * Manual toggling always wins afterwards (the same discipline `ReasoningPanel`
 * documents), so a user who opens a finished run does not have it snap shut.
 */
export interface ThinkingRunProps {
  reasoning: string;
  calls: SegmentCall[];
  streaming: boolean;
  /** `collapse` | `streaming` | `expand`, from `chat_tool_display`. */
  mode: string;
  /** True once the turn has settled; a call with no result is then genuinely pending. */
  pending: boolean;
  sessionAllowedNames?: ReadonlySet<string>;
  canSessionAllow?: (name: string) => boolean;
  onApprove?: (call: ChatToolCall) => void;
  onDeny?: (call: ChatToolCall) => void;
  onSessionAllow?: (call: ChatToolCall) => void;
  permissionLevel?: string;
  /** Reasoning time (`stats.reasoning_ms`); omitted when it was never recorded. */
  durationMs?: number | null;
  /** Server-run calls are approved in `RunApprovalPanel`, never locally here. */
  serverRunManaged?: boolean;
  /** Call ids currently executing after an approval click. */
  busyToolCallIds?: ReadonlySet<string>;
}

export function ThinkingRun({
  reasoning,
  calls,
  streaming,
  mode,
  pending,
  sessionAllowedNames,
  canSessionAllow,
  onApprove,
  onDeny,
  onSessionAllow,
  permissionLevel = 'request',
  durationMs,
  serverRunManaged = false,
  busyToolCallIds,
}: ThinkingRunProps) {
  const level = normalizePermissionLevel(permissionLevel);

  /*
    Which calls will render an approval card, and therefore must not be hidden.
    Kept in one place because both the forced-open rule and the header count depend
    on it, and computing it twice is how the two would drift apart.

    **This must match `RunCallRow`'s `useApprovalCard` exactly** (`!result &&
    pending`). It previously also excluded calls whose preview said `ok: false`,
    on the theory that a refused call has no decision to make — but the card still
    renders for it (it shows the refusal reason), so a refused call inside a
    collapsed run became unreachable. Measured 2026-12-10 by the browser acceptance
    suite: an approval scenario with no authorized folder produced `plan.ok=false`,
    the run collapsed, and `[data-testid="tool-calls"]` never appeared. `plan.ok`
    is about whether the call *can* run, not about whether the user has been asked.
  */
  const awaiting = calls.filter(({ call, result }) => {
    if (result || serverRunManaged) return false;
    const name = call.function.name || '';
    if (sessionAllowedNames?.has(name)) return false;
    return pending;
  });
  const forceOpen = awaiting.length > 0;

  const hasReasoning = Boolean(reasoning) || calls.length > 0;

  /*
    Open/close policy comes from `reasoningPanelOpen` — the same function the old
    `ReasoningPanel` used, kept because its precedence rule is the correct one: **a
    manual toggle always beats the automatic behaviour**. Reimplementing it here
    would have put two copies of that rule in the tree, and the failure it prevents
    is invisible in code review (a panel that snaps shut on the message the reader
    just opened) because it only shows up while streaming.
  */
  const [touched, setTouched] = useState(false);
  const [chosen, setChosen] = useState(false);
  const automaticOpen = reasoningPanelOpen({
    mode,
    streaming,
    touched: false,
    hasReasoning,
  });
  const requestedOpen = reasoningPanelOpen({ mode, streaming, touched, chosen, hasReasoning });
  const open = forceOpen || requestedOpen;
  // Keep a manual choice sticky across the streaming→settled transition, which is
  // exactly when `automaticOpen` flips from true to false.
  useEffect(() => {
    if (!touched && chosen !== automaticOpen) setChosen(automaticOpen);
  }, [automaticOpen, chosen, touched]);

  // A run that arrives while the reader is scrolled up must not yank the thread:
  // only scroll the newly-revealed decision into view, once.
  const decidedRef = useRef(false);
  const rootRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!forceOpen) {
      decidedRef.current = false;
      return;
    }
    if (decidedRef.current) return;
    decidedRef.current = true;
    rootRef.current?.scrollIntoView({ block: 'nearest' });
  }, [forceOpen]);

  if (!reasoning && !calls.length) return null;

  const seconds =
    typeof durationMs === 'number' && durationMs > 0
      ? Math.max(1, Math.round(durationMs / 1000))
      : null;
  const timeline = summarizeTimeline(calls);
  const reasoningTail = reasoning.trim().split('\n').filter(Boolean).pop() ?? '';
  const streamingPreview =
    reasoningTail.length > 40 ? `${reasoningTail.slice(0, 39)}…` : reasoningTail;

  return (
    <div
      ref={rootRef}
      data-testid="thinking-run"
      data-open={open}
      className="my-1"
    >
      <button
        type="button"
        onClick={() => {
          if (forceOpen) return; // a decision is waiting; closing would hide it
          setTouched(true);
          setChosen(!open);
        }}
        aria-expanded={open}
        aria-label={translate(open ? 'chat.thinkingRunCollapse' : 'chat.thinkingRunExpand')}
        className={cn(
          'flex w-full items-center gap-1.5 rounded-[var(--radius-sm)] px-1 py-0.5 text-start',
          'text-[length:var(--text-xs)] text-[var(--text-tertiary)]',
          !forceOpen && 'hover:bg-[var(--hover)]',
          !forceOpen && 'hover:text-[var(--text-secondary)]',
          forceOpen && 'cursor-default',
          'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
        )}
      >
        <ChevronRight
          size={13}
          aria-hidden="true"
          className={cn('shrink-0 transition-transform duration-100', open && 'rotate-90')}
        />
        {reasoning || !calls.length ? (
          <>
            <Clock size={12} aria-hidden="true" className="shrink-0 text-[var(--text-tertiary)]" />
            <span className="shrink-0">
              {streaming ? (
                <span className="shimmer-text">{translate('chat.thinkingLive')}</span>
              ) : seconds !== null ? (
                translate('chat.reasoningDone', { seconds: String(seconds) })
              ) : (
                translate('chat.thinking')
              )}
            </span>
          </>
        ) : null}
        {calls.length ? (
          <span className="shrink-0 text-[var(--text-tertiary)]">
            {translate('chat.toolCallsCount', { count: calls.length })}
          </span>
        ) : null}
        {timeline.phrase ? (
          <span className="min-w-0 truncate text-[length:var(--text-2xs)] text-[var(--text-quaternary)]">
            {timeline.phrase}
          </span>
        ) : streaming && streamingPreview ? (
          <span className="min-w-0 truncate text-[length:var(--text-2xs)] text-[var(--text-quaternary)]">
            {streamingPreview}
          </span>
        ) : null}
        {timeline.failed || timeline.denied ? (
          <span className="ms-auto flex shrink-0 items-center gap-1 rounded-[var(--radius-pill)] bg-[var(--danger-subtle)] px-1.5 py-[1px] text-[length:var(--text-2xs)] text-[var(--danger)]">
            <AlertCircle size={10} aria-hidden="true" />
            {timeline.failed
              ? translate('chat.turnFailedCount', { count: timeline.failed })
              : translate('chat.turnDeniedCount', { count: timeline.denied })}
          </span>
        ) : null}
        {forceOpen ? (
          <span
            data-testid="thinking-run-awaiting"
            className="ms-auto flex shrink-0 items-center gap-1 rounded-[var(--radius-pill)] bg-[var(--warning-subtle)] px-1.5 py-[1px] text-[length:var(--text-2xs)] text-[var(--warning)]"
          >
            <ShieldAlert size={10} aria-hidden="true" />
            {translate('chat.toolAwaitingDecision', { count: awaiting.length })}
          </span>
        ) : timeline.ok && !timeline.failed && !timeline.denied ? (
          <CheckCircle2 size={11} aria-hidden="true" className="ms-auto shrink-0 text-[var(--success)]" />
        ) : null}
      </button>
      {open ? (
        <div className="mt-1 flex flex-col gap-2" data-testid="thinking-run-body">
          {reasoning ? (
            <div
              className="trace max-h-[240px] overflow-y-auto pe-2"
              data-testid="thinking-run-reasoning"
            >
              <MessageBoundary fallbackText={reasoning}>
                <Markdown text={reasoning} className="markdown" />
              </MessageBoundary>
            </div>
          ) : null}
          {calls.length ? (
            <div
              data-testid="thinking-run-calls"
              className="flex max-h-[240px] flex-col gap-2 overflow-y-auto rounded-[var(--radius-md)] border border-[var(--tool-run-border)] bg-[var(--tool-run-bg)] px-2.5 py-2"
            >
              {calls.map((entry) => (
                <RunCallRow
                  key={entry.call.id || `${entry.call.function.name}-${summaryOf(entry.call.function.name, entry.args)}`}
                  entry={entry}
                  level={level}
                  pending={pending}
                  serverRunManaged={serverRunManaged}
                  sessionAllowed={
                    !serverRunManaged &&
                    Boolean(
                      entry.call.function.name && sessionAllowedNames?.has(entry.call.function.name),
                    )
                  }
                  canSessionAllow={
                    !serverRunManaged && Boolean(canSessionAllow?.(entry.call.function.name || ''))
                  }
                  onApprove={onApprove}
                  onDeny={onDeny}
                  onSessionAllow={onSessionAllow}
                  busy={Boolean(entry.call.id && busyToolCallIds?.has(entry.call.id))}
                />
              ))}
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

/**
 * One call inside a run.
 *
 * Two states, deliberately different:
 *
 * - **Settled** (a result exists): a compact row — glyph, tool name, summary, a
 *   status dot — with the tool's own view underneath. No approval controls, because
 *   there is nothing left to decide.
 * - **Pending**: the existing `ToolCallCard`, which owns the approval semantics and
 *   the server-resolved preview. Re-implementing those here would be a second copy
 *   of the gate (AGENTS §2.54).
 */
function RunCallRow({
  entry,
  level,
  pending,
  sessionAllowed,
  canSessionAllow,
  onApprove,
  onDeny,
  onSessionAllow,
  serverRunManaged,
  busy,
}: {
  entry: SegmentCall;
  level: string;
  pending: boolean;
  sessionAllowed: boolean;
  canSessionAllow: boolean;
  onApprove?: (call: ChatToolCall) => void;
  onDeny?: (call: ChatToolCall) => void;
  onSessionAllow?: (call: ChatToolCall) => void;
  serverRunManaged: boolean;
  busy: boolean;
}) {
  const { call, args, result, plan } = entry;
  const name = call.function.name || 'tool';
  const summary = summaryOf(name, args);
  const { action, target } = describeCallAction(name, args);
  const status = result ? (result.unknown ? 'unknown' : result.ok ? 'ok' : 'error') : undefined;
  const [detailOpen, setDetailOpen] = useState(false);
  const structuredView = result && toolViewKind(name) !== 'generic';

  /*
    **A result settles the call, whatever the preview thought.** The approval card
    exists to ask a question before something runs; once a result row exists there
    is no question left. Gating on `plan.ok` here was wrong in a way the screenshot
    made obvious: the client-side preview runs without a tool folder, so every file
    and knowledge call came back "refused / not run" *while its result sat right
    below it* — a contradiction the reader cannot resolve.

    The preview is still consulted for a call that has no result, because that is
    exactly when it carries the risk classification the card needs.
  */
  const useApprovalCard = !result && pending && !serverRunManaged;
  if (useApprovalCard) {
    return (
      /*
        `data-testid="tool-calls"` is the historical id for "the region holding the
        calls of this turn", and the browser acceptance suite locates the approval
        buttons through it. A turn can now produce several runs, so the id lives on
        each awaiting call rather than on one wrapper — the spec queries it inside
        the row it opened, and `toBeVisible()` / `getByRole` resolve the same way.
      */
      <div data-testid="tool-calls" data-tool={name}>
        <ToolCallCard
          call={call}
          plan={plan ?? { ok: true, summary }}
          args={args}
          result={result}
          pending={pending}
          sessionAllowed={sessionAllowed}
          autoExecuted={
            !pending &&
            !requiresApproval(
              // `level` was normalized above; `requiresApproval` narrows its own
              // argument, so the value is passed as the normalized union rather
              // than the raw prop string.
              normalizePermissionLevel(level),
              {
                isWrite: TOOL_RISK[name] ? TOOL_RISK[name] !== 'normal' : true,
                risk: plan?.risk ?? 'high',
                tool: name,
              },
            )
          }
          canSessionAllow={canSessionAllow}
          onApprove={onApprove}
          onDeny={onDeny}
          onSessionAllow={onSessionAllow}
          busy={busy}
          serverRunManaged={serverRunManaged}
        />
      </div>
    );
  }

  return (
    <div data-testid="run-call" data-tool={name} className="flex flex-col gap-1">
      <div className="flex items-baseline gap-1.5">
        <ToolGlyph name={name} />
        <span className="shrink-0 text-[length:var(--text-2xs)] font-medium text-[var(--text-secondary)]">
          {action}
        </span>
        <span className="shrink-0 font-mono text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
          {name}
        </span>
        {target ? (
          <span className="min-w-0 truncate font-mono text-[length:var(--text-2xs)] text-[var(--text-quaternary)]">
            {target}
          </span>
        ) : null}
        <span className="ms-auto flex shrink-0 items-center gap-1">
          {status ? (
            <span
              data-testid="run-call-status"
              aria-label={translate(
                status === 'ok'
                  ? 'chat.toolStatusOk'
                  : status === 'error'
                    ? 'chat.toolStatusFailed'
                    : 'chat.toolStatusUnknown',
              )}
              className={cn(
                'size-1.5 rounded-full',
                status === 'ok'
                  ? 'bg-[var(--success)]'
                  : status === 'error'
                    ? 'bg-[var(--danger)]'
                    : 'bg-[var(--text-quaternary)]',
              )}
            />
          ) : null}
        </span>
      </div>
      {!structuredView ? (
        <button
          type="button"
          data-testid="run-call-detail-toggle"
          aria-expanded={detailOpen}
          onClick={() => setDetailOpen((open) => !open)}
          className="self-start ps-[calc(11px+0.375rem)] text-[length:var(--text-2xs)] text-[var(--text-tertiary)] hover:text-[var(--text-secondary)]"
        >
          {translate(detailOpen ? 'chat.turnHideDetails' : 'chat.turnShowDetails')}
        </button>
      ) : null}
      {structuredView || detailOpen ? (
        <div className="ps-[calc(11px+0.375rem)]">
          {result ? (
            <ToolView name={name} args={args} content={result.content} status={status} />
          ) : args ? (
            <pre
              data-testid="tool-args"
              className="max-h-[160px] overflow-auto rounded-[var(--radius-sm)] bg-[var(--surface-sunken)] p-2 font-mono text-[length:var(--text-2xs)] text-[var(--text-secondary)]"
            >
              {JSON.stringify(args, null, 2)}
            </pre>
          ) : null}
        </div>
      ) : null}
      {result?.artifact ? (
        <div className="ps-[calc(11px+0.375rem)]">
          <ArtifactLink artifact={result.artifact} />
        </div>
      ) : null}
      {(structuredView || detailOpen) && result && toolViewKind(name) === 'generic' && !result.content ? (
        <p className="ps-[calc(11px+0.375rem)] text-[length:var(--text-2xs)] text-[var(--text-quaternary)]">
          {translate('chat.toolNoOutput')}
        </p>
      ) : null}
    </div>
  );
}
