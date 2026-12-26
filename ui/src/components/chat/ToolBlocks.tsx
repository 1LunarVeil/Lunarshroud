import { ChevronRight } from 'lucide-react';
import { useEffect, useRef } from 'react';
import type { AgentArtifactMetadata, ChatToolCall } from '@/lib/api/types';
import { translate } from '@/lib/i18n';
import { cn } from '@/lib/utils';
import { Markdown } from '@/components/chat/Markdown';
import { ArtifactLink } from '@/components/chat/ArtifactDialog';

/**
 * A `tool` message: the result of a call the model made.
 *
 * 1.0 had no dedicated component for these — every non-user role rendered as an
 * assistant bubble, so a tool's raw output appeared as if the assistant had said
 * it. That is both confusing and wrong: output is data, not prose.
 *
 * The block shows the tool name, collapsible output, and an explicit error tone
 * when the call failed. **`ok` must be passed in**: it used to default to a
 * neutral look for everything, because no caller supplied `isError`, so a refused
 * call and a successful one were visually identical (2026-12-09).
 */
export function ToolResultBlock({
  name,
  content,
  toolCallId,
  status,
  artifact,
}: {
  name?: string | null;
  content: string;
  toolCallId?: string | null;
  /** `undefined` = the outcome was never recorded; render neutral, claim nothing. */
  status?: 'ok' | 'error' | 'unknown';
  /** Cached full-output metadata; the body is fetched only when the viewer opens. */
  artifact?: AgentArtifactMetadata | null;
}) {
  const title = name || translate('chat.toolResult');
  const isError = status === 'error';
  /*
    The raw `tool_calls[].id` is a 32-character upstream token. It was printed in
    full beside the tool name, which told the user nothing and crowded out the
    summary. It is now a short suffix whose title carries the full value, so the
    row is still identifiable (and copyable from the tooltip) without shouting.
  */
  const shortId = toolCallId ? toolCallId.slice(0, 6) : null;
  return (
    <details
      data-testid="tool-result"
      data-status={status ?? 'unknown'}
      className={cn(
        'group my-2 overflow-hidden rounded-[var(--radius-md)] border',
        isError
          ? 'border-[var(--danger)]/40 bg-[var(--danger-subtle)]'
          : status === 'ok'
            ? 'border-[var(--border)] bg-[var(--surface-sunken)]'
            : 'border-[var(--border)] bg-[var(--surface-sunken)]',
      )}
    >
      <summary
        className={cn(
          'flex cursor-pointer list-none items-center gap-1.5 px-2.5 py-1.5',
          'text-[length:var(--text-xs)] font-medium select-none',
          isError
            ? 'text-[var(--danger)]'
            : 'text-[length:var(--text-sm)] text-[var(--text-secondary)]',
          'hover:bg-[var(--hover)]',
          'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
        )}
      >
        <ChevronRight
          size={13}
          aria-hidden="true"
          className="shrink-0 transition-transform duration-100 group-open:rotate-90"
        />
        <span className="truncate">{title}</span>
        <ArtifactLink artifact={artifact} />
        {isError ? (
          <span
            data-testid="tool-result-status"
            className="rounded-[var(--radius-pill)] bg-[var(--danger-subtle)] px-1.5 py-[1px] text-[length:var(--text-2xs)] text-[var(--danger)]"
          >
            {translate('chat.toolStatusFailed')}
          </span>
        ) : null}
        {shortId ? (
          <span
            title={toolCallId ?? undefined}
            className="ms-auto shrink-0 font-mono text-[length:var(--text-2xs)] text-[var(--text-quaternary)]"
          >
            {shortId}
          </span>
        ) : null}
      </summary>
      <div className="max-h-[420px] overflow-auto border-t border-[var(--border)] px-3 py-2">
        <pre className="whitespace-pre-wrap break-anywhere font-mono text-[length:var(--text-xs)] leading-[var(--leading-relaxed)] text-[length:var(--text-sm)] text-[var(--text-secondary)]">
          {content}
        </pre>
      </div>
    </details>
  );
}

/**
 * A rejection slug → text the user can act on.
 *
 * The raw slugs (`no-root`, `outside-root`, `pattern-escape`) are what the pure
 * policy module deals in; showing them verbatim tells a user nothing. `no-root` in
 * particular is the *first-run* state, not an error with the model's call — the
 * right answer is "authorize a folder", not a red string.
 */
