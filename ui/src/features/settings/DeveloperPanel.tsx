/**
 * The developer-mode sections inside Settings → Developer tools.
 *
 * Rendered **only** when `developer_mode` is on. Everything here is asked of the
 * running build (`/props`, `/slots`, `/lora-adapters`) or the gateway's own
 * request log; nothing is a second source of truth.
 *
 * Three states are kept apart for every value, because "the build does not answer"
 * is not the same as "the answer is empty":
 *
 * * a value — the build said so;
 * * "not exposed by this build" — `--no-slots`, no `--metrics`, no LoRA loaded;
 * * the query failed — the service is down, which is a different fix.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { toast } from 'sonner';

import { Button } from '@/components/ui/Button';
import { Input } from '@/components/ui/Input';
import { LoadingState } from '@/components/ui/Feedback';
import { developerApi, instancesApi } from '@/lib/api';
import type { DeveloperInstanceDetail, DeveloperRequestLogEntry } from '@/lib/api';
import { translate, localizeBackendError } from '@/lib/i18n';

function errorMessage(error: unknown): string {
  return localizeBackendError(error instanceof Error ? error.message : error);
}

function prettyBody(body: unknown): string {
  if (body === null || body === undefined) return 'null';
  try {
    return JSON.stringify(body, null, 2);
  } catch {
    return String(body);
  }
}

/** Prometheus toggle + scrape target. Toggling restarts the instance. */
function MetricsRow({
  detail,
  onToggle,
  pending,
}: {
  detail: DeveloperInstanceDetail;
  onToggle: (enabled: boolean) => void;
  pending: boolean;
}) {
  return (
    <div className="flex flex-col gap-1 text-[length:var(--text-2xs)]">
      <label className="flex items-center gap-2 text-[var(--text)]">
        <input
          type="checkbox"
          checked={detail.metrics_enabled}
          disabled={pending}
          onChange={(event) => onToggle(event.target.checked)}
          data-testid="developer-metrics-toggle"
          aria-label={translate('developer.metricsToggle')}
        />
        <span>{translate('developer.metricsToggle')}</span>
      </label>
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-[var(--text-tertiary)]">Prometheus:</span>
        {detail.metrics_url ? (
          <code className="break-anywhere font-mono text-[var(--text)]">{detail.metrics_url}</code>
        ) : (
          <span className="text-[var(--text-tertiary)]">{translate('developer.metricsOff')}</span>
        )}
      </div>
      <p className="text-[var(--text-tertiary)]">{translate('developer.metricsHint')}</p>
    </div>
  );
}

