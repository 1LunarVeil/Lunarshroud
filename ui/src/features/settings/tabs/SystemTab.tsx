import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { Cpu, HardDrive, MemoryStick, Pencil, Plus, Trash2, Zap } from 'lucide-react';
import { runtimesApi, systemApi } from '@/lib/api';
import { pickPath, openPath } from '@/lib/api/client';
import type { StorageReport } from '@/lib/api/types';
import { translate, localizeBackendError } from '@/lib/i18n';
import { cn, formatBytes } from '@/lib/utils';
import { Badge, EmptyState, LoadingState, SectionHeader } from '@/components/ui/Feedback';
import { Button } from '@/components/ui/Button';
import { Field, Input, PathInput, Switch } from '@/components/ui/Input';
import { PackagePanel } from '@/features/settings/PackagePanel';

/*
  Web-search provider catalogue.
  This constant stays in this file on purpose: `backend/tests/test_web_search.py`
  reconciles **this exact constant** against the backend's closed provider set, in
  both directions. The form that renders it moved to `WebSearchTab.tsx` because
  search is a chat capability, not a hardware fact — but keeping the list here is
  what preserves the reconciliation gate.
*/
export const SEARCH_PROVIDERS = [
  { id: 'bing', labelKey: 'settings.webSearchProviderBing', needsEndpoint: false, needsKey: false },
  { id: 'wikipedia', labelKey: 'settings.webSearchProviderWikipedia', needsEndpoint: false, needsKey: false },
  { id: 'duckduckgo', labelKey: 'settings.webSearchProviderDdg', needsEndpoint: false, needsKey: false },
  { id: 'searxng', labelKey: 'settings.webSearchProviderSearxng', needsEndpoint: true, needsKey: false },
  { id: 'tavily', labelKey: 'settings.webSearchProviderTavily', needsEndpoint: false, needsKey: true },
  { id: 'custom', labelKey: 'settings.webSearchProviderCustom', needsEndpoint: true, needsKey: false },
] as const;

/**
 * System & engines.
 *
 * Three questions live here, and they are the ones a user actually asks:
 *
 * 1. "What is my machine doing right now?" — CPU / RAM / VRAM / disk pressure.
 * 2. "Where does my data live and how big is it?" — the data directory and its
 *    volume. This is the answer to "a knowledge base will eat my C: drive".
 * 3. "Which inference engines does this app know about?" — llama-server builds
 *    it can launch, plus external OpenAI-compatible servers the user already
 *    runs (registry + reachability only; the launcher never installs one).
 */
export function SystemTab() {
  const [live, setLive] = useState(true);

  const overview = useQuery({
    queryKey: ['system', 'overview'],
    queryFn: systemApi.overview,
    refetchInterval: live ? 3000 : false,
  });
  const storage = useQuery({ queryKey: ['system', 'storage'], queryFn: systemApi.storage });
  const paths = useQuery({ queryKey: ['system', 'paths'], queryFn: systemApi.paths });

  return (
    <div className="flex flex-col gap-6">
      <SectionHeader
        title={translate('settings.catSystem')}
        description={translate('settings.systemSubtitle')}
        action={
          <label className="flex items-center gap-2 text-[length:var(--text-xs)] text-[var(--text-secondary)]">
            {translate('settings.systemLive')}
            <Switch checked={live} onCheckedChange={setLive} label={translate('settings.systemLive')} />
          </label>
        }
      />

      <div className="grid gap-2 sm:grid-cols-2">
        <MetricCard
          icon={<Cpu size={14} aria-hidden="true" />}
          label={translate('sidebar.chipCpu')}
          value={overview.data ? `${Math.round(overview.data.cpu_percent)}%` : '—'}
        />
        <MetricCard
          icon={<MemoryStick size={14} aria-hidden="true" />}
          label={translate('sidebar.chipRam')}
          value={
            overview.data
              ? `${overview.data.memory_used_gb.toFixed(1)} / ${overview.data.memory_total_gb.toFixed(1)} GiB`
              : '—'
          }
        />
        <MetricCard
          icon={<HardDrive size={14} aria-hidden="true" />}
          label={translate('sidebar.chipVram')}
          value={
            overview.data?.gpus?.[0]
              ? `${Math.round(overview.data.gpus[0].memory_used_mb / 1024)} / ${Math.round(overview.data.gpus[0].memory_total_mb / 1024)} GiB`
              : translate('sidebar.chipNoGpu')
          }
        />
        <MetricCard
          icon={<HardDrive size={14} aria-hidden="true" />}
          label={translate('settings.systemDisk')}
          value={diskLabel(storage.data)}
        />
      </div>

      <DataDirBlock storage={storage.data} paths={paths.data} />

      <RuntimeBlock />

      {/* A package is the unit users actually download; the runtime list beside it
          is one exe per row. Same page because binding a package creates a runtime. */}
      <PackagePanel />

    </div>
  );
}

