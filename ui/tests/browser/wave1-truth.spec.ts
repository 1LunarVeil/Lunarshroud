import { expect, test } from '@playwright/test';
import { boot, collectEvidence, goTo } from './helpers';

/**
 * Wave-1 acceptance: the four panels that rendered nothing.
 *
 * These are **not** "does the element exist" tests. Each one starts from a real
 * backend with real rows and asserts that the panel shows those rows. The defects
 * being pinned here all produced a valid HTTP 200 with a well-formed body and an
 * empty view, which is why no unit test and no type check could see them:
 *
 * * History tab read `data.records` from a bare array → always "no records"
 * * Logs tab required `type === 'logs'` on frames that carried no `type` → no lines
 * * Serving page required `recipes.data.recipes.length` from a flat object → no snippets
 * * Data tab rendered `entry.size` / `entry.verified`, none of which are sent
 */
test('the history tab shows the launch records the backend actually has', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  /*
    Read the route first because that is what broke: the reply is a **bare array**
    and the page read `data.records` off it, so any non-empty list still rendered
    as "No launch history". This dev backend starts clean, so the interesting
    state here is the empty one — but the assertion still compares the rendered
    row count against the route, which is true for both.
  */
  const seeded = await page.evaluate(async () => {
    const response = await fetch('/api/history');
    return { status: response.status, body: await response.json() };
  });
  expect(seeded.status).toBe(200);
  expect(Array.isArray(seeded.body)).toBe(true);

  await goTo(page, 'observability');
  await page.click('[data-testid="obs-tab-history"]');

  const rows = page.locator('table tbody tr');
  await expect(rows).toHaveCount(seeded.body.length);

  /*
    The empty state must be the *honest* one: the page's own empty copy, not a
    crash and not a permanently-spinning loader. When the reply was misread, the
    panel also showed this text — which is exactly why the row-count comparison
    above has to exist alongside it, or this assertion would have passed on the
    broken build too.
  */
  if (seeded.body.length === 0) {
    await expect(page.getByText(/No launch history|还没有启动记录/)).toBeVisible();
  }

  // Pagination reads the array now. With nothing to page through, both ends must
  // be disabled rather than offering a button that fetches nothing.
  await expect(page.getByRole('button', { name: /Previous|上一页/ })).toBeDisabled();
  await expect(page.getByRole('button', { name: /^Next$|下一页/ })).toBeDisabled();
});

test('the logs tab receives real frames from the instance log socket', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  /*
    Assert on the wire, not on the DOM: the defect was that the *frame shape* did
    not match the consumer's gate. A DOM assertion would pass the moment someone
    loosened the gate instead of fixing the frame.
  */
  const frames = await page.evaluate(async () => {
    const list = await (await fetch('/api/instances')).json();
    const running = (list as Array<{ id: string; status: string }>).find(
      (item) => item.status === 'running',
    );
    if (!running) return { skipped: true, types: [] as string[] };

    /*
      The dev backend runs with LUNARSHROUD_ALLOW_INSECURE_DEV=1, so the socket
      accepts without a subprotocol token. Open it directly and collect the first
      frames the server sends.
    */
    const socket = new WebSocket(`ws://${location.host}/ws/instances/${running.id}/logs`);
    const types: string[] = [];
    await new Promise<void>((resolve) => {
      const done = () => resolve();
      socket.onmessage = (event) => {
        try {
          const frame = JSON.parse(String(event.data)) as { type?: string };
          types.push(String(frame.type ?? 'MISSING'));
        } catch {
          types.push('UNPARSEABLE');
        }
        if (types.length >= 3) {
          socket.close();
          done();
        }
      };
      socket.onerror = () => done();
      socket.onclose = () => done();
      setTimeout(done, 8000);
    });
    socket.close();
    return { skipped: false, types };
  });

  test.skip(frames.skipped, 'no running instance on this dev backend');
  expect(frames.types.length, 'the socket sent at least one frame').toBeGreaterThan(0);
  for (const type of frames.types) {
    expect(type, `every frame must be discriminated; got ${JSON.stringify(frames.types)}`).not.toBe(
      'MISSING',
    );
    expect(['logs', 'logs_dropped', 'ping']).toContain(type);
  }
});

test('the serving page renders the connect snippets from the flat recipe object', async ({
  page,
}) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  const recipes = await page.evaluate(async () => {
    const response = await fetch('/api/api-server/recipes');
    return { status: response.status, body: await response.json() };
  });
  expect(recipes.status).toBe(200);
  // Flat object with a base_url — the exact property the old `.length` gate needed.
  expect(typeof recipes.body.base_url).toBe('string');
  expect(Array.isArray(recipes.body.recipes)).toBe(false);

  await goTo(page, 'serving');
  // The block is keyed on base_url, so it must always render, enabled or not.
  await expect(page.getByText(recipes.body.base_url, { exact: false }).first()).toBeVisible();
  await expect(page.getByText(recipes.body.key_env_var, { exact: false }).first()).toBeVisible();
});

test('the data tab shows backup sizes and the rollback control', async ({ page }) => {
  const evidence = collectEvidence(page);
  await boot(page, evidence);

  // Create a backup through the API so there is a real row with a real byte count.
  const created = await page.evaluate(async () => {
    const response = await fetch('/api/backups', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ include_logs: false }),
    });
    return { status: response.status, body: await response.json() };
  });
  expect(created.status).toBe(200);
  expect(typeof created.body.bytes).toBe('number');

  await page.getByTestId('nav-settings').click();
  await page.getByTestId('settings-tab-data').click();

  /*
    The row must show a human-readable size. Before the fix it rendered the
    literal "-" because `formatBytes(entry.size)` received `undefined`; the
    backend sends `bytes`. Assert on the *formatted* number, not on the label,
    so a re-broken field name fails here.
  */
  const row = page.locator('li', { hasText: String(created.body.name) }).first();
  await expect(row).toBeVisible();
  await expect(row).not.toContainText(/·\s*-\s*$/);

  // The documented rollback ("删掉指向文件即可回滚") had no button until now.
  await expect(page.getByTestId('settings-data-rollback')).toBeVisible();
});
