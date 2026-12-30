import { afterEach, describe, expect, it, vi } from 'vitest';
import { pickPath } from '@/lib/api/client';

describe('pickPath outside Tauri', () => {
  afterEach(() => {
    delete window.__TAURI__;
    vi.restoreAllMocks();
  });

  it('returns null and never calls window.prompt, even with a legacy prompt label', async () => {
    // WebView2 returns null from window.prompt immediately; the browser dev channel
    // must leave the field editable instead of opening a dialog that cannot work.
    delete window.__TAURI__;
    const prompt = vi.spyOn(window, 'prompt').mockReturnValue('typed by the old fallback');
    await expect(
      pickPath('dir', { prompt: '选择目录', current: 'D:\\work' }),
    ).resolves.toBeNull();
    expect(prompt).not.toHaveBeenCalled();
  });

  it('still uses the native dialog command inside Tauri', async () => {
    const invoke = vi.fn(async () => 'D:\\picked');
    window.__TAURI__ = { core: { invoke } };
    await expect(pickPath('dir', { prompt: 'unused', current: 'D:\\work' })).resolves.toBe(
      'D:\\picked',
    );
    expect(invoke).toHaveBeenCalledWith('open_directory_dialog', { current: 'D:\\work' });
  });
});
