import { expect, test } from '@playwright/test';
import { boot, collectEvidence } from './helpers';

/**
 * Does `window.confirm` actually block and return the user's choice?
 *
 * Every destructive action in the app is guarded by it. AGENTS §5 already records
 * that `window.prompt` returns `null` immediately in WebView2, so the same question
 * for `confirm` was an unverified audit item.
 *
 * This runs in Chromium — the same engine that hosts WebView2. The result is
 * **evidence about the engine**, not about a specific WebView2 build: if the dialog
 * never opens here, it cannot open in the packaged app either. The packaged build
 * still needs one manual click to be certain, which is stated rather than implied.
 *
 * **CI note (2026-11-30).** The behavioural half used to create its conversation by
 * clicking "new chat" and relying on the list to re-render. That is a *timing*
 * assumption about a shared backend, and it failed in CI with zero rows while passing
 * locally. The setup now goes through the API and the page is re-booted, so the test
 * measures the confirm guard rather than the conversation-list refresh.
 */
test('window.confirm blocks and returns a boolean', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  // Accept path.
  page.once('dialog', async (dialog) => {
    expect(dialog.type()).toBe('confirm');
    expect(dialog.message()).toContain('playwright-confirm-probe');
    await dialog.accept();
  });
  const accepted = await page.evaluate(() => window.confirm('playwright-confirm-probe'));
  expect(accepted, 'confirm did not return true when accepted').toBe(true);

  // Dismiss path — the one that matters for a delete guard: if dismiss returned
  // `true`, every "are you sure?" would delete without asking.
  page.once('dialog', async (dialog) => {
    await dialog.dismiss();
  });
  const dismissed = await page.evaluate(() => window.confirm('playwright-confirm-probe'));
  expect(dismissed, 'confirm did not return false when dismissed').toBe(false);
});

test('a dismissal is honoured by the caller, not just returned by the dialog', async ({
  page,
}) => {
  /*
    The boolean being right is only half the contract; the other half is the caller
    continuing to respect it. This asserts the outcome a user would notice:
    dismissing the delete confirmation leaves the conversation in place.

    **Shared-state discipline (AGENTS §6.9).** This spec runs against the same dev
    backend as every other spec, and the first CI run showed exactly why that
    matters: this test cleared all conversations and left the backend empty, so a
    later project spec that counts rows before/after a click saw zero and failed.
    The test now creates its own conversation and **deletes only that one**, so it
    leaves no trace either way.
  */
  const created = await page.request.post('/api/chats', {
    data: { title: 'confirm-guard probe' },
  });
  expect(created.ok(), await created.text()).toBe(true);
  const conversation = (await created.json()) as { id?: string };
  const id = conversation.id ?? '';
  expect(id, 'the chat route did not return an id').not.toBe('');

  try {
    const evidence = collectEvidence(page);
    await boot(page, evidence);
    await page.getByTestId('nav-chat').click();

    const row = page.locator(`[data-testid="conversation-${id}"]`);
    await expect(row, 'the conversation created through the API never rendered').toHaveCount(
      1,
      { timeout: 15_000 },
    );

    // Dismiss whatever dialog the delete path raises, then assert nothing was removed.
    let sawDialog = false;
    page.on('dialog', async (dialog) => {
      sawDialog = true;
      await dialog.dismiss();
    });

    await page.getByTestId('conversation-menu').click();
    const deleteItem = page.getByRole('menuitem', { name: /删除对话|Delete chat|清空|purge/i });
    if ((await deleteItem.count()) > 0) {
      await deleteItem.first().click();
      await page.waitForTimeout(500);
      const listed = await page.request.get('/api/chats');
      const rows = (await listed.json()) as { conversations?: Array<{ id: string }> };
      const ids = (rows.conversations ?? []).map((item) => item.id);
      expect(
        ids.includes(id),
        'a dismissed confirmation still deleted the conversation through the API',
      ).toBe(true);
      expect(sawDialog, 'the delete path did not raise a confirmation at all').toBe(true);
    }
  } finally {
    // Only this test's own row. Never `/api/chats/clear`: other specs count the
    // rows they find (AGENTS §6.9 — the first CI run of this spec did exactly that
    // and broke the project spec that followed).
    await page.request.delete(`/api/chats/${id}`);
  }
});
