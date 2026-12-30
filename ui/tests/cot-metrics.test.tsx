import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { getLocale, setLocale } from '@/lib/i18n';
import { buildChatStats } from '@/lib/ported/chatStream';
import type { ChatMessage } from '@/lib/api/types';
import { AssistantTurnView } from '@/components/chat/AssistantTurnView';
import { ThinkingRun } from '@/components/chat/ThinkingRun';
import type { SegmentCall } from '@/features/chat/turnSegments';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: ReturnType<typeof createRoot>;
let savedLocale: string;

beforeEach(() => {
  savedLocale = getLocale();
  setLocale('zh-CN');
  Element.prototype.scrollIntoView = () => {};
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  setLocale(savedLocale as 'zh-CN' | 'en-US');
});

const readCall = (id: string): SegmentCall['call'] => ({
  id,
  type: 'function',
  function: { name: 'read_file', arguments: JSON.stringify({ path: 'notes.txt' }) },
});

const callEntry = (id: string): SegmentCall => ({
  call: readCall(id),
  args: { path: 'notes.txt' },
  plan: { ok: true, summary: '读 notes.txt', risk: 'normal' },
});

function row(
  id: string,
  role: ChatMessage['role'],
  content: string,
  stats: Record<string, unknown> = {},
  reasoning = '',
): ChatMessage {
  return {
    id,
    conversation_id: 'conv_1',
    role,
    content,
    reasoning,
    tool_call_id: null,
    stats,
    created_at: 1766000000,
    attachments: [],
  };
}

