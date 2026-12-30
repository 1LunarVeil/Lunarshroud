import {
  expect,
  test,
  type APIRequestContext,
  type Locator,
  type Page,
  type TestInfo,
} from '@playwright/test';
import fs from 'node:fs/promises';
import path from 'node:path';
import { boot, collectEvidence } from './helpers';

/**
 * Real-model acceptance — gated on a real llama-server + real GGUF.
 *
 * Why this file exists (user requirement, 2026-12-28): "往后的验收不得用 smoke 进行糊弄，
 * 必须随机选用 <model root> 下的真实模型进行运行验收通过". Every other browser spec
 * stubs the engine, so none of them can observe the three things users hit with a real
 * model:
 *
 *  1. `POST /api/instances` only **spawns** the process and answers `status=starting`.
 *     llama-server answers `/health` only after the weights are loaded (seconds to
 *     minutes). Announcing "实例已启动 / Instance started" before the backend reports
 *     `running` is a lie — and the old code announced it even when the process then
 *     failed (AGENTS §2.20 / §2.53).
 *  2. The chat page must become usable **on its own** once the instance is `running`.
 *     The reported defect: the composer stayed disabled ("没有运行中的实例") until an
 *     unrelated pill (web search etc.) was clicked to shake the stale query loose.
 *  3. A real prompt must produce a real reply, written through the server run loop and
 *     rendered in the transcript (not a canned SSE frame from a stub).
 *
 * Machine inputs come from the environment only (AGENTS §6.9):
 *   LUNARSHROUD_TEST_REAL_MODEL                 a real chat .gguf (required to run)
 *   LUNARSHROUD_TEST_REAL_RUNTIME_ID            optional runtime profile id to select
 *   LUNARSHROUD_TEST_REAL_FAILING_MODEL         optional real .gguf that passes preflight
 *                                               but fails to load on the selected runtime
 *   LUNARSHROUD_TEST_REAL_FAILING_RUNTIME_ID    optional runtime profile id for that one
 *   LUNARSHROUD_TEST_REAL_PROMPT                prompt (default: 请只回复：好)
 *   LUNARSHROUD_EVIDENCE_DIR                    optional directory for screenshots/JSON
 *
 * Without `LUNARSHROUD_TEST_REAL_MODEL` both tests skip **inside the test body first**
 * (AGENTS §6.11) so the default `npm run test:browser` matrix reports them skipped, not
 * failed and not passed. The assertions are deliberately not relaxed to "the toast
 * exists": they pin the ordering between the API state and the success notice, and the
 * composer becoming enabled without any pill click.
 */

const MODEL = process.env.LUNARSHROUD_TEST_REAL_MODEL || '';
const RUNTIME_ID = process.env.LUNARSHROUD_TEST_REAL_RUNTIME_ID || '';
const FAILING_MODEL = process.env.LUNARSHROUD_TEST_REAL_FAILING_MODEL || '';
const FAILING_RUNTIME_ID = process.env.LUNARSHROUD_TEST_REAL_FAILING_RUNTIME_ID || '';
const PROMPT = process.env.LUNARSHROUD_TEST_REAL_PROMPT || '请只回复：好';

/** Success announcements that must never precede `status === 'running'`. */
const SUCCESS_NOTICE = /实例已启动|Instance started|加载成功|Loaded successfully/i;
/** Failure announcements a failed load must surface. */
const FAILURE_NOTICE = /启动失败|Launch failed|加载失败|failed|error/i;

interface InstanceRow {
  id: string;
  status: string;
  model_path?: string;
  port?: number;
  error_message?: string | null;
  name?: string;
}

interface TimelineEntry {
  t: number;
  kind: string;
  detail: string;
}

