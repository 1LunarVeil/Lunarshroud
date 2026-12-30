import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { Info } from 'lucide-react';
import { backupsApi, chatsApi, systemApi } from '@/lib/api';
import { pickPath, saveTextAsFile } from '@/lib/api/client';
import { translate, localizeBackendError } from '@/lib/i18n';
import { formatBytes, formatTime } from '@/lib/utils';
import { Badge, EmptyState, LoadingState, SectionHeader } from '@/components/ui/Feedback';
import { Button } from '@/components/ui/Button';
import { Field, Input } from '@/components/ui/Input';

/**
 * Data: where the databases live, backups, and (later) migration.
 *
 * Backups were fully implemented on the backend (`backupsApi` had every call)
 * with **no caller anywhere** — a feature that exists, is tested, and cannot be
 * reached. This tab is that missing entrance.
 */
export function DataTab() {
  const client = useQueryClient();
  const storage = useQuery({ queryKey: ['system', 'storage'], queryFn: systemApi.storage });
  const backups = useQuery({ queryKey: ['backups'], queryFn: backupsApi.list });
  const [includeLogs, setIncludeLogs] = useState(false);
  const [transferNote, setTransferNote] = useState<string | null>(null);

  /*
    Whole-library transfer. Export goes through the in-app Save As dialog (or
    the browser download fallback in source-run mode), and import is idempotent on the
    backend: it fingerprints content and skips anything already present, so
    importing the same file twice reports `created: 0` instead of duplicating
    every conversation. That is why there is no "merge or replace?" prompt — the
    only possible outcome is "add what is missing".
  */
  const exportAll = useMutation({
    mutationFn: () => chatsApi.exportAll(),
    onSuccess: async (bundle) => {
      try {
        const result = await saveTextAsFile(
          `lunarshroud-chats-${Date.now()}.json`,
          JSON.stringify(bundle, null, 2),
          { filters: [{ name: 'JSON', extensions: ['json'] }], mimeType: 'application/json' },
        );
        // Cancelling the Save dialog leaves the note untouched, not "exported".
        if (!result.saved) return;
        setTransferNote(translate('settings.chatExportDone', { count: bundle.conversation_count }));
      } catch (error) {
        toast.error(localizeBackendError(error instanceof Error ? error.message : error));
      }
    },
    onError: (error) =>
      toast.error(localizeBackendError(error instanceof Error ? error.message : error)),
  });

  const importAll = useMutation({
    mutationFn: (payload: unknown) => chatsApi.importAll(payload),
    onSuccess: (result) => {
      void client.invalidateQueries({ queryKey: ['chats'] });
      setTransferNote(
        translate('settings.chatImportAllResult', {
          created: result.created,
          skipped: result.skipped,
          invalid: result.invalid,
        }),
      );
      toast.success(translate('settings.chatImportDone'));
    },
    onError: (error) =>
      toast.error(localizeBackendError(error instanceof Error ? error.message : error)),
  });

  const importAllFile = async (file: File | undefined) => {
    if (!file) return;
    try {
      const parsed: unknown = JSON.parse(await file.text());
      importAll.mutate(parsed);
    } catch {
      toast.error(translate('settings.chatImportBadFile'));
    }
  };

  const create = useMutation({
    mutationFn: () => backupsApi.create(includeLogs),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ['backups'] });
      toast.success(translate('settings.dataBackupCreated'));
    },
    onError: (error) =>
      toast.error(localizeBackendError(error instanceof Error ? error.message : error)),
  });

  const restore = useMutation({
    mutationFn: (name: string) => backupsApi.restore(name),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ['backups'] });
      toast.success(translate('settings.dataRestoreQueued'));
    },
    onError: (error) =>
      toast.error(localizeBackendError(error instanceof Error ? error.message : error)),
  });

  const remove = useMutation({
    mutationFn: (name: string) => backupsApi.remove(name),
    onSuccess: () => void client.invalidateQueries({ queryKey: ['backups'] }),
    onError: (error) =>
      toast.error(localizeBackendError(error instanceof Error ? error.message : error)),
  });

  const inspect = useMutation({
    mutationFn: (name: string) => backupsApi.inspect(name),
    onError: (error) =>
      toast.error(localizeBackendError(error instanceof Error ? error.message : error)),
  });

  const cancelPending = useMutation({
    mutationFn: () => backupsApi.cancelPending(),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ['backups'] });
      toast.success(translate('settings.dataRestoreCancelled'));
    },
    onError: (error) =>
      toast.error(localizeBackendError(error instanceof Error ? error.message : error)),
  });

  const usage = storage.data?.usage;

  return (
    <div className="flex flex-col gap-6">
      <SectionHeader
        title={translate('settings.catData')}
        description={translate('settings.dataSubtitle')}
      />

      <section className="flex flex-col gap-3">
        <SectionHeader title={translate('settings.systemDataDir')} />
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-[length:var(--text-xs)]">
          <dt className="text-[var(--text-tertiary)]">{translate('settings.devDataDir')}</dt>
          <dd className="break-anywhere font-mono">{storage.data?.data_dir ?? '—'}</dd>
          <dt className="text-[var(--text-tertiary)]">{translate('settings.systemDataSize')}</dt>
          <dd className="tnum">
            {usage
              ? `${formatBytes(usage.data_dir_bytes)} · ${translate('settings.systemFileCount', { count: usage.data_dir_files })}`
              : '—'}
          </dd>
          {Object.entries(usage?.database_bytes ?? {}).map(([label, bytes]) => (
            <div key={label} className="contents">
              <dt className="font-mono text-[var(--text-tertiary)]">{label}.db</dt>
              <dd className="tnum">{formatBytes(bytes)}</dd>
            </div>
          ))}
        </dl>
        <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
          {translate('settings.dataDirHelp')}
        </p>
      </section>

      <section className="flex flex-col gap-3 border-t border-[var(--border)] pt-5">
        <SectionHeader title={translate('settings.catBackup')} />
        <div className="flex flex-wrap items-center gap-2">
          <label className="flex items-center gap-2 text-[length:var(--text-xs)] text-[var(--text-secondary)]">
            <input
              type="checkbox"
              checked={includeLogs}
              onChange={(event) => setIncludeLogs(event.target.checked)}
              className="accent-[var(--accent)]"
            />
            {translate('settings.dataIncludeLogs')}
          </label>
          <Button variant="primary" size="sm" loading={create.isPending} onClick={() => create.mutate()}>
            {translate('settings.dataCreateBackup')}
          </Button>
        </div>

        {backups.isPending ? <LoadingState /> : null}
        {!backups.isPending && (backups.data?.backups.length ?? 0) === 0 ? (
          <EmptyState compact title={translate('settings.dataNoBackups')} />
        ) : null}
        <ul className="flex flex-col gap-1.5">
          {(backups.data?.backups ?? []).map((entry) => (
            <li
              key={entry.name}
              className="flex flex-wrap items-center gap-2 rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--surface)] px-3 py-2"
            >
              <div className="min-w-0 flex-1">
                <p className="truncate font-mono text-[length:var(--text-xs)]">{entry.name}</p>
                <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                  {formatTime(entry.created_at)} · {formatBytes(entry.bytes)}
                </p>
              </div>
              {/*
                `valid` is only present on rows that came back through
                `inspect_backup`; a freshly created row has no verdict yet, and
                showing a green badge there would claim a verification that did
                not run.
              */}
              {entry.valid === true ? (
                <Badge tone="success" dot>
                  {translate('settings.dataVerified')}
                </Badge>
              ) : entry.valid === false ? (
                <Badge tone="danger" dot>
                  {translate('settings.dataInvalid')}
                </Badge>
              ) : null}
              <Button
                variant="secondary"
                size="sm"
                loading={inspect.isPending}
                onClick={() => inspect.mutate(entry.name)}
              >
                <Info size={12} aria-hidden="true" />
                {translate('settings.dataInspect')}
              </Button>
              <Button
                variant="secondary"
                size="sm"
                loading={restore.isPending}
                onClick={() => restore.mutate(entry.name)}
              >
                {translate('settings.dataRestore')}
              </Button>
              <Button
                variant="dangerGhost"
                size="sm"
                onClick={() => {
                  /*
                    A backup is the user's only copy of a state they may need back.
                    Deleting one silently is unrecoverable, and the restore button
                    sits right next to it.
                  */
                  if (window.confirm(translate('settings.dataDeleteConfirm', { name: entry.name }))) {
                    remove.mutate(entry.name);
                  }
                }}
              >
                {translate('common.delete')}
              </Button>
            </li>
          ))}
        </ul>
        {/*
          A staged restore used to be one-way from the UI: `backupsApi.cancelPending`
          existed and nothing could reach it, so a user who picked the wrong backup
          had to let the app restart and hope. Cancelling is now a visible action
          whenever a restore is pending.
        */}
        {backups.data?.pending ? (
          <div className="flex flex-wrap items-center gap-2 rounded-[var(--radius-sm)] bg-[var(--warning-subtle)] px-2.5 py-1.5">
            <span className="flex-1 text-[length:var(--text-2xs)] text-[var(--warning)]">
              {translate('settings.dataRestorePending', { name: backups.data.pending.name })}
            </span>
            <Button
              variant="dangerGhost"
              size="sm"
              loading={cancelPending.isPending}
              onClick={() => cancelPending.mutate()}
            >
              {translate('settings.dataCancelRestore')}
            </Button>
          </div>
        ) : null}
        {backups.data?.last_restore?.status === 'failed' ? (
          <div
            role="alert"
            data-testid="data-restore-failed"
            className="flex flex-col gap-2 rounded-[var(--radius-md)] bg-[var(--danger-subtle)] px-3 py-2 text-[length:var(--text-xs)] text-[var(--danger)]"
          >
            <p className="font-medium">{translate('settings.dataRestoreFailedTitle')}</p>
            <p className="break-words">
              {translate('settings.dataRestoreFailedBody', {
                name: backups.data.last_restore.name,
                error: backups.data.last_restore.error ?? '',
              })}
            </p>
            <p>
              {backups.data.last_restore.rolled_back === false
                ? translate('settings.dataRestoreRollbackFailed')
                : translate('settings.dataRestoreRolledBack')}
            </p>
            {backups.data.last_restore.rollback_error ? (
              <p className="break-words">
                {translate('settings.dataRestoreRollbackError', {
                  error: backups.data.last_restore.rollback_error,
                })}
              </p>
            ) : null}
            {backups.data.last_restore.pre_restore_path ||
            backups.data.last_restore.rollback_snapshot ? (
              <div className="flex flex-col gap-0.5">
                <p className="font-medium">{translate('settings.dataRestoreSnapshotHelp')}</p>
                {backups.data.last_restore.pre_restore_path ? (
                  <p className="break-anywhere font-mono text-[length:var(--text-2xs)]">
                    {translate('settings.dataRestoreSnapshotPre', {
                      path: backups.data.last_restore.pre_restore_path,
                    })}
                  </p>
                ) : null}
                {backups.data.last_restore.rollback_snapshot ? (
                  <p className="break-anywhere font-mono text-[length:var(--text-2xs)]">
                    {translate('settings.dataRestoreSnapshotRollback', {
                      path: backups.data.last_restore.rollback_snapshot,
                    })}
                  </p>
                ) : null}
              </div>
            ) : null}
            <div>
              <Button
                variant="dangerGhost"
                size="sm"
                loading={restore.isPending}
                data-testid="data-restore-retry"
                onClick={() => restore.mutate(backups.data!.last_restore!.name)}
              >
                {translate('settings.dataRetryRestore')}
              </Button>
            </div>
          </div>
        ) : null}
        {inspect.data ? (
          <pre className="max-h-48 overflow-auto rounded-[var(--radius-sm)] bg-[var(--code-bg)] p-2 font-mono text-[length:var(--text-2xs)] text-[var(--code-gutter)]">
            {JSON.stringify(inspect.data, null, 2)}
          </pre>
        ) : null}
        <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
          {translate('settings.dataRestoreHelp')}
        </p>
      </section>

      {/*
        Conversations travel separately from backups: a backup restores a whole
        database in place, whereas this is a portable, human-readable JSON bundle
        that can move between two installations (or be inspected).
      */}
      <section className="flex flex-col gap-3 border-t border-[var(--border)] pt-5">
        <SectionHeader
          title={translate('settings.chatTransferTitle')}
          description={translate('settings.chatTransferHelp')}
        />
        <div className="flex flex-wrap gap-2">
          <Button
            variant="secondary"
            size="sm"
            data-testid="chats-export-all"
            loading={exportAll.isPending}
            onClick={() => exportAll.mutate()}
          >
            {translate('settings.chatExportAll')}
          </Button>
          <label className="flex h-[var(--control-h-sm)] cursor-pointer items-center rounded-[var(--radius-sm)] border border-[var(--border-control)] px-3 text-[length:var(--text-xs)] text-[var(--text-secondary)] hover:bg-[var(--hover)]">
            {translate('settings.chatImportAll')}
            <input
              type="file"
              accept="application/json,.json"
              aria-label={translate('settings.chatImportAll')}
              data-testid="chats-import-all"
              className="sr-only"
              onChange={(event) => void importAllFile(event.target.files?.[0])}
            />
          </label>
        </div>
        {transferNote ? (
          <p
            role="status"
            data-testid="chats-transfer-note"
            className="text-[length:var(--text-2xs)] text-[var(--text-secondary)]"
          >
            {transferNote}
          </p>
        ) : null}
      </section>

      <DataDirMove current={storage.data?.data_dir} />
    </div>
  );
}

