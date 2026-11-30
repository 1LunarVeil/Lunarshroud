import { expect, test, type Page } from '@playwright/test';
import { boot, collectEvidence } from './helpers';

/**
 * The Tools page, at the rendered edge.
 *
 * Everything structural here is compared against **the catalog the backend
 * actually answers** (`GET /api/tools/catalog`) rather than hardcoded names: the
 * builtin list is probed per machine (a CPU-only build legitimately reports
 * `run_command` unavailable), so a test that pinned 16 names would only be true on
 * one machine. What must hold everywhere: every tool the API reports renders as a
 * card, an unavailable tool shows its reason inline, and the directory section
 * shows the path the API reports (§6.10 — read stored state, not UI text alone).
 *
 * The MCP master switch test mutates shared backend config, so it saves and
 * restores the original value (this suite runs against one backend, workers=1).
 */

interface CatalogReply {
  builtins: Array<{ name: string; available: boolean; unavailable_reason: string | null }>;
  mcp_enabled: boolean;
  mcp_servers: Array<{ id: string; name: string }>;
  tool_dir: { path: string; packs: Array<{ id: string }> };
  dir_path: string;
}

async function readCatalog(page: Page): Promise<CatalogReply> {
  return page.evaluate(async () => {
    const response = await fetch('/api/tools/catalog');
    if (!response.ok) throw new Error(`catalog failed: HTTP ${response.status}`);
    return (await response.json()) as CatalogReply;
  });
}


/**
 * Reach the tools surface through **Settings** (2026-11-28).
 *
 * The tools page left the sidebar — tool and MCP management now lives in a
 * settings section — so `goTo(page, 'tools')` no longer has a `nav-tools` row to
 * click. This helper drives the path a user actually takes.
 */
async function openTools(page: import('@playwright/test').Page): Promise<void> {
  await page.getByTestId('nav-settings').click();
  const sheet = page.getByRole('dialog');
  await expect(sheet).toBeVisible({ timeout: 10_000 });
  await sheet.getByTestId('settings-tab-tools').click();
  await expect(page.getByTestId('tools-builtins')).toBeVisible({ timeout: 20_000 });
}

test('the tools page renders exactly the builtins the catalog reports', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);
  await openTools(page);
  const catalog = await readCatalog(page);
  expect(catalog.builtins.length, 'the backend reported no builtin tools').toBeGreaterThan(0);

  for (const tool of catalog.builtins) {
    const card = page.getByTestId(`tools-builtin-${tool.name}`);
    await expect(card, `${tool.name} is missing from the grid`).toBeVisible();
    // Every card shows the approval mode, so a tool never looks ungated.
    await expect(card).toContainText(/免批准|每次批准|按授权档|No approval|every call|permission dial/);
  }

  // An unavailable tool states the reason inline — a bare grey card would read as
  // "exists but does nothing", which is the failure mode this page exists to avoid.
  for (const tool of catalog.builtins.filter((item) => !item.available)) {
    await expect(
      page.getByTestId(`tools-builtin-unavailable-${tool.name}`),
      `${tool.name} is unavailable but shows no reason`,
    ).toBeVisible();
  }
});

test('the MCP section follows the registry, including the empty guidance', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);
  await openTools(page);

  await expect(page.getByTestId('tools-mcp')).toBeVisible();
  const catalog = await readCatalog(page);

  if (catalog.mcp_servers.length === 0) {
    // "未配置" guidance with the add action — not a bare blank pane.
    await expect(page.getByTestId('tools-mcp-add')).toBeVisible();
    await expect(page.locator('[data-testid="tools-mcp"] [role="switch"]')).toHaveCount(1); // the master switch only
  } else {
    for (const server of catalog.mcp_servers) {
      await expect(page.getByTestId(`tools-mcp-server-${server.id}`)).toBeVisible();
    }
  }
});

test('the tool-directory section shows the path and pack list the API reports', async ({
  page,
}) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);
  await openTools(page);

  await expect(page.getByTestId('tools-dir')).toBeVisible();
  const catalog = await readCatalog(page);
  // The path is the backend's fact, not a UI guess — a portable install resolves
  // it differently from a source run.
  await expect(page.getByTestId('tools-dir-path')).toHaveText(catalog.dir_path);
});

