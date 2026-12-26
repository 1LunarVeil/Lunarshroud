import type { FitPreview } from '@/lib/api/types';
import { translate } from '@/lib/i18n';

/**
 * The memory-fit preview: ask llama.cpp's own fitter what `--fit` would choose.
 *
 * The three functions here are the whole decision. The editor's VRAM band is
 * arithmetic on the file; these answers come from the engine and include the
 * memory free at this moment. What they are **not** is a promise: the fitter
 * only adjusts arguments that were left unset, so the form's current `-c` and
 * `-ngl` are deliberately not sent.
 */

export interface FitPreviewRequest {
  model: string;
  fit_target?: string;
  fit_ctx?: number;
}

/** What the page asks the fitter: the model and the two `--fit` knobs as filled in. */
export function fitPreviewRequest(
  values: Record<string, unknown>,
  model: string,
): FitPreviewRequest {
  const body: FitPreviewRequest = { model };
  const target = String(values.fit_target ?? '').trim();
  if (target) body.fit_target = target;
  /*
    An empty or half-typed number field means "not set", not `0`. `Number('')`
    is 0, and a 0 sent as `fit_ctx` would pin the fitter's floor to the engine's
    lowest context instead of leaving it alone.
  */
  const rawCtx = String(values.fit_ctx ?? '').trim();
  const ctx = Number(rawCtx);
  if (rawCtx !== '' && Number.isInteger(ctx) && ctx >= 0) {
    body.fit_ctx = ctx;
  }
  return body;
}

/**
 * What the page does with an answer.
 *
 * One function, so the button and the sentence explaining why there is no
 * button cannot disagree.
 */
export type FitOutcome =
  | { kind: 'apply' }
  | { kind: 'gpu-hidden' }
  | { kind: 'not-expressible'; reason: 'overrides' | 'split' };

export function fitOutcome(preview: FitPreview): FitOutcome {
  // Ahead of expressibility: with no GPU in sight the numbers are not an answer
  // at all, whatever the editor could have written back.
  if (preview.devices_missing) return { kind: 'gpu-hidden' };
  if (!preview.expressible_in_editor) {
    return { kind: 'not-expressible', reason: preview.tensor_overrides ? 'overrides' : 'split' };
  }
  return { kind: 'apply' };
}

/**
 * The layer count as the page names it. `-1` is the editor's own sentinel for
 * "leave it to the engine", not a number of layers.
 */
export function fitLayersLabel(nGpuLayers: number): string {
  return nGpuLayers < 0 ? translate('params.fit.layersAuto') : String(nGpuLayers);
}

/**
 * The values a backfill writes: only the two the editor has controls for.
 *
 * Pinning `-c` and `-ngl` from a fit that needed `-ot` / `-ts` would produce a
 * configuration that does not start, which is why `fitOutcome` refuses it.
 * `-ngl -1` is written as the editor's own "leave it to the engine" sentinel.
 */
export function fitBackfill(preview: FitPreview): { ctx_size: number; n_gpu_layers: string } {
  return { ctx_size: preview.n_ctx, n_gpu_layers: String(preview.n_gpu_layers) };
}
