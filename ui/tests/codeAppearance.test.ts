import { describe, expect, it } from 'vitest';
import { DEFAULT_CODE_APPEARANCE } from '@/lib/codeAppearance';
import { highlightCode } from '@/lib/highlight';

/**
 * The code-block appearance options must change the produced markup, not just be
 * stored. `highlightCode` used to render both themes and defer the choice to CSS
 * that did not exist, so every block looked the same. These tests pin the single
 * explicit theme and the defaults every code block starts from.
 */
describe('code appearance', () => {
  it('defaults match the backend DEFAULT_CONFIG', () => {
    expect(DEFAULT_CODE_APPEARANCE).toEqual({
      theme: 'dark',
      lineNumbers: false,
      wrap: false,
      ligatures: true,
    });
  });

  it('emits a different highlighted document per theme', async () => {
    const dark = await highlightCode('const value = 1;', 'javascript', 'dark');
    const light = await highlightCode('const value = 1;', 'javascript', 'light');
    expect(dark).not.toBeNull();
    expect(light).not.toBeNull();
    expect(dark).not.toBe(light);
    // Shiki names the theme in the generated class list when one theme is used.
    expect(dark).toContain('github-dark');
    expect(light).toContain('github-light');
  });

  it('unknown languages still fall back to plain text', async () => {
    await expect(highlightCode('x', 'not-a-real-language', 'dark')).resolves.toBeNull();
  });
});
