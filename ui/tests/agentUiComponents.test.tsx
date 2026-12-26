import { act, createElement, type ReactElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AgentCacheStatus } from '@/lib/agent/client';
import type { AgentArtifactMetadata } from '@/lib/api/types';
import { translate } from '@/lib/i18n';
import { aggregateUnreadByConversation } from '@/features/chat/agentNotifications';
import { describeAgentCache, formatGibibytes } from '@/features/chat/agentCache';
import { AgentCacheBanner } from '@/components/chat/AgentCacheBanner';
import { ToolResultBlock } from '@/components/chat/ToolBlocks';
import { ThinkingRun } from '@/components/chat/ThinkingRun';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const mocks = vi.hoisted(() => ({
  artifact: vi.fn(),
}));

vi.mock('@/lib/agent/client', () => ({
  agentApi: { artifact: mocks.artifact },
}));

const GIB = 1024 ** 3;
const WARN_STATUS: AgentCacheStatus = {
  root: 'D:/data/agent-cache',
  used_bytes: Math.round(2.7 * GIB),
  quota_bytes: 3 * GIB,
  warn_bytes: 2.5 * GIB,
  warning: true,
  artifact_count: 4,
  remaining_bytes: Math.round(0.3 * GIB),
  max_artifact_bytes: 64 * 1024 * 1024,
};
const CLEARED_STATUS: AgentCacheStatus = {
  ...WARN_STATUS,
  used_bytes: 0,
  warning: false,
  artifact_count: 0,
  remaining_bytes: 3 * GIB,
};

const ARTIFACT: AgentArtifactMetadata = {
  id: 'art_0123456789abcdef0123456789abcdef',
  run_id: 'run_1',
  conversation_id: 'conv_1',
  call_id: 'call_1',
  tool: 'run_command',
  sha256: 'a'.repeat(64),
  bytes: 5000,
  lines: 100,
  truncated: false,
  created_at: '2026-12-16T00:00:00Z',
};

describe('agent notification and cache helpers', () => {
  it('aggregates only unread terminal notifications and pending approvals per conversation', () => {
    const grouped = aggregateUnreadByConversation({
      notifications: [
        {
          id: 3,
          run_id: 'r3',
          conversation_id: 'conv_a',
          kind: 'failed',
          error: 'boom',
          created_at: 3,
          read_at: null,
        },
        {
          id: 2,
          run_id: 'r2',
          conversation_id: 'conv_b',
          kind: 'done',
          error: null,
          created_at: 2,
          read_at: 99,
        },
        {
          id: 1,
          run_id: 'r1',
          conversation_id: 'conv_a',
          kind: 'done',
          error: null,
          created_at: 1,
          read_at: null,
        },
      ],
      pending_approvals: [
        {
          kind: 'approval_pending',
          approval_id: 'apr_1',
          run_id: 'r4',
          conversation_id: 'conv_b',
          tool: 'run_command',
          summary: 'run tests',
          created_at: 4,
        },
      ],
      unread_count: 3,
      cursor: 3,
    });
    expect(grouped).toEqual({
      conv_a: { unread: 2, pending: 0 },
      conv_b: { unread: 0, pending: 1 },
    });
    expect(aggregateUnreadByConversation(null)).toEqual({});
  });

  it('formats the cache numbers from the backend status', () => {
    expect(formatGibibytes(GIB)).toBe('1.0');
    expect(formatGibibytes(-1)).toBe('0.0');
    expect(describeAgentCache(WARN_STATUS)).toEqual({ used: '2.7', quota: '3.0', warn: '2.5' });
  });
});

describe('AgentCacheBanner', () => {
  let container: HTMLDivElement | null = null;
  let root: Root | null = null;

  beforeEach(() => {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    act(() => root?.unmount());
    container?.remove();
    document.body.innerHTML = '';
    container = null;
    root = null;
  });

  function render(element: ReactElement) {
    act(() => {
      root?.render(element);
    });
  }

  it('appears only when the backend status says warning, and disappears after a confirmed clear refresh', async () => {
    let resolveClear: ((value: boolean) => void) | null = null;
    const onClear = vi.fn(
      () =>
        new Promise<boolean>((resolve) => {
          resolveClear = resolve;
        }),
    );
    render(createElement(AgentCacheBanner, { status: WARN_STATUS, onClear }));
    expect(document.querySelector('[data-testid="agent-cache-warning"]')).not.toBeNull();
    const warningText = document.querySelector('[data-testid="agent-cache-warning"] p')?.textContent;
    expect(warningText).toBe(translate('chat.agentCacheWarning', { used: '2.7', quota: '3.0', warn: '2.5' }));
    expect(warningText).toContain('2.7');
    expect(warningText).toContain('3.0');

    // Opening the confirmation must not clear anything yet.
    act(() => {
      (document.querySelector('[data-testid="agent-cache-clear"]') as HTMLButtonElement).click();
    });
    expect(onClear).not.toHaveBeenCalled();
    const confirm = document.querySelector(
      '[data-testid="agent-cache-clear-confirm"]',
    ) as HTMLButtonElement;
    expect(confirm).not.toBeNull();

    await act(async () => {
      confirm.click();
      // A rapid second click while the first is still in flight must not double-clear.
      confirm.click();
    });
    expect(onClear).toHaveBeenCalledTimes(1);
    expect(confirm.disabled).toBe(true);
    await act(async () => {
      resolveClear?.(true);
      await Promise.resolve();
    });
    // The page refreshes status and passes the new (non-warning) value.
    render(createElement(AgentCacheBanner, { status: CLEARED_STATUS, onClear }));
    expect(document.querySelector('[data-testid="agent-cache-warning"]')).toBeNull();
  });

  it('renders nothing for a non-warning status', () => {
    render(createElement(AgentCacheBanner, { status: CLEARED_STATUS, onClear: vi.fn() }));
    expect(container?.textContent).toBe('');
  });
});