function diskLabel(storage: StorageReport | undefined): string {
  const usage = storage?.usage;
  if (!usage) return '—';
  if (usage.volume_free_bytes === null) return formatBytes(usage.data_dir_bytes);
  return translate('settings.systemDiskValue', {
    used: formatBytes(usage.data_dir_bytes),
    free: formatBytes(usage.volume_free_bytes),
  });
}

function MetricCard({
  icon,
  label,
  value,
}: {
  icon: React.ReactNode;
  label: string;
  value: string;
}) {
  return (
    <div className="rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--surface)] px-3 py-2">
      <p className="flex items-center gap-1.5 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
        {icon}
        {label}
      </p>
      <p className="mt-0.5 text-[length:var(--text-sm)] font-medium tnum">{value}</p>
    </div>
  );
}

function DataDirBlock({
  storage,
  paths,
}: {
  storage: StorageReport | undefined;
  paths: { data_dir: string; logs_dir: string } | undefined;
}) {
  const [note, setNote] = useState<string | null>(null);
  const usage = storage?.usage;

  const open = async (target: string | undefined) => {
    if (!target) return;
    const result = await openPath(target);
    if (!result.ok) setNote(result.error ?? translate('settings.openFailed'));
  };

  return (
    <section className="flex flex-col gap-3 border-t border-[var(--border)] pt-5">
      <SectionHeader title={translate('settings.systemDataDir')} />
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-[length:var(--text-xs)]">
        <dt className="text-[var(--text-tertiary)]">{translate('settings.devDataDir')}</dt>
        <dd className="break-anywhere font-mono">{storage?.data_dir ?? paths?.data_dir ?? '—'}</dd>
        <dt className="text-[var(--text-tertiary)]">{translate('settings.devLogsDir')}</dt>
        <dd className="break-anywhere font-mono">{paths?.logs_dir ?? '—'}</dd>
        <dt className="text-[var(--text-tertiary)]">{translate('settings.systemDataSize')}</dt>
        <dd className="tnum">
          {usage
            ? `${formatBytes(usage.data_dir_bytes)} · ${translate('settings.systemFileCount', { count: usage.data_dir_files })}`
            : '—'}
          {usage?.truncated ? ` (${translate('settings.systemSizeTruncated')})` : ''}
        </dd>
      </dl>
      <div className="flex flex-wrap gap-2">
        <Button
          variant="secondary"
          size="sm"
          onClick={() => void open(storage?.data_dir ?? paths?.data_dir)}
        >
          {translate('settings.systemOpenDataDir')}
        </Button>
        <Button variant="ghost" size="sm" onClick={() => void open(paths?.logs_dir)}>
          {translate('settings.systemOpenLogsDir')}
        </Button>
      </div>
      {note ? (
        <p role="status" className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
          {note}
        </p>
      ) : null}
      {storage && storage.writable === false ? (
        <p role="alert" className="text-[length:var(--text-xs)] text-[var(--danger)]">
          {translate('settings.storageWarning', { reasons: storage.reasons.join('; ') || '—' })}
        </p>
      ) : null}
    </section>
  );
}

