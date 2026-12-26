import { expect, test } from '@playwright/test';
import { boot, collectEvidence } from './helpers';

/**
 * Layout widths survive a machine move.
 *
 * `chat_sidebar_width` / `chat_panel_width` have been in `DEFAULT_CONFIG`, range
 * validated and unit-tested since 1.0, with a comment promising the layout follows
 * the user to another machine. Nothing ever **read** them: the settings sheet wrote
 * them and the shell took its width from localStorage only — a write-only setting.
 *
 * This drives the whole loop: seed the config, wipe the local value (the "new
 * machine" state), reload, and the shell must come up at the configured width.
 */
test('a configured sidebar width is used when this machine has no local value', async ({
  page,
}) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  const handle = page.getByRole('separator', { name: /resize|调整/i }).first();
  const measured = () =>
    page.evaluate(() => {
      const separator = document.querySelector('[role="separator"][aria-orientation="vertical"]');
      if (!separator) return 0;
      // The sidebar sits immediately before the handle; its width is the thing the
      // config value controls.
      /* The sidebar is the previous *sibling of kind*: the separator now wraps its
         visible line in a span, and `previousElementSibling` on the separator would
         still land on the nav — but anchoring on the nav's own role keeps this true
         if more chrome is added. */
      const sidebar =
        (separator.previousElementSibling as HTMLElement | null)?.matches('nav') === true
          ? (separator.previousElementSibling as HTMLElement)
          : (document.querySelector('nav[aria-label]') as HTMLElement | null);
      return Math.round(sidebar?.getBoundingClientRect().width ?? 0);
    });

  // Seed a value that differs from the built-in default (272) so passing cannot be
  // explained by the fallback.
  await page.evaluate(async () => {
    await fetch('/api/system/config', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ chat_sidebar_width: 300 }),
    });
  });

  // The "different machine" state: no local layout value.
  await page.evaluate(() => localStorage.removeItem('lunarshroud_sidebar_width'));
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-testid="nav-chat"]', { timeout: 20_000 });

  await expect.poll(measured, { timeout: 10_000 }).toBe(300);
  await expect(handle).toBeVisible();

  // Restore so the shared dev backend is left as it was.
  await page.evaluate(async () => {
    await fetch('/api/system/config', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ chat_sidebar_width: 0 }),
    });
    localStorage.removeItem('lunarshroud_sidebar_width');
  });
});

test('dragging the sidebar handle writes the width back to config', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);
  const handle = page.getByRole('separator', { name: /resize|调整/i }).first();
  const box = await handle.boundingBox();
  expect(box, 'the resize handle has no geometry').not.toBeNull();

  const configured = () =>
    page.evaluate(async () => {
      const response = await fetch('/api/system/config');
      const body = await response.json();
      return Number(body.chat_sidebar_width);
    });

  const before = await configured();

  if (box) {
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.down();
    await page.mouse.move(box.x + 60, box.y + box.height / 2, { steps: 8 });
    await page.mouse.up();
  }

  // The write happens on pointer-up, not per move: a PUT per pointermove would be
  // dozens of requests per drag.
  await expect
    .poll(configured, { timeout: 10_000 })
    .not.toBe(before);

  await page.evaluate(async () => {
    await fetch('/api/system/config', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ chat_sidebar_width: 0 }),
    });
    localStorage.removeItem('lunarshroud_sidebar_width');
  });
});

