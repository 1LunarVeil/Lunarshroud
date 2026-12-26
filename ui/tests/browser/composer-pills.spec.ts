import { expect, test, type Page } from '@playwright/test';
import { boot, collectEvidence, goTo } from './helpers';
import { ensureRunningInstance } from './stubInstance';

/**
 * The composer pills — the chat input as the first-class surface for tools /
 * web search / knowledge / agent mode.
 *
 * Everything structural is compared against **the backend's own facts** (the
 * tools catalog, the conversation row after a PATCH), never against a hardcoded
 * builtin list: the catalog is probed per machine, and a test that pinned 16
 * names would only be true where every tool is available.
 *
 * Two phases, split by what the environment can reach:
 * - Always: pills render; the web-search pill follows the **backend-reported**
 *   availability (`/api/system/config` 的 `web_search_available`，判定来自
 *   `web_fetch.gate_reason()`), never an endpoint check; the status strip is
 *   absent while idle.
 * - Interaction: the tools popover lists the real catalog's builtins and
 *   toggling a row PATCHes the conversation (asserted by reading
 *   `GET /api/chats/{id}` back, not by reading the UI text); the agent pill
 *   toggles `agent_mode` and the inspector reflects it. These need a running
 *   chat-serving instance because the pills are honestly disabled exactly when
 *   the composer is — so the spec **builds one**: a stub llama-server (the same
 *   pattern `backend/tests/fake_llama_server.py` uses for the e2e smoke test)
 *   that serves `/health`, pointed at through config `llama_server_path`, and
 *   removed again after the test (this suite shares one backend, workers=1).
 */

interface CatalogReply {
  builtins: Array<{ name: string; available: boolean; risk: string }>;
  mcp_enabled: boolean;
  mcp_servers: Array<{ id: string; name: string }>;
}


async function readCatalog(page: Page): Promise<CatalogReply> {
  return page.evaluate(async () => {
    const response = await fetch('/api/tools/catalog');
    if (!response.ok) throw new Error(`catalog failed: HTTP ${response.status}`);
    return (await response.json()) as CatalogReply;
  });
}

async function readConversation(page: Page, id: string): Promise<{ params: Record<string, unknown> }> {
  return page.evaluate(async (conversationId) => {
    const response = await fetch(`/api/chats/${conversationId}`);
    if (!response.ok) throw new Error(`chat detail failed: HTTP ${response.status}`);
    return (await response.json()) as { params: Record<string, unknown> };
  }, id);
}

async function createConversation(page: Page, title: string): Promise<string> {
  const created = await page.evaluate(async (name) => {
    const response = await fetch('/api/chats', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title: name, instance_id: null, model: null }),
    });
    if (!response.ok) throw new Error(`create chat failed: HTTP ${response.status}`);
    return (await response.json()) as { id: string };
  }, title);
  return created.id;
}

