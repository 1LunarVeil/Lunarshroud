import { useEffect } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useUiStore, resolveTheme } from '@/lib/stores/ui';
import { useInstanceFeed } from '@/lib/stores/instances';
import { systemApi } from '@/lib/api';
import { translate } from '@/lib/i18n';
import { AppShell } from '@/app/AppShell';

/**
 * App root: owns the global effects that must exist exactly once.
 *
 * - applies the resolved theme to `<html>` (so `tokens.css`'s `:root.theme-dark`
 *   block matches) and keeps it in sync with the OS when the preference is
 *   `system`
 * - keeps `<html lang>` in step with the locale, which is what screen readers use
 *   to pick a pronunciation for CJK text
 * - starts the instance feed (WebSocket + polling fallback)
 */
export function App() {
  const resolvedTheme = useUiStore((state) => state.resolvedTheme);
  const themePreference = useUiStore((state) => state.themePreference);
  const syncResolvedTheme = useUiStore((state) => state.syncResolvedTheme);
  const locale = useUiStore((state) => state.locale);
  const config = useQuery({ queryKey: ['system', 'config'], queryFn: systemApi.getConfig });
  // Subscribed (not `getState()`) so opening a conversation re-runs the wallpaper
  // effect: `wallpaper_scope` depends on which chat state is on screen.
  const chatInConversation = useUiStore((state) => state.chatInConversation);
  // `wallpaper_scope` distinguishes the chat page from every other page, so the
  // route has to be a dependency of the wallpaper effect too.
  const route = useUiStore((state) => state.route);

  useInstanceFeed();

  // Apply the theme. `theme-boot.js` did this before first paint; this keeps it
  // correct after the user changes the preference or the OS changes.
  useEffect(() => {
    const root = document.documentElement;
    root.classList.toggle('theme-dark', resolvedTheme === 'dark');
    root.style.colorScheme = resolvedTheme;
  }, [resolvedTheme]);

  /**
   * Apply the accent preset.
   *
   * A `data-accent` attribute rather than an inline custom property: the presets in
   * `tokens.css` are per-theme (a value that reads on white is wrong on black), and
   * an inline `--accent` would have to be recomputed on every theme change in JS.
   * With the attribute, the CSS cascade picks the right pair for the current theme.
   *
   * The value is validated on the backend (closed set) and again here by omission:
   * an unknown preset simply matches no rule, which leaves the defaults in place —
   * a bad stored value degrades to the shipped accent instead of to an unstyled
   * window.
   */
  useEffect(() => {
    const preset = config.data?.accent_preset;
    if (preset) document.documentElement.dataset.accent = preset;
  }, [config.data?.accent_preset]);

  // Seed layout widths (and the sidebar order) from backend config where this
  // machine has no stored value. The keys exist for "move to another machine and
  // keep your layout"; they were never read before, so that promise was empty.
  const hydrateLayout = useUiStore((state) => state.hydrateLayoutFromConfig);
  useEffect(() => {
    if (!config.data) return;
    hydrateLayout({
      sidebar: config.data.chat_sidebar_width,
      panel: config.data.chat_panel_width,
      navOrder: config.data.nav_order,
    });
    /*
      Mark the shell as "layout applied".

      The shell mounts before `GET /api/system/config` resolves, so for a short window
      the configured sidebar order / width / accent are **not** on screen yet. That
      window is ~10 ms locally and much wider on a slow CI runner, where a browser
      test reading the sidebar right after mount saw the default order and failed
      (2026-11-30: `['chat','serving','models','observability']` instead of the stored
      `['chat','serving','observability','models']`).

      Set on `<html>` so `tests/browser/helpers.ts::boot()` can wait for it with a
      selector instead of a timeout. It is inert for the product: no style reads it,
      it is not shown anywhere, and it is the honest signal for "the layout the user
      configured is now what they are looking at".
    */
    document.documentElement.dataset.hydrated = 'true';
  }, [config.data, hydrateLayout]);

  /**
   * The three font roles, plus the optional imported face.
   *
   * Attributes (not inline custom properties) because `tokens.css` owns the
   * stacks: `data-font-ui="segoe"` lets the cascade pick a stack with CJK
   * fallbacks, while an inline `--font-ui: Segoe UI` would drop them and make
   * Chinese text fall back to whatever the browser guesses. Sizes *are* written
   * inline — they are a single px number with no cascade interaction.
   *
   * `font_custom_*` emits one `@font-face` inside a dedicated <style> element.
   * The CSP already allows `font-src data:`, and the bytes live in config.json
   * (bounded by FONT_DATA_MAX_BYTES), so this stays inside the offline contract:
   * nothing is fetched.
   */
  useEffect(() => {
    const root = document.documentElement;
    const roles: Array<['ui' | 'chat' | 'code', unknown]> = [
      ['ui', config.data?.font_ui],
      ['chat', config.data?.font_chat],
      ['code', config.data?.font_code],
    ];
    for (const [role, value] of roles) {
      if (typeof value !== 'string' || !value) continue;
      const attribute = role === 'ui' ? 'fontUi' : role === 'chat' ? 'fontChat' : 'fontCode';
      root.dataset[attribute] = value;
    }
    const sizes: Array<['ui' | 'chat' | 'code', unknown]> = [
      ['ui', config.data?.font_size_ui],
      ['chat', config.data?.font_size_chat],
      ['code', config.data?.font_size_code],
    ];
    /*
      Sizes are stored as px (a typographic choice: 14px Inter ≠ 14px Segoe) but
      applied as a **ratio** to the rem step, so the UI-scale setting still moves
      text and geometry together. Writing the px value into a token that feeds
      `font-size` would pin the text at 100% while every box grew — measured
      `bodyFontPx` ratio 1.0 at a 1.25 UI scale.
    */
    const FONT_BASE_PX = 14; // what `--text-base` (0.875rem) is at a 16px root
    for (const [role, value] of sizes) {
      if (typeof value === 'number' && Number.isFinite(value) && value > 0) {
        root.style.setProperty(`--font-scale-${role}`, String(value / FONT_BASE_PX));
      }
    }

    // The imported face: family name + data URL. One <style> element, replaced on
    // every change rather than appended, so removing the font actually removes it.
    const family = String(config.data?.font_custom_family ?? '').trim();
    const data = String(config.data?.font_custom_data ?? '').trim();
    let styleElement = document.getElementById('lunarshroud-custom-font') as HTMLStyleElement | null;
    if (!family || !data) {
      styleElement?.remove();
      root.style.removeProperty('--font-custom');
      return;
    }
    if (!styleElement) {
      styleElement = document.createElement('style');
      styleElement.id = 'lunarshroud-custom-font';
      document.head.appendChild(styleElement);
    }
    // The family name comes from the user; quoting it and stripping the two
    // characters that could break out of the CSS string is the whole sanitisation
    // a font-family declaration needs (this is not HTML).
    const safeFamily = family.replace(/["\\]/g, '');
    styleElement.textContent =
      `@font-face { font-family: "${safeFamily}"; src: url("${data}"); font-display: swap; }`;
    root.style.setProperty('--font-custom', `"${safeFamily}"`);
  }, [
    config.data?.font_ui,
    config.data?.font_chat,
    config.data?.font_code,
    config.data?.font_size_ui,
    config.data?.font_size_chat,
    config.data?.font_size_code,
    config.data?.font_custom_family,
    config.data?.font_custom_data,
  ]);

  // Opt-in high contrast. An attribute rather than inline property overrides, so the
  // theme-specific block in tokens.css picks the right ramp for light vs dark.
  useEffect(() => {
    const root = document.documentElement;
    if (config.data?.high_contrast === true) root.dataset.contrast = 'high';
    else delete root.dataset.contrast;
  }, [config.data?.high_contrast]);

  /**
   * Global UI scale.
   *
   * A custom property on `<html>`, not an inline `font-size`: `app.css` needs to
   * compose it with the OS/browser default (`calc(100% * var(--ui-scale, 1))`),
   * and writing a resolved pixel value here would discard that composition — the
   * user's Windows scaling would be replaced instead of multiplied.
   *
   * `theme-boot.js` already applied the stored value before first paint, so this
   * only has to reconcile it with what the backend now says; removing the property
   * when config has no usable value is what lets the CSS fallback of `1` apply.
   */
  useEffect(() => {
    const scale = config.data?.ui_scale;
    if (typeof scale === 'number' && Number.isFinite(scale)) {
      document.documentElement.style.setProperty('--ui-scale', String(scale));
      // Mirror for `theme-boot.js`: that file cannot wait for this query, and
      // without a stored copy every launch would paint one frame at 100% before
      // the config arrives — the exact jump the prepaint script exists to avoid.
      try {
        localStorage.setItem('lunarshroud_ui_scale', String(scale));
      } catch {
        // A read-only profile must not break applying the scale itself.
      }
    } else {
      document.documentElement.style.removeProperty('--ui-scale');
    }
  }, [config.data?.ui_scale]);

  /**
   * Wallpaper.
   *
   * **One image layer, one optional fade, no stacked theme coats** (2026-11-29).
   *
   * The previous renderer computed the image's opacity as `1 - opacity`, then put
   * an unconditional 46/16/46 canvas gradient on top, then made the panels 58%
   * opaque and the chat well 44%, then the transcript added its own 35% scrim. The
   * picture was attenuated by four overlapping theme-coloured layers, which is why
   * the same file looked washed-out and grey next to Unsloth Studio — and why the
   * one slider meant "how much veil covers it" in one mode and "how much scrim"
   * in the other.
   *
   * The model now: `wallpaper_visibility` *is* the image opacity; `wallpaper_fade`
   * turns the picture's top/bottom into a mask (not a grey overlay); the panels are
   * derived from the same visibility, so there is exactly one number to reason
   * about. `wallpaper_scope` decides which pages show it at all.
   *
   * Custom properties, not a React node: the picture must sit behind every pane
   * without any of them knowing it exists.
   */
  useEffect(() => {
    const bodyStyle = document.body.style;
    const rootStyle = document.documentElement.style;
    const image = String(config.data?.chat_background_image ?? '');
    const visibility = Number(config.data?.wallpaper_visibility ?? 70);

    /*
      **`wallpaper_scope` is enforced here, where the picture is painted.**

      It was previously read only inside `ChatPage`, where it could do nothing but
      fade the transcript's own scrim — the fixed layer behind every pane ignored
      it, so all three values looked identical. The layer is `body::before`, so the
      decision belongs in this effect.

      The three values are now **literal and mutually exclusive**, which is what a
      user reading the labels expects:

      - `all` — every page, every state.
      - `new-chat` — only the chat page with no conversation open.
      - `conversation` — only the chat page with a conversation open.

      An earlier version treated `conversation` as "the chat state" and let every
      *other* page show the picture unconditionally, so choosing "仅对话" still
      painted it behind Settings and Models. That is not a scope; it is a filter on
      one page. `route` and `chatInConversation` are both subscribed, because the
      route alone cannot distinguish the new-chat home from an open conversation.
    */
    const scope = String(config.data?.wallpaper_scope ?? 'all');
    const onChat = route === 'chat';
    const inConversation = chatInConversation;
    const scopeShowsPicture =
      scope === 'all' ||
      (onChat && scope === 'new-chat' && !inConversation) ||
      (onChat && scope === 'conversation' && inConversation);

    if (!image || !Number.isFinite(visibility) || visibility <= 0 || !scopeShowsPicture) {
      bodyStyle.removeProperty('--wallpaper-image');
      bodyStyle.removeProperty('--wallpaper-opacity');
      bodyStyle.removeProperty('--wallpaper-blur');
      bodyStyle.removeProperty('--wallpaper-background');
      bodyStyle.removeProperty('--wallpaper-fit');
      bodyStyle.removeProperty('--wallpaper-position');
      bodyStyle.removeProperty('--wallpaper-repeat');
      bodyStyle.removeProperty('--wallpaper-mask');
      rootStyle.removeProperty('--panel');
      rootStyle.removeProperty('--chat-well');
      rootStyle.removeProperty('--shell-ground');
      return;
    }

    const blur = Number(config.data?.chat_background_blur ?? 0);
    const fit = String(config.data?.wallpaper_fit ?? 'cover');
    /*
      **"对话中的可见度" is a second alpha on the one picture, not a veil.**

      The old implementation expressed it as `1 - value` on a `--canvas` scrim inside
      the transcript. At the shipped default (`0`) that scrim was **fully opaque**, so
      the wallpaper was painted and then covered — and it only appeared to work while
      the parameter dialog had unmounted the page. The user reported exactly that:
      "不透明浮层… 仅有在参数选择的时候会漏出原貌".

      It is the same picture in both places now, so the conversation alpha is simply
      applied where the picture is painted. `0` means "no wallpaper once a
      conversation is open" (the picture is not painted at all), `100` means "as
      visible as on the home screen".
    */
    const conversationVisibility = Number(
      config.data?.wallpaper_conversation_visibility ?? 0,
    );
    const inConversationNow = route === 'chat' && chatInConversation;
    const effective = inConversationNow
      ? Math.min(visibility, Number.isFinite(conversationVisibility) ? conversationVisibility : 0)
      : visibility;
    bodyStyle.setProperty('--wallpaper-image', `url("${image}")`);
    bodyStyle.setProperty('--wallpaper-opacity', String(Math.min(1, Math.max(0, effective / 100))));
    bodyStyle.setProperty('--wallpaper-blur', `${Number.isFinite(blur) ? blur : 0}px`);
    bodyStyle.setProperty('--wallpaper-fit', wallpaperSize(fit));
    bodyStyle.setProperty('--wallpaper-position', String(config.data?.wallpaper_position ?? 'center'));
    bodyStyle.setProperty('--wallpaper-repeat', fit === 'tile' ? 'repeat' : 'no-repeat');
    // `fade` is a **mask**, so the picture dissolves into the ground rather than
    // being covered by a gradient: a grey veil on top desaturates the whole image,
    // which is half of the "flat film" look.
    bodyStyle.setProperty(
      '--wallpaper-mask',
      config.data?.wallpaper_fade === false
        ? 'none'
        : 'linear-gradient(to bottom, transparent 0%, black 16%, black 84%, transparent 100%)',
    );
    // Let the fixed layer show through the body ground and the shell.
    bodyStyle.setProperty('--wallpaper-background', 'transparent');
    rootStyle.setProperty('--shell-ground', 'transparent');

    /*
      **Only the chrome is veiled; the chat surface itself is cleared.**

      Mixing `--chat-well` produced the "opaque overlay" the user reported: the chat
      pane painted a ~half-opaque canvas over the picture, so the wallpaper was only
      visible in the ring around it. The chat area must show the picture; what keeps
      text readable there is the transcript's own scrim (`ChatThread`), driven by
      `wallpaper_conversation_visibility` — one surface, one number.

      `--panel` (sidebar, toolbar, inspector) keeps a proportional veil so labels stay
      readable, and `--surface` stays fully opaque: message bubbles and the composer
      are where reading happens over a busy photo.
    */
    rootStyle.setProperty('--chat-well', 'transparent');
    const computed = getComputedStyle(document.documentElement);
    const panelBase = computed.getPropertyValue('--panel').trim();
    if (panelBase) {
      const percent = Math.round(50 + (visibility / 100) * 30);
      rootStyle.setProperty(
        '--panel',
        `color-mix(in srgb, ${panelBase} ${percent}%, transparent)`,
      );
    }
  }, [
    config.data?.chat_background_image,
    config.data?.wallpaper_visibility,
    config.data?.wallpaper_conversation_visibility,
    config.data?.chat_background_blur,
    config.data?.wallpaper_fit,
    config.data?.wallpaper_position,
    config.data?.wallpaper_fade,
    config.data?.wallpaper_scope,
    // The scope depends on which page and which chat state are on screen.
    chatInConversation,
    route,
    // The mix derives from the theme's token values, so a switch must recompute it
    // or the panes keep the previous theme's translucent colour.
    resolvedTheme,
  ]);

  // Follow the OS preference while the user is on "system".
  useEffect(() => {
    if (themePreference !== 'system') return;
    let media: MediaQueryList;
    try {
      media = window.matchMedia('(prefers-color-scheme: dark)');
    } catch {
      return;
    }
    const onChange = () => syncResolvedTheme();
    media.addEventListener('change', onChange);
    // Re-resolve on subscribe: the preference may have changed while a listener
    // from a previous mount was still installed.
    syncResolvedTheme();
    return () => media.removeEventListener('change', onChange);
  }, [themePreference, syncResolvedTheme]);

  useEffect(() => {
    document.documentElement.lang = locale;
  }, [locale]);

  /**
   * Storage health, polled once per mount.
   *
   * `backend/api/lifecycle.py` documents this endpoint as the thing that lets the UI
   * show a persistent warning at startup, and `system.py` says the same — but no
   * consumer was ever built, so "every save fails with a 500" was still invisible
   * until the user lost a conversation. The Developer tab was the only reader.
   */
  const storage = useQuery({
    queryKey: ['system', 'storage', 'banner'],
    queryFn: systemApi.storage,
    retry: false,
    staleTime: 60_000,
  });
  const storageBroken = storage.data?.writable === false;
  const storageReasons = (storage.data?.reasons ?? []).join('; ');

  return (
    <>
      {storageBroken ? (
        <div
          role="alert"
          data-testid="storage-warning"
          className="flex items-center gap-2 border-b border-[var(--danger)]/40 bg-[var(--danger-subtle)] px-3 py-1.5 text-[length:var(--text-xs)] text-[var(--danger)]"
        >
          {translate('settings.storageWarning', { reasons: storageReasons || '—' })}
        </div>
      ) : null}
      <AppShell />
    </>
  );
}

/**
 * `wallpaper_fit` → the CSS `background-size` value.
 *
 * `fill` and `center` are not `background-size` keywords: "fill" is `100% 100%`
 * and "center" means "keep the natural size, don't repeat" (`auto` + no-repeat,
 * positioned by `wallpaper_position`). Mapping them here keeps the stored value
 * readable instead of storing CSS syntax in the config file.
 */
function wallpaperSize(fit: string): string {
  switch (fit) {
    case 'contain':
      return 'contain';
    case 'fill':
      return '100% 100%';
    case 'tile':
    case 'center':
      return 'auto';
    default:
      return 'cover';
  }
}

export { resolveTheme };