test('a click on the resize handle persists an integer width, never a fraction', async ({
  page,
}) => {
  /*
    Regression for the 2.2.1 portable boot test: `PUT /api/system/config` answered
    400 and the sidebar width never saved. The value that writer sends is
    `clientX / currentScale()`, which is fractional (264.7249450683594 was the
    actual value in the deployed WebView2 profile), while `validate_config`
    requires an integer. A pointerdown+pointerup without a pointermove persists
    the stored value verbatim, so the very first click on the handle failed too.

    This pins the invariant at the **call site**: the payload `AppShell` writes
    must be an integer, and the save must be accepted.
  */
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  // The fractional value measured in the deployed profile. Seeding it makes the
  // click path (no pointermove) exercise the legacy-value case directly.
  await page.evaluate(() => {
    localStorage.setItem('lunarshroud_sidebar_width', '264.7249450683594');
  });
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-testid="nav-chat"]', { timeout: 20_000 });
  await page.waitForSelector('html[data-hydrated="true"]', { timeout: 20_000 });

  const writes: Array<{ status: number; width: unknown }> = [];
  page.on('response', async (response) => {
    if (
      response.url().includes('/api/system/config') &&
      response.request().method() === 'PUT'
    ) {
      const raw = response.request().postData();
      const body = raw ? (JSON.parse(raw) as Record<string, unknown>) : {};
      writes.push({ status: response.status(), width: body.chat_sidebar_width });
    }
  });

  const handle = page.getByRole('separator', { name: /resize|调整/i }).first();
  const box = await handle.boundingBox();
  expect(box, 'the resize handle has no geometry').not.toBeNull();
  if (box) {
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.down();
    await page.mouse.up();
  }

  await expect.poll(() => writes.length, { timeout: 10_000 }).toBeGreaterThan(0);
  const write = writes.at(-1);
  if (!write) throw new Error('no PUT /api/system/config was observed');
  expect(write.status, `PUT rejected: ${JSON.stringify(write)}`).toBe(200);
  expect(
    Number.isInteger(write.width),
    `chat_sidebar_width must be an integer, got ${String(write.width)}`,
  ).toBe(true);

  const configured = await page.evaluate(async () => {
    const response = await fetch('/api/system/config');
    const body = (await response.json()) as { chat_sidebar_width: number };
    return body.chat_sidebar_width;
  });
  expect(configured).toBe(write.width);

  await page.evaluate(async () => {
    await fetch('/api/system/config', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ chat_sidebar_width: 0 }),
    });
    localStorage.removeItem('lunarshroud_sidebar_width');
  });
});

test('an appearance profile exports and re-imports through the settings sheet', async ({
  page,
}) => {
  /*
    Drives the file round trip a user actually performs. The export is a download and
    the import is a file input, so this intercepts the download and feeds the file
    back through `setInputFiles` — the same bytes in both directions.
  */
  const evidence = collectEvidence(page);
  await boot(page, evidence);
  const sheet = page.getByRole('dialog');
  await page.getByTestId('nav-settings').click();
  await expect(sheet).toBeVisible({ timeout: 10_000 });
  await sheet.getByRole('button', { name: /外观|Appearance/ }).click();

  const downloadPromise = page.waitForEvent('download');
  await sheet.getByTestId('appearance-export').click();
  const download = await downloadPromise;
  const path = await download.path();
  expect(path, 'the export produced no file').not.toBeNull();

  const fs = await import('node:fs/promises');
  const text = await fs.readFile(path as string, 'utf8');
  const profile = JSON.parse(text) as Record<string, unknown>;

  // The profile must carry appearance keys and nothing sensitive.
  expect(Object.keys(profile)).toContain('accent_preset');
  expect(Object.keys(profile)).toContain('font_ui');
  expect(Object.keys(profile)).toContain('wallpaper_visibility');
  expect(profile).not.toHaveProperty('llama_server_path');
  expect(profile).not.toHaveProperty('api_server_key');

  // Import it back with a changed accent. Importing identical bytes onto the
  // current draft would leave the draft clean and Save disabled by design.
  const cfgRes = await page.request.get('/api/system/config');
  const currentAccent = String(((await cfgRes.json()) as Record<string, unknown>).accent_preset ?? 'blue');
  const importedAccent = currentAccent === 'blue' ? 'teal' : 'blue';
  const modifiedProfile = { ...profile, accent_preset: importedAccent };
  const input = sheet.locator('input[type="file"][accept*="json"]').last();
  await input.setInputFiles({
    name: 'appearance-roundtrip.json',
    mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify(modifiedProfile), 'utf-8'),
  });
  const saveButton = sheet.getByRole('button', { name: /保存|Save/ });
  await expect(saveButton).toBeEnabled({ timeout: 10_000 });
  await saveButton.click();
  await expect
    .poll(async () => {
      const res = await page.request.get('/api/system/config');
      return ((await res.json()) as Record<string, unknown>).accent_preset;
    }, { timeout: 10_000 })
    .toBe(importedAccent);
});

