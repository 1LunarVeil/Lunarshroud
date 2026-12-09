import { useRef, useState } from 'react';
import { ImagePlus, Trash2 } from 'lucide-react';
import { translate } from '@/lib/i18n';
import { Button } from '@/components/ui/Button';
import { Field, Switch } from '@/components/ui/Input';
import type { AppConfig } from '@/lib/api/types';
import { fileToBackgroundDataUrl } from '@/features/settings/persona';
import { WALLPAPER_FADE_MASK, wallpaperBackgroundSize } from '@/lib/utils';

/**
 * Wallpaper panel (2026-11-29).
 *
 * Replaces a single thumbnail plus one slider. Two problems drove the rewrite:
 *
 * 1. **One slider meant two things.** `chat_background_opacity` was "how much veil
 *    covers the picture" in the whole-window renderer and "how much scrim" in the
 *    transcript-only one, so the same stored value produced two different looks —
 *    the user's "same wallpaper, two effects". The keys are now explicit:
 *    `wallpaper_visibility` (image alpha) and `wallpaper_conversation_visibility`
 *    (how much of it survives behind a conversation).
 * 2. **A wall of numbers with no feedback.** The reference app shows a *new chat*
 *    preview and a *conversation* preview side by side, because the two states are
 *    what the user is actually choosing between. Both cards below render the real
 *    controls (composer outline, the same panel mix) at a small scale.
 *
 * Every control writes through `onChange` into the settings draft; Save commits.
 * The previews read the draft, so a slider moves the picture before it is saved.
 */

/** Closed sets, mirrored from `backend/config.WALLPAPER_*` and validated there. */
const WALLPAPER_FITS = ['cover', 'contain', 'fill', 'tile', 'center'] as const;
const WALLPAPER_POSITIONS = [
  'center',
  'top',
  'bottom',
  'left',
  'right',
  'top left',
  'top right',
  'bottom left',
  'bottom right',
] as const;
const WALLPAPER_SCOPES = ['all', 'new-chat', 'conversation'] as const;

