import { beforeEach, describe, expect, it, vi } from 'vitest';

/**
 * Theme persistence.
 *
 * The backend `theme` key existed from the start and nothing read or wrote it.
 * The contract is deliberately asymmetric: a local choice always wins (that is
 * the pre-existing behaviour), the backend value only seeds a machine that has
 * never chosen, and every user change is written through `updateConfig`.
 */
const { updateConfig } = vi.hoisted(() => ({
  updateConfig: vi.fn().mockResolvedValue({}),
}));

vi.mock('@/lib/api', () => ({ systemApi: { updateConfig } }));

import { useUiStore } from '@/lib/stores/ui';

const STORAGE_KEY = 'lunarshroud_theme';

describe('theme persistence', () => {
  beforeEach(() => {
    localStorage.clear();
    updateConfig.mockClear();
    useUiStore.setState({ themePreference: 'system', resolvedTheme: 'light' });
  });

  it('writes a user change through updateConfig', () => {
    useUiStore.getState().setThemePreference('dark');
    expect(useUiStore.getState().themePreference).toBe('dark');
    expect(localStorage.getItem(STORAGE_KEY)).toBe('dark');
    expect(updateConfig).toHaveBeenCalledWith({ theme: 'dark' });
  });

  it('seeds the theme from config when this machine has no stored choice', () => {
    useUiStore.getState().hydrateThemeFromConfig('dark');
    expect(useUiStore.getState().themePreference).toBe('dark');
    // Seeding does not fabricate a local preference; the backend stays authoritative.
    expect(localStorage.getItem(STORAGE_KEY)).toBeNull();
    expect(updateConfig).not.toHaveBeenCalled();
  });

  it('never overrides an existing local choice', () => {
    localStorage.setItem(STORAGE_KEY, 'light');
    useUiStore.getState().hydrateThemeFromConfig('dark');
    expect(useUiStore.getState().themePreference).toBe('system');
  });

  it('ignores an unknown config value', () => {
    useUiStore.getState().hydrateThemeFromConfig('plasma');
    expect(useUiStore.getState().themePreference).toBe('system');
  });
});