/** Per-slot state: the only place that answers "what is it doing right now". */
function SlotsBlock({ detail }: { detail: DeveloperInstanceDetail }) {
  if (detail.slots === null) {
    return (
      <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
        {translate('developer.slotsUnavailable')}
      </p>
    );
  }
  if (!detail.slots.length) {
    return (
      <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
        {translate('developer.slotsEmpty')}
      </p>
    );
  }
  return (
    <table className="w-full text-[length:var(--text-2xs)]">
      <thead className="text-[var(--text-tertiary)]">
        <tr>
          <th className="text-start font-normal">#</th>
          <th className="text-start font-normal">{translate('developer.slotState')}</th>
          <th className="text-start font-normal">ctx</th>
          <th className="text-start font-normal">n_past</th>
        </tr>
      </thead>
      <tbody className="tnum">
        {detail.slots.map((slot) => (
          <tr key={slot.id} className="text-[var(--text)]">
            <td>{slot.id}</td>
            <td>
              {slot.is_processing
                ? translate('developer.slotBusy')
                : translate('developer.slotIdle')}
            </td>
            <td>{slot.n_ctx ?? '—'}</td>
            <td>{slot.n_past ?? '—'}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** Adapter scales (runtime) and adapter file add/remove (requires restart). */
function LoraBlock({
  detail,
  onAdd,
  onRemove,
  pending,
}: {
  detail: DeveloperInstanceDetail;
  onAdd: (path: string) => Promise<void>;
  onRemove: (path: string) => Promise<void>;
  pending: boolean;
}) {
  const client = useQueryClient();
  const [newPath, setNewPath] = useState('');
  const setScales = useMutation({
    mutationFn: (adapters: Array<{ id: number; scale: number }>) =>
      developerApi.setLora(detail.id, adapters),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ['developer', 'instance', detail.id] });
      toast.success(translate('developer.loraSaved'));
    },
    onError: (error: unknown) => toast.error(errorMessage(error)),
  });

  const adapters = detail.lora_adapters ?? [];
  return (
    <div className="flex flex-col gap-1">
      {adapters.length ? (
        adapters.map((adapter) => (
          <div key={adapter.id} className="flex items-center gap-2">
            <span className="min-w-0 flex-1 truncate font-mono text-[length:var(--text-2xs)] text-[var(--text)]">
              {adapter.path || `#${adapter.id}`}
            </span>
            <Input
              type="number"
              inputSize="sm"
              min={0}
              max={1}
              step={0.05}
              defaultValue={String(adapter.scale ?? 1)}
              data-testid={`developer-lora-scale-${adapter.id}`}
              className="max-w-[6rem]"
              onBlur={(event) => {
                const scale = Number(event.target.value);
                if (Number.isFinite(scale) && scale !== adapter.scale) {
                  setScales.mutate([{ id: adapter.id, scale }]);
                }
              }}
            />
            <Button
              size="sm"
              variant="ghost"
              disabled={pending}
              data-testid={`developer-lora-remove-${adapter.id}`}
              onClick={() => {
                if (adapter.path) void onRemove(adapter.path).catch(() => undefined);
              }}
            >
              {translate('developer.loraRemove')}
            </Button>
          </div>
        ))
      ) : (
        <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
          {translate('developer.loraNone')}
        </p>
      )}
      {detail.lora_adapters !== null ? (
        <div className="flex items-center gap-2">
          <Input
            inputSize="sm"
            value={newPath}
            onChange={(event) => setNewPath(event.target.value)}
            placeholder={translate('developer.loraAddPlaceholder')}
            data-testid="developer-lora-new-path"
            aria-label={translate('developer.loraAddPlaceholder')}
            className="min-w-0 flex-1 font-mono"
          />
          <Button
            size="sm"
            variant="secondary"
            loading={pending}
            disabled={!newPath.trim() || pending}
            data-testid="developer-lora-add"
            onClick={() => {
              const path = newPath.trim();
              if (!path) return;
              void onAdd(path).then(
                () => setNewPath(''),
                () => undefined,
              );
            }}
          >
            {translate('developer.loraAdd')}
          </Button>
        </div>
      ) : null}
      <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
        {translate('developer.loraRestartNote')}
      </p>
    </div>
  );
}

/** Debug-only note for the argv tail (`extra_args`); managed flags stay protected. */
function ArgvBlock({
  detail,
  onSave,
  pending,
}: {
  detail: DeveloperInstanceDetail;
  onSave: (extraArgs: string) => void;
  pending: boolean;
}) {
  const [value, setValue] = useState(detail.extra_args);
  return (
    <div className="flex flex-col gap-1 border-t border-[var(--border)] pt-2">
      <span className="text-[length:var(--text-2xs)] font-medium text-[var(--text)]">
        {translate('developer.argvTitle')}
      </span>
      <code className="break-anywhere whitespace-pre-wrap font-mono text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
        {detail.command}
      </code>
      <textarea
        rows={2}
        value={value}
        onChange={(event) => setValue(event.target.value)}
        placeholder={translate('developer.argvPlaceholder')}
        aria-label={translate('developer.argvTitle')}
        data-testid="developer-extra-args"
        className="w-full rounded-[var(--radius-sm)] border border-[var(--border-control)] bg-[var(--surface)] px-[var(--space-2)] py-1 font-mono text-[length:var(--text-2xs)] text-[var(--text)] outline-none focus:ring-2 focus:ring-[var(--focus-ring)]"
      />
      <div className="flex items-center gap-2">
        <Button
          size="sm"
          variant="secondary"
          loading={pending}
          disabled={pending || value === detail.extra_args}
          data-testid="developer-extra-args-save"
          onClick={() => onSave(value)}
        >
          {translate('developer.argvSave')}
        </Button>
        <span className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
          {translate('developer.argvHelp')}
        </span>
      </div>
    </div>
  );
}

/** One running instance, with everything the build says about itself. */
function InstanceDetail({ instanceId }: { instanceId: string }) {
  const client = useQueryClient();
  const detail = useQuery({
    queryKey: ['developer', 'instance', instanceId],
    queryFn: () => developerApi.instance(instanceId),
    retry: false,
    staleTime: 5_000,
  });

  const refreshAfterRelaunch = async () => {
    await Promise.all([
      client.invalidateQueries({ queryKey: ['developer', 'status'] }),
      client.invalidateQueries({ queryKey: ['instances'] }),
    ]);
  };
  const relaunch = useMutation({
    mutationFn: (overrides: Record<string, unknown>) => developerApi.launch(instanceId, overrides),
    onSuccess: async () => {
      await refreshAfterRelaunch();
      toast.success(translate('developer.relaunchSuccess'));
    },
    onError: (error: unknown) => toast.error(errorMessage(error)),
  });
  const loraAdapter = useMutation({
    mutationFn: ({ action, path }: { action: 'add' | 'remove'; path: string }) =>
      developerApi.loraAdapter(instanceId, action, path),
    onSuccess: async (_data, variables) => {
      await refreshAfterRelaunch();
      toast.success(
        translate(variables.action === 'add' ? 'developer.loraAdded' : 'developer.loraRemoved'),
      );
    },
    onError: (error: unknown) => toast.error(errorMessage(error)),
  });

  if (detail.isPending) return <LoadingState label={translate('settings.loading')} />;
  if (detail.isError) {
    return (
      <p className="text-[length:var(--text-2xs)] text-[var(--warning)]">
        {errorMessage(detail.error)}
      </p>
    );
  }

  const data = detail.data;
  return (
    <div className="flex flex-col gap-2">
      <p className="break-anywhere font-mono text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
        {data.model_path || data.name}
      </p>
      <MetricsRow
        detail={data}
        onToggle={(enabled) => relaunch.mutate({ metrics: enabled })}
        pending={relaunch.isPending}
      />
      <div className="flex flex-wrap gap-x-3 gap-y-1 text-[length:var(--text-2xs)]">
        <span className="text-[var(--text-tertiary)]">
          {translate('developer.sleeping')}:{' '}
          <span className="text-[var(--text)]">
            {data.is_sleeping === null
              ? translate('developer.unknown')
              : data.is_sleeping
                ? translate('developer.yes')
                : translate('developer.no')}
          </span>
        </span>
        <span className="text-[var(--text-tertiary)]">
          {translate('developer.effortLevels')}:{' '}
          <span className="text-[var(--text)]">
            {data.reasoning_effort_levels?.join(', ') || translate('developer.unknown')}
          </span>
        </span>
        {data.reasoning_effort_rejected.length ? (
          <span className="text-[var(--warning)]">
            {translate('developer.effortRejected')}: {data.reasoning_effort_rejected.join(', ')}
          </span>
        ) : null}
      </div>
      <SlotsBlock detail={data} />
      <LoraBlock
        detail={data}
        onAdd={async (path) => {
          await loraAdapter.mutateAsync({ action: 'add', path });
        }}
        onRemove={async (path) => {
          await loraAdapter.mutateAsync({ action: 'remove', path });
        }}
        pending={loraAdapter.isPending}
      />
      <ArgvBlock
        key={`${data.id}:${data.extra_args}`}
        detail={data}
        onSave={(extraArgs) => relaunch.mutate({ extra_args: extraArgs })}
        pending={relaunch.isPending}
      />
    </div>
  );
}

/** Recent redacted Gateway/Chat requests; captured only while developer mode is on. */
function RequestLogPanel() {
  const client = useQueryClient();
  const requests = useQuery({
    queryKey: ['developer', 'requests'],
    queryFn: () => developerApi.requests(30),
    retry: false,
    refetchInterval: 3_000,
  });
  const clear = useMutation({
    mutationFn: () => developerApi.clearRequests(),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ['developer', 'requests'] });
      toast.success(translate('developer.requestsCleared'));
    },
    onError: (error: unknown) => toast.error(errorMessage(error)),
  });

  const entries: DeveloperRequestLogEntry[] = requests.data?.entries ?? [];
  return (
    <section
      data-testid="developer-requests"
      className="flex flex-col gap-2 rounded-[var(--radius-md)] border border-[var(--border)] p-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="text-[length:var(--text-xs)] font-medium text-[var(--text)]">
          {translate('developer.requestsTitle')}
        </h4>
        <Button
          size="sm"
          variant="ghost"
          loading={clear.isPending}
          disabled={!entries.length}
          data-testid="developer-requests-clear"
          onClick={() => clear.mutate()}
        >
          {translate('developer.requestsClear')}
        </Button>
      </div>
      <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
        {translate('developer.requestsHint')}
      </p>
      {requests.isError ? (
        <p className="text-[length:var(--text-2xs)] text-[var(--warning)]">
          {errorMessage(requests.error)}
        </p>
      ) : !entries.length ? (
        <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
          {translate('developer.requestsEmpty')}
        </p>
      ) : (
        <div className="flex flex-col gap-1">
          {entries.map((entry) => (
            <details
              key={entry.seq}
              data-testid={`developer-request-${entry.seq}`}
              className="rounded-[var(--radius-sm)] border border-[var(--border)] px-2 py-1"
            >
              <summary className="flex cursor-pointer flex-wrap items-center gap-x-2 gap-y-0.5 text-[length:var(--text-2xs)]">
                <span className="font-mono text-[var(--accent-text)]">{entry.source}</span>
                <span className="break-anywhere font-mono text-[var(--text)]">
                  {entry.method} {entry.path}
                </span>
                <span className="text-[var(--text-tertiary)]">
                  {entry.status ?? '—'}
                  {entry.ms !== null ? ` · ${entry.ms} ms` : ''}
                </span>
              </summary>
              <div className="mt-1 flex flex-col gap-1 text-[length:var(--text-2xs)]">
                <span className="text-[var(--text-tertiary)]">
                  {entry.at}
                  {entry.instance_name ? ` · ${entry.instance_name}` : ''}
                </span>
                <pre className="break-anywhere max-h-72 overflow-auto whitespace-pre-wrap rounded-[var(--radius-sm)] bg-[var(--surface-sunken)] p-2 font-mono text-[var(--text)]">
                  {prettyBody(entry.body)}
                </pre>
                {entry.truncated ? (
                  <span className="text-[var(--warning)]">
                    {translate('developer.requestsTruncated', { chars: entry.body_chars })}
                  </span>
                ) : null}
              </div>
            </details>
          ))}
        </div>
      )}
    </section>
  );
}

