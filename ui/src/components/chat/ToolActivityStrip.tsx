import { Loader2 } from 'lucide-react';
import { translate } from '@/lib/i18n';
import { toolActivityLabel, type ToolActivity } from '@/features/chat/toolActivity';
import { cn } from '@/lib/utils';

/**
 * The slim tool-status strip (Unsloth contract).
 *
 * Rendered only while a tool call is genuinely in flight (the caller has already
 * applied the 300 ms debounce), so a sub-300 ms call never flashes. Purely
 * informative: no decision lives here — approval stays in the transcript cards.
 *
 * `aria-live="polite"` + `role="status"`: a screen reader announces the activity
 * label when it appears or changes, without interrupting whatever it was reading.
 * The elapsed counter is `tnum` so ticking digits do not jitter the layout.
 */
export function ToolActivityStrip({ activity }: { activity: ToolActivity }) {
  if (!activity.visible || !activity.name) return null;
  const seconds = Math.floor(activity.elapsedMs / 1000);
  return (
    <div
      role="status"
      aria-live="polite"
      data-testid="tool-activity-strip"
      className={cn(
        'mb-1.5 flex items-center gap-2 rounded-[var(--radius-md)]',
        'border border-[var(--border)] bg-[var(--surface-sunken)] px-2.5 py-1',
        'text-[length:var(--text-xs)] text-[var(--text-secondary)]',
      )}
    >
      <Loader2 size={13} className="animate-spin text-[var(--accent-text)]" aria-hidden="true" />
      <span className="min-w-0 flex-1 truncate">{toolActivityLabel(activity.name)}</span>
      <span className="shrink-0 tnum text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
        {translate('chat.statsTime', { seconds: seconds.toFixed(0) })}
      </span>
    </div>
  );
}
