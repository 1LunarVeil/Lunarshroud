import { readFileSync } from 'node:fs';
import path from 'node:path';
import { expect, test } from '@playwright/test';
import { boot, collectEvidence } from './helpers';

/**
 * The three defects reported against 2.0.0, driven through a real browser.
 *
 * None of these could be caught by the unit suite:
 *
 * - The Developer tab crashed **only when the tab was clicked**, because that is
 *   when `DiagnosticsTab` mounts and calls `.map` on an object. A unit test of the
 *   type would have agreed with the code, because the type was the lie.
 * - The path fields had no picker at all — an absence, not a wrong value.
 * - The parameter page's density is a rendered property; counting source lines
 *   says nothing about how much a user has to scroll.
 *
 * The settings sheet is a dialog opened from the sidebar footer, and the params page
 * is a secondary route with no sidebar entry, so both are driven by clicking rather
 * than through `goTo()`.
 */

async function openSettings(page: import('@playwright/test').Page) {
  await page.getByTestId('nav-settings').click();
  const sheet = page.getByRole('dialog');
  await expect(sheet).toBeVisible({ timeout: 10_000 });
  return sheet;
}

test('the Developer tab renders storage and paths instead of crashing', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);
  const sheet = await openSettings(page);

  // Clicking the tab is what mounts the component that used to throw.
  await sheet.getByRole('button', { name: /开发者|Developer/ }).click();

  // The app-level boundary renders this on any uncaught render error.
  await expect(page.getByTestId('app-crash')).toHaveCount(0);

  // The storage block must list the three databases by label, with real paths.
  // Before the fix this threw `databases.map is not a function` and the whole
  // window was replaced by the crash screen.
  await expect(sheet.getByText('chats', { exact: true })).toBeVisible();
  await expect(sheet.getByText('history', { exact: true })).toBeVisible();
  await expect(sheet.getByText('knowledge', { exact: true })).toBeVisible();
  await expect(sheet.getByText(/chats\.db/)).toBeVisible();

  // And the paths block must show the real Python version. The old type read
  // `python` while the route sends `python_version`, so this row rendered blank
  // and nothing threw — the quiet half of the same defect.
  const pythonRow = sheet
    .locator('dt', { hasText: /Python/i })
    .locator('xpath=following-sibling::dd[1]');
  await expect(pythonRow).toHaveText(/^\d+\.\d+\.\d+/);

  expect(evidence.consoleErrors, JSON.stringify(evidence.consoleErrors, null, 2)).toEqual([]);
});

test('the model directory field offers a native picker', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);
  const sheet = await openSettings(page);
  await sheet.getByRole('button', { name: /常规|General/ }).click();

  // Every path field carries a "Browse…" button. In the browser channel there is no
  // Tauri bridge, so clicking it falls back to `window.prompt`; this test only
  // asserts the affordance exists and is wired to the field's row.
  const serverPathRow = page.locator('#settings-server-path').locator('xpath=ancestor::div[1]');
  await expect(serverPathRow.getByRole('button', { name: /浏览|Browse/ })).toBeVisible();

  const modelDirRow = page.locator('#settings-model-dir').locator('xpath=ancestor::div[1]');
  await expect(modelDirRow.getByRole('button', { name: /浏览|Browse/ })).toBeVisible();

  expect(evidence.consoleErrors, JSON.stringify(evidence.consoleErrors, null, 2)).toEqual([]);
});

/**
 * Every settings section renders, and the model-directory save actually works.
 *
 * Two things this pins that nothing else did:
 *
 * - **10 tabs, not 5.** 2.1 split the sheet into ten sections (系统与引擎 / 聊天 /
 *   用量统计 / 数据 / 关于 were new). The older specs only ever clicked 常规 and
 *   开发者, so five whole sections could have crashed on mount and the suite would
 *   have stayed green.
 * - **The save the user reported.** "默认模型目录 → 保存 → 不支持的配置项" was a
 *   key-name mismatch (`model_directory` vs `default_model_dir`); a unit test of
 *   the type agreed with the bug. Here the real PUT runs against the real backend:
 *   the field keeps its value and no error toast appears.
 */