interface LaunchState {
  firstRunning?: { t: number; id: string; port?: number };
  firstFailed?: { t: number; id: string; error?: string | null };
  firstSuccessToast?: { t: number; text: string; apiStatus: string | null };
  firstErrorToast?: { t: number; text: string };
  lastStatus: string | null;
  instanceId: string | null;
  stopped: boolean;
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/**
 * Poll the API and the page in parallel with the launch.
 *
 * The API poll is independent of the UI: it is the authoritative timeline of when the
 * backend first reported `running` / `failed`. The toast probe records what was on
 * screen and, crucially, **which API state was last observed when the notice appeared**
 * — that is what separates "announced after running" from "announced at spawn".
 */
function startLaunchMonitor(page: Page, request: APIRequestContext, model: string) {
  const t0 = Date.now();
  const timeline: TimelineEntry[] = [];
  const seenStatus = new Map<string, string>();
  const state: LaunchState = {
    lastStatus: null,
    instanceId: null,
    stopped: false,
  };
  timeline.push({ t: 0, kind: 'note', detail: `monitor start: model=${model}` });

  const mark = (kind: string, detail: string): number => {
    const at = Date.now() - t0;
    timeline.push({ t: at, kind, detail });
    return at;
  };

  const loop = (async () => {
    let lastToastProbe = 0;
    while (!state.stopped) {
      try {
        const res = await request.get('/api/instances');
        if (res.ok()) {
          const list = (await res.json()) as InstanceRow[];
          const mine = list.filter((row) => row.model_path === model);
          for (const row of mine) {
            const previous = seenStatus.get(row.id);
            if (previous !== row.status) {
              seenStatus.set(row.id, row.status);
              timeline.push({
                t: Date.now() - t0,
                kind: 'status',
                detail: `${row.id} ${previous ?? 'new'} -> ${row.status} port=${row.port ?? '?'}${
                  row.error_message ? ` error=${row.error_message}` : ''
                }`,
              });
            }
            if (row.status === 'running' && !state.firstRunning) {
              state.firstRunning = { t: Date.now() - t0, id: row.id, port: row.port };
            }
            if (row.status === 'failed' && !state.firstFailed) {
              state.firstFailed = { t: Date.now() - t0, id: row.id, error: row.error_message };
            }
          }
          const newest = mine.filter((row) =>
            ['starting', 'running', 'failed'].includes(row.status),
          ).at(-1);
          if (newest) {
            state.lastStatus = newest.status;
            state.instanceId = newest.id;
          }
        }
      } catch {
        /* the page or backend may be mid-navigation; the next tick retries */
      }

      // Probe the DOM for toasts at a lower cadence than the API so the monitor
      // does not compete with the user actions (fill/click) on the page channel.
      if (
        (!state.firstSuccessToast || !state.firstErrorToast) &&
        Date.now() - lastToastProbe >= 250
      ) {
        lastToastProbe = Date.now();
        try {
          const texts = (await page.locator('[data-sonner-toast]').allTextContents())
            .map((text) => text.trim())
            .filter(Boolean);
          if (!state.firstSuccessToast) {
            const hit = texts.find((text) => SUCCESS_NOTICE.test(text));
            if (hit) {
              state.firstSuccessToast = {
                t: Date.now() - t0,
                text: hit,
                apiStatus: state.lastStatus,
              };
              timeline.push({
                t: Date.now() - t0,
                kind: 'toast-success',
                detail: `${hit} | API status at observation: ${state.lastStatus ?? 'none'}`,
              });
            }
          }
          if (!state.firstErrorToast) {
            const hit = texts.find(
              (text) => FAILURE_NOTICE.test(text) && !SUCCESS_NOTICE.test(text),
            );
            if (hit) {
              state.firstErrorToast = { t: Date.now() - t0, text: hit };
              timeline.push({ t: Date.now() - t0, kind: 'toast-error', detail: hit });
            }
          }
        } catch {
          /* page may be navigating */
        }
      }
      await sleep(100);
    }
  })();

  return {
    state,
    timeline,
    mark,
    async stop() {
      state.stopped = true;
      // Never let a wedged page call keep the test alive past its verdict.
      await Promise.race([loop.catch(() => undefined), sleep(1_500)]);
    },
  };
}

async function attachJson(testInfo: TestInfo, name: string, data: unknown): Promise<void> {
  const body = JSON.stringify(data, null, 2);
  await testInfo.attach(name, { body: Buffer.from(body, 'utf-8'), contentType: 'application/json' });
  const dir = process.env.LUNARSHROUD_EVIDENCE_DIR;
  if (dir) {
    try {
      await fs.mkdir(dir, { recursive: true });
      await fs.writeFile(path.join(dir, name), body, 'utf-8');
    } catch {
      /* evidence writing must not mask the product result */
    }
  }
}

async function attachScreenshot(
  page: Page,
  testInfo: TestInfo,
  name: string,
): Promise<void> {
  /*
    Viewport only, no animation/`fullPage` options, with a hard cap. Measured
    2026-12-28: `fullPage: true` hung on the chat page, and `animations: 'disabled'`
    (with a running spinner/shimmer on the page) never returned either — the
    pending protocol call then wedged subsequent `fill` on the same page until the
    test timeout. Playwright's own failure screenshot (plain viewport) works, so
    capture the same way and only after page interaction is done.
  */
  let buffer: Buffer | null = null;
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    buffer = await Promise.race([
      page.screenshot({ timeout: 8_000 }),
      new Promise<null>((resolve) => {
        timer = setTimeout(() => resolve(null), 10_000);
      }),
    ]);
  } catch {
    buffer = null;
  } finally {
    if (timer) clearTimeout(timer);
  }
  if (!buffer) return;
  try {
    await testInfo.attach(name, { body: buffer, contentType: 'image/png' });
  } catch {
    /* attaching evidence must not replace the real failure */
  }
  const dir = process.env.LUNARSHROUD_EVIDENCE_DIR;
  if (dir) {
    try {
      await fs.mkdir(dir, { recursive: true });
      await fs.writeFile(path.join(dir, name), buffer);
    } catch {
      /* best effort */
    }
  }
}

