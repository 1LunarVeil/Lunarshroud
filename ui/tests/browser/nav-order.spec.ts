import { expect, test } from '@playwright/test';
import { boot, collectEvidence } from './helpers';

/**
 * Sidebar order.
 *
 * **The sidebar and Ctrl+K must agree.** `config.nav_order` is stored and validated
 * on the backend, but two independent components render navigation. Reordering from
 * the row menu and then *only* reading the palette is what makes a one-sided
 * implementation fail: the DOM order and the palette list are asserted against each
 * other, not against a copy of the expected order.
 *
 * The preset editor half of this file is gone with the feature (2026-11-29). What
 * replaced it — "remember settings for <model>" in the parameter editor — is covered
 * by `settings-and-params.spec.ts`, because that is where a user meets it.
 */

/**
 * Restore the shared backend and this browser's storage.
 *
 * Every spec talks to one dev backend and a relative reorder left behind would make
 * the next file's sidebar assertions depend on this one. `afterEach` runs even when
 * the test throws (see `ui-scale.spec.ts` for the same pattern).
 */
test.afterEach(async ({ page }) => {
  await page.evaluate(async () => {
    try {
      await fetch('/api/system/config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ nav_order: [] }),
      });
      localStorage.removeItem('lunarshroud_nav_order');
    } catch {
      /* the page may already be closed; nothing to restore then */
    }
  });
});

/**
 * Reset the shared state **before** each test as well as after.
 *
 * `afterEach` alone assumes every preceding test finished; a crash or a timeout skips
 * it, and this suite talks to one backend shared by every spec file. Measured
 * 2026-11-26: with `ui_scale` left at 125% by an earlier file, the taller nav rows
 * changed which items were reachable and this spec failed while passing in isolation.
 *
 * The reset happens through `page.request` (not `page.evaluate`) because it must run
 * before the app boots: an evaluate would need a loaded page, and the page would
 * already have applied the polluted config.
 */
test.beforeEach(async ({ page }) => {
  // A relative URL: `playwright.config.ts` sets `baseURL` to the backend under test, so
  // the request inherits it and no host is assembled here.
  await page.request.put('/api/system/config', {
    data: { nav_order: [], ui_scale: 1, chat_sidebar_width: 0 },
    failOnStatusCode: false,
  });
  await page.addInitScript(() => {
    try {
      localStorage.removeItem('lunarshroud_nav_order');
      localStorage.removeItem('lunarshroud_ui_scale');
      localStorage.removeItem('lunarshroud_sidebar_width');
    } catch {
      /* storage unavailable; nothing to clear */
    }
  });
});

/** The sidebar's rendered destination order, read from the DOM. */
async function sidebarOrder(page: import('@playwright/test').Page): Promise<string[]> {
  return page.evaluate(() =>
    Array.from(document.querySelectorAll('[data-testid^="nav-"][data-testid]:not([data-testid^="nav-menu-"]):not([data-testid^="nav-move-"]):not([data-testid^="nav-pin-"])'))
      .map((node) => (node as HTMLElement).dataset.testid ?? '')
      // Footer controls, not reorderable destinations (only the settings button is excluded).
      .filter((id) => id !== 'nav-settings')
      .map((id) => id.replace(/^nav-/, '')),
  );
}

/** The command palette's destination labels, in list order. */
async function paletteOrder(page: import('@playwright/test').Page): Promise<string[]> {
  await page.keyboard.press('Control+k');
  const palette = page.getByRole('dialog');
  await expect(palette).toBeVisible();
  // Each option is `<span>{label}</span><span>{group}</span>`, so `innerText` is
  // "label\ngroup". The label is the first line.
  const labels = await palette.getByRole('option').allInnerTexts();
  await page.keyboard.press('Escape');
  return labels.map((text) => text.split('\n')[0]?.trim() ?? '');
}

