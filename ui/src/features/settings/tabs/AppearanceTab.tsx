import { Languages } from 'lucide-react';
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { LOCALE_NAMES, type Locale } from '@/lib/i18n';
import { useUiStore, type ThemePreference } from '@/lib/stores/ui';
import { useConfigForm, SaveRow } from '@/features/settings/useConfigForm';
import { Button } from '@/components/ui/Button';
import { Field, Input, Switch } from '@/components/ui/Input';
import { SectionHeader } from '@/components/ui/Feedback';
import { translate } from '@/lib/i18n';
import { systemApi } from '@/lib/api';
import { cn } from '@/lib/utils';
import type { AppConfig } from '@/lib/api/types';
import { identityFromConfig, AvatarField } from '@/features/settings/persona';
import { WallpaperField } from '@/features/settings/WallpaperField';
import { Laptop, Moon, Sun } from 'lucide-react';

/**
 * The accent presets, in the order the picker shows them.
 *
 * No colour values live here: each swatch sets `data-accent` on **itself**, so the
 * cascade in `tokens.css` gives it that preset's `--accent` for the current theme.
 * That is what keeps AGENTS §2.36 true (colours only in `tokens.css`) and it also
 * means the dots automatically show the dark-theme variant when the theme changes.
 *
 * A preset added here without a matching CSS block simply renders an unstyled dot,
 * and `test_ui_tokens.py` fails because it requires a block per preset name.
 */
const ACCENT_PRESETS = ['blue', 'violet', 'teal', 'amber', 'rose', 'green'] as const;
/**
 * Family names the backend accepts (`backend/config.FONT_FAMILIES`).
 *
 * Kept in the same order a user is likely to want them, with the bundled default
 * first. `custom` is disabled until a font has actually been imported — selecting
 * it with no face would silently fall back and look like the setting broke.
 */
const FONT_FAMILIES = [
  'inter',
  'system',
  'segoe',
  'source-han',
  'yahei',
  'serif',
  'mono',
  'jetbrains',
  'custom',
] as const;

/**
 * The appearance keys an export carries.
 *
 * Deliberately narrow. An "export my theme" that dumped the whole config would also
 * carry `llama_server_path`, the gateway key and the window geometry — a credential
 * file wearing a theme file's name. Only presentation settings travel.
 */
const APPEARANCE_KEYS = [
  'theme',
  'accent_preset',
  'font_ui',
  'font_chat',
  'font_code',
  'font_size_ui',
  'font_size_chat',
  'font_size_code',
  'font_custom_family',
  'font_custom_data',
  'chat_reasoning',
  'chat_user_name',
  'chat_assistant_name',
  'chat_user_avatar',
  'chat_assistant_avatar',
  'chat_background_image',
  'wallpaper_visibility',
  'wallpaper_conversation_visibility',
  'wallpaper_fade',
  'wallpaper_fit',
  'wallpaper_position',
  'wallpaper_scope',
  'chat_background_blur',
  'chat_send_key',
  'chat_show_stats',
  'chat_show_timestamps',
  // Part of "how the interface looks", and it travels with the rest: a user who
  // exports a theme at 120% expects the import to land at 120%. `test_the_
  // appearance_profile_exports_only_real_config_keys` proves the key is real.
  'ui_scale',
  // Density and code rendering are part of "how the interface looks" too. The
  // code defaults travel with a theme profile so an imported profile reproduces
  // the transcript, not just the chrome around it.
  'ui_density',
  'code_theme',
  'code_line_numbers',
  'code_wrap',
  'code_ligatures',
] as const;

function pickAppearance(config: Partial<AppConfig>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const key of APPEARANCE_KEYS) {
    if (key in config) out[key] = config[key as keyof AppConfig];
  }
  return out;
}

/**
 * Appearance: theme, language, chat identity and the chat background.
 *
 * Theme and language live in the UI store (localStorage) because they decide how
 * the shell paints before the backend answers; everything else is backend config.
 */