describe('ToolResultBlock artifact viewer', () => {
  let container: HTMLDivElement | null = null;
  let root: Root | null = null;

  beforeEach(() => {
    mocks.artifact.mockReset();
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    act(() => root?.unmount());
    container?.remove();
    document.body.innerHTML = '';
    container = null;
    root = null;
  });

  it('fetches the full text only on demand and renders it as plain text with the truncated notice', async () => {
    const payload = 'line one\n<img src=x onerror=alert(1)>\nline three\n';
    mocks.artifact.mockResolvedValue(payload);
    act(() => {
      root?.render(
        createElement(ToolResultBlock, {
          name: 'run_command',
          content: 'capped prefix',
          status: 'ok',
          artifact: { ...ARTIFACT, truncated: true },
        }),
      );
    });
    expect(mocks.artifact).not.toHaveBeenCalled();
    expect(document.querySelector('[data-testid="artifact-open"]')?.textContent).toContain(
      translate('chat.artifactViewFull'),
    );

    await act(async () => {
      (document.querySelector('[data-testid="artifact-open"]') as HTMLButtonElement).click();
    });
    expect(mocks.artifact).toHaveBeenCalledWith(ARTIFACT.id);
    // The dialog is portalled to document.body.
    expect(document.body.querySelector('[data-testid="artifact-truncated-notice"]')?.textContent).toBe(
      translate('chat.artifactTruncatedNotice'),
    );
    const pre = document.body.querySelector('[data-testid="artifact-content"]') as HTMLElement;
    expect(pre.tagName).toBe('PRE');
    expect(pre.textContent).toBe(payload);
    expect(pre.querySelector('img')).toBeNull();
  });

  it('shows a readable error when the cached artifact cannot be read', async () => {
    mocks.artifact.mockRejectedValue(new Error('artifact not found'));
    act(() => {
      root?.render(
        createElement(ToolResultBlock, {
          name: 'run_command',
          content: 'capped',
          status: 'ok',
          artifact: ARTIFACT,
        }),
      );
    });
    await act(async () => {
      (document.querySelector('[data-testid="artifact-open"]') as HTMLButtonElement).click();
      await Promise.resolve();
    });
    const alert = document.body.querySelector('[data-testid="artifact-error"]');
    expect(alert?.textContent).toContain(translate('chat.artifactLoadFailed'));
    expect(alert?.textContent).toContain(translate('err.artifactNotFound'));
    expect(document.body.querySelector('[data-testid="artifact-content"]')).toBeNull();
  });
});

describe('settled calls inside a thinking run', () => {
  let container: HTMLDivElement | null = null;
  let root: Root | null = null;

  beforeEach(() => {
    mocks.artifact.mockReset();
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    act(() => root?.unmount());
    container?.remove();
    document.body.innerHTML = '';
    container = null;
    root = null;
  });

  it('offers the same on-demand full-output entry on the paired tool result row', async () => {
    mocks.artifact.mockResolvedValue('all 2000 lines');
    act(() => {
      root?.render(
        createElement(ThinkingRun, {
          reasoning: '',
          calls: [
            {
              call: {
                id: 'call_1',
                type: 'function',
                function: { name: 'run_command', arguments: '{"argv":["echo","hi"]}' },
              },
              args: { argv: ['echo', 'hi'] },
              plan: { ok: true, summary: 'echo hi' },
              result: { ok: true, content: 'capped output', artifact: ARTIFACT },
            },
          ],
          streaming: false,
          mode: 'expand',
          pending: false,
        }),
      );
    });
    const button = document.querySelector('[data-testid="artifact-open"]') as HTMLButtonElement;
    expect(button).not.toBeNull();
    expect(button.textContent).toContain(translate('chat.artifactViewFull'));
    await act(async () => {
      button.click();
      await Promise.resolve();
    });
    expect(mocks.artifact).toHaveBeenCalledWith(ARTIFACT.id);
    expect(document.body.querySelector('[data-testid="artifact-content"]')?.textContent).toBe(
      'all 2000 lines',
    );
  });
});
