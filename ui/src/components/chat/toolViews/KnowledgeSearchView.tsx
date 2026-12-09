import { FileText } from 'lucide-react';
import { translate } from '@/lib/i18n';
import { cn } from '@/lib/utils';

/**
 * `kb_search` and friends: passages, not JSON.
 *
 * The backend returns a list of hits carrying document name, page, heading and a
 * snippet. Rendering that as `JSON.stringify` was the single worst offender in the
 * transcript: six searches produced six cards of raw object literals while the
 * actual documents — the thing the user asked about — were never named on screen.
 *
 * Every field here is optional-by-necessity: the shape differs between bases
 * (a passage may have no page, a document may have no heading), and a missing page
 * must not blank the row. Anything unparseable falls back to the raw text.
 */
export interface KnowledgeSearchViewProps {
  name: string;
  args: Record<string, unknown> | null;
  content?: string;
  status?: 'ok' | 'error' | 'unknown';
}

interface Passage {
  title?: string;
  document?: string;
  filename?: string;
  page?: number | string;
  heading?: string;
  snippet?: string;
  text?: string;
  score?: number;
}

function asPassages(content: string | undefined): Passage[] | null {
  if (!content) return null;
  const trimmed = content.trim();
  if (!trimmed.startsWith('[') && !trimmed.startsWith('{')) return null;
  try {
    const parsed = JSON.parse(trimmed) as unknown;
    const list = Array.isArray(parsed)
      ? parsed
      : typeof parsed === 'object' && parsed !== null
        ? // Some paths wrap the hits: `{hits: [...]}` / `{results: [...]}`.
          ((parsed as { hits?: unknown; results?: unknown }).hits ??
            (parsed as { results?: unknown }).results ??
            null)
        : null;
    if (!Array.isArray(list)) return null;
    return list.filter((item): item is Passage => typeof item === 'object' && item !== null);
  } catch {
    return null;
  }
}

function passageTitle(passage: Passage): string {
  return (
    passage.title ||
    passage.document ||
    passage.filename ||
    translate('chat.toolKbUntitled')
  );
}

function passageSnippet(passage: Passage): string {
  return (passage.snippet ?? passage.text ?? '').trim();
}

export function KnowledgeSearchView({ args, content, status }: KnowledgeSearchViewProps) {
  const query = typeof args?.query === 'string' ? args.query : '';
  const limit = typeof args?.limit === 'number' ? args.limit : null;
  const passages = asPassages(content);

  if (!passages) {
    // Not a JSON hit list — a refusal, an error, or a plain "no matches" string.
    return (
      <div className="flex flex-col gap-1.5">
        {query ? (
          <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
            {translate('chat.toolKbQuery', { query })}
          </p>
        ) : null}
        <pre
          data-testid="tool-output"
          className={cn(
            'max-h-[240px] overflow-auto whitespace-pre-wrap break-anywhere',
            'font-mono text-[length:var(--text-2xs)] leading-[var(--leading-relaxed)]',
            status === 'error' ? 'text-[var(--danger)]' : 'text-[var(--text-secondary)]',
          )}
        >
          {content ?? translate('chat.toolNoOutput')}
        </pre>
      </div>
    );
  }

  if (!passages.length) {
    return (
      <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
        {query
          ? translate('chat.toolKbNoMatch', { query })
          : translate('chat.toolKbNoMatchBare')}
      </p>
    );
  }

  return (
    <div className="flex flex-col gap-2" data-testid="tool-kb-hits">
      <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
        {query
          ? translate('chat.toolKbQueryHits', { query, count: passages.length })
          : translate('chat.toolKbHits', { count: passages.length })}
        {limit ? ` · ${translate('chat.toolKbLimit', { limit })}` : ''}
      </p>
      <ol className="flex flex-col gap-1.5">
        {passages.slice(0, 12).map((passage, index) => {
          const snippet = passageSnippet(passage);
          return (
            <li
              key={`${index}-${passageTitle(passage)}`}
              className={cn(
                'rounded-[var(--radius-sm)] border border-[var(--border)]',
                'bg-[var(--surface)] px-2 py-1.5',
              )}
            >
              <div className="flex flex-wrap items-baseline gap-1.5">
                <span className="font-mono text-[length:var(--text-2xs)] text-[var(--accent-text)]">
                  [{index + 1}]
                </span>
                <FileText size={11} aria-hidden="true" className="shrink-0 text-[var(--text-tertiary)]" />
                <span className="truncate text-[length:var(--text-xs)] font-medium text-[var(--text)]">
                  {passageTitle(passage)}
                </span>
                {passage.page ? (
                  <span className="shrink-0 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                    {translate('chat.sourcePage', { page: passage.page })}
                  </span>
                ) : null}
                {passage.heading ? (
                  <span className="truncate text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                    {passage.heading}
                  </span>
                ) : null}
              </div>
              {snippet ? (
                <p className="mt-0.5 line-clamp-3 text-[length:var(--text-2xs)] leading-[var(--leading-relaxed)] text-[var(--text-secondary)]">
                  {snippet}
                </p>
              ) : null}
            </li>
          );
        })}
      </ol>
      {passages.length > 12 ? (
        <p className="text-[length:var(--text-2xs)] text-[var(--text-quaternary)]">
          {translate('chat.toolKbMore', { count: passages.length - 12 })}
        </p>
      ) : null}
    </div>
  );
}
