import { useEffect, useMemo, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Archive, Copy, Download, FolderOpen, Info, Pause, Play, RotateCcw, Stethoscope, Terminal, Trash2 } from 'lucide-react';
import { toast } from 'sonner';
import { useInstanceStore } from '@/lib/stores/instances';
import { useHandoffStore } from '@/lib/stores/handoff';
import { instancesApi, historyApi, systemApi } from '@/lib/api';
import { downloadFile, openPath, saveTextAsFile } from '@/lib/api/client';
import type { HistoryRecord, InstanceSocketMessage, LogLine } from '@/lib/api/types';
import { translate, localizeBackendError } from '@/lib/i18n';
import { cn, formatDuration, formatTime } from '@/lib/utils';
import { Badge, EmptyState, LoadingState, SectionHeader } from '@/components/ui/Feedback';
import { Button } from '@/components/ui/Button';
import { Input } from '@/components/ui/Input';

/**
 * Observability: instances, live logs, resource monitor, launch history.
 *
 * Logs stream over a WebSocket that reconnects with backoff (the shared socket helper
 * refreshes the session token before each attempt, because a restarted backend issues a
 * new one). The buffer is bounded on **both** line count and bytes: a chatty model can
 * emit megabytes in seconds, and 1.0 learned that a line cap alone is not a memory cap.
 *
 * **The `instances` tab (2026-11-28).** The dashboard page was deleted — its model
 * table duplicated the toolbar capsule — but four lifecycle actions lived *only*
 * there: restart, remove, run a command in an instance, and fetch its diagnosis.
 * Deleting the page without them would have been a capability regression, so they
 * moved here next to the logs that make their effects observable.
 */
type Tab = 'instances' | 'logs' | 'monitor' | 'history';

const MAX_LINES = 5000;
const MAX_BYTES = 4 * 1024 * 1024;

export function ObservabilityPage() {
  const [tab, setTab] = useState<Tab>('instances');
  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
      <div className="border-b border-[var(--border)] px-5 pt-4">
        <SectionHeader title={translate('nav.observability')} description={translate('observability.subtitle')} />
        <div role="tablist" aria-label={translate('nav.observability')} className="mt-3 flex gap-1">
          {(
            [
              ['instances', 'obs.tabInstances'],
              ['logs', 'nav.logs'],
              ['monitor', 'nav.monitor'],
              ['history', 'nav.history'],
            ] as const
          ).map(([id, labelKey]) => (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={tab === id}
              data-testid={`obs-tab-${id}`}
              onClick={() => setTab(id)}
              className={cn(
                'relative h-8 px-3 text-[length:var(--text-sm)]',
                tab === id ? 'font-medium text-[var(--text)]' : 'text-[var(--text-tertiary)] hover:text-[var(--text)]',
              )}
            >
              {translate(labelKey)}
              {tab === id ? (
                <span aria-hidden="true" className="absolute inset-x-2 -bottom-px h-0.5 rounded-full bg-[var(--accent)]" />
              ) : null}
            </button>
          ))}
        </div>
      </div>
      <div className="min-h-0 flex-1 overflow-hidden">
        {tab === 'instances' ? (
          <InstancesPanel />
        ) : tab === 'logs' ? (
          <LogsPanel />
        ) : tab === 'monitor' ? (
          <MonitorPanel />
        ) : (
          <HistoryPanel />
        )}
      </div>
    </div>
  );
}

/**
 * Instance lifecycle, moved from the deleted dashboard page.
 *
 * Four actions are here because nothing else offers them: restart, remove, run a
 * command inside a running instance, and fetch the instance's diagnosis. Start is
 * deliberately absent — launching goes through the parameter editor / model picker,
 * where the preflight gate and the parameter schema live.
 *
 * Remove confirms first and names the instance: the backend refuses while the process
 * is alive (§2.14), so the button is also how a user discovers that an instance is
 * still running.
 */
