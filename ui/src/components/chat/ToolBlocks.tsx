import { ChevronRight } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import type { ChatToolCall } from '@/lib/api/types';
import { chatApi } from '@/lib/api';
import {
  normalizePermissionLevel,
  requiresApproval,
} from '@/features/chat/permissions';
import {
  TOOL_RISK,
  describeToolExecution,
  parseToolCallArguments,
} from '@/lib/ported/chatTools';
import { translate } from '@/lib/i18n';
import { cn } from '@/lib/utils';
import { Markdown } from '@/components/chat/Markdown';

/**
 * A `tool` message: the result of a call the model made.
 *
 * 1.0 had no dedicated component for these — every non-user role rendered as an
 * assistant bubble, so a tool's raw output appeared as if the assistant had said
 * it. That is both confusing and wrong: output is data, not prose.
 *
 * The block shows the tool name, collapsible output, and an explicit error tone
 * when the call failed.
 */
export function ToolResultBlock({
  name,
  content,
  toolCallId,
  isError = false,
}: {
  name?: string | null;
  content: string;
  toolCallId?: string | null;
  isError?: boolean;
}) {
  const title = name || translate('chat.toolResult');
  return (
    <details
      data-testid="tool-result"
      className={cn(
        'group my-2 overflow-hidden rounded-[var(--radius-md)] border',
        isError ? 'border-[var(--danger)]/40 bg-[var(--danger-subtle)]' : 'border-[var(--border)] bg-[var(--surface-sunken)]',
      )}
    >
      <summary
        className={cn(
          'flex cursor-pointer list-none items-center gap-1.5 px-2.5 py-1.5',
          'text-[length:var(--text-xs)] font-medium select-none',
          isError ? 'text-[var(--danger)]' : 'text-[length:var(--text-sm)] text-[var(--text-secondary)]',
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
        {toolCallId ? (
          <span className="truncate font-mono text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
            {toolCallId}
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
function ToolCallCard({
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
}: {
  call: ChatToolCall;
  plan: { ok: boolean; summary: string; reason?: string };
  args: Record<string, unknown> | null;
  result?: { ok: boolean; content: string };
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
}) {
  const cardRef = useRef<HTMLDivElement | null>(null);
  const scrolledRef = useRef(false);
  const awaiting = Boolean(pending && plan.ok && !result);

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
        {plan.ok ? (
          <span className="min-w-0 flex-1 truncate font-mono text-[length:var(--text-2xs)] text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
            {plan.summary}
          </span>
        ) : (
          <span className="min-w-0 flex-1 truncate text-[length:var(--text-2xs)] text-[var(--danger)]">
            {describeReason(plan.reason)}
          </span>
        )}
        {result ? (
          <span
            className={cn(
              'rounded-[var(--radius-pill)] px-1.5 py-[1px] text-[length:var(--text-2xs)]',
              result.ok
                ? 'bg-[var(--success-subtle)] text-[var(--success)]'
                : 'bg-[var(--danger-subtle)] text-[var(--danger)]',
            )}
          >
            {result.ok ? 'ok' : 'error'}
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
                onClick={() => onDeny(call)}
                className="h-6 rounded-[var(--radius-sm)] px-2 text-[length:var(--text-2xs)] text-[length:var(--text-sm)] text-[var(--text-secondary)] hover:bg-[var(--hover)]"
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
                onClick={() => onSessionAllow(call)}
                title={translate('chat.toolApproveSession')}
                className="h-6 rounded-[var(--radius-sm)] border border-[var(--border-control)] px-2 text-[length:var(--text-2xs)] text-[length:var(--text-sm)] text-[var(--text-secondary)] hover:bg-[var(--hover)]"
              >
                {translate('chat.toolApproveSession')}
              </button>
            ) : null}
            {!sessionAllowed && !autoExecuted && onApprove ? (
              <button
                type="button"
                onClick={() => onApprove(call)}
                className="h-6 rounded-[var(--radius-sm)] fill-primary px-2 text-[length:var(--text-2xs)] font-medium"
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

/**
 * The calls an assistant message requested.
 *
 * Each call is shown with its **resolved target**, not just the tool name: an
 * approval prompt that only says "read_file" tells the user nothing about what
 * will be read. `describeToolExecution` is the single implementation of that
 * verdict (the same function the execution path consults), so the summary shown
 * here cannot drift from what will actually happen.
 */
export function ToolCallBlock({
  calls,
  root,
  results,
  onApprove,
  onDeny,
  pending = false,
  sessionAllowedNames,
  canSessionAllow,
  onSessionAllow,
  permissionLevel = 'request',
}: {
  calls: ChatToolCall[];
  root: string | null;
  /** Consent level for this run; decides root confinement in the preview. */
  permissionLevel?: string;
  results?: Record<string, { ok: boolean; content: string }>;
  onApprove?: (call: ChatToolCall) => void;
  onDeny?: (call: ChatToolCall) => void;
  pending?: boolean;
  /** Tools the user allowed for this session; their calls render without decisions. */
  sessionAllowedNames?: ReadonlySet<string>;
  /** Whether the third decision ("always allow this session") is offered for a name. */
  canSessionAllow?: (name: string) => boolean;
  onSessionAllow?: (call: ChatToolCall) => void;
}) {
  const level = normalizePermissionLevel(permissionLevel);
  const rows = useMemo(
    () =>
      calls.map((call) => ({
        call,
        plan: describeToolExecution(call.function.name, call.function.arguments, root ?? ''),
        args: parseToolCallArguments(call.function.arguments),
      })),
    [calls, root],
  );

  /**
   * Server-resolved previews, keyed by call id.
   *
   * The client-side `describeToolExecution` stays as the **first frame** so the
   * card renders immediately and never disappears if the request fails; the
   * server result replaces it when it arrives. `agent_preview.describe` is the
   * one implementation the approval gate also uses, so the card and the executor
   * cannot disagree about what a call touches — having only the client copy meant
   * two implementations of the same security-relevant judgement.
   */
  const [previews, setPreviews] = useState<
    Record<string, { ok: boolean; summary: string; risk?: string; argv?: string[] }>
  >({});

  useEffect(() => {
    // `full` is the one level where a missing folder is legal, so the preview must
    // still run without one — otherwise the card would say "no root" for a call
    // the executor accepts.
    if (!root && level !== 'full') return;
    let cancelled = false;
    for (const call of calls) {
      const id = call.id;
      if (!id || previews[id]) continue;
      const args = parseToolCallArguments(call.function.arguments) ?? {};
      void chatApi
        .previewTool({
          name: call.function.name,
          arguments: args,
          root: root ?? '',
          // The preview has to see the same level as the executor: at `full` a
          // path outside the folder is legal, and a preview that still flagged it
          // as an escape would read as "refused" for a call that will run.
          permission_level: level,
        })
        .then((result) => {
          if (cancelled) return;
          setPreviews((current) =>
            current[id]
              ? current
              : {
                  ...current,
                  [id]: {
                    ok: Boolean(result.ok),
                    summary: String(result.summary ?? result.target ?? ''),
                    risk: result.risk,
                    argv: result.argv,
                  },
                },
          );
        })
        .catch(() => {
          // Keep the client-side verdict; a failed preview must not erase the
          // approval card — the user still needs to be able to deny.
        });
    }
    return () => {
      cancelled = true;
    };
    // `previews` is intentionally not a dependency: it is the write target, and
    // including it would re-run the loop on its own result.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [calls, root, level]);

  if (!rows.length) return null;

  return (
    <div data-testid="tool-calls" className="my-2 flex flex-col gap-1.5">
      {rows.map(({ call, plan: clientPlan, args }) => {
        const server = call.id ? previews[call.id] : undefined;
        // Server verdict wins when present; the client verdict is the fallback.
        // `agent_preview.describe` knows every tool the chat page can declare
        // (including `web_search`), so there is no per-tool exclusion here — a
        // rejection from the server is authoritative precisely because it is the
        // one implementation the executor also uses.
        const plan = server
          ? {
              ...clientPlan,
              ok: server.ok,
              summary: server.summary || clientPlan.summary,
            }
          : clientPlan;
        const result = call.id ? results?.[call.id] : undefined;
        const name = call.function.name || '';
        return (
          <ToolCallCard
            key={call.id || `${call.function.name}-${plan.summary}`}
            call={call}
            plan={plan}
            args={args}
            result={result}
            pending={pending}
            sessionAllowed={Boolean(name && sessionAllowedNames?.has(name))}
            autoExecuted={!pending && !requiresApproval(level, {
              isWrite: TOOL_RISK[name] ? TOOL_RISK[name] !== 'normal' : true,
              risk: 'write',
              tool: name,
            })}
            canSessionAllow={Boolean(canSessionAllow?.(name))}
            onApprove={onApprove}
            onDeny={onDeny}
            onSessionAllow={onSessionAllow}
          />
        );
      })}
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
