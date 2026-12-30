import { act, createElement, useState, forwardRef } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Instance } from '@/lib/api/types';
import { ChatThread } from '@/features/chat/ChatThread';

/**
 * D2: the Composer must keep ONE stable React mount position.
 *
 * Mounting it inside the scroller's home branch and then as a sibling below the
 * scroller changes its parent element on the first message / loading transition,
 * which unmounts `Composer` and resets its local state (`attachments`, open pills).
 * This test mocks only the inner Composer card with a stateful stand-in so the
 * test observes React's reconciliation directly.
 */
vi.mock('@/components/chat/Composer', () => ({
  Composer: forwardRef(function MockComposer(_props: unknown, _ref: unknown) {
    const [attachments, setAttachments] = useState<string[]>([]);
    return createElement(
      'div',
      { 'data-testid': 'composer' },
      createElement(
        'button',
        {
          type: 'button',
          'data-testid': 'mock-attach',
          onClick: () => setAttachments((prev) => [...prev, 'a.txt']),
        },
        'attach',
      ),
      createElement('span', { 'data-testid': 'mock-attachment-count' }, String(attachments.length)),
    );
  }),
}));
// This test mounts ChatThread without a QueryClientProvider; the RAG notice
// has its own dedicated suite (ragServicesNotice.test.tsx).
vi.mock('@/features/chat/RagServicesNotice', () => ({
  RagServicesNotice: () => null,
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const INSTANCE = { id: 'inst-1', model_path: 'D:/models/demo.gguf' } as unknown as Instance;

function baseProps(overrides: Record<string, unknown> = {}) {
  return {
    messages: [],
    live: { content: '', reasoning: '', toolCalls: [] },
    streaming: false,
    loading: false,
    instance: INSTANCE,
    reasoningMode: 'auto',
    toolRoot: null,
    toolResults: {},
    draft: '',
    onDraftChange: () => undefined,
    onSend: () => undefined,
    onStop: () => undefined,
    composerRef: { current: null },
    onNewConversation: () => undefined,
    onNavigate: () => undefined,
    onDeleteMessage: () => undefined,
    onBranchMessage: () => undefined,
    onEditMessage: () => undefined,
    onRegenerateMessage: () => undefined,
    onApproveTool: () => undefined,
    onDenyTool: () => undefined,
    composerPills: createElement('div', { 'data-testid': 'composer-pills' }),
    ...overrides,
  };
}

describe('ChatThread composer mount stability', () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });

  it('keeps the same Composer DOM node and local state across home, loading, and top-dock transitions', () => {
    act(() => {
      root.render(createElement(ChatThread, baseProps()));
    });

    const initialNode = container.querySelector('[data-testid="composer"]');
    expect(initialNode).not.toBeNull();
    expect(container.querySelectorAll('[data-testid="composer"]')).toHaveLength(1);

    act(() => {
      container.querySelector<HTMLButtonElement>('[data-testid="mock-attach"]')!.click();
    });
    expect(container.querySelector('[data-testid="mock-attachment-count"]')?.textContent).toBe('1');

    // home -> loading (previously composer moved from scroller child to root sibling)
    act(() => {
      root.render(createElement(ChatThread, baseProps({ loading: true })));
    });
    expect(container.querySelector('[data-testid="composer"]')).toBe(initialNode);
    expect(container.querySelector('[data-testid="mock-attachment-count"]')?.textContent).toBe('1');

    // loading -> no-instance empty state
    act(() => {
      root.render(createElement(ChatThread, baseProps({ loading: false, instance: null })));
    });
    expect(container.querySelector('[data-testid="composer"]')).toBe(initialNode);
    expect(container.querySelector('[data-testid="mock-attachment-count"]')?.textContent).toBe('1');

    // back to home -> top-dock position change must only change classes
    act(() => {
      root.render(createElement(ChatThread, baseProps({ composerPosition: 'top' })));
    });
    expect(container.querySelector('[data-testid="composer"]')).toBe(initialNode);
    expect(container.querySelector('[data-testid="mock-attachment-count"]')?.textContent).toBe('1');
  });
});
