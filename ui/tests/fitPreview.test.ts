import { afterEach, describe, expect, it } from 'vitest';
import {
  fitBackfill,
  fitLayersLabel,
  fitOutcome,
  fitPreviewRequest,
} from '@/features/params/fitPreview';
import { getLocale, setLocale } from '@/lib/i18n';
import type { FitPreview } from '@/lib/api/types';

/**
 * The memory-fit preview decides three things without touching the DOM: what it
 * asks the fitter, what may be done with the answer, and which values a backfill
 * writes. Each has a way to be wrong that the page itself could not catch —
 * a `0` sent for an empty field, a number measured without the GPU shown as an
 * answer, a layer count from a fit that needed `-ot` written into a form that
 * cannot express it.
 *
 * The sample is the recorded answer of `llama-fit-params.exe` (build 13127) for
 * one CUDA device.
 */

const initialLocale = getLocale();

afterEach(() => {
  setLocale(initialLocale);
});

function preview(overrides: Partial<FitPreview> = {}): FitPreview {
  return {
    model: 'D:\\models\\m.gguf',
    n_ctx: 32768,
    n_gpu_layers: -1,
    tensor_split: null,
    tensor_overrides: null,
    expressible_in_editor: true,
    devices: [
      { name: 'CUDA0', model_mib: 811, context_mib: 3584, compute_mib: 647 },
      { name: 'Host', model_mib: 170, context_mib: 0, compute_mib: 48 },
    ],
    gpu_visible: true,
    build_has_gpu_backend: true,
    devices_missing: false,
    ...overrides,
  };
}

describe('fitPreviewRequest', () => {
  it('asks about the model and sends the two --fit knobs as filled in', () => {
    expect(fitPreviewRequest({ fit_target: ' 2048 ', fit_ctx: 8192 }, 'D:\\m.gguf')).toEqual({
      model: 'D:\\m.gguf',
      fit_target: '2048',
      fit_ctx: 8192,
    });
  });

  it('sends neither the context nor the layer count in the form', () => {
    // `--fit` only adjusts arguments left unset. Passing these would make the
    // answer "whatever was passed", not what the engine would choose.
    const body = fitPreviewRequest(
      { ctx_size: 4096, n_gpu_layers: 20, fit_target: '', fit_ctx: '' },
      'D:\\m.gguf',
    );

    expect(Object.keys(body)).toEqual(['model']);
  });

  it.each([undefined, '', '   ', '-', '8192.5', -1])(
    'does not turn %s into a fit_ctx',
    (fit_ctx) => {
      expect(fitPreviewRequest({ fit_ctx }, 'D:\\m.gguf')).not.toHaveProperty('fit_ctx');
    },
  );
});

describe('fitOutcome', () => {
  it('lets a plain answer be written into the form', () => {
    expect(fitOutcome(preview())).toEqual({ kind: 'apply' });
  });

  it('refuses a fit that needed per-tensor overrides the editor cannot express', () => {
    const answer = preview({ tensor_overrides: 'blk.14.exps=CPU', expressible_in_editor: false });

    expect(fitOutcome(answer)).toEqual({ kind: 'not-expressible', reason: 'overrides' });
  });

  it('refuses a fit that needed a per-GPU split', () => {
    const answer = preview({ tensor_split: [50, 50], expressible_in_editor: false });

    expect(fitOutcome(answer)).toEqual({ kind: 'not-expressible', reason: 'split' });
  });

  it('reports a missing GPU ahead of anything the form could have taken', () => {
    const answer = preview({ devices_missing: true });

    expect(fitOutcome(answer)).toEqual({ kind: 'gpu-hidden' });
  });
});

describe('fitBackfill', () => {
  it('writes exactly the two values the editor has controls for', () => {
    expect(fitBackfill(preview())).toEqual({ ctx_size: 32768, n_gpu_layers: '-1' });
  });
});

describe('fitLayersLabel', () => {
  it('names -1 the way the editor does: automatic, not a number of layers', () => {
    setLocale('en-US');

    expect(fitLayersLabel(-1)).toBe('automatic');
    expect(fitLayersLabel(28)).toBe('28');
  });
});