function describeReason(reason: string | undefined): string {
  switch (reason) {
    case 'no-root':
      return translate('chat.toolNoRoot');
    case 'bad-arguments':
      return translate('chat.toolArgumentsBad');
    case 'tool-not-allowed':
    case 'tool-unknown':
      return translate('chat.toolBlocked');
    case 'empty-path':
    case 'absolute-path':
    case 'unc-path':
    case 'outside-root':
    case 'is-root':
      return translate('chat.toolOutsideRoot');
    case 'missing-pattern':
    case 'missing-query':
    case 'pattern-escape':
      return translate('chat.toolBadPattern');
    default:
      return String(reason ?? '');
  }
}

/**
 * One approval card.
 *
 * Split out of `ToolCallBlock` so the per-call effects have a per-call identity:
 * the auto-scroll below must fire **once per awaiting transition**, and a block
 * -level effect keyed on the whole calls array cannot express that.
 */
export function ToolCallCard({
  call,
  plan,
  args,
  result,
  pending,
  sessionAllowed,
  autoExecuted,
  canSessionAllow,
  onApprove,
  onDeny,
  onSessionAllow,
  busy = false,
  serverRunManaged = false,
}: {
  call: ChatToolCall;
  /**
   * Server-resolved preview (`agent_preview.describe`'s reply), with the client
   * fallback folded in. `risk` is only present once the server answered — it is
   * the backend's classification and the only correct input for
   * `requiresApproval`; the client never guesses it.
   */
  plan: { ok: boolean; summary: string; reason?: string; risk?: string };
  args: Record<string, unknown> | null;
  /**
   * `unknown` means the row predates outcome persistence (before 2026-12-09): the
   * text is there but whether the call succeeded was never recorded, so the card
   * must not assert either way.
   */
  result?: { ok: boolean; content: string; unknown?: boolean };
  pending: boolean;
  /** The tool (by name) was allowed for this session — the call needs no answer. */
  sessionAllowed: boolean;
  /**
   * The configured consent level ran this call without asking (2026-11-29).
   * Rendered as a state label, not as a question: the card still shows the
   * resolved target and the result, so an auto-run is auditable.
   */
  autoExecuted?: boolean;
  canSessionAllow: boolean;
  onApprove?: (call: ChatToolCall) => void;
  onDeny?: (call: ChatToolCall) => void;
  onSessionAllow?: (call: ChatToolCall) => void;
  /** Disable decision buttons while an execution or decision is in flight. */
  busy?: boolean;
  /** Server-run calls never render local execute/deny buttons. */
  serverRunManaged?: boolean;
}) {
  const cardRef = useRef<HTMLDivElement | null>(null);
  const scrolledRef = useRef(false);
  const awaiting = Boolean(pending && plan.ok && !result && !serverRunManaged);

  /*
    Auto-scroll on the **awaiting transition**, once. `block: 'nearest'` is the
    polite form: a call that is already on screen does not move the transcript,
    while one that landed below the fold becomes visible. Not every render —
    a re-render storm must not yank the reader around (the thread's own
    autoscroll discipline, applied to a single card).
  */
  useEffect(() => {
    if (!awaiting) {
      scrolledRef.current = false;
      return;
    }
    if (scrolledRef.current) return;
    scrolledRef.current = true;
    cardRef.current?.scrollIntoView({ block: 'nearest' });
  }, [awaiting]);

  return (
    <div
      ref={cardRef}
      className={cn(
        'overflow-hidden rounded-[var(--radius-md)] border',
        result
          ? 'border-[var(--border)] bg-[var(--surface)]'
          : plan.ok
            ? 'border-[var(--accent)]/35 bg-[var(--accent-subtle)]'
            : 'border-[var(--danger)]/40 bg-[var(--danger-subtle)]',
      )}
    >
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 px-2.5 py-1.5">
        <span className="font-mono text-[length:var(--text-xs)] font-medium text-[var(--text)]">
          {call.function.name || 'tool'}
        </span>
        {/*
          A rejected *plan* keeps its reason line even when a result row exists.
          That combination used to read as a contradiction — "该调用被拒绝" on the
          left, a green `ok` pill on the right — because the two halves keyed off
          different fields (`plan.ok` vs `result.ok`) with no shared verdict. When
          the preview refused the call, the pill must not claim it succeeded: it
          did not run at all. A refusal therefore wins over whatever the result row
          says, and the row's own status is only shown when the plan allowed it.
        */}
        {plan.ok ? (
          <span className="min-w-0 flex-1 truncate font-mono text-[length:var(--text-2xs)] text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
            {plan.summary}
          </span>
        ) : (
          <span className="min-w-0 flex-1 truncate text-[length:var(--text-2xs)] text-[var(--danger)]">
            {describeReason(plan.reason)}
          </span>
        )}
        {!plan.ok ? (
          <>
            <span
              data-testid="tool-status-refused"
              className="rounded-[var(--radius-pill)] bg-[var(--danger-subtle)] px-1.5 py-[1px] text-[length:var(--text-2xs)] text-[var(--danger)]"
            >
              {translate('chat.toolStatusRefused')}
            </span>
            {pending && !result && !serverRunManaged && onDeny ? (
              <button
                type="button"
                data-testid="tool-deny-refused"
                disabled={busy}
                onClick={() => onDeny(call)}
                className="h-6 rounded-[var(--radius-sm)] px-2 text-[length:var(--text-2xs)] text-[var(--text-secondary)] hover:bg-[var(--hover)] disabled:cursor-not-allowed disabled:opacity-60"
              >
                {translate('chat.toolDeny')}
              </button>
            ) : null}
          </>
        ) : result ? (
          <span
            data-testid="tool-status"
            className={cn(
              'rounded-[var(--radius-pill)] px-1.5 py-[1px] text-[length:var(--text-2xs)]',
              result.unknown
                ? // A row persisted before outcomes were recorded. Painting it
                  // green would assert something the data does not contain.
                  'bg-[var(--surface-sunken)] text-[var(--text-tertiary)]'
                : result.ok
                  ? 'bg-[var(--success-subtle)] text-[var(--success)]'
                  : 'bg-[var(--danger-subtle)] text-[var(--danger)]',
            )}
          >
            {result.unknown
              ? translate('chat.toolStatusUnknown')
              : result.ok
                ? translate('chat.toolStatusOk')
                : translate('chat.toolStatusFailed')}
          </span>
        ) : awaiting ? (
          <>
            <span className="text-[length:var(--text-2xs)] text-[var(--accent-text)]">
              {autoExecuted
                ? translate('chat.toolAutoRunning')
                : sessionAllowed
                  ? translate('chat.toolSessionAllowed')
                  : translate('chat.toolPending')}
            </span>
            {/*
              Session-allowed calls render **no decisions**: the human already
              approved the tool for this conversation session, and showing Allow
              again would read as if the earlier grant had been lost.
            */}
            {!sessionAllowed && !autoExecuted && onDeny ? (
              <button
                type="button"
                disabled={busy}
                onClick={() => onDeny(call)}
                className="h-6 rounded-[var(--radius-sm)] px-2 text-[length:var(--text-2xs)] text-[length:var(--text-sm)] text-[var(--text-secondary)] hover:bg-[var(--hover)] disabled:cursor-not-allowed disabled:opacity-60"
              >
                {translate('chat.toolDeny')}
              </button>
            ) : null}
            {/*
              Third decision (workbench `allow_session` semantics): approve the
              **tool** for the rest of this session. ChatPage owns the set and the
              auto-execution; eligibility is its `canSessionAllow` predicate —
              never web_search/web_fetch (per-call egress consent) and never
              MCP/pack tools (their forced-approval state is not readable here).
            */}
            {autoExecuted ? (
              <span
                data-testid="tool-auto-executed"
                className="rounded-[var(--radius-pill)] bg-[var(--surface-sunken)] px-1.5 py-[1px] text-[length:var(--text-2xs)] text-[var(--text-tertiary)]"
              >
                {translate('chat.toolAutoExecuted')}
              </span>
            ) : null}
            {!sessionAllowed && !autoExecuted && canSessionAllow && onSessionAllow ? (
              <button
                type="button"
                data-testid="tool-allow-session"
                disabled={busy}
                onClick={() => onSessionAllow(call)}
                title={translate('chat.toolApproveSession')}
                className="h-6 rounded-[var(--radius-sm)] border border-[var(--border-control)] px-2 text-[length:var(--text-2xs)] text-[length:var(--text-sm)] text-[var(--text-secondary)] hover:bg-[var(--hover)] disabled:cursor-not-allowed disabled:opacity-60"
              >
                {translate('chat.toolApproveSession')}
              </button>
            ) : null}
            {!sessionAllowed && !autoExecuted && onApprove ? (
              <button
                type="button"
                data-testid="tool-allow-once"
                disabled={busy}
                onClick={() => onApprove(call)}
                className="h-6 rounded-[var(--radius-sm)] fill-primary px-2 text-[length:var(--text-2xs)] font-medium disabled:cursor-not-allowed disabled:opacity-60"
              >
                {translate('chat.toolApprove')}
              </button>
            ) : null}
          </>
        ) : null}
      </div>
      {args ? (
        <div className="border-t border-[var(--border)]/60 px-2.5 py-1.5">
          <pre className="whitespace-pre-wrap break-anywhere font-mono text-[length:var(--text-2xs)] text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
            {JSON.stringify(args, null, 2)}
          </pre>
        </div>
      ) : null}
    </div>
  );
}

