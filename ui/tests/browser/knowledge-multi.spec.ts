import { expect, test } from '@playwright/test';
import { boot, collectEvidence, goTo } from './helpers';
import { ensureRunningInstance } from './stubInstance';

/**
 * Multi-knowledge-base binding, end to end against a real backend.
 *
 * What this spec exists to catch, and why a unit test cannot:
 *
 * - The write path is `PATCH /api/chats/{id}` with `knowledge_base_ids`, and the
 *   backend mirrors `knowledge_base_id` from `ids[0]` on its own. Only a real
 *   round trip shows whether the column the UI *displayed* is the column the
 *   server *stored*, in the order the user clicked.
 * - The pill and the inspector are two mounted surfaces of one state. A break in
 *   either direction (pill writes, inspector does not re-seed — or the inspector's
 *   draft never reaches the PATCH) is invisible to component tests that render one
 *   of them.
 *
 * The conversation is asserted by **reading `GET /api/chats/{id}`**, never by
 * reading the checkbox's own `checked` attribute: a checkbox reflecting local
 * optimistic state proves nothing about what was persisted (AGENTS §6.10).
 *
 * Knowledge bases are created through the API with no documents. Binding does not
 * require an index — retrieval would, but this spec never sends a message — so no
 * embedding model and no GPU are needed. If the API refuses to create them the
 * test fails loudly rather than faking a database row.
 */

async function createKnowledgeBase(page: import('@playwright/test').Page, name: string): Promise<string> {
  const created = await page.evaluate(async (baseName) => {
    const response = await fetch('/api/knowledge', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: baseName }),
    });
    if (!response.ok) throw new Error(`create knowledge base failed: HTTP ${response.status}`);
    return (await response.json()) as { id: string };
  }, name);
  return created.id;
}

