import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it } from 'vitest';
import { FitPreviewBlock } from '@/features/params/FitPreviewBlock';
import type { FitPreview } from '@/lib/api/types';
import { setLocale } from '@/lib/i18n';

/**
 * The preview block's one rule: an answer that cannot be used is never drawn as
 * an answer. A number measured without the GPU, or one that needs `-ot` / `-ts`
 * which the form has no control for, shows its reason instead of a "write into
 * the form" button.
 */

const GPU_ANSWER: FitPreview = {
  model: 'D:\\models\\m.gguf',
  n_ctx: 32768,
  n_gpu_layers: -1,
  tensor_split: null,
  tensor_overrides: null,
  expressible_in_editor: true,
  // Recorded from `llama-fit-params.exe` (build 13127) on one CUDA device.
  devices: [
    { name: 'CUDA0', model_mib: 811, context_mib: 3584, compute_mib: 647 },
    { name: 'Host', model_mib: 170, context_mib: 0, compute_mib: 48 },
  ],
  gpu_visible: true,
  build_has_gpu_backend: true,
  devices_missing: false,
};

function block(overrides: Partial<Parameters<typeof FitPreviewBlock>[0]> = {}) {
  return renderToStaticMarkup(
    createElement(FitPreviewBlock, {
      canRun: true,
      busy: false,
      answer: null,
      error: null,
      outcome: null,
      canApply: true,
      onRun: () => undefined,
      onApply: () => undefined,
      ...overrides,
    }),
  );
}

/** The opening tag of one test id, whatever order its attributes render in. */
function openTag(html: string, testid: string): string {
  const tag = html.match(new RegExp(`<[a-z]+[^>]*data-testid="${testid}"[^>]*>`))?.[0];
  expect(tag, `no element carries data-testid="${testid}"`).toBeDefined();
  return tag ?? '';
}

/**
 * Whether the element is disabled. The attribute only — the button's class list
 * is full of `disabled:` utilities, which a substring test would mistake for it.
 */
function isDisabled(tag: string): boolean {
  return /\sdisabled=""/.test(tag);
}

describe('the fit preview block', () => {
  afterEach(() => {
    setLocale('en-US');
  });

  it('offers a usable answer with one line per device the fitter saw', () => {
    setLocale('en-US');
    const html = block({ answer: GPU_ANSWER, outcome: { kind: 'apply' } });

    expect(isDisabled(openTag(html, 'fit-preview-apply'))).toBe(false);
    expect(html).toContain('data-testid="fit-preview-answer"');
    expect(html).toContain('32,768');
    expect(html).toContain('automatic');
    expect(openTag(html, 'fit-preview-note')).not.toContain('data-warning');
    // Two devices, then the sentence that says what the numbers do not promise.
    const note = html.split('data-testid="fit-preview-note"', 2)[1] ?? '';
    expect(note.match(/<p>/g)).toHaveLength(3);
    expect(note).toContain('CUDA0');
    expect(note).toContain('Host');
  });

  it('never draws a CPU-only measurement as an answer', () => {
    const html = block({
      answer: { ...GPU_ANSWER, devices_missing: true },
      outcome: { kind: 'gpu-hidden' },
    });

    expect(html).not.toContain('data-testid="fit-preview-answer"');
    expect(html).not.toContain('data-testid="fit-preview-apply"');
    expect(html).not.toContain('32,768');
    expect(openTag(html, 'fit-preview-note')).toContain('data-warning');
    expect(html).toContain('saw only system memory');
  });

  it.each([
    ['overrides', '-ot'],
    ['split', '-ts'],
  ] as const)('explains that a fit needing %s cannot be written back', (reason, flag) => {
    const html = block({
      answer: { ...GPU_ANSWER, expressible_in_editor: false },
      outcome: { kind: 'not-expressible', reason },
    });

    expect(html).not.toContain('data-testid="fit-preview-answer"');
    expect(html).not.toContain('data-testid="fit-preview-apply"');
    expect(html).toContain(flag);
  });

  it('shows the backend’s reason when the fitter could not run', () => {
    const html = block({ error: 'This build does not ship llama-fit-params.exe.' });

    expect(html).not.toContain('data-testid="fit-preview-apply"');
    expect(html).toContain('llama-fit-params.exe');
    expect(openTag(html, 'fit-preview-note')).toContain('data-warning');
  });

  it('waits to write back while the remembered settings are still loading', () => {
    const html = block({ answer: GPU_ANSWER, outcome: { kind: 'apply' }, canApply: false });

    expect(isDisabled(openTag(html, 'fit-preview-apply'))).toBe(true);
  });

  it('says what the button will do before anything was asked', () => {
    const html = block();

    expect(html).not.toContain('data-testid="fit-preview-apply"');
    expect(openTag(html, 'fit-preview-note')).not.toContain('data-warning');
    expect(html).toContain('Ask the engine what it would choose');
  });
});
