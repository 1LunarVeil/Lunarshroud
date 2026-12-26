import { Button } from '@/components/ui/Button';
import { translate } from '@/lib/i18n';
import type { FitPreview } from '@/lib/api/types';
import { fitLayersLabel } from './fitPreview';
import type { FitOutcome } from './fitPreview';

interface FitPreviewBlockProps {
  /** A model file and a usable runtime are selected. */
  canRun: boolean;
  busy: boolean;
  answer: FitPreview | null;
  /** The backend's own message, localized here so a language switch reaches it. */
  error: string | null;
  outcome: FitOutcome | null;
  /** False while this model's remembered settings are still being loaded. */
  canApply: boolean;
  onRun: () => void;
  onApply: () => void;
}

/**
 * "Preview the automatic fit", under the two rows that decide whether a model
 * fits at all.
 *
 * It sits **below** the rows and not inside one: a row is one control high
 * (`settings-and-params.spec.ts` measures it), and this block's answer grows
 * with the number of devices.
 *
 * Every state says something. A number that cannot be written back, or that
 * was measured without the GPU, is never shown as if it were an answer.
 */
export function FitPreviewBlock({
  canRun,
  busy,
  answer,
  error,
  outcome,
  canApply,
  onRun,
  onApply,
}: FitPreviewBlockProps) {
  /** `true` when the note is a reason the answer cannot be used. */
  const warning = Boolean(error) || outcome?.kind === 'gpu-hidden' || outcome?.kind === 'not-expressible';
  const applicable = Boolean(answer) && outcome?.kind === 'apply';

  let lines: string[];
  if (error) {
    lines = [error];
  } else if (answer && outcome?.kind === 'gpu-hidden') {
    lines = [translate('params.fit.gpuHidden')];
  } else if (answer && outcome?.kind === 'not-expressible') {
    lines = [
      translate(
        outcome.reason === 'overrides' ? 'params.fit.needsOverrides' : 'params.fit.needsSplit',
      ),
    ];
  } else if (answer) {
    // One line per device the fitter saw; a multi-GPU machine lists several.
    lines = [
      ...answer.devices.map((device) =>
        translate('params.fit.device', {
          name: device.name,
          model: String(device.model_mib),
          context: String(device.context_mib),
          compute: String(device.compute_mib),
        }),
      ),
      translate('params.fit.caveat'),
    ];
  } else {
    lines = [translate('params.fit.runHelp')];
  }

  return (
    <div
      data-testid="fit-preview"
      className="flex flex-col gap-[var(--space-0-5)] px-[var(--space-3)] pb-[var(--space-1)] pt-[var(--space-1)]"
    >
      <div className="flex flex-wrap items-center gap-x-[var(--space-2)] gap-y-[var(--space-1)]">
        <Button
          size="sm"
          variant="ghost"
          loading={busy}
          disabled={!canRun}
          onClick={onRun}
          data-testid="fit-preview-run"
        >
          {translate('params.fit.run')}
        </Button>
        {answer && !warning ? (
          <span
            data-testid="fit-preview-answer"
            className="tnum text-[length:var(--text-2xs)] text-[var(--text-secondary)]"
          >
            {translate('params.fit.answer', {
              ctx: answer.n_ctx.toLocaleString(),
              layers: fitLayersLabel(answer.n_gpu_layers),
            })}
          </span>
        ) : null}
        {applicable ? (
          <Button
            size="sm"
            variant="subtle"
            disabled={!canApply}
            onClick={onApply}
            data-testid="fit-preview-apply"
          >
            {translate('params.fit.apply')}
          </Button>
        ) : null}
      </div>
      <div
        data-testid="fit-preview-note"
        data-warning={warning || undefined}
        className={`flex flex-col gap-[var(--space-0-5)] text-[length:var(--text-2xs)] ${
          warning ? 'text-[var(--warning)]' : 'text-[var(--text-tertiary)]'
        }`}
      >
        {lines.map((line) => (
          <p key={line}>{line}</p>
        ))}
      </div>
    </div>
  );
}