function RuntimeBlock() {
  const client = useQueryClient();
  const runtimes = useQuery({ queryKey: ['runtimes'], queryFn: runtimesApi.list });
  const preferences = useQuery({ queryKey: ['runtimes', 'preferences'], queryFn: runtimesApi.preferences });
  const [path, setPath] = useState('');
  /*
    Which runtime is being renamed, and the text being typed.
    This replaced a `window.prompt`, which WebView2 does not implement: the call
    returns `null` immediately, so "rename" in the packaged build was a no-op that
    looked like the user had cancelled. `ChatSidebarList` had already recorded the
    same lesson and used an inline row; this is the same pattern.
  */
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState('');

  /** The registry names the default under the `gguf` preference key. */
  const defaultRuntimeId = preferences.data?.defaults?.gguf ?? null;

  const setDefaultRuntime = useMutation({
    mutationFn: (id: string) => runtimesApi.setPreferences({ gguf: id }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ['runtimes'] });
      toast.success(translate('settings.systemDefaultSet'));
    },
    onError: (error) =>
      toast.error(localizeBackendError(error instanceof Error ? error.message : error)),
  });

  const renameRuntime = useMutation({
    mutationFn: ({ id, name }: { id: string; name: string }) => runtimesApi.rename(id, name),
    onSuccess: () => void client.invalidateQueries({ queryKey: ['runtimes'] }),
    onError: (error) =>
      toast.error(localizeBackendError(error instanceof Error ? error.message : error)),
  });

  const register = useMutation({
    mutationFn: (value: string) => runtimesApi.register({ path: value }),
    onSuccess: () => {
      setPath('');
      void client.invalidateQueries({ queryKey: ['runtimes'] });
      toast.success(translate('settings.systemRuntimeAdded'));
    },
    onError: (error) =>
      toast.error(localizeBackendError(error instanceof Error ? error.message : error)),
  });

  const probe = useMutation({
    mutationFn: (id: string) => runtimesApi.probe(id),
    onSuccess: () => void client.invalidateQueries({ queryKey: ['runtimes'] }),
    onError: (error) =>
      toast.error(localizeBackendError(error instanceof Error ? error.message : error)),
  });

  const remove = useMutation({
    mutationFn: (id: string) => runtimesApi.remove(id),
    onSuccess: () => void client.invalidateQueries({ queryKey: ['runtimes'] }),
    onError: (error) =>
      toast.error(localizeBackendError(error instanceof Error ? error.message : error)),
  });

  const list = runtimes.data?.runtimes ?? [];

  return (
    <section className="flex flex-col gap-3 border-t border-[var(--border)] pt-5">
      <SectionHeader
        title={translate('settings.systemRuntimes')}
        description={translate('settings.systemRuntimesHelp')}
      />
      {runtimes.isPending ? <LoadingState /> : null}
      {!runtimes.isPending && list.length === 0 ? (
        <EmptyState compact title={translate('settings.systemRuntimesEmpty')} />
      ) : null}
      <ul className="flex flex-col gap-1.5">
        {list.map((runtime) => {
          const isDefaultRuntime = defaultRuntimeId === runtime.id;
          return (
          <li
            key={runtime.id}
            className="flex flex-wrap items-center gap-2 rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--surface)] px-3 py-2"
          >
            <div className="min-w-0 flex-1">
              {renamingId === runtime.id ? (
                /* Inline rename: Enter saves, Escape cancels, both explicit. */
                <form
                  className="flex gap-1.5"
                  onSubmit={(event) => {
                    event.preventDefault();
                    const name = renameDraft.trim();
                    if (name && name !== runtime.display_name) {
                      renameRuntime.mutate({ id: runtime.id, name });
                    }
                    setRenamingId(null);
                  }}
                >
                  <Input
                    autoFocus
                    value={renameDraft}
                    onChange={(event) => setRenameDraft(event.target.value)}
                    onKeyDown={(event) => {
                      if (event.key === 'Escape') setRenamingId(null);
                    }}
                    aria-label={translate('settings.systemRenameRuntime')}
                    inputSize="sm"
                    data-testid={`runtime-rename-${runtime.id}`}
                  />
                  <Button variant="primary" size="sm" type="submit">
                    {translate('common.save')}
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    type="button"
                    onClick={() => setRenamingId(null)}
                  >
                    {translate('common.cancel')}
                  </Button>
                </form>
              ) : (
                <p className="truncate text-[length:var(--text-xs)] font-medium">
                  {runtime.display_name || runtime.id}
                </p>
              )}
              <p className="break-anywhere font-mono text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                {runtime.executable_path}
              </p>
              {runtime.version ? (
                <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                  {runtime.version}
                  {runtime.build_text ? ` · ${runtime.build_text}` : ''}
                </p>
              ) : null}
              {/*
                Backend and device facts the registry already probes. The 1.0
                runtimes page showed all of these; 2.0 kept the type
                (`RuntimeProfile.backend.family`, `.devices`, `.probe.option_count`,
                `.domains`) and rendered none of it, so "which build am I actually
                running and which devices does it see" was unanswerable without
                reading `runtimes.json`.

                Only rendered when the probe produced them: an unprobed profile has
                no device list, and an empty table would read as "no devices" rather
                than "not asked yet".
              */}
              {runtime.probe?.probed ? (
                <p
                  className="mt-0.5 flex flex-wrap gap-x-2 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]"
                  data-testid={`runtime-facts-${runtime.id}`}
                >
                  {runtime.backend?.family ? (
                    <span>{translate('runtimes.backend')}: {String(runtime.backend.family)}</span>
                  ) : null}
                  {runtime.probe.option_count ? (
                    <span>{translate('runtimes.options')}: {runtime.probe.option_count}</span>
                  ) : null}
                  {runtime.domains?.length ? (
                    <span>{translate('runtimes.domains')}: {runtime.domains.join(', ')}</span>
                  ) : null}
                </p>
              ) : null}
              {runtime.devices?.length ? (
                <div className="mt-1" data-testid={`runtime-devices-${runtime.id}`}>
                  <p className="text-[length:var(--text-2xs)] font-medium text-[var(--text-secondary)]">
                    {translate('runtimes.devices')}
                  </p>
                  <ul className="flex flex-col gap-0.5">
                    {runtime.devices.map((device, index) => (
                      <li
                        key={`${device.name}-${index}`}
                        className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]"
                      >
                        {/* `selected` is the build's own marker, so it is shown as
                            a glyph rather than a new i18n key the dictionaries do
                            not have. */}
                        <span className="font-mono">
                          {device.selected ? '● ' : ''}
                          {device.name}
                        </span>
                        {device.description ? ` — ${device.description}` : ''}
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}
            </div>
            <Badge tone={runtime.probe?.probed ? 'success' : 'neutral'} dot>
              {runtime.probe?.probed
                ? translate('settings.systemProbed')
                : translate('settings.systemUnprobed')}
            </Badge>
            {/*
              "Use this one by default" had no UI: `runtimesApi.preferences` and
              `setPreferences` existed, so the preference file was written by
              nothing and the *first registered* runtime always won. That is a
              silent behaviour a user cannot see or change.
            */}
            <Button
              variant={isDefaultRuntime ? 'secondary' : 'ghost'}
              size="sm"
              aria-pressed={isDefaultRuntime}
              onClick={() => setDefaultRuntime.mutate(runtime.id)}
              loading={setDefaultRuntime.isPending}
            >
              {isDefaultRuntime
                ? translate('settings.systemDefaultRuntime')
                : translate('settings.systemMakeDefault')}
            </Button>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => setRenamingId(runtime.id)}
              aria-label={translate('settings.systemRenameRuntime')}
            >
              <Pencil size={12} aria-hidden="true" />
            </Button>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => probe.mutate(runtime.id)}
              loading={probe.isPending}
            >
              <Zap size={13} aria-hidden="true" />
              {translate('settings.systemProbe')}
            </Button>
            <Button variant="dangerGhost" size="sm" onClick={() => remove.mutate(runtime.id)}>
              <Trash2 size={13} aria-hidden="true" />
            </Button>
          </li>
          );
        })}
      </ul>
      <Field label={translate('settings.systemAddRuntime')} htmlFor="settings-runtime-path">
        <div className="flex gap-2">
          <PathInput
            id="settings-runtime-path"
            kind="file"
            value={path}
            onValueChange={setPath}
            filters={[{ name: 'Executable', extensions: ['exe'] }]}
          />
          <Button
            variant="primary"
            size="sm"
            disabled={!path.trim()}
            loading={register.isPending}
            onClick={() => register.mutate(path.trim())}
          >
            <Plus size={13} aria-hidden="true" />
            {translate('settings.systemRegister')}
          </Button>
        </div>
      </Field>
    </section>
  );
}


export { cn, pickPath };
