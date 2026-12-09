import { translate } from '@/lib/i18n';
import { cn } from '@/lib/utils';

/**
 * The fallback view: what every tool used to look like.
 *
 * Kept deliberately plain. It shows the arguments as JSON because we do not know
 * what they mean — and showing *something* structured beats guessing field names.
 * A tool that reaches here is one this build has no dedicated view for, which is a
 * presentation gap, not an error.
 */
export interface GenericViewProps {
  name: string;
  args: Record<string, unknown> | null;
  content?: string;
  status?: 'ok' | 'error' | 'unknown';
}

export function GenericView({ args, content, status }: GenericViewProps) {
  return (
    <div className="flex flex-col gap-1.5">
      {args && Object.keys(args).length ? (
        <pre
          data-testid="tool-args"
          className={cn(
            'overflow-auto rounded-[var(--radius-sm)] bg-[var(--code-bg)] px-2 py-1.5',
            'font-mono text-[length:var(--text-2xs)] leading-[var(--leading-relaxed)] text-[var(--code-fg)]',
          )}
        >
          {JSON.stringify(args, null, 2)}
        </pre>
      ) : null}
      {content ? (
        <pre
          data-testid="tool-output"
          className={cn(
            'max-h-[420px] overflow-auto whitespace-pre-wrap break-anywhere',
            'font-mono text-[length:var(--text-2xs)] leading-[var(--leading-relaxed)]',
            status === 'error' ? 'text-[var(--danger)]' : 'text-[var(--text-secondary)]',
          )}
        >
          {content}
        </pre>
      ) : (
        <p className="text-[length:var(--text-2xs)] text-[var(--text-quaternary)]">
          {translate('chat.toolNoOutput')}
        </p>
      )}
    </div>
  );
}
