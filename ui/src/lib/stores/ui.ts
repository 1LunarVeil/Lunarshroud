import { create } from 'zustand';
import { detectLocale, setLocale as persistLocale, type Locale } from '@/lib/i18n';
import { systemApi } from '@/lib/api';

/**
 * UI state that is not server data.
 *
 * Split by lifetime:
 * - `theme`, `locale`, sidebar width: persisted, survive reload.
 * - `route`, `sidebarOpen`: session state, reset on launch.
 * - inspector width/visibility: persisted per the chat settings contract.
 *
 * Server data lives in TanStack Query caches, not here — two stores for one
 * dataset is how 1.0 ended up with a panel and a page disagreeing.
 */

export type ThemePreference = 'light' | 'dark' | 'system';
export type ResolvedTheme = 'light' | 'dark';

/** Pages that own a route. Modal surfaces (settings) are not routes. */
export type PageId =
  | 'chat'
  | 'models'
  | 'params'
  | 'knowledge'
  | 'serving'
  | 'tools'
  | 'observability'
  | 'settings'
  | 'help';

const STORAGE = {
  theme: 'lunarshroud_theme',
  sidebarWidth: 'lunarshroud_sidebar_width',
  sidebarCollapsed: 'lunarshroud_sidebar_collapsed',
  inspectorWidth: 'lunarshroud_inspector_width',
  inspectorOpen: 'lunarshroud_inspector_open',
  chatRightView: 'lunarshroud_chat_inspector_view',
  navOrder: 'lunarshroud_nav_order',
} as const;

function readNumber(key: string, fallback: number): number {
  try {
    const raw = localStorage.getItem(key);
    if (!raw) return fallback;
    const value = Number(raw);
    return Number.isFinite(value) && value > 0 ? value : fallback;
  } catch {
    return fallback;
  }
}

/**
 * Whether this machine has ever stored a layout width.
 *
 * The backend `chat_sidebar_width` / `chat_panel_width` keys exist so a layout
 * survives moving to another machine (see the comment on them in `config.py`). They
 * were **never read** — the settings sheet wrote them and layout came from
 * localStorage only. `hydrateLayoutFromConfig` below closes that gap, and this
 * predicate is what makes it non-destructive: an existing local value always wins,
 * because it is the one the user last dragged on this machine.
 */
function hasStored(key: string): boolean {
  try {
    return localStorage.getItem(key) !== null;
  } catch {
    return false;
  }
}

function readBool(key: string, fallback: boolean): boolean {
  try {
    const raw = localStorage.getItem(key);
    if (raw === null) return fallback;
    return raw === '1' || raw === 'true';
  } catch {
    return fallback;
  }
}

/**
 * Read a stored JSON array of strings, or `[]`.
 *
 * The nav order is the first list this store persists, so it needs a reader of its
 * own (`readNumber` would coerce `["chat"]` to `NaN` and `readBool` to `false`).
 * Anything that is not an array of strings degrades to "use the built-in order":
 * a half-written value must not be able to reorder, hide or duplicate a
 * destination. Elements that are not strings are dropped rather than rejecting the
 * whole value, because a single bad entry is recoverable and the rest of the order
 * is what the user asked for.
 */
function readJsonList(key: string): string[] {
  try {
    const raw = localStorage.getItem(key);
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter((item): item is string => typeof item === 'string');
  } catch {
    return [];
  }
}

function write(key: string, value: string): void {
  try {
    localStorage.setItem(key, value);
  } catch {
    // A read-only profile must not break the switch itself.
  }
}

/** Read the stored theme preference, tolerating a corrupt value. */
export function readThemePreference(): ThemePreference {
  try {
    const raw = localStorage.getItem(STORAGE.theme);
    if (raw === 'light' || raw === 'dark' || raw === 'system') return raw;
  } catch {
    // fall through to system
  }
  return 'system';
}

export function resolveTheme(preference: ThemePreference): ResolvedTheme {
  if (preference === 'light' || preference === 'dark') return preference;
  try {
    return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  } catch {
    return 'light';
  }
}

