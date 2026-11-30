import { Check } from 'lucide-react';
import { useId } from 'react';
import { translate } from '@/lib/i18n';
import { cn } from '@/lib/utils';
import {
  MAX_KNOWLEDGE_BASES,
  toggledKnowledgeBases,
} from '@/features/chat/knowledgeSelection';

/**
 * The one multi-select for a conversation's knowledge bases.
 *
 * Both surfaces render **this component** — the composer pill's popover and the
 * inspector's configuration row. That is deliberate (AGENTS §2.27): a control
 * lifted out of its old subtree must own its own interaction, and two hand-written
 * copies of the same list is how the two surfaces end up disagreeing about which
 * rows are checked. There is no DOM syncing here: every row's `checked` is derived
 * from the `value` prop on each render, and every click reports the *next* array
 * upward through `onChange`.
 *
 * Interaction rules, in one place:
 *
 * - The list is a `group` of native checkboxes, not a `radiogroup`: the selection
 *   is a set, and a native checkbox already exposes its checked state to a screen
 *   reader (with the label as its accessible name and the keyboard behaviour the
 *   browser provides). The old control was a radio list, so "bind two bases" was
 *   not expressible at all.
 * - A checked row can always be unchecked, even at the cap.
 * - Once the cap is reached, unchecked rows are `disabled` and the footer states
 *   why. They are **not** silently ignored: a click that did nothing would read as
 *   a broken checkbox.
 * - The passage-budget sentence is not decoration: the backend caps merged
 *   retrieval at the single-base budget, so "bind more" buys recall, never prompt
 *   space. A UI that let a user infer "8 bases = 8× context" would be lying.
 */

export interface KnowledgeBaseOption {
  id: string;
  name: string;
}

export interface KnowledgeMultiSelectProps {
  /** Every bindable base, in the order the server listed them. */
  bases: KnowledgeBaseOption[];
  /** The current binding, in selection order (first = primary). */
  value: string[];
  /**
   * Report the next binding. Called once per click; the caller is the single
   * writer of the conversation record.
   */
  onChange: (ids: string[]) => void;
  /** Disable every row (no conversation open, or a save is in flight). */
  disabled?: boolean;
  /** Show the "manage / create knowledge bases" link in the footer. */
  onManage?: () => void;
  /**
   * Prefix for `data-testid`s so the pill and the inspector do not collide in the
   * DOM when both are mounted.
   */
  testIdPrefix?: string;
  className?: string;
}

export function KnowledgeMultiSelect({
  bases,
  value,
  onChange,
  disabled = false,
  onManage,
  testIdPrefix = 'knowledge',
  className,
}: KnowledgeMultiSelectProps) {
  const selected = new Set(value);
  const atCap = value.length >= MAX_KNOWLEDGE_BASES;
  const hintId = useId();

  const toggle = (id: string, checked: boolean) => {
    // The only reachable refusal here is the cap, and the cap state is already
    // visible: unchecked rows are `disabled` and the footer carries the hint, so
    // there is nothing extra to report. Re-checking an id is a no-op, and a
    // malformed id cannot come from a rendered row.
    const result = toggledKnowledgeBases(value, id, checked);
    if (!result.ok) return;
    onChange(result.ids);
  };

  return (
    <div className={cn('flex min-h-0 flex-col', className)}>
      <div
        data-testid={`${testIdPrefix}-list`}
        role="group"
        aria-label={translate('chat.knowledgeSelectLabel')}
        aria-describedby={atCap ? hintId : undefined}
        className="min-h-0 flex-1 overflow-y-auto"
      >
        {bases.length === 0 ? (
          <p className="px-2.5 py-2 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
            {translate('chat.pillKnowledgeEmpty')}
          </p>
        ) : (
          bases.map((base) => {
            const checked = selected.has(base.id);
            // Checked rows stay clickable at the cap so the user can swap a base
            // by unchecking one first. Only *adding* is refused.
            const rowDisabled = disabled || (!checked && atCap);
            return (
              <label
                key={base.id}
                className={cn(
                  'flex items-start gap-2 px-2.5 py-1.5',
                  rowDisabled ? 'cursor-not-allowed' : 'cursor-pointer hover:bg-[var(--hover)]',
                  rowDisabled && checked ? 'bg-[var(--selected)]' : '',
                )}
              >
                <input
                  type="checkbox"
                  data-testid={`${testIdPrefix}-${base.id}`}
                  checked={checked}
                  disabled={rowDisabled}
                  /*
                    No `aria-pressed`: `input[type=checkbox]` already exposes its
                    checked state, and `aria-pressed` on an input is a disallowed
                    ARIA attribute (axe's `aria-allowed-attr`). The keyboard
                    discipline comes from the native checkbox + the wrapping
                    `<label>`, which is what the old single-select rows had.
                  */
                  aria-describedby={!checked && atCap ? hintId : undefined}
                  onChange={(event) => toggle(base.id, event.target.checked)}
                  className="mt-0.5 accent-[var(--accent)]"
                />
                <span className="flex min-w-0 flex-1 items-center gap-1.5">
                  <span className="truncate text-[length:var(--text-xs)] text-[var(--text)]">
                    {base.name}
                  </span>
                  {checked ? (
                    <Check
                      size={12}
                      aria-hidden="true"
                      className="shrink-0 text-[var(--accent-text)]"
                    />
                  ) : null}
                </span>
              </label>
            );
          })
        )}
      </div>

      <div className="border-t border-[var(--border)] px-2.5 py-1.5">
        <div className="flex items-center justify-between gap-2">
          <span
            data-testid={`${testIdPrefix}-count`}
            className="text-[length:var(--text-2xs)] tnum text-[var(--text-tertiary)]"
          >
            {translate('chat.knowledgeCount', {
              count: value.length,
              max: MAX_KNOWLEDGE_BASES,
            })}
          </span>
          <button
            type="button"
            data-testid={`${testIdPrefix}-clear`}
            disabled={disabled || value.length === 0}
            onClick={() => onChange([])}
            className={cn(
              'rounded-[var(--radius-xs)] px-1.5 py-0.5 text-[length:var(--text-2xs)]',
              'text-[var(--text-secondary)] hover:bg-[var(--hover)] hover:text-[var(--text)]',
              'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
              'disabled:cursor-not-allowed disabled:text-[var(--text-quaternary)] disabled:hover:bg-transparent',
            )}
          >
            {translate('chat.knowledgeClear')}
          </button>
        </div>
        {atCap ? (
          <p
            id={hintId}
            data-testid={`${testIdPrefix}-cap-hint`}
            className="mt-1 text-[length:var(--text-2xs)] text-[var(--warning)]"
          >
            {translate('chat.knowledgeCapHint', { max: MAX_KNOWLEDGE_BASES })}
          </p>
        ) : null}
        {/*
          The honest-budget line. Present in both surfaces on purpose — someone who
          only ever opens the inspector must learn the same thing.
        */}
        <p
          data-testid={`${testIdPrefix}-budget-note`}
          className="mt-1 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]"
        >
          {translate('chat.knowledgeBudgetNote')}
        </p>
        {onManage ? (
          <button
            type="button"
            data-testid={`${testIdPrefix}-manage`}
            onClick={onManage}
            className="mt-1 text-start text-[length:var(--text-2xs)] text-[var(--accent-text)] hover:underline"
          >
            {translate('chat.knowledgeManage')}
          </button>
        ) : null}
      </div>
    </div>
  );
}
