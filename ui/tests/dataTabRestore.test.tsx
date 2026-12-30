import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { translate } from '@/lib/i18n';
import type { BackupsResponse } from '@/lib/api/types';

/**
 * Data tab: the backup list response now carries the staged restore as an
 * object and the outcome of the last applied restore. A failed restore must not
 * disappear into the log — the user sees the error, whether the data was rolled
 * back, any manual-restore snapshot paths, and a Retry that stages the same
 * backup again.
 */

const mocks = vi.hoisted(() => ({
  backupsList: vi.fn(),
  restore: vi.fn(),
  create: vi.fn(),
  remove: vi.fn(),
  inspect: vi.fn(),
  cancelPending: vi.fn(),
  exportAll: vi.fn(),
  importAll: vi.fn(),
  storage: vi.fn(),
  migrateDataDir: vi.fn(),
  clearDataDirLocation: vi.fn(),
  pickPath: vi.fn(),
  saveTextAsFile: vi.fn(),
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}));

vi.mock('@/lib/api', () => ({
  backupsApi: {
    list: mocks.backupsList,
    create: mocks.create,
    remove: mocks.remove,
    inspect: mocks.inspect,
    restore: mocks.restore,
    cancelPending: mocks.cancelPending,
  },
  chatsApi: { exportAll: mocks.exportAll, importAll: mocks.importAll },
  systemApi: {
    storage: mocks.storage,
    migrateDataDir: mocks.migrateDataDir,
    clearDataDirLocation: mocks.clearDataDirLocation,
  },
}));
vi.mock('@/lib/api/client', () => ({
  pickPath: mocks.pickPath,
  saveTextAsFile: mocks.saveTextAsFile,
}));
vi.mock('sonner', () => ({ toast: mocks.toast }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

import { DataTab } from '@/features/settings/tabs/DataTab';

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

async function renderTab(list: BackupsResponse): Promise<void> {
  mocks.backupsList.mockResolvedValue(list);
  await act(async () => {
    root!.render(
      createElement(QueryClientProvider, { client: client! }, createElement(DataTab)),
    );
  });
  await waitFor(() => expect(mocks.backupsList).toHaveBeenCalled());
}

const backup = {
  name: 'backup-a.zip',
  bytes: 2048,
  created_at: 1700000000,
  valid: true,
  files: 3,
};

beforeEach(() => {
  for (const fn of [
    mocks.backupsList,
    mocks.restore,
    mocks.create,
    mocks.remove,
    mocks.inspect,
    mocks.cancelPending,
    mocks.exportAll,
    mocks.importAll,
    mocks.storage,
    mocks.migrateDataDir,
    mocks.clearDataDirLocation,
    mocks.pickPath,
    mocks.saveTextAsFile,
    mocks.toast.success,
    mocks.toast.error,
    mocks.toast.warning,
    mocks.toast.info,
  ]) {
    fn.mockReset();
  }
  mocks.storage.mockResolvedValue({
    data_dir: 'D:/LunarShroudData',
    usage: { data_dir_bytes: 4096, data_dir_files: 2, database_bytes: {} },
  });
  mocks.restore.mockResolvedValue({ restart_required: true });
  mocks.cancelPending.mockResolvedValue({ cancelled: true });
  mocks.saveTextAsFile.mockResolvedValue({ saved: false });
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

describe('DataTab backup restore feedback', () => {
  it('shows the failed restore with its rollback state and retries the same backup', async () => {
    await renderTab({
      backups: [backup],
      pending: { name: 'staged.zip', requested_at: 1700000001, files: 5 },
      last_restore: {
        status: 'failed',
        name: 'broken.zip',
        error: 'disk full while extracting',
        rolled_back: true,
        pre_restore: 'pre.zip',
        pre_restore_path: 'D:/snapshots/pre-restore.zip',
        backup_path: 'D:/backups/broken.zip',
      },
    });
    await waitFor(() =>
      expect(document.querySelector('[data-testid="data-restore-failed"]')).not.toBeNull(),
    );
    const alert = document.querySelector('[data-testid="data-restore-failed"]')!;
    expect(alert.textContent).toContain(translate('settings.dataRestoreFailedTitle'));
    expect(alert.textContent).toContain('broken.zip');
    expect(alert.textContent).toContain('disk full while extracting');
    expect(alert.textContent).toContain(translate('settings.dataRestoreRolledBack'));
    expect(alert.textContent).toContain('D:/snapshots/pre-restore.zip');
    // The staged restore is object-shaped now; the banner names the requested backup.
    expect(document.body.textContent).toContain('staged.zip');
    expect(mocks.restore).not.toHaveBeenCalled();
    expect(mocks.backupsList).toHaveBeenCalledTimes(1);

    await act(async () => {
      (
        document.querySelector('[data-testid="data-restore-retry"]') as HTMLButtonElement
      ).click();
    });
    await waitFor(() => expect(mocks.restore).toHaveBeenCalledWith('broken.zip'));
    await waitFor(() =>
      expect(mocks.toast.success).toHaveBeenCalledWith(
        translate('settings.dataRestoreQueued'),
      ),
    );
    // Staging changed the list/pending state, so the backups query refetches.
    await waitFor(() => expect(mocks.backupsList.mock.calls.length).toBeGreaterThan(1));
  });

  it('says rollback did not complete and shows the rollback snapshot and error', async () => {
    await renderTab({
      backups: [backup],
      pending: null,
      last_restore: {
        status: 'failed',
        name: 'broken.zip',
        error: 'bad archive',
        rolled_back: false,
        rollback_error: 'access denied while restoring pre-restore state',
        rollback_snapshot: 'D:/snapshots/rollback-snapshot',
        failed_marker: 'D:/backups/broken.failed.json',
      },
    });
    await waitFor(() =>
      expect(document.querySelector('[data-testid="data-restore-failed"]')).not.toBeNull(),
    );
    const alert = document.querySelector('[data-testid="data-restore-failed"]')!;
    expect(alert.textContent).toContain(translate('settings.dataRestoreRollbackFailed'));
    expect(alert.textContent).not.toContain(translate('settings.dataRestoreRolledBack'));
    expect(alert.textContent).toContain('access denied while restoring pre-restore state');
    expect(alert.textContent).toContain('D:/snapshots/rollback-snapshot');
    expect(document.body.textContent).not.toContain('staged.zip');
  });

  it('does not show the failure panel when the last restore succeeded', async () => {
    await renderTab({
      backups: [backup],
      pending: null,
      last_restore: { status: 'restored', name: 'backup-a.zip' },
    });
    await flush(30);
    expect(document.querySelector('[data-testid="data-restore-failed"]')).toBeNull();
  });
});