interface UiState {
  route: PageId;
  themePreference: ThemePreference;
  resolvedTheme: ResolvedTheme;
  locale: Locale;
  sidebarWidth: number;
  sidebarCollapsed: boolean;
  inspectorWidth: number;
  inspectorOpen: boolean;
  settingsOpen: boolean;
  /** Which settings section to show when the sheet opens. */
  settingsTab: string;
  /**
   * The Ctrl+L model picker.
   *
   * In the store rather than local state in `AppShell` so the toolbar capsule can
   * open the same dialog. 1.0 had two entry points (the shortcut and the capsule)
   * and both are needed: the capsule is what a mouse user clicks, the shortcut is
   * what a keyboard user presses.
   */
  modelPickerOpen: boolean;
  /**
   * The Ctrl+K command palette.
   *
   * Store-backed so the shell's shortcut dispatcher can toggle it; the palette
   * used to own the keydown listener itself, which made the binding a second
   * hardcoded copy next to the settings page.
   */
  commandPaletteOpen: boolean;
  /**
   * Legacy two-view preference. The inspector now has a single configuration
   * panel (the Integrations view was removed in 2.3.1), so nothing renders from
   * this any more; the field and its persisted key stay so an older build's
   * stored value still hydrates without a migration.
   */
  chatRightView: 'config' | 'integrations';
  /**
   * Whether the chat page currently has a conversation open.
   *
   * `wallpaper_scope` needs it, and the scope is enforced in `App.tsx` (the layer
   * that actually paints the picture). The state lives in the chat page, so it has
   * to be published here rather than read from a route — "am I looking at a
   * conversation" is not derivable from the route alone, since the new-chat home
   * and a conversation are the same route.
   */
  chatInConversation: boolean;
  setChatInConversation: (value: boolean) => void;
  /**
   * User-saved sidebar order, as ids. `[]` means "the built-in order".
   *
   * A flat list rather than a per-group map: the grouping is intent and must not
   * become user data, so only *within-group* order is stored. `applyNavOrder` relies
   * on that — a cross-group id in this list is simply not found in the group being
   * ordered.
   */
  navOrder: string[];

  navigate: (page: PageId) => void;
  setThemePreference: (preference: ThemePreference) => void;
  /**
   * Seed the theme from `GET /api/system/config` on startup.
   *
   * The backend key existed since the first release and nothing read or wrote it.
   * A machine with no stored local preference adopts the backend value (so a
   * theme follows the user between machines, like the layout widths); a machine
   * that *has* dragged its own theme keeps it, which is what makes this
   * non-destructive and keeps the old local behaviour as the fallback.
   */
  hydrateThemeFromConfig: (theme: unknown) => void;
  syncResolvedTheme: () => void;
  setLocale: (locale: Locale) => void;
  setSidebarWidth: (width: number) => void;
  setSidebarCollapsed: (collapsed: boolean) => void;
  setInspectorOpen: (open: boolean) => void;
  setNavOrder: (order: string[]) => void;
  hydrateLayoutFromConfig: (config: {
    sidebar?: number;
    panel?: number;
    navOrder?: string[];
  }) => void;
  setSettingsOpen: (open: boolean) => void;
  setCommandPaletteOpen: (open: boolean) => void;
  setModelPickerOpen: (open: boolean) => void;
  openSettings: (tab?: string) => void;
  setChatRightView: (view: 'config' | 'integrations') => void;
}

const initialPreference = readThemePreference();