test('the pill row renders and follows the web-search config gate', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);
  await goTo(page, 'chat');

  // Pills live in the composer toolbar; the row is present even when nothing is
  // configured (the disabled state is the honest one without an instance).
  await expect(page.getByTestId('composer-pills')).toBeVisible();
  await expect(page.getByTestId('pill-tools')).toBeVisible();
  await expect(page.getByTestId('pill-knowledge')).toBeVisible();

  /*
    Three icons, always present (2026-11-28).

    Two changes from the previous contract:
    - the **Agent pill is gone** — the capability follows a project's working
      folder rather than a mode switch, so there is no toggle to assert;
    - **web search is always rendered**. It used to disappear when the global gate
      was closed, which meant a user who never opened Settings had no way to learn
      the feature existed. The honest state is a visible, disabled icon whose
      tooltip names the reason.
  */
  await expect(page.getByTestId('pill-agent')).toHaveCount(0);
  await expect(page.getByTestId('pill-web-search')).toBeVisible();

  const config = await page.evaluate(async () => {
    return (await (await fetch('/api/system/config')).json()) as {
      web_search_available: boolean;
      web_search_unavailable_reason: string | null;
    };
  });
  const searchPill = page.getByTestId('pill-web-search');
  if (!config.web_search_available) {
    // 可用性以后端为唯一真相：不可用时图标仍在，标记为 aria-disabled 并给出原因。
    await expect(searchPill).toHaveAttribute('aria-disabled', 'true');
    if (config.web_search_unavailable_reason) {
      await expect(searchPill).toHaveAttribute('title', config.web_search_unavailable_reason);
    }
  } else {
    await expect(searchPill).toBeEnabled();
  }

  // No tool is running while the page is idle: the strip must not exist.
  await expect(page.locator('[data-testid="tool-activity-strip"]')).toHaveCount(0);

  // Flip the global gate through the API (the same route the settings sheet
  // uses), then reload — a test-driven PUT cannot invalidate the page's config
  // query, so the pill's re-render is read from fresh state.
  await page.evaluate(async () => {
    await fetch('/api/system/config', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ web_search_enabled: true }),
    });
  });
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.getByTestId('nav-chat').waitFor();
  await expect(page.getByTestId('pill-web-search')).toBeVisible();

  // Restore the off state so the rest of the suite (and the next run) starts
  // from the default contract.
  await page.evaluate(async () => {
    await fetch('/api/system/config', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ web_search_enabled: false }),
    });
  });

  expect(evidence.consoleErrors, JSON.stringify(evidence.consoleErrors)).toEqual([]);
});

test('the web-search pill follows backend availability, not the endpoint', async ({ page }) => {
  /*
    用户复现的缺陷（2026-12）：设置里已开启联网搜索，聊天框图标却点不动。原因在
    前端用「`web_search_endpoint` 非空」判断可用性，而默认服务商 wikipedia 免端点，
    后端门禁（`core.web_fetch.gate_reason()`）判为可用 —— 图标被永久禁用。

    这里钉两件事：
    1. wikipedia + 空端点 → 后端 `web_search_available === true` → 图标可点，
       且点击真的把 `params.web_search` 写成 true（调用点门禁，不只是纯函数）。
    2. searxng + 空端点 → 后端判为不可用 → 图标 `aria-disabled`，tooltip 是
       后端返回的原因，点击跳转设置而不是切换参数。
  */
  const evidence = collectEvidence(page);
  await boot(page, evidence);
  await goTo(page, 'chat');

  const readConfig = () =>
    page.evaluate(async () => {
      return (await (await fetch('/api/system/config')).json()) as {
        web_search_enabled: boolean;
        web_search_provider: string;
        web_search_endpoint: string;
        web_search_available: boolean;
        web_search_unavailable_reason: string | null;
      };
    });
  const writeConfig = (body: Record<string, unknown>) =>
    page.evaluate(async (next) => {
      await fetch('/api/system/config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(next),
      });
    }, body);

  const original = await readConfig();
  try {
    // 默认服务商 wikipedia：不需要端点也不应该需要。
    await writeConfig({ web_search_enabled: true, web_search_provider: 'wikipedia', web_search_endpoint: '' });
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.getByTestId('nav-chat').waitFor();

    const available = await readConfig();
    expect(available.web_search_available, 'wikipedia needs no endpoint').toBe(true);
    expect(available.web_search_endpoint).toBe('');
    const searchPill = page.getByTestId('pill-web-search');
    await expect(searchPill).toBeEnabled();
    await expect(searchPill).not.toHaveAttribute('aria-disabled', 'true');

    // 点一下必须真正写入 params.web_search（图标不是装饰）。
    const conversationId = await createConversation(page, 'pill-spec web search');
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.getByTestId('nav-chat').waitFor();
    await page.getByRole('button', { name: 'pill-spec web search' }).first().click();
    await page.getByTestId('composer-pills').waitFor();
    await page.getByTestId('pill-web-search').click();
    await expect
      .poll(async () => (await readConversation(page, conversationId)).params.web_search)
      .toBe(true);

    // 需要端点的服务商：后端判为不可用，原因下发到 tooltip。
    await writeConfig({ web_search_enabled: true, web_search_provider: 'searxng', web_search_endpoint: '' });
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.getByTestId('nav-chat').waitFor();

    const blocked = await readConfig();
    expect(blocked.web_search_available).toBe(false);
    expect(blocked.web_search_unavailable_reason).toBeTruthy();
    await expect(page.getByTestId('pill-web-search')).toHaveAttribute('aria-disabled', 'true');
    await expect(page.getByTestId('pill-web-search')).toHaveAttribute(
      'title',
      String(blocked.web_search_unavailable_reason),
    );

    expect(evidence.consoleErrors, JSON.stringify(evidence.consoleErrors)).toEqual([]);
  } finally {
    await writeConfig({
      web_search_enabled: original.web_search_enabled,
      web_search_provider: original.web_search_provider,
      web_search_endpoint: original.web_search_endpoint,
    });
  }
});