/** Open the parameter editor through the real command palette, like a user would. */
async function openParamsFor(page: Page, model: string, runtimeId: string) {
  await page.keyboard.press('Control+k');
  await page.locator('input[aria-controls="command-list"]').fill('Load model');
  await page.keyboard.press('Enter');
  const dialog = page.getByTestId('params-dialog');
  await expect(dialog).toBeVisible({ timeout: 20_000 });
  await page.locator('#param-model-path').fill(model);
  // The schema/defaults queries decide when the launch controls exist. They are not
  // instant: wait for the real controls instead of a fixed sleep.
  await expect(page.locator('#param-ctx_size')).toBeVisible({ timeout: 20_000 });
  await expect
    .poll(async () => (await page.locator('#param-ctx_size').inputValue()).trim() !== '', {
      timeout: 20_000,
    })
    .toBe(true);
  if (runtimeId) {
    const select = page.getByTestId('param-runtime-select');
    await expect(select).toBeVisible({ timeout: 15_000 });
    await select.selectOption(runtimeId);
    await expect(select).toHaveValue(runtimeId);
    await expect
      .poll(async () => (await page.locator('#param-ctx_size').inputValue()).trim() !== '', {
        timeout: 20_000,
      })
      .toBe(true);
  }
  return dialog;
}

/**
 * Click "立即启动 / Launch now" and stand ready to accept the warning-only preflight
 * dialog (e.g. a cold capability cache). A genuinely blocked preflight is a failure:
 * the launch never happened, so asserting about its toast would be meaningless.
 */
async function clickLaunch(
  dialog: Locator,
  page: Page,
  monitor: ReturnType<typeof startLaunchMonitor>,
) {
  const launchButton = dialog.getByRole('button', { name: /立即启动|Launch now/ });
  await expect(launchButton).toBeEnabled({ timeout: 15_000 });
  const clickAt = monitor.mark('click', 'clicked the Launch now button in the parameter editor');
  await launchButton.click();

  let sawBusy = false;
  let sawStatus = false;
  let sawPreflight = false;
  let preflightText = '';
  for (let i = 0; i < 40; i += 1) {
    if (!sawBusy) {
      const busy = await launchButton.getAttribute('aria-busy').catch(() => null);
      if (busy === 'true') {
        sawBusy = true;
        monitor.mark('ui', 'launch button shows aria-busy=true (loading)');
      }
    }
    if (!sawStatus) {
      const status = page.getByTestId('params-launch-status');
      if ((await status.count().catch(() => 0)) > 0) {
        sawStatus = true;
        const text = (await status.innerText().catch(() => '')).trim();
        monitor.mark('ui', `launch status notice: ${text}`);
      }
    }
    const preflight = page.getByTestId('preflight-dialog');
    if ((await preflight.count().catch(() => 0)) > 0) {
      sawPreflight = true;
      preflightText = (await preflight.innerText().catch(() => '')).trim();
      monitor.mark('ui', `preflight dialog: ${preflightText.slice(0, 400)}`);
      const anyway = page.getByTestId('preflight-launch-anyway');
      if ((await anyway.count().catch(() => 0)) > 0) {
        await anyway.click().catch(() => undefined);
        await expect(preflight).toHaveCount(0, { timeout: 5_000 }).catch(() => undefined);
        monitor.mark('ui', 'accepted the warning-only preflight ("launch anyway")');
        continue;
      }
      throw new Error(`preflight blocked the launch: ${preflightText}`);
    }
    // Once loading is visible, give a late preflight a fair chance to appear.
    if (sawBusy && Date.now() - clickAt > 1_800) break;
    await page.waitForTimeout(100);
  }
  return { clickAt, sawBusy, sawStatus, sawPreflight, preflightText };
}

