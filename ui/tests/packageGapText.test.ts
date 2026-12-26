import { afterEach, describe, expect, it } from 'vitest';
import { gapText } from '@/features/settings/PackagePanel';
import { getLocale, setLocale } from '@/lib/i18n';
import type { PackageGap } from '@/lib/api';

/**
 * Package gaps arrive as a code plus parameters; the page shows the translation
 * for that code.
 *
 * The backend writes `detail` in Chinese. Showing it verbatim made the whole
 * integration-package report Chinese-only on an English page, and a runtime
 * library's name was the one placeholder that is itself translated.
 */

const initialLocale = getLocale();

afterEach(() => {
  setLocale(initialLocale);
});

function gap(overrides: Partial<PackageGap>): PackageGap {
  return {
    category: 'runtime',
    key: '^cublas64_\\d+\\.dll$',
    code: 'runtime.dep.path',
    detail: '后端的中文兜底文案',
    params: {},
    resolution: 'path',
    blocks: [],
    ...overrides,
  };
}

describe('gapText', () => {
  it('shows the Chinese translation in the Chinese UI', () => {
    setLocale('zh-CN');

    const text = gapText(gap({ params: { name: 'cublas' } }));

    expect(text).toContain('CUDA cuBLAS 运行库不在包内');
    expect(text).not.toContain('{name}');
    expect(text).not.toBe('后端的中文兜底文案');
  });

  it('shows the English translation, library name included, in the English UI', () => {
    setLocale('en-US');

    const text = gapText(gap({ params: { name: 'cublas' } }));

    expect(text).toContain('CUDA cuBLAS runtime is not in the package');
    expect(text).not.toMatch(/[\u4e00-\u9fff]/);
  });

  it('interpolates the parameters the backend sent', () => {
    setLocale('en-US');

    const text = gapText(
      gap({
        category: 'runtime',
        key: '^cublas64_\\d+\\.dll$',
        code: 'runtime.dep.missing',
        params: { name: 'cublas' },
        resolution: '',
      }),
    );

    expect(text.startsWith('CUDA cuBLAS runtime is missing: not in the package')).toBe(true);
    expect(text).not.toContain('{name}');
  });

  it('falls back to the backend wording for a code it cannot translate', () => {
    setLocale('en-US');

    expect(gapText(gap({ code: 'runtime.somethingNew' }))).toBe('后端的中文兜底文案');
    // A manifest saved before codes existed has neither `code` nor `params`.
    expect(gapText(gap({ code: '', params: undefined as unknown as Record<string, string> }))).toBe(
      '后端的中文兜底文案',
    );
  });
});
