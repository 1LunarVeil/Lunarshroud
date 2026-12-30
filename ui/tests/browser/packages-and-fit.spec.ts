import { expect, test } from '@playwright/test';
import { collectEvidence, boot } from './helpers';

/**
 * Integration packages and the memory-fit preview, against the **real** backend.
 *
 * Both features are reports about the machine: which entry points a build
 * directory ships, and what the engine's own fitter would choose right now. A
 * stubbed reply would prove only that the page can render a literal, so the
 * assertions here read the API's own answer and the geometry of the rendered
 * result (AGENTS §6.10).
 *
 * The build directory comes from `LUNARSHROUD_TEST_LLAMA_BUILD`; without it the
 * package spec still runs against whatever this dev backend was pointed at, and
 * the preview spec skips with its reason.
 */

/** The build output directory under test, if the environment names one. */
const BUILD_DIR = process.env.LUNARSHROUD_TEST_LLAMA_BUILD || '';

/** A model file to ask the fitter about. */
const MODEL = process.env.LUNARSHROUD_TEST_MODEL || '';

async function api<T>(page: import('@playwright/test').Page, path: string, init?: RequestInit) {
  return page.evaluate(
    async ({ path, init }) => {
      const response = await fetch(path, init);
      return { status: response.status, body: (await response.json()) as unknown };
    },
    { path, init },
  ) as Promise<{ status: number; body: T }>;
}

test('the package report separates the tools the launcher runs from the ones it found', async ({
  page,
}) => {
  test.skip(!BUILD_DIR, 'set LUNARSHROUD_TEST_LLAMA_BUILD to the build/bin under test');
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  // Detect only: the panel's read-only path. No record is written.
  const detected = await api<{
    ready: boolean;
    capabilities: string[];
    interfaces: Array<{ name: string; status: string }>;
    gaps: Array<{ category: string; resolution?: string }>;
  }>(page, '/api/packages/detect', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ path: BUILD_DIR }),
  });
  expect(detected.status).toBe(200);
  const wired = detected.body.interfaces.filter((row) => row.status === 'wired').map((row) => row.name);
  const registered = detected.body.interfaces
    .filter((row) => row.status === 'registered')
    .map((row) => row.name);
  // The build this suite runs against ships the server closure and the fitter.
  expect(wired, JSON.stringify(detected.body.interfaces)).toEqual(
    expect.arrayContaining(['chat', 'fit-params']),
  );
  // Every row is one of the two states, and every row is a capability it reports.
  expect(new Set([...wired, ...registered])).toEqual(new Set(detected.body.capabilities));

  // The same report reaches the page: the panel renders both lines, and the
  // "connected" one names the fit preview.
  await page.getByTestId('nav-settings').click();
  await page.getByTestId('settings-tab-system').click();
  const panel = page.getByRole('heading', { name: /llama\.cpp 集成包|llama\.cpp integration packages/ });
  await expect(panel).toBeVisible({ timeout: 10_000 });

  await page.getByPlaceholder(/选择构建产物目录|Build output directory/).fill(BUILD_DIR);
  await page.getByRole('button', { name: /^识别$|^Detect$/ }).click();
  const report = page.getByTestId('package-detected');
  await expect(report).toBeVisible({ timeout: 60_000 });
  const interfaces = page.getByTestId('package-interfaces');
  await expect(interfaces).toBeVisible();
  await expect(interfaces.locator('[data-status="wired"]')).toContainText(
    /显存适配预演|Memory-fit preview/,
  );
  if (registered.length) {
    await expect(interfaces.locator('[data-status="registered"]')).toBeVisible();
  }
  // Real geometry: the list must be inside the panel's box, not overflowing it.
  const geometry = await page.evaluate(() => {
    const list = document.querySelector('[data-testid="package-interfaces"]');
    const box = document.querySelector('[data-testid="package-detected"]');
    if (!list || !box) return null;
    const a = list.getBoundingClientRect();
    const b = box.getBoundingClientRect();
    return { listRight: a.right, boxRight: b.right, listHeight: a.height };
  });
  expect(geometry, 'the interface list did not render').not.toBeNull();
  expect(geometry!.listRight).toBeLessThanOrEqual(geometry!.boxRight + 1);
  expect(geometry!.listHeight).toBeGreaterThan(0);

  expect(evidence.consoleErrors, JSON.stringify(evidence.consoleErrors, null, 2)).toEqual([]);
});