test('the row menu moves a destination, and Ctrl+K lists the same order', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  const before = await sidebarOrder(page);
  /*
    `observability` is the **last** row, so both "move up" and "pin to top" have a
    target. It cannot be a group's first row (`models`): that row renders no
    move-up item, which is exactly the timeout the first version of this edit
    produced. `presets` used to occupy this slot; the feature was removed on
    2026-11-29.

    `knowledge` was added after this list was written (2026-12-06, when the sidebar
    gained a direct knowledge entry — before that the page was reachable only
    through Settings). Kept explicit rather than derived from the DOM, because the
    point of this assertion is that the *default order* is exactly this; a derived
    list would agree with whatever the sidebar happens to render.
  */
  expect(before).toEqual(['chat', 'knowledge', 'tools', 'serving', 'models', 'observability']);

  await page.getByTestId('nav-menu-observability').click();
  await expect(page.getByRole('menu')).toBeVisible();
  await page.getByTestId('nav-move-up-observability').click();

  // The DOM must have changed — not merely a toast or a request.
  await expect.poll(() => sidebarOrder(page), { timeout: 10_000 }).toEqual([
    'chat',
    'knowledge',
    'tools',
    'serving',
    'observability',
    'models',
  ]);

  // `nav-${id}` stays unique: pinning/moving is a reorder, never a duplicate row.
  const duplicates = await page.evaluate(() => {
    const ids = Array.from(document.querySelectorAll('[data-testid]')).map(
      (node) => (node as HTMLElement).dataset.testid ?? '',
    );
    const navIds = ids.filter((id) => /^nav-[a-z]+$/.test(id) && id !== 'nav-settings');
    return navIds.filter((id, index) => navIds.indexOf(id) !== index);
  });
  expect(duplicates, `rendered twice: ${duplicates.join(', ')}`).toEqual([]);

  // The palette reads the same derivation, so it must start the same way. Labels
  // are localized text, so this compares the palette against the sidebar's own
  // label for each id rather than against a hard-coded English list.
  const palette = await paletteOrder(page);
  const expectedLabels = await page.evaluate(() => {
    return Array.from(
      document.querySelectorAll(
        '[data-testid^="nav-"]:not([data-testid^="nav-menu-"]):not([data-testid^="nav-move-"]):not([data-testid^="nav-pin-"]):not([data-testid="nav-settings"])',
      ),
    ).map((node) => (node as HTMLElement).innerText.trim());
  });
  expect(palette.slice(0, expectedLabels.length)).toEqual(expectedLabels);

  // Reset from the same menu and the default order returns.
  await page.getByTestId('nav-menu-observability').click();
  await page.getByTestId('nav-reset-order').click();
  await expect.poll(() => sidebarOrder(page), { timeout: 10_000 }).toEqual(before);

  expect(evidence.consoleErrors, evidence.consoleErrors.join('\n')).toEqual([]);
});

test('the row menu is not clipped by the scrolling nav column', async ({ page }) => {
  /*
    The nav list lives inside `overflow-y-auto`. An absolutely-positioned popup in
    there is clipped at the container's edge: measured with the *last* row's menu
    open, `elementFromPoint` at the "Reset order" item returned a conversation row
    button — the item was visible in the DOM and unclickable in the window. The menu
    is portalled to `<body>` to escape the clip, and this asserts hit-testability
    rather than CSS, because a `z-index`/`overflow` regression shows up here and
    nowhere else.
  */
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  // The bottom-most destination: its menu opens nearest the container's edge.
  await page.getByTestId('nav-menu-observability').click();
  const reset = page.getByTestId('nav-reset-order');
  await expect(reset).toBeVisible();

  const hitTarget = await page.evaluate(() => {
    const node = document.querySelector('[data-testid="nav-reset-order"]');
    if (!node) return 'missing';
    const rect = node.getBoundingClientRect();
    const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
    return (hit as HTMLElement | null)?.dataset.testid ?? hit?.tagName ?? 'none';
  });
  expect(hitTarget, 'the Reset item is covered by another element').toBe('nav-reset-order');

  // Every menu item must be a real button with a menuitem role (the a11y gate tabs
  // through the page; a div-based menu would never be reachable).
  const roles = await page.getByRole('menu').getByRole('menuitem').count();
  expect(roles).toBe(4);

  await page.keyboard.press('Escape');
  await expect(page.getByRole('menu')).toHaveCount(0);
  expect(evidence.consoleErrors, evidence.consoleErrors.join('\n')).toEqual([]);
});

