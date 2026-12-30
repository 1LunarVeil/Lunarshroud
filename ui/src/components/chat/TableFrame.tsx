import { Check, Copy, Download } from 'lucide-react';
import { useCallback, useRef, useState, type ReactNode } from 'react';
import { toast } from 'sonner';
import { saveTextAsFile } from '@/lib/api/client';
import { localizeBackendError, translate } from '@/lib/i18n';
import { cn } from '@/lib/utils';

/**
 * Chrome around a model-produced markdown table.
 *
 * **What was wrong before.** `.markdown table` is `width: 100%` inside the message
 * column with no wrapper, so a table with eight columns overflowed the thread and
 * the last columns were unreachable — the horizontal scroll went to the page, not
 * the table. There was also no way to get the data out: copying a rendered table
 * with the mouse gives tab-separated text with the row breaks in the wrong place.
 *
 * This adds a scroll container and two actions that produce text a spreadsheet can
 * read. Both read the **DOM**, not the markdown source: the source is not available
 * here (react-markdown hands over rendered children), and the rendered cells are
 * exactly what the reader sees.
 *
 * Deliberately no full-screen dialog: a table that fits after scrolling is not a
 * problem a modal solves, and a modal would need focus management for no gain.
 */
export function TableFrame({ children }: { children: ReactNode }) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const [copied, setCopied] = useState(false);

  /** Read the table's cells as rows of text. */
  const readRows = useCallback((): string[][] => {
    const table = hostRef.current?.querySelector('table');
    if (!table) return [];
    return Array.from(table.rows).map((row) =>
      Array.from(row.cells).map((cell) => cell.textContent?.trim() ?? ''),
    );
  }, []);

  const copyTsv = useCallback(async () => {
    const rows = readRows();
    if (!rows.length) return;
    // Tab-separated with real newlines: pastes into any spreadsheet as a grid.
    const text = rows.map((row) => row.join('\t')).join('\n');
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1400);
    } catch {
      // Clipboard can be blocked; the button simply does not confirm.
    }
  }, [readRows]);

  const downloadCsv = useCallback(async () => {
    const rows = readRows();
    if (!rows.length) return;
    /*
      Quote every cell and double any embedded quote — the only CSV escaping that
      survives a cell containing a comma, a quote or a newline, all of which model
      output produces routinely.
    */
    const csv = rows
      .map((row) => row.map((cell) => `"${cell.replace(/"/g, '""')}"`).join(','))
      .join('\r\n');
    try {
      await saveTextAsFile('table.csv', `\ufeff${csv}`, {
        filters: [{ name: 'CSV', extensions: ['csv'] }],
        mimeType: 'text/csv;charset=utf-8',
      });
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    }
  }, [readRows]);

  return (
    <div data-testid="table-frame" className="my-2">
      <div className="mb-1 flex items-center justify-end gap-0.5">
        <button
          type="button"
          onClick={() => void copyTsv()}
          title={translate('chat.copyTable')}
          aria-label={translate('chat.copyTable')}
          className={cn(
            'flex h-6 items-center gap-1 rounded-[var(--radius-xs)] px-1.5',
            'text-[length:var(--text-2xs)] text-[var(--text-tertiary)]',
            'hover:bg-[var(--hover)] hover:text-[var(--text-secondary)]',
            'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
          )}
        >
          {copied ? <Check size={12} aria-hidden="true" /> : <Copy size={12} aria-hidden="true" />}
          <span>{translate('chat.copyTable')}</span>
        </button>
        <button
          type="button"
          onClick={() => void downloadCsv()}
          title={translate('chat.downloadCsv')}
          aria-label={translate('chat.downloadCsv')}
          className={cn(
            'flex h-6 items-center gap-1 rounded-[var(--radius-xs)] px-1.5',
            'text-[length:var(--text-2xs)] text-[var(--text-tertiary)]',
            'hover:bg-[var(--hover)] hover:text-[var(--text-secondary)]',
            'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
          )}
        >
          <Download size={12} aria-hidden="true" />
          <span>{translate('chat.downloadCsv')}</span>
        </button>
      </div>
      <div ref={hostRef} className="overflow-x-auto">
        {children}
      </div>
    </div>
  );
}