export function WallpaperField({
  image,
  visibility,
  conversationVisibility,
  blur,
  fit,
  position,
  scope,
  fade,
  onChange,
  onError,
}: {
  image: string;
  visibility: number;
  conversationVisibility: number;
  blur: number;
  fit: string;
  position: string;
  scope: string;
  fade: boolean;
  onChange: (changes: Partial<AppConfig>) => void;
  onError: (message: string) => void;
}) {
  const input = useRef<HTMLInputElement | null>(null);
  const [busy, setBusy] = useState(false);

  const pick = async (file: File | undefined) => {
    if (!file) return;
    setBusy(true);
    try {
      const encoded = await fileToBackgroundDataUrl(file);
      if (!encoded) {
        onError(translate('settings.chatBackgroundEncodeFailed'));
        return;
      }
      onChange({ chat_background_image: encoded });
    } finally {
      setBusy(false);
      if (input.current) input.current.value = '';
    }
  };

  return (
    <div className="flex flex-col gap-4">
      <Field label={translate('settings.chatBackground')} hint={translate('settings.chatBackgroundHelp')}>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            type="button"
            variant="secondary"
            size="sm"
            loading={busy}
            onClick={() => input.current?.click()}
          >
            <ImagePlus size={13} aria-hidden="true" />
            {translate('settings.chatBackgroundUpload')}
          </Button>
          {image ? (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => onChange({ chat_background_image: '' })}
            >
              <Trash2 size={13} aria-hidden="true" />
              {translate('settings.chatBackgroundRemove')}
            </Button>
          ) : null}
          <input
            ref={input}
            type="file"
            accept="image/png,image/jpeg,image/webp"
            className="sr-only"
            onChange={(event) => void pick(event.target.files?.[0])}
          />
        </div>
      </Field>

      {/*
        **Two previews.** `aria-hidden` because they illustrate; they are not
        controls and must not enter the tab order or the accessibility tree as
        unnamed regions.
      */}
      <div
        className="grid gap-3 sm:grid-cols-2"
        aria-hidden="true"
        data-testid="wallpaper-previews"
      >
        <PreviewCard
          title={translate('settings.wallpaperPreviewNew')}
          image={image}
          visibility={visibility}
          blur={blur}
          fit={fit}
          position={position}
          fade={fade}
          scrimOpacity={0}
        />
        <PreviewCard
          title={translate('settings.wallpaperPreviewChat')}
          image={image}
          // **The same rule the real layer applies** (`App.tsx`), not a second
          // interpretation: in a conversation the picture's alpha is
          // `min(page visibility, conversation visibility)`. The previous version
          // painted an *extra* canvas scrim at `1 - conversationVisibility / 100`,
          // which is the old "veil thickness" semantic — it made the preview show
          // the picture fading in as the slider went **down**, i.e. exactly the
          // opposite of what the app does. A preview that contradicts the render
          // is worse than no preview (AGENTS §2.55: one layer, one mapping).
          visibility={Math.min(visibility, conversationVisibility)}
          blur={blur}
          fit={fit}
          position={position}
          fade={fade}
          scrimOpacity={0}
        />
      </div>

      <SliderField
        id="settings-wallpaper-visibility"
        label={translate('settings.wallpaperVisibility')}
        hint={translate('settings.wallpaperVisibilityHelp')}
        min={0}
        max={100}
        step={1}
        value={visibility}
        suffix="%"
        testId="wallpaper-visibility"
        onChange={(next) => onChange({ wallpaper_visibility: next })}
      />
      <SliderField
        id="settings-wallpaper-conversation-visibility"
        label={translate('settings.wallpaperConversationVisibility')}
        hint={translate('settings.wallpaperConversationVisibilityHelp')}
        min={0}
        max={100}
        step={1}
        value={conversationVisibility}
        suffix="%"
        testId="wallpaper-conversation-visibility"
        onChange={(next) => onChange({ wallpaper_conversation_visibility: next })}
      />
      <SliderField
        id="settings-background-blur"
        label={translate('settings.chatBackgroundBlur')}
        hint={translate('settings.chatBackgroundBlurHelp')}
        min={0}
        max={40}
        step={1}
        value={blur}
        suffix="px"
        testId="wallpaper-blur"
        onChange={(next) => onChange({ chat_background_blur: next })}
      />

      <div className="grid gap-3 sm:grid-cols-2">
        <Field label={translate('settings.wallpaperFit')} htmlFor="settings-wallpaper-fit">
          <select
            id="settings-wallpaper-fit"
            data-testid="wallpaper-fit"
            value={fit}
            onChange={(event) => onChange({ wallpaper_fit: event.target.value })}
            className="h-[var(--control-h)] w-full rounded-[var(--radius-md)] border border-[var(--border-control)] bg-[var(--surface)] px-2 text-[length:var(--text-sm)] outline-none focus:ring-2 focus:ring-[var(--focus-ring)]"
          >
            {WALLPAPER_FITS.map((value) => (
              <option key={value} value={value}>
                {translate(`settings.wallpaperFit_${value}`)}
              </option>
            ))}
          </select>
        </Field>
        <Field label={translate('settings.wallpaperPosition')} htmlFor="settings-wallpaper-position">
          <select
            id="settings-wallpaper-position"
            data-testid="wallpaper-position"
            value={position}
            onChange={(event) => onChange({ wallpaper_position: event.target.value })}
            className="h-[var(--control-h)] w-full rounded-[var(--radius-md)] border border-[var(--border-control)] bg-[var(--surface)] px-2 text-[length:var(--text-sm)] outline-none focus:ring-2 focus:ring-[var(--focus-ring)]"
          >
            {WALLPAPER_POSITIONS.map((value) => (
              <option key={value} value={value}>
                {translate(`settings.wallpaperPosition_${value.replace(/ /g, '_')}`)}
              </option>
            ))}
          </select>
        </Field>
        <Field label={translate('settings.wallpaperScope')} htmlFor="settings-wallpaper-scope">
          <select
            id="settings-wallpaper-scope"
            data-testid="wallpaper-scope"
            value={scope}
            onChange={(event) => onChange({ wallpaper_scope: event.target.value })}
            className="h-[var(--control-h)] w-full rounded-[var(--radius-md)] border border-[var(--border-control)] bg-[var(--surface)] px-2 text-[length:var(--text-sm)] outline-none focus:ring-2 focus:ring-[var(--focus-ring)]"
          >
            {WALLPAPER_SCOPES.map((value) => (
              <option key={value} value={value}>
                {translate(`settings.wallpaperScope_${value.replace(/-/g, '_')}`)}
              </option>
            ))}
          </select>
        </Field>
        <div className="flex items-center">
          <Switch
            checked={fade}
            onCheckedChange={(next) => onChange({ wallpaper_fade: next })}
            label={translate('settings.wallpaperFade')}
            description={translate('settings.wallpaperFadeHelp')}
            testId="wallpaper-fade"
          />
        </div>
      </div>
    </div>
  );
}