async function waitForLaunchOutcome(
  monitor: ReturnType<typeof startLaunchMonitor>,
  page: Page,
  timeoutMs: number,
): Promise<'running' | 'failed' | 'timeout'> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (monitor.state.firstRunning) return 'running';
    if (monitor.state.firstFailed) return 'failed';
    await page.waitForTimeout(200);
  }
  return 'timeout';
}

async function stopInstancesForModel(request: APIRequestContext, model: string): Promise<void> {
  try {
    const res = await request.get('/api/instances');
    if (!res.ok()) return;
    const list = (await res.json()) as InstanceRow[];
    for (const row of list.filter((item) => item.model_path === model)) {
      await request
        .post(`/api/instances/${encodeURIComponent(row.id)}/stop`, { data: { force: true } })
        .catch(() => undefined);
      await request.delete(`/api/instances/${encodeURIComponent(row.id)}`).catch(() => undefined);
    }
  } catch {
    /* cleanup must not mask the test result */
  }
}

interface ReplyEvidence {
  conversationId: string;
  assistantContent: string;
  messageCount: number;
  elapsedMs: number;
  userContent?: string;
}

/**
 * Wait until the **real** assistant reply is persisted, not just streamed into a DOM
 * node. A run that never lands in the DB is a failed acceptance even if a bubble
 * flickers on screen (AGENTS §6.10: read storage state).
 */
async function waitForAssistantReply(
  request: APIRequestContext,
  prompt: string,
  timeoutMs: number,
): Promise<ReplyEvidence> {
  const started = Date.now();
  const deadline = started + timeoutMs;
  let last: unknown = null;
  while (Date.now() < deadline) {
    try {
      const res = await request.get('/api/chats?limit=100');
      if (res.ok()) {
        const body = (await res.json()) as { conversations?: Array<{ id: string }> };
        /*
          Scan every conversation, not only ids created after the snapshot: the
          pill/reload fallback can create an empty conversation before the prompt
          is sent, and the run then appends to that existing row. The prompt is
          unique in the isolated data directory, so matching it on the persisted
          user message identifies the right conversation in both paths.
        */
        for (const conversation of body.conversations ?? []) {
          const detailRes = await request.get(
            `/api/chats/${encodeURIComponent(conversation.id)}`,
          );
          if (!detailRes.ok()) continue;
          const detail = (await detailRes.json()) as {
            id: string;
            messages?: Array<{ role?: string; content?: unknown }>;
          };
          const messages = detail.messages ?? [];
          const userIndex = messages.findIndex(
            (message) =>
              message.role === 'user' &&
              typeof message.content === 'string' &&
              message.content.includes(prompt.slice(0, 4)),
          );
          if (userIndex < 0) continue;
          const user = messages[userIndex];
          if (!user) continue;
          const assistants = messages
            .slice(userIndex + 1)
            .filter(
              (message) =>
                message.role === 'assistant' &&
                typeof message.content === 'string' &&
                message.content.trim().length > 0,
            );
          if (assistants.length > 0) {
            const assistant = assistants.at(-1);
            return {
              conversationId: conversation.id,
              assistantContent: String(assistant?.content ?? ''),
              messageCount: messages.length,
              elapsedMs: Date.now() - started,
              userContent: typeof user.content === 'string' ? user.content : undefined,
            };
          }
          last = {
            conversationId: conversation.id,
            messages: messages.map((message) => ({
              role: message.role,
              contentLength:
                typeof message.content === 'string' ? message.content.length : 0,
            })),
          };
        }
      }
    } catch {
      /* the run may still be writing; retry */
    }
    await sleep(500);
  }
  throw new Error(
    `no real assistant reply was persisted within ${timeoutMs}ms; last=${JSON.stringify(last)}`,
  );
}