test('the fit preview asks the engine and writes the answer into the form', async ({ page }) => {
  test.skip(!BUILD_DIR, 'set LUNARSHROUD_TEST_LLAMA_BUILD to the build/bin under test');
  test.skip(!MODEL, 'set LUNARSHROUD_TEST_MODEL to a .gguf the fitter can read');
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  // Point the launcher at this build, so the editor's runtime and the fitter are
  // the same one. Restored afterwards: this suite shares one backend.
  const original = await api<{ llama_server_path?: string }>(page, '/api/system/config');
  const serverPath = `${BUILD_DIR.replace(/[\\/]$/, '')}\\llama-server.exe`;
  try {
    const saved = await api(page, '/api/system/config', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ llama_server_path: serverPath }),
    });
    expect(saved.status, JSON.stringify(saved.body)).toBe(200);
    /*
      Saving a path only **registers** it; the probe is a separate explicit action
      (a save must not spawn a child behind the user's back). Until it has run the
      profile is `unprobed`, the schema returns no parameters, and the editor has
      nothing to render — so probe first, exactly as the page's own repair button
      does.
    */
    const runtimes = await api<{ runtimes: Array<{ id: string; executable_path: string }> }>(
      page,
      '/api/runtimes',
    );
    const profile = runtimes.body.runtimes.find((row) =>
      row.executable_path.toLowerCase().endsWith('llama-server.exe'),
    );
    expect(profile, 'the saved path did not register a runtime').toBeTruthy();
    const probed = await api(page, `/api/runtimes/${profile!.id}/probe`, { method: 'POST' });
    expect(probed.status, JSON.stringify(probed.body)).toBe(200);
    expect((probed.body as { status?: string }).status).toBe('ok');

    await page.keyboard.press('Control+k');
  await page.locator('input[aria-controls="command-list"]').fill('Load model');
    await page.keyboard.press('Enter');
    await expect(page.getByTestId('params-dialog')).toBeVisible({ timeout: 20_000 });

    // The model path is the dialog's own picker.
    const modelInput = page.locator('#param-model-path');
    await modelInput.fill(MODEL);
    // The preview block appears under the two core rows, in the default view.
    const block = page.getByTestId('fit-preview');
    await expect(block).toBeVisible({ timeout: 10_000 });

    await page.getByTestId('fit-preview-run').click();
    // Two real runs of llama-fit-params (unpinned, then with a memory report).
    const answer = page.getByTestId('fit-preview-answer');
    await expect(answer).toBeVisible({ timeout: 120_000 });
    const answerText = (await answer.textContent()) ?? '';
    expect(answerText).toMatch(/上下文|context/);

    // Write it back: the two core inputs must carry the engine's numbers.
    const readBack = async () => ({
      ctx: await page.locator('#param-ctx_size').inputValue(),
      layers: await page.locator('#param-n_gpu_layers').inputValue(),
    });
    const before = await readBack();
    await page.getByTestId('fit-preview-apply').click();
    await expect
      .poll(readBack, { timeout: 5_000 })
      .not.toEqual(before);
    const after = await readBack();
    expect(Number(after.ctx)).toBeGreaterThan(0);
    expect(after.ctx).toMatch(/^\d+$/);
    expect(after.layers).toMatch(/^-?\d+$/);
    // The answer the page shows is what the form now holds.
    expect(answerText).toContain(Number(after.ctx).toLocaleString());
  } finally {
    await api(page, '/api/system/config', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ llama_server_path: String(original.body.llama_server_path ?? '') }),
    });
  }

  expect(evidence.consoleErrors, JSON.stringify(evidence.consoleErrors, null, 2)).toEqual([]);
});
