import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { translate } from '@/lib/i18n';
import type { Instance, ModelEntry } from '@/lib/api/types';

/**
 * The model library's "load now" flow.
 *
 * Same contract as the parameter editor: `create` only spawns the process; the
 * button stays in a loading state, nothing is toasted/handed off, and the page
 * does not navigate until the backend reports the instance `running`. A failed
 * load stays in the library with the backend's error (and diagnosis evidence) and
 * can be retried. The model's remembered `runtime_id` travels with the launch so a
 * fork-only model does not retry on the default build.
 */

const mocks = vi.hoisted(() => ({
  scan: vi.fn(),
  defaults: vi.fn(),
  getConfig: vi.fn(),
  diagnose: vi.fn(),
  create: vi.fn(),
  detail: vi.fn(),
  instanceDiagnosis: vi.fn(),
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
  navigate: vi.fn(),
  openSettings: vi.fn(),
  requestModel: vi.fn(),
  requestChatInstance: vi.fn(),
}));

vi.mock('@/lib/api', () => ({
  modelsApi: { scan: mocks.scan, defaults: mocks.defaults },
  systemApi: { getConfig: mocks.getConfig },
  instancesApi: {
    diagnose: mocks.diagnose,
    create: mocks.create,
    detail: mocks.detail,
    diagnosis: mocks.instanceDiagnosis,
  },
}));
vi.mock('@/lib/api/client', () => ({ pickPath: vi.fn(async () => null) }));
vi.mock('sonner', () => ({ toast: mocks.toast }));
vi.mock('@/features/models/ManifestEditor', () => ({ ManifestEditor: () => null }));
vi.mock('@/features/models/DownloadDialog', () => ({ DownloadDialog: () => null }));
vi.mock('@tanstack/react-virtual', () => ({
  useVirtualizer: ({ count }: { count: number }) => ({
    getTotalSize: () => count * 44,
    getVirtualItems: () =>
      Array.from({ length: count }, (_, index) => ({ index, start: index * 44 })),
  }),
}));
vi.mock('@/lib/stores/ui', () => {
  const state = {
    navigate: mocks.navigate,
    openSettings: mocks.openSettings,
  };
  return {
    useUiStore: Object.assign(
      (selector: (value: typeof state) => unknown) => selector(state),
      { getState: () => state },
    ),
  };
});
vi.mock('@/lib/stores/handoff', () => {
  const state = {
    requestModel: mocks.requestModel,
    requestChatInstance: mocks.requestChatInstance,
  };
  return { useHandoffStore: { getState: () => state } };
});

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

import { ModelsPage } from '@/features/models/ModelsPage';

const MODEL_PATH = 'D:/models/fork-only.gguf';
const MODEL: ModelEntry = {
  path: MODEL_PATH,
  filename: 'fork-only.gguf',
  size_bytes: 1024,
  quant: 'Q4_K_M',
  capabilities: { context_length: 32768 },
} as unknown as ModelEntry;

function instance(overrides: Partial<Instance> = {}): Instance {
  return {
    id: 'inst_fork',
    name: 'fork-only',
    status: 'starting',
    serves_chat: true,
    port: 18081,
    host: '127.0.0.1',
    model_path: MODEL_PATH,
    error_message: null,
    exit_code: null,
    ...overrides,
  } as unknown as Instance;
}

let root: Root | null = null;
let container: HTMLDivElement | null = null;
let client: QueryClient | null = null;

async function flush(ms = 0): Promise<void> {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, ms));
  });
}

async function waitFor(check: () => void, timeoutMs = 3000): Promise<void> {
  const start = Date.now();
  for (;;) {
    try {
      check();
      return;
    } catch (error) {
      if (Date.now() - start > timeoutMs) throw error;
      await flush(10);
    }
  }
}

function byTestId(id: string): HTMLElement | null {
  return document.querySelector(`[data-testid="${id}"]`) as HTMLElement | null;
}

async function renderPage(): Promise<void> {
  await act(async () => {
    root!.render(
      createElement(
        QueryClientProvider,
        { client: client! },
        createElement(ModelsPage),
      ),
    );
  });
  await waitFor(() => expect(byTestId('models-launch-now')).not.toBeNull());
}

