import { expect, test } from '@playwright/test';
import { boot, collectEvidence, goTo } from './helpers';

/**
 * Chat tool calls must be **approved**, never executed on arrival.
 *
 * The 2026-11-23 frontend audit (H5) found that `send()` ran every `tool_calls`
 * entry inline right after the reply, so the approval bar was decoration: a model
 * could read any file in the authorized folder without the user ever seeing the
 * call. The same audit found no UI at all for authorizing a folder, which made the
 * whole read-only tool path unreachable instead.
 *
 * These tests drive the real page against the real backend. The assistant message
 * is written through the API (a model would be needed to produce one), then the
 * page is asked to render it — which is exactly the state a user reaches by
 * reloading a conversation that contains tool calls.
 *
 * Requests go through Playwright's `request` fixture with **relative** paths: the
 * configured `baseURL` is the backend under test, so no host is assembled here.
 */

test('chat does not run a persisted tool call on render and shows no local approval buttons outside a live run', async ({ page, request }) => {
  const evidence = collectEvidence(page);

  const created = await request.post('/api/chats', {
    data: { title: '', instance_id: null, model: null },
  });
  expect(created.status()).toBe(200);
  const conversation = (await created.json()) as { id: string };

  // Authorize a folder for this conversation. Without one the tool block correctly
  // refuses the call with "authorize a folder" instead of offering an approval —
  // so a test that skipped this step would be asserting the wrong state.
  const authorized = await request.patch(`/api/chats/${conversation.id}`, {
    data: { tool_root: process.env.LUNARSHROUD_TEST_TOOL_ROOT || process.cwd() },
  });
  expect(authorized.status()).toBe(200);

  // A real turn: the user asks, the model replies with a tool request. The user
  // message is written first because that is what gives the conversation its title
  // (`chat_store` derives it from the first user content) — and because a
  // tool-result pairing only makes sense after a user turn.
  const asked = await request.post(`/api/chats/${conversation.id}/messages`, {
    data: { role: 'user', content: 'Please read notes.txt for me.' },
  });
  expect(asked.status()).toBe(200);

  // A tool request as it would arrive from the model, persisted with the reply.
  const appended = await request.post(`/api/chats/${conversation.id}/messages`, {
    data: {
      role: 'assistant',
      content: 'Let me look at that file.',
      stats: {
        tool_calls: [
          {
            id: 'call_pending_1',
            type: 'function',
            function: { name: 'read_file', arguments: '{"path":"notes.txt"}' },
          },
        ],
      },
    },
  });
  expect(appended.status()).toBe(200);

  await boot(page, evidence);
  await goTo(page, 'chat');

  // Open the conversation from the sidebar. The row shows the auto-title derived
  // from the user message.
  await page.getByRole('button', { name: /Please read notes\.txt for me\./ }).first().click();
  await page.getByText('Let me look at that file.').first().waitFor({ timeout: 15_000 });

  // Persisted calls render inside a collapsed ThinkingRun block (§2.75); expand it
  // to inspect the call row without a live run driving it.
  const runHeader = page.getByRole('button').filter({ hasText: 'read_file' }).first();
  await runHeader.click();
  await expect(runHeader).toHaveAttribute('aria-expanded', 'true');

  // Under `serverRunManaged` non-live calls render as compact `run-call` rows.
  const callRow = page.locator('[data-testid="run-call"][data-tool="read_file"]');
  await expect(callRow).toBeVisible();
  await expect(callRow).toContainText('read_file');
  await expect(callRow).toContainText('notes.txt');

  // No result block exists: the tool has not run (and no fake "No output" either).
  await expect(page.locator('[data-testid="tool-result"]')).toHaveCount(0);
  await expect(callRow.getByTestId('tool-output')).toHaveCount(0);

  /*
    Stage B §2.4 (`serverRunManaged={true}`): persisted tool calls belong to the
    server-side Agent loop. Without an active run attached to this conversation,
    the page must neither offer local Allow/Deny buttons (which used to call
    `/api/chat/tools/execute`) nor fabricate a `run-approval-panel`. Live-run
    approvals are answered on `run-approval-panel` above the composer via
    `/api/agent/runs/{id}/approve-batch`.
  */
  await expect(callRow.getByTestId('tool-allow-once')).toHaveCount(0);
  await expect(callRow.getByTestId('tool-deny-refused')).toHaveCount(0);
  await expect(page.getByRole('button', { name: /^(允许执行|Allow)$/ })).toHaveCount(0);
  await expect(page.getByTestId('run-approval-panel')).toHaveCount(0);

  expect(evidence.consoleErrors, JSON.stringify(evidence.consoleErrors)).toEqual([]);
});

test('the tool folder lives in the composer pill when an instance exists', async ({
  page,
  request,
}) => {
  /*
    **The bar this test used to assert no longer exists.** `ToolFolderBar` was a
    permanent strip under the transcript; it was removed and the authorized folder
    moved into the tools pill (`ComposerPills`, 2026-11-30). The old test kept
    passing only because every run happened with no running instance and therefore
    took its `toHaveCount(0)` branch — a check of a deleted control that never ran
    its real assertion. It now names the control that owns the folder today.
  */
  const evidence = collectEvidence(page);
  await boot(page, evidence);
  await goTo(page, 'chat');

  const instances = await request.get('/api/instances');
  /*
    A `[TTS]`/`[KB]` instance is running llama-server too, but it serves no chat and
    is deliberately excluded from the chat model picker (`serves_chat: false`). The
    composer is inert under such an instance, which is correct behaviour — so the
    question this test asks is "is a **chat** model running", not "is any process".
  */
  const running = ((await instances.json()) as Array<{
    status: string;
    serves_chat?: boolean;
  }>).filter((instance) => instance.status === 'running' && instance.serves_chat !== false);
  if (running.length === 0) {
    // No instance in this environment: the composer is disabled and there is
    // nothing to point the tools at. Asserting the pill here would assert a bug.
    await expect(page.locator('[data-testid="chat-empty-load-model"]')).toBeVisible();
    expect(evidence.consoleErrors, JSON.stringify(evidence.consoleErrors)).toEqual([]);
    return;
  }

  // The pill states the authorized folder and offers to choose one.
  await expect(page.getByTestId('pill-tool-root')).toBeVisible({ timeout: 15_000 });
  await expect(page.getByTestId('pill-choose-tool-root')).toBeVisible();
  // The removed strip must stay removed.
  await expect(page.locator('[data-testid="tool-folder-bar"]')).toHaveCount(0);

  expect(evidence.consoleErrors, JSON.stringify(evidence.consoleErrors)).toEqual([]);
});
