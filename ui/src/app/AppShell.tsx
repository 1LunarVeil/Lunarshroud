import { useEffect, useRef } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { PanelLeftOpen, Settings } from 'lucide-react';
import { toast } from 'sonner';
import { systemApi } from '@/lib/api';
import { useUiStore } from '@/lib/stores/ui';
import { useInstanceStore } from '@/lib/stores/instances';
import { useHandoffStore } from '@/lib/stores/handoff';
import { localizeBackendError, translate } from '@/lib/i18n';
import { cn } from '@/lib/utils';
import { useShortcutBindings, formatBinding } from '@/lib/shortcuts';
import { Sidebar } from '@/app/Sidebar';
import { Toolbar } from '@/app/Toolbar';
import { StatusBar } from '@/app/StatusBar';
import { CommandPalette } from '@/app/CommandPalette';
import { PageHost } from '@/app/PageHost';
import { SettingsSheet } from '@/features/settings/SettingsSheet';
import { ModelPickerDialog } from '@/features/models/ModelPickerDialog';

/**
 * The window shell.
 *
 * ```
 * ┌─────────────────────────────────────────────┐
 * │ toolbar (brand · page title · model capsule)│
 * ├──────────┬──────────────────────────────────┤
 * │ sidebar  │ ╭ page (rounded, inset) ────────╮ │
 * │          │ │ own scroll                    │ │
 * │          │ ╰───────────────────────────────╯ │
 * ├──────────┴──────────────────────────────────┤
 * │ status bar                                  │
 * └─────────────────────────────────────────────┘
 * ```
 *
 * The main pane is a **rounded inset card** on a canvas ground, which is the
 * macOS window language the rest of the tokens already follow (the brand moved to
 * the toolbar for the same reason: a sidebar header competing with the window's
 * top band reads as two title bars).
 *
 * The sidebar is collapsible to a narrow rail; the way back is the toggle that
 * replaces it — a 1.0 lesson: hiding a column behind a third control in the far
 * corner means nobody finds it again. The collapse control now also exists in the
 * expanded sidebar (bottom row, next to settings) and on Ctrl/Cmd+B, which the
 * Shortcuts tab had been advertising with no handler.
 */

/**
 * The scale the browser has actually applied, read at call time.
 *
 * Read from the computed custom property rather than from a store field: the
 * property is what `app.css` turns into the root font size, and reading it can
 * never disagree with what is on screen (a React re-render may not have landed
 * yet when a pointermove arrives).
 */
function currentScale(): number {
  const raw = getComputedStyle(document.documentElement).getPropertyValue('--ui-scale');
  const value = Number.parseFloat(raw);
  return Number.isFinite(value) && value > 0 ? value : 1;
}