export const useUiStore = create<UiState>((set, get) => ({
  route: 'chat',
  themePreference: initialPreference,
  resolvedTheme: resolveTheme(initialPreference),
  locale: detectLocale(),
  sidebarWidth: readNumber(STORAGE.sidebarWidth, 272),
  sidebarCollapsed: readBool(STORAGE.sidebarCollapsed, false),
  inspectorWidth: readNumber(STORAGE.inspectorWidth, 320),
  inspectorOpen: readBool(STORAGE.inspectorOpen, false),
  settingsOpen: false,
  settingsTab: 'general',
  commandPaletteOpen: false,
  modelPickerOpen: false,
  chatRightView: (() => {
    try {
      return localStorage.getItem(STORAGE.chatRightView) === 'integrations' ? 'integrations' : 'config';
    } catch {
      return 'config';
    }
  })(),
  navOrder: readJsonList(STORAGE.navOrder),
  chatInConversation: false,

  /**
   * Navigate to a page.
   *
   * `settings` is an **overlay**, not a route (`PageHost` maps it to the last
   * real page so closing the sheet returns to a live page). Before this branch
   * existed, `navigate('settings')` merely set a route that rendered the chat
   * page underneath — the button appeared to do nothing. Every "open settings"
   * button in the app (dashboard, models, help) used that path.
   */
  navigate: (page) => {
    if (page === 'settings') {
      set({ settingsOpen: true });
      return;
    }
    set({ route: page });
  },

  setThemePreference: (preference) => {
    write(STORAGE.theme, preference);
    set({ themePreference: preference, resolvedTheme: resolveTheme(preference) });
    // Persist to the backend as well: the key is the cross-machine truth, the
    // localStorage copy is what paints before the fetch resolves. A failed write
    // must not undo the local switch — the user's click already happened.
    void systemApi.updateConfig({ theme: preference }).catch(() => undefined);
  },

  hydrateThemeFromConfig: (theme) => {
    if (hasStored(STORAGE.theme)) return;
    if (theme !== 'light' && theme !== 'dark' && theme !== 'system') return;
    // Not mirrored into localStorage, for the same reason as the layout widths:
    // keeping the key absent lets the backend stay authoritative until the user
    // actually chooses a theme on this machine.
    set({ themePreference: theme, resolvedTheme: resolveTheme(theme) });
  },

  /** Called by the media-query listener when the OS preference changes. */
  syncResolvedTheme: () => {
    const { themePreference } = get();
    if (themePreference !== 'system') return;
    set({ resolvedTheme: resolveTheme('system') });
  },

  setLocale: (locale) => {
    persistLocale(locale);
    set({ locale });
  },

  setSidebarWidth: (width) => {
    write(STORAGE.sidebarWidth, String(width));
    set({ sidebarWidth: width });
  },

  setSidebarCollapsed: (collapsed) => {
    write(STORAGE.sidebarCollapsed, collapsed ? '1' : '0');
    set({ sidebarCollapsed: collapsed });
  },

  /**
   * Seed layout (and nav order) from backend config, but only where this machine
   * has no stored value.
   *
   * The config keys exist so a layout survives moving to another machine; before
   * this they were written by the settings sheet and never read, so the promise was
   * empty. A local value always wins: it is what the user last dragged *here*, and
   * overwriting it on every launch would make resizing appear not to stick.
   *
   * `0` is the config's "unset" sentinel (see `config.py`), not a width.
   *
   * `navOrder` follows the same rule for the same reason, with one difference:
   * the backend's `[]` means "no saved order" and must not be seeded over a local
   * `[]`, which would be a no-op anyway — the check is `length > 0` so the empty
   * value never writes a key that would make `hasStored` true later.
   */
  hydrateLayoutFromConfig: (config: {
    sidebar?: number;
    panel?: number;
    navOrder?: string[];
  }) => {
    const patch: {
      sidebarWidth?: number;
      inspectorWidth?: number;
      navOrder?: string[];
    } = {};
    if (!hasStored(STORAGE.sidebarWidth) && (config.sidebar ?? 0) > 0) {
      patch.sidebarWidth = config.sidebar;
    }
    if (!hasStored(STORAGE.inspectorWidth) && (config.panel ?? 0) > 0) {
      patch.inspectorWidth = config.panel;
    }
    const configuredOrder = config.navOrder ?? [];
    if (!hasStored(STORAGE.navOrder) && configuredOrder.length > 0) {
      // Not mirrored into localStorage on purpose: widths are not either, and
      // keeping the key absent leaves the backend authoritative until the user
      // actually reorders on this machine (`setNavOrder` writes it). Writing here
      // would freeze the first value ever seen and stop a later machine-to-machine
      // sync from arriving.
      patch.navOrder = [...configuredOrder];
    }
    if (Object.keys(patch).length) set(patch);
  },

  /**
   * Save a new sidebar order.
   *
   * `[]` is the reset value and is written as `'[]'`, not removed: the key has to
   * stay present so hydration from the backend does not immediately re-apply an
   * order the user just cleared (`hasStored` reads presence, not emptiness).
   */
  setNavOrder: (order) => {
    const next = [...order];
    write(STORAGE.navOrder, JSON.stringify(next));
    set({ navOrder: next });
  },

  setInspectorOpen: (open) => {
    write(STORAGE.inspectorOpen, open ? '1' : '0');
    set({ inspectorOpen: open });
  },

  setSettingsOpen: (open) => set({ settingsOpen: open }),
  setCommandPaletteOpen: (open) => set({ commandPaletteOpen: open }),
  setModelPickerOpen: (open) => set({ modelPickerOpen: open }),

  openSettings: (tab) => set(tab ? { settingsOpen: true, settingsTab: tab } : { settingsOpen: true }),

  setChatRightView: (view) => {
    write(STORAGE.chatRightView, view);
    set({ chatRightView: view });
  },

  setChatInConversation: (value) => {
    // Transient by design: a reload starts on the new-chat home, and persisting a
    // "you were in a conversation" flag would make the wallpaper scope disagree
    // with what is on screen for one frame until the page restores its own state.
    set({ chatInConversation: value });
  },
}));
