import { ChevronDown, PanelRight, Settings, StopCircle } from 'lucide-react';
import { useState } from 'react';
import { useUiStore } from '@/lib/stores/ui';
import { useInstanceStore, selectRunningCount } from '@/lib/stores/instances';
import { translate } from '@/lib/i18n';
import { cn } from '@/lib/utils';
import { instancesApi } from '@/lib/api';
import { toast } from 'sonner';
import { localizeBackendError } from '@/lib/i18n';
import { ThemeToggle } from '@/app/ThemeToggle';
import { LocaleToggle } from '@/app/LocaleToggle';

/**
 * Toolbar.
 *
 * **The top band carries the product identity and the page title** (2026-11-29).
 * The brand used to sit on its own line inside the sidebar, which gave the window
 * two competing title bars; the first sidebar row was "Chat", whose only job was
 * to navigate to the page the app already opens on. Both were removed, and this
 * band now reads: `🐙 LunarShroud │ <current page>` on the left, the model capsule
 * in the middle, window actions on the right — the layout every desktop chat app
 * converges on.
 *
 * The capsule is the single strongest element in the window only when a model is
 * loaded; with nothing loaded it reads as a quiet prompt ("Choose a model"),
 * because an empty app should ask for the one thing it needs rather than show
 * zeroes.
 *
 * The stop button lives here rather than on a page: stopping the model is the
 * action a user reaches for *while chatting*.
 */
