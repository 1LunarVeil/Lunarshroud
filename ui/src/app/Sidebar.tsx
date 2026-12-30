import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { ArrowDown, ArrowUp, MoreHorizontal, Pin, RotateCcw, Settings } from 'lucide-react';
import { useUiStore } from '@/lib/stores/ui';
import { useHandoffStore } from '@/lib/stores/handoff';
import { translate } from '@/lib/i18n';
import { cn } from '@/lib/utils';
import type { NavItem } from '@/app/navigation';
import {
  moveNavItemInGroup,
  useNavOrderPersister,
  useOrderedNavGroups,
} from '@/app/useOrderedNav';

/**
 * Sidebar: grouped navigation, with room for a page-owned list beneath it.
 *
 * Structure (top to bottom):
 *   1. nav groups (starting with **New chat**)
 *   2. the current page's list  ← filled by `SidebarListSlot`
 *   3. footer: settings
 *
 * The brand used to live here ("🦉 LunarShroud" on its own band) and the first
 * nav row was "Chat", which navigated to the page the app already opens on. Both
 * wasted the most valuable band of the column: the toolbar now carries the
 * product name, and the first row is the **new-conversation action** a chat
 * workspace is expected to have at the top.
 *
 * The list belongs *inside* the sidebar rather than as a separate column. A third
 * column splits the window into three unrelated strips, which is exactly the 1.0
 * problem the DESIGN_1.0 revision notes describe.
 *
 * Group separators are gone: with three destinations and no headings, hairline
 * rules drew lines between things that read as one list anyway. Ordering is still
 * per group (see `applyNavOrder`).
 */
export function Sidebar({
  width,
  onCollapse,
}: {
  width: number;
  onCollapse: () => void;
}) {
  const route = useUiStore((state) => state.route);
  const navigate = useUiStore((state) => state.navigate);
  const setSettingsOpen = useUiStore((state) => state.setSettingsOpen);
  const requestNewChat = useHandoffStore((state) => state.requestNewChat);
  const groups = useOrderedNavGroups();
  const persistOrder = useNavOrderPersister();
  const [openMenu, setOpenMenu] = useState<string | null>(null);

  return (
    <nav
      aria-label={translate('nav.primary')}
      style={{ width }}
      // Below 720px the sidebar overlays the content instead of shrinking it. A 272px
      // column in a 320px window leaves 48px for the transcript, which is unusable and
      // also overflows. The desktop minimum window is 1024px, so this only matters for
      // the reflow audit and for a user who drags the window very small.
      className={cn(
        'material-backdrop flex shrink-0 flex-col bg-[var(--panel)]',
        'max-[720px]:fixed max-[720px]:inset-y-0 max-[720px]:start-0 max-[720px]:z-[var(--z-sidebar)]',
      )}
    >
      {/*
        Navigation owns only the height its rows need.

        It used to take `basis-2/5`, which on a tall window left a large blank gap
        between the last destination and the page-owned list below (measured at
        1919×1230: rows ended at y≈245 while "Projects" did not start until
        y≈505, so the sidebar read as two unrelated blocks). The page list is now
        `flex-1` and gets every pixel the navigation does not need. A long
        navigation (or a very short window) still scrolls internally rather than
        clipping rows or starving the list: `max-h-[45vh]` bounds it.
      */}
      <div className="sidebar-scroll max-h-[45vh] min-h-0 shrink-0 overflow-y-auto px-2 pb-1.5 pt-2">
        {groups.map((group, groupIndex) => (
          <div key={group.key} className={groupIndex > 0 ? 'mt-0.5' : undefined}>
            <ul className="flex flex-col gap-[2px]">
              {group.items.map((item, index) => (
                <NavRow
                  key={item.id}
                  item={item}
                  active={route === item.id}
                  index={index}
                  count={group.items.length}
                  menuOpen={openMenu === item.id}
                  onToggleMenu={() =>
                    setOpenMenu((current) => (current === item.id ? null : item.id))
                  }
                  onCloseMenu={() => setOpenMenu(null)}
                  onNavigate={() => {
                    /*
                      The first row is the **new-conversation action**, not a
                      destination: pressing it always starts a fresh chat. When
                      already on `chat` this still has to do something, which is
                      why it goes through the store rather than `navigate` alone —
                      a route write to the current route is a no-op.
                    */
                    if (item.id === 'chat') requestNewChat();
                    navigate(item.id);
                  }}
                  groups={groups}
                  persistOrder={persistOrder}
                />
              ))}
            </ul>
          </div>
        ))}
      </div>

      {/*
        The page's own list is rendered here by the page, through a portal target.

        It takes all remaining height (`flex-1`, `min-h-0`) so the list — one
        `sidebar-scroll` region in ChatSidebarList — gets a bounded height and
        scrolls internally. **It must be a flex column:** the page list's root is a
        `flex h-full min-h-0 flex-col` whose scrollable region is its `flex-1`
        child. As a plain block this slot gave that root an auto height, so the root
        grew to fit its content and `overflow-hidden` simply clipped it — the list
        could not scroll at all (2026-12-29 live acceptance). On non-chat pages the
        slot is empty (`empty:hidden`) and the footer's `mt-auto` keeps Settings
        pinned to the bottom instead of floating under the navigation.
      */}
      <div
        id="sidebar-list-slot"
        className="flex min-h-0 flex-1 flex-col overflow-hidden empty:hidden"
      />

      <div className="mt-auto flex shrink-0 items-center gap-1 border-t border-[var(--separator)] p-2">
        <button
          type="button"
          data-testid="nav-settings"
          onClick={() => setSettingsOpen(true)}
          className={cn(
            'flex h-[var(--nav-row-h)] min-w-0 flex-1 items-center gap-2.5 rounded-[var(--radius-md)] ps-2.5 pe-2',
            'text-[length:var(--text-sm)] text-[var(--text-secondary)]',
            'hover:bg-[var(--hover)] hover:text-[var(--text)]',
            'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
          )}
        >
          <Settings size={16} aria-hidden="true" className="shrink-0 text-[var(--text-tertiary)]" />
          <span className="truncate">{translate('nav.settings')}</span>
        </button>
        {/*
          Collapse lives **in the expanded sidebar**, at the bottom next to settings.
          Before this the only control was in the collapsed rail, so collapsing meant
          going through the command palette; the Shortcuts tab had been advertising
          Ctrl+B the whole time with no handler anywhere.
        */}
        <button
          type="button"
          data-testid="sidebar-collapse"
          onClick={onCollapse}
          aria-label={translate('sidebar.collapse')}
          title={`${translate('sidebar.collapse')} · Ctrl+B`}
          className={cn(
            'grid size-7 shrink-0 place-items-center rounded-[var(--radius-sm)]',
            'text-[var(--text-tertiary)] hover:bg-[var(--hover)] hover:text-[var(--text)]',
            'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
          )}
        >
          <PanelLeftCloseIcon />
        </button>
      </div>
    </nav>
  );
}

