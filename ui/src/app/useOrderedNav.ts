import { useCallback, useMemo } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { systemApi } from '@/lib/api';
import type { AppConfig } from '@/lib/api/types';
import { localizeBackendError } from '@/lib/i18n';
import { useUiStore } from '@/lib/stores/ui';
import { applyNavOrder, NAV_GROUPS, SECONDARY_ITEMS, type NavGroup, type NavItem } from '@/app/navigation';

/**
 * The one derivation of "the sidebar, as the user arranged it".
 *
 * These live beside `navigation.ts` rather than inside it so that file stays a pure
 * data module — it is read by the i18n parity test as source text, and it has no
 * business importing React or a store. The two surfaces that render navigation
 * (`Sidebar`, `CommandPalette`) must both come through here: if either read
 * `NAV_GROUPS` / a flat constant directly, the sidebar and Ctrl+K would disagree
 * about order, and nothing would break until someone reordered and then pressed
 * Ctrl+K. `test_nav_order_has_a_single_consumer_path` pins that.
 */

/** Groups in the user's saved order. Recomputes only when the order changes. */
export function useOrderedNavGroups(): NavGroup[] {
  const navOrder = useUiStore((state) => state.navOrder);
  return useMemo(() => applyNavOrder(NAV_GROUPS, navOrder), [navOrder]);
}

/**
 * Every destination, flat: the ordered groups first, then the secondaries.
 *
 * `SECONDARY_ITEMS` are not in a group and are not reorderable (they are reached
 * from the toolbar, not the sidebar), so they stay in their declared order at the
 * end — which is also where the command palette has always listed them.
 */
export function useOrderedNavItems(): NavItem[] {
  const groups = useOrderedNavGroups();
  return useMemo(
    () => [...groups.flatMap((group) => group.items), ...SECONDARY_ITEMS],
    [groups],
  );
}

/**
 * Persist an order, optimistically and revert-on-failure.
 *
 * The local store is updated first so the row moves under the pointer immediately;
 * the PUT then decides whether that move survives. On failure the previous order is
 * restored *and* a toast explains why, because a layout that only looks saved is
 * worse than one that visibly failed — the user would find the old order back at the
 * next launch with no explanation.
 *
 * Reads the previous value from the store rather than taking it as an argument: the
 * caller has already computed the new order from the rendered groups, and passing
 * the old one alongside invites the two to disagree.
 *
 * **The `['system','config']` cache is patched, not just invalidated.** The settings
 * sheet's `useConfigForm` PUTs its whole draft back, and that draft starts as a copy
 * of this cache. Without the patch, a user could reorder the sidebar, open Settings,
 * change the font, press Save — and the whole config would be written with the old
 * `nav_order`, silently undoing the reorder. `setQueryData` keeps the cache honest at
 * the moment of the write; the subsequent invalidate re-reads the authoritative
 * value in the background.
 */
export async function persistNavOrder(
  next: string[],
  client?: QueryClient,
): Promise<void> {
  const store = useUiStore.getState();
  const previous = store.navOrder;
  const patchConfig = (navOrder: string[]) => {
    client?.setQueryData<AppConfig | undefined>(['system', 'config'], (current) =>
      current ? { ...current, nav_order: navOrder } : current,
    );
  };

  store.setNavOrder(next);
  patchConfig(next);
  try {
    await systemApi.updateConfig({ nav_order: next });
    await client?.invalidateQueries({ queryKey: ['system', 'config'] });
  } catch (error) {
    useUiStore.getState().setNavOrder(previous);
    patchConfig(previous);
    toast.error(localizeBackendError(error instanceof Error ? error.message : error));
  }
}

/**
 * The hook form of `persistNavOrder`, with the query client already bound.
 *
 * Exported so components never have to remember to pass the client: a call site that
 * forgot it would leave the cached config stale and reintroduce the "saving an
 * unrelated setting undoes your reorder" bug.
 */
export function useNavOrderPersister(): (next: string[]) => void {
  const client = useQueryClient();
  return useCallback(
    (next: string[]) => {
      void persistNavOrder(next, client);
    },
    [client],
  );
}

/**
 * Reorder helpers, operating on the **flattened displayed order**.
 *
 * Flattening the visible groups (not the raw constants) is what makes "move up"
 * mean what the user sees after a previous move. A group's item set is never
 * changed here: these only permute ids that already exist, so a cross-group move is
 * not expressible.
 */
export function moveNavItemInGroup(
  groups: NavGroup[],
  itemId: string,
  direction: 'up' | 'down' | 'top',
): string[] {
  const ids = groups.flatMap((group) => group.items.map((item) => item.id));
  const group = groups.find((candidate) => candidate.items.some((item) => item.id === itemId));
  if (!group) return ids;

  const members = group.items.map((item) => item.id);
  const at = members.indexOf(itemId as (typeof members)[number]);
  if (at < 0) return ids;

  let target = at;
  if (direction === 'up') target = at - 1;
  else if (direction === 'down') target = at + 1;
  else target = 0;
  if (target < 0 || target >= members.length || target === at) return ids;

  const reordered = [...members];
  reordered.splice(at, 1);
  reordered.splice(target, 0, itemId as (typeof members)[number]);

  // Replace this group's slice in place: ids of the other groups keep their
  // positions, so a stale group ordering cannot leak across a move.
  const start = ids.indexOf(members[0] as (typeof ids)[number]);
  return [...ids.slice(0, start), ...reordered, ...ids.slice(start + members.length)];
}