test('real model launch: success is reported only after the instance is running, the composer becomes usable without a pill click, and a real prompt gets a real reply', async ({
  page,
  request,
}, testInfo) => {
  test.skip(
    !MODEL,
    'set LUNARSHROUD_TEST_REAL_MODEL to a real chat .gguf (and start the isolated backend) to run real-model acceptance',
  );
  test.setTimeout(420_000);

  const evidence = collectEvidence(page);
  const monitor = startLaunchMonitor(page, request, MODEL);
  const network: Array<{
    t: number;
    method: string;
    path: string;
    status: number;
    bodyStatus?: string;
  }> = [];
  const t0 = Date.now();
  page.on('response', (response) => {
    const url = response.url();
    if (!url.includes('/api/instances')) return;
    void (async () => {
      let bodyStatus: string | undefined;
      try {
        const body = (await response.json()) as { status?: string } | unknown;
        if (body && typeof body === 'object' && 'status' in body) {
          bodyStatus = String((body as { status?: unknown }).status);
        }
      } catch {
        /* the list endpoint has no status field */
      }
      let pathname = url;
      try {
        pathname = new URL(url).pathname;
      } catch {
        /* keep the raw URL */
      }
      network.push({
        t: Date.now() - t0,
        method: response.request().method(),
        path: pathname,
        status: response.status(),
        bodyStatus,
      });
    })();
  });

  let composerReadyWithoutPill = false;
  let composerReadyMs = 0;
  let pillClickHelped: boolean | null = null;
  let pillClickError: string | null = null;
  let reloadNeeded = false;
  let stuckState: Record<string, unknown> | null = null;
  let launchInfo: Awaited<ReturnType<typeof clickLaunch>> | null = null;
  let outcome: 'running' | 'failed' | 'timeout' | 'not-started' = 'not-started';
  let reply: ReplyEvidence | null = null;
  let uiShowsReply: boolean | null = null;
  let uiTranscriptSample = '';
  let sendStartedAt: number | null = null;

  try {
    await boot(page, evidence);
    const dialog = await openParamsFor(page, MODEL, RUNTIME_ID);
    launchInfo = await clickLaunch(dialog, page, monitor);

    outcome = await waitForLaunchOutcome(monitor, page, 180_000);
    if (outcome === 'timeout') {
      throw new Error(
        `real model ${MODEL} never reached running/failed within 180s; timeline=${JSON.stringify(monitor.timeline)}`,
      );
    }
    expect(
      outcome,
      `real model failed to load (${JSON.stringify(monitor.state.firstFailed)}); timeline=${JSON.stringify(monitor.timeline)}`,
    ).toBe('running');

    // Give a late (but still legitimate) success notice a window to appear.
    if (!monitor.state.firstSuccessToast) {
      const waitToast = Date.now() + 8_000;
      while (Date.now() < waitToast && !monitor.state.firstSuccessToast) {
        await page.waitForTimeout(100);
      }
    }

    /*
      DEFECT (a): the success notice must not exist before the API says running.
      Recording the API state observed at toast time makes the failure unambiguous:
      "starting" there is the exact user-visible lie (AGENTS §2.20 / §2.53).
    */
    expect
      .soft(
        monitor.state.firstSuccessToast,
        `no success notice (${SUCCESS_NOTICE}) appeared after the instance reached running; timeline=${JSON.stringify(monitor.timeline)}`,
      )
      .toBeTruthy();
    if (monitor.state.firstSuccessToast) {
      expect
        .soft(
          monitor.state.firstSuccessToast.apiStatus,
          `success notice "${monitor.state.firstSuccessToast.text}" appeared at t=${monitor.state.firstSuccessToast.t}ms while the API last reported status=${monitor.state.firstSuccessToast.apiStatus}; firstRunning=${JSON.stringify(monitor.state.firstRunning)}; timeline=${JSON.stringify(monitor.timeline)}`,
        )
        .toBe('running');
      if (monitor.state.firstRunning) {
        expect
          .soft(
            monitor.state.firstSuccessToast.t,
            `success notice at t=${monitor.state.firstSuccessToast.t}ms preceded first API running at t=${monitor.state.firstRunning.t}ms`,
          )
          .toBeGreaterThanOrEqual(monitor.state.firstRunning.t);
      }
    }

    // The product must have landed on the chat page (AGENTS §2.53).
    await expect(page.getByTestId('chat-surface')).toBeVisible({ timeout: 20_000 });
    const textarea = page.locator('[data-testid="composer"] textarea').first();
    await expect(textarea).toBeVisible({ timeout: 20_000 });

    /*
      DEFECT (b): after the backend is running, wait for the composer to enable on its
      own. No pill is clicked before this measurement. A fix that only enables after a
      pill click leaves this false.
    */
    const readyStarted = Date.now();
    const readyDeadline = readyStarted + 12_000;
    while (Date.now() < readyDeadline) {
      if (await textarea.isEnabled().catch(() => false)) {
        composerReadyWithoutPill = true;
        break;
      }
      await page.waitForTimeout(150);
    }
    composerReadyMs = Date.now() - readyStarted;
    monitor.mark(
      'ui',
      `composer enabled without any pill click: ${composerReadyWithoutPill} after ${composerReadyMs}ms (backend already running)`,
    );

    stuckState = {
      apiStatusAtNow: monitor.state.lastStatus,
      composerDisabled: await textarea.isDisabled().catch(() => null),
      composerPlaceholder: await textarea.getAttribute('placeholder').catch(() => null),
      emptyLoadModelButtonCount: await page
        .getByTestId('chat-empty-load-model')
        .count()
        .catch(() => -1),
      noRunningInstanceTextCount: await page
        .getByText(/没有运行中的实例|No running instances/)
        .count()
        .catch(() => -1),
      /*
        Optional reads must not wait: `innerText()` on a locator that matches nothing
        waits until the test timeout (420 s), which wedged this spec on the healthy
        path where `chat-inline-error` is absent. `allInnerTexts()` is immediate and
        returns [] when there is no match.
      */
      inlineError: (
        await page
          .getByTestId('chat-inline-error')
          .allInnerTexts()
          .catch(() => [])
      ).join('\n'),
      toastTexts: await page
        .locator('[data-sonner-toast]')
        .allTextContents()
        .catch(() => []),
    };
    expect
      .soft(
        composerReadyWithoutPill,
        `composer stayed disabled ${composerReadyMs}ms after the backend reported running, with no pill clicked; state=${JSON.stringify(stuckState)}; timeline=${JSON.stringify(monitor.timeline)}`,
      )
      .toBe(true);

    /*
      From here on we deliberately unblock the page to measure the rest of the real
      chain (send + reply) for the report. This does not weaken the assertion above:
      the acceptance required readiness **before** any of these actions.
    */
    if (!composerReadyWithoutPill) {
      try {
        await page.getByTestId('pill-web-search').click({ timeout: 3_000 });
      } catch (error) {
        /* the pill click is part of the defect evidence, not a requirement */
        pillClickError = error instanceof Error ? error.message : String(error);
      }
      const pillDeadline = Date.now() + 6_000;
      pillClickHelped = false;
      while (Date.now() < pillDeadline) {
        if (await textarea.isEnabled().catch(() => false)) {
          pillClickHelped = true;
          break;
        }
        await page.waitForTimeout(150);
      }
      monitor.mark('ui', `after clicking pill-web-search, composer enabled: ${pillClickHelped}`);
      // Put web search back off so the probe prompt is a plain chat turn.
      if (pillClickHelped) {
        const chip = page.getByTestId('composer-web-chip');
        if ((await chip.count().catch(() => 0)) > 0) {
          await page.getByTestId('pill-web-search').click().catch(() => undefined);
          await page.waitForTimeout(300);
        }
      }
    }
    if (!composerReadyWithoutPill && !pillClickHelped) {
      await page.reload({ waitUntil: 'domcontentloaded' });
      await page.waitForSelector('[data-testid="nav-chat"]', { timeout: 20_000 });
      await page.waitForSelector('html[data-hydrated="true"]', { timeout: 20_000 }).catch(
        () => undefined,
      );
      await expect(page.getByTestId('chat-surface')).toBeVisible({ timeout: 20_000 });
      const reloadDeadline = Date.now() + 15_000;
      reloadNeeded = false;
      while (Date.now() < reloadDeadline) {
        if (await textarea.isEnabled().catch(() => false)) {
          reloadNeeded = true;
          break;
        }
        await page.waitForTimeout(200);
      }
      monitor.mark('ui', `after a full page reload, composer enabled: ${reloadNeeded}`);
    }

    if (composerReadyWithoutPill || pillClickHelped || reloadNeeded) {
      // Retrying assertion (not a one-shot read whose failure would be swallowed):
      // the earlier defect was a composer that stayed disabled.
      await expect(
        textarea,
        `composer must be enabled before sending; state=${JSON.stringify(stuckState)}`,
      ).toBeEnabled({ timeout: 5_000 });
      await textarea.fill(PROMPT, { timeout: 15_000 });
      await expect(textarea).toHaveValue(PROMPT);
      const sendButton = page.getByTestId('composer-send');
      await expect(sendButton).toBeEnabled({ timeout: 5_000 });
      const sendAt = monitor.mark('click', `send real prompt: ${PROMPT}`);
      sendStartedAt = sendAt;
      await sendButton.click();

      reply = await waitForAssistantReply(request, PROMPT, 150_000);
      monitor.mark(
        'reply',
        `assistant reply persisted after ${reply.elapsedMs}ms in conversation ${reply.conversationId}: ${JSON.stringify(reply.assistantContent.slice(0, 120))}`,
      );

      // The reply must also reach the transcript, not just the database.
      const assistantBubbles = page.locator('[data-testid="message-assistant"]');
      await expect(assistantBubbles.first()).toBeVisible({ timeout: 30_000 }).catch(() => undefined);
      const uiText = (await assistantBubbles.allInnerTexts().catch(() => [])).join('\n');
      uiTranscriptSample = uiText.slice(0, 400);
      const plain = reply.assistantContent
        .replace(/[`*_#>~[\]()]/g, '')
        .replace(/\s+/g, ' ')
        .trim();
      const needles = [plain.slice(0, 10), plain.slice(-10)].filter((text) => text.length >= 2);
      /*
        A one-character reply ("好") is a real reply. Slicing to 2+ characters for
        the needle would leave an empty list and mark it missing — fall back to
        the full text for short replies.
      */
      uiShowsReply =
        plain.length === 0
          ? false
          : needles.length === 0
            ? uiText.includes(plain)
            : needles.some((needle) => uiText.includes(needle));
      expect
        .soft(
          uiShowsReply,
          `the persisted assistant reply "${reply.assistantContent.slice(0, 80)}" did not appear in [data-testid="message-assistant"]; uiText=${JSON.stringify(uiTranscriptSample)}`,
        )
        .toBe(true);
    } else {
      monitor.mark('reply', 'skipped real send: composer could not be enabled even via fallbacks');
    }
  } finally {
    await monitor.stop();
    const finalEvidence = {
      model: MODEL,
      runtimeId: RUNTIME_ID || null,
      prompt: PROMPT,
      outcome,
      launchInfo,
      firstRunning: monitor.state.firstRunning ?? null,
      firstFailed: monitor.state.firstFailed ?? null,
      firstSuccessToast: monitor.state.firstSuccessToast ?? null,
      firstErrorToast: monitor.state.firstErrorToast ?? null,
      composerReadyWithoutPill,
      composerReadyMs,
      pillClickHelped,
      pillClickError,
      reloadNeeded,
      stuckState,
      sendStartedAt,
      reply,
      uiShowsReply,
      uiTranscriptSample,
      timeline: monitor.timeline,
      pageNetwork: network,
      consoleErrors: evidence.consoleErrors,
      failedRequests: evidence.failedRequests,
    };
    await attachJson(testInfo, 'main-evidence.json', finalEvidence);
    await attachScreenshot(page, testInfo, 'main-final.png');
    await stopInstancesForModel(request, MODEL);
  }

  expect(
    evidence.consoleErrors,
    `console errors during real-model launch: ${JSON.stringify(evidence.consoleErrors, null, 2)}`,
  ).toEqual([]);
});

test('real model that fails during load never shows the success notice and surfaces the failure', async ({
  page,
  request,
}, testInfo) => {
  test.skip(
    !MODEL,
    'set LUNARSHROUD_TEST_REAL_MODEL so the real-model acceptance gate is explicitly enabled',
  );
  test.skip(
    !FAILING_MODEL,
    'set LUNARSHROUD_TEST_REAL_FAILING_MODEL to a real .gguf that passes preflight but fails to load',
  );
  test.setTimeout(180_000);

  const evidence = collectEvidence(page);
  const monitor = startLaunchMonitor(page, request, FAILING_MODEL);
  let launchInfo: Awaited<ReturnType<typeof clickLaunch>> | null = null;
  let outcome: 'running' | 'failed' | 'timeout' | 'not-started' = 'not-started';
  let inlineErrorText = '';
  let paramsStillOpen = false;

  try {
    await boot(page, evidence);
    const dialog = await openParamsFor(page, FAILING_MODEL, FAILING_RUNTIME_ID);
    launchInfo = await clickLaunch(dialog, page, monitor);

    outcome = await waitForLaunchOutcome(monitor, page, 90_000);
    // Wait past the moment a delayed success notice could still be queued.
    await page.waitForTimeout(2_500);
    paramsStillOpen = await page
      .getByTestId('params-dialog')
      .isVisible()
      .catch(() => false);
    inlineErrorText = (
      await page
        .getByTestId('params-launch-error')
        .allInnerTexts()
        .catch(() => [])
    ).join('\n');
    if (!inlineErrorText) {
      inlineErrorText = (
        await page
          .getByTestId('models-launch-error')
          .allInnerTexts()
          .catch(() => [])
      ).join('\n');
    }
  } finally {
    await monitor.stop();
    const finalEvidence = {
      model: FAILING_MODEL,
      runtimeId: FAILING_RUNTIME_ID || null,
      outcome,
      launchInfo,
      firstRunning: monitor.state.firstRunning ?? null,
      firstFailed: monitor.state.firstFailed ?? null,
      firstSuccessToast: monitor.state.firstSuccessToast ?? null,
      firstErrorToast: monitor.state.firstErrorToast ?? null,
      inlineErrorText,
      paramsStillOpen,
      timeline: monitor.timeline,
      consoleErrors: evidence.consoleErrors,
      failedRequests: evidence.failedRequests,
    };
    await attachJson(testInfo, 'failure-evidence.json', finalEvidence);
    await attachScreenshot(page, testInfo, 'failure-final.png');
    await stopInstancesForModel(request, FAILING_MODEL);
  }

  /*
    DEFECT (a), failure half: a model that never became ready must not produce the
    success announcement — in the old code the toast fired from the spawn response
    ("starting"), before the process exited with the load error.
  */
  expect
    .soft(
      monitor.state.firstFailed,
      `the deliberately incompatible model never reached status=failed within 90s; timeline=${JSON.stringify(monitor.timeline)}`,
    )
    .toBeTruthy();
  expect
    .soft(
      monitor.state.firstSuccessToast,
      `a success notice was shown for a model that failed to load: ${JSON.stringify(monitor.state.firstSuccessToast)}; timeline=${JSON.stringify(monitor.timeline)}`,
    )
    .toBeUndefined();
  const errorSurfaced = Boolean(monitor.state.firstErrorToast) || inlineErrorText.trim().length > 0;
  expect
    .soft(
      errorSurfaced,
      `the load failure was not surfaced (no error toast, no inline launch error); toast=${JSON.stringify(monitor.state.firstErrorToast)}; inline=${JSON.stringify(inlineErrorText)}; timeline=${JSON.stringify(monitor.timeline)}`,
    )
    .toBe(true);
  expect(
    evidence.consoleErrors,
    `console errors during a failed real-model launch: ${JSON.stringify(evidence.consoleErrors, null, 2)}`,
  ).toEqual([]);
});
