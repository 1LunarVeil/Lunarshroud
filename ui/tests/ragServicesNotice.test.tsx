import { act, createElement, forwardRef, type ReactElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { translate } from '@/lib/i18n';
import type { Instance, KnowledgeServicesStatus } from '@/lib/api/types';
import { ChatThread } from '@/features/chat/ChatThread';
import { RagServicesNotice } from '@/features/chat/RagServicesNotice';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const mocks = vi.hoisted(() => ({
  servicesStatus: vi.fn(),
  unloadServices: vi.fn(),
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}));

vi.mock('@/lib/api', () => ({
  knowledgeApi: {
    servicesStatus: mocks.servicesStatus,
    unloadServices: mocks.unloadServices,
  },
}));
vi.mock('sonner', () => ({ toast: mocks.toast }));
vi.mock('@/components/chat/Composer', () => ({
  Composer: forwardRef(function MockComposer(_props: unknown, _ref: unknown) {
    return createElement('div', { 'data-testid': 'composer' });
  }),
}));

const RUNNING: KnowledgeServicesStatus = {
  services: [
    {
      instance_id: 'kb-1',
      kind: 'embedding',
      name: '[KB] Embedding bge.gguf',
      status: 'running',
      port: 9932,
    },
    {
      instance_id: 'kb-2',
      kind: 'rerank',
      name: '[KB] Rerank bge-reranker.gguf',
      status: 'running',
      port: 9933,
    },
  ],
  count: 2,
};

const EMPTY: KnowledgeServicesStatus = { services: [], count: 0 };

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
    ...overrides,
  };
}

let container: HTMLDivElement | null = null;
let root: Root | null = null;
let queryClient: QueryClient | null = null;

function q(testId: string): HTMLElement | null {
  return container?.querySelector(`[data-testid="${testId}"]`) ?? null;
}