test('every settings section renders and the model directory saves', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);
  const sheet = await openSettings(page);

  /*
    The list is **derived from the sheet's own source**, not hard-coded here.

    The previous version was a literal array, and it had already drifted: it never
    contained `scheduled` even after that section shipped, and it would not have
    contained any of wave 3's new sections either. A hand-maintained list of
    "sections that must render" silently stops covering the sections that matter
    most — the new ones.
  */
  const source = readFileSync(
    path.join(process.cwd(), 'src', 'features', 'settings', 'SettingsSheet.tsx'),
    'utf-8',
  );
  const tabs = [...source.matchAll(/\{\s*id:\s*'(\w+)',\s*labelKey:/g)].map(
    (match) => match[1]!,
  );
  expect(tabs.length, 'settings tab ids found in SettingsSheet.tsx').toBeGreaterThan(10);

  for (const tab of tabs) {
    await page.getByTestId(`settings-tab-${tab}`).click();
    // A section that throws on mount replaces the window with the crash screen.
    await expect(page.getByTestId('app-crash')).toHaveCount(0);
    await expect(page.getByTestId('settings-body')).not.toBeEmpty();
  }

  // The reported defect, end to end: type a directory, save, read it back.
  await page.getByTestId('settings-tab-general').click();
  const directory = 'D:\\browser-test-models';
  await page.fill('#settings-model-dir', directory);
  await sheet.getByRole('button', { name: /保存设置|Save settings/i }).click();

  // The success toast is the only proof the PUT was accepted; the failure path
  // renders "不支持的配置项" / "Unsupported settings key".
  await expect(page.getByText(/设置已保存|Settings saved/i)).toBeVisible({ timeout: 10_000 });
  await expect(page.getByText(/不支持的配置项|Unsupported settings key/i)).toHaveCount(0);

  // Re-open the sheet: the value must come back from the backend, not from the draft.
  await page.keyboard.press('Escape');
  await page.waitForTimeout(300);
  const reopened = await openSettings(page);
  await reopened.getByTestId('settings-tab-general').click();
  await expect(page.locator('#settings-model-dir')).toHaveValue(directory);

  expect(evidence.consoleErrors, JSON.stringify(evidence.consoleErrors, null, 2)).toEqual([]);
});

test('the parameter editor hides everything but the two launch-critical controls by default', async ({
  page,
}) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  await page.keyboard.press('Control+k');
  await page.getByRole('combobox').fill('Load model');
  await page.keyboard.press('Enter');
  await page.waitForSelector('[data-testid="params-dialog"]', { timeout: 20_000 });

  /*
    **LM Studio's contract, measured** (2026-11-29).

    The user's requirement: "关闭 show advanced settings 时，其他参数设置保持默认，
    仅显示上下文长度与GPU层数控制；当开启时，展开所有参数供用户调整".

    So the default state shows exactly one group (the one holding those two keys),
    no search box (nothing to search), and no group rail (it was removed — a second
    navigation for a form that fits in one scroll).
  */
  const groupsOff = page.locator('[data-testid^="param-group-"]');
  await expect(groupsOff).toHaveCount(1);
  await expect(page.getByTestId('params-search')).toHaveCount(0);
  await expect(page.locator('[data-testid^="param-group-nav-"]')).toHaveCount(0);

  // Exactly the two controls, by their inputs' accessible names.
  await expect(page.locator('#param-ctx_size')).toBeVisible();
  await expect(page.locator('#param-n_gpu_layers')).toBeVisible();
  await expect(page.locator('#param-temperature')).toHaveCount(0);

  // Turning advanced on reveals the `launch`-scoped schema and the search box.
  // The control is a styled `role="switch"` input; `check()` refuses a control
  // whose own box is visually replaced, so click it like a user would.
  await page.getByTestId('param-show-advanced').click();
  await expect(page.getByTestId('params-search')).toBeVisible();
  expect(await page.locator('[data-testid^="param-group-"]').count()).toBeGreaterThan(1);

  /*
    **Sampling is not in the launch editor** (2026-11-29). Its 12 parameters moved
    to the "chat inspector, per turn" scope: they are tuned while using the model,
    and having them here was a large part of why the form needed many scrolls. The
    server (host/port/key) and tool/MCP groups are out for the same reason.
  */
  await expect(page.locator('#param-temperature')).toHaveCount(0);
  await expect(page.locator('[data-testid="param-group-sampling"]')).toHaveCount(0);
  await expect(page.locator('[data-testid="param-group-server"]')).toHaveCount(0);
  await expect(page.locator('[data-testid="param-group-agent"]')).toHaveCount(0);

  // Rows are **one control high**. This is the complaint the rewrite exists for:
  // 92 rows with a summary line and a "展开说明" link each needed many full scrolls
  // to cross. Measured, not read from a class name, because padding/font changes
  // are exactly what silently regress it.
  const ctxRow = await page.evaluate(() => {
    const input = document.querySelector('#param-ctx_size');
    const row = input?.closest('[data-testid^="param-group-"] div');
    if (!input || !row) return null;
    const inputRect = input.getBoundingClientRect();
    const rowRect = (input.closest('div[class*="items-center"]') ?? row).getBoundingClientRect();
    return { inputH: inputRect.height, rowH: rowRect.height };
  });
  expect(ctxRow, 'the ctx_size row did not render').not.toBeNull();
  expect(ctxRow!.inputH).toBeLessThanOrEqual(28);
  expect(ctxRow!.rowH, 'a parameter row grew past one control height').toBeLessThanOrEqual(40);

  // Help lives behind a `?` trigger, not behind an "expand description" link.
  const helpTriggers = page.locator('button[aria-label^="关于「"], button[aria-label^="About "]');
  expect(await helpTriggers.count()).toBeGreaterThan(0);
  await expect(page.getByText(/展开说明|Show description/)).toHaveCount(0);

  // A search narrows across groups rather than within one.
  await page.getByTestId('params-search').fill('ctx');
  await page.waitForTimeout(250);
  expect(await page.locator('[data-testid^="param-group-"]').count()).toBeGreaterThan(0);

  expect(evidence.consoleErrors, JSON.stringify(evidence.consoleErrors, null, 2)).toEqual([]);
});

