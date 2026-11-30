import * as Tooltip from '@radix-ui/react-tooltip';
import { HelpCircle } from 'lucide-react';
import type { ReactNode } from 'react';
import { cn } from '@/lib/utils';

/**
 * A `?` trigger with prose behind it.
 *
 * This replaces the "展开说明 / 收起说明" link the parameter editor used to print
 * under every row. Two reasons it is not a disclosure:
 *
 * 1. **Space.** A disclosure costs a line even when closed (the link itself), and
 *    the form has one of these per parameter. LM Studio's editor fits the same
 *    field set into a couple of swipes because nothing sits below the control.
 * 2. **Intent.** "Tell me what this does" is a question, not a state. Opening a
 *    panel for it implies the answer should stay on screen, which is exactly the
 *    wall of prose the user objected to earlier.
 *
 * The trigger is a real `<button>` with an accessible name, so it is reachable
 * without a pointer; the tooltip opens on hover *and* focus. Traffic to it is
 * hover-or-focus only, which is why the content may be long — a user who asks is
 * already reading.
 */
export function Hint({
  content,
  label,
  className,
}: {
  content: ReactNode;
  /** Accessible name, e.g. "关于「上下文长度」的说明". */
  label: string;
  className?: string;
}) {
  return (
    <Tooltip.Provider delayDuration={150}>
      <Tooltip.Root>
        <Tooltip.Trigger asChild>
          <button
            type="button"
            aria-label={label}
            title={label}
            className={cn(
              'grid size-4 shrink-0 place-items-center rounded-full',
              'text-[var(--text-quaternary)] transition-colors',
              'hover:text-[var(--text-secondary)]',
              'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
              className,
            )}
          >
            <HelpCircle size={12} aria-hidden="true" />
          </button>
        </Tooltip.Trigger>
        <Tooltip.Portal>
          <Tooltip.Content
            side="top"
            align="start"
            sideOffset={6}
            collisionPadding={8}
            className={cn(
              'z-[var(--z-tooltip)] max-w-[22rem] rounded-[var(--radius-md)]',
              'border border-[var(--border)] bg-[var(--surface)] px-2.5 py-2',
              'text-[length:var(--text-2xs)] leading-[var(--leading-relaxed)] text-[var(--text-secondary)]',
              'shadow-[var(--shadow-pop)]',
            )}
          >
            {content}
            <Tooltip.Arrow className="fill-[var(--surface)]" />
          </Tooltip.Content>
        </Tooltip.Portal>
      </Tooltip.Root>
    </Tooltip.Provider>
  );
}