export function AppShell() {
  const collapsed = useUiStore((state) => state.sidebarCollapsed);
  const setCollapsed = useUiStore((state) => state.setSidebarCollapsed);
  const storeWidth = useUiStore((state) => state.sidebarWidth);
  const setWidth = useUiStore((state) => state.setSidebarWidth);
  const setSettingsOpen = useUiStore((state) => state.setSettingsOpen);
  /**
   * The remappable global chords, read from the backend catalogue.
   *
   * One listener for the whole shell: the command palette, the sidebar and the
   * model picker used to register their own hardcoded handlers, which is how the
   * Shortcuts tab could advertise a key nothing listened for. `matches` closes
   * over the stored values, so saving a new binding changes behaviour without a
   * reload.
   */
  const { bindings: shortcutBindings, matches: matchesShortcut } = useShortcutBindings();

  /**
   * Width bounds come from the backend that *enforces* them.
   *
   * These were four hardcoded numbers in this file plus a fifth in the Appearance
   * tab, all of them drifted from `validate_config` — dragging to 430 produced a
   * `PUT` answered with 400 while the UI looked like it had saved.
   *
   * **Ratio first, pixels second** (2026-11-29). A fixed 224–440 range meant the
   * sidebar could never be proportional: on a 1024px window 440 is 43% of the
   * screen, on 2560px it is 17%. The backend publishes `min_ratio`/`max_ratio`
   * next to the absolute range, and the effective bound is the intersection of
   * "the fraction of the window the design allows" and "the absolute pixels a
   * sidebar must have to be usable". A narrow window therefore clamps to the
   * pixel floor, a very wide one to the ratio ceiling.
   *
   * The unresolved state is ±Infinity, i.e. **no clamp**, rather than a numeric
   * fallback: a fallback would be a sixth copy of the bound that only disagrees
   * with the server on the day the server changes.
   */
  const limits = useQuery({
    queryKey: ['system', 'layout-limits'],
    queryFn: systemApi.layoutLimits,
    staleTime: Infinity,
  });
  const absoluteMin = limits.data?.sidebar.min ?? Number.NEGATIVE_INFINITY;
  const absoluteMax = limits.data?.sidebar.max ?? Number.POSITIVE_INFINITY;
  const minRatio = limits.data?.sidebar.min_ratio ?? 0;
  const maxRatio = limits.data?.sidebar.max_ratio ?? 1;
  const boundsKnown = Number.isFinite(absoluteMin) && Number.isFinite(absoluteMax);
  /** The effective logical-px bounds for the current window width. */
  const effectiveBounds = () => {
    const vw = Math.max(320, window.innerWidth);
    // Ratios are of the **CSS** window width; the logical value the config stores
    // is that divided by the UI scale (same conversion the drag applies).
    const ratioMin = (vw * minRatio) / currentScale();
    const ratioMax = (vw * maxRatio) / currentScale();
    return {
      min: Math.max(absoluteMin, ratioMin),
      max: Math.min(absoluteMax, ratioMax),
    };
  };
  const clampToLimits = (value: number) => {
    if (!boundsKnown) return value;
    const { min, max } = effectiveBounds();
    // A window narrow enough that the ratio floor exceeds the ratio ceiling is a
    // degenerate case (very small window); prefer the floor so the column never
    // collapses onto its own labels.
    return max < min ? min : Math.min(max, Math.max(min, value));
  };

  /**
   * The scale, from the same query `App` already owns (shared cache, no second
   * request). Used for *rendering* the sidebar; the drag path reads the live CSS
   * value instead.
   */
  const config = useQuery({ queryKey: ['system', 'config'], queryFn: systemApi.getConfig });
  const scale =
    typeof config.data?.ui_scale === 'number' && Number.isFinite(config.data.ui_scale)
      ? config.data.ui_scale
      : 1;

  /**
   * A stored width is a **logical** px (what the settings tab shows and the config
   * stores), so it is clamped against the logical range and then multiplied by the
   * UI scale for painting. Without the multiplication the sidebar would stay 272
   * CSS px while its labels grew to 140% and started truncating.
   */
  const width = clampToLimits(storeWidth);
  const renderedWidth = Math.round(width * scale);

  const dragging = useRef(false);
  /**
   * Persist the dragged width into backend config.
   *
   * On pointer-up, not on every move: a write per pointermove would issue dozens
   * of PUTs per second. A failure here is **not** cosmetic — it is the difference
   * between "your layout comes back next launch" and "it silently didn't save".
   *
   * **The payload is rounded at this call site because the backend stores integer
   * pixels.** `validate_config` rejects a fractional `chat_sidebar_width`
   * ("must be an integer"), while both sources of the value are fractional: the
   * drag computes `clientX / currentScale()`, and a `localStorage` value written
   * by an older build can be fractional too (measured in the 2.2.1 portable
   * profile: 264.7249450683594). Rounding only in the drag handler would still
   * fail on the very first click of the resize handle — pointerdown+pointerup
   * with no pointermove persists the legacy store value as-is, and the whole
   * settings write came back 400.
   */
  const saveWidth = useMutation({
    mutationFn: (body: { chat_sidebar_width: number }) => systemApi.updateConfig(body),
    onError: (error) =>
      toast.error(localizeBackendError(error instanceof Error ? error.message : error)),
  });

  // Sidebar resize. Pointer capture keeps the drag alive when the cursor leaves
  // the 6px handle, and the keyboard path is handled in the handle's own onKeyDown.
  useEffect(() => {
    const onMove = (event: PointerEvent) => {
      if (!dragging.current) return;
      /**
       * Divide by the scale: the sidebar starts at x=0, so `clientX` is its width
       * in **CSS** px, while the width we store is logical (rendered size ÷
       * scale). Using `clientX` directly at 140% would set a logical width 1.4×
       * the pointer distance and the edge would run away from the cursor.
       *
       * Rounded so the value the settings tab shows, the value mirrored into
       * `localStorage`, and the value persisted on pointer-up all speak the same
       * integer-pixel unit the backend validates.
       */
      setWidth(Math.round(clampToLimits(event.clientX / currentScale())));
    };
    const onUp = () => {
      if (dragging.current) {
        saveWidth.mutate({
          chat_sidebar_width: Math.round(useUiStore.getState().sidebarWidth),
        });
      }
      dragging.current = false;
      document.body.style.cursor = '';
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    return () => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
    };
    // `min`/`max` are in the closure via `clampToLimits`; re-registering when they
    // arrive is what makes the very first drag use the server bounds.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [setWidth, saveWidth, limits.data]);

  /**
   * Global shortcuts, one dispatcher.
   *
   * The keys are not literals here: each branch asks `matchesShortcut`, which
   * compares against the value the backend stored. The order is the catalogue
   * order, and a conflict is refused at save time, so two branches cannot both
   * claim one chord.
   */
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.repeat) return;
      if (matchesShortcut('command_palette', event)) {
        event.preventDefault();
        const store = useUiStore.getState();
        store.setCommandPaletteOpen(!store.commandPaletteOpen);
        return;
      }
      if (matchesShortcut('toggle_sidebar', event)) {
        event.preventDefault();
        const store = useUiStore.getState();
        store.setSidebarCollapsed(!store.sidebarCollapsed);
        return;
      }
      if (matchesShortcut('model_picker', event)) {
        event.preventDefault();
        const store = useUiStore.getState();
        store.setModelPickerOpen(!store.modelPickerOpen);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [matchesShortcut]);

  /*
    The shell's ground is `--shell-ground`, not `--canvas` directly.

    `--canvas` is opaque, so painting it here covered the wallpaper layer that
    `body::before` exists to show — the second half of the "wallpaper invisible"
    defect (the first was the layer's `z-index: -1`). `App.tsx` sets
    `--shell-ground: transparent` only while a wallpaper is on, and removes it
    otherwise so the default stays one opaque canvas.

    `isolate` creates a stacking context, so the fixed wallpaper layers (z-index
    0 and 1) can never paint over the app's own content.
  */
  return (
    <div className="relative isolate flex h-full min-w-0 flex-col bg-[var(--shell-ground,var(--canvas))] text-[var(--text)]">
      <Toolbar />
      <div className="flex min-h-0 min-w-0 flex-1">
        {collapsed ? (
          <div className="material-backdrop flex w-[var(--sidebar-rail-w)] shrink-0 flex-col items-center bg-[var(--panel)] pt-2">
            <button
              type="button"
              onClick={() => setCollapsed(false)}
              aria-label={translate('sidebar.expand')}
              title={
                shortcutBindings.toggle_sidebar
                  ? `${translate('sidebar.expand')} · ${formatBinding(shortcutBindings.toggle_sidebar)}`
                  : translate('sidebar.expand')
              }
              className={cn(
                'grid size-8 place-items-center rounded-[var(--radius-sm)] text-[length:var(--text-sm)] text-[var(--text-secondary)]',
                'hover:bg-[var(--hover)] hover:text-[var(--text)]',
                'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--border-focus)]',
              )}
            >
              <PanelLeftOpen size={17} aria-hidden="true" />
            </button>
            <button
              type="button"
              onClick={() => setSettingsOpen(true)}
              aria-label={translate('nav.settings')}
              title={translate('nav.settings')}
              className={cn(
                'mt-1 grid size-8 place-items-center rounded-[var(--radius-sm)] text-[length:var(--text-xs)] text-[var(--text-tertiary)]',
                'hover:bg-[var(--hover)] hover:text-[var(--text)]',
                'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--border-focus)]',
              )}
            >
              <Settings size={17} aria-hidden="true" />
            </button>
          </div>
        ) : (
          <>
            <Sidebar width={renderedWidth} onCollapse={() => setCollapsed(true)} />
            {/* Resize handle: a real separator with a keyboard path. A 3px target is
                too small to grab, so the hit area is 7px while the visible line
                stays a hairline. */}
            <div
              role="separator"
              aria-orientation="vertical"
              aria-label={translate('sidebar.resize')}
              // Announced in logical px (the unit the setting speaks). Omitted
              // until the bounds arrive: an `aria-valuemin` of `-Infinity` is a
              // lie, and a guessed number is the drift this migrates away from.
              aria-valuemin={boundsKnown ? Math.round(effectiveBounds().min) : undefined}
              aria-valuemax={boundsKnown ? Math.round(effectiveBounds().max) : undefined}
              aria-valuenow={Math.round(width)}
              tabIndex={0}
              onPointerDown={(event) => {
                event.preventDefault();
                dragging.current = true;
                document.body.style.cursor = 'col-resize';
              }}
              onKeyDown={(event) => {
                // Arrow steps are logical px, so they land inside the configured
                // range exactly as a drag would; `width` is already clamped.
                if (event.key === 'ArrowLeft') {
                  event.preventDefault();
                  setWidth(Math.round(clampToLimits(width - 16)));
                } else if (event.key === 'ArrowRight') {
                  event.preventDefault();
                  setWidth(Math.round(clampToLimits(width + 16)));
                }
              }}
              className={cn(
                // No negative margin: `-mx-[2px]` pulled the 7px hit area **over**
                // the sidebar's last 2px, so a pointerdown at the handle's centre
                // landed on the nav and the drag never started (measured: the
                // saved width stayed 0 while the sidebar visibly widened during
                // the gesture).
                'group/sep relative w-[7px] shrink-0 cursor-col-resize',
                'focus-visible:outline-none',
              )}
            >
              <span
                aria-hidden="true"
                className={cn(
                  'absolute inset-y-0 start-1/2 w-[3px] -translate-x-1/2 bg-transparent',
                  'transition-colors duration-100',
                  'group-hover/sep:bg-[var(--border-strong)]',
                  'group-focus-visible/sep:bg-[var(--border-focus)]',
                )}
              />
            </div>
          </>
        )}

        {/*
          **The content pane is the window's own surface, rounded at the seam.**

          The user asked for a curved left edge on the chat area ("聊天框的左侧是否
          可以引入弧度设计") and then rejected what was built: "**并非添加有圆弧设计的
          蒙版，而是直接将原生的界面边角改成圆弧设计**". That distinction is the whole
          point of this markup, so both halves are spelled out.

          Rejected: an **inset, floating card** — `m-1.5` plus a border and a drop
          shadow. It rounds the corners, but it also lifts the transcript off the
          window and puts a lit rim around it, which reads as a veil laid over the
          page. Two earlier revisions went further in the same wrong direction (an
          opaque plate, then no card at all); the measurements are in the review log.

          Kept: the **pane is flush** with the sidebar and the window edges, and the
          curve is applied to the pane's own start-side corners. There is no inset,
          no shadow and no rim, so what the user sees is the interface itself having
          a rounded corner rather than a card sitting on top of it. `rounded-s-*` is
          the logical property, so it follows the writing direction instead of
          assuming LTR. The 1px start border stays as the seam between the panel
          column and the content — it is a divider, not a frame.

          `.material-pane` supplies a light token tint *above* the picture, and the
          picture itself is painted by `.page-wallpaper` inside this element — so the
          pane's own `overflow-hidden` + `rounded-s-*` clips it. That is the whole
          difference between a real rounded corner and a rounded overlay: outside the
          arc there is page ground, not wallpaper. Measured against
          `study/unsloth界面设计/桌面1.png`, whose pane corner behaves the same way.
        */}
        <main className="material-pane relative flex min-w-0 flex-1 flex-col overflow-hidden rounded-s-[var(--radius-pane)] border-s border-[var(--material-edge)]">
          {/* Behind the page, inside the clipped pane: the picture cannot spill past
              the arc, and every page keeps its own opaque surfaces above it. */}
          <div className="page-wallpaper" aria-hidden="true" />
          <PageHost />
        </main>
      </div>
      <StatusBar />
      <CommandPalette />
      <SettingsSheet />
      <ModelPicker />
    </div>
  );
}

/**
 * The model picker dialog, mounted once for the whole window.
 *
 * Its opening chord is dispatched by the shell's single shortcut listener above;
 * selecting a model writes the handoff slot and navigates to the parameter page,
 * which is where a model actually gets launched.
 */
function ModelPicker() {
  const open = useUiStore((state) => state.modelPickerOpen);
  const setOpen = useUiStore((state) => state.setModelPickerOpen);
  const navigate = useUiStore((state) => state.navigate);
  const requestModel = useHandoffStore((state) => state.requestModel);

  return (
    <ModelPickerDialog
      open={open}
      onClose={() => setOpen(false)}
      onPick={(path) => {
        requestModel(path);
        navigate('params');
      }}
    />
  );
}

/** Re-exported for the toolbar's instance count. */
export { useInstanceStore };