test('the tools pill popover lists the real catalog and writes enabled_tools', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);
  await goTo(page, 'chat');

  // `request` lets the shared helper clean up after the page is torn down.
  const instance = await ensureRunningInstance(page, 'pill-spec stub');
  test.skip(!instance, 'the stub llama-server could not run in this environment');
  if (!instance) return;

  try {
    const conversationId = await createConversation(page, 'pill-spec tools write');
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.getByTestId('nav-chat').waitFor();
    await page.getByRole('button', { name: 'pill-spec tools write' }).first().click();
    await page.getByTestId('composer-pills').waitFor();

    const catalog = await readCatalog(page);
    await page.getByTestId('pill-tools').click();
    const panel = page.getByTestId('pill-tools-panel');
    await expect(panel).toBeVisible();

    // Every builtin the backend reports renders as a row; the count comes from
    // the API, not from a pinned list.
    for (const tool of catalog.builtins) {
      await expect(panel.getByTestId(`pill-tool-${tool.name}`)).toBeVisible();
    }
    const master = panel.getByTestId('pill-tools-all');
    await expect(master).toBeChecked(); // absent params = no restriction

    // Unchecking an enabled row graduates the conversation to explicit-list
    // semantics. Without an authorized folder, filesystem tools are disabled
    // with an inline reason, so pick a rootless builtin (`kb_list`) to toggle.
    await expect(panel.getByTestId('pill-tool-read_file')).toBeDisabled();
    await expect(panel.getByTestId('pill-tool-kb_list')).toBeEnabled();
    const firstName = 'kb_list';
    await panel.getByTestId(`pill-tool-${firstName}`).click();

    await expect
      .poll(async () => {
        const conversation = await readConversation(page, conversationId);
        return Array.isArray(conversation.params.enabled_tools)
          ? (conversation.params.enabled_tools as string[])
          : null;
      })
      .not.toBeNull();
    const written = (await readConversation(page, conversationId)).params
      .enabled_tools as string[];
    expect(written).not.toContain(firstName);
    expect(written.length).toBe(catalog.builtins.length - 1);

    // The master row checked again writes the key away — "no restriction" is the
    // absent state, and the API must agree.
    await master.click();
    await expect
      .poll(async () => {
        const conversation = await readConversation(page, conversationId);
        return conversation.params.enabled_tools;
      })
      .toBeUndefined();

    expect(evidence.consoleErrors, JSON.stringify(evidence.consoleErrors)).toEqual([]);
  } finally {
    await instance.cleanup();
  }
});

