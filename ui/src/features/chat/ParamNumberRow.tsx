import { cn } from '@/lib/utils';
import type { PresetParamField } from '@/features/chat/presetParams';

/**
 * One generation-parameter row, shared by the inspector and the preset manager.
 *
 * The min/max/step attributes come from the same table the submit validation
 * reads (`PRESET_PARAM_FIELDS`), so the spinner bounds and the readable error
 * can never disagree. `0` is a legal temperature/top_k: the field shows `0`
 * and only an empty/invalid entry becomes `NaN` for validation to report.
 */
export function ParamNumberRow({
  field,
  label,
  value,
  onChange,
  testId,
  describedBy,
}: {
  field: PresetParamField;
  label: string;
  value: number;
  onChange: (value: number) => void;
  testId: string;
  describedBy?: string;
}) {
  const invalid =
    !Number.isFinite(value) ||
    value < field.min ||
    value > field.max ||
    (field.integer && !Number.isInteger(value));
  return (
    <div className="flex items-center gap-2">
      <label
        htmlFor={testId}
        className="flex-1 text-[length:var(--text-2xs)] text-[var(--text-secondary)]"
      >
        {label}
      </label>
      <input
        id={testId}
        data-testid={testId}
        type="number"
        min={field.min}
        max={field.max}
        step={field.step}
        value={Number.isFinite(value) ? value : ''}
        aria-invalid={invalid || undefined}
        aria-describedby={describedBy}
        onChange={(event) =>
          onChange(event.target.value === '' ? Number.NaN : Number(event.target.value))
        }
        className={cn(
          'h-[var(--control-h-sm)] w-24 rounded-[var(--radius-sm)] border bg-[var(--surface)] px-1.5 text-end text-[length:var(--text-2xs)] tnum',
          invalid ? 'border-[var(--danger)]' : 'border-[var(--border-control)]',
        )}
      />
    </div>
  );
}