/**
 * Little pictures of the two chat states.
 *
 * Inline styles are allowed here for `backgroundImage`/`opacity` because these
 * values come from the *draft* and cannot live in the stylesheet; the colours are
 * still tokens. The panel mix mirrors `App.tsx`'s `50 + visibility * 0.3` so the
 * preview matches the real pane rather than approximating it.
 */
function PreviewCard({
  title,
  image,
  visibility,
  blur,
  fit,
  position,
  fade,
  scrimOpacity,
}: {
  title: string;
  image: string;
  visibility: number;
  blur: number;
  fit: string;
  position: string;
  fade: boolean;
  scrimOpacity: number;
}) {
  const panelPercent = Math.round(50 + (Math.min(100, Math.max(0, visibility)) / 100) * 30);
  return (
    <div
      className="relative h-[9.5rem] overflow-hidden rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--canvas)]"
      data-testid="wallpaper-preview-card"
    >
      {image ? (
        <span
          className="absolute inset-0"
          style={{
            backgroundImage: `url("${image}")`,
            backgroundSize: wallpaperBackgroundSize(fit),
            backgroundPosition: position,
            backgroundRepeat: fit === 'tile' ? 'repeat' : 'no-repeat',
            filter: blur > 0 ? `blur(${blur}px)` : undefined,
            opacity: Math.min(1, Math.max(0, visibility / 100)),
            maskImage: fade ? WALLPAPER_FADE_MASK : undefined,
            WebkitMaskImage: fade ? WALLPAPER_FADE_MASK : undefined,
          }}
        />
      ) : (
        <span className="absolute inset-0 grid place-items-center text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
          {translate('settings.chatBackgroundNone')}
        </span>
      )}
      {scrimOpacity > 0 ? (
        <span
          className="absolute inset-0"
          style={{
            backgroundColor: `color-mix(in srgb, var(--canvas) ${Math.round(scrimOpacity * 100)}%, transparent)`,
          }}
        />
      ) : null}
      <span className="absolute inset-x-2 top-2 text-[length:var(--text-2xs)] font-medium text-[var(--text-secondary)]">
        {title}
      </span>
      {/* Composer outline, so the preview shows the thing the picture sits behind. */}
      <span
        className="absolute inset-x-3 bottom-3 flex h-7 items-center rounded-[var(--radius-md)] border border-[var(--border)] ps-2 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]"
        style={{
          backgroundColor: `color-mix(in srgb, var(--surface) ${panelPercent}%, transparent)`,
        }}
      >
        {translate('chat.composerPlaceholder')}
      </span>
    </div>
  );
}

function SliderField({
  id,
  label,
  hint,
  min,
  max,
  step,
  value,
  suffix,
  testId,
  onChange,
}: {
  id: string;
  label: string;
  hint: string;
  min: number;
  max: number;
  step: number;
  value: number;
  suffix: string;
  testId?: string;
  onChange: (next: number) => void;
}) {
  return (
    <Field label={label} hint={hint} htmlFor={id}>
      <div className="flex items-center gap-3">
        <input
          id={id}
          data-testid={testId}
          type="range"
          min={min}
          max={max}
          step={step}
          value={value}
          onChange={(event) => onChange(Number(event.target.value))}
          className="flex-1 accent-[var(--accent)]"
        />
        <span className="w-12 text-end text-[length:var(--text-xs)] tnum text-[var(--text-secondary)]">
          {value}
          {suffix}
        </span>
      </div>
    </Field>
  );
}