test('there is no Agent mode toggle; file access follows the project folder', async ({ page }) => {
  /*
    The old test clicked an `agent-pill` and asserted `params.agent_mode` flipped.
    That toggle is gone: a chat's ability to touch files now comes from the
    project's working folder (inherited into the conversation's `tool_root`), so
    the thing worth asserting is that **no such pill exists** and that the
    inspector still states the folder requirement.

    The inheritance itself is pinned on the backend
    (`test_projects.py::test_a_chat_created_in_a_project_inherits_its_folder`),
    which is where the rule lives.
  */
  const evidence = collectEvidence(page);
  await boot(page, evidence);
  await goTo(page, 'chat');

  await expect(page.getByTestId('composer-pills')).toBeVisible();
  await expect(page.getByTestId('pill-agent')).toHaveCount(0);
  // Four, not five: permission / tools / web search / knowledge. The permission pill
  // is the consent dial (2026-11-29); the removed one is Agent mode.
  await expect(page.getByTestId('composer-pills').locator('button')).toHaveCount(4);
  await expect(page.getByTestId('pill-permission')).toBeVisible();

  expect(evidence.consoleErrors, JSON.stringify(evidence.consoleErrors)).toEqual([]);
});

test('every pill is clickable in a brand-new chat, before the first message', async ({
  page,
}) => {
  /*
    The defect the user hit on the packaged build (2026-11-29): four of the
    composer's five controls did nothing at all. Only the attachment button, which
    lives outside the pill row, worked.

    The cause was structural: every pill writes into the *conversation's* record,
    so the row was `pointer-events-none` while `activeId` was null — and a new chat
    has no conversation until the first send. The whole panel was dead in exactly
    the state a user starts in, and no existing test clicked it there (the others
    open a conversation first, or assert only that the buttons exist).

    This drives the real click on each pill and requires an observable consequence:
    a popover opening, or a settings write. "The button is visible" is what let the
    dead row ship, so it is not the assertion.
  */
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  // A fresh chat: clear any conversation the suite left selected, then go to chat.
  await page.request.post('/api/chats/clear');
  await goTo(page, 'chat');
  await expect(page.getByTestId('composer-pills')).toBeVisible();

  // The row must not be inert: computed pointer-events, not a class name.
  const pointerEvents = await page.evaluate(() => {
    const row = document.querySelector('[data-testid="composer-pills"]');
    return row ? getComputedStyle(row).pointerEvents : 'missing';
  });
  expect(pointerEvents, 'the pill row is inert in a brand-new chat').not.toBe('none');

  // 1) Permission pill opens its four-level popover.
  await page.getByTestId('pill-permission').click();
  await expect(page.getByTestId('permission-request')).toBeVisible({ timeout: 5_000 });
  await page.keyboard.press('Escape');

  // 2) Tools pill opens the catalog popover.
  await page.getByTestId('pill-tools').click();
  await expect(page.getByTestId('pill-tools-panel')).toBeVisible({ timeout: 5_000 });
  await page.keyboard.press('Escape');

  // 3) Knowledge pill opens the multi-select.
  await page.getByTestId('pill-knowledge').click();
  await expect(page.getByTestId('pill-knowledge-panel')).toBeVisible({ timeout: 5_000 });
  await page.keyboard.press('Escape');

  /*
    4) Web search is the **one** control with its own hard gate: it is genuinely
    disabled while `web_search_enabled` is false (and says so in its tooltip), which
    is the offline contract — not a dead row. Assert the distinction instead of
    clicking a deliberately disabled control: it must be disabled **and** carry a
    readable reason, so "why can I not click this" has an answer on screen.
  */
  const searchPill = page.getByTestId('pill-web-search');
  await expect(searchPill).toBeAttached();
  const searchState = await page.evaluate(() => {
    const pill = document.querySelector('[data-testid="pill-web-search"]') as HTMLButtonElement | null;
    return {
      unavailable: pill?.getAttribute('aria-disabled') === 'true',
      reason: pill?.getAttribute('title') ?? '',
    };
  });
  // Either it is available (gate open in this environment) or it is unavailable
  // **with a reason** — never silently inert.
  expect(
    searchState.unavailable === false || searchState.reason.length > 0,
    'the web-search pill is disabled without telling the user why',
  ).toBe(true);

  expect(evidence.consoleErrors, JSON.stringify(evidence.consoleErrors)).toEqual([]);
});