async function settle(rounds = 4): Promise<void> {
  for (let index = 0; index < rounds; index += 1) {
    await act(async () => {
      await Promise.resolve();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

async function until(predicate: () => boolean, description: string): Promise<void> {
  const deadline = Date.now() + 4000;
  while (Date.now() < deadline) {
    if (predicate()) return;
    await settle(1);
  }
  throw new Error(`timed out waiting for ${description}`);
}

function render(element: ReactElement): void {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  queryClient = client;
  act(() => {
    root?.render(createElement(QueryClientProvider, { client }, element));
  });
}

beforeEach(() => {
  vi.clearAllMocks();
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root?.unmount());
  queryClient?.clear();
  container?.remove();
  container = null;
  root = null;
  queryClient = null;
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('RagServicesNotice', () => {
  it('lists running services with kind, name and port, and offers unload', async () => {
    mocks.servicesStatus.mockResolvedValue(RUNNING);
    render(createElement(RagServicesNotice));

    await until(() => Boolean(q('rag-services-notice')), 'the notice');
    const notice = q('rag-services-notice')!;
    expect(notice.textContent).toContain(
      translate('ragNotice.servicesRunning', { count: 2 }),
    );
    const items = [...container!.querySelectorAll('[data-testid="rag-services-item"]')];
    expect(items).toHaveLength(2);
    expect(items[0]?.textContent).toContain('embedding');
    expect(items[0]?.textContent).toContain('[KB] Embedding bge.gguf');
    expect(items[0]?.textContent).toContain(':9932');
    expect(items[1]?.textContent).toContain('rerank');
    expect(items[1]?.textContent).toContain('[KB] Rerank bge-reranker.gguf');
    expect(items[1]?.textContent).toContain(':9933');
    expect(q('rag-services-unload')?.textContent).toContain(translate('ragNotice.unload'));
  });

  it('renders nothing (no placeholder) when no service is running', async () => {
    mocks.servicesStatus.mockResolvedValue(EMPTY);
    render(createElement(RagServicesNotice));

    await until(() => mocks.servicesStatus.mock.calls.length === 1, 'the status request');
    await settle(3);
    expect(container?.innerHTML).toBe('');
  });

  it('renders nothing when the status request fails', async () => {
    mocks.servicesStatus.mockRejectedValue(new Error('status offline'));
    render(createElement(RagServicesNotice));

    await until(() => mocks.servicesStatus.mock.calls.length === 1, 'the failed status request');
    await settle(3);
    expect(container?.innerHTML).toBe('');
  });

  it('unloads, refreshes the status and reports success; the notice disappears once idle', async () => {
    mocks.servicesStatus.mockResolvedValueOnce(RUNNING).mockResolvedValue(EMPTY);
    mocks.unloadServices.mockResolvedValue({ released: 2 });
    render(createElement(RagServicesNotice));

    await until(() => Boolean(q('rag-services-notice')), 'the notice');
    act(() => q('rag-services-unload')!.click());
    await until(() => mocks.unloadServices.mock.calls.length === 1, 'the unload request');
    await until(() => q('rag-services-notice') === null, 'the notice to disappear after refresh');
    await until(() => mocks.toast.success.mock.calls.length === 1, 'the success toast');

    expect(mocks.toast.success).toHaveBeenCalledWith(
      translate('knowledge.servicesUnloaded'),
    );
    expect(mocks.servicesStatus.mock.calls.length).toBeGreaterThanOrEqual(2);
    expect(mocks.toast.error).not.toHaveBeenCalled();
    expect(mocks.toast.warning).not.toHaveBeenCalled();
  });

  it('reports the busy reason instead of a fake success when nothing could be released', async () => {
    mocks.servicesStatus.mockResolvedValue(RUNNING);
    mocks.unloadServices.mockResolvedValue({ released: 0 });
    render(createElement(RagServicesNotice));

    await until(() => Boolean(q('rag-services-notice')), 'the notice');
    act(() => q('rag-services-unload')!.click());
    await until(() => mocks.toast.warning.mock.calls.length === 1, 'the busy warning');

    expect(mocks.toast.warning).toHaveBeenCalledWith(
      translate('ragNotice.servicesStillBusy'),
    );
    expect(mocks.toast.success).not.toHaveBeenCalled();
    expect(q('rag-services-notice')).not.toBeNull();
  });

  it('warns about the services still busy after a partial unload', async () => {
    mocks.servicesStatus.mockResolvedValue(RUNNING);
    mocks.unloadServices.mockResolvedValue({ released: 1 });
    render(createElement(RagServicesNotice));

    await until(() => Boolean(q('rag-services-notice')), 'the notice');
    act(() => q('rag-services-unload')!.click());
    await until(() => mocks.toast.warning.mock.calls.length === 1, 'the partial warning');

    expect(mocks.toast.warning).toHaveBeenCalledWith(
      translate('ragNotice.servicesPartiallyBusy', { count: 2 }),
    );
    expect(mocks.toast.success).not.toHaveBeenCalled();
    expect(q('rag-services-notice')).not.toBeNull();
  });

  it('shows the backend error and keeps the notice when unload fails', async () => {
    mocks.servicesStatus.mockResolvedValue(RUNNING);
    mocks.unloadServices.mockRejectedValue(new Error('unload exploded'));
    render(createElement(RagServicesNotice));

    await until(() => Boolean(q('rag-services-notice')), 'the notice');
    act(() => q('rag-services-unload')!.click());
    await until(() => mocks.toast.error.mock.calls.length === 1, 'the error toast');

    expect(mocks.toast.error).toHaveBeenCalledWith('unload exploded');
    expect(mocks.toast.success).not.toHaveBeenCalled();
    expect(q('rag-services-notice')).not.toBeNull();
    await until(
      () => q('rag-services-unload')?.getAttribute('aria-busy') === null,
      'the unload button to settle',
    );
  });

  it('disables the button and prevents a duplicate request while unloading', async () => {
    mocks.servicesStatus.mockResolvedValue(RUNNING);
    let resolveUnload: ((value: { released: number }) => void) | null = null;
    mocks.unloadServices.mockImplementation(
      () =>
        new Promise<{ released: number }>((resolve) => {
          resolveUnload = resolve;
        }),
    );
    render(createElement(RagServicesNotice));

    await until(() => Boolean(q('rag-services-notice')), 'the notice');
    const button = q('rag-services-unload') as HTMLButtonElement;
    act(() => {
      button.click();
      button.click();
    });
    await until(() => mocks.unloadServices.mock.calls.length === 1, 'the single unload request');
    expect(button.disabled).toBe(true);
    expect(button.getAttribute('aria-busy')).toBe('true');

    act(() => resolveUnload?.({ released: 2 }));
    await until(() => button.disabled === false, 'the button to re-enable after unload');
    expect(mocks.unloadServices).toHaveBeenCalledTimes(1);
  });

  it('polls while visible so services started by a chat turn appear without a reload', async () => {
    mocks.servicesStatus.mockResolvedValueOnce(EMPTY).mockResolvedValue(RUNNING);
    render(createElement(RagServicesNotice, { pollMs: 10 }));
    expect(mocks.servicesStatus).toHaveBeenCalledTimes(1);
    expect(q('rag-services-notice')).toBeNull();

    await until(
      () => mocks.servicesStatus.mock.calls.length >= 2,
      'the second status poll',
    );
    await until(() => Boolean(q('rag-services-notice')), 'the notice after the poll');
  });
});

describe('ChatThread mounts the notice in every branch', () => {
  it('shows it while loading and in the no-instance empty state, outside the transcript scroller', async () => {
    mocks.servicesStatus.mockResolvedValue(RUNNING);
    render(createElement(ChatThread, baseProps({ loading: true, instance: null })));

    await until(() => Boolean(q('rag-services-notice')), 'the notice while loading');
    const notice = q('rag-services-notice')!;
    const scroller = container!.querySelector('[data-testid="chat-thread"]')!;
    expect(scroller.contains(notice)).toBe(false);
    expect(notice.textContent).toContain('[KB] Embedding bge.gguf');

    act(() => {
      root?.render(
        createElement(
          QueryClientProvider,
          { client: queryClient! },
          createElement(ChatThread, baseProps({ loading: false, instance: null })),
        ),
      );
    });
    const afterEmpty = q('rag-services-notice');
    expect(afterEmpty).not.toBeNull();
    expect(scroller.contains(afterEmpty)).toBe(false);
    expect(scroller.contains(q('composer'))).toBe(false);
  });
});