export function Toolbar() {
  const navigate = useUiStore((state) => state.navigate);
  const route = useUiStore((state) => state.route);
  const instances = useInstanceStore((state) => state.instances);
  const runningCount = useInstanceStore(selectRunningCount);
  const [stopping, setStopping] = useState(false);
  const inspectorOpen = useUiStore((state) => state.inspectorOpen);
  const setInspectorOpen = useUiStore((state) => state.setInspectorOpen);
  const setSettingsOpen = useUiStore((state) => state.setSettingsOpen);
  const setSettingsTab = useUiStore((state) => state.openSettings);
  const setModelPickerOpen = useUiStore((state) => state.setModelPickerOpen);

  const active = instances.find((instance) => instance.status === 'running' && instance.serves_chat) ?? null;

  const stopActive = async () => {
    if (!active) return;
    setStopping(true);
    try {
      await instancesApi.stop(active.id);
      toast.success(translate('dash.stopRequested', { name: active.name }));
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setStopping(false);
    }
  };

  return (
    /*
      **Equal thirds** keep the capsule at the window's centre no matter what the
      sides contain. `mx-auto` alone centred it within the *remaining* space, so a
      wide right-hand cluster pushed it visibly left of centre.
    */
    <header className="drag-region grid h-[var(--toolbar-h)] shrink-0 grid-cols-[1fr_auto_1fr] items-center gap-2 border-b border-[var(--separator)] bg-[var(--panel)] px-3">
      {/*
        Brand + page title. The brand is `select-none` so a drag that starts on it
        still moves the window (it is inside `.drag-region`), and the title is
        truncated rather than wrapped — a page name is a label, not content.
      */}
      <div className="flex min-w-0 shrink items-center gap-2">
        <img
          src="./logo.png"
          alt=""
          aria-hidden="true"
          className="size-4 shrink-0 select-none rounded-[var(--radius-xs)]"
        />
        <span className="shrink-0 select-none text-[length:var(--text-sm)] font-semibold tracking-[var(--tracking-tight)]">
          LunarShroud
        </span>
        <span aria-hidden="true" className="h-3.5 w-px shrink-0 bg-[var(--border)]" />
        <span
          data-testid="page-title"
          className="min-w-0 truncate text-[length:var(--text-xs)] text-[var(--text-tertiary)]"
        >
          {translate(`nav.${route}`)}
        </span>
      </div>

      {/* Model capsule: the centre column, never wider than 36rem. */}
      <div className="no-drag flex min-w-0 max-w-[36rem] justify-center">
        <div
          className={cn(
            'flex h-[var(--nav-row-h)] min-w-0 items-center gap-1 rounded-[var(--radius-pill)] border ps-1 pe-1',
            active
              ? 'border-[var(--border)] bg-[var(--surface)] shadow-[var(--shadow-sm)]'
              : 'border-dashed border-[var(--border-strong)] bg-transparent',
          )}
        >
          <button
            type="button"
            data-testid="model-capsule"
            /*
              Clicking the capsule opens the model picker (Ctrl+L) when nothing is
              loaded, and the parameter editor when something is — it is the
              "current model" control, so its click should act on that model.
            */
            onClick={() => {
              if (active) navigate('params');
              else setModelPickerOpen(true);
            }}
            title={
              active ? active.model_path : `${translate('app.modelCapsuleIdle')} · Ctrl+L`
            }
            className={cn(
              // Explicit 24px height: the pill is 30px tall, but a text button inside it
              // collapsed to its 18.6px line box and failed the WCAG 2.5.8 target floor.
              'flex h-[24px] min-w-0 items-center gap-2 rounded-[var(--radius-pill)] ps-2.5 pe-2',
              'text-[length:var(--text-xs)] transition-colors',
              'hover:bg-[var(--hover)]',
              'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
            )}
          >
            <span
              aria-hidden="true"
              className={cn(
                'size-1.5 shrink-0 rounded-full',
                active ? 'bg-[var(--success)]' : 'bg-[var(--text-quaternary)]',
              )}
            />
            <span
              className={cn(
                'truncate',
                active ? 'text-[var(--text)]' : 'text-[var(--text-tertiary)]',
              )}
            >
              {active
                ? active.name || translate('app.modelCapsuleLoaded')
                : translate('app.modelCapsuleIdle')}
            </span>
            <ChevronDown
              size={13}
              aria-hidden="true"
              className="shrink-0 text-[var(--text-tertiary)]"
            />
          </button>
          {active ? (
            <button
              type="button"
              data-testid="stop-active-model"
              onClick={stopActive}
              disabled={stopping}
              aria-label={translate('chat.stop')}
              title={translate('chat.stop')}
              className={cn(
                // 24px, not 20: WCAG 2.5.8 sets a 24x24 CSS px floor for a pointer target.
                'grid size-[24px] shrink-0 place-items-center rounded-full',
                'text-[var(--text-tertiary)] hover:bg-[var(--danger-subtle)] hover:text-[var(--danger)]',
                'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--border-focus)]',
                'disabled:cursor-not-allowed disabled:text-[var(--text-quaternary)]',
              )}
            >
              <StopCircle size={15} aria-hidden="true" />
            </button>
          ) : null}
        </div>
      </div>

      <div className="no-drag flex shrink-0 items-center justify-end gap-1">
        {runningCount > 0 ? (
          <span
            className="me-1 hidden items-center gap-1.5 rounded-[var(--radius-pill)] bg-[var(--success-subtle)] px-2 py-[2px] text-[length:var(--text-2xs)] font-medium text-[var(--success)] sm:inline-flex"
            title={translate('app.instancesRunning', { count: runningCount })}
          >
            <span aria-hidden="true" className="size-1.5 rounded-full bg-current" />
            {runningCount}
          </span>
        ) : null}
        {/*
          Inspector toggle. On the toolbar rather than inside the chat page because
          the panel changes the width of the transcript, and users look for that
          control next to the window chrome.
        */}
        <button
          type="button"
          data-testid="toggle-inspector"
          aria-pressed={inspectorOpen}
          aria-label={translate('chat.inspector')}
          title={translate('chat.inspector')}
          onClick={() => setInspectorOpen(!inspectorOpen)}
          className={cn(
            'grid size-8 place-items-center rounded-[var(--radius-sm)]',
            inspectorOpen
              ? 'bg-[var(--selected)] text-[var(--accent-text)]'
              : 'text-[var(--text-tertiary)] hover:bg-[var(--hover)] hover:text-[var(--text)]',
          )}
        >
          <PanelRight size={16} aria-hidden="true" />
        </button>
        {/*
          Settings is reachable from the toolbar as well as the sidebar footer:
          with the sidebar collapsed the footer disappears.
        */}
        <button
          type="button"
          data-testid="toolbar-settings"
          aria-label={translate('nav.settings')}
          title={translate('nav.settings')}
          onClick={() => {
            setSettingsTab('general');
            setSettingsOpen(true);
          }}
          className={cn(
            'grid size-8 place-items-center rounded-[var(--radius-sm)]',
            'text-[var(--text-tertiary)] hover:bg-[var(--hover)] hover:text-[var(--text)]',
          )}
        >
          <Settings size={16} aria-hidden="true" />
        </button>
        <LocaleToggle />
        <ThemeToggle />
      </div>
    </header>
  );
}