/** Citations returned by the knowledge base, rendered as a collapsible list. */
export function Citations({
  sources,
}: {
  sources: Array<{
    index: number;
    title: string;
    page?: number | null;
    heading?: string | null;
    snippet: string;
    ocr?: boolean;
    base_id?: string;
    base_name?: string;
  }>;
}) {
  if (!sources.length) return null;
  /*
    Multi-base attribution.

    With several bases bound a bare document title is ambiguous ("规范.pdf" can
    exist in two of them). When the backend supplied `base_name`, passages are
    grouped under one heading per base so a 12-hit answer does not repeat the same
    badge twelve times.

    **Entries without `base_name` render exactly as before** — no empty badge, no
    "unknown base" heading. Those rows were persisted by a build that predates the
    field, and inventing an attribution there would be worse than omitting it.

    `base_id` is the grouping key rather than the name: two bases may share a
    display name, and merging them would misstate where a passage came from.
  */
  const grouped = sources.some((source) => Boolean(source.base_name));
  const groups: Array<{ key: string; name: string; entries: typeof sources }> = [];
  const unattributed: typeof sources = [];
  if (grouped) {
    for (const source of sources) {
      if (!source.base_name) {
        // A pre-multi-base entry inside a multi-base list. It gets no heading and
        // no badge, but it must not disappear from the list either.
        unattributed.push(source);
        continue;
      }
      const key = source.base_id || source.base_name;
      const existing = groups.find((item) => item.key === key);
      if (existing) existing.entries.push(source);
      else groups.push({ key, name: source.base_name, entries: [source] });
    }
  }
  return (
    <details
      data-testid="citations"
      className="group my-2 rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--surface-sunken)]"
    >
      <summary className="flex cursor-pointer list-none items-center gap-1.5 px-2.5 py-1.5 text-[length:var(--text-xs)] font-medium text-[var(--text-secondary)] hover:bg-[var(--hover)]">
        <ChevronRight size={13} aria-hidden="true" className="transition-transform group-open:rotate-90" />
        {translate('chat.sourcesCount', { count: sources.length })}
      </summary>
      {grouped ? (
        <>
          {groups.map((group) => (
            <div key={group.key} data-testid="citation-group" data-base-id={group.key}>
              <p
                data-testid="citation-group-name"
                className="border-t border-[var(--border)] bg-[var(--surface)] px-2.5 py-1 text-[length:var(--text-2xs)] font-medium text-[var(--text-secondary)]"
              >
                {group.name}
              </p>
              <SourceList sources={group.entries} />
            </div>
          ))}
          {unattributed.length ? <SourceList sources={unattributed} /> : null}
        </>
      ) : (
        <SourceList sources={sources} />
      )}
    </details>
  );
}

