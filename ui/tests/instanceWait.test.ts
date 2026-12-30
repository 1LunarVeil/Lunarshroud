import { afterEach, describe, expect, it, vi } from 'vitest';
import { translate } from '@/lib/i18n';
import type { DiagnosisCheck, Instance } from '@/lib/api/types';
import {
  DEFAULT_INSTANCE_WAIT_INTERVAL_MS,
  DEFAULT_INSTANCE_WAIT_TIMEOUT_MS,
  InstanceWaitError,
  instanceWaitFailureMessages,
  isAbortedInstanceWait,
  waitForInstanceReady,
} from '@/lib/instanceWait';

/**
 * Readiness wait for a freshly spawned instance.
 *
 * `POST /api/instances` returns while llama-server is still loading weights
 * (`status: "starting"`). The old launch path treated that response as success —
 * the success toast appeared before the model was loaded, and even after the
 * instance failed or timed out. These tests pin the contract that only `running`
 * resolves; `failed` / `stopped` / timeout / abort reject with the backend's own
 * failure text.
 */

function instance(overrides: Partial<Instance> = {}): Instance {
  return {
    id: 'inst_1',
    name: 'test-model',
    status: 'starting',
    port: 18081,
    host: '127.0.0.1',
    model_path: 'D:/models/test.gguf',
    serves_chat: true,
    error_message: null,
    exit_code: null,
    ...overrides,
  } as unknown as Instance;
}

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('waitForInstanceReady', () => {
  it('polls until the instance is running and resolves with the freshest row', async () => {
    vi.useFakeTimers();
    const poll = vi
      .fn<(id: string) => Promise<Instance>>()
      .mockResolvedValueOnce(instance({ status: 'starting' }))
      .mockResolvedValueOnce(instance({ status: 'starting' }))
      .mockResolvedValueOnce(instance({ status: 'running', port: 18099 }));

    const promise = waitForInstanceReady('inst_1', {
      poll,
      intervalMs: 500,
      timeoutMs: 5000,
    });

    await vi.advanceTimersByTimeAsync(0);
    expect(poll).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(500);
    expect(poll).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(500);

    await expect(promise).resolves.toMatchObject({ id: 'inst_1', status: 'running', port: 18099 });
    expect(poll).toHaveBeenCalledTimes(3);
    expect(poll).toHaveBeenCalledWith('inst_1');
    // No polling once the instance is ready.
    await vi.advanceTimersByTimeAsync(5000);
    expect(poll).toHaveBeenCalledTimes(3);
  });

  it('rejects with the backend error_message and diagnosis evidence when the instance fails', async () => {
    const poll = vi.fn(async () =>
      instance({
        status: 'failed',
        error_message: 'process exited during startup (exit=1)',
        exit_code: 1,
      }),
    );
    const diagnosis: DiagnosisCheck[] = [
      {
        code: 'out_of_memory',
        severity: 'error',
        detail: 'CUDA out of memory while loading the model (log: CUDA error: out of memory)',
      },
      { code: 'unknown_failure', severity: 'info', detail: 'exit code 1' },
    ];
    const fetchDiagnosis = vi.fn(async () => diagnosis);

    const error = await waitForInstanceReady('inst_1', { poll, fetchDiagnosis }).catch(
      (caught: unknown) => caught,
    );

    expect(error).toBeInstanceOf(InstanceWaitError);
    const waitError = error as InstanceWaitError;
    expect(waitError.kind).toBe('failed');
    expect(waitError.status).toBe('failed');
    expect(waitError.backendMessage).toBe('process exited during startup (exit=1)');
    expect(waitError.message).toContain('process exited during startup (exit=1)');
    expect(waitError.message).toContain('CUDA out of memory');
    expect(waitError.diagnosis).toEqual(diagnosis);
    expect(waitError.instance?.status).toBe('failed');
    expect(fetchDiagnosis).toHaveBeenCalledWith('inst_1');

    const { summary, detail } = instanceWaitFailureMessages(waitError);
    expect(summary).toContain('process exited during startup (exit=1)');
    expect(detail).toContain('process exited during startup (exit=1)');
    expect(detail).toContain('CUDA out of memory');
  });

  it('keeps the error_message when the diagnosis request itself fails', async () => {
    const poll = vi.fn(async () =>
      instance({ status: 'failed', error_message: 'llama-server crashed (exit=3221225477)' }),
    );
    const fetchDiagnosis = vi.fn(async (): Promise<readonly DiagnosisCheck[]> => {
      throw new Error('diagnosis route unavailable');
    });

    const error = await waitForInstanceReady('inst_1', { poll, fetchDiagnosis }).catch(
      (caught: unknown) => caught,
    );

    expect(error).toBeInstanceOf(InstanceWaitError);
    expect((error as InstanceWaitError).kind).toBe('failed');
    expect((error as InstanceWaitError).message).toContain(
      'llama-server crashed (exit=3221225477)',
    );
    expect((error as InstanceWaitError).diagnosis).toEqual([]);
  });

  it('falls back to the exit code when a failed instance carries no error_message', async () => {
    const poll = vi.fn(async () => instance({ status: 'failed', error_message: null, exit_code: 9 }));
    const error = await waitForInstanceReady('inst_1', {
      poll,
      fetchDiagnosis: async () => [],
    }).catch((caught: unknown) => caught);

    expect(error).toBeInstanceOf(InstanceWaitError);
    expect((error as InstanceWaitError).kind).toBe('failed');
    expect((error as InstanceWaitError).message).toContain('exit=9');
  });

  it('rejects when the instance is stopped before it becomes ready (no diagnosis call)', async () => {
    const poll = vi.fn(async () =>
      instance({ status: 'stopped', error_message: 'stopped by user', exit_code: 0 }),
    );
    const fetchDiagnosis = vi.fn(async () => []);

    const error = await waitForInstanceReady('inst_1', { poll, fetchDiagnosis }).catch(
      (caught: unknown) => caught,
    );

    expect(error).toBeInstanceOf(InstanceWaitError);
    expect((error as InstanceWaitError).kind).toBe('stopped');
    expect((error as InstanceWaitError).message).toContain('stopped by user');
    expect(fetchDiagnosis).not.toHaveBeenCalled();
  });

  it('rejects with a timeout when the instance never leaves starting', async () => {
    vi.useFakeTimers();
    const poll = vi.fn(async () => instance({ status: 'starting' }));

    const caught = waitForInstanceReady('inst_1', {
      poll,
      timeoutMs: 1200,
      intervalMs: 500,
    }).catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(2000);
    const error = await caught;

    expect(error).toBeInstanceOf(InstanceWaitError);
    const waitError = error as InstanceWaitError;
    expect(waitError.kind).toBe('timeout');
    expect(waitError.message).toContain('startup timed out');
    expect(waitError.message).toContain('inst_1');
    expect(waitError.message).toContain('1');
    // Polls happen at t=0, 500, 1000 and once more at the deadline — never more.
    expect(poll.mock.calls.length).toBeGreaterThanOrEqual(3);
    expect(poll.mock.calls.length).toBeLessThanOrEqual(4);
    // The timeout is localized through the existing backend pattern.
    const { summary } = instanceWaitFailureMessages(waitError);
    expect(summary).not.toContain('startup timed out');
    expect(summary).toBe(translate('err.startupTimeout'));
  });

  it('uses a 180 s default budget and a 500 ms default cadence', () => {
    expect(DEFAULT_INSTANCE_WAIT_TIMEOUT_MS).toBe(180_000);
    expect(DEFAULT_INSTANCE_WAIT_INTERVAL_MS).toBe(500);
  });

  it('rejects as aborted when the signal fires while waiting, without polling again', async () => {
    vi.useFakeTimers();
    const controller = new AbortController();
    const poll = vi.fn(async () => instance({ status: 'starting' }));

    const caught = waitForInstanceReady('inst_1', {
      poll,
      signal: controller.signal,
      timeoutMs: 60_000,
      intervalMs: 500,
    }).catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(0);
    expect(poll).toHaveBeenCalledTimes(1);

    controller.abort();
    const error = await caught;
    expect(error).toBeInstanceOf(InstanceWaitError);
    expect(isAbortedInstanceWait(error)).toBe(true);
    expect((error as InstanceWaitError).kind).toBe('aborted');

    await vi.advanceTimersByTimeAsync(2000);
    expect(poll).toHaveBeenCalledTimes(1);
  });

  it('does not poll at all when the signal is already aborted', async () => {
    const controller = new AbortController();
    controller.abort();
    const poll = vi.fn(async () => instance({ status: 'running' }));

    const error = await waitForInstanceReady('inst_1', {
      poll,
      signal: controller.signal,
    }).catch((caught: unknown) => caught);

    expect(isAbortedInstanceWait(error)).toBe(true);
    expect(poll).not.toHaveBeenCalled();
  });
});

describe('instanceWaitFailureMessages', () => {
  it('keeps the raw backend wording alongside the localized summary for a known pattern', () => {
    const waitError = new InstanceWaitError(
      'failed',
      'startup timed out (not ready within 60s)',
      { backendMessage: 'startup timed out (not ready within 60s)' },
    );
    const { summary, detail } = instanceWaitFailureMessages(waitError);
    expect(summary).toBe(translate('err.startupTimeout'));
    expect(detail).toContain('startup timed out (not ready within 60s)');
    expect(detail).toContain(summary);
  });

  it('formats a plain API error (create rejected) with its raw field text', () => {
    const { summary, detail } = instanceWaitFailureMessages(
      new Error('model file not found: D:/models/missing.gguf'),
    );
    expect(summary).toBe(translate('err.modelNotFound'));
    expect(detail).toContain('model file not found: D:/models/missing.gguf');
  });
});
