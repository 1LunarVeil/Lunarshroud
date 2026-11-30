import { act } from 'react';
import { createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { deriveActiveToolName, toolActivityLabel, useToolActivity } from '@/features/chat/toolActivity';
import { translate } from '@/lib/i18n';

/**
 * The live tool-status strip (Unsloth contract): label derivation and the
 * 300 ms debounce, tested as pure logic + a real hook run under fake timers.
 *
 * The debounce is the contract that needs the timer: "a sub-300 ms call never
 * flashes" cannot be asserted from code inspection — it has to be shown that a
 * pending state that clears inside the window produces no strip, and one that
 * crosses the window produces exactly one.
 */

describe('deriveActiveToolName', () => {
  it('returns null for an empty buffer', () => {
    expect(deriveActiveToolName([])).toBeNull();
  });

  it('skips nameless placeholders that arrive before the name chunk', () => {
    expect(deriveActiveToolName([{ id: 'call_1' }, { function: { name: 'read_file' } }])).toBe(
      'read_file',
    );
  });

  it('the last named call wins (the one running now)', () => {
    expect(
      deriveActiveToolName([
        { id: '1', function: { name: 'read_file' } },
        { id: '2', function: { name: 'grep_search' } },
      ]),
    ).toBe('grep_search');
  });

  it('ignores entries whose name is only whitespace', () => {
    expect(deriveActiveToolName([{ function: { name: '   ' } }])).toBeNull();
  });
});

describe('toolActivityLabel', () => {
  it('names the web pair semantically instead of showing raw names', () => {
    expect(toolActivityLabel('web_search')).toBe(translate('chat.toolActivitySearch'));
    expect(toolActivityLabel('web_fetch')).toBe(translate('chat.toolActivityFetch'));
  });

  it('any MCP wire name gets the namespace-level label', () => {
    expect(toolActivityLabel('mcp__fs__read_note')).toBe(translate('chat.toolActivityMcp'));
  });

  it('an unrecognized name is shown verbatim', () => {
    expect(toolActivityLabel('read_file')).toBe(
      translate('chat.toolActivityNamed', { name: 'read_file' }),
    );
  });
});

/**
 * Minimal hook harness — no `@testing-library/react` in this repo (the Markdown
 * suite established `renderToStaticMarkup`/jsdom patterns instead). React 19's
 * `act` works with `createRoot` and vitest's fake timers.
 */
// React's act() requires the environment flag outside react-dom/test-utils.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

interface ProbeProps {
  toolCalls: unknown[];
  streaming: boolean;
  debounceMs?: number;
}

function createHarness() {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root: Root = createRoot(container);
  let latest: ReturnType<typeof useToolActivity> | null = null;
  const Probe = (props: ProbeProps) => {
    latest = useToolActivity(props.toolCalls, props.streaming, props.debounceMs ?? 300);
    return null;
  };
  const render = (props: ProbeProps) => {
    act(() => {
      root.render(createElement(Probe, props));
    });
  };
  const rerender = (props: ProbeProps) => {
    act(() => {
      root.render(createElement(Probe, props));
    });
  };
  const unmount = () => {
    act(() => {
      root.unmount();
    });
    container.remove();
  };
  return {
    render,
    rerender,
    unmount,
    get state() {
      if (!latest) throw new Error('hook never rendered');
      return latest;
    },
  };
}

describe('useToolActivity debounce', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it('a call that clears inside 300 ms never shows the strip', () => {
    const harness = createHarness();
    const calls = [{ id: '1', function: { name: 'grep_search' } }];
    harness.render({ toolCalls: calls, streaming: true });
    expect(harness.state.visible).toBe(false);
    act(() => {
      vi.advanceTimersByTime(200);
    });
    // The call resolved (turn ended) before the debounce window closed.
    harness.rerender({ toolCalls: calls, streaming: false });
    act(() => {
      vi.advanceTimersByTime(500);
    });
    expect(harness.state.visible).toBe(false);
    harness.unmount();
  });

  it('a call pending past 300 ms shows the strip with the tool name', () => {
    const harness = createHarness();
    const calls = [{ id: '1', function: { name: 'grep_search' } }];
    harness.render({ toolCalls: calls, streaming: true });
    act(() => {
      vi.advanceTimersByTime(300);
    });
    expect(harness.state.visible).toBe(true);
    expect(harness.state.name).toBe('grep_search');
    harness.unmount();
  });

  it('the elapsed counter ticks while visible and starts near zero', () => {
    const harness = createHarness();
    const calls = [{ id: '1', function: { name: 'web_search' } }];
    harness.render({ toolCalls: calls, streaming: true });
    act(() => {
      vi.advanceTimersByTime(300);
    });
    expect(harness.state.elapsedMs).toBe(0);
    act(() => {
      vi.advanceTimersByTime(1100);
    });
    // The 500 ms retick has run at least twice; the counter must have moved.
    expect(harness.state.elapsedMs).toBeGreaterThanOrEqual(1000);
    harness.unmount();
  });

  it('hides immediately when the turn ends, without a stray timer firing later', () => {
    const harness = createHarness();
    const calls = [{ id: '1', function: { name: 'web_fetch' } }];
    harness.render({ toolCalls: calls, streaming: true });
    act(() => {
      vi.advanceTimersByTime(300);
    });
    expect(harness.state.visible).toBe(true);
    harness.rerender({ toolCalls: calls, streaming: false });
    expect(harness.state.visible).toBe(false);
    act(() => {
      vi.advanceTimersByTime(2000);
    });
    expect(harness.state.visible).toBe(false);
    harness.unmount();
  });

  it('a new call while visible keeps the strip up and restarts the clock', () => {
    const harness = createHarness();
    const first = [{ id: '1', function: { name: 'read_file' } }];
    const second = [
      { id: '1', function: { name: 'read_file' } },
      { id: '2', function: { name: 'grep_search' } },
    ];
    harness.render({ toolCalls: first, streaming: true });
    act(() => {
      vi.advanceTimersByTime(300);
    });
    expect(harness.state.visible).toBe(true);
    act(() => {
      vi.advanceTimersByTime(1000);
    });
    const before = harness.state.elapsedMs;
    // A second call starts: no flicker (the strip stays up) and the elapsed
    // counter restarts for the call the label now names.
    harness.rerender({ toolCalls: second, streaming: true });
    expect(harness.state.visible).toBe(true);
    expect(harness.state.name).toBe('grep_search');
    expect(harness.state.elapsedMs).toBeLessThan(before);
    harness.unmount();
  });

  it('a chain of sub-300ms calls never shows the strip', () => {
    const harness = createHarness();
    const calls = (name: string) => [{ id: '1', function: { name } }];
    harness.render({ toolCalls: calls('read_file'), streaming: true });
    act(() => {
      vi.advanceTimersByTime(150);
    });
    // Call 1 resolves, call 2 starts.
    harness.rerender({ toolCalls: calls('grep_search'), streaming: true });
    act(() => {
      vi.advanceTimersByTime(150);
    });
    harness.rerender({ toolCalls: calls('list_directory'), streaming: true });
    act(() => {
      vi.advanceTimersByTime(100);
    });
    // The pending condition never held longer than the window.
    harness.rerender({ toolCalls: calls('list_directory'), streaming: false });
    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(harness.state.visible).toBe(false);
    harness.unmount();
  });
});
