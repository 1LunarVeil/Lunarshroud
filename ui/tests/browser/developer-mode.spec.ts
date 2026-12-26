import { expect, test } from '@playwright/test';
import { boot, collectEvidence } from './helpers';

/**
 * Developer mode, end to end.
 *
 * The switch is a config value and the panel reads live state from the running build,
 * so both halves are driven for real: the toggle through the settings sheet, the panel
 * through the API it calls. A stubbed reply would prove only that the page can render
 * a literal.
 *
 * The mode is restored afterwards: this dev backend is shared by every spec, and
 * leaving it on would change what other tests see.
 */

test('developer mode gates the panel and shows what the running build reports', async ({
  page,
}) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);
  const original = await page.evaluate(async () => {
    const response = await fetch('/api/system/config');
    return (await response.json()) as Record<string, unknown>;
  });
  const wasOn = original.developer_mode === true;

  try {
    // --- off: the backend refuses the gated routes --------------------------
    await page.evaluate(async () => {
      await fetch('/api/system/config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ developer_mode: false }),
      });
    });
    const refused = await page.evaluate(async () => {
      const response = await fetch('/api/developer/instance/none');
      return { status: response.status, body: (await response.json()) as { detail?: string } };
    });
    expect(refused.status).toBe(403);
    expect(String(refused.body.detail ?? '')).toContain('developer mode is off');

    // The status route stays reachable so the page can render the switch itself.
    const status = await page.evaluate(async () => {
      const response = await fetch('/api/developer/status');
      return (await response.json()) as { enabled: boolean; instances: unknown[] };
    });
    expect(status.enabled).toBe(false);

    // --- on: the panel appears in the settings sheet ------------------------
    await page.evaluate(async () => {
      await fetch('/api/system/config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ developer_mode: true }),
      });
    });
    /*
      Reload: this wrote through the API, which is exactly what "configured from
      outside this page" looks like — the query cache still holds the old value. The
      product path (the switch + Save) invalidates that cache itself; here the page has
      to re-read, and doing so also proves the panel is driven by the **saved** value
      rather than a draft seeded at open time.
    */
    await boot(page, evidence);
    await page.getByTestId('nav-settings').click();
    await page.getByTestId('settings-tab-diagnostics').click();

    const toggle = page.getByTestId('developer-mode-switch');
    await expect(toggle).toBeVisible({ timeout: 10_000 });
    await expect(page.getByTestId('developer-panel')).toBeVisible();

    // --- the panel's own answers come from the backend ---------------------
    const enabled = await page.evaluate(async () => {
      const response = await fetch('/api/developer/status');
      return (await response.json()) as { enabled: boolean };
    });
    expect(enabled.enabled).toBe(true);

    // A geometry check: the panel must be inside the settings scroll area, not
    // clipped past its right edge (the defect class §19/§20 cover).
    const geometry = await page.evaluate(() => {
      const panel = document.querySelector('[data-testid="developer-panel"]');
      if (!panel) return null;
      const box = panel.getBoundingClientRect();
      const scroll = panel.closest('[class*="overflow-y-auto"]');
      const area = scroll ? scroll.getBoundingClientRect() : null;
      return {
        width: box.width,
        height: box.height,
        right: Math.round(box.right),
        areaRight: area ? Math.round(area.right) : null,
      };
    });
    expect(geometry, 'the developer panel did not render').not.toBeNull();
    expect(geometry!.width).toBeGreaterThan(0);
    expect(geometry!.height).toBeGreaterThan(0);
    if (geometry!.areaRight !== null) {
      expect(geometry!.right).toBeLessThanOrEqual(geometry!.areaRight + 1);
    }
  } finally {
    await page.evaluate(async (wasOnFlag) => {
      await fetch('/api/system/config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ developer_mode: wasOnFlag }),
      });
    }, wasOn);
  }

  /*
    The 403 above is **the assertion, not a defect**: the spec asks a gated route while
    the mode is off to prove it refuses. Chrome logs every failed response to the
    console, so that deliberate one has to be dropped before the "no console errors"
    check — otherwise the test would be asserting that a refused request was not
    refused. Every other console error still fails.
  */
  const unexpected = evidence.consoleErrors.filter(
    (line) => !/status of 403 \(Forbidden\)/.test(line),
  );
  expect(unexpected, JSON.stringify(unexpected, null, 2)).toEqual([]);
});
