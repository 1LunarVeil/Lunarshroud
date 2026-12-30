import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { translate } from '@/lib/i18n';
import type { Instance } from '@/lib/api/types';

/**
 * The parameter editor's launch flow.
 *
 * Same load-readiness contract as the model library (`tests/modelsPageLaunch`):
 * the create response is `starting`, so the editor shows progress and waits for
 * `running` before remembering the instance, handing it to chat, navigating and
 * toasting success. A failed/stopped/timed-out load stays in the editor with the
 * backend's error_message and diagnosis, and the form is still usable for a retry.
 *
 * It also pins the remembered-runtime wiring: a model's stored `runtime_id` seeds
 * the runtime select (so a fork-only model loads on the fork), an explicit user
 * choice is not overridden when the defaults arrive later, and the effective
 * runtime is saved with the launch parameters.
 */

const mocks = vi.hoisted(() => {
  const handoff = {
    modelPath: 'D:/models/fork-only.gguf' as string | null,
    takeModel: vi.fn(() => {
      handoff.modelPath = null;
    }),
    requestChatInstance: vi.fn(),
    requestModel: vi.fn(),
  };
  const ui = {
    locale: 'en-US',
    navigate: vi.fn(),
    openSettings: vi.fn(),
  };
  return {
    handoff,
    ui,
    runtimesList: vi.fn(),
    getConfig: vi.fn(),
    schema: vi.fn(),
    paramsDefaults: vi.fn(),
    buildCommand: vi.fn(),
    modelDefaults: vi.fn(),
    saveDefaults: vi.fn(),
    vramEstimate: vi.fn(),
    diagnose: vi.fn(),
    create: vi.fn(),
    detail: vi.fn(),
    instanceDiagnosis: vi.fn(),
    preflightCheck: vi.fn(),
    toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
  };
});

vi.mock('@/lib/api', () => ({
  runtimesApi: { list: mocks.runtimesList },
  systemApi: { getConfig: mocks.getConfig },
  paramsApi: {
    schema: mocks.schema,
    defaults: mocks.paramsDefaults,
    buildCommand: mocks.buildCommand,
  },
  modelsApi: {
    defaults: mocks.modelDefaults,
    saveDefaults: mocks.saveDefaults,
    vramEstimate: mocks.vramEstimate,
  },
  instancesApi: {
    diagnose: mocks.diagnose,
    create: mocks.create,
    detail: mocks.detail,
    diagnosis: mocks.instanceDiagnosis,
  },
}));
vi.mock('@/lib/api/client', () => ({ pickPath: vi.fn(async () => null) }));
vi.mock('sonner', () => ({ toast: mocks.toast }));
vi.mock('@/lib/shortcuts', () => ({ useShortcutBindings: () => ({ matches: () => false }) }));
vi.mock('@/lib/stores/ui', () => {
  const useUiStore = Object.assign(
    (selector: (state: typeof mocks.ui) => unknown) => selector(mocks.ui),
    { getState: () => mocks.ui },
  );
  return { useUiStore };
});
vi.mock('@/lib/stores/handoff', () => {
  const useHandoffStore = Object.assign(
    (selector: (state: typeof mocks.handoff) => unknown) => selector(mocks.handoff),
    {
      getState: () => ({
        requestChatInstance: mocks.handoff.requestChatInstance,
        requestModel: mocks.handoff.requestModel,
      }),
    },
  );
  return { useHandoffStore };
});
vi.mock('@/components/ui/Dialog', () => ({
  Dialog: ({ children }: { children?: React.ReactNode }) => children ?? null,
  DialogContent: ({ children }: { children?: React.ReactNode }) => children ?? null,
}));
vi.mock('@/components/launch/PreflightGate', () => ({
  usePreflightGate: () => ({ check: mocks.preflightCheck, element: null }),
}));
vi.mock('@/features/params/FitPreviewBlock', () => ({ FitPreviewBlock: () => null }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

import { ParamsPage } from '@/features/params/ParamsPage';

const MODEL_PATH = 'D:/models/fork-only.gguf';

function instance(overrides: Partial<Instance> = {}): Instance {
  return {
    id: 'inst_p',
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

async function waitFor(check: () => void, timeoutMs = 4000): Promise<void> {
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
        createElement(ParamsPage),
      ),
    );
  });
  await waitFor(() => expect(byTestId('param-runtime-select')).not.toBeNull());
}

