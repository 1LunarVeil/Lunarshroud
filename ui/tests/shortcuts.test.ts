import { describe, expect, it } from 'vitest';
import type { AppConfig, ShortcutBindingInfo } from '@/lib/api/types';
import {
  bindingFromEvent,
  findShortcutConflict,
  formatBinding,
  isModifierKey,
  matchesBinding,
  shortcutValues,
} from '@/lib/shortcuts';

/**
 * Shortcut mechanics.
 *
 * The binding table lives in `backend/core/shortcuts.py` and arrives through
 * `GET /api/system/config`; this module only converts events and compares them.
 * These tests pin the two places a mistake hides: the canonical form must match
 * what the backend accepts (`mod`, one key, physical key names), and matching must
 * be exact — a stray Shift must not fire the unshifted chord.
 */

function keydown(
  key: string,
  code: string,
  modifiers: { ctrl?: boolean; meta?: boolean; alt?: boolean; shift?: boolean } = {},
): KeyboardEvent {
  return new KeyboardEvent('keydown', {
    key,
    code,
    ctrlKey: modifiers.ctrl ?? false,
    metaKey: modifiers.meta ?? false,
    altKey: modifiers.alt ?? false,
    shiftKey: modifiers.shift ?? false,
  });
}

const CATALOG: ShortcutBindingInfo[] = [
  {
    action: 'command_palette',
    config_key: 'shortcut_command_palette',
    default: 'mod+k',
    value: 'mod+k',
  },
  {
    action: 'toggle_sidebar',
    config_key: 'shortcut_toggle_sidebar',
    default: 'mod+b',
    value: 'mod+b',
  },
];

describe('bindingFromEvent', () => {
  it('treats Ctrl and Cmd as the same primary modifier', () => {
    expect(bindingFromEvent(keydown('k', 'KeyK', { ctrl: true }))).toBe('mod+k');
    expect(bindingFromEvent(keydown('K', 'KeyK', { meta: true }))).toBe('mod+k');
  });

  it('keeps the physical key when Shift changes the character', () => {
    expect(bindingFromEvent(keydown('K', 'KeyK', { ctrl: true, shift: true }))).toBe(
      'mod+shift+k',
    );
  });

  it('names punctuation and arrows like the backend validator', () => {
    expect(bindingFromEvent(keydown(',', 'Comma', { ctrl: true }))).toBe('mod+comma');
    expect(bindingFromEvent(keydown('ArrowUp', 'ArrowUp', { alt: true }))).toBe(
      'alt+arrowup',
    );
  });

  it('refuses a bare key or a modifier-only press', () => {
    expect(bindingFromEvent(keydown('k', 'KeyK'))).toBeNull();
    expect(bindingFromEvent(keydown('Shift', 'ShiftLeft', { shift: true }))).toBeNull();
    expect(isModifierKey('Control')).toBe(true);
    expect(isModifierKey('k')).toBe(false);
  });
});

describe('matchesBinding', () => {
  it('requires the exact modifiers', () => {
    const binding = 'mod+shift+k';
    expect(matchesBinding(keydown('K', 'KeyK', { ctrl: true, shift: true }), binding)).toBe(
      true,
    );
    expect(matchesBinding(keydown('K', 'KeyK', { ctrl: true }), binding)).toBe(false);
    expect(
      matchesBinding(keydown('K', 'KeyK', { ctrl: true, shift: true, alt: true }), binding),
    ).toBe(false);
  });

  it('does not match an unknown or empty binding', () => {
    expect(matchesBinding(keydown('k', 'KeyK', { ctrl: true }), '')).toBe(false);
    expect(matchesBinding(keydown('j', 'KeyJ', { ctrl: true }), 'mod+k')).toBe(false);
  });
});

describe('formatBinding', () => {
  it('renders human labels and never the canonical token', () => {
    expect(formatBinding('mod+shift+k')).toBe('Ctrl + Shift + K');
    expect(formatBinding('mod+comma')).toBe('Ctrl + ,');
    expect(formatBinding('alt+enter')).toBe('Alt + Enter');
    expect(formatBinding('')).toBe('');
  });
});

describe('the catalogue helpers', () => {
  it('reads the draft value with the catalogue default as fallback', () => {
    const config = {
      shortcut_command_palette: 'mod+alt+p',
      shortcut_toggle_sidebar: '',
    } as unknown as AppConfig;
    expect(shortcutValues(CATALOG, config)).toEqual({
      shortcut_command_palette: 'mod+alt+p',
      shortcut_toggle_sidebar: 'mod+b',
    });
  });

  it('finds the other action already using a chord', () => {
    const values = {
      shortcut_command_palette: 'mod+k',
      shortcut_toggle_sidebar: 'mod+b',
    };
    expect(
      findShortcutConflict(CATALOG, values, 'shortcut_toggle_sidebar', 'mod+k')?.action,
    ).toBe('command_palette');
    expect(findShortcutConflict(CATALOG, values, 'shortcut_command_palette', 'mod+k')).toBeNull();
  });
});
