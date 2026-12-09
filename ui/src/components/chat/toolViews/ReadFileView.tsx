import { FileText } from 'lucide-react';
import { translate } from '@/lib/i18n';
import { cn } from '@/lib/utils';

/**
 * File tools: the path, then whatever was read or listed.
 *
 * Before this existed, `read_file` showed `{"path": "D:/x/y.md"}` followed by the
 * raw file body inside the same monospaced block, so the path and the content were
 * visually indistinguishable. The path is now a labelled header and the content is
 * its own scrollable region.
 *
 * `list_directory` and `search_files` return line-oriented listings; they get the
 * same treatment because the only difference is what the rows mean.
 */
export interface ReadFileViewProps {
  name: string;
  args: Record<string, unknown> | null;
  content?: string;
  status?: 'ok' | 'error' | 'unknown';
}

function pathOf(args: Record<string, unknown> | null): string {
  if (!args) return '';
  for (const key of ['path', 'file', 'target', 'pattern', 'query', 'directory', 'dir']) {
    const value = args[key];
    if (typeof value === 'string' && value.trim()) return value.trim();
  }
  return '';
}

export function ReadFileView({ name, args, content, status }: ReadFileViewProps) {
  const path = pathOf(args);
  const isListing = name === 'list_directory' || name === 'search_files';
  const lines = content ? content.split('\n') : [];
  // A listing with more than a screenful is truncated rather than dumped: the tool
  // result already caps length, and 2000 lines of `- file.txt` is not more useful
  // than the first 40 plus a count.
  const shown = isListing ? lines.slice(0, 40) : lines;
  const hidden = isListing ? Math.max(0, lines.length - shown.length) : 0;

  return (
    <div className="flex flex-col gap-1.5">
      {path ? (
        <div className="flex items-baseline gap-1.5">
          <FileText size={11} aria-hidden="true" className="shrink-0 text-[var(--text-tertiary)]" />
          <span
            data-testid="tool-path"
            className="break-anywhere font-mono text-[length:var(--text-2xs)] text-[var(--text-secondary)]"
          >
            {path}
          </span>
        </div>
      ) : null}
      {content ? (
        <pre
          data-testid="tool-output"
          className={cn(
            'max-h-[320px] overflow-auto whitespace-pre-wrap break-anywhere',
            'font-mono text-[length:var(--text-2xs)] leading-[var(--leading-relaxed)]',
            status === 'error' ? 'text-[var(--danger)]' : 'text-[var(--text-secondary)]',
          )}
        >
          {shown.join('\n')}
        </pre>
      ) : (
        <p className="text-[length:var(--text-2xs)] text-[var(--text-quaternary)]">
          {translate('chat.toolNoOutput')}
        </p>
      )}
      {hidden > 0 ? (
        <p className="text-[length:var(--text-2xs)] text-[var(--text-quaternary)]">
          {translate('chat.toolMoreLines', { count: hidden })}
        </p>
      ) : null}
    </div>
  );
}
