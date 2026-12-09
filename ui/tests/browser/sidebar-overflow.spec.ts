import { expect, test } from '@playwright/test';
import { boot, collectEvidence } from './helpers';

/**
 * The sidebar must survive a real amount of history.
 *
 * `#sidebar-list-slot` was `shrink-0`, so the conversation list could grow the column
 * without bound. The reported symptom (20 conversations → slot 723px, nav 16px, footer
 * under the status bar) **could not be reproduced at 24 conversations in an 860px
 * window** — the list still fit. So this test asserts the property that actually
 * matters and that the fix guarantees, rather than a number I could not observe:
 *
 * - the footer button is inside the viewport and is the topmost element at its centre
 *   (`elementFromPoint`), and
 * - the conversation list is confined to a share of the sidebar instead of dictating
 *   the column height.
 *
 * The second assertion is what distinguishes `basis-3/5` from `shrink-0`: with the old
 * class the slot's height tracks its content; with the fix it is capped by the column.
 * Measured 2026-11-26: nav scroll area 147px, slot capped, footer at bottom 441 of 860.
 */
test('the sidebar footer stays clickable with many conversations', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  /*
    Seed enough conversations to overflow the sidebar.

    **Clear first.** The dev backend is shared by every spec, and previous runs had
    accumulated all 500 conversations the store allows — so the seed itself started
    answering `400 conversation limit reached` and the failure surfaced as "seeding
    failed", not as anything about the layout. A test that seeds must own the state
    it seeds into.

    40 rather than 24: the nav lost four rows (group headings removed,
    knowledge/tools moved to Settings), so the list share grew and 24 no longer
    overflowed it.
  */
  const cleared = await page.request.post('/api/chats/clear');
  expect(cleared.ok(), await cleared.text()).toBe(true);
  const status = await page.evaluate(async () => {
    for (let index = 0; index < 40; index += 1) {
      const response = await fetch('/api/chats', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: `seed-${index}` }),
      });
      if (response.status >= 400) return `${index}: HTTP ${response.status}`;
    }
    return 'ok';
  });
  expect(status, 'seeding conversations failed').toBe('ok');

  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-testid="nav-chat"]', { timeout: 20_000 });
  // The conversation list lives behind a portal that the Chat page fills in.
  await page.waitForSelector('#sidebar-list-slot [data-testid^="conversation-"]', {
    timeout: 20_000,
  });
  /*
    Wait until the *whole* seed has painted. Waiting for the first row only was a
    race: under a loaded suite the geometry below ran while one row existed, so
    `slotContent` was 104px and the test accused the layout of not overflowing.
    Poll the property under test instead of sampling it once.
  */
  await expect
    .poll(
      () =>
        page.evaluate(() => {
          const slot = document.getElementById('sidebar-list-slot');
          if (!slot) return 0;
          const inner = slot.querySelector('.overflow-y-auto') as HTMLElement | null;
          const content = inner ? inner.scrollHeight : slot.scrollHeight;
          return content - slot.getBoundingClientRect().height;
        }),
      { timeout: 20_000 },
    )
    .toBeGreaterThan(0);

  // Read real geometry, not text: the footer must be inside the viewport and the
  // point at its centre must actually belong to it.
  //
  // The nav area is the **scroll container** the rows live in, not one row. An
  // earlier version measured `nav-chat`'s own height (30px, correct for a single row)
  // and reported "the nav area was squeezed away" while the area was fine — the
  // assertion was pointed at the wrong element.
  const geometry = await page.evaluate(() => {
    const settings = document.querySelector('[data-testid="nav-settings"]');
    const row = document.querySelector('[data-testid="nav-chat"]');
    const slot = document.getElementById('sidebar-list-slot');
    if (!settings || !row || !slot) return null;
    /*
      Walk up to the **scroll container** by capability, not by a fixed depth.
      `button → li → ul → div(group) → scroller` is four levels, so the old
      three-level walk measured a single group (51px) and reported the nav as
      squeezed. A layout that gains or loses a wrapper must not silently retarget
      this measurement.
    */
    /*
      Walk up to the nav's scroll container by its own attributes, not by
      "whichever ancestor currently overflows". The overflow-based walk returned
      `null` as soon as the container happened to fit (measured: -1 px), which the
      assertion then reported as "the nav was squeezed away" — a wrong diagnosis
      produced by the measurement, not by the layout.
    */
    let scroller: HTMLElement | null = row as HTMLElement | null;
    while (scroller && scroller !== document.body) {
      const cls = scroller.className;
      if (typeof cls === 'string' && cls.includes('overflow-y-auto')) break;
      scroller = scroller.parentElement;
    }
    if (scroller === document.body) scroller = null;
    const settingsBox = settings.getBoundingClientRect();
    const centre = {
      x: settingsBox.left + settingsBox.width / 2,
      y: settingsBox.top + settingsBox.height / 2,
    };
    const hit = document.elementFromPoint(centre.x, centre.y);
    return {
      viewport: window.innerHeight,
      settingsBottom: Math.round(settingsBox.bottom),
      settingsHeight: Math.round(settingsBox.height),
      navAreaHeight: scroller
        ? Math.round(scroller.getBoundingClientRect().height)
        : -1,
      /*
        Measure the element that actually scrolls inside the slot.

        `#sidebar-list-slot` is an `overflow-hidden` *share* of the column; the
        conversation list it portals into has its own `overflow-y-auto` box. Asking
        the slot for `scrollHeight` compared a clipping box against itself
        (measured 417 == 417) and the test concluded "the seed did not overflow",
        while the inner list was scrolling correctly.
      */
      slotHeight: Math.round(slot.getBoundingClientRect().height),
      slotContent: (() => {
        const inner = slot.querySelector('.overflow-y-auto') as HTMLElement | null;
        return inner ? inner.scrollHeight : slot.scrollHeight;
      })(),
      hitIsSettings: Boolean(hit && settings.contains(hit)),
      hitTag: hit ? `${hit.tagName}.${String(hit.className).slice(0, 60)}` : 'null',
    };
  });

  expect(geometry, 'the sidebar did not render').not.toBeNull();
  expect(geometry!.settingsHeight, 'the footer button collapsed').toBeGreaterThan(20);
  expect(
    geometry!.settingsBottom,
    'the footer sits below the viewport, so it cannot be clicked',
  ).toBeLessThanOrEqual(geometry!.viewport + 1);
  expect(
    geometry!.hitIsSettings,
    `something else covers the footer button (hit ${geometry!.hitTag})`,
  ).toBe(true);
  // The slot has more content than it shows — i.e. it scrolls inside a share of the
  // column instead of growing the column. With `shrink-0` these two are equal and the
  // whole sidebar stretches, which is what pushed the footer off-screen at scale.
  expect(
    geometry!.slotContent,
    'the seeded conversations did not overflow the list, so this test proves nothing',
  ).toBeGreaterThan(geometry!.slotHeight);
  expect(
    geometry!.navAreaHeight,
    'the nav area was squeezed below a few rows',
  ).toBeGreaterThan(90);

  await expect(page.getByTestId('nav-settings')).toBeVisible();
});