async function clickLaunch(): Promise<void> {
  const button = byTestId('models-launch-now') as HTMLButtonElement;
  await act(async () => {
    button.click();
  });
}

beforeEach(() => {
  for (const fn of [
    mocks.scan,
    mocks.defaults,
    mocks.getConfig,
    mocks.diagnose,
    mocks.create,
    mocks.detail,
    mocks.instanceDiagnosis,
    mocks.toast.success,
    mocks.toast.error,
    mocks.toast.warning,
    mocks.toast.info,
    mocks.navigate,
    mocks.openSettings,
    mocks.requestModel,
    mocks.requestChatInstance,
  ]) {
    fn.mockReset();
  }
  mocks.getConfig.mockResolvedValue({
    default_model_dir: 'D:/models',
    model_download_enabled: false,
  });
  mocks.scan.mockResolvedValue({ models: [MODEL] });
  mocks.diagnose.mockResolvedValue({ blocking: [], warnings: [] });
  mocks.instanceDiagnosis.mockResolvedValue({ diagnosis: [] });

  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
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
});

describe('ModelsPage launchNow', () => {
  it('waits for running before toasting/navigating, and sends the remembered runtime_id', async () => {
    mocks.defaults.mockResolvedValue({
      model: MODEL_PATH,
      model_key: null,
      runtime_id: 'rt_fork_12232',
      params: { ctx_size: 4096, port: 8080 },
      sources: { ctx_size: 'user' },
    });
    mocks.create.mockResolvedValue(instance({ id: 'inst_fork', status: 'starting', port: 18081 }));
    let resolveDetail: ((value: Instance) => void) | null = null;
    let detailCalls = 0;
    mocks.detail.mockImplementation(
      () => {
        detailCalls += 1;
        // The first poll still reports `starting` (llama-server loading); only the
        // second poll, resolved manually below, reports `running`.
        if (detailCalls === 1) {
          return Promise.resolve(instance({ id: 'inst_fork', status: 'starting', port: 18081 }));
        }
        return new Promise<Instance>((resolve) => {
          resolveDetail = resolve;
        });
      },
    );

    await renderPage();
    await clickLaunch();

    // Spawn accepted: still starting, so the button reports progress and nothing
    // user-visible claims success.
    await waitFor(() => expect(mocks.detail).toHaveBeenCalledWith('inst_fork'));
    expect(mocks.create).toHaveBeenCalledWith({
      params: { model: MODEL_PATH, ctx_size: 4096 },
      runtime_id: 'rt_fork_12232',
    });
    expect(mocks.diagnose).toHaveBeenCalledWith(
      expect.objectContaining({ runtime_id: 'rt_fork_12232' }),
    );
    expect(byTestId('models-launch-status')?.textContent).toBe(translate('dash.launching'));
    expect(byTestId('models-launch-now')?.getAttribute('aria-busy')).toBe('true');
    expect(mocks.toast.success).not.toHaveBeenCalled();
    expect(mocks.toast.error).not.toHaveBeenCalled();
    expect(mocks.navigate).not.toHaveBeenCalled();
    expect(mocks.requestChatInstance).not.toHaveBeenCalled();

    // A poll that answers `starting` must keep the editor in the loading state:
    // the second poll is still pending.
    await waitFor(() => expect(mocks.detail).toHaveBeenCalledTimes(2));
    expect(byTestId('models-launch-status')?.textContent).toBe(translate('dash.launching'));
    expect(mocks.toast.success).not.toHaveBeenCalled();
    expect(mocks.navigate).not.toHaveBeenCalled();

    // The backend now reports the instance running → the real success path fires.
    const running = instance({ id: 'inst_fork', status: 'running', port: 18081 });
    await act(async () => {
      resolveDetail?.(running);
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    await waitFor(() => expect(mocks.toast.success).toHaveBeenCalled());
    expect(mocks.requestChatInstance).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'inst_fork', status: 'running' }),
    );
    expect(mocks.navigate).toHaveBeenCalledWith('chat');
    expect(mocks.toast.success).toHaveBeenCalledWith(expect.stringContaining('18081'));
    expect(mocks.toast.error).not.toHaveBeenCalled();
    expect(byTestId('models-launch-status')).toBeNull();
  });

  it('omits runtime_id when the model has none remembered', async () => {
    mocks.defaults.mockResolvedValue({
      model: MODEL_PATH,
      model_key: null,
      params: { ctx_size: 4096 },
      sources: { ctx_size: 'user' },
    });
    mocks.create.mockResolvedValue(instance({ id: 'inst_plain', status: 'starting' }));
    mocks.detail.mockResolvedValue(instance({ id: 'inst_plain', status: 'running' }));

    await renderPage();
    await clickLaunch();
    await waitFor(() => expect(mocks.toast.success).toHaveBeenCalled());

    const createCall = mocks.create.mock.calls[0]![0] as Record<string, unknown>;
    expect(createCall).toEqual({ params: { model: MODEL_PATH, ctx_size: 4096 } });
    expect(createCall).not.toHaveProperty('runtime_id');
    expect((mocks.diagnose.mock.calls[0]![0] as Record<string, unknown>).runtime_id).toBeUndefined();
    expect(mocks.navigate).toHaveBeenCalledWith('chat');
  });

  it('shows the backend error and diagnosis on failure, stays put, and allows a retry', async () => {
    mocks.defaults.mockResolvedValue({
      model: MODEL_PATH,
      model_key: null,
      params: { ctx_size: 4096 },
      sources: { ctx_size: 'user' },
    });
    mocks.create.mockResolvedValue(instance({ id: 'inst_fail', status: 'starting' }));
    mocks.detail.mockResolvedValue(
      instance({
        id: 'inst_fail',
        status: 'failed',
        error_message: 'process exited during startup (exit=1)',
        exit_code: 1,
      }),
    );
    mocks.instanceDiagnosis.mockResolvedValue({
      diagnosis: [
        {
          code: 'out_of_memory',
          severity: 'error',
          detail: 'CUDA out of memory while loading the model (log: CUDA error: out of memory)',
        },
      ],
    });

    await renderPage();
    await clickLaunch();
    await waitFor(() => expect(mocks.toast.error).toHaveBeenCalled());

    expect(mocks.toast.error).toHaveBeenCalledWith(
      expect.stringContaining('process exited during startup (exit=1)'),
    );
    expect(mocks.toast.success).not.toHaveBeenCalled();
    expect(mocks.navigate).not.toHaveBeenCalled();
    expect(mocks.requestChatInstance).not.toHaveBeenCalled();
    const inline = byTestId('models-launch-error');
    expect(inline?.textContent).toContain('process exited during startup (exit=1)');
    expect(inline?.textContent).toContain('CUDA out of memory');
    expect(byTestId('models-launch-status')).toBeNull();
    // Still on the model library, with the launch button usable again.
    expect(byTestId('models-launch-now')?.getAttribute('aria-busy')).toBeNull();

    // Retry: the second poll reports running; the success path now fires.
    mocks.toast.error.mockClear();
    mocks.detail.mockResolvedValue(instance({ id: 'inst_retry', status: 'running', port: 18082 }));
    mocks.create.mockResolvedValue(instance({ id: 'inst_retry', status: 'starting', port: 18082 }));
    await clickLaunch();
    await waitFor(() => expect(mocks.toast.success).toHaveBeenCalled());
    expect(mocks.create).toHaveBeenCalledTimes(2);
    expect(mocks.navigate).toHaveBeenCalledWith('chat');
    expect(mocks.requestChatInstance).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'inst_retry', status: 'running' }),
    );
    expect(byTestId('models-launch-error')).toBeNull();
  });

  it('still opens the parameter editor when the model has no remembered settings', async () => {
    mocks.defaults.mockResolvedValue({
      model: MODEL_PATH,
      model_key: null,
      params: {},
      sources: {},
    });

    await renderPage();
    await clickLaunch();
    await waitFor(() => expect(mocks.navigate).toHaveBeenCalledWith('params'));
    expect(mocks.requestModel).toHaveBeenCalledWith(MODEL_PATH);
    expect(mocks.create).not.toHaveBeenCalled();
    expect(mocks.toast.success).not.toHaveBeenCalled();
  });
});