/**
 * Move the data directory.
 *
 * The move is **copy + pointer**, never delete: the old directory stays as the
 * rollback. The backend writes `<exe>/data-location.txt` and the next start reads
 * it, so "moved" takes effect after a restart rather than pretending to be live.
 */
function DataDirMove({ current }: { current: string | undefined }) {
  const [target, setTarget] = useState('');
  const [note, setNote] = useState<string | null>(null);

  const migrate = useMutation({
    mutationFn: (destination: string) => systemApi.migrateDataDir(destination),
    onSuccess: (result) => {
      setNote(
        translate('settings.dataMigrateDone', {
          path: result.target,
          restart: translate(result.restart_required ? 'settings.dataRestartYes' : 'settings.dataRestartNo'),
        }),
      );
      toast.success(translate('settings.dataMigrateToast'));
    },
    onError: (error) => {
      const message = localizeBackendError(error instanceof Error ? error.message : error);
      setNote(message);
      toast.error(message);
    },
  });

  const choose = async () => {
    const picked = await pickPath('dir', { current, prompt: translate('settings.dataPickPrompt') });
    if (picked) setTarget(picked);
  };

  /**
   * Roll back a completed migration by removing the pointer file.
   *
   * `settings.dataMigrateHelp` has promised "删掉指向文件即可回滚" since the
   * migration feature landed, and `systemApi.clearDataDirLocation` existed with
   * no caller: the documented rollback was a manual file deletion. The copy on
   * the new location is **not** deleted — rolling back means "go back to the old
   * directory", not "erase the copy".
   */
  const rollback = useMutation({
    mutationFn: () => systemApi.clearDataDirLocation(),
    onSuccess: (result) => {
      setNote(
        result.removed
          ? translate('settings.dataRollbackDone')
          : translate('settings.dataRollbackNothing'),
      );
      if (result.removed) toast.success(translate('settings.dataRollbackDone'));
    },
    onError: (error) => {
      const message = localizeBackendError(error instanceof Error ? error.message : error);
      setNote(message);
      toast.error(message);
    },
  });

  return (
    <section className="flex flex-col gap-3 border-t border-[var(--border)] pt-5">
      <SectionHeader
        title={translate('settings.dataMigrate')}
        description={translate('settings.dataMigrateHelp')}
      />
      <Field label={translate('settings.dataTarget')} htmlFor="settings-data-target">
        <div className="flex gap-2">
          <Input
            id="settings-data-target"
            value={target}
            onChange={(event) => setTarget(event.target.value)}
            placeholder="D:\\LunarShroudData"
            className="font-mono"
          />
          <Button variant="secondary" size="sm" onClick={() => void choose()}>
            {translate('settings.browse')}
          </Button>
          <Button
            variant="primary"
            size="sm"
            disabled={!target.trim()}
            loading={migrate.isPending}
            onClick={() => migrate.mutate(target.trim())}
          >
            {translate('settings.dataMigrateAction')}
          </Button>
          <Button
            variant="ghost"
            size="sm"
            data-testid="settings-data-rollback"
            loading={rollback.isPending}
            onClick={() => rollback.mutate()}
            title={translate('settings.dataRollbackHelp')}
          >
            {translate('settings.dataRollback')}
          </Button>
        </div>
      </Field>
      {note ? (
        <p role="status" className="break-anywhere text-[length:var(--text-2xs)] text-[var(--text-secondary)]">
          {note}
        </p>
      ) : null}
    </section>
  );
}