test('no page header shows a raw translation key', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  // `nav.params` / `params.subtitle` / `params.model` were displayed verbatim
  // because the route id and the dictionary key disagreed.
  for (const route of ['chat', 'models', 'serving', 'observability']) {
    await page.getByTestId(`nav-${route}`).click();
    const header = await page.locator('header').first().innerText();
    expect(header, `raw key in the toolbar on ${route}`).not.toMatch(/\bnav\.[a-z_]+/);
  }

  expect(evidence.consoleErrors, JSON.stringify(evidence.consoleErrors, null, 2)).toEqual([]);
});


/*
 * The defect the user actually reported (2026-11-28).
 *
 * Applying a preset filled the form but left the **model** field empty, because
 * the editor keeps the model path in its own state while a preset stores it
 * inside `params`. "Launch now" then answered "pick a model file first".
 *
 * The unit test (`tests/presetApply.test.ts`) pins the split; this one drives the
 * user's sequence through a real browser: apply a preset, press Launch, and assert
 * the request went out instead of the toast.
 *
 * The launch request is intercepted (`page.route`) so the suite does not start a
 * real llama-server — what matters is that the gate let the launch through.
 */
test('remembered settings come back, and a launch lands in the conversation', async ({
  page,
}) => {
  /*
    Two promises of the rewritten editor, driven the way a user meets them:

    1. **"Remember settings for <model>" persists in the backend's per-model
       defaults.** It used to be a checkbox nothing read, on top of a localStorage
       draft that died with the browser profile. The assertion reads the stored
       value back through `GET /api/models/defaults`, not the form text.
    2. **Launching closes the editor and lands in chat, bound to the new instance.**
       It used to leave the modal open with a corner toast, so the user had to close
       a dialog and change pages by hand to use the model they had just started.

    The launch POST is intercepted (`page.route`) so the suite never spawns a real
    llama-server; a fabricated response is enough to prove navigation and binding.
    The toast is checked for the **real port**, because `dash.launched` used to be
    rendered without its `{name}`/`{port}` arguments — a literal `{port}` on screen.
  */
  const evidence = collectEvidence(page);
  const modelPath = 'D:/fake/models/remember-e2e.gguf';

  const seeded = await page.request.put('/api/models/defaults', {
    // `model` is a **managed** key: the API refuses it as a remembered setting
    // (a model-scoped file must not redirect which GGUF loads). Only tuned values.
    data: { model: modelPath, params: { ctx_size: 4096 } },
  });
  expect(seeded.ok(), await seeded.text()).toBe(true);

  let launchBody: Record<string, unknown> | null = null;
  await page.route('**/api/instances', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue();
      return;
    }
    launchBody = route.request().postDataJSON() as Record<string, unknown>;
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        id: 'inst_e2e_remember',
        name: 'remember-e2e',
        port: 18081,
        status: 'starting',
        serves_chat: true,
        model_path: modelPath,
      }),
    });
  });

  await boot(page, evidence);

  // The documented way in: Ctrl+K, filter to the loader, Enter.
  await page.keyboard.press('Control+k');
  await page.getByRole('combobox').fill('Load model');
  await page.keyboard.press('Enter');
  await page.waitForSelector('[data-testid="params-dialog"]', { timeout: 20_000 });

  // A picked model hands the path over; typing it is the same field.
  const modelField = page.locator('#param-model-path');
  if (!(await modelField.inputValue())) await modelField.fill(modelPath);

  // The remembered draft must arrive on the form.
  await expect
    .poll(() => page.locator('#param-ctx_size').inputValue(), { timeout: 15_000 })
    .toBe('4096');

  await page.getByRole('button', { name: /立即启动|Launch now/ }).click();

  await expect.poll(() => launchBody, { timeout: 15_000 }).not.toBeNull();
  const params = (launchBody as unknown as { params?: Record<string, unknown> }).params ?? {};
  expect(params.model).toBe(modelPath);
  expect(Number(params.ctx_size)).toBe(4096);

  // The editor closed on its own, leaving a live composer.
  await expect(page.getByTestId('params-dialog')).toHaveCount(0, { timeout: 15_000 });
  await expect(page.getByTestId('composer')).toBeVisible({ timeout: 15_000 });
  // …and the toast names the port the instance actually got.
  await expect(page.getByText(/18081/)).toBeVisible({ timeout: 10_000 });

  await page.request.delete(`/api/models/defaults?model=${encodeURIComponent(modelPath)}`);
  expect(evidence.consoleErrors, JSON.stringify(evidence.consoleErrors, null, 2)).toEqual([]);
});