test('the row trigger is keyboard reachable and not invisible when focused', async ({
  page,
}) => {
  /*
    The trigger is hidden until the row is hovered **or focused**. Both halves matter:
    a pointer-only reveal is an affordance a keyboard user cannot find (and the a11y
    gate tabs through every nav destination), while an `opacity: 0` control left in
    the tab order with no visible focus state is worse than absent — the focus ring
    is the only way to know where you are. This asserts the **computed opacity**, not
    the class, because a Tailwind variant that fails to compile leaves the class in
    place and the element invisible.
  */
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  const opacity = () =>
    page.evaluate(() =>
      getComputedStyle(document.querySelector('[data-testid="nav-menu-chat"]')!).opacity,
    );

  expect(await opacity(), 'the trigger is visible before any interaction').toBe('0');

  // Real keyboard path: focus the row, Tab once.
  await page.getByTestId('nav-chat').focus();
  await page.keyboard.press('Tab');
  await expect
    .poll(
      () => page.evaluate(() => document.activeElement?.getAttribute('data-testid')),
      { timeout: 5_000 },
    )
    .toBe('nav-menu-chat');
  await expect.poll(opacity, { timeout: 5_000 }).toBe('1');

  // It must not grow the row: the trigger sits inside `--nav-row-h`.
  const geometry = await page.evaluate(() => {
    const row = document.querySelector('[data-testid="nav-chat"]')!.getBoundingClientRect();
    const trigger = document
      .querySelector('[data-testid="nav-menu-chat"]')!
      .getBoundingClientRect();
    return {
      rowH: Math.round(row.height),
      triggerFits: trigger.top >= row.top - 1 && trigger.bottom <= row.bottom + 1,
    };
  });
  expect(geometry.rowH, 'the row grew to fit the trigger').toBe(30);
  expect(geometry.triggerFits, 'the trigger overflows its row').toBe(true);

  // Escape closes the menu it opened and returns focus to the trigger.
  await page.keyboard.press('Enter');
  await expect(page.getByRole('menu')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('menu')).toHaveCount(0);
  expect(
    await page.evaluate(() => document.activeElement?.getAttribute('data-testid')),
  ).toBe('nav-menu-chat');

  expect(evidence.consoleErrors, evidence.consoleErrors.join('\n')).toEqual([]);
});