describe('Reasoning is a quiet quote block, not a card', () => {
  it('ThinkingRun starts collapsed with no card, expands to a limited-height trace', () => {
    act(() => {
      root.render(
        createElement(ThinkingRun, {
          reasoning: '先想一步，再想一步。',
          calls: [],
          streaming: false,
          mode: 'collapse',
          pending: true,
        }),
      );
    });

    const run = container.querySelector('[data-testid="thinking-run"]')!;
    expect(run.className).not.toContain('bg-[var(--tool-run-bg)]');
    expect(run.className).not.toContain('border-[var(--tool-run-border)]');
    expect(run.getAttribute('data-open')).toBe('false');
    const toggle = container.querySelector('[data-testid="thinking-run"] button')!;
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    expect(container.querySelector('.trace')).toBeNull();
    expect(toggle.textContent).toContain('思考过程');

    act(() => (toggle as HTMLButtonElement).click());
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
    const trace = container.querySelector('[data-testid="thinking-run-reasoning"]')!;
    expect(trace.className).toContain('trace');
    expect(trace.className).toContain('max-h-[240px]');
    expect(trace.className).toContain('overflow-y-auto');
    expect(trace.textContent).toContain('先想一步');
    // The outer run still has no surface card; only the calls section may.
    expect(run.className).not.toContain('bg-[var(--tool-run-bg)]');
    expect(container.querySelector('[data-testid="thinking-run-calls"]')).toBeNull();
  });

  it('ThinkingRun shows a quiet shimmer + preview while streaming collapsed', () => {
    act(() => {
      root.render(
        createElement(ThinkingRun, {
          reasoning: '这是一段正在生成的思考内容，还在继续。',
          calls: [],
          streaming: true,
          mode: 'collapse',
          pending: false,
        }),
      );
    });
    expect(container.querySelector('.shimmer-text')).not.toBeNull();
    expect(container.textContent).toContain('正在思考');
    expect(container.textContent).toContain('这是一段正在生成的思考内容');
    expect(container.querySelector('.trace')).toBeNull();
  });

  it('ThinkingRun labels the settled fold with the reasoning duration', () => {
    act(() => {
      root.render(
        createElement(ThinkingRun, {
          reasoning: '先列目录再读取。',
          calls: [],
          streaming: false,
          mode: 'collapse',
          pending: true,
          durationMs: 61000,
        }),
      );
    });
    expect(container.querySelector('[data-testid="thinking-run"] button')!.textContent).toContain(
      '已深度思考（用时 61 秒）',
    );
  });

  it('ThinkingRun keeps the tool-call card and forced-open approval when reasoning is present', () => {
    act(() => {
      root.render(
        createElement(ThinkingRun, {
          reasoning: '先看文件，再决定。',
          calls: [callEntry('c1')],
          streaming: false,
          mode: 'collapse',
          pending: true,
          serverRunManaged: false,
        }),
      );
    });
    const run = container.querySelector('[data-testid="thinking-run"]')!;
    expect(run.getAttribute('data-open')).toBe('true');
    expect(run.className).not.toContain('bg-[var(--tool-run-bg)]');
    expect(container.querySelector('.trace')).not.toBeNull();
    const calls = container.querySelector('[data-testid="thinking-run-calls"]')!;
    expect(calls.className).toContain('bg-[var(--tool-run-bg)]');
    expect(calls.className).toContain('border-[var(--tool-run-border)]');
    expect(container.querySelector('[data-testid="tool-calls"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="thinking-run-awaiting"]')).not.toBeNull();
  });

  it('AssistantTurnView collapses its reasoning row and renders the body as a quote trace', () => {
    const rows = [
      row(
        'a1',
        'assistant',
        '答案正文。',
        {
          total_tokens: 53,
          reasoning_ms: 1200,
          prompt_per_second: 1234.5,
          predicted_per_second: 48.3,
        },
        '第一点\n\n- 第二点',
      ),
    ];
    const identity = { userName: '你', assistantName: '助手', userAvatar: '', assistantAvatar: '' };
    act(() => {
      root.render(
        createElement(AssistantTurnView, { rows, startIndex: 0, identity }),
      );
    });

    const fold = container.querySelector('[data-testid="turn-reasoning"]')!;
    expect(fold.textContent).toContain('已深度思考（用时 1.2 秒）');
    expect(container.querySelector('[data-testid="turn-reasoning-body"]')).toBeNull();
    expect(container.querySelector('[data-testid="message-stats"]')!.textContent).toContain(
      '预填充 1234.5 tok/s',
    );
    expect(container.querySelector('[data-testid="message-stats"]')!.textContent).toContain(
      '解码 48.3 tok/s',
    );

    const toggle = container.querySelector('[data-testid="turn-reasoning-toggle"]') as HTMLButtonElement;
    act(() => toggle.click());
    const body = container.querySelector('[data-testid="turn-reasoning-body"]')!;
    expect(body.className).toContain('trace');
    expect(body.className).toContain('max-h-[240px]');
    expect(body.className).toContain('overflow-y-auto');
    expect(body.className).not.toContain('bg-[var(--tool-run-bg)]');
    expect(body.className).not.toContain('border-[var(--tool-run-border)]');
    expect(body.textContent).toContain('第一点');
  });

  it('hides speed with chat_show_stats off and never prints empty speed fields', () => {
    const rows = [
      row('a1', 'assistant', '答案', {
        total_tokens: 20,
        elapsed_ms: 1500,
        prompt_per_second: 500.2,
        predicted_per_second: 42.1,
      }),
    ];
    const identity = { userName: '你', assistantName: '助手', userAvatar: '', assistantAvatar: '' };
    act(() => {
      root.render(
        createElement(AssistantTurnView, { rows, startIndex: 0, identity, showStats: false }),
      );
    });
    expect(container.querySelector('[data-testid="message-stats"]')).toBeNull();
    expect(container.textContent).not.toContain('tok/s');

    const oldRows = [row('a2', 'assistant', '旧消息', { total_tokens: 12, elapsed_ms: 900 })];
    act(() => {
      root.render(createElement(AssistantTurnView, { rows: oldRows, startIndex: 0, identity }));
    });
    const stats = container.querySelector('[data-testid="message-stats"]')!.textContent!;
    expect(stats).toContain('12 tokens');
    expect(stats).not.toContain('tok/s');
    expect(stats).not.toContain('预填充');
    expect(stats).not.toContain('解码');
  });
});

describe('buildChatStats keeps native prefill and decode speed', () => {
  it('maps prompt_per_second and decode timings from the final chunk', () => {
    const stats = buildChatStats({
      usage: { prompt_tokens: 30, completion_tokens: 23, total_tokens: 53 },
      timings: {
        prompt_n: 30,
        prompt_ms: 1000,
        prompt_per_second: 1234.5,
        predicted_n: 23,
        predicted_ms: 500,
        predicted_per_second: 48.3,
        cache_n: 0,
      },
    });
    expect(stats).toMatchObject({
      prompt_per_second: 1234.5,
      predicted_per_second: 48.3,
      prompt_n: 30,
      predicted_n: 23,
      prompt_ms: 1000,
      predicted_ms: 500,
      cache_n: 0,
    });
  });
});