export function DeveloperPanel() {
  const status = useQuery({ queryKey: ['developer', 'status'], queryFn: developerApi.status });
  const instances = useQuery({ queryKey: ['instances'], queryFn: instancesApi.list });

  if (status.isPending) return <LoadingState label={translate('settings.loading')} />;
  if (status.isError) {
    return (
      <p className="text-[length:var(--text-2xs)] text-[var(--warning)]">
        {errorMessage(status.error)}
      </p>
    );
  }
  if (!status.data.enabled) return null;

  // Only chat-serving, running instances are asked: an auxiliary `[KB]`/`[TTS]`
  // process answers the same endpoints, but its state belongs to the speech or
  // knowledge page, not to this diagnostics list.
  const running = (instances.data ?? []).filter(
    (inst) => inst.status === 'running' && inst.serves_chat,
  );

  return (
    <section
      data-testid="developer-panel"
      className="flex flex-col gap-3 rounded-[var(--radius-md)] border border-[var(--border)] p-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="text-[length:var(--text-xs)] font-medium text-[var(--text)]">
          {translate('developer.title')}
        </h4>
        <Button
          size="sm"
          variant="ghost"
          onClick={() => void status.refetch()}
          data-testid="developer-refresh"
        >
          {translate('common.retry')}
        </Button>
      </div>

      {running.length === 0 ? (
        <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
          {translate('developer.noRunningInstance')}
        </p>
      ) : (
        running.map((inst) => (
          <div
            key={inst.id}
            data-testid={`developer-instance-${inst.id}`}
            className="flex flex-col gap-2 border-t border-[var(--border)] pt-2 first:border-t-0 first:pt-0"
          >
            <span className="text-[length:var(--text-xs)] text-[var(--text)]">
              {inst.name} · :{inst.port}
            </span>
            <InstanceDetail instanceId={inst.id} />
          </div>
        ))
      )}
      <RequestLogPanel />
    </section>
  );
}