test('saving an unrelated setting does not undo a reorder', async ({ page }) => {
  /*
    The settings sheet PUTs its **whole draft**, which is seeded from the
    `['system','config']` query cache. If a reorder writes the config but leaves that
    cache stale, the next "save the theme" writes the old `nav_order` back and the
    reorder disappears — with no error anywhere. This drives exactly that sequence.
  */
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  /*
    Move `models` **down** rather than "pin to top". The shared dev backend keeps
    `nav_order` between runs, so any assertion that assumes a specific starting
    position is order-dependent; "move down" is relative and always has a target
    while the row is not last. `applyNavOrder` orders inside the single sidebar
    group, so the resulting array is the full destination list.
  */
  const priorOrder = await sidebarOrder(page);
  const modelsAt = priorOrder.indexOf('models');
  const target = priorOrder[modelsAt + 1] ?? '';
  expect(target, 'models is already last; cannot move it down').not.toBe('');
  await page.getByTestId('nav-menu-models').click();
  await page.getByTestId('nav-move-down-models').click();
  await expect
    .poll(
      async () => {
        const order = await sidebarOrder(page);
        return order.indexOf('models') === order.indexOf(target) + 1;
      },
      { timeout: 10_000 },
    )
    .toBe(true);
  const reordered = await sidebarOrder(page);

  // Change an unrelated setting and save.
  await page.getByTestId('nav-settings').click();
  const sheet = page.getByRole('dialog');
  await expect(sheet).toBeVisible({ timeout: 10_000 });
  await sheet.getByRole('button', { name: /外观|Appearance/ }).click();
  const saveButton = sheet.getByRole('button', { name: /保存|Save/ });
  // Save only writes a real diff and stays disabled while clean, so make an
  // unrelated appearance change first instead of clicking a clean no-op save.
  const density = sheet.getByTestId('ui-density');
  const currentDensity = await density.inputValue();
  await density.selectOption(currentDensity === 'compact' ? 'comfortable' : 'compact');
  await saveButton.click();
  // Wait for the save to land, then dismiss. Asserting the button's post-save state
  // would be wrong: `save()` sets the draft to null, the tab swaps to its loading gate
  // while the config query refetches, and the Save button legitimately disappears for
  // a moment. The invariant this test is about is the *stored order*, checked below.
  await expect(page.locator('[data-sonner-toast]')).toContainText(/已保存|Settings saved/, {
    timeout: 10_000,
  });
  await page.keyboard.press('Escape');
  await expect(sheet).toBeHidden({ timeout: 10_000 });

  // Both the DOM and the stored config must still hold the reorder.
  expect(await sidebarOrder(page)).toEqual(reordered);
  const stored = await page.evaluate(async () => {
    const response = await fetch('/api/system/config');
    const body = (await response.json()) as { nav_order: string[] };
    return body.nav_order;
  });
  // The reorder must have reached the backend, and the save must not have undone it.
  expect(stored, 'saving an unrelated setting reverted nav_order').toEqual(reordered);

  // Restore density so this spec leaves no cross-test footprint on row heights.
  await page.request.put('/api/system/config', { data: { ui_density: currentDensity } });

  expect(evidence.consoleErrors, evidence.consoleErrors.join('\n')).toEqual([]);
});

test('the stored order comes back after a reload', async ({ page }) => {
  /*
    The store is seeded from `config.nav_order` only when this machine has no local
    value, so this drives the *other* half: a reorder must write the backend, and a
    reload must read it back. Removing the local key models "same config, fresh
    window", which is also what a machine move looks like.
  */
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  await page.getByTestId('nav-menu-observability').click();
  await page.getByTestId('nav-move-up-observability').click();
  await expect.poll(() => sidebarOrder(page), { timeout: 10_000 }).toEqual([
    'chat',
    'knowledge',
    'tools',
    'serving',
    'observability',
    'models',
  ]);
  const moved = await sidebarOrder(page);

  const stored = await page.evaluate(async () => {
    const response = await fetch('/api/system/config');
    const body = (await response.json()) as { nav_order: string[] };
    return body.nav_order;
  });
  expect(stored, 'the reorder never reached the backend').toEqual(moved);

  await page.evaluate(() => localStorage.removeItem('lunarshroud_nav_order'));
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-testid="nav-chat"]', { timeout: 20_000 });

  /*
    **Wait for the hydration effect, not just for the shell.**

    The order is seeded in a `useEffect` that runs once `GET /api/system/config`
    resolves (`App.tsx` → `hydrateLayoutFromConfig`). `waitForSelector('nav-chat')`
    only proves the shell mounted — on a fast machine the config arrives first, so
    the next assertion sees the hydrated order. On CI (measured 2.1 min for the
    suite vs 1.1 min locally) the gap is wide enough that the read landed on the
    **default** order, producing
    `['chat','serving','models','observability']` instead of the stored
    `['chat','serving','observability','models']`.

    Polling is the right shape rather than a fixed sleep: the property under test is
    "eventually the stored order is applied", and a sleep just moves the race.
  */
  await expect
    .poll(() => sidebarOrder(page), { timeout: 15_000 })
    .toEqual(moved);
  expect(evidence.consoleErrors, evidence.consoleErrors.join('\n')).toEqual([]);
});
