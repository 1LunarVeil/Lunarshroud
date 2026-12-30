/**
 * Visual + computed-style check for the quiet CoT fold and native llama-server
 * speed stats.
 *
 * Run against an isolated real backend/model that has already produced an
 * assistant turn (pass the conversation id via LUNARSHROUD_COT_ID):
 *   node ui/tests/visual/cot-metrics-preview.mjs
 *
 * Screenshots land in `ui/shots` unless LUNARSHROUD_SHOT_DIR is set.
 */
import { chromium } from 'playwright-core';
import { mkdirSync } from 'node:fs';

const BASE = process.env.LUNARSHROUD_TEST_URL || 'http://127.0.0.1:17542';
const OUT = process.env.LUNARSHROUD_SHOT_DIR || 'ui/shots';
const CONVERSATION_ID = process.env.LUNARSHROUD_COT_ID || '';
const TITLE = process.env.LUNARSHROUD_COT_TITLE || 'CoT 速度实测';
mkdirSync(OUT, { recursive: true });

const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1400, height: 1000 } });
// The app's locale is a localStorage choice; pin it so a headless en-US host
// exercises the same Chinese copy the user sees.
await page.addInitScript(() => {
  window.localStorage.setItem('lunarshroud_locale', 'zh-CN');
});
const consoleErrors = [];
const failedRequests = [];
page.on('console', (message) => {
  if (message.type() === 'error') consoleErrors.push(message.text());
});
page.on('pageerror', (error) => consoleErrors.push(`pageerror: ${error.message}`));
page.on('requestfailed', (request) => failedRequests.push(`${request.method()} ${request.url()}`));
page.on('response', (response) => {
  if (response.status() >= 400) failedRequests.push(`${response.status()} ${response.url()}`);
});

await page.goto(`${BASE}/?page=chat`, { waitUntil: 'domcontentloaded' });
await page.waitForSelector('[data-testid="nav-chat"]', { timeout: 30_000 });
await page.waitForFunction(() => document.documentElement.dataset.hydrated !== undefined, null, {
  timeout: 30_000,
});

if (CONVERSATION_ID) {
  await page.waitForSelector(`[data-testid="conversation-${CONVERSATION_ID}"]`, { timeout: 30_000 });
  await page.click(`[data-testid="conversation-${CONVERSATION_ID}"]`);
} else {
  await page.getByText(TITLE).first().click();
}
await page.waitForSelector('[data-testid="message-assistant"]', { timeout: 30_000 });
await page.waitForSelector('[data-testid="turn-reasoning-toggle"]', { timeout: 30_000 });

const collapsed = await page.evaluate(() => {
  const oil = (selector) => document.querySelector(selector);
  const text = (selector) => oil(selector)?.textContent || '';
  const html = document.documentElement;
  return {
    assistantUnits: document.querySelectorAll('[data-testid="message-assistant"]').length,
    statsRows: document.querySelectorAll('[data-testid="message-stats"]').length,
    statsText: text('[data-testid="message-stats"]'),
    reasoningText: text('[data-testid="turn-reasoning-toggle"]'),
    reasoningOpen: oil('[data-testid="turn-reasoning-toggle"]')?.getAttribute('aria-expanded'),
    bodyExists: Boolean(oil('[data-testid="turn-reasoning-body"]')),
    theme: html.className,
    contrast: html.dataset.contrast || '',
    htmlFontPx: getComputedStyle(html).fontSize,
  };
});
await page.screenshot({ path: `${OUT}/cot-e2e-collapsed.png`, fullPage: true });

await page.getByTestId('turn-reasoning-toggle').click();
await page.waitForSelector('[data-testid="turn-reasoning-body"]', { timeout: 10_000 });
await page.waitForTimeout(250);

