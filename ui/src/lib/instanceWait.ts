import { instancesApi } from '@/lib/api';
import type { DiagnosisCheck, Instance } from '@/lib/api/types';
import { localizeBackendError } from '@/lib/i18n';

/**
 * Wait for a spawned instance to become `running`.
 *
 * `POST /api/instances` returns as soon as the process is spawned, with
 * `status: "starting"`. The backend monitor thread only flips the instance to
 * `running` after `llama-server` answers `/health` (seconds, or longer for a big
 * model). Treating the create response as "launched" is what made the editor and
 * the model library announce success before the model was loaded — and announce it
 * even when the process then failed or timed out.
 *
 * Polling `GET /api/instances/{id}` until `running` is the only evidence that the
 * model is actually usable. This is deliberately a plain function (not a hook) so
 * both launch surfaces use the same contract and the wait can be cancelled.
 */

/** Default budget: generous enough for large models, which may exceed the backend's 60 s startup timeout. */
export const DEFAULT_INSTANCE_WAIT_TIMEOUT_MS = 180_000;
/** Poll cadence while the instance is still `starting`. */
export const DEFAULT_INSTANCE_WAIT_INTERVAL_MS = 500;

export type InstanceWaitFailureKind = 'failed' | 'stopped' | 'timeout' | 'aborted';

export interface InstanceWaitErrorInit {
  status?: string | null;
  backendMessage?: string;
  diagnosis?: readonly DiagnosisCheck[];
  instance?: Instance | null;
}

export class InstanceWaitError extends Error {
  readonly kind: InstanceWaitFailureKind;
  readonly status: string | null;
  /** The backend's own failure text (before diagnosis evidence is appended). */
  readonly backendMessage: string;
  readonly diagnosis: readonly DiagnosisCheck[];
  readonly instance: Instance | null;

  constructor(kind: InstanceWaitFailureKind, message: string, init: InstanceWaitErrorInit = {}) {
    super(message);
    this.name = 'InstanceWaitError';
    this.kind = kind;
    this.status = init.status ?? null;
    this.backendMessage = init.backendMessage ?? message;
    this.diagnosis = init.diagnosis ?? [];
    this.instance = init.instance ?? null;
  }
}

export interface WaitForInstanceReadyOptions {
  /** Total time to wait before giving up. Defaults to {@link DEFAULT_INSTANCE_WAIT_TIMEOUT_MS}. */
  timeoutMs?: number;
  /** Delay between polls. Defaults to {@link DEFAULT_INSTANCE_WAIT_INTERVAL_MS}. */
  intervalMs?: number;
  /** Cancel the wait (dialog closed, component unmounted, user navigated away). */
  signal?: AbortSignal;
  /** Test seams. Defaults hit `GET /api/instances/{id}` and `/diagnosis`. */
  poll?: (id: string) => Promise<Instance>;
  fetchDiagnosis?: (id: string) => Promise<readonly DiagnosisCheck[]>;
}

function abortedError(): InstanceWaitError {
  return new InstanceWaitError('aborted', 'cancelled while waiting for the instance to start');
}

/** True for the cancellation path, which callers must not surface as a load failure. */
export function isAbortedInstanceWait(error: unknown): boolean {
  return error instanceof InstanceWaitError && error.kind === 'aborted';
}

function wait(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(abortedError());
      return;
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      reject(abortedError());
    };
    signal?.addEventListener('abort', onAbort, { once: true });
  });
}

async function readDiagnosis(
  fetchDiagnosis: (id: string) => Promise<readonly DiagnosisCheck[]>,
  instanceId: string,
): Promise<DiagnosisCheck[]> {
  try {
    const list = await fetchDiagnosis(instanceId);
    if (!Array.isArray(list)) return [];
    return list.filter(
      (entry): entry is DiagnosisCheck =>
        Boolean(entry) && typeof entry.detail === 'string' && entry.detail.trim().length > 0,
    );
  } catch {
    // Diagnosis is supplementary evidence: a failed read must never hide the
    // backend's error_message, which is the primary failure report.
    return [];
  }
}

