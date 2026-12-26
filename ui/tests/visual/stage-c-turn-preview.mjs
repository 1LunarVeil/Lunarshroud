/**
 * Visual + DOM check of the Stage C reply unit.
 *
 * Seeds one user question followed by three assistant iterations (each with a
 * tool call and paired tool result) through the real backend API, then checks
 * that the whole exchange renders as ONE reply unit with a collapsed timeline
 * and one stats/action tail. Screenshots land in `ui/shots`.
 *
 * Run against an isolated backend:
 *   node ui/tests/visual/stage-c-turn-preview.mjs
 */
import { chromium } from 'playwright-core';

const BASE = process.env.LUNARSHROUD_TEST_URL || 'http://127.0.0.1:17521';
const OUT = process.env.LUNARSHROUD_SHOT_DIR || 'ui/shots';

async function api(path, init = {}) {
  const response = await fetch(`${BASE}${path}`, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...(init.headers || {}) },
  });
  if (!response.ok) throw new Error(`${path} -> ${response.status} ${await response.text()}`);
  return response.json();
}

const conversation = await api('/api/chats', {
  method: 'POST',
  body: JSON.stringify({ title: 'Stage C 回复单元视觉验收' }),
});
const cid = conversation.id;

await api(`/api/chats/${cid}/messages`, {
  method: 'POST',
  body: JSON.stringify({ role: 'user', content: '帮我查看项目里的三份配置并汇总。' }),
});

const iterations = [
  {
    id: 'a1',
    content: '我先列出目录，找到配置文件。',
    reasoning: '用户要看三份配置，先列目录确认文件位置，再逐一读取。',
    tool: { id: 'c1', name: 'list_directory', args: { path: 'config' } },
    result: 'config/a.yaml\nconfig/b.yaml\nconfig/c.yaml',
    stats: { prompt_tokens: 120, completion_tokens: 24, total_tokens: 144, reasoning_ms: 640 },
  },
  {
    id: 'a2',
    content: '找到三份文件，继续读取第一份。',
    tool: { id: 'c2', name: 'read_file', args: { path: 'config/a.yaml' } },
    result: 'model: qwen3.5-4b\nctx: 32768',
    stats: { prompt_tokens: 210, completion_tokens: 18, total_tokens: 228 },
  },
  {
    id: 'a3',
    content:
      '三份配置都读完了：\n\n- `a.yaml`：模型 qwen3.5-4b，上下文 32768\n- `b.yaml`：默认启用流式输出\n- `c.yaml`：本地回环端口 8080\n\n没有发现互相冲突的项。',
    tool: { id: 'c3', name: 'read_file', args: { path: 'config/c.yaml' } },
    result: 'port: 8080',
    stats: {
      prompt_tokens: 380,
      completion_tokens: 92,
      total_tokens: 472,
      predicted_per_second: 42.6,
      elapsed_ms: 7300,
    },
  },
];

for (const item of iterations) {
  await api(`/api/chats/${cid}/messages`, {
    method: 'POST',
    body: JSON.stringify({
      role: 'assistant',
      content: item.content,
      reasoning: item.reasoning || '',
      stats: {
        ...item.stats,
        tool_calls: [
          {
            id: item.tool.id,
            type: 'function',
            function: { name: item.tool.name, arguments: JSON.stringify(item.tool.args) },
          },
        ],
      },
    }),
  });
  await api(`/api/chats/${cid}/messages`, {
    method: 'POST',
    body: JSON.stringify({
      role: 'tool',
      content: item.result,
      tool_call_id: item.tool.id,
      stats: { ok: true },
    }),
  });
}

const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1400, height: 1000 } });
await page.goto(`${BASE}/?page=chat`, { waitUntil: 'domcontentloaded' });
await page.waitForSelector('[data-testid="nav-chat"]', { timeout: 30_000 });
await page.waitForFunction(() => document.documentElement.dataset.hydrated !== undefined, null, {
  timeout: 30_000,
});
await page.getByText('Stage C 回复单元视觉验收').first().click();
await page.waitForSelector('[data-testid="tool-timeline-toggle"]', { timeout: 15_000 });

const collapsed = await page.evaluate(() => ({
  assistantUnits: document.querySelectorAll('[data-testid="message-assistant"]').length,
  authorChips: document.querySelectorAll('[data-testid="author-assistant"]').length,
  statsRows: document.querySelectorAll('[data-testid="message-stats"]').length,
  timelines: document.querySelectorAll('[data-testid="tool-timeline"]').length,
  reasoningFolds: document.querySelectorAll('[data-testid="turn-reasoning"]').length,
  expandedCalls: document.querySelectorAll('[data-testid="run-call"]').length,
  statsText: document.querySelector('[data-testid="message-stats"]')?.textContent || '',
}));
console.log('collapsed:', JSON.stringify(collapsed));
await page.screenshot({ path: `${OUT}/stage-c-turn-collapsed.png`, fullPage: true });

await page.getByTestId('tool-timeline-toggle').click();
await page.waitForSelector('[data-testid="run-call"]', { timeout: 10_000 });
await page.getByTestId('turn-reasoning-toggle').click();
await page.waitForTimeout(300);
const expanded = await page.evaluate(() => ({
  callRows: document.querySelectorAll('[data-testid="run-call"]').length,
  reasoningScrollHeight: document.querySelector('[data-testid="turn-reasoning"] .trace')?.getBoundingClientRect().height || 0,
  approvalCards: document.querySelectorAll('[data-testid="tool-calls"]').length,
}));
console.log('expanded:', JSON.stringify(expanded));
await page.screenshot({ path: `${OUT}/stage-c-turn-expanded.png`, fullPage: true });

if (
  collapsed.assistantUnits !== 1 ||
  collapsed.authorChips !== 1 ||
  collapsed.statsRows !== 1 ||
  collapsed.timelines !== 1 ||
  collapsed.reasoningFolds !== 1 ||
  collapsed.expandedCalls !== 0 ||
  expanded.callRows !== 3 ||
  expanded.approvalCards !== 0 ||
  expanded.reasoningScrollHeight > 240
) {
  throw new Error('Stage C reply unit DOM assertion failed');
}
console.log('STAGE C TURN PREVIEW PASS');
await browser.close();