function pickRuntime(select: HTMLSelectElement, value: string): Promise<void> {
  return act(async () => {
    const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')?.set;
    setter?.call(select, value);
    select.dispatchEvent(new Event('change', { bubbles: true }));
  });
}

beforeEach(() => {
  for (const fn of [
    mocks.runtimesList,
    mocks.getConfig,
    mocks.schema,
    mocks.paramsDefaults,
    mocks.buildCommand,
    mocks.modelDefaults,
    mocks.saveDefaults,
    mocks.vramEstimate,
    mocks.diagnose,
    mocks.create,
    mocks.detail,
    mocks.instanceDiagnosis,
    mocks.preflightCheck,
    mocks.toast.success,
    mocks.toast.error,
    mocks.toast.warning,
    mocks.toast.info,
    mocks.ui.navigate,
    mocks.ui.openSettings,
    mocks.handoff.takeModel,
    mocks.handoff.requestChatInstance,
    mocks.handoff.requestModel,
  ]) {
    fn.mockReset();
  }
  mocks.handoff.modelPath = MODEL_PATH;
  mocks.ui.locale = 'en-US';

  mocks.runtimesList.mockResolvedValue({
    runtimes: [
      {
        id: 'rt_main',
        display_name: 'llama.cpp main',
        status: 'ok',
        available: true,
        executable_exists: true,
        executable_path: 'D:/main/llama-server.exe',
      },
      {
        id: 'rt_fork',
        display_name: 'Prism fork',
        status: 'ok',
        available: true,
        executable_exists: true,
        executable_path: 'D:/fork/llama-server.exe',
      },
    ],
    preferences: { gguf: 'rt_main' },
  });
  mocks.getConfig.mockResolvedValue({ instance_port_start: 9931, instance_port_end: 9940 });
  mocks.schema.mockResolvedValue({ groups: [], params: [] });
  mocks.paramsDefaults.mockResolvedValue({ ctx_size: 4096, port: 8080, host: '127.0.0.1' });
  mocks.buildCommand.mockResolvedValue({ command: `llama-server -m ${MODEL_PATH}` });
  mocks.modelDefaults.mockResolvedValue({
    model: MODEL_PATH,
    model_key: null,
    params: { ctx_size: 4096 },
    sources: {},
  });
  mocks.saveDefaults.mockResolvedValue({
    model: MODEL_PATH,
    model_key: null,
    params: { ctx_size: 4096 },
    sources: {},
  });
  mocks.vramEstimate.mockResolvedValue({ probed: false });
  mocks.preflightCheck.mockResolvedValue(true);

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

describe('ParamsPage launch flow', () => {
  it('seeds the remembered runtime, waits for running, saves defaults with that runtime and enters chat', async () => {
    mocks.modelDefaults.mockResolvedValue({
      model: MODEL_PATH,
      model_key: null,
      runtime_id: 'rt_fork',
      params: { ctx_size: 4096 },
      sources: { ctx_size: 'user' },
    });
    mocks.create.mockResolvedValue(instance({ id: 'inst_p', status: 'starting', port: 18081 }));
    let resolveDetail: ((value: Instance) => void) | null = null;
    let detailCalls = 0;
    mocks.detail.mockImplementation(
      () => {
        detailCalls += 1;
        // The first poll still reports `starting`; only the second, resolved
        // manually below, reports `running`.
        if (detailCalls === 1) {
          return Promise.resolve(instance({ id: 'inst_p', status: 'starting', port: 18081 }));
        }
        return new Promise<Instance>((resolve) => {
          resolveDetail = resolve;
        });
      },
    );

    await renderPage();
    // The debounced probe (350 ms) reads the model's stored settings.
    await waitFor(() => expect(mocks.modelDefaults).toHaveBeenCalledWith(MODEL_PATH));
    const select = byTestId('param-runtime-select') as HTMLSelectElement;
    await waitFor(() => expect(select.value).toBe('rt_fork'));

    await act(async () => {
      (byTestId('params-launch') as HTMLButtonElement).click();
    });
    await waitFor(() => expect(mocks.detail).toHaveBeenCalledWith('inst_p'));

    // The create request names the remembered runtime and strips launcher-owned keys.
    expect(mocks.preflightCheck).toHaveBeenCalledWith(
      expect.objectContaining({ model: MODEL_PATH, ctx_size: 4096 }),
      'rt_fork',
    );
    const createCall = mocks.create.mock.calls[0]![0] as {
      params: Record<string, unknown>;
      runtime_id?: string;
    };
    expect(createCall.runtime_id).toBe('rt_fork');
    expect(createCall.params).toMatchObject({ model: MODEL_PATH, ctx_size: 4096 });
    expect(createCall.params).not.toHaveProperty('port');

    // Still starting: progress is shown, nothing claims success yet.
    expect(byTestId('params-launch-status')?.textContent).toBe(translate('dash.launching'));
    expect(byTestId('params-launch')?.getAttribute('aria-busy')).toBe('true');
    expect(mocks.toast.success).not.toHaveBeenCalled();
    expect(mocks.toast.error).not.toHaveBeenCalled();
    expect(mocks.handoff.requestChatInstance).not.toHaveBeenCalled();
    expect(mocks.ui.navigate).not.toHaveBeenCalled();
    expect(mocks.saveDefaults).not.toHaveBeenCalled();

    // A poll that answers `starting` must keep the editor in the loading state:
    // the second poll is still pending.
    await waitFor(() => expect(mocks.detail).toHaveBeenCalledTimes(2));
    expect(byTestId('params-launch-status')?.textContent).toBe(translate('dash.launching'));
    expect(mocks.toast.success).not.toHaveBeenCalled();
    expect(mocks.ui.navigate).not.toHaveBeenCalled();

    const running = instance({ id: 'inst_p', status: 'running', port: 18081 });
    await act(async () => {
      resolveDetail?.(running);
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    await waitFor(() => expect(mocks.toast.success).toHaveBeenCalled());

    expect(mocks.saveDefaults).toHaveBeenCalledWith(
      MODEL_PATH,
      expect.objectContaining({ ctx_size: 4096 }),
      'rt_fork',
    );
    expect(mocks.handoff.requestChatInstance).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'inst_p', status: 'running' }),
    );
    expect(mocks.ui.navigate).toHaveBeenCalledWith('chat');
    expect(mocks.toast.success).toHaveBeenCalledWith(expect.stringContaining('18081'));
    expect(mocks.toast.error).not.toHaveBeenCalled();
    expect(byTestId('params-launch-status')).toBeNull();
    expect(byTestId('params-launch-error')).toBeNull();

    // Remembered settings are saved before the hand-off/navigation.
    const saveOrder = mocks.saveDefaults.mock.invocationCallOrder[0]!;
    expect(saveOrder).toBeLessThan(mocks.handoff.requestChatInstance.mock.invocationCallOrder[0]!);
    expect(mocks.handoff.requestChatInstance.mock.invocationCallOrder[0]!).toBeLessThan(
      mocks.ui.navigate.mock.invocationCallOrder[0]!,
    );
    expect(mocks.ui.navigate.mock.invocationCallOrder[0]!).toBeLessThan(
      mocks.toast.success.mock.invocationCallOrder[0]!,
    );
  });

  it('does not override a runtime the user picked by hand when the stored settings arrive later', async () => {
    let resolveDefaults: ((value: unknown) => void) | null = null;
    mocks.modelDefaults.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveDefaults = resolve;
        }),
    );
    mocks.create.mockResolvedValue(instance({ id: 'inst_manual', status: 'starting' }));
    mocks.detail.mockResolvedValue(instance({ id: 'inst_manual', status: 'running', port: 18082 }));

    await renderPage();
    await waitFor(() => expect(mocks.modelDefaults).toHaveBeenCalled());
    const select = byTestId('param-runtime-select') as HTMLSelectElement;
    // Default preference is main; the user explicitly keeps it before the stored
    // runtime (fork) arrives.
    expect(select.value).toBe('rt_main');
    await pickRuntime(select, 'rt_main');

    await act(async () => {
      resolveDefaults?.({
        model: MODEL_PATH,
        model_key: null,
        runtime_id: 'rt_fork',
        params: { ctx_size: 4096 },
        sources: {},
      });
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    await flush(30);
    expect(select.value).toBe('rt_main');
    // The remembered-settings refetch after a successful save resolves normally.
    mocks.modelDefaults.mockResolvedValue({
      model: MODEL_PATH,
      model_key: null,
      runtime_id: 'rt_fork',
      params: { ctx_size: 4096 },
      sources: {},
    });

    await act(async () => {
      (byTestId('params-launch') as HTMLButtonElement).click();
    });
    await waitFor(() => expect(mocks.toast.success).toHaveBeenCalled());

    const createCall = mocks.create.mock.calls[0]![0] as {
      params: Record<string, unknown>;
      runtime_id?: string;
    };
    expect(createCall.runtime_id).toBe('rt_main');
    expect(mocks.saveDefaults).toHaveBeenCalledWith(
      MODEL_PATH,
      expect.anything(),
      'rt_main',
    );
  });

  it('stays in the editor with the backend error and diagnosis on failure, and can retry', async () => {
    mocks.create.mockResolvedValue(instance({ id: 'inst_f', status: 'starting' }));
    mocks.detail.mockResolvedValue(
      instance({
        id: 'inst_f',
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
    await act(async () => {
      (byTestId('params-launch') as HTMLButtonElement).click();
    });
    await waitFor(() => expect(mocks.toast.error).toHaveBeenCalled());

    expect(mocks.toast.error).toHaveBeenCalledWith(
      expect.stringContaining('process exited during startup (exit=1)'),
    );
    const inline = byTestId('params-launch-error');
    expect(inline?.textContent).toContain('process exited during startup (exit=1)');
    expect(inline?.textContent).toContain('CUDA out of memory');
    expect(mocks.toast.success).not.toHaveBeenCalled();
    expect(mocks.ui.navigate).not.toHaveBeenCalled();
    expect(mocks.handoff.requestChatInstance).not.toHaveBeenCalled();
    expect(mocks.saveDefaults).not.toHaveBeenCalled();
    expect(byTestId('params-launch-status')).toBeNull();
    expect(byTestId('params-launch')?.getAttribute('aria-busy')).toBeNull();

    // Retry: the same editor launches again once the model is ready.
    mocks.toast.error.mockClear();
    mocks.create.mockResolvedValue(instance({ id: 'inst_ok', status: 'starting', port: 18085 }));
    mocks.detail.mockResolvedValue(instance({ id: 'inst_ok', status: 'running', port: 18085 }));
    await act(async () => {
      (byTestId('params-launch') as HTMLButtonElement).click();
    });
    await waitFor(() => expect(mocks.toast.success).toHaveBeenCalled());
    expect(mocks.create).toHaveBeenCalledTimes(2);
    expect(mocks.ui.navigate).toHaveBeenCalledWith('chat');
    expect(byTestId('params-launch-error')).toBeNull();
  });

  it('sends the current fit inputs (KV/MoE/vision offload) to the VRAM estimate', async () => {
    mocks.paramsDefaults.mockResolvedValue({
      ctx_size: 4096,
      n_gpu_layers: '20',
      cache_type_k: 'q8_0',
      cache_type_v: 'q8_0',
      parallel: 2,
      mmproj: 'D:/models/vision.mmproj',
      mmproj_offload: false,
      kv_offload: false,
      cpu_moe: true,
      n_cpu_moe: 4,
    });

    await renderPage();
    await waitFor(() => expect(mocks.vramEstimate).toHaveBeenCalled());
    const call = mocks.vramEstimate.mock.calls
      .map((args) => args[0] as Record<string, unknown>)
      .find((body) => body.model === MODEL_PATH);
    expect(call).toMatchObject({
      model: MODEL_PATH,
      ctx_size: 4096,
      n_gpu_layers: '20',
      cache_type_k: 'q8_0',
      cache_type_v: 'q8_0',
      parallel: 2,
      mmproj: 'D:/models/vision.mmproj',
      mmproj_offload: false,
      kv_offload: false,
      cpu_moe: true,
      n_cpu_moe: 4,
    });
  });
});