export function AppearanceTab() {
  const { draft, patch, save, saving, dirty, config } = useConfigForm();
  const preference = useUiStore((state) => state.themePreference);
  const setPreference = useUiStore((state) => state.setThemePreference);
  const locale = useUiStore((state) => state.locale);
  const setLocale = useUiStore((state) => state.setLocale);
  const [identityError, setIdentityError] = useState<string | null>(null);
  const [profileError, setProfileError] = useState<string | null>(null);

  /**
   * Bounds come from the backend that enforces them, never from literals here.
   *
   * This tab once hardcoded its own maximum while `validate_config` enforced a
   * different one, so a value in the gap got a 400 on save. The endpoint serves
   * the very constants the validator uses, which is what keeps the input and the
   * check from drifting apart again.
   *
   * There is deliberately **no numeric fallback** — not even the shipped
   * defaults. A fallback would be a fifth copy of the bound and would silently
   * disagree the day the backend changes. Instead the controls stay disabled
   * until the query resolves, which is honest about what the app knows.
   */
  const limits = useQuery({
    queryKey: ['system', 'layout-limits'],
    queryFn: systemApi.layoutLimits,
    staleTime: Infinity,
  });
  const sidebarLimits = limits.data?.sidebar;
  const panelLimits = limits.data?.panel;
  const scaleLimits = limits.data?.scale;
  const scaleValue = draft && typeof draft.ui_scale === 'number' ? draft.ui_scale : 1;
  const scalePercent = Math.round(scaleValue * 100);

  const [fontError, setFontError] = useState<string | null>(null);

  /**
   * Import a local font file.
   *
   * The bytes go into `config.json` as a data URL rather than into a path the app
   * reads at startup: a path would be machine-specific and would silently stop
   * resolving after a data-directory move or a backup restore, whereas the file
   * travelling with the config is exactly what makes a theme profile portable.
   * The 2 MiB cap mirrors `config.FONT_DATA_MAX_BYTES`; checking the *encoded*
   * size here (and reporting the cap the backend enforces) means the user sees a
   * readable refusal instead of a 400 on save.
   *
   * The family name is the file's stem — the backend stores whatever the client
   * sends, and this is the name `@font-face` will declare.
   */
  const importFont = async (file: File | undefined) => {
    if (!file) return;
    setFontError(null);
    const family = file.name.replace(/\.[^.]+$/, '').slice(0, 128).trim();
    if (!family) {
      setFontError(translate('settings.fontImportBadName'));
      return;
    }
    if (file.size > 2 * 1024 * 1024) {
      setFontError(translate('settings.fontImportTooLarge'));
      return;
    }
    try {
      const dataUrl = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result ?? ''));
        reader.onerror = () => reject(reader.error ?? new Error('read failed'));
        reader.readAsDataURL(file);
      });
      // FileReader reports the browser's MIME guess, which is often
      // `application/octet-stream` for .ttf; the backend only accepts
      // `font/(woff2|ttf|otf)`, so normalise from the extension.
      const extension = file.name.toLowerCase().endsWith('.woff2')
        ? 'woff2'
        : file.name.toLowerCase().endsWith('.otf')
          ? 'otf'
          : 'ttf';
      const rewritten = dataUrl.replace(/^data:[^;]*;/, `data:font/${extension};`);
      patch({ font_custom_family: family, font_custom_data: rewritten });
    } catch {
      setFontError(translate('settings.fontImportFailed'));
    }
  };

  /**
   * Import an appearance profile.
   *
   * It stages the values into the form draft rather than saving immediately: an
   * imported profile overwrites the identity and wallpaper the user currently has,
   * and silently committing that from a file dialog would be a write the user never
   * confirmed. They still press Save — and the Save button appears because the draft
   * is now dirty.
   */
  const importProfile = async (file: File | undefined) => {
    if (!file) return;
    setProfileError(null);
    try {
      const text = await file.text();
      const parsed: unknown = JSON.parse(text);
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        setProfileError(translate('settings.appearanceBadFile'));
        return;
      }
      const incoming = parsed as Record<string, unknown>;
      const accepted: Record<string, unknown> = {};
      for (const key of APPEARANCE_KEYS) {
        if (!(key in incoming)) continue;
        // Shape check per key happens in the backend; here only "is this a key we
        // own" and "is the type plausible" — an unknown key would make the PUT 400
        // with a message about config keys, which is not actionable for a user.
        const value = incoming[key];
        if (
          typeof value === 'string' ||
          typeof value === 'number' ||
          typeof value === 'boolean'
        ) {
          accepted[key] = value;
        }
      }
      if (!Object.keys(accepted).length) {
        setProfileError(translate('settings.appearanceNoFields'));
        return;
      }
      patch(accepted as Partial<AppConfig>);
    } catch {
      setProfileError(translate('settings.appearanceBadFile'));
    }
  };

  const themes: Array<{ id: ThemePreference; labelKey: string; icon: typeof Sun }> = [
    { id: 'system', labelKey: 'settings.themeSystem', icon: Laptop },
    { id: 'light', labelKey: 'settings.themeLight', icon: Sun },
    { id: 'dark', labelKey: 'settings.themeDark', icon: Moon },
  ];

  if (config.isPending || !draft) {
    return <SectionHeader title={translate('settings.catAppearance')} />;
  }

  const identity = identityFromConfig(draft);

  return (
    <div className="flex flex-col gap-6">
      <SectionHeader
        title={translate('settings.catAppearance')}
        description={translate('settings.appearanceSubtitle')}
      />

      <fieldset className="flex flex-col gap-2">
        <legend className="mb-1 text-[length:var(--text-xs)] font-medium text-[var(--text-secondary)]">
          {translate('settings.theme')}
        </legend>
        <div className="flex gap-2">
          {themes.map((entry) => {
            const Icon = entry.icon;
            const active = preference === entry.id;
            return (
              <button
                key={entry.id}
                type="button"
                onClick={() => setPreference(entry.id)}
                aria-pressed={active}
                className={cn(
                  'flex h-[var(--control-h-lg)] flex-1 items-center justify-center gap-1.5 rounded-[var(--radius-md)] border',
                  'text-[length:var(--text-sm)]',
                  'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--border-focus)]',
                  active
                    ? 'border-[var(--accent)] bg-[var(--accent-subtle)] font-medium text-[var(--accent-text)]'
                    : 'border-[var(--border-control)] bg-[var(--surface)] text-[var(--text-secondary)] hover:bg-[var(--hover)]',
                )}
              >
                <Icon size={15} aria-hidden="true" />
                {translate(entry.labelKey)}
              </button>
            );
          })}
        </div>
        <p className="text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
          {translate('settings.themeHelp')}
        </p>
      </fieldset>

      <fieldset className="flex flex-col gap-2">
        <legend className="mb-1 text-[length:var(--text-xs)] font-medium text-[var(--text-secondary)]">
          {translate('settings.language')}
        </legend>
        <div className="flex gap-2">
          {(['zh-CN', 'en-US'] as Locale[]).map((id) => (
            <button
              key={id}
              type="button"
              onClick={() => setLocale(id)}
              aria-pressed={locale === id}
              className={cn(
                'flex h-[var(--control-h)] flex-1 items-center justify-center gap-1.5 rounded-[var(--radius-md)] border',
                'text-[length:var(--text-sm)]',
                locale === id
                  ? 'border-[var(--accent)] bg-[var(--accent-subtle)] font-medium text-[var(--accent-text)]'
                  : 'border-[var(--border-control)] bg-[var(--surface)] text-[var(--text-secondary)] hover:bg-[var(--hover)]',
              )}
            >
              <Languages size={14} aria-hidden="true" />
              {LOCALE_NAMES[id]}
            </button>
          ))}
        </div>
      </fieldset>

      {/*
        Accent presets, not a colour picker. `--accent` is used both as a fill (text
        on top) and as text on the page surface, and those roles need different
        lightness — hence a hand-checked pair per preset per theme, recomputed by
        `test_ui_tokens.py`. A free picker could produce a value that fails AA in one
        of the two roles.

        Each swatch sets `data-accent` on itself so its dot is painted by the same
        CSS block the UI will use, with no colour literal in this file (AGENTS §2.36).
      */}
      <fieldset className="flex flex-col gap-2">
        <legend className="mb-1 text-[length:var(--text-xs)] font-medium text-[var(--text-secondary)]">
          {translate('settings.accentPreset')}
        </legend>
        <div className="flex flex-wrap gap-2">
          {ACCENT_PRESETS.map((preset) => {
            const active = (draft.accent_preset ?? 'blue') === preset;
            return (
              <button
                key={preset}
                type="button"
                aria-pressed={active}
                aria-label={translate(`settings.accent_${preset}`)}
                title={translate(`settings.accent_${preset}`)}
                onClick={() => patch({ accent_preset: preset })}
                data-testid={`accent-${preset}`}
                className={cn(
                  'grid size-8 place-items-center rounded-full border-2',
                  active
                    ? 'border-[var(--text)]'
                    : 'border-transparent hover:border-[var(--border-control)]',
                )}
              >
                <span
                  aria-hidden="true"
                  data-accent={preset}
                  className="block size-5 rounded-full bg-[var(--accent)]"
                />
              </button>
            );
          })}
        </div>
        <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
          {translate('settings.accentPresetHelp')}
        </p>
      </fieldset>

      {/*
        **Three font roles** (2026-11-29). A single body preset could only improve
        one of "labels / prose / code" and degrade the other two: UI text wants a
        tight sans, conversation prose needs CJK glyphs with air, and code needs a
        monospace face. Each row is a family select plus a px size, bounded by the
        backend's `FONT_SIZE_RANGE` (11–22) so the value can always be saved.

        The family options come from the closed set the backend validates; each has
        a block in `tokens.css`, reconciled by `test_ui_tokens.py` in both
        directions. `custom` is only offered when a font has been imported.
      */}
      <fieldset className="flex flex-col gap-3">
        <legend className="mb-1 text-[length:var(--text-xs)] font-medium text-[var(--text-secondary)]">
          {translate('settings.fontRolles')}
        </legend>
        {/*
          Three explicit rows, not a mapped list: the settings-key gate
          (`test_every_key_the_settings_sheet_writes_exists_in_the_backend`) reads
          the source, and a computed `patch({ [key]: … })` hides the key from it —
          the same shape that once shipped `model_directory` instead of
          `default_model_dir`. Written out, a typo is a red test.
        */}
        <div className="flex items-end gap-2">
          <Field label={translate('settings.fontRoleUi')} className="flex-1" htmlFor="font-ui-family">
            <select
              id="font-ui-family"
              data-testid="font-ui-family"
              value={String(draft.font_ui ?? 'inter')}
              onChange={(event) => patch({ font_ui: event.target.value as AppConfig['font_ui'] })}
              className="h-[var(--control-h)] w-full rounded-[var(--radius-md)] border border-[var(--border-control)] bg-[var(--surface)] px-2 text-[length:var(--text-sm)] outline-none focus:ring-2 focus:ring-[var(--focus-ring)]"
            >
              {FONT_FAMILIES.map((family) => (
                <option
                  key={family}
                  value={family}
                  disabled={family === 'custom' && !draft.font_custom_family}
                >
                  {translate(`settings.fontFamily_${family}`)}
                </option>
              ))}
            </select>
          </Field>
          <Field label={translate('settings.fontSize')} htmlFor="font-size-ui">
            <div className="flex items-center gap-1">
              <Input
                id="font-size-ui"
                data-testid="font-ui-size"
                type="number"
                inputSize="sm"
                className="w-20"
                min={11}
                max={22}
                value={Number(draft.font_size_ui ?? 15)}
                onChange={(event) => patch({ font_size_ui: Number(event.target.value) })}
              />
              <span className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">px</span>
            </div>
          </Field>
        </div>
        <div className="flex items-end gap-2">
          <Field label={translate('settings.fontRoleChat')} className="flex-1" htmlFor="font-chat-family">
            <select
              id="font-chat-family"
              data-testid="font-chat-family"
              value={String(draft.font_chat ?? 'inter')}
              onChange={(event) => patch({ font_chat: event.target.value as AppConfig['font_chat'] })}
              className="h-[var(--control-h)] w-full rounded-[var(--radius-md)] border border-[var(--border-control)] bg-[var(--surface)] px-2 text-[length:var(--text-sm)] outline-none focus:ring-2 focus:ring-[var(--focus-ring)]"
            >
              {FONT_FAMILIES.map((family) => (
                <option
                  key={family}
                  value={family}
                  disabled={family === 'custom' && !draft.font_custom_family}
                >
                  {translate(`settings.fontFamily_${family}`)}
                </option>
              ))}
            </select>
          </Field>
          <Field label={translate('settings.fontSize')} htmlFor="font-size-chat">
            <div className="flex items-center gap-1">
              <Input
                id="font-size-chat"
                data-testid="font-chat-size"
                type="number"
                inputSize="sm"
                className="w-20"
                min={11}
                max={22}
                value={Number(draft.font_size_chat ?? 15)}
                onChange={(event) => patch({ font_size_chat: Number(event.target.value) })}
              />
              <span className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">px</span>
            </div>
          </Field>
        </div>
        <div className="flex items-end gap-2">
          <Field label={translate('settings.fontRoleCode')} className="flex-1" htmlFor="font-code-family">
            <select
              id="font-code-family"
              data-testid="font-code-family"
              value={String(draft.font_code ?? 'jetbrains')}
              onChange={(event) => patch({ font_code: event.target.value as AppConfig['font_code'] })}
              className="h-[var(--control-h)] w-full rounded-[var(--radius-md)] border border-[var(--border-control)] bg-[var(--surface)] px-2 text-[length:var(--text-sm)] outline-none focus:ring-2 focus:ring-[var(--focus-ring)]"
            >
              {FONT_FAMILIES.map((family) => (
                <option
                  key={family}
                  value={family}
                  disabled={family === 'custom' && !draft.font_custom_family}
                >
                  {translate(`settings.fontFamily_${family}`)}
                </option>
              ))}
            </select>
          </Field>
          <Field label={translate('settings.fontSize')} htmlFor="font-size-code">
            <div className="flex items-center gap-1">
              <Input
                id="font-size-code"
                data-testid="font-code-size"
                type="number"
                inputSize="sm"
                className="w-20"
                min={11}
                max={22}
                value={Number(draft.font_size_code ?? 13)}
                onChange={(event) => patch({ font_size_code: Number(event.target.value) })}
              />
              <span className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">px</span>
            </div>
          </Field>
        </div>
        <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
          {translate('settings.fontRollesHelp')}
        </p>
      </fieldset>

      {/*
        Local font import. The file becomes a `data:font/…` URL in config.json,
        bounded by the backend at 2 MiB decoded — it travels with every backup and
        data-directory move, so it cannot be an unbounded attachment. Nothing is
        fetched at runtime (offline contract), and CSP already allows `font-src data:`.
      */}
      <fieldset className="flex flex-col gap-2">
        <legend className="mb-1 text-[length:var(--text-xs)] font-medium text-[var(--text-secondary)]">
          {translate('settings.fontImportTitle')}
        </legend>
        <div className="flex flex-wrap items-center gap-2">
          <span className="min-w-0 flex-1 truncate text-[length:var(--text-xs)] text-[var(--text-secondary)]">
            {draft.font_custom_family
              ? translate('settings.fontImported', { name: draft.font_custom_family })
              : translate('settings.fontNotImported')}
          </span>
          <label className="flex h-[var(--control-h-sm)] cursor-pointer items-center rounded-[var(--radius-sm)] border border-[var(--border-control)] px-3 text-[length:var(--text-xs)] text-[var(--text-secondary)] hover:bg-[var(--hover)]">
            {translate('settings.fontImport')}
            <input
              type="file"
              accept=".woff2,.ttf,.otf,font/woff2,font/ttf,font/otf"
              aria-label={translate('settings.fontImport')}
              className="sr-only"
              onChange={(event) => void importFont(event.target.files?.[0])}
            />
          </label>
          {draft.font_custom_family ? (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => patch({ font_custom_family: '', font_custom_data: '' })}
            >
              {translate('settings.fontRemove')}
            </Button>
          ) : null}
        </div>
        {fontError ? (
          <p role="alert" className="text-[length:var(--text-2xs)] text-[var(--danger)]">
            {fontError}
          </p>
        ) : null}
      </fieldset>

      {/*
        Separate from the OS high-contrast theme (`forced-colors`), which the app
        already honours: this raises the text ramp and borders for users who want it
        without switching the whole system, or who cannot switch it.
      */}
      <Switch
        checked={Boolean(draft.high_contrast)}
        onCheckedChange={(next) => patch({ high_contrast: next })}
        label={translate('settings.highContrast')}
        description={translate('settings.highContrastHelp')}
      />

      {/*
        Global scale. It writes one number that `app.css` puts on `html {
        font-size }`; because the token layer is rem, that single value moves
        type, control heights, radii and spacing together.

        A slider rather than a number field: the range is 0.8–1.4 in 5% steps, so
        a slider is the only control that cannot produce an off-grid value. It
        follows the sheet's draft-until-save convention — the percentage label
        updates as you drag, and the window itself resizes when Save commits.

        The bounds and the step come from the endpoint because `validate_config`
        rejects anything outside them or off the 5% grid, so a step invented here
        could produce an unsaveable value.
      */}
      <fieldset className="flex flex-col gap-2">
        <legend className="mb-1 text-[length:var(--text-xs)] font-medium text-[var(--text-secondary)]">
          {translate('settings.uiScale')}
        </legend>
        <div className="flex items-center gap-3">
          {scaleLimits ? (
            <>
              <input
                id="settings-ui-scale"
                type="range"
                data-testid="ui-scale-slider"
                min={scaleLimits.min}
                max={scaleLimits.max}
                step={scaleLimits.step}
                value={scaleValue}
                onChange={(event) => patch({ ui_scale: Number(event.target.value) })}
                aria-label={translate('settings.uiScale')}
                className="h-[var(--control-h-compact)] flex-1 accent-[var(--accent)]"
              />
              <output
                htmlFor="settings-ui-scale"
                className="w-12 shrink-0 text-end text-[length:var(--text-sm)] tabular-nums text-[var(--text-secondary)]"
              >
                {scalePercent}%
              </output>
              <button
                type="button"
                data-testid="ui-scale-reset"
                onClick={() => patch({ ui_scale: 1 })}
                disabled={scaleValue === 1}
                className={cn(
                  'h-[var(--control-h-sm)] shrink-0 rounded-[var(--radius-sm)] border border-[var(--border-control)] px-2.5',
                  'text-[length:var(--text-xs)] text-[var(--text-secondary)] hover:bg-[var(--hover)]',
                  'disabled:text-[var(--text-tertiary)] disabled:hover:bg-transparent',
                )}
              >
                {translate('settings.uiScaleReset')}
              </button>
            </>
          ) : (
            /*
              No limits yet means no slider. Rendering one with guessed bounds is
              exactly how the input and the validator drifted apart before, and the
              range is a config value the backend can change.
            */
            <span className="text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
              {translate('settings.loading')}
            </span>
          )}
        </div>
        <p className="text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
          {translate('settings.uiScaleHelp')}
        </p>
      </fieldset>

      {/*
        Density and code rendering. `ui_density` is a second, narrower axis than
        `ui_scale`: scale changes the size of everything, density only tightens the
        spacing/control tokens (`tokens.css`), so type size stays where the user
        put it. Code options are seeded into every block by `App`; the per-block
        wrap button still overrides them for that one block.
      */}
      <fieldset className="flex flex-col gap-3">
        <legend className="mb-1 text-[length:var(--text-xs)] font-medium text-[var(--text-secondary)]">
          {translate('settings.density')}
        </legend>
        <Field
          label={translate('settings.densityMode')}
          hint={translate('settings.densityHelp')}
          htmlFor="settings-ui-density"
        >
          <select
            id="settings-ui-density"
            data-testid="ui-density"
            value={String(draft.ui_density ?? 'comfortable')}
            onChange={(event) => patch({ ui_density: event.target.value as AppConfig['ui_density'] })}
            className="h-[var(--control-h)] w-full rounded-[var(--radius-md)] border border-[var(--border-control)] bg-[var(--surface)] px-2 text-[length:var(--text-sm)] outline-none focus:ring-2 focus:ring-[var(--focus-ring)]"
          >
            <option value="comfortable">{translate('settings.densityComfortable')}</option>
            <option value="compact">{translate('settings.densityCompact')}</option>
          </select>
        </Field>

        <Field
          label={translate('settings.codeTheme')}
          hint={translate('settings.codeThemeHelp')}
          htmlFor="settings-code-theme"
        >
          <select
            id="settings-code-theme"
            data-testid="code-theme"
            value={String(draft.code_theme ?? 'auto')}
            onChange={(event) => patch({ code_theme: event.target.value as AppConfig['code_theme'] })}
            className="h-[var(--control-h)] w-full rounded-[var(--radius-md)] border border-[var(--border-control)] bg-[var(--surface)] px-2 text-[length:var(--text-sm)] outline-none focus:ring-2 focus:ring-[var(--focus-ring)]"
          >
            <option value="auto">{translate('settings.codeThemeAuto')}</option>
            <option value="light">{translate('settings.codeThemeLight')}</option>
            <option value="dark">{translate('settings.codeThemeDark')}</option>
          </select>
        </Field>

        <Switch
          checked={draft.code_line_numbers === true}
          onCheckedChange={(next) => patch({ code_line_numbers: next })}
          label={translate('settings.codeLineNumbers')}
          description={translate('settings.codeLineNumbersHelp')}
        />
        <Switch
          checked={draft.code_wrap === true}
          onCheckedChange={(next) => patch({ code_wrap: next })}
          label={translate('settings.codeWrap')}
          description={translate('settings.codeWrapHelp')}
        />
        <Switch
          checked={draft.code_ligatures !== false}
          onCheckedChange={(next) => patch({ code_ligatures: next })}
          label={translate('settings.codeLigatures')}
          description={translate('settings.codeLigaturesHelp')}
        />
      </fieldset>

      <section className="flex flex-col gap-4 border-t border-[var(--border)] pt-5">
        <SectionHeader title={translate('settings.identityTitle')} />
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label={translate('settings.chatUserName')} hint={translate('settings.chatUserNameHelp')} htmlFor="settings-user-name">
            <Input
              id="settings-user-name"
              maxLength={32}
              value={identity.userName}
              placeholder={translate('settings.chatUserNamePlaceholder')}
              onChange={(event) => patch({ chat_user_name: event.target.value })}
            />
          </Field>
          <Field
            label={translate('settings.chatAssistantName')}
            hint={translate('settings.chatAssistantNameHelp')}
            htmlFor="settings-assistant-name"
          >
            <Input
              id="settings-assistant-name"
              maxLength={32}
              value={identity.assistantName}
              placeholder={translate('settings.chatAssistantNamePlaceholder')}
              onChange={(event) => patch({ chat_assistant_name: event.target.value })}
            />
          </Field>
          <AvatarField
            label={translate('settings.chatUserAvatar')}
            value={identity.userAvatar}
            onChange={(next) => patch({ chat_user_avatar: next })}
            onError={setIdentityError}
          />
          <AvatarField
            label={translate('settings.chatAssistantAvatar')}
            value={identity.assistantAvatar}
            onChange={(next) => patch({ chat_assistant_avatar: next })}
            onError={setIdentityError}
          />
        </div>
        {identityError ? (
          <p role="alert" className="text-[length:var(--text-xs)] text-[var(--danger)]">
            {identityError}
          </p>
        ) : null}
      </section>

      <section className="flex flex-col gap-4 border-t border-[var(--border)] pt-5">
        <SectionHeader title={translate('settings.wallpaperTitle')} />
        <WallpaperField
          image={draft.chat_background_image}
          visibility={Number(draft.wallpaper_visibility ?? 70)}
          conversationVisibility={Number(draft.wallpaper_conversation_visibility ?? 70)}
          blur={Number(draft.chat_background_blur ?? 0)}
          fit={String(draft.wallpaper_fit ?? 'cover')}
          position={String(draft.wallpaper_position ?? 'center')}
          scope={String(draft.wallpaper_scope ?? 'all')}
          fade={draft.wallpaper_fade !== false}
          onChange={(changes) => patch(changes)}
          onError={setIdentityError}
        />
      </section>

      <section className="flex flex-col gap-4 border-t border-[var(--border)] pt-5">
        <Switch
          checked={draft.chat_reasoning !== 'collapse'}
          onCheckedChange={(next) =>
            patch({ chat_reasoning: next ? 'auto' : 'collapse' })
          }
          label={translate('settings.chatReasoning')}
          description={translate('settings.chatReasoningHelp')}
        />
        <Field
          label={translate('settings.chatSidebarWidth')}
          /*
            The range is appended from the endpoint rather than written into the
            dictionary: the hint and the input's `max` then come from the same
            object, so they cannot disagree — the drift this whole migration was
            about. `min` stays 0 because 0 is the config's "follow the default"
            sentinel, not a width.
          */
          hint={
            sidebarLimits
              ? `${translate('settings.chatSidebarWidthHelp')} (${sidebarLimits.min}–${sidebarLimits.max})`
              : translate('settings.chatSidebarWidthHelp')
          }
          htmlFor="settings-sidebar-width"
        >
          <Input
            id="settings-sidebar-width"
            type="number"
            min={0}
            max={sidebarLimits?.max}
            value={draft.chat_sidebar_width}
            onChange={(event) => patch({ chat_sidebar_width: Number(event.target.value) })}
          />
        </Field>
        <Field
          label={translate('settings.chatPanelWidth')}
          hint={
            panelLimits
              ? `${translate('settings.chatPanelWidthHelp')} (${panelLimits.min}–${panelLimits.max})`
              : translate('settings.chatPanelWidthHelp')
          }
          htmlFor="settings-panel-width"
        >
          <Input
            id="settings-panel-width"
            type="number"
            min={0}
            max={panelLimits?.max}
            value={draft.chat_panel_width}
            onChange={(event) => patch({ chat_panel_width: Number(event.target.value) })}
          />
        </Field>
      </section>

      <section className="flex flex-col gap-3 border-t border-[var(--border)] pt-5">
        <SectionHeader title={translate('settings.appearanceProfile')} />
        <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
          {translate('settings.appearanceProfileHelp')}
        </p>
        <div className="flex gap-2">
          <button
            type="button"
            data-testid="appearance-export"
            onClick={() => {
              // Only the appearance keys, not the whole config: a profile that carried
              // `llama_server_path` or the gateway key would be a credential export
              // masquerading as a theme file.
              const profile = pickAppearance(draft);
              const blob = new Blob([JSON.stringify(profile, null, 2)], {
                type: 'application/json',
              });
              const url = URL.createObjectURL(blob);
              const anchor = document.createElement('a');
              anchor.href = url;
              anchor.download = `lunarshroud-appearance-${Date.now()}.json`;
              anchor.click();
              setTimeout(() => URL.revokeObjectURL(url), 1000);
            }}
            className="h-[var(--control-h-sm)] rounded-[var(--radius-sm)] border border-[var(--border-control)] px-3 text-[length:var(--text-xs)] text-[var(--text-secondary)] hover:bg-[var(--hover)]"
          >
            {translate('settings.appearanceExport')}
          </button>
          <label className="flex h-[var(--control-h-sm)] cursor-pointer items-center rounded-[var(--radius-sm)] border border-[var(--border-control)] px-3 text-[length:var(--text-xs)] text-[var(--text-secondary)] hover:bg-[var(--hover)]">
            {translate('settings.appearanceImport')}
            <input
              type="file"
              accept="application/json,.json"
              aria-label={translate('settings.appearanceImport')}
              className="sr-only"
              onChange={(event) => void importProfile(event.target.files?.[0])}
            />
          </label>
        </div>
        {profileError ? (
          <p className="text-[length:var(--text-2xs)] text-[var(--danger)]">{profileError}</p>
        ) : null}
      </section>

      <SaveRow onSave={() => void save()} saving={saving} dirty={dirty} />
    </div>
  );
}