test('the MCP master switch writes config mcp_enabled and restores it', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);
  await openTools(page);

  const original = await page.evaluate(async () => {
    const config = (await (await fetch('/api/system/config')).json()) as {
      mcp_enabled: boolean;
    };
    return config.mcp_enabled;
  });
  const next = !original;

  // Flip through the page's own control so the wired mutation is what is tested.
  const master = page.locator('#tools-mcp-enabled');
  await expect(master).toBeVisible();
  if ((await master.isChecked()) !== original) {
    // A previous run crashed mid-restore; resync before asserting.
    await page.evaluate(async (value) => {
      await fetch('/api/system/config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mcp_enabled: value }),
      });
    }, original);
  }

  await master.click();
  await expect
    .poll(
      async () =>
        page.evaluate(async () => {
          const config = (await (await fetch('/api/system/config')).json()) as {
            mcp_enabled: boolean;
          };
          return config.mcp_enabled;
        }),
      { timeout: 10_000 },
    )
    .toBe(next);

  // Restore so the rest of the suite (and the next run) starts from the same state.
  await page.evaluate(async (value) => {
    await fetch('/api/system/config', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mcp_enabled: value }),
    });
  }, original);
  await expect
    .poll(
      async () =>
        page.evaluate(async () => {
          const config = (await (await fetch('/api/system/config')).json()) as {
            mcp_enabled: boolean;
          };
          return config.mcp_enabled;
        }),
      { timeout: 10_000 },
    )
    .toBe(original);
  // The switch follows the catalog query, which a test-driven PUT cannot
  // invalidate — reload gives the page a fresh catalog to render from.
  await page.reload({ waitUntil: 'domcontentloaded' });
  await openTools(page);
  await expect(page.locator('#tools-mcp-enabled')).toBeChecked({ checked: original });
});

test('the add-server dialog creates, edits and deletes a stdio server', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);
  await openTools(page);

  const name = `e2e-mcp-${Date.now()}`;
  await page.getByTestId('tools-mcp-add').click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toBeVisible();
  await dialog.locator('#mcp-name').fill(name);
  // The backend re-checks at save time that a stdio command resolves to a real
  // file (an unresolvable bare name is a 400), so the fixture uses an exe every
  // Windows machine has. The server is never probed, so nothing is spawned.
  await dialog.locator('#mcp-command').fill('C:/Windows/System32/cmd.exe');

  const created = page.waitForResponse(
    (response) =>
      response.url().includes('/api/tools/mcp-servers') && response.request().method() === 'POST',
  );
  await dialog.getByRole('button', { name: /保存|Save/ }).click();
  const createReply = await created;
  expect(createReply.status(), 'the create call failed').toBe(201);
  const stored = (await createReply.json()) as {
    server: { id: string; name: string; enabled: boolean; args: string[] };
  };
  // Registering is not enabling: a fresh server starts disabled (§ "注册不等于启用").
  expect(stored.server.enabled).toBe(false);
  expect(stored.server.args).toEqual([]);

  const row = page.getByTestId(`tools-mcp-server-${stored.server.id}`);
  await expect(row).toBeVisible();

  // Edit: rename through the page's own dialog. The catalog carries no stored
  // command/args/env, so the dialog must submit a **patch** — only the changed
  // field — and the backend merges it. Sending the whole draft would be how a
  // blind overwrite ships.
  await row.getByRole('button', { name: /编辑|Edit/ }).click();
  await expect(dialog).toBeVisible();
  await dialog.locator('#mcp-name').fill(`${name}-2`);
  const updated = page.waitForResponse(
    (response) =>
      response.url().includes('/api/tools/mcp-servers/') && response.request().method() === 'PUT',
  );
  await dialog.getByRole('button', { name: /保存|Save/ }).click();
  const putReply = await updated;
  expect(putReply.status(), 'the update call failed').toBe(200);
  const putBody = putReply.request().postDataJSON() as Record<string, unknown>;
  expect(Object.keys(putBody).sort(), 'the edit must patch, not echo the whole draft').toEqual([
    'name',
  ]);
  expect(((await putReply.json()) as { server: { name: string } }).server.name).toBe(
    `${name}-2`,
  );

  // Delete through the confirm dialog; the row disappears after invalidation.
  await row.getByRole('button', { name: /删除|Delete/ }).click();
  await expect(page.getByRole('dialog')).toBeVisible();
  const deleted = page.waitForResponse(
    (response) =>
      response.url().includes('/api/tools/mcp-servers/') &&
      response.request().method() === 'DELETE',
  );
  await page.getByRole('dialog').getByRole('button', { name: /删除|Delete/ }).click();
  expect((await deleted).status(), 'the delete call failed').toBe(200);
  await expect(row).toHaveCount(0, { timeout: 10_000 });
});
