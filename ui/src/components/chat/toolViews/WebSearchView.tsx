import { Globe } from 'lucide-react';
import { translate } from '@/lib/i18n';
import { cn } from '@/lib/utils';

/**
 * `web_search` / `web_fetch`: a URL or query header, then results as entries.
 *
 * Search results were rendered as one large JSON blob, which hid the only two
 * things a user checks after a search — which pages were reached, and from which
 * host. Each result is now a row with its title and host, and the snippet follows.
 *
 * The host is derived from the result's own URL with `URL`, falling back to the
 * raw string when it does not parse. No network access, no fetching: this is a
 * display of text the tool already returned.
 */
export interface WebSearchViewProps {
  name: string;
  args: Record<string, unknown> | null;
  content?: string;
  status?: 'ok' | 'error' | 'unknown';
}

interface WebHit {
  title?: string;
  url?: string;
  link?: string;
  snippet?: string;
  description?: string;
  content?: string;
}

interface WebDisplay {
  /** The query or URL that was asked for. */
  target: string;
  hits: WebHit[];
  /** True when `content` was not a hit list and should be shown verbatim. */
  raw: boolean;
}

function hostOf(url: string): string {
  try {
    return new URL(url).host || url;
  } catch {
    return url;
  }
}

function parse(content: string | undefined): WebHit[] | null {
  if (!content) return null;
  const trimmed = content.trim();
  if (!trimmed.startsWith('[') && !trimmed.startsWith('{')) return null;
  try {
    const parsed = JSON.parse(trimmed) as unknown;
    const list = Array.isArray(parsed)
      ? parsed
      : typeof parsed === 'object' && parsed !== null
        ? ((parsed as { results?: unknown; hits?: unknown; items?: unknown }).results ??
            (parsed as { hits?: unknown }).hits ??
            (parsed as { items?: unknown }).items ??
            null)
        : null;
    if (!Array.isArray(list)) return null;
    return list.filter((item): item is WebHit => typeof item === 'object' && item !== null);
  } catch {
    return null;
  }
}

export function buildWebDisplay(
  args: Record<string, unknown> | null,
  content: string | undefined,
): WebDisplay {
  let target = '';
  if (args) {
    for (const key of ['url', 'query', 'q']) {
      const value = args[key];
      if (typeof value === 'string' && value.trim()) {
        target = value.trim();
        break;
      }
    }
  }
  const parsed = parse(content);
  return parsed ? { target, hits: parsed, raw: false } : { target, hits: [], raw: true };
}

export function WebSearchView({ args, content, status }: WebSearchViewProps) {
  const display = buildWebDisplay(args, content);
  return (
    <div className="flex flex-col gap-1.5" data-testid="tool-web">
      {display.target ? (
        <div className="flex items-baseline gap-1.5">
          <Globe size={11} aria-hidden="true" className="shrink-0 text-[var(--text-tertiary)]" />
          <span className="break-anywhere font-mono text-[length:var(--text-2xs)] text-[var(--text-secondary)]">
            {display.target}
          </span>
        </div>
      ) : null}
      {display.raw ? (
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
      ) : display.hits.length ? (
        <ol className="flex flex-col gap-1.5">
          {display.hits.slice(0, 10).map((hit, index) => {
            const url = hit.url || hit.link || '';
            const title = hit.title || hostOf(url) || translate('chat.toolWebUntitled');
            const snippet = (hit.snippet || hit.description || hit.content || '').trim();
            return (
              <li key={`${index}-${url || title}`} className="min-w-0">
                <div className="flex flex-wrap items-baseline gap-1.5">
                  <span className="font-mono text-[length:var(--text-2xs)] text-[var(--accent-text)]">
                    [{index + 1}]
                  </span>
                  <span className="truncate text-[length:var(--text-xs)] font-medium text-[var(--text)]">
                    {title}
                  </span>
                  {url ? (
                    <span className="truncate font-mono text-[length:var(--text-2xs)] text-[var(--text-quaternary)]">
                      {hostOf(url)}
                    </span>
                  ) : null}
                </div>
                {snippet ? (
                  <p className="mt-0.5 line-clamp-2 text-[length:var(--text-2xs)] leading-[var(--leading-relaxed)] text-[var(--text-secondary)]">
                    {snippet}
                  </p>
                ) : null}
              </li>
            );
          })}
        </ol>
      ) : (
        <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
          {translate('chat.toolWebNoResults')}
        </p>
      )}
    </div>
  );
}