function SourceList({
  sources,
}: {
  sources: Array<{
    index: number;
    title: string;
    page?: number | null;
    heading?: string | null;
    snippet: string;
    ocr?: boolean;
    base_id?: string;
    base_name?: string;
  }>;
}) {
  return (
    <ol className="flex flex-col gap-2 border-t border-[var(--border)] p-2.5">
      {sources.map((source) => (
        <li key={`${source.index}-${source.title}`} className="text-[length:var(--text-xs)]">
          <div className="flex flex-wrap items-baseline gap-1.5">
            <span className="font-mono text-[length:var(--text-2xs)] text-[var(--accent-text)]">[{source.index}]</span>
            <span className="font-medium text-[var(--text)]">{source.title}</span>
            {source.page ? (
              <span className="text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
                {translate('chat.sourcePage', { page: source.page })}
              </span>
            ) : null}
            {source.heading ? (
              <span className="truncate text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
                {source.heading}
              </span>
            ) : null}
            {/*
              No per-row base badge: when attribution exists the rows are grouped
              under a heading that already names the base, and repeating it on every
              row is noise. Attribution is a *group* property, not a row property.
            */}
            {source.ocr ? (
              <span className="rounded-[var(--radius-pill)] bg-[var(--warning-subtle)] px-1.5 text-[length:var(--text-2xs)] text-[var(--warning)]">
                OCR
              </span>
            ) : null}
          </div>
          <p className="mt-1 max-w-[70ch] leading-[var(--leading-relaxed)] text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
            {source.snippet}
          </p>
        </li>
      ))}
    </ol>
  );
}

export { Markdown };