/** Lucide's panel-left-close, inlined so the import list stays one line long. */
function PanelLeftCloseIcon() {
  return (
    <svg
      width="16"
      height="16"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <rect width="18" height="18" x="3" y="3" rx="2" />
      <path d="M9 3v18" />
      <path d="m16 15-3-3 3-3" />
    </svg>
  );
}

/**
 * One navigation row plus its overflow menu.
 *
 * The trigger is a **sibling** of the row button, not a child: a button inside a
 * button is invalid HTML and the nested click would navigate as well. It is
 * revealed on hover and on `focus-within`, so it stays in the tab order and can be
 * opened without a pointer — a pointer-only affordance fails the a11y gate.
 *
 * `size-6` keeps it inside `--nav-row-h`; growing the row to fit a larger target
 * would misalign every row against the group heading. 24px is also the WCAG 2.5.8
 * minimum target size, which is why it is not smaller.
 */
function NavRow({
  item,
  active,
  index,
  count,
  menuOpen,
  onToggleMenu,
  onCloseMenu,
  onNavigate,
  groups,
  persistOrder,
}: {
  item: NavItem;
  active: boolean;
  index: number;
  count: number;
  menuOpen: boolean;
  onToggleMenu: () => void;
  onCloseMenu: () => void;
  onNavigate: () => void;
  groups: ReturnType<typeof useOrderedNavGroups>;
  persistOrder: (order: string[]) => void;
}) {
  const Icon = item.icon;
  const menuRef = useRef<HTMLDivElement | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  /** Viewport position of the popup, measured from the trigger when it opens. */
  const [anchor, setAnchor] = useState<{ top: number; left: number; minWidth: number } | null>(
    null,
  );

  /**
   * Measure the trigger before rendering the menu.
   *
   * The menu is portalled to `<body>` because the nav list lives inside
   * `overflow-y-auto`: an absolutely-positioned popup inside that container is
   * **clipped at the container's edge** (measured: opening the last row's menu put
   * every item under the conversation list, which swallowed the clicks). Portalling
   * escapes the clip; the position has to be computed in viewport coordinates
   * because an ancestor `overflow` also breaks `position: relative` arithmetic.
   *
   * `minWidth` keeps the menu from being narrower than the row it belongs to, so it
   * still reads as that row's menu at the widest sidebar.
   */
  useEffect(() => {
    if (!menuOpen) {
      setAnchor(null);
      return;
    }
    const rect = triggerRef.current?.getBoundingClientRect();
    if (!rect) return;
    setAnchor({
      top: rect.bottom + 2,
      // Right-align with the trigger, then clamp so a narrow window cannot push it
      // past the right edge.
      left: Math.max(4, Math.min(rect.right - 192, window.innerWidth - 196)),
      minWidth: 192,
    });
  }, [menuOpen]);

  /**
   * Dismiss on outside click or Escape.
   *
   * `click`, not `pointerdown`: a `pointerdown` handler that calls setState makes
   * React flush a re-render before the browser dispatches the following `click`,
   * which unmounts the menu item the user just pressed — its handler then never
   * runs (measured in the conversation list, same defect).
   */
  useEffect(() => {
    if (!menuOpen) return;
    const onOutsideClick = (event: MouseEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (menuRef.current?.contains(target)) return;
      if (triggerRef.current?.contains(target)) return;
      onCloseMenu();
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        onCloseMenu();
        triggerRef.current?.focus();
      }
    };
    document.addEventListener('click', onOutsideClick);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('click', onOutsideClick);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [menuOpen, onCloseMenu]);

  const apply = (direction: 'up' | 'down' | 'top') => {
    onCloseMenu();
    persistOrder(moveNavItemInGroup(groups, item.id, direction));
  };

  const reset = () => {
    onCloseMenu();
    persistOrder([]);
  };

  return (
    <li className="group/navrow relative">
      <button
        type="button"
        data-testid={`nav-${item.id}`}
        aria-current={active ? 'page' : undefined}
        onClick={onNavigate}
        className={cn(
          'flex h-[var(--nav-row-h)] w-full items-center gap-2.5 rounded-[var(--radius-md)] ps-2.5 pe-8 text-start',
          'text-[length:var(--text-sm)] transition-colors duration-100',
          'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
          active
            ? 'bg-[var(--selected)] font-medium text-[var(--text)]'
            : 'text-[var(--text-secondary)] hover:bg-[var(--hover)] hover:text-[var(--text)]',
        )}
      >
        <Icon
          size={16}
          aria-hidden="true"
          className={active ? 'text-[var(--accent-text)]' : 'text-[var(--text-tertiary)]'}
        />
        <span className="truncate">{translate(item.labelKey)}</span>
      </button>

      <button
        type="button"
        ref={triggerRef}
        data-testid={`nav-menu-${item.id}`}
        aria-label={translate('nav.rowMenu', { name: translate(item.labelKey) })}
        aria-haspopup="menu"
        aria-expanded={menuOpen}
        title={translate('nav.rowMenu', { name: translate(item.labelKey) })}
        onClick={onToggleMenu}
        className={cn(
          'absolute end-1 top-1/2 grid size-6 -translate-y-1/2 place-items-center',
          'rounded-[var(--radius-sm)] text-[var(--text-tertiary)]',
          'hover:bg-[var(--hover-strong)] hover:text-[var(--text)]',
          'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
          menuOpen
            ? 'opacity-100'
            : 'opacity-0 transition-opacity group-hover/navrow:opacity-100 group-focus-within/navrow:opacity-100',
        )}
      >
        <MoreHorizontal size={14} aria-hidden="true" />
      </button>

      {menuOpen && anchor ? (
        createPortal(
          <div
            ref={menuRef}
            role="menu"
            aria-label={translate('nav.rowMenu', { name: translate(item.labelKey) })}
            style={{ top: anchor.top, left: anchor.left, minWidth: anchor.minWidth }}
            className="fixed z-[var(--z-popover)] flex flex-col rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--surface)] py-1 shadow-[var(--shadow-pop)]"
          >
            <button
              type="button"
              role="menuitem"
              data-testid={`nav-move-up-${item.id}`}
              disabled={index === 0}
              onClick={() => apply('up')}
              className="flex items-center gap-2 px-2.5 py-1.5 text-start text-[length:var(--text-xs)] hover:bg-[var(--hover)] disabled:cursor-not-allowed disabled:text-[var(--text-quaternary)] disabled:hover:bg-transparent"
            >
              <ArrowUp size={12} aria-hidden="true" />
              {translate('nav.moveUp')}
            </button>
            <button
              type="button"
              role="menuitem"
              data-testid={`nav-move-down-${item.id}`}
              disabled={index === count - 1}
              onClick={() => apply('down')}
              className="flex items-center gap-2 px-2.5 py-1.5 text-start text-[length:var(--text-xs)] hover:bg-[var(--hover)] disabled:cursor-not-allowed disabled:text-[var(--text-quaternary)] disabled:hover:bg-transparent"
            >
              <ArrowDown size={12} aria-hidden="true" />
              {translate('nav.moveDown')}
            </button>
            <button
              type="button"
              role="menuitem"
              data-testid={`nav-pin-top-${item.id}`}
              disabled={index === 0}
              onClick={() => apply('top')}
              className="flex items-center gap-2 px-2.5 py-1.5 text-start text-[length:var(--text-xs)] hover:bg-[var(--hover)] disabled:cursor-not-allowed disabled:text-[var(--text-quaternary)] disabled:hover:bg-transparent"
            >
              <Pin size={12} aria-hidden="true" />
              {translate('nav.pinTop')}
            </button>
            <div className="my-1 border-t border-[var(--border)]" />
            <button
              type="button"
              role="menuitem"
              data-testid="nav-reset-order"
              onClick={reset}
              className="flex items-center gap-2 px-2.5 py-1.5 text-start text-[length:var(--text-xs)] hover:bg-[var(--hover)]"
            >
              <RotateCcw size={12} aria-hidden="true" />
              {translate('nav.resetOrder')}
            </button>
          </div>,
          document.body,
        )
      ) : null}
    </li>
  );
}
