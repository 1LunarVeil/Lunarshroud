/**
 * Keyboard shortcuts: parsing, matching, display and the catalogue hook.
 *
 * **The backend owns the binding table.** `GET /api/system/config` delivers the
 * catalogue (`shortcuts`), and both the settings page and the window handlers
 * read it. This module therefore contains only *mechanics* — how a `KeyboardEvent`
 * becomes a canonical binding, how a binding is matched back, and how it is
 * displayed. There is no list of actions, defaults or config keys here on
 * purpose: a second table is how the Shortcuts tab used to advertise Ctrl+B while
 * a different handler listened for something else.
 *
 * Notation matches `backend/core/shortcuts.py`: lowercase tokens joined by `+`,
 * `mod` = Ctrl on Windows/Linux and Cmd on macOS, then `alt`, `shift`, and one
 * key name derived from `event.code` (so a shifted `K` is still the `k` key).
 */
import { useCallback, useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';
import { systemApi } from '@/lib/api';
import type { AppConfig, ShortcutBindingInfo } from '@/lib/api/types';

const MODIFIER_KEY_NAMES = new Set(['Shift', 'Control', 'Alt', 'Meta']);

const CODE_KEYS: Record<string, string> = {
  Enter: 'enter',
  NumpadEnter: 'enter',
  Escape: 'escape',
  Space: 'space',
  Tab: 'tab',
  Backspace: 'backspace',
  Delete: 'delete',
  Insert: 'insert',
  ArrowUp: 'arrowup',
  ArrowDown: 'arrowdown',
  ArrowLeft: 'arrowleft',
  ArrowRight: 'arrowright',
  Home: 'home',
  End: 'end',
  PageUp: 'pageup',
  PageDown: 'pagedown',
  Comma: 'comma',
  Period: 'period',
  Slash: 'slash',
  Semicolon: 'semicolon',
  Quote: 'quote',
  BracketLeft: 'bracketleft',
  BracketRight: 'bracketright',
  Backslash: 'backslash',
  Minus: 'minus',
  Equal: 'equal',
  Backquote: 'backquote',
};
for (let digit = 0; digit <= 9; digit += 1) {
  CODE_KEYS[`Numpad${digit}`] = String(digit);
}
for (let number = 1; number <= 24; number += 1) {
  CODE_KEYS[`F${number}`] = `f${number}`;
}

const KEY_LABELS: Record<string, string> = {
  enter: 'Enter',
  escape: 'Esc',
  space: 'Space',
  tab: 'Tab',
  backspace: 'Backspace',
  delete: 'Delete',
  insert: 'Insert',
  arrowup: '↑',
  arrowdown: '↓',
  arrowleft: '←',
  arrowright: '→',
  home: 'Home',
  end: 'End',
  pageup: 'Page Up',
  pagedown: 'Page Down',
  comma: ',',
  period: '.',
  slash: '/',
  semicolon: ';',
  quote: "'",
  bracketleft: '[',
  bracketright: ']',
  backslash: '\\',
  minus: '-',
  equal: '=',
  backquote: '`',
};

/** True for a bare modifier press, which cannot complete a binding on its own. */
export function isModifierKey(key: string): boolean {
  return MODIFIER_KEY_NAMES.has(key);
}

/**
 * The key's canonical name, from the physical key where possible.
 *
 * `event.code` makes `Shift+K` produce `k` instead of `K` and keeps letters on
 * their physical position, which is what `backend/core/shortcuts.py` validates.
 */
export function keyNameFromEvent(event: KeyboardEvent): string | null {
  const code = event.code || '';
  const mapped = CODE_KEYS[code];
  if (mapped) return mapped;
  if (code.startsWith('Key')) return code.slice(3).toLowerCase();
  if (code.startsWith('Digit')) return code.slice(5);
  const key = (event.key || '').toLowerCase();
  if (/^[a-z0-9]$/.test(key)) return key;
  return null;
}

/**
 * Turn a keydown into the canonical binding, or `null` when it is not a chord.
 *
 * A bare key (no Ctrl/Cmd and no Alt) returns `null`: the backend refuses such a
 * binding, and accepting it here would let a single letter trigger a global
 * action while the user types. Modifier-only presses also return `null` while
 * the user is still building the combination.
 */
export function bindingFromEvent(event: KeyboardEvent): string | null {
  if (isModifierKey(event.key)) return null;
  const primary = event.ctrlKey || event.metaKey;
  if (!primary && !event.altKey) return null;
  const key = keyNameFromEvent(event);
  if (!key) return null;
  const parts: string[] = [];
  if (primary) parts.push('mod');
  if (event.altKey) parts.push('alt');
  if (event.shiftKey) parts.push('shift');
  parts.push(key);
  return parts.join('+');
}

/** Does this keydown match a canonical binding? Exact modifiers, one key. */
export function matchesBinding(event: KeyboardEvent, binding: string): boolean {
  if (!binding) return false;
  const parts = binding.toLowerCase().split('+');
  const key = parts[parts.length - 1];
  if (!key) return false;
  if (parts.includes('mod') !== (event.ctrlKey || event.metaKey)) return false;
  if (parts.includes('alt') !== event.altKey) return false;
  if (parts.includes('shift') !== event.shiftKey) return false;
  return keyNameFromEvent(event) === key;
}

function isApplePlatform(): boolean {
  if (typeof navigator === 'undefined') return false;
  return /Mac|iPhone|iPad|iPod/i.test(navigator.platform || navigator.userAgent);
}

/** Human-readable binding, e.g. `Ctrl + Shift + K` (`⌘ + ⇧ + K` on macOS). */
export function formatBinding(binding: string): string {
  if (!binding) return '';
  const apple = isApplePlatform();
  return binding
    .split('+')
    .map((part) => {
      if (part === 'mod') return apple ? '⌘' : 'Ctrl';
      if (part === 'alt') return apple ? '⌥' : 'Alt';
      if (part === 'shift') return apple ? '⇧' : 'Shift';
      const label = KEY_LABELS[part];
      if (label) return label;
      if (part.length === 1) return part.toUpperCase();
      return part.charAt(0).toUpperCase() + part.slice(1);
    })
    .join(' + ');
}

/** Current values keyed by config key, with the factory default as fallback. */
export function shortcutValues(
  catalog: readonly ShortcutBindingInfo[],
  config: AppConfig,
): Record<string, string> {
  const values: Record<string, string> = {};
  for (const entry of catalog) {
    const raw = config[entry.config_key];
    values[entry.config_key] = typeof raw === 'string' && raw ? raw : entry.default;
  }
  return values;
}

/**
 * The other action already using `binding`, or `null`.
 *
 * The settings tab refuses the change before it reaches the draft; the backend
 * refuses it again at save time. Both messages name the other action, because
 * "conflict" without the counterpart leaves the user guessing which one to move.
 */
export function findShortcutConflict(
  catalog: readonly ShortcutBindingInfo[],
  values: Record<string, string>,
  configKey: string,
  binding: string,
): ShortcutBindingInfo | null {
  for (const entry of catalog) {
    if (entry.config_key === configKey) continue;
    if ((values[entry.config_key] ?? entry.value) === binding) return entry;
  }
  return null;
}

export interface ShortcutBindings {
  /** Catalogue in display order, as the backend delivered it. */
  catalog: ShortcutBindingInfo[];
  /** Action id → stored binding, for display and matching. */
  bindings: Record<string, string>;
  /** Whether this keydown fires `action`'s configured binding. */
  matches: (action: string, event: KeyboardEvent) => boolean;
}

/**
 * Read the catalogue once per window and expose a matcher.
 *
 * The query key is the same one the settings form uses, so saving a binding
 * invalidates this cache and the handlers pick the new value up without a
 * reload. Before the first response there is no binding and `matches` is false;
 * that is deliberate — inventing a local fallback would be the second source of
 * truth this module removes.
 */
export function useShortcutBindings(): ShortcutBindings {
  const config = useQuery({
    queryKey: ['system', 'config'],
    queryFn: systemApi.getConfig,
  });
  const catalog = useMemo(
    () => config.data?.shortcuts ?? [],
    [config.data],
  );
  const bindings = useMemo(() => {
    const map: Record<string, string> = {};
    for (const entry of catalog) map[entry.action] = entry.value;
    return map;
  }, [catalog]);
  const matches = useCallback(
    (action: string, event: KeyboardEvent) => {
      const binding = bindings[action];
      return binding ? matchesBinding(event, binding) : false;
    },
    [bindings],
  );
  return { catalog, bindings, matches };
}