function InstancesPanel() {
  const instances = useInstanceStore((state) => state.instances);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [diagnosis, setDiagnosis] = useState<{
    id: string;
    entries: Array<{ code: string; detail: string; severity: string }>;
  } | null>(null);

  const run = async (id: string, action: () => Promise<unknown>) => {
    setBusyId(id);
    try {
      await action();
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="flex h-full flex-col gap-3 overflow-auto p-5">
      {instances.length === 0 ? (
        <EmptyState
          title={translate('obs.instancesEmptyTitle')}
          description={translate('obs.instancesEmptyHint')}
        />
      ) : (
        <ul className="flex flex-col gap-2" data-testid="obs-instances">
          {instances.map((instance) => (
            <li
              key={instance.id}
              className="rounded-[var(--radius-lg)] border border-[var(--border)] bg-[var(--surface)] p-3"
            >
              <div className="flex flex-wrap items-center gap-2">
                <span className="min-w-0 flex-1 truncate text-[length:var(--text-sm)] font-medium">
                  {instance.name}
                </span>
                <Badge tone={instance.status === 'running' ? 'success' : 'neutral'} dot>
                  {translate(`badge.${instance.status}`)}
                </Badge>
                <span className="tnum text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                  {instance.host}:{instance.port}
                </span>
              </div>
              <p className="mt-1 break-anywhere font-mono text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                {instance.model_path}
              </p>
              <div className="mt-2 flex flex-wrap gap-1.5">
                <Button
                  size="sm"
                  variant="secondary"
                  loading={busyId === instance.id}
                  onClick={() => void run(instance.id, () => instancesApi.restart(instance.id))}
                >
                  <RotateCcw size={13} aria-hidden="true" />
                  {translate('obs.instanceRestart')}
                </Button>
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() =>
                    void run(instance.id, async () => {
                      const result = await instancesApi.diagnosis(instance.id);
                      setDiagnosis({ id: instance.id, entries: result.diagnosis ?? [] });
                    })
                  }
                >
                  <Stethoscope size={13} aria-hidden="true" />
                  {translate('obs.instanceDiagnose')}
                </Button>
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() =>
                    void run(instance.id, async () => {
                      const { argv } = await instancesApi.command(instance.id);
                      await navigator.clipboard.writeText(argv.join(' '));
                      toast.success(translate('obs.instanceCommandCopied'));
                    })
                  }
                >
                  <Terminal size={13} aria-hidden="true" />
                  {translate('obs.instanceCommand')}
                </Button>
                <Button
                  size="sm"
                  variant="danger"
                  onClick={() => {
                    if (!window.confirm(translate('obs.instanceRemoveConfirm', { name: instance.name }))) return;
                    void run(instance.id, () => instancesApi.remove(instance.id));
                  }}
                >
                  <Trash2 size={13} aria-hidden="true" />
                  {translate('obs.instanceRemove')}
                </Button>
              </div>
            </li>
          ))}
        </ul>
      )}

      {diagnosis ? (
        <div
          data-testid="obs-diagnosis"
          className="rounded-[var(--radius-lg)] border border-[var(--border)] bg-[var(--surface)] p-3"
        >
          <div className="flex items-center justify-between gap-2">
            <p className="text-[length:var(--text-xs)] font-medium">
              {translate('obs.instanceDiagnoseTitle')}
            </p>
            <Button size="sm" variant="ghost" onClick={() => setDiagnosis(null)}>
              {translate('app.close')}
            </Button>
          </div>
          {diagnosis.entries.length === 0 ? (
            <p className="mt-2 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
              {translate('obs.instanceDiagnoseClean')}
            </p>
          ) : (
            <ul className="mt-2 flex flex-col gap-1.5">
              {diagnosis.entries.map((entry) => (
                <li key={`${entry.code}-${entry.detail.slice(0, 16)}`} className="flex gap-2">
                  <Badge
                    tone={entry.severity === 'error' ? 'danger' : entry.severity === 'warning' ? 'warning' : 'info'}
                    dot
                  >
                    {translate(`diag.severity.${entry.severity}`)}
                  </Badge>
                  <span className="min-w-0 flex-1 break-anywhere font-mono text-[length:var(--text-2xs)] text-[var(--text-secondary)]">
                    {entry.detail}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      ) : null}
    </div>
  );
}

function LogsPanel() {
  const instances = useInstanceStore((state) => state.instances);
  const [instanceId, setInstanceId] = useState('');
  const [lines, setLines] = useState<LogLine[]>([]);
  const [paused, setPaused] = useState(false);
  const [level, setLevel] = useState<'all' | 'stdout' | 'stderr' | 'system'>('all');
  const [search, setSearch] = useState('');
  const [status, setStatus] = useState<'connecting' | 'connected' | 'reconnecting'>('connecting');
  /**
   * Rows the server admitted it dropped. Surfaced in the footer, because a log
   * panel that silently loses "the line where it died" reads as normal output —
   * that is the whole reason the backend sends `logs_dropped` at all.
   */
  const [dropped, setDropped] = useState(0);
  const bytes = useRef(0);
  const scroller = useRef<HTMLDivElement | null>(null);
  const stick = useRef(true);

  /*
    Consume the "open the logs for *this* instance" handoff.

    The dashboard's diagnosis dialog sets it after a failed launch. Without this
    read the panel defaults to `running[0]` — and a failed instance is by
    definition not running, so the user landed on some unrelated instance's log
    and had to hunt. `takeLogs` clears the slot on read, so a later visit does not
    silently reselect a stale instance.
  */
  const takeLogs = useHandoffStore((state) => state.takeLogs);
  useEffect(() => {
    const requested = takeLogs();
    if (requested) setInstanceId(requested);
  }, [takeLogs]);

  const running = instances.filter((i) => i.status === 'running' || i.status === 'starting');
  /*
    A handed-off instance may no longer be running (it failed and was cleaned up),
    so it has to be selectable in the picker too — otherwise the request selects a
    value the `<select>` has no option for and the browser silently falls back to
    the first entry.
  */
  const selectable = instanceId && !running.some((i) => i.id === instanceId)
    ? [...running, ...instances.filter((i) => i.id === instanceId && !running.some((r) => r.id === i.id))]
    : running;
  const active = instanceId || running[0]?.id || '';
  const pausedRef = useRef(paused);
  pausedRef.current = paused;

  useEffect(() => {
    if (!active) {
      setLines([]);
      setDropped(0);
      return;
    }
    setLines([]);
    setDropped(0);
    bytes.current = 0;
    const watcher = instancesApi.watchLogs(active, {
      onMessage: (message) => {
        if (pausedRef.current) return;
        /*
          Frames are discriminated by `type` and the row fields are **flat**
          (`{type, timestamp, source, line}`). This used to read
          `payload.line` as a nested `LogLine` object, so the gate
          `!payload.line` was false for every real frame — the panel stayed
          empty while the socket was healthy. `logs_dropped` and `ping` are the
          other two frame types and are handled explicitly rather than by
          falling through.
        */
        const frame = message as Partial<InstanceSocketMessage>;        if (frame.type === 'logs_dropped') {
          setDropped((current) => current + Number(frame.count ?? 0));
          return;
        }
        if (frame.type !== 'logs') return;
        const incoming: LogLine = {
          timestamp: String(frame.timestamp ?? ''),
          source: String(frame.source ?? 'system'),
          line: String(frame.line ?? ''),
        };
        if (!incoming.line) return;
        bytes.current += incoming.line.length;
        setLines((current) => {
          let next = [...current, incoming];
          // Line cap first, then a byte cap: a single enormous line would sail past a
          // line-only bound (measured: one minified blob was 3.9 MB).
          if (next.length > MAX_LINES) next = next.slice(next.length - MAX_LINES);
          while (bytes.current > MAX_BYTES && next.length > 1) {
            const dropped = next.shift();
            bytes.current -= dropped ? dropped.line.length : 0;
          }
          return next;
        });
      },
      onStatus: (value) => setStatus(value === 'connected' ? 'connected' : value === 'closed' ? 'reconnecting' : 'reconnecting'),
    });
    return () => watcher.close();
  }, [active]);

  useEffect(() => {
    if (!stick.current) return;
    const node = scroller.current;
    if (node) node.scrollTop = node.scrollHeight;
  }, [lines]);

  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return lines.filter((line) => {
      if (level !== 'all' && line.source !== level) return false;
      if (needle && !line.line.toLowerCase().includes(needle)) return false;
      return true;
    });
  }, [lines, level, search]);

  const download = async () => {
    const body = filtered.map((line) => `${line.timestamp} [${line.source}] ${line.line}`).join('\n');
    try {
      const result = await saveTextAsFile(`lunarshroud-logs-${Date.now()}.txt`, body, {
        filters: [{ name: 'Text', extensions: ['txt'] }],
        mimeType: 'text/plain;charset=utf-8',
      });
      if (result.saved) toast.success(translate('logs.downloaded'));
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    }
  };

  /**
   * Copy the **filtered** view, not the whole buffer: the filter is what the user is
   * looking at, and copying rows they already hid makes the paste disagree with the
   * screen.
   */
  const copyVisible = async () => {
    const body = filtered.map((line) => `${line.timestamp} [${line.source}] ${line.line}`).join('\n');
    try {
      await navigator.clipboard.writeText(body);
      toast.success(translate('logs.copied', { count: filtered.length }));
    } catch {
      // The clipboard API needs a secure context and a user gesture. Both are true
      // here in practice, so a failure is worth reporting rather than swallowing.
      toast.error(translate('logs.copyFailed'));
    }
  };

  const revealLogsFolder = async () => {
    // Ask the backend where the directory actually is: it depends on the data
    // directory resolution (portable marker / APPDATA fallback), so the UI must not
    // guess a path.
    try {
      const paths = await systemApi.paths();
      const result = await openPath(paths.logs_dir);
      if (!result.ok) toast.error(result.error || translate('logs.openFailed'));
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    }
  };

  /**
   * Download every log file as one zip.
   *
   * The in-memory buffer view is what the user is looking at; this is the file on
   * disk, which is what a bug report needs. They are different things and the two
   * buttons say so.
   */
  const downloadBundle = async () => {
    try {
      await downloadFile(
        systemApi.logsBundlePath(),
        `lunarshroud-logs-${Date.now()}.zip`,
      );
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    }
  };

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex flex-wrap items-center gap-2 border-b border-[var(--border)] px-4 py-2">
        <select
          value={active}
          onChange={(event) => setInstanceId(event.target.value)}
          aria-label={translate('nav.logs')}
          className="h-[var(--control-h-sm)] rounded-[var(--radius-sm)] border border-[var(--border-control)] bg-[var(--surface)] px-2 text-[length:var(--text-xs)] outline-none"
        >
          {selectable.length === 0 ? (
            <option value="">{translate('logs.noInstances')}</option>
          ) : (
            selectable.map((instance) => (
              <option key={instance.id} value={instance.id}>
                {instance.name}
              </option>
            ))
          )}
        </select>

        <select
          value={level}
          onChange={(event) => setLevel(event.target.value as typeof level)}
          aria-label={translate('logs.level')}
          className="h-[var(--control-h-sm)] rounded-[var(--radius-sm)] border border-[var(--border-control)] bg-[var(--surface)] px-2 text-[length:var(--text-xs)] outline-none"
        >
          <option value="all">{translate('logs.all')}</option>
          <option value="stdout">stdout</option>
          <option value="stderr">stderr</option>
          <option value="system">system</option>
        </select>

        <Input
          value={search}
          onChange={(event) => setSearch(event.target.value)}
          placeholder={translate('logs.searchPh')}
          inputSize="sm"
          className="max-w-[16rem]"
        />

        <span className="text-[length:var(--text-2xs)] tnum text-[var(--text-tertiary)]">
          {filtered.length} / {lines.length}
        </span>
        {/*
          Only rendered once the server has actually dropped something: an
          always-present "0 dropped" chip is noise, and a user who never loses a
          line should not be made to wonder what it means.
        */}
        {dropped > 0 ? (
          <Badge tone="warning" dot>
            {translate('logs.dropped', { count: dropped })}
          </Badge>
        ) : null}
        <Badge tone={status === 'connected' ? 'success' : 'warning'} dot>
          {status}
        </Badge>

        <span className="flex-1" />
        <Button
          size="sm"
          variant="ghost"
          onClick={() => setPaused((value) => !value)}
          aria-pressed={paused}
          aria-label={paused ? translate('logs.resume') : translate('logs.pause')}
        >
          {paused ? <Play size={13} aria-hidden="true" /> : <Pause size={13} aria-hidden="true" />}
          {paused ? translate('logs.resume') : translate('logs.pause')}
        </Button>
        <Button
          size="sm"
          variant="ghost"
          onClick={() => setLines([])}
          aria-label={translate('logs.clear')}
          title={translate('logs.clear')}
        >
          <Trash2 size={13} aria-hidden="true" />
        </Button>
        <Button
          size="sm"
          variant="ghost"
          onClick={() => void copyVisible()}
          disabled={!filtered.length}
          aria-label={translate('logs.copy')}
          title={translate('logs.copy')}
        >
          <Copy size={13} aria-hidden="true" />
        </Button>
        <Button
          size="sm"
          variant="ghost"
            onClick={() => void download()}
          disabled={!filtered.length}
          aria-label={translate('logs.download')}
          title={translate('logs.download')}
        >
          <Download size={13} aria-hidden="true" />
        </Button>
        <Button
          size="sm"
          variant="ghost"
          onClick={() => void downloadBundle()}
          aria-label={translate('logs.downloadBundle')}
          title={translate('logs.downloadBundle')}
        >
          <Archive size={13} aria-hidden="true" />
        </Button>
        <Button
          size="sm"
          variant="ghost"
          onClick={() => void revealLogsFolder()}
          aria-label={translate('logs.openFolder')}
          title={translate('logs.openFolder')}
        >
          <FolderOpen size={13} aria-hidden="true" />
        </Button>
      </div>

      <div
        ref={scroller}
        onScroll={() => {
          const node = scroller.current;
          if (!node) return;
          stick.current = node.scrollHeight - node.scrollTop - node.clientHeight < 40;
        }}
        data-testid="log-view"
        className="min-h-0 flex-1 overflow-auto bg-[var(--code-bg)] p-2"
      >
        {!active ? (
          <div className="p-6 text-center">
            <p className="font-mono text-[length:var(--text-sm)] text-[var(--code-fg)]">
              {translate('logs.noInstances')}
            </p>
            <p className="mt-1 font-mono text-[length:var(--text-2xs)] text-[var(--code-gutter)]">
              {translate('logs.emptySub')}
            </p>
          </div>
        ) : filtered.length === 0 ? (
          <p className="p-6 text-center font-mono text-[length:var(--text-xs)] text-[var(--code-gutter)]">
            {translate('logs.empty')}
          </p>
        ) : (
          <ol className="flex flex-col">
            {filtered.map((line, index) => (
              <li
                key={`${line.timestamp}-${index}`}
                className={cn(
                  'whitespace-pre-wrap break-anywhere font-mono text-[length:var(--text-2xs)] leading-[1.5]',
                  line.source === 'stderr' ? 'text-[var(--danger)]' : 'text-[var(--code-fg)]',
                )}
              >
                <span className="select-none text-[var(--code-gutter)]">{line.timestamp} </span>
                {line.line}
              </li>
            ))}
          </ol>
        )}
      </div>
    </div>
  );
}

function MonitorPanel() {
  const overview = useQuery({ queryKey: ['system', 'overview'], queryFn: systemApi.overview, refetchInterval: 3000 });
  const data = overview.data;

  /*
    1.0's rule: when the launcher owns any GPU process, show only those — otherwise
    show every process on the card, because "something else is using my VRAM" is
    still the question the user is asking.
  */
  const shownProcesses = useMemo(() => {
    const all = data?.gpu_processes ?? [];
    const managed = all.filter((proc) => proc.managed);
    return managed.length ? managed : all;
  }, [data?.gpu_processes]);

  if (overview.isPending) return <LoadingState />;

  return (
    <div className="h-full overflow-y-auto p-5">
      <div className="mx-auto grid max-w-[56rem] gap-3 sm:grid-cols-2 lg:grid-cols-3">
        <MetricCard
          label={translate('sidebar.chipCpu')}
          value={data?.cpu_percent === undefined ? '—' : `${Math.round(data.cpu_percent)}%`}
        />
        <MetricCard
          label={translate('sidebar.chipRam')}
          value={
            data
              ? `${data.memory_used_gb.toFixed(1)} / ${data.memory_total_gb.toFixed(1)} GiB`
              : '—'
          }
        />
        <MetricCard
          label={translate('sidebar.chipVram')}
          value={
            data?.gpus?.[0]
              ? `${Math.round(data.gpus[0].memory_used_mb / 1024)} / ${Math.round(data.gpus[0].memory_total_mb / 1024)} GiB`
              : translate('sidebar.chipNoGpu')
          }
          muted={!data?.gpus?.length}
        />
      </div>

      {data?.gpus?.length ? (
        <div className="mx-auto mt-4 max-w-[56rem] rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--surface)]">
          <table className="w-full text-[length:var(--text-xs)]">
            <thead>
              <tr className="border-b border-[var(--border)] text-[var(--text-tertiary)]">
                <th className="px-3 py-1.5 text-start font-medium">GPU</th>
                <th className="px-3 py-1.5 text-end font-medium">{translate('monitor.utilization')}</th>
                <th className="px-3 py-1.5 text-end font-medium">{translate('monitor.vram')}</th>
                <th className="px-3 py-1.5 text-end font-medium">{translate('monitor.temp')}</th>
              </tr>
            </thead>
            <tbody>
              {data.gpus.map((gpu) => (
                <tr key={gpu.index} className="border-b border-[var(--border-faint,var(--border))] last:border-0">
                  <td className="max-w-[18rem] truncate px-3 py-1.5">{gpu.name}</td>
                  <td className="px-3 py-1.5 text-end tnum">
                    {gpu.utilization === null ? '—' : `${Math.round(gpu.utilization)}%`}
                  </td>
                  <td className="px-3 py-1.5 text-end tnum">
                    {Math.round(gpu.memory_used_mb / 1024)} / {Math.round(gpu.memory_total_mb / 1024)} GiB
                  </td>
                  <td className="px-3 py-1.5 text-end tnum">
                    {gpu.temperature === null ? '—' : `${Math.round(gpu.temperature)}°C`}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}

      {/*
        GPU processes. The backend has computed `gpu_processes` on every
        `/api/system/overview` call since the monitor was written — `main.py` passes
        the launcher's own instance PIDs so each row can say whether it is ours —
        and `GpuProcess` has been in `types.ts` the whole time. Nothing rendered it,
        so "which process is holding my VRAM" had no answer in the UI even though
        the launcher already knew.

        1.0 showed only the launcher's own rows when there were any, falling back to
        every row otherwise; that is the distinction a user can act on, and it is
        kept here. `memory_used_mb` can be absent (a driver that reports the process
        but not its footprint), so the cell says "N/A" rather than `NaN GB`.
      */}
      <div
        data-testid="gpu-processes"
        className="mx-auto mt-4 max-w-[56rem] rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--surface)]"
      >
        <div className="border-b border-[var(--border)] px-3 py-2">
          <h3 className="text-[length:var(--text-xs)] font-medium">
            {translate('monitor.procTitle')}
          </h3>
        </div>
        {shownProcesses.length ? (
          <table className="w-full text-[length:var(--text-xs)]">
            <thead>
              <tr className="border-b border-[var(--border)] text-[var(--text-tertiary)]">
                <th className="px-3 py-1.5 text-start font-medium">PID</th>
                <th className="px-3 py-1.5 text-start font-medium">{translate('monitor.procName')}</th>
                <th className="px-3 py-1.5 text-end font-medium">{translate('monitor.vramUsage')}</th>
                <th className="px-3 py-1.5 text-end font-medium">{translate('monitor.type')}</th>
              </tr>
            </thead>
            <tbody>
              {shownProcesses.map((proc) => (
                <tr
                  key={`${proc.pid}-${proc.name}`}
                  className="border-b border-[var(--border-faint,var(--border))] last:border-0"
                >
                  <td className="px-3 py-1.5 tnum">{proc.pid}</td>
                  <td className="max-w-[20rem] truncate px-3 py-1.5">{proc.name}</td>
                  <td className="px-3 py-1.5 text-end tnum">
                    {typeof proc.memory_used_mb === 'number'
                      ? `${(proc.memory_used_mb / 1024).toFixed(2)} GiB`
                      : 'N/A'}
                  </td>
                  <td className="px-3 py-1.5 text-end">
                    <Badge tone={proc.managed ? 'success' : 'neutral'}>
                      {proc.managed ? translate('monitor.managed') : translate('monitor.other')}
                    </Badge>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <p className="px-3 py-2 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
            {translate('monitor.noGpuProcs')}
          </p>
        )}
      </div>
    </div>
  );
}

function MetricCard({ label, value, muted = false }: { label: string; value: string; muted?: boolean }) {
  return (
    <div className="rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--surface)] p-3">
      <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">{label}</p>
      <p
        className={cn(
          'mt-1 text-[length:var(--text-lg)] font-semibold tnum',
          muted ? 'text-[var(--text-tertiary)]' : 'text-[var(--text)]',
        )}
      >
        {value}
      </p>
    </div>
  );
}

function HistoryPanel() {
  const [offset, setOffset] = useState(0);
  const [detailId, setDetailId] = useState<number | null>(null);
  const limit = 50;
  const history = useQuery({
    queryKey: ['history', offset],
    queryFn: () => historyApi.list(limit, offset),
  });

  const records: HistoryRecord[] = history.data ?? [];

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex items-center gap-2 border-b border-[var(--border)] px-4 py-2">
        <Button size="sm" variant="ghost" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - limit))}>
          {translate('history.prevPage')}
        </Button>
        <Button
          size="sm"
          variant="ghost"
          disabled={records.length < limit}
          onClick={() => setOffset(offset + limit)}
        >
          {translate('history.nextPage')}
        </Button>
        <span className="flex-1" />
        <Button
          size="sm"
          variant="dangerGhost"
          onClick={async () => {
            /*
              Single-row delete already confirms; "clear all" is the larger version
              of the same action and had none. The history is not recoverable — it
              is the only record of which launch produced which failure.
            */
            if (!window.confirm(translate('history.confirmClear'))) return;
            try {
              await historyApi.clear();
              void history.refetch();
            } catch (error) {
              toast.error(localizeBackendError(error instanceof Error ? error.message : error));
            }
          }}
        >
          {translate('history.clearAll')}
        </Button>
      </div>
      <div className="min-h-0 flex-1 overflow-auto">
        {history.isPending ? (
          <LoadingState />
        ) : records.length === 0 ? (
          <EmptyState title={translate('history.empty')} description={translate('history.emptySub')} />
        ) : (
          <table className="w-full text-[length:var(--text-xs)]">
            <thead>
              <tr className="sticky top-0 border-b border-[var(--border)] bg-[var(--panel)] text-[var(--text-tertiary)]">
                <th className="px-3 py-1.5 text-start font-medium">{translate('history.time')}</th>
                <th className="px-3 py-1.5 text-start font-medium">{translate('history.status')}</th>
                <th className="px-3 py-1.5 text-end font-medium">{translate('history.duration')}</th>
                <th className="px-3 py-1.5 text-start font-medium">{translate('history.modelKey')}</th>
                <th className="px-3 py-1.5 text-end font-medium">
                  <span className="sr-only">{translate('history.detailTitle')}</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {records.map((record) => (
                <tr key={record.id} className="group/row border-b border-[var(--border-faint,var(--border))]">
                  <td className="whitespace-nowrap px-3 py-1.5 tnum">{formatTime(record.started_at)}</td>
                  <td className="px-3 py-1.5">
                    <Badge
                      tone={
                        record.status === 'stopped'
                          ? 'neutral'
                          : record.status === 'failed'
                            ? 'danger'
                            : record.status === 'running'
                              ? 'success'
                              : 'warning'
                      }
                      dot
                    >
                      {translate(`badge.${record.status}`)}
                    </Badge>
                  </td>
                  <td className="px-3 py-1.5 text-end tnum">{formatDuration(record.duration_seconds)}</td>
                  <td className="max-w-[22rem] truncate px-3 py-1.5 font-mono" title={record.model_path ?? ''}>
                    {record.model_path ? record.model_path.split(/[\\/]/).pop() : '—'}
                  </td>
                  {/*
                    Three routes had no caller: detail, relaunch and a single-row
                    delete. They are what makes History a record instead of a
                    read-only log — "that launch worked, run it again" is the whole
                    reason anyone opens this tab.
                  */}
                  <td className="whitespace-nowrap px-3 py-1.5 text-end">
                    <div className="flex items-center justify-end gap-0.5 opacity-0 transition-opacity group-hover/row:opacity-100 group-focus-within/row:opacity-100">
                      <button
                        type="button"
                        onClick={() => setDetailId(record.id)}
                        aria-label={translate('history.detailTitle')}
                        title={translate('history.detailTitle')}
                        className="grid size-6 place-items-center rounded-[var(--radius-sm)] text-[var(--text-tertiary)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
                      >
                        <Info size={12} aria-hidden="true" />
                      </button>
                      <button
                        type="button"
                        data-testid={`history-relaunch-${record.id}`}
                        onClick={async () => {
                          try {
                            await historyApi.relaunch(record.id);
                            toast.success(translate('history.relaunched'));
                          } catch (error) {
                            toast.error(
                              localizeBackendError(error instanceof Error ? error.message : error),
                            );
                          }
                        }}
                        aria-label={translate('history.relaunch')}
                        title={translate('history.relaunch')}
                        className="grid size-6 place-items-center rounded-[var(--radius-sm)] text-[var(--text-tertiary)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
                      >
                        <RotateCcw size={12} aria-hidden="true" />
                      </button>
                      <button
                        type="button"
                        onClick={async () => {
                          if (!window.confirm(translate('history.deleteConfirm'))) return;
                          try {
                            await historyApi.remove(record.id);
                            void history.refetch();
                          } catch (error) {
                            toast.error(
                              localizeBackendError(error instanceof Error ? error.message : error),
                            );
                          }
                        }}
                        aria-label={translate('common.delete')}
                        className="grid size-6 place-items-center rounded-[var(--radius-sm)] text-[var(--text-tertiary)] hover:bg-[var(--danger-subtle)] hover:text-[var(--danger)]"
                      >
                        <Trash2 size={12} aria-hidden="true" />
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {detailId ? <HistoryDetail id={detailId} onClose={() => setDetailId(null)} /> : null}
    </div>
  );
}

/**
 * One history record in full, including the launch command.
 *
 * `historyApi.detail` returns the stored argv, which is the only way to answer
 * "what was actually run that day" — the list deliberately carries only a summary.
 */
function HistoryDetail({ id, onClose }: { id: number; onClose: () => void }) {
  const detail = useQuery({
    queryKey: ['history', 'detail', id],
    queryFn: () => historyApi.detail(id),
  });

  return (
    <div
      className="fixed inset-0 z-[var(--z-modal)] flex items-center justify-center bg-[var(--overlay-scrim)]"
      role="dialog"
      aria-modal="true"
      aria-label={translate('history.detailTitle')}
      onKeyDown={(event) => {
        if (event.key === 'Escape') onClose();
      }}
    >
      <div className="flex max-h-[min(34rem,calc(100vh-4rem))] w-[min(46rem,calc(100vw-2rem))] flex-col rounded-[var(--radius-xl)] border border-[var(--border)] bg-[var(--surface)] shadow-[var(--shadow-pop)]">
        <header className="flex items-center gap-2 border-b border-[var(--border)] px-4 py-3">
          <h2 className="flex-1 text-[length:var(--text-md)] font-semibold">
            {translate('history.detailTitle')}
          </h2>
          <Button variant="ghost" size="sm" onClick={onClose} aria-label={translate('common.close')}>
            ×
          </Button>
        </header>
        <div className="min-h-0 flex-1 overflow-y-auto px-4 py-3">
          {detail.isPending ? (
            <LoadingState />
          ) : detail.data ? (
            <div className="flex flex-col gap-3">
              <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-[length:var(--text-xs)]">
                <dt className="text-[var(--text-tertiary)]">{translate('history.time')}</dt>
                <dd className="tnum">{formatTime(detail.data.started_at)}</dd>
                <dt className="text-[var(--text-tertiary)]">{translate('history.duration')}</dt>
                <dd className="tnum">{formatDuration(detail.data.duration_seconds)}</dd>
                <dt className="text-[var(--text-tertiary)]">{translate('history.status')}</dt>
                <dd>{translate(`badge.${detail.data.status}`)}</dd>
                <dt className="text-[var(--text-tertiary)]">{translate('history.modelKey')}</dt>
                <dd className="break-anywhere font-mono">{detail.data.model_path ?? '—'}</dd>
              </dl>
              {detail.data.command_text ? (
                <div>
                  <p className="mb-1 text-[length('var(--text-xs)')] text-[var(--text-tertiary)]">
                    {translate('history.launchCommand')}
                  </p>
                  <pre className="overflow-x-auto rounded-[var(--radius-sm)] bg-[var(--code-bg)] p-2 font-mono text-[length:var(--text-2xs)] text-[var(--code-gutter)]">
                    {detail.data.command_text}
                  </pre>
                </div>
              ) : null}
            </div>
          ) : (
            <p className="text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
              {translate('history.detailFailed')}
            </p>
          )}
        </div>
      </div>
    </div>
  );
}

export default ObservabilityPage;