/*
 * The editor is a **floating window**, not a page (2026-11-29).
 *
 * The user asked for LM Studio's shape twice; the first two attempts shipped a
 * full-page layout. This asserts the properties that make it read as a modal —
 * and it reads geometry, not classes, because a `dialog` element that fills the
 * viewport is still a page visually.
 */
test('the parameter editor is a centred modal over the page, closed with Escape', async ({
  page,
}) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  await page.keyboard.press('Control+k');
  await page.getByRole('combobox').fill('Load model');
  await page.keyboard.press('Enter');

  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible({ timeout: 20_000 });

  const geom = await page.evaluate(() => {
    const node = document.querySelector('[data-testid="params-dialog"]')?.closest('[role="dialog"]');
    if (!node) return null;
    const r = node.getBoundingClientRect();
    return {
      top: r.top,
      bottom: window.innerHeight - r.bottom,
      left: r.left,
      right: window.innerWidth - r.right,
      width: r.width,
      vw: window.innerWidth,
      vh: window.innerHeight,
    };
  });
  expect(geom, 'the parameter dialog did not render').not.toBeNull();

  // Smaller than the viewport on both axes ⇒ it floats instead of being a page.
  expect(geom!.width).toBeLessThan(geom!.vw - 40);
  expect(geom!.top).toBeGreaterThan(20);
  expect(geom!.bottom).toBeGreaterThan(20);
  // Horizontally centred: the two margins agree within a pixel or two.
  expect(Math.abs(geom!.left - geom!.right)).toBeLessThanOrEqual(2);

  // No group rail (removed 2026-11-29) and, by default, a single group body —
  // the "only context length and GPU layers until you ask for the rest" contract.
  await expect(page.locator('[data-testid^="param-group-nav-"]')).toHaveCount(0);
  await expect(page.locator('[data-testid^="param-group-"]')).toHaveCount(1);

  // The primary action lives at the bottom of the dialog, not floating under the title.
  const launch = page.getByRole('button', { name: /立即启动|Launch now/ });
  await expect(launch).toBeVisible();
  const insideModal = await page.evaluate(() => {
    const node = document.querySelector('[data-testid="params-dialog"]')?.closest('[role="dialog"]');
    const button = [...document.querySelectorAll('button')].find((b) =>
      /立即启动|Launch now/.test(b.textContent || ''),
    );
    if (!node || !button) return false;
    const dr = node.getBoundingClientRect();
    const br = button.getBoundingClientRect();
    return br.top > dr.top && br.bottom <= dr.bottom + 1;
  });
  expect(insideModal).toBe(true);

  await page.keyboard.press('Escape');
  await expect(page.getByTestId('params-dialog')).toHaveCount(0);
  // Closing returns to a live page, not to a blank route.
  await expect(page.getByTestId('composer')).toBeVisible({ timeout: 10_000 });

  expect(evidence.consoleErrors, JSON.stringify(evidence.consoleErrors, null, 2)).toEqual([]);
});
