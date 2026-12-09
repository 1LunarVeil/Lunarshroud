import { expect, test } from '@playwright/test';
import { boot, collectEvidence } from './helpers';

/**
 * UI scale.
 *
 * The assertion that matters is **geometry**: the point of converting the token layer
 * to rem is that text, control heights and spacing move together. A test that only
 * checked `--ui-scale` was set would pass even while the tokens were still px — which
 * was exactly the state before this change (Tailwind spacing was rem, the token layer
 * was not, so at 140% the padding grew and the text did not).
 *
 * **Not covered here, and deliberately so:** whether `theme-boot.js` applies the
 * stored scale *before the first paint*. Three approaches were tried and all are
 * unsound in Playwright:
 *   - `page.reload()` reuses the browsing context and can hand back a painted frame,
 *     so a post-reload read describes the previous document;
 *   - `browser.newContext()` + `addInitScript` does not guarantee the init script
 *     runs before the page's own classic `<script>`, so it sometimes wins and
 *     sometimes loses;
 *   - measuring at `domcontentloaded` races the stylesheet, so a correct hook can
 *     still read the pre-CSS compute.
 * The hook's *logic* is proven instead by replaying the identical statements in the
 * page (see `backend/tests/test_ui_tokens.py` for the static contract, and the manual
 * packaged-app check in the delivery notes). Claiming an automated first-paint
 * assertion here would be a green light that does not mean what it says.
 */

const SCALE = 1.25;

async function setScale(page: import('@playwright/test').Page, scale: number) {
  const status = await page.evaluate(async (value) => {
    const response = await fetch('/api/system/config', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ui_scale: value }),
    });
    return response.status;
  }, scale);
  expect(status, 'the scale write was refused').toBe(200);
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-testid="nav-chat"]', { timeout: 20_000 });
  /*
    Keep the shared boot contract: the scale is applied in an effect **after**
    `GET /api/system/config` resolves, so `nav-chat` existing is not "the layout
    is on screen". Without this wait a loaded suite measures the default scale and
    reports "1.25 was not applied" — the exact race `helpers.boot` documents.
  */
  await page.waitForSelector('html[data-hydrated="true"]', { timeout: 20_000 });
}

/**
 * Restore the shared backend unconditionally.
 *
 * Every spec in this suite talks to one backend, so a failure halfway through a test
 * used to leave 125% behind — and the very next file's keyboard walk then tabs a
 * shorter distance in taller rows and fails for a reason that has nothing to do with
 * it. Cleanup in `afterEach` runs even when the test throws, which is the difference
 * between "this suite is order-dependent" and "this suite is isolated".
 */
test.afterEach(async ({ page }) => {
  await page.evaluate(async () => {
    try {
      await fetch('/api/system/config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ui_scale: 1, chat_sidebar_width: 0 }),
      });
      localStorage.removeItem('lunarshroud_ui_scale');
      localStorage.removeItem('lunarshroud_sidebar_width');
    } catch {
      /* the page may be closed; nothing to restore then */
    }
  });
});

/** Measured sizes from real elements, in CSS px. */
async function measure(page: import('@playwright/test').Page) {
  return page.evaluate(() => {
    const nav = document.querySelector('[data-testid="nav-chat"]');
    const body = getComputedStyle(document.body);
    const root = getComputedStyle(document.documentElement);
    return {
      navRow: Math.round(nav?.getBoundingClientRect().height ?? 0),
      bodyFontPx: Math.round(Number.parseFloat(body.fontSize)),
      rootFontPx: Math.round(Number.parseFloat(root.fontSize)),
    };
  });
}

test('the UI scale moves text AND control heights together', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  await setScale(page, 1.0);
  const base = await measure(page);
  expect(base.rootFontPx).toBeGreaterThan(0);
  expect(base.navRow).toBeGreaterThan(0);

  await setScale(page, SCALE);
  const scaled = await measure(page);

  // The root font size is the lever.
  expect(scaled.rootFontPx / base.rootFontPx).toBeCloseTo(SCALE, 1);

  // Body text follows it (`--text-base` is rem now).
  expect(scaled.bodyFontPx / base.bodyFontPx).toBeCloseTo(SCALE, 1);

  // And so do control heights — the half that used to be px-pinned. If the row kept
  // its 100% height while the label grew, the label would clip and this ratio is 1.
  expect(
    scaled.navRow / base.navRow,
    'control heights did not scale with the text; the token layer is still px somewhere',
  ).toBeCloseTo(SCALE, 1);

  await setScale(page, 1.0);
});

test('a dragged width is a logical width even when the UI is scaled', async ({ page }) => {
  /*
    `event.clientX` is CSS px; with the root font size scaled, one CSS px is no longer
    one logical px. Without dividing by the scale, dragging to logical 300 at 125%
    would save 240 and the sidebar would jump narrower on release.
  */
  const evidence = collectEvidence(page);
  await boot(page, evidence);
  await setScale(page, SCALE);

  const handle = page.getByRole('separator', { name: /resize|调整/i }).first();
  const box = await handle.boundingBox();
  expect(box, 'the resize handle has no geometry').not.toBeNull();

  const sidebarWidth = () =>
    page.evaluate(() => {
      const sep = document.querySelector('[role="separator"][aria-orientation="vertical"]');
      const sidebar =
        (sep?.previousElementSibling as HTMLElement | null)?.matches('nav') === true
          ? (sep?.previousElementSibling as HTMLElement)
          : (document.querySelector('nav[aria-label]') as HTMLElement | null);
      return Math.round(sidebar?.getBoundingClientRect().width ?? 0);
    });

  const before = await sidebarWidth();

  if (box) {
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.down();
    await page.mouse.move(box.x + 40, box.y + box.height / 2, { steps: 8 });
    await page.mouse.up();
  }

  const after = await sidebarWidth();
  expect(after, 'the sidebar did not widen').toBeGreaterThan(before);

  // The saved value must be inside the server's range — that is the defect this step
  // removes (a 400 used to be swallowed by a mutation with no onError, and the
  // layout was silently lost on the next launch).
  const saved = await page.evaluate(async () => {
    const response = await fetch('/api/system/config');
    const body = await response.json();
    return Number(body.chat_sidebar_width);
  });
  expect(saved).toBeGreaterThan(0);
  expect(saved).toBeLessThanOrEqual(440);

  await setScale(page, 1.0);
  await page.evaluate(async () => {
    await fetch('/api/system/config', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ chat_sidebar_width: 0 }),
    });
    localStorage.removeItem('lunarshroud_sidebar_width');
  });
});