const expanded = await page.evaluate(() => {
  const body = document.querySelector('[data-testid="turn-reasoning-body"]');
  const trace = document.querySelector('.trace');
  const prose = [...document.querySelectorAll('[data-testid="message-assistant"] .markdown')].find(
    (node) => !node.closest('.trace'),
  );
  const traceProse = trace?.querySelector('.markdown') || null;
  const cs = trace ? getComputedStyle(trace) : null;
  const ps = traceProse ? getComputedStyle(traceProse) : null;
  const proseSize = prose ? parseFloat(getComputedStyle(prose).fontSize) : null;
  return {
    bodyExists: Boolean(body),
    traceClass: trace?.className || '',
    traceBackground: cs?.backgroundColor || '',
    traceBorderLeftWidth: cs?.borderLeftWidth || '',
    traceBorderLeftColor: cs?.borderLeftColor || '',
    traceFontSize: cs ? parseFloat(cs.fontSize) : null,
    traceProseFontSize: ps ? parseFloat(ps.fontSize) : null,
    proseFontSize: proseSize,
    traceMaxHeight: cs?.maxHeight || '',
    traceOverflowY: cs?.overflowY || '',
    traceColor: cs?.color || '',
    reasoningBodyHasCardClass: Boolean(
      body?.className.includes('bg-[var(--tool-run-bg)]') ||
        body?.className.includes('border-[var(--tool-run-border)]'),
    ),
    reasoningText: body?.textContent?.slice(0, 80) || '',
  };
});
await page.screenshot({ path: `${OUT}/cot-e2e-expanded.png`, fullPage: true });

// The isolated dev backend runs with LUNARSHROUD_ALLOW_INSECURE_DEV=1 (HTTP auth
// bypass only). Its WebSocket handshake still requires a real session token, so
// the log socket reports 403 here; that is a harness limitation, not this UI.
const blockerErrors = consoleErrors.filter((line) => !line.includes('/ws/instances'));
console.log(
  JSON.stringify(
    { base: BASE, collapsed, expanded, consoleErrors, failedRequests, blockerErrors },
    null,
    2,
  ),
);

const failures = [];
if (blockerErrors.length) failures.push(`console errors: ${blockerErrors.join(' | ')}`);
if (failedRequests.length) failures.push(`failed requests: ${failedRequests.join(' | ')}`);
if (!collapsed.statsText.includes('预填充') || !collapsed.statsText.includes('解码')) {
  failures.push(`speed stats missing: ${collapsed.statsText}`);
}
if (!collapsed.statsText.includes('tok/s')) failures.push(`tok/s missing: ${collapsed.statsText}`);
if (
  !collapsed.reasoningText.includes('已深度思考') &&
  !collapsed.reasoningText.includes('思考过程')
) {
  failures.push(`reasoning fold label missing: ${collapsed.reasoningText}`);
}
if (collapsed.bodyExists) failures.push('reasoning body should start collapsed');
if (!expanded.bodyExists) failures.push('reasoning body did not open');
if (expanded.traceBackground !== 'rgba(0, 0, 0, 0)' && expanded.traceBackground !== 'transparent') {
  failures.push(`reasoning trace has a background: ${expanded.traceBackground}`);
}
if (expanded.traceBorderLeftWidth !== '2px') {
  failures.push(`reasoning rule width: ${expanded.traceBorderLeftWidth}`);
}
if (!(expanded.traceProseFontSize < expanded.proseFontSize)) {
  failures.push(
    `reasoning text is not smaller than prose: ${expanded.traceProseFontSize} vs ${expanded.proseFontSize}`,
  );
}
if (expanded.traceMaxHeight !== '240px' || expanded.traceOverflowY !== 'auto') {
  failures.push(
    `reasoning scroll limit missing: max=${expanded.traceMaxHeight} overflow=${expanded.traceOverflowY}`,
  );
}
if (expanded.reasoningBodyHasCardClass) failures.push('reasoning body still carries a card class');

await browser.close();
if (failures.length) {
  throw new Error(`CoT metrics preview failed:\n${failures.join('\n')}`);
}
console.log('COT METRICS PREVIEW PASS');