async function createConversation(page: import('@playwright/test').Page, title: string): Promise<string> {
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

interface StoredBinding {
  knowledge_base_ids: string[];
  knowledge_base_id: string | null;
}

async function readBinding(
  page: import('@playwright/test').Page,
  id: string,
): Promise<StoredBinding> {
  return page.evaluate(async (conversationId) => {
    const response = await fetch(`/api/chats/${conversationId}`);
    if (!response.ok) throw new Error(`chat detail failed: HTTP ${response.status}`);
    const body = (await response.json()) as {
      knowledge_base_ids?: string[];
      knowledge_base_id?: string | null;
    };
    return {
      knowledge_base_ids: Array.isArray(body.knowledge_base_ids) ? body.knowledge_base_ids : [],
      knowledge_base_id: body.knowledge_base_id ?? null,
    };
  }, id);
}

test('two bases bind in order, clear, and the inspector mirrors the pill', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);
  await goTo(page, 'chat');

  // The pills are honestly disabled without a chat-serving instance.
  // `request` is passed so the helper can clean up after the page is gone.
  const instance = await ensureRunningInstance(page);
  test.skip(!instance, 'the stub llama-server could not run in this environment');
  if (!instance) return;

  const stamp = Date.now();
  const firstName = `kb-multi-first-${stamp}`;
  const secondName = `kb-multi-second-${stamp}`;
  let firstId = '';
  let secondId = '';
  let conversationId = '';

  try {
    firstId = await createKnowledgeBase(page, firstName);
    secondId = await createKnowledgeBase(page, secondName);
    conversationId = await createConversation(page, `kb-multi spec ${stamp}`);

    // Reload so the knowledge query and the conversation list see the new rows.
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.getByTestId('nav-chat').waitFor();
    const loaded = page.waitForResponse(
      (response) =>
        response.request().method() === 'GET' &&
        new URL(response.url()).pathname === `/api/chats/${conversationId}` &&
        response.ok(),
      { timeout: 20_000 },
    );
    await page.getByRole('button', { name: `kb-multi spec ${stamp}` }).first().click();
    // `composer-pills` stays mounted even while `loadingConversation` is true, so
    // waiting for it does NOT prove the conversation has finished loading. Wait
    // for the conversation detail GET round trip and the LoadingState to clear.
    await loaded;
    await expect(page.getByTestId('chat-thread').getByRole('status')).toHaveCount(0);
    await page.getByTestId('composer-pills').waitFor();

    // --- Pill: bind two bases, in click order ---------------------------------
    await page.getByTestId('pill-knowledge').click();
    const panel = page.getByTestId('pill-knowledge-panel');
    await expect(panel).toBeVisible();
    // The honest cap sentence must be visible, not silently implied.
    await expect(page.getByTestId('pill-knowledge-budget-note')).toBeVisible();
    await expect(page.getByTestId('pill-knowledge-count')).toContainText('0/8');

    await panel.getByTestId(`pill-knowledge-${secondId}`).click();
    await panel.getByTestId(`pill-knowledge-${firstId}`).click();
    await expect(page.getByTestId('pill-knowledge-count')).toContainText('2/8');

    // The stored column, not the checkbox: order is the primary-base order.
    await expect
      .poll(async () => (await readBinding(page, conversationId)).knowledge_base_ids)
      .toEqual([secondId, firstId]);
    expect((await readBinding(page, conversationId)).knowledge_base_id).toBe(secondId);
    // Binding activates the pill, which is the at-a-glance state.
    await expect(page.getByTestId('pill-knowledge')).toHaveAttribute(
      'aria-expanded',
      'true',
    );

    // --- Clear ---------------------------------------------------------------
    await page.getByTestId('pill-knowledge-clear').click();
    await expect
      .poll(async () => (await readBinding(page, conversationId)).knowledge_base_ids)
      .toEqual([]);
    expect((await readBinding(page, conversationId)).knowledge_base_id).toBeNull();

    // --- Pill → inspector ----------------------------------------------------
    await page.getByTestId(`pill-knowledge-${firstId}`).click();
    await expect
      .poll(async () => (await readBinding(page, conversationId)).knowledge_base_ids)
      .toEqual([firstId]);

    await page.getByTestId('toggle-inspector').click();
    await expect(page.getByTestId('chat-inspector')).toBeVisible({ timeout: 10_000 });
    await page.getByTestId('inspector-view-config').click();
    // The inspector's draft re-seeds from the conversation row, which is why it
    // must show the pill's write without a save.
    await expect(page.getByTestId(`inspector-knowledge-${firstId}`)).toBeChecked();
    await expect(page.getByTestId(`inspector-knowledge-${secondId}`)).not.toBeChecked();

    // --- Inspector → pill ----------------------------------------------------
    await page.getByTestId(`inspector-knowledge-${secondId}`).click();
    // The inspector edits a draft; Save is what persists it (AGENTS §2.20).
    await page.getByTestId('chat-inspector').getByRole('button', { name: /对话设置|Chat settings/ }).click();
    await expect
      .poll(async () => (await readBinding(page, conversationId)).knowledge_base_ids)
      .toEqual([firstId, secondId]);

    // Opening the inspector dismissed the pill popover (outside click), so reopen
    // it: the assertion is that the *shared* state now shows both bases.
    await page.getByTestId('pill-knowledge').click();
    await expect(page.getByTestId('pill-knowledge-count')).toContainText('2/8');
    await expect(page.getByTestId(`pill-knowledge-${firstId}`)).toBeChecked();
    await expect(page.getByTestId(`pill-knowledge-${secondId}`)).toBeChecked();
    await expect(page.getByTestId(`inspector-knowledge-${secondId}`)).toBeChecked();

    expect(evidence.consoleErrors, JSON.stringify(evidence.consoleErrors)).toEqual([]);
    expect(evidence.failedRequests, JSON.stringify(evidence.failedRequests)).toEqual([]);
  } finally {
    // This suite shares one backend and one data directory (workers=1).
    if (conversationId) {
      await page
        .evaluate(async (id) => {
          await fetch(`/api/chats/${id}`, { method: 'DELETE' });
        }, conversationId)
        .catch(() => undefined);
    }
    for (const id of [firstId, secondId]) {
      if (!id) continue;
      await page
        .evaluate(async (baseId) => {
          await fetch(`/api/knowledge/${baseId}`, { method: 'DELETE' });
        }, id)
        .catch(() => undefined);
    }
    await instance.cleanup();
  }
});
