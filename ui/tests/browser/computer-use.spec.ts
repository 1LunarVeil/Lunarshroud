import { expect, test } from '@playwright/test';
import { boot, collectEvidence } from './helpers';

/**
 * Computer use, at the HTTP edge.
 *
 * The policy has 38 unit tests; these assert the two states a user can actually see:
 * off means 403 everywhere and no panel, on without a driver means a stated reason
 * rather than a silent failure.
 */
/*
  This suite flips a GLOBAL config key, and a mid-test failure would otherwise
  leak `computer_use_enabled: true` into every later spec on the shared backend
  (measured: the next run's first test saw `enabled: true` and cascaded three
  failures). Restoring in afterEach — not at the end of the last test — is what
  makes the suite order-independent even when a test fails (AGENTS §6.9).
*/
test.afterEach(async ({ page }) => {
  /*
    **`page.request`, not a bare `fetch`** (fixed 2026-11-30, after CI went red).

    Two defects, both invisible locally:

    1. The URL was hardcoded to `127.0.0.1:17521` — the port this developer happens
       to run the dev backend on. CI uses **17520**, so the restore call answered
       `ECONNREFUSED` there. A spec that writes global config must follow
       `LUNARSHROUD_TEST_URL` (AGENTS §6.9), never a machine-local port.
    2. A bare `fetch` from Node carries **no session token**, so even on the right
       port this PUT would be rejected with 401 and the restore would silently not
       happen — which is the exact leak this `afterEach` exists to prevent.

    `page.request` inherits `baseURL` from `playwright.config.ts` and the auth the
    page context uses, so both problems go away.
  */
  await page.request.put('/api/system/config', {
    data: { computer_use_enabled: false },
  });
});

test('computer-use routes are 403 while the feature is off', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  const result = await page.evaluate(async () => {
    const status = await (await fetch('/api/computer/status')).json();
    const capture = await fetch('/api/computer/capture', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    });
    const act = await fetch('/api/computer/act', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: { kind: 'click', x: 1, y: 1 }, approved: true }),
    });
    return {
      enabled: (status as { enabled: boolean }).enabled,
      captureStatus: capture.status,
      actStatus: act.status,
    };
  });

  expect(result.enabled).toBe(false);
  // 403, not 404 and not 500: the route exists and refuses.
  expect(result.captureStatus).toBe(403);
  expect(result.actStatus).toBe(403);
});

test('the panel stays hidden until the switch is on', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);
  await page.getByTestId('nav-settings').click();
  await page.getByTestId('settings-tab-security').click();

  // The switch is in Security, not beside chat preferences.
  await expect(page.locator('#settings-computer-enabled')).toBeVisible();
  await expect(page.getByTestId('computer-capture')).toHaveCount(0);
});

test('the captured-monitor field sits with the computer-use controls', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);
  await page.getByTestId('nav-settings').click();
  await page.getByTestId('settings-tab-security').click();

  // Flip the draft switch (no save): the panel only renders while it is on, and
  // this avoids racing the settings query's 60 s stale time after an out-of-band
  // API write. `afterEach` restores the backend key.
  await page.locator('#settings-computer-enabled').click();

  const monitor = page.locator('#settings-computer-monitor');
  await expect(monitor).toBeVisible();
  // The field carries the range `validate_config` enforces, so the UI cannot
  // produce a value the backend refuses.
  await expect(monitor).toHaveAttribute('min', '0');
  await expect(monitor).toHaveAttribute('max', '15');
});

test('an enabled feature with no driver says so instead of failing silently', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  // Turn it on through the API, then look at what the panel reports.
  const status = await page.evaluate(async () => {
    await fetch('/api/system/config', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ computer_use_enabled: true }),
    });
    const response = await fetch('/api/computer/status');
    return (await response.json()) as { enabled: boolean; driver: boolean };
  });
  expect(status.enabled).toBe(true);
  /*
    Whether a screen driver exists is a fact about the MACHINE, not the build:
    a maintainer's desktop session registers the Win32 driver fine, while a
    headless runner does not (§6.9 — machine-dependent inputs cannot be
    hard-coded). What the product owes the user in both cases is the same:
    the panel states the truth, and the capture route never 500s.
  */
  if (status.driver) {
    /*
      A driver exists here: the capture attempt takes a real frame, and the
      foreground process decides the rest — an allow-listed app returns 200,
      anything else (the test runner's own terminal, typically) is refused with
      a 403 that names the process. Both are correct refusals-or-consents;
      neither may be a 500.
    */
    const capture = await page.evaluate(async () => {
      const response = await fetch('/api/computer/capture', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      });
      return { status: response.status, body: await response.json() };
    });
    expect([200, 400, 403]).toContain(capture.status);
    if (capture.status !== 200) {
      // A refusal names its reason: the allow-list, or a capture failure
      // (AGENTS §2.39 — never a bare 500).
      expect(String(capture.body.detail)).toMatch(/allow-list|never-touch|capture/i);
    }
  } else {
    const capture = await page.evaluate(async () => {
      const response = await fetch('/api/computer/capture', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      });
      return { status: response.status, body: await response.json() };
    });
    // 503 naming the reason, never 500 and never an empty image.
    expect(capture.status).toBe(503);
    expect(String(capture.body.detail)).toMatch(/no screen driver/i);
  }

  // Put it back so later specs see the shipped default.
  await page.evaluate(async () => {
    await fetch('/api/system/config', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ computer_use_enabled: false }),
    });
  });
});
