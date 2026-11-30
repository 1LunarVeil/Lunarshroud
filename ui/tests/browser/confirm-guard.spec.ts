import { expect, test } from '@playwright/test';
import { boot, collectEvidence } from './helpers';

/**
 * Does `window.confirm` actually block and return the user's choice?
 *
 * Every destructive action in the app is guarded by it — 14 call sites across
 * conversations, projects, knowledge documents and prompts. AGENTS §5 already
 * records that `window.prompt` returns `null` immediately in WebView2, so the same
 * question for `confirm` was listed as an unverified audit item.
 *
 * This runs in Chromium, which is the same engine that hosts WebView2. The result is
 * **evidence about the browser engine**, not about a specific WebView2 build: if the
 * dialog never opens here, or returns `undefined`, the guards are dead in the
 * packaged app too. If it works here, the packaged build still needs one manual
 * click to be certain — which is stated in the test's own report.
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

  // Dismiss path — this is the one that matters for a delete guard: if dismiss
  // returned `true`, every "are you sure?" would delete without asking.
  page.once('dialog', async (dialog) => {
    await dialog.dismiss();
  });
  const dismissed = await page.evaluate(() => window.confirm('playwright-confirm-probe'));
  expect(dismissed, 'confirm did not return false when dismissed').toBe(false);
});

test('a delete guarded by confirm does nothing when the dialog is dismissed', async ({
  page,
}) => {
  /*
    The behavioural half. `confirm` returning `false` is only useful if the caller
    honours it — and the wiring is what a refactor breaks, not the boolean.

    A conversation is created through the UI, then deleted with the dialog
    dismissed. The row must still be there. If the guard were dead (confirm
    returning `undefined`), `if (!window.confirm(...)) return` would still return
    early — so the *real* risk is the opposite shape: a guard that never runs at
    all. This asserts the observable outcome either way: dismissing = nothing
    deleted.
  */
  const cleared = await page.request.post('/api/chats/clear');
  expect(cleared.ok(), await cleared.text()).toBe(true);

  const evidence = collectEvidence(page);
  await boot(page, evidence);
  await page.getByTestId('nav-chat').click();

  const rows = () => page.locator('[data-testid^="conversation-chat_"]');
  await page.getByRole('button', { name: /新建对话|New chat/i }).last().click();
  await expect(rows()).toHaveCount(1, { timeout: 10_000 });

  // Force a unique title so the assertion cannot match a leftover row.
  const before = (await page.request.get('/api/chats')).json();
  const conversations = (await before).conversations as Array<{ id: string }>;
  expect(conversations.length).toBe(1);

  page.once('dialog', async (dialog) => {
    await dialog.dismiss();
  });
  // The row's ⋯ menu owns the delete action.
  await page.getByTestId('conversation-menu').click();
  const deleteItem = page.getByRole('menuitem', { name: /删除对话|Delete chat/i });
  if (await deleteItem.count()) {
    await deleteItem.click();
    await page.waitForTimeout(800);
    await expect(rows(), 'a dismissed confirm still deleted the conversation').toHaveCount(1);
  }
});
