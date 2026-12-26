import {
  BookOpenText,
  Boxes,
  CircleHelp,
  MessageSquarePlus,
  Radio,
  Server,
  SlidersHorizontal,
  Wrench,
  type LucideIcon,
} from 'lucide-react';
import type { PageId } from '@/lib/stores/ui';

/**
 * Navigation model.
 *
 * **The sidebar is not the page list.** Unsloth and Cherry Studio both show the
 * same shape: one primary action ("new chat"), a short destination list, then the
 * user's own content (projects, recent conversations). Ours used to be six nav
 * rows with hairline separators, and the first of them was "Chat" — a row that
 * navigated to the page the app already opens on, occupying the most valuable band
 * of the column. That row is now the **new-conversation action** sitting at the
 * top, the brand moved up into the toolbar, and the separators are gone.
 *
 * `chat` keeps `data-testid="nav-chat"` because the browser suite boots on it;
 * its action is "start a new conversation and show chat", which is what the row
 * says and what a user expects from the plus.
 *
 * **Tools / MCP is a primary destination again** (2026-12-26, C3). It had been
 * moved into the Settings sheet, leaving built-in tools and MCP servers reachable
 * only through a Composer pill; putting `tools` back after `knowledge` restores
 * the manage-your-capabilities step of the main flow. `ToolsPage` is already a
 * route in `PageHost`, and `nav.tools` exists in both dictionaries.
 *
 * Groups still exist in the model because `applyNavOrder` orders *within* a group
 * and a cross-group id would be silently dropped. With one destination list the
 * grouping is flat, but the shape stays so a later destination does not need a
 * migration.
 */
export interface NavItem {
  id: PageId;
  icon: LucideIcon;
  labelKey: string;
}

export interface NavGroup {
  key: string;
  labelKey: string;
  items: NavItem[];
}

export const NAV_GROUPS: NavGroup[] = [
  {
    /*
      **One group, not four** (2026-11-29).

      The sidebar used to be four intent groups ("converse / serve / resources /
      diagnose") with hairline separators. With presets gone the groups held 1 / 1 /
      1 / 1 destinations — four headings' worth of structure around four rows — and
      the separators were drawn between things that read as one list anyway. Worse,
      `applyNavOrder` only reorders *within* a group, so a one-per-group sidebar made
      the row menu's "move up" permanently disabled in every group.

      Kept as a single-element array rather than flattened away: `applyNavOrder`,
      the palette and the sidebar all speak `NavGroup[]`, and collapsing the type
      would touch three call sites to change nothing. A future destination that
      genuinely belongs in its own section can be appended as a second group.
    */
    key: 'main',
    labelKey: 'nav.groupRun',
    items: [
      // First row doubles as the **new-conversation action** (see `Sidebar`).
      { id: 'chat', icon: MessageSquarePlus, labelKey: 'nav.newChat' },
      { id: 'knowledge', icon: BookOpenText, labelKey: 'nav.knowledge' },
      { id: 'tools', icon: Wrench, labelKey: 'nav.tools' },
      { id: 'serving', icon: Radio, labelKey: 'nav.api_server' },
      { id: 'models', icon: Boxes, labelKey: 'nav.models' },
      { id: 'observability', icon: Server, labelKey: 'nav.observability' },
    ],
  },
];

/** Destinations reachable from the toolbar/footer/command palette but not listed. */
export const SECONDARY_ITEMS: NavItem[] = [
  { id: 'params', icon: SlidersHorizontal, labelKey: 'nav.param_editor' },
  { id: 'help', icon: CircleHelp, labelKey: 'nav.help' },
];

/**
 * Apply a user-saved order to the groups, returning new objects.
 *
 * Every rule below exists because the obvious alternative breaks something real:
 *
 * - **New arrays and objects, never mutation.** These groups are a module constant
 *   read by two surfaces; sorting in place would make the "default" order depend on
 *   whichever surface rendered first, and a reset would then restore an already
 *   scrambled list.
 * - **Unknown ids are ignored.** A rename or removal in a later build leaves a
 *   stale id in `config.json`. Honouring it would mean either hiding a row or
 *   rendering one that no longer exists; ignoring it costs nothing.
 * - **Ids missing from `order` keep their default position, after the ordered
 *   ones.** A destination added in a later release must appear (appended to its
 *   group), not vanish for everyone who has ever reordered their sidebar.
 * - **Ordering stays inside a group.** Groups encode intent; moving Chat into
 *   Diagnostics would make that heading a lie, which is a worse outcome than
 *   ignoring a cross-group id.
 * - **`order` is not deduped.** The backend rejects duplicate ids
 *   (`config.validate_config`), so a duplicate arriving here means the value did
 *   not come through that validator. Silently coalescing it would hide the
 *   corruption. Each item is still emitted exactly once because we iterate the
 *   group's own items rather than `order`.
 */
export function applyNavOrder(groups: NavGroup[], order: string[]): NavGroup[] {
  const rank = new Map<string, number>();
  order.forEach((id, index) => {
    if (!rank.has(id)) rank.set(id, index);
  });

  return groups.map((group) => {
    if (rank.size === 0) return { ...group, items: [...group.items] };
    const ordered = group.items
      .filter((item) => rank.has(item.id))
      .sort((a, b) => (rank.get(a.id) as number) - (rank.get(b.id) as number));
    const remaining = group.items.filter((item) => !rank.has(item.id));
    return { ...group, items: [...ordered, ...remaining] };
  });
}