function diagnosisEvidence(diagnosis: readonly DiagnosisCheck[]): string {
  const seen = new Set<string>();
  const parts: string[] = [];
  for (const entry of diagnosis) {
    const detail = typeof entry.detail === 'string' ? entry.detail.trim() : '';
    if (!detail || seen.has(detail)) continue;
    seen.add(detail);
    parts.push(detail);
  }
  return parts.join('; ');
}

const defaultPoll = (id: string): Promise<Instance> => instancesApi.detail(id);
const defaultFetchDiagnosis = async (id: string): Promise<readonly DiagnosisCheck[]> => {
  const report = await instancesApi.diagnosis(id);
  return Array.isArray(report?.diagnosis) ? report.diagnosis : [];
};

/**
 * Poll until the instance is `running`.
 *
 * Resolves with the freshest instance row (the poll response, not the create
 * response, so port/status/error fields settle to the server's values).
 *
 * Rejects with {@link InstanceWaitError}:
 * - `failed` / `stopped` — includes the backend `error_message` and, for failures,
 *   the diagnosis entries (evidence from the log tail / exit code);
 * - `timeout` — the model did not become ready within `timeoutMs`;
 * - `aborted` — `signal` fired before the instance was ready.
 */
export async function waitForInstanceReady(
  instanceId: string,
  options: WaitForInstanceReadyOptions = {},
): Promise<Instance> {
  const timeoutMs = Math.max(0, options.timeoutMs ?? DEFAULT_INSTANCE_WAIT_TIMEOUT_MS);
  const intervalMs = Math.max(1, options.intervalMs ?? DEFAULT_INSTANCE_WAIT_INTERVAL_MS);
  const poll = options.poll ?? defaultPoll;
  const fetchDiagnosis = options.fetchDiagnosis ?? defaultFetchDiagnosis;
  const { signal } = options;
  const deadline = Date.now() + timeoutMs;

  for (;;) {
    if (signal?.aborted) throw abortedError();
    const instance = await poll(instanceId);
    if (signal?.aborted) throw abortedError();

    if (instance.status === 'running') return instance;

    if (instance.status === 'failed' || instance.status === 'stopped') {
      const status = instance.status;
      const exit = instance.exit_code ?? 'unknown';
      const backendMessage =
        instance.error_message ||
        (status === 'failed'
          ? `instance failed to start (exit=${exit})`
          : `instance stopped before it became ready (exit=${exit})`);
      const diagnosis = status === 'failed' ? await readDiagnosis(fetchDiagnosis, instanceId) : [];
      const evidence = diagnosisEvidence(diagnosis);
      throw new InstanceWaitError(
        status,
        evidence ? `${backendMessage} — ${evidence}` : backendMessage,
        { status, backendMessage, diagnosis, instance },
      );
    }

    const remaining = deadline - Date.now();
    if (remaining <= 0) {
      const message = `startup timed out: instance ${instanceId} was not ready within ${Math.round(
        timeoutMs / 1000,
      )}s`;
      throw new InstanceWaitError('timeout', message, {
        status: instance.status,
        backendMessage: message,
        instance,
      });
    }
    await wait(Math.min(intervalMs, remaining), signal);
  }
}

export interface InstanceFailureMessages {
  /** Localized one-line summary for a toast. */
  summary: string;
  /** Inline detail: the localized summary, the raw backend wording, and diagnosis evidence. */
  detail: string;
}

/**
 * Turn a launch/wait failure into the two texts the launch surfaces render: a
 * concise localized toast and an inline message that keeps the backend's real
 * `error_message` plus any diagnosis evidence.
 */
export function instanceWaitFailureMessages(error: unknown): InstanceFailureMessages {
  if (error instanceof InstanceWaitError) {
    const raw = error.backendMessage || error.message;
    const summary = localizeBackendError(raw);
    const parts: string[] = [summary === raw ? raw : `${summary} (${raw})`];
    for (const entry of error.diagnosis) {
      const detail = typeof entry.detail === 'string' ? entry.detail.trim() : '';
      if (!detail || parts.some((part) => part.includes(detail))) continue;
      parts.push(detail);
    }
    return { summary, detail: parts.join(' — ') };
  }
  const raw = error instanceof Error ? error.message : String(error ?? '');
  const summary = localizeBackendError(raw);
  return { summary, detail: summary === raw ? raw : `${summary} (${raw})` };
}
