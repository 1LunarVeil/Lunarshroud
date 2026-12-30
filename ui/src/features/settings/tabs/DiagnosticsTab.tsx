import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { toast } from 'sonner';
import { backupsApi, systemApi } from '@/lib/api';
import { downloadFile, openPath } from '@/lib/api/client';
import { translate, localizeBackendError } from '@/lib/i18n';
import { cn, formatBytes } from '@/lib/utils';
import type { CacheClearResult, LogCleanupResult } from '@/lib/api/types';
import { Button } from '@/components/ui/Button';
import { Switch } from '@/components/ui/Input';
import { LoadingState, SectionHeader } from '@/components/ui/Feedback';
import { DeveloperPanel } from '@/features/settings/DeveloperPanel';
import { SaveRow, useConfigForm } from '@/features/settings/useConfigForm';

/**
 * Developer facts: paths, Python version, and per-database writability.
 *
 * Every row here is read-only on purpose — this page answers "where is it" and
 * "can it be written", not "change it". Changing the data location has its own
 * flow in the Data tab, because it needs a copy, a pointer file and a restart,
 * and mixing that into a read-only panel is how users end up clicking something
 * they did not expect.
 */
export function DiagnosticsTab() {
  const paths = useQuery({ queryKey: ['system', 'paths'], queryFn: systemApi.paths });
  const storage = useQuery({ queryKey: ['system', 'storage'], queryFn: systemApi.storage });
  const backups = useQuery({ queryKey: ['backups'], queryFn: backupsApi.list });
  // The developer switch is a normal config value, so it saves through the same form
  // every other tab uses (draft seeding, dirty tracking, error localisation).
  const { draft, patch, save, saving, dirty } = useConfigForm('diagnostics');
  /*
    The **saved** value, not the draft, decides whether the panel renders.

    The draft is seeded when the sheet opens. A `developer_mode` written from anywhere
    else — the API, an earlier session, a config-file edit — would then not show up
    until the sheet was reopened, and the switch would read "off" on a mode that is on.
    Reading the query keeps the panel and the backend agreeing; the switch still edits
    the draft, so unsaved toggles are visible before they are applied.
  */
  const savedConfig = useQuery({ queryKey: ['system', 'config'], queryFn: systemApi.getConfig });
  const developerModeSaved = Boolean(savedConfig.data?.developer_mode);
  const [downloading, setDownloading] = useState(false);
  const [cleanupBusy, setCleanupBusy] = useState(false);
  const [cleanupResult, setCleanupResult] = useState<LogCleanupResult | null>(null);
  const [cacheBusy, setCacheBusy] = useState(false);
  const [cacheResult, setCacheResult] = useState<CacheClearResult | null>(null);

  /*
    A bug report needs the files on disk, and the only copy of that action lived
    in the Logs page — a destination nobody opens while looking at diagnostics.
    Both actions are read-only (open a folder / download a zip), so duplicating
    them here creates no second write path.
  */
  const openLogs = async () => {
    if (!paths.data?.logs_dir) return;
    const result = await openPath(paths.data.logs_dir);
    if (!result.ok) toast.error(result.error || translate('logs.openFailed'));
  };

  const downloadBundle = async () => {
    setDownloading(true);
    try {
      const result = await downloadFile(
        systemApi.logsBundlePath(),
        `lunarshroud-logs-${Date.now()}.zip`,
      );
      // A cancelled Save dialog is not a download; stay quiet, like every other
      // native picker.
      if (result.saved) toast.success(translate('logs.downloaded'));
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setDownloading(false);
    }
  };

  /*
    Manual log retention. One call is enough to report both halves: the backend
    returns `matched_*` (what the threshold selected = "would remove") and
    `removed_*` (what was actually unlinked) from the same pass. A separate
    dry-run round trip would duplicate the scan and could disagree with itself if
    a file aged past the threshold between the two calls.
  */
  const cleanupLogs = async () => {
    setCleanupBusy(true);
    try {
      setCleanupResult(await systemApi.logsCleanup(false));
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setCleanupBusy(false);
    }
  };

  const clearCaches = async () => {
    setCacheBusy(true);
    try {
      const result = await systemApi.cacheClear();
      setCacheResult(result);
      toast.success(translate('settings.cacheClearedToast'));
    } catch (error) {
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setCacheBusy(false);
    }
  };

  return (
    <div className="flex flex-col gap-5">
      <SectionHeader title={translate('settings.catDeveloper')} />
      <div className="flex flex-wrap gap-2">
        <Button
          variant="secondary"
          size="sm"
          data-testid="diagnostics-open-logs"
          disabled={!paths.data?.logs_dir}
          onClick={() => void openLogs()}
        >
          {translate('logs.openFolder')}
        </Button>
        <Button
          variant="secondary"
          size="sm"
          data-testid="diagnostics-download-logs"
          loading={downloading}
          onClick={() => void downloadBundle()}
        >
          {translate('logs.downloadBundle')}
        </Button>
      </div>
      {paths.isPending ? <LoadingState label={translate('settings.loading')} /> : null}
      {paths.data ? (
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-[length:var(--text-xs)]">
          {[
            ['settings.devVersion', `${paths.data.app_version}${paths.data.frozen ? ' · packaged' : ' · source'}`],
            ['settings.devPlatform', paths.data.platform],
            ['settings.devPython', paths.data.python_version],
            ['settings.devDataDir', paths.data.data_dir],
            ['settings.devLogsDir', paths.data.logs_dir],
            ['settings.devBackendConfig', paths.data.config_file],
            ['settings.devLauncherPort', String(paths.data.listening_port ?? paths.data.configured_port ?? '')],
          ].map(([labelKey, value]) => (
            <div key={String(labelKey)} className="contents">
              <dt className="text-[var(--text-tertiary)]">{translate(String(labelKey))}</dt>
              <dd className="break-anywhere font-mono text-[var(--text)]">{String(value ?? '')}</dd>
            </div>
          ))}
        </dl>
      ) : null}

      {storage.data ? (
        <div className="rounded-[var(--radius-md)] border border-[var(--border)] p-3">
          <p className="mb-2 text-[length:var(--text-xs)] font-medium text-[var(--text-secondary)]">
            {translate('settings.catStorage')}
          </p>
          <ul className="flex flex-col gap-1.5">
            {Object.entries(storage.data.databases).map(([label, database]) => (
              <li key={database.path} className="flex items-start justify-between gap-3 text-[length:var(--text-xs)]">
                <div className="min-w-0">
                  <p className="font-mono text-[var(--text-secondary)]">{label}</p>
                  <p className="break-anywhere font-mono text-[var(--text-quaternary)]">
                    {database.path}
                  </p>
                  {database.reason ? (
                    <p className="text-[var(--danger)]">{database.reason}</p>
                  ) : null}
                </div>
                <span
                  className={cn(
                    'shrink-0 rounded-[var(--radius-pill)] px-1.5 py-[1px]',
                    database.writable
                      ? 'bg-[var(--success-subtle)] text-[var(--success)]'
                      : 'bg-[var(--danger-subtle)] text-[var(--danger)]',
                  )}
                >
                  {database.writable
                    ? translate('settings.storageWritable')
                    : translate('settings.storageReadOnly')}
                </span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {/*
        Housekeeping. Both buttons are explicitly scoped in the backend: the log
        cleanup only unlinks `<data>/logs/instances/*.log[.1]` older than the
        retained threshold, and the cache clear only drops regenerable probe/GPU
        caches plus orphan `.*.tmp` files. Neither can reach a database,
        conversation, knowledge base, model or `config.json`.
      */}
      <div className="rounded-[var(--radius-md)] border border-[var(--border)] p-3">
        <p className="mb-2 text-[length:var(--text-xs)] font-medium text-[var(--text-secondary)]">
          {translate('settings.maintenance')}
        </p>
        <div className="flex flex-wrap gap-2">
          <Button
            variant="secondary"
            size="sm"
            data-testid="diagnostics-cleanup-logs"
            loading={cleanupBusy}
            onClick={() => void cleanupLogs()}
          >
            {translate('settings.logCleanup')}
          </Button>
          <Button
            variant="secondary"
            size="sm"
            data-testid="diagnostics-clear-cache"
            loading={cacheBusy}
            onClick={() => void clearCaches()}
          >
            {translate('settings.cacheClear')}
          </Button>
        </div>
        {cleanupResult ? (
          <p
            role="status"
            data-testid="log-cleanup-result"
            className="mt-2 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]"
          >
            {cleanupResult.retention_disabled
              ? translate('settings.logCleanupDisabled')
              : cleanupResult.directory_missing
                ? translate('settings.logCleanupMissing')
                : translate('settings.logCleanupResult', {
                    matched: cleanupResult.matched_files,
                    matchedBytes: formatBytes(cleanupResult.matched_bytes),
                    removed: cleanupResult.removed_files,
                    removedBytes: formatBytes(cleanupResult.removed_bytes),
                  })}
          </p>
        ) : null}
        {cacheResult ? (
          <p
            role="status"
            data-testid="cache-clear-result"
            className="mt-2 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]"
          >
            {cacheResult.cleared.length
              ? translate('settings.cacheClearResult', {
                  names: cacheResult.cleared.map((entry) => entry.name).join(', '),
                  files: cacheResult.freed_files,
                  bytes: formatBytes(cacheResult.freed_bytes),
                })
              : translate('settings.cacheClearEmpty')}
          </p>
        ) : null}
      </div>

      <p className="text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
        {translate('settings.devBackups', { count: backups.data?.backups.length ?? 0 })}
      </p>

      {/*
        **Developer mode is a setting, not a hidden page.** The switch is here; what it
        reveals (`DeveloperPanel`) is gated on the backend too, so a page left open
        cannot keep calling those routes after it is turned off. Saving goes through the
        normal config form so the value lives in `config.json` with every other setting.
      */}
      <div className="border-t border-[var(--border)] pt-4">
        <SectionHeader title={translate('developer.modeTitle')} />
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="min-w-0 flex-1">
            <Switch
              checked={Boolean(draft?.developer_mode)}
              onCheckedChange={(value) => patch({ developer_mode: value })}
              label={translate('developer.modeSwitch')}
              description={translate('developer.modeHelp')}
              testId="developer-mode-switch"
            />
          </div>
          <SaveRow onSave={() => void save()} saving={saving} dirty={dirty} />
        </div>
      </div>

      {developerModeSaved ? <DeveloperPanel /> : null}
    </div>
  );
}
