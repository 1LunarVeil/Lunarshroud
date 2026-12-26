/**
 * Visual check of the redone chat transcript.
 *
 * Not a gate: it seeds a conversation **through the real API** and screenshots the
 * result, so the shapes can be judged by eye. The point is to reproduce the turn
 * that was reported as unreadable — six `kb_search` attempts and a long thinking
 * block — and confirm it now draws as one collapsed run.
 *
 * Run against the dev backend (`tools/dev_backend.py` on 17521):
 *   node ui/tests/visual/chat-transcript-preview.mjs
 */
import { chromium } from 'playwright-core';

const BASE = process.env.LUNARSHROUD_TEST_URL || 'http://127.0.0.1:17521';
const OUT = process.env.LUNARSHROUD_SHOT_DIR || 'ui/shots';

const thinking =
  '用户问的是"12月5日发生了什么"。我的知识库里没有直接对应这一天的条文，' +
  '需要先确认用户指的是哪一年，再看能否从已有资料里找到相关事件。' +
  '如果检索不到，应当如实说明，而不是编造一个日期相关的事件。';

const calls = [
  { id: 'call_a1', name: 'kb_search', args: { query: '12月5日 事件 历史', limit: 10 } },
  { id: 'call_a2', name: 'kb_search', args: { query: 'December 5th events history' } },
  { id: 'call_a3', name: 'memory_read_notes', args: { scope: 'project' } },
  { id: 'call_a4', name: 'kb_search', args: { query: '12月5日 历史事件' } },
  /*
    A synthetic absolute path for the `read_file` row. It must **not** look like a
    repo-relative path: `backend/tests/test_public_docs_consistency.py` scans these
    scripts for `docs/*.md`-shaped references and fails when the target does not
    exist — and it scans comments too, so naming the offending literal here would
    simply move the failure into the explanation. The path is display-only; nothing
    opens it.
  */
  { id: 'call_a5', name: 'read_file', args: { path: 'D:/scratch/example.md' } },
  { id: 'call_a6', name: 'web_search', args: { query: 'December 5 historical events' } },
];

const kbResult = JSON.stringify(
  [
    { title: '中华人民共和国密码法.pdf', page: 3, heading: '第三章 商用密码', snippet: '第二十七条 商用密码的检测认证机构应当…' },
    { title: '中华人民共和国国家安全法.pdf', page: 11, heading: '第四章 国家安全制度', snippet: '国家建立国家安全审查和监管的制度和机制…' },
    { title: '网络数据安全管理条例.docx', page: 2, heading: '第二章 网络数据安全', snippet: '网络数据处理者应当建立健全全流程数据安全管理制度…' },
  ],
  null,
  2,
);

const webResult = JSON.stringify(
  [
    { title: 'December 5 - Wikipedia', url: 'https://en.wikipedia.org/wiki/December_5', snippet: 'Events: 1945 — Flight 19 disappears…' },
    { title: 'Historical Events on December 5', url: 'https://www.onthisday.com/day/december/5', snippet: 'A chronological list of events on this day.' },
  ],
  null,
  2,
);

const answer =
  '我查了本地知识库和记忆，没有找到与「12月5日」直接相关的内容 —— 现有资料是法律法规，' +
  '不覆盖按日期编排的历史事件。\n\n' +
  '如果你想知道的是某一年 12 月 5 日发生的事，告诉我年份，我可以再检索一次；' +
  '或者打开联网搜索，让我去查公开资料。\n\n' +
  '## 检索结果概览\n\n' +
  '| 工具 | 次数 | 结果 |\n| --- | --- | --- |\n| kb_search | 4 | 3 条法条片段，与日期无关 |\n| memory_read_notes | 1 | 无笔记 |\n| read_file | 1 | 1 个文件 |\n| web_search | 1 | 未启用 |\n\n' +
  '```mermaid\nflowchart TD\n  Q[用户提问：12月5日发生了什么] --> K[检索本地知识库]\n  K --> R{命中日期相关？}\n  R -- 否 --> M[读取记忆]\n  M --> W{联网搜索已开启？}\n  W -- 是 --> S[查询公开资料]\n  W -- 否 --> A[如实说明并追问年份]\n```\n';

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
  body: JSON.stringify({ title: '12月5号发生了什么' }),
});

await api(`/api/chats/${conversation.id}/messages`, {
  method: 'POST',
  body: JSON.stringify({ role: 'user', content: '你知道12月5号发生了什么吗' }),
});

await api(`/api/chats/${conversation.id}/messages`, {
  method: 'POST',
  body: JSON.stringify({
    role: 'assistant',
    content: answer,
    reasoning: thinking,
    stats: {
      total_tokens: 2967,
      predicted_per_second: 160.4,
      elapsed_ms: 4400,
      tool_calls: calls.map((call) => ({
        id: call.id,
        type: 'function',
        function: { name: call.name, arguments: JSON.stringify(call.args) },
      })),
    },
  }),
});

for (const call of calls) {
  const content =
    call.name === 'kb_search'
      ? kbResult
      : call.name === 'web_search'
        ? webResult
        : call.name === 'read_file'
          ? '# note\n\n一条本地笔记。'
          : '{"notes": []}';
  await api(`/api/chats/${conversation.id}/messages`, {
    method: 'POST',
    body: JSON.stringify({ role: 'tool', content, tool_call_id: call.id, stats: { ok: true } }),
  });
}

const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1400, height: 1000 } });
await page.goto(`${BASE}/?page=chat`, { waitUntil: 'domcontentloaded' });
await page.waitForSelector('[data-testid="nav-chat"]', { timeout: 30_000 });
await page.waitForFunction(() => document.documentElement.dataset.hydrated !== undefined, null, {
  timeout: 30_000,
});

// Open the seeded conversation by clicking its row.
await page.getByText('12月5号发生了什么').first().click();
await page.waitForSelector('[data-testid="tool-timeline-toggle"]', { timeout: 15_000 });

/*
  Wait for the diagram to finish. Mermaid is a lazily-loaded ~665 KB chunk, so the
  first render takes a few seconds after the transcript paints; screenshotting on
  `thinking-run` alone caught the "Drawing diagram…" placeholder and made the
  feature look broken when it was merely slow.
*/
await page
  .waitForSelector('[data-testid="mermaid"] svg', { timeout: 45_000 })
  .catch(() => console.warn('mermaid did not finish rendering'));

await page.screenshot({ path: `${OUT}/transcript-collapsed.png`, fullPage: true });

// Expand the turn's tool timeline and confirm the per-tool views appear.
await page.getByTestId('tool-timeline-toggle').click();
await page.waitForSelector('[data-testid="thinking-run"]', { timeout: 15_000 });
await page.waitForTimeout(400);
await page.screenshot({ path: `${OUT}/transcript-expanded.png`, fullPage: true });

const counts = await page.evaluate(() => ({
  runs: document.querySelectorAll('[data-testid="thinking-run"]').length,
  runCalls: document.querySelectorAll('[data-testid="run-call"]').length,
  kbHits: document.querySelectorAll('[data-testid="tool-kb-hits"]').length,
  rawJsonCards: document.querySelectorAll('[data-testid="tool-args"]').length,
  tables: document.querySelectorAll('[data-testid="table-frame"]').length,
  mermaid: document.querySelectorAll('[data-testid="mermaid"]').length,
  mermaidFailed: document.querySelectorAll('[data-testid="mermaid-failed"]').length,
}));
console.log(JSON.stringify(counts, null, 2));

await browser.close();
