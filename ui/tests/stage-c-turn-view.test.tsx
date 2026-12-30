import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { getLocale, setLocale } from '@/lib/i18n';
import type { ChatMessage } from '@/lib/api/types';
import { AssistantTurnView } from '@/components/chat/AssistantTurnView';
import { groupTranscript } from '@/features/chat/turnGroups';
import { summarizeTimeline, describeCallAction } from '@/features/chat/toolTimeline';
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

function row(
  id: string,
  role: ChatMessage['role'],
  content: string,
  stats: Record<string, unknown> = {},
): ChatMessage {
  return {
    id,
    conversation_id: 'conv_1',
    role,
    content,
    reasoning: '',
    tool_call_id: null,
    stats,
    created_at: 1766000000,
    attachments: [],
  };
}

const readCall = (id: string, path = 'notes.txt') => ({
  id,
  type: 'function' as const,
  function: { name: 'read_file', arguments: JSON.stringify({ path }) },
});

function segCall(id: string, result?: SegmentCall['result'], plan?: SegmentCall['plan']): SegmentCall {
  return {
    call: readCall(id),
    args: { path: 'notes.txt' },
    result,
    plan,
  };
}

describe('turn grouping and timeline summary', () => {
  it('groups all assistant and tool rows after a user message into one turn', () => {
    const messages = [
      row('u1', 'user', '读一下 notes.txt'),
      row('a1', 'assistant', '我先读文件', { tool_calls: [readCall('c1')] }),
      row('t1', 'tool', 'hello', { ok: true }),
      row('a2', 'assistant', '再读一次', { tool_calls: [readCall('c2')] }),
      row('t2', 'tool', 'hello again', { ok: false }),
      row('a3', 'assistant', '这是最终答案'),
      row('u2', 'user', '谢谢'),
    ];
    const groups = groupTranscript(messages);
    expect(groups.map((group) => group.kind)).toEqual(['user', 'assistant', 'user']);
    expect(groups[1]).toMatchObject({ startIndex: 1 });
    expect((groups[1] as Extract<(typeof groups)[number], { kind: 'assistant' }>).rows.map((r) => r.id)).toEqual([
      'a1',
      't1',
      'a2',
      't2',
      'a3',
    ]);
  });

  it('summarizes outcomes and uses Chinese action names with concrete targets', () => {
    const calls = [
      segCall('c1', { ok: true, content: 'a' }),
      segCall('c2', { ok: false, content: 'boom' }),
      segCall('c3', undefined, { ok: false, summary: 'denied' }),
      segCall('c4'),
    ];
    const summary = summarizeTimeline(calls);
    expect(summary).toMatchObject({ ok: 1, failed: 1, denied: 1, pending: 1 });
    expect(summary.phrase).toContain('读取文件');
    expect(describeCallAction('read_file', { path: 'notes.txt' })).toMatchObject({
      action: '读取文件',
      target: 'notes.txt',
    });
  });
});

describe('AssistantTurnView', () => {
  const identity = { userName: '你', assistantName: '助手', userAvatar: '', assistantAvatar: '' };

  it('renders one author chip, one stats row and a collapsed timeline for multiple iterations', () => {
    const rows = [
      row('a1', 'assistant', '我先读一下', {
        tool_calls: [readCall('c1')],
        prompt_tokens: 10,
        completion_tokens: 5,
        total_tokens: 15,
      }),
      row('t1', 'tool', 'file content', { ok: true }),
      {
        ...row('a2', 'assistant', '读完了，答案如下', {
          prompt_tokens: 20,
          completion_tokens: 8,
          total_tokens: 28,
          reasoning_ms: 1200,
          dropped_turns: 2,
        }),
        reasoning: '我把两次读取结果合并一下。',
      },
    ];
    act(() => {
      root.render(
        createElement(AssistantTurnView, {
          rows,
          startIndex: 1,
          identity,
          serverRunManaged: true,
          toolResults: { c1: { ok: true, content: 'file content' } },
        }),
      );
    });

    expect(container.querySelectorAll('[data-testid="message-assistant"]')).toHaveLength(1);
    expect(container.querySelectorAll('[data-testid="author-assistant"]')).toHaveLength(1);
    expect(container.querySelectorAll('[data-testid="message-stats"]')).toHaveLength(1);
    expect(container.querySelectorAll('[data-testid="tool-timeline"]')).toHaveLength(1);
    expect(container.querySelector('[data-testid="tool-timeline-toggle"]')?.getAttribute('aria-expanded')).toBe('false');
    expect(container.querySelectorAll('[data-testid="run-call"]')).toHaveLength(0);
    expect(container.textContent).toContain('我先读一下');
    expect(container.textContent).toContain('读完了，答案如下');
    expect(container.textContent).toContain('43 tokens');
    expect(container.textContent).toContain('已深度思考（用时 1.2 秒）');
    expect(container.textContent).toContain('2');

    const toggle = container.querySelector('[data-testid="tool-timeline-toggle"]') as HTMLButtonElement;
    act(() => toggle.click());
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
    const callRow = container.querySelector('[data-testid="run-call"]');
    expect(callRow).not.toBeNull();
    expect(callRow?.textContent).toContain('读取文件');
    expect(callRow?.textContent).toContain('read_file');
    expect(callRow?.textContent).toContain('notes.txt');
    expect(container.querySelectorAll('[data-testid="tool-allow-once"]')).toHaveLength(0);
  });

  it('forces the timeline open when a decision is pending and never fabricates a shell command', () => {
    const rows = [
      row('a1', 'assistant', '', {
        tool_calls: [
          {
            id: 'c_run',
            type: 'function',
            function: { name: 'run_command', arguments: '{"argv":["echo","hello world"]}' },
          },
        ],
      }),
    ];
    act(() => {
      root.render(
        createElement(AssistantTurnView, {
          rows,
          startIndex: 1,
          identity,
          serverRunManaged: false,
        }),
      );
    });

    const toggle = container.querySelector('[data-testid="tool-timeline-toggle"]');
    expect(toggle?.getAttribute('aria-expanded')).toBe('true');
    expect(container.querySelector('[data-testid="thinking-run-awaiting"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="tool-calls"][data-tool="run_command"]')).not.toBeNull();
    // No pseudo shell string such as `echo "hello world"` in the compact row.
    expect(container.textContent).not.toContain('echo "hello world"');
  });
});