/*
  This file flips GLOBAL config keys, and the dev backend is shared across specs.
  Without restoring them, the next run's "before" sample already reads the
  high-contrast ramp, the comparison sees no change, and the test fails while the
  product is fine — measured 2026-11-28: a leftover `high_contrast: true` made this
  very test red on the following run.
*/
test.afterEach(async ({ request }) => {
  await request.put('/api/system/config', { data: { high_contrast: false } });
});

test('high contrast raises real text contrast rather than only the attribute', async ({
  page,
}) => {
  /*
    Reads the resolved colour of a real element and computes the ratio against its
    surface. Asserting `data-contrast` alone would pass even if the CSS block never
    matched — the same hole that let `--z-dropdown` ship (class present, declaration
    invalid).
  */
  const evidence = collectEvidence(page);
  // Start from the shipped default: an earlier run may have left the flag on, in
  // which case `before` would already be the high-contrast ramp.
  await page.request.put('/api/system/config', { data: { high_contrast: false } });
  await boot(page, evidence);

  const sample = () =>
    page.evaluate(() => {
      /*
        The status bar itself: it carries tertiary text on every page, and it has
        a stable test id. The previous version looked for a `status-hint` element
        that never existed and fell back to "the first <p> on the page" — which
        made this assertion depend on whatever paragraph happened to render first
        (measured: removing the sidebar's group headings changed which element was
        sampled, and the colour comparison then read the same node twice).
      */
      /*
        The status bar's own text node. `--text-tertiary` is declared on the footer,
        so the footer's computed `color` is where a token override shows up; the
        spans inherit it. Sampling a descendant would read the *inherited* value,
        which is the same number before and after the override — that is why the
        first version compared a node with itself.
      */
      const node = document.querySelector('[data-testid="status-bar"]');
      if (!node) return null;
      const style = getComputedStyle(node);
      return { color: style.color, background: getComputedStyle(document.body).backgroundColor };
    });

  const before = await sample();
  expect(before).not.toBeNull();

  await page.evaluate(async () => {
    await fetch('/api/system/config', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ high_contrast: true }),
    });
  });
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-testid="nav-chat"]', { timeout: 20_000 });

  /*
    Wait for the **attribute**, not just the shell. The contrast tokens only apply
    once the config query resolves and `App` sets `data-contrast`; sampling before
    that reads the default ramp and the comparison silently fails with "the colour
    did not change". This is the same class of mistake the test was written to
    catch (state asserted from the wrong moment).
  */
  await expect
    .poll(() => page.evaluate(() => document.documentElement.dataset.contrast ?? ''))
    .toBe('high');

  const after = await sample();
  expect(after).not.toBeNull();
  // The computed colour must change; "attribute set" alone is not evidence.
  expect(after?.color).not.toBe(before?.color);

  await page.evaluate(async () => {
    await fetch('/api/system/config', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ high_contrast: false }),
    });
  });
});

test('the configured inspector width reaches the rendered panel', async ({ page }) => {
  /*
    `chat_panel_width` was a three-way break: the config key existed, the store had
    `inspectorWidth` (whose setter nothing called), and the panel read a CSS token.
    Hydration alone would move the value into the store and still change nothing on
    screen — which is why this asserts **geometry**, not state.
  */
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  await page.evaluate(async () => {
    await fetch('/api/system/config', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ chat_panel_width: 360 }),
    });
    localStorage.removeItem('lunarshroud_inspector_width');
  });
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-testid="nav-chat"]', { timeout: 20_000 });

  // Open the inspector from the toolbar.
  await page.getByRole('button', { name: /检查器|Inspector/ }).first().click();
  const panel = page.getByTestId('chat-inspector');
  await expect(panel).toBeVisible({ timeout: 10_000 });

  const width = () =>
    page.evaluate(() =>
      Math.round(
        document.querySelector('[data-testid="chat-inspector"]')?.getBoundingClientRect()
          .width ?? 0,
      ),
    );
  await expect.poll(width, { timeout: 10_000 }).toBe(360);

  await page.evaluate(async () => {
    await fetch('/api/system/config', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ chat_panel_width: 0 }),
    });
    localStorage.removeItem('lunarshroud_inspector_width');
  });
});
