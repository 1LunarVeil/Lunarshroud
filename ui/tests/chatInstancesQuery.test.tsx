import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Instance } from '@/lib/api/types';

/**
 * Chat-home instance list synchronisation.
 *
 * The reported failure: after launching a model the chat home showed "no running
 * instance" and disabled the composer for good, even though the backend had flipped
 * the instance to `running` seconds earlier. `useChatInstances` had no
 * `refetchInterval` and no focus refetch, so the page only refreshed when some
 * unrelated control happened to invalidate the query (the "must click a pill for
 * the UI to come alive" report). These tests pin the short poll while an instance
 * is `starting` and that a launch target survives in the cache.
 */

const mocks = vi.hoisted(() => ({ list: vi.fn() }));

vi.mock('@/lib/api', () => ({
  chatsApi: { list: vi.fn(), search: vi.fn() },
  instancesApi: { list: mocks.list },
}));
vi.mock('@/lib/agent/client', () => ({ agentApi: {} }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

import { chatKeys, rememberLaunchedInstance, useChatInstances } from '@/features/chat/queries';

function instance(overrides: Partial<Instance> = {}): Instance {
  return {
    id: 'inst_1',
    name: 'test-model',
    status: 'starting',
    serves_chat: true,
    port: 18081,
    host: '127.0.0.1',
    model_path: 'D:/models/test.gguf',
    error_message: null,
    ...overrides,
  } as unknown as Instance;
}

let latest: Instance[] | undefined;

function Probe() {
  const query = useChatInstances();
  latest = query.data;
  return null;
}

let root: Root | null = null;
let container: HTMLDivElement | null = null;
let client: QueryClient | null = null;

async function renderProbe(): Promise<void> {
  await act(async () => {
    root!.render(
      createElement(
        QueryClientProvider,
        { client: client! },
        createElement(Probe),
      ),
    );
  });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0);
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  mocks.list.mockReset();
  latest = undefined;
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity } },
  });
});

afterEach(async () => {
  if (root) {
    await act(async () => {
      root?.unmount();
    });
  }
  root = null;
  container?.remove();
  container = null;
  client?.clear();
  client = null;
  vi.useRealTimers();
});

describe('useChatInstances readiness polling', () => {
  it('polls every 700 ms while a chat instance is starting, then stops once it is running', async () => {
    mocks.list
      .mockResolvedValueOnce([instance({ status: 'starting' })])
      .mockResolvedValueOnce([instance({ status: 'running' })]);

    await renderProbe();
    expect(mocks.list).toHaveBeenCalledTimes(1);
    // The `starting` row stays visible: the launch target must not be dropped.
    expect(latest).toHaveLength(1);
    expect(latest?.[0]?.status).toBe('starting');

    await act(async () => {
      await vi.advanceTimersByTimeAsync(500);
    });
    expect(mocks.list).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(300);
    });
    expect(mocks.list).toHaveBeenCalledTimes(2);
    // No click, no invalidation: the composer becomes ready on its own.
    expect(latest?.[0]?.status).toBe('running');

    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(mocks.list).toHaveBeenCalledTimes(2);
  });

  it('does not poll when only non-chat instances are starting', async () => {
    mocks.list.mockResolvedValue([instance({ serves_chat: false, status: 'starting' })]);

    await renderProbe();
    expect(mocks.list).toHaveBeenCalledTimes(1);
    expect(latest).toEqual([]);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(mocks.list).toHaveBeenCalledTimes(1);
  });

  it('does not poll when every instance is already stable', async () => {
    mocks.list.mockResolvedValue([instance({ status: 'running' })]);

    await renderProbe();
    expect(latest?.[0]?.status).toBe('running');
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(mocks.list).toHaveBeenCalledTimes(1);
  });
});

describe('rememberLaunchedInstance', () => {
  it('keeps the launch target in the cache and invalidates the list', () => {
    const qc = new QueryClient();
    const old = instance({ id: 'inst_old', status: 'running' });
    const launched = instance({ id: 'inst_new', status: 'starting' });
    qc.setQueryData(chatKeys.instances(), [old]);
    const invalidate = vi.spyOn(qc, 'invalidateQueries');

    rememberLaunchedInstance(qc, launched);

    expect(qc.getQueryData<Instance[]>(chatKeys.instances())).toEqual([old, launched]);
    expect(invalidate).toHaveBeenCalledWith({ queryKey: chatKeys.instances() });

    // Remembering the same id again must not duplicate the row.
    rememberLaunchedInstance(qc, launched);
    expect(qc.getQueryData<Instance[]>(chatKeys.instances())).toHaveLength(2);
  });
});
