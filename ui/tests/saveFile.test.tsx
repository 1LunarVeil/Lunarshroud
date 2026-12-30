import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  downloadFile,
  resetBackendSession,
  saveBinaryAsFile,
  saveTextAsFile,
} from '@/lib/api/client';
import {
  SaveFileDialogHost,
  LAST_SAVE_FOLDER_KEY,
  ensureFileExtension,
  sanitizeSaveFileName,
} from '@/components/ui/SaveFileDialog';
import { resetSaveDialog } from '@/lib/stores/saveDialog';
import { translate } from '@/lib/i18n';

/**
 * In-app save dialog flow.
 *
 * The OS Save dialog was removed as the main path: its pre-flight refuses
 * folders the account can write to ("你没有权限在此位置中保存文件" for
 * the user profile folder, Desktop, Documents), so Rust never got to write. These
 * tests pin the replacement contract:
 * - Tauri opens the in-app dialog and, on confirm, calls `write_user_file`
 *   (text) or `write_user_file` with base64 (binary) — never an anchor download;
 * - the dialog previews the real target, appends the filter extension, rejects
 *   an empty name / relative folder before IPC, and remembers the last folder;
 * - cancelling (button or Esc) resolves `{ saved: false }` and writes nothing;
 * - a Rust fallback result warns with the actual path and the original reason
 *   and offers "open folder"; a hard failure toasts the real reason, keeps the
 *   dialog open and allows a retry;
 * - outside Tauri the browser anchor download remains.
 */

const mocks = vi.hoisted(() => ({
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
  toastWarning: vi.fn(),
  toastInfo: vi.fn(),
}));

vi.mock('sonner', () => ({
  toast: {
    success: mocks.toastSuccess,
    error: mocks.toastError,
    warning: mocks.toastWarning,
    info: mocks.toastInfo,
  },
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

describe('save file name helpers mirror the Rust sanitizer', () => {
  it('keeps only a safe last component and drops characters Windows refuses', () => {
    expect(sanitizeSaveFileName('mimo测试.md', '')).toBe('mimo测试.md');
    expect(sanitizeSaveFileName('..\\..\\evil.md', '')).toBe('evil.md');
    expect(sanitizeSaveFileName('../../evil.md', '')).toBe('evil.md');
    expect(sanitizeSaveFileName('C:\\Temp\\someone\\report.json', '')).toBe('report.json');
    expect(sanitizeSaveFileName('C:report.json', '')).toBe('report.json');
    expect(sanitizeSaveFileName('report.md:stream', '')).toBe('report.md');
    expect(sanitizeSaveFileName('bad<>|?*"name.md', '')).toBe('badname.md');
    expect(sanitizeSaveFileName('report.md. . ', '')).toBe('report.md');
    expect(sanitizeSaveFileName('CON.md', '')).toBe('_CON.md');
    expect(sanitizeSaveFileName('nul', '')).toBe('_nul');
    expect(sanitizeSaveFileName('', '')).toBe('');
    expect(sanitizeSaveFileName('   ', '')).toBe('');
    expect(sanitizeSaveFileName('..', '')).toBe('');
    expect(sanitizeSaveFileName('..\\..\\', '')).toBe('');
    expect(sanitizeSaveFileName(`${'a'.repeat(400)}.md`, '')).toHaveLength(180);
    // The budget is 180 UTF-16 code units (matching Rust's sanitizer), so 90
    // astral emoji fit; a cut never leaves half a surrogate pair behind.
    expect(sanitizeSaveFileName(`${'😀'.repeat(100)}.md`, '')).toBe('😀'.repeat(90));
    const oddCut = sanitizeSaveFileName(`a${'😀'.repeat(91)}.md`, '');
    expect(oddCut).toBe(`a${'😀'.repeat(89)}`);
    expect(oddCut.length).toBeLessThanOrEqual(180);
  });

  it('appends the first filter extension only when the name has none', () => {
    const markdown = [{ name: 'Markdown', extensions: ['md'] }];
    expect(ensureFileExtension('report', markdown)).toBe('report.md');
    expect(ensureFileExtension('report.md', markdown)).toBe('report.md');
    expect(ensureFileExtension('archive.tar.gz', markdown)).toBe('archive.tar.gz');
    expect(ensureFileExtension('report', undefined)).toBe('report');
    expect(ensureFileExtension('report', [{ name: 'Bad', extensions: ['m\\d'] }])).toBe('report');
  });
});

const EXPORT_DIR = 'D:\\LunaData\\exports';

interface InvokeOptions {
  write?: (args: Record<string, unknown>) => Promise<unknown>;
  exportDir?: () => Promise<unknown>;
}

function installTauri(options: InvokeOptions = {}) {
  const invoke = vi.fn(async (command: string, args?: unknown) => {
    if (command === 'get_backend_session') {
      return { url: 'http://127.0.0.1:19999', token: 'session-token' };
    }
    if (command === 'export_directory') {
      return options.exportDir ? options.exportDir() : EXPORT_DIR;
    }
    if (command === 'write_user_file') {
      if (options.write) return options.write(args as Record<string, unknown>);
      const payload = args as { folder: string; filename: string };
      const folder = payload.folder || EXPORT_DIR;
      return { path: `${folder}\\${payload.filename}`, folder, fallback: false };
    }
    if (command === 'open_path') return null;
    throw new Error(`unexpected command ${command}`);
  });
  window.__TAURI__ = {
    core: { invoke: invoke as unknown as (cmd: string, args?: unknown) => Promise<unknown> },
  };
  return invoke;
}

function byTestId<T extends HTMLElement = HTMLElement>(id: string): T {
  const element = document.querySelector<T>(`[data-testid="${id}"]`);
  if (!element) throw new Error(`missing test id: ${id}`);
  return element;
}

function hasTestId(id: string): boolean {
  return document.querySelector(`[data-testid="${id}"]`) !== null;
}

async function waitForUi(check: () => void): Promise<void> {
  await act(async () => {
    await vi.waitFor(check, { timeout: 3000 });
  });
}

async function click(element: HTMLElement): Promise<void> {
  await act(async () => {
    element.click();
  });
}

async function typeInto(id: string, value: string): Promise<void> {
  const input = byTestId<HTMLInputElement>(id);
  await act(async () => {
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
    setter?.call(input, value);
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
  });
}

describe('in-app save dialog (Tauri)', () => {
  let container: HTMLDivElement | null = null;
  let root: Root | null = null;
  const originalCreateObjectURL = URL.createObjectURL;
  const originalRevokeObjectURL = URL.revokeObjectURL;

  beforeEach(() => {
    delete window.__TAURI__;
    localStorage.clear();
    resetBackendSession();
    resetSaveDialog();
    mocks.toastSuccess.mockReset();
    mocks.toastError.mockReset();
    mocks.toastWarning.mockReset();
    mocks.toastInfo.mockReset();
    URL.createObjectURL = vi.fn(() => 'blob:mock-download');
    URL.revokeObjectURL = vi.fn();
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    act(() => {
      root?.render(createElement(SaveFileDialogHost));
    });
  });

  afterEach(() => {
    act(() => {
      resetSaveDialog();
      root?.unmount();
    });
    container?.remove();
    container = null;
    root = null;
    delete window.__TAURI__;
    document.body.innerHTML = '';
    localStorage.clear();
    URL.createObjectURL = originalCreateObjectURL;
    URL.revokeObjectURL = originalRevokeObjectURL;
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it('opens the dialog, previews the export target and writes through write_user_file', async () => {
    const invoke = installTauri();
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click');
    let promise!: ReturnType<typeof saveTextAsFile>;

    await act(async () => {
      promise = saveTextAsFile('report.md', '# hello', {
        filters: [{ name: 'Markdown', extensions: ['md'] }],
      });
    });
    await waitForUi(() => expect(hasTestId('save-file-dialog')).toBe(true));
    // Radix supplies the dialog role/aria semantics around our test-id body.
    expect(document.querySelector('[role="dialog"]')).not.toBeNull();
    await waitForUi(() =>
      expect(byTestId('save-file-path-preview').textContent).toBe(`${EXPORT_DIR}\\report.md`),
    );
    expect(byTestId<HTMLInputElement>('save-file-name').value).toBe('report.md');
    expect(byTestId('save-file-export-hint').textContent).toContain(EXPORT_DIR);
    expect(byTestId('save-file-fallback-hint').textContent).toBe(
      translate('saveDialog.fallbackHint'),
    );

    await click(byTestId('save-file-confirm'));
    let result!: Awaited<ReturnType<typeof saveTextAsFile>>;
    await act(async () => {
      result = await promise;
    });

    expect(invoke).toHaveBeenCalledWith('write_user_file', {
      folder: '',
      filename: 'report.md',
      contents: '# hello',
    });
    expect(result).toEqual({
      saved: true,
      path: `${EXPORT_DIR}\\report.md`,
      folder: EXPORT_DIR,
    });
    expect(clickSpy).not.toHaveBeenCalled();
    expect(hasTestId('save-file-dialog')).toBe(false);
    expect(mocks.toastWarning).not.toHaveBeenCalled();
  });

  it('writes into the chosen folder and appends the filter extension when missing', async () => {
    const invoke = installTauri();
    let promise!: ReturnType<typeof saveTextAsFile>;
    await act(async () => {
      promise = saveTextAsFile('notes', 'body', {
        filters: [{ name: 'Text', extensions: ['txt'] }],
      });
    });
    await waitForUi(() => expect(hasTestId('save-file-dialog')).toBe(true));
    await waitForUi(() =>
      expect(byTestId('save-file-path-preview').textContent).toBe(`${EXPORT_DIR}\\notes.txt`),
    );

    await typeInto('save-file-folder', 'D:\\Work');
    expect(byTestId('save-file-path-preview').textContent).toBe('D:\\Work\\notes.txt');

    await click(byTestId('save-file-confirm'));
    let result!: Awaited<ReturnType<typeof saveTextAsFile>>;
    await act(async () => {
      result = await promise;
    });

    expect(invoke).toHaveBeenCalledWith('write_user_file', {
      folder: 'D:\\Work',
      filename: 'notes.txt',
      contents: 'body',
    });
    expect(result).toEqual({ saved: true, path: 'D:\\Work\\notes.txt', folder: 'D:\\Work' });
  });

  it('asks to confirm an existing file and retries the write with overwrite=true', async () => {
    const invokes: Array<{ folder: string; filename: string; overwrite?: boolean }> = [];
    const invoke = installTauri({
      write: async (args) => {
        const payload = args as { folder: string; filename: string; overwrite?: boolean };
        invokes.push(payload);
        if (payload.overwrite !== true) return { exists: true };
        return { path: `${EXPORT_DIR}\\${payload.filename}`, folder: EXPORT_DIR, fallback: false };
      },
    });
    let promise!: ReturnType<typeof saveTextAsFile>;
    await act(async () => {
      promise = saveTextAsFile('report.md', 'new content');
    });
    await waitForUi(() => expect(hasTestId('save-file-dialog')).toBe(true));
    await click(byTestId('save-file-confirm'));
    await waitForUi(() => expect(hasTestId('save-file-overwrite-confirm')).toBe(true));
    // Nothing was written yet and the dialog is still open.
    expect(hasTestId('save-file-dialog')).toBe(true);
    expect(invokes).toHaveLength(1);
    expect(invokes[0]!.overwrite).toBeUndefined();

    // Changing the name disarms the confirmation.
    await typeInto('save-file-name', 'other.md');
    expect(hasTestId('save-file-overwrite-confirm')).toBe(false);
    await typeInto('save-file-name', 'report.md');
    await click(byTestId('save-file-confirm'));
    await waitForUi(() => expect(hasTestId('save-file-overwrite-confirm')).toBe(true));
    await click(byTestId('save-file-confirm'));

    let result!: Awaited<ReturnType<typeof saveTextAsFile>>;
    await act(async () => {
      result = await promise;
    });
    expect(invokes.map((call) => call.overwrite)).toEqual([undefined, undefined, true]);
    expect(invoke).toHaveBeenCalledWith('write_user_file', expect.objectContaining({ filename: 'report.md', overwrite: true }));
    expect(result.saved).toBe(true);
    expect(hasTestId('save-file-dialog')).toBe(false);
  });

  it('records the confirmed folder in localStorage and prefills it next time', async () => {
    installTauri();
    let first!: ReturnType<typeof saveTextAsFile>;
    await act(async () => {
      first = saveTextAsFile('report.md', 'one');
    });
    await waitForUi(() => expect(hasTestId('save-file-dialog')).toBe(true));
    await typeInto('save-file-folder', 'D:\\Work');
    await click(byTestId('save-file-confirm'));
    await act(async () => {
      await first;
    });
    expect(localStorage.getItem(LAST_SAVE_FOLDER_KEY)).toBe('D:\\Work');

    let second!: ReturnType<typeof saveTextAsFile>;
    await act(async () => {
      second = saveTextAsFile('report.md', 'two');
    });
    await waitForUi(() => expect(hasTestId('save-file-dialog')).toBe(true));
    await waitForUi(() =>
      expect(byTestId<HTMLInputElement>('save-file-folder').value).toBe('D:\\Work'),
    );
    expect(byTestId('save-file-path-preview').textContent).toBe('D:\\Work\\report.md');

    await click(byTestId('save-file-cancel'));
    await act(async () => {
      await expect(second).resolves.toEqual({ saved: false });
    });
  });

  it('refuses an empty name and a relative folder before calling Rust', async () => {
    const invoke = installTauri();
    let promise!: ReturnType<typeof saveTextAsFile>;
    await act(async () => {
      promise = saveTextAsFile('report.md', 'body');
    });
    await waitForUi(() => expect(hasTestId('save-file-dialog')).toBe(true));

    await typeInto('save-file-name', '');
    await click(byTestId('save-file-confirm'));
    expect(byTestId('save-file-error').textContent).toBe(translate('saveDialog.nameRequired'));

    await typeInto('save-file-name', 'report.md');
    await typeInto('save-file-folder', 'relative\\folder');
    await click(byTestId('save-file-confirm'));
    expect(byTestId('save-file-error').textContent).toBe(translate('saveDialog.folderInvalid'));
    expect(byTestId('save-file-dialog')).not.toBeNull();

    expect(
      (invoke.mock.calls as Array<[string, unknown]>).some(
        ([command]) => command === 'write_user_file',
      ),
    ).toBe(false);

    await click(byTestId('save-file-cancel'));
    await act(async () => {
      await expect(promise).resolves.toEqual({ saved: false });
    });
  });

  it('resolves saved:false on cancel without writing', async () => {
    const invoke = installTauri();
    let promise!: ReturnType<typeof saveTextAsFile>;
    await act(async () => {
      promise = saveTextAsFile('report.md', '# hello');
    });
    await waitForUi(() => expect(hasTestId('save-file-dialog')).toBe(true));

    await click(byTestId('save-file-cancel'));

    let result!: Awaited<ReturnType<typeof saveTextAsFile>>;
    await act(async () => {
      result = await promise;
    });
    expect(result).toEqual({ saved: false });
    expect(hasTestId('save-file-dialog')).toBe(false);
    expect(invoke).not.toHaveBeenCalledWith('write_user_file', expect.anything());
    expect(mocks.toastSuccess).not.toHaveBeenCalled();
    expect(mocks.toastError).not.toHaveBeenCalled();
  });

  it('cancels on Escape without writing', async () => {
    const invoke = installTauri();
    let promise!: ReturnType<typeof saveTextAsFile>;
    await act(async () => {
      promise = saveTextAsFile('report.md', '# hello');
    });
    await waitForUi(() => expect(hasTestId('save-file-dialog')).toBe(true));

    await act(async () => {
      document.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'Escape', code: 'Escape', keyCode: 27, bubbles: true }),
      );
    });
    await waitForUi(() => expect(hasTestId('save-file-dialog')).toBe(false));

    await act(async () => {
      await expect(promise).resolves.toEqual({ saved: false });
    });
    expect(invoke).not.toHaveBeenCalledWith('write_user_file', expect.anything());
  });

  it('ignores a second confirm and cancel while a write is in flight', async () => {
    let resolveWrite!: (value: unknown) => void;
    const invoke = installTauri({
      write: () =>
        new Promise((resolve) => {
          resolveWrite = resolve;
        }),
    });
    let promise!: ReturnType<typeof saveTextAsFile>;
    await act(async () => {
      promise = saveTextAsFile('report.md', '# hello');
    });
    await waitForUi(() => expect(hasTestId('save-file-dialog')).toBe(true));

    await click(byTestId('save-file-confirm'));
    await click(byTestId('save-file-confirm'));
    await click(byTestId('save-file-cancel'));
    expect(
      (invoke.mock.calls as Array<[string, unknown]>).filter(
        ([command]) => command === 'write_user_file',
      ),
    ).toHaveLength(1);
    expect(hasTestId('save-file-dialog')).toBe(true);
    expect(byTestId('save-file-confirm').getAttribute('aria-busy')).toBe('true');

    await act(async () => {
      resolveWrite({
        path: `${EXPORT_DIR}\\report.md`,
        folder: EXPORT_DIR,
        fallback: false,
      });
    });
    let result!: Awaited<ReturnType<typeof saveTextAsFile>>;
    await act(async () => {
      result = await promise;
    });
    expect(result).toEqual({
      saved: true,
      path: `${EXPORT_DIR}\\report.md`,
      folder: EXPORT_DIR,
    });
    expect(hasTestId('save-file-dialog')).toBe(false);
  });

  it('warns with the real path and reason when Rust falls back to the export folder', async () => {
    const originalError =
      'could not save to C:\\Work\\me\\report.md: Access is denied. (os error 5)';
    const invoke = installTauri({
      write: async () => ({
        path: `${EXPORT_DIR}\\report.md`,
        folder: EXPORT_DIR,
        fallback: true,
        originalError,
      }),
    });
    let promise!: ReturnType<typeof saveTextAsFile>;
    await act(async () => {
      promise = saveTextAsFile('report.md', '# hello');
    });
    await waitForUi(() => expect(hasTestId('save-file-dialog')).toBe(true));
    await typeInto('save-file-folder', 'C:\\Work\\me');
    await click(byTestId('save-file-confirm'));

    let result!: Awaited<ReturnType<typeof saveTextAsFile>>;
    await act(async () => {
      result = await promise;
    });
    expect(result).toEqual({
      saved: true,
      path: `${EXPORT_DIR}\\report.md`,
      folder: EXPORT_DIR,
      fallback: true,
      originalError,
    });
    expect(mocks.toastWarning).toHaveBeenCalledTimes(1);
    const [title, options] = mocks.toastWarning.mock.calls[0] as [
      string,
      { description: string; action?: { label: string; onClick: () => void } },
    ];
    expect(title).toBe(translate('saveDialog.fallbackTitle'));
    expect(options.description).toContain(`${EXPORT_DIR}\\report.md`);
    expect(options.description).toContain('Access is denied');
    expect(options.action?.label).toBe(translate('saveDialog.openFolder'));

    // "Open folder" opens the folder that actually received the file.
    await act(async () => {
      options.action?.onClick();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(invoke).toHaveBeenCalledWith('open_path', { path: EXPORT_DIR });
    expect(mocks.toastWarning).toHaveBeenLastCalledWith(
      translate('saveDialog.fallbackTitle'),
      expect.objectContaining({
        description: expect.stringContaining(`${EXPORT_DIR}\\report.md`),
        action: expect.objectContaining({ label: translate('saveDialog.openFolder') }),
      }),
    );
  });

  it('keeps the dialog open, shows the real reason and allows a retry when saving fails', async () => {
    const reason = 'could not save to C:\\locked\\report.md: Access is denied. (os error 5)';
    let attempts = 0;
    installTauri({
      write: async () => {
        attempts += 1;
        if (attempts === 1) throw new Error(reason);
        return { path: 'C:\\locked\\report.md', folder: 'C:\\locked', fallback: false };
      },
    });
    let promise!: ReturnType<typeof saveTextAsFile>;
    await act(async () => {
      promise = saveTextAsFile('report.md', '# hello');
    });
    await waitForUi(() => expect(hasTestId('save-file-dialog')).toBe(true));
    await typeInto('save-file-folder', 'C:\\locked');
    await click(byTestId('save-file-confirm'));

    await waitForUi(() => expect(hasTestId('save-file-error')).toBe(true));
    expect(byTestId('save-file-error').textContent).toBe(reason);
    expect(mocks.toastError).toHaveBeenCalledWith(reason);
    expect(hasTestId('save-file-dialog')).toBe(true);

    // Retry after the transient failure succeeds with the same dialog.
    await click(byTestId('save-file-confirm'));
    let result!: Awaited<ReturnType<typeof saveTextAsFile>>;
    await act(async () => {
      result = await promise;
    });
    expect(result).toEqual({ saved: true, path: 'C:\\locked\\report.md', folder: 'C:\\locked' });
    expect(mocks.toastError).toHaveBeenCalledTimes(1);
    expect(attempts).toBe(2);
  });

  it('reports a failure to resolve the export folder without blocking the dialog', async () => {
    const invoke = installTauri({
      exportDir: async () => {
        throw new Error('no writable data directory');
      },
    });
    let promise!: ReturnType<typeof saveTextAsFile>;
    await act(async () => {
      promise = saveTextAsFile('report.md', '# hello');
    });
    await waitForUi(() => expect(hasTestId('save-file-dialog')).toBe(true));
    await waitForUi(() =>
      expect(byTestId('save-file-export-hint').textContent).toBe(
        translate('saveDialog.exportHintUnknown'),
      ),
    );
    // Saving still works: Rust resolves the export folder at write time.
    await click(byTestId('save-file-confirm'));
    let result!: Awaited<ReturnType<typeof saveTextAsFile>>;
    await act(async () => {
      result = await promise;
    });
    expect(result.saved).toBe(true);
    expect(invoke).toHaveBeenCalledWith('write_user_file', {
      folder: '',
      filename: 'report.md',
      contents: '# hello',
    });
  });

  it('encodes binary bytes as base64 for write_user_file', async () => {
    const invoke = installTauri();
    let promise!: ReturnType<typeof saveBinaryAsFile>;
    await act(async () => {
      promise = saveBinaryAsFile('bundle.zip', new Uint8Array([0, 1, 2, 255]));
    });
    await waitForUi(() => expect(hasTestId('save-file-dialog')).toBe(true));
    await click(byTestId('save-file-confirm'));
    let result!: Awaited<ReturnType<typeof saveBinaryAsFile>>;
    await act(async () => {
      result = await promise;
    });

    expect(invoke).toHaveBeenCalledWith('write_user_file', {
      folder: '',
      filename: 'bundle.zip',
      contentsBase64: 'AAEC/w==',
    });
    expect(result).toEqual({
      saved: true,
      path: `${EXPORT_DIR}\\bundle.zip`,
      folder: EXPORT_DIR,
    });
  });

  it('downloadFile fetches authenticated bytes, then writes them through the dialog', async () => {
    const invoke = installTauri();
    const fetchMock = vi.fn(async () =>
      new Response(new Uint8Array([0x50, 0x4b, 0x03, 0x04]), { status: 200 }),
    );
    vi.stubGlobal('fetch', fetchMock);
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click');

    let promise!: ReturnType<typeof downloadFile>;
    await act(async () => {
      promise = downloadFile('/api/system/logs/bundle', 'lunarshroud-logs.zip');
    });
    await waitForUi(() => expect(hasTestId('save-file-dialog')).toBe(true));
    expect(byTestId<HTMLInputElement>('save-file-name').value).toBe('lunarshroud-logs.zip');
    await click(byTestId('save-file-confirm'));
    let result!: Awaited<ReturnType<typeof downloadFile>>;
    await act(async () => {
      result = await promise;
    });

    expect(invoke).toHaveBeenCalledWith('write_user_file', {
      folder: '',
      filename: 'lunarshroud-logs.zip',
      contentsBase64: 'UEsDBA==',
    });
    expect(result).toEqual({
      saved: true,
      path: `${EXPORT_DIR}\\lunarshroud-logs.zip`,
      folder: EXPORT_DIR,
    });
    expect(clickSpy).not.toHaveBeenCalled();
    // The backend response was still fetched through the authenticated transport.
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe('http://127.0.0.1:19999/api/system/logs/bundle');
    expect((init.headers as Record<string, string>)['X-LunarShroud-Token']).toBe('session-token');
  });

  it('downloadFile still rejects backend errors before opening the dialog', async () => {
    const invoke = installTauri();
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(JSON.stringify({ error: 'no logs directory' }), {
          status: 404,
          headers: { 'content-type': 'application/json' },
        }),
      ),
    );

    await expect(downloadFile('/api/system/logs/bundle', 'logs.zip')).rejects.toThrow(
      'no logs directory',
    );
    expect(hasTestId('save-file-dialog')).toBe(false);
    expect(invoke).not.toHaveBeenCalledWith('write_user_file', expect.anything());
  });
});

describe('browser fallback (outside Tauri)', () => {
  const originalCreateObjectURL = URL.createObjectURL;
  const originalRevokeObjectURL = URL.revokeObjectURL;

  beforeEach(() => {
    delete window.__TAURI__;
    resetBackendSession();
    URL.createObjectURL = vi.fn(() => 'blob:mock-download');
    URL.revokeObjectURL = vi.fn();
  });

  afterEach(() => {
    delete window.__TAURI__;
    resetBackendSession();
    URL.createObjectURL = originalCreateObjectURL;
    URL.revokeObjectURL = originalRevokeObjectURL;
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it('falls back to an anchor download for text in the browser channel', async () => {
    vi.useFakeTimers();
    const clicked: HTMLAnchorElement[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      clicked.push(this);
    });

    const result = await saveTextAsFile('report.md', '# hello');

    expect(result).toEqual({ saved: true });
    expect(clicked).toHaveLength(1);
    expect(clicked[0]?.download).toBe('report.md');
    expect(clicked[0]?.href).toContain('blob:mock-download');
    vi.runAllTimers();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:mock-download');
  });

  it('falls back to an anchor download for binary in the browser channel', async () => {
    const clicked: HTMLAnchorElement[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      clicked.push(this);
    });

    const result = await saveBinaryAsFile('bundle.zip', new Uint8Array([1, 2, 3]));

    expect(result).toEqual({ saved: true });
    expect(clicked).toHaveLength(1);
    expect(clicked[0]?.download).toBe('bundle.zip');
  });

  it('downloadFile uses an anchor download in the browser channel', async () => {
    const clicked: HTMLAnchorElement[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      clicked.push(this);
    });
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(new Uint8Array([1, 2, 3]), { status: 200 })),
    );

    const result = await downloadFile('/api/system/logs/bundle', 'logs.zip');

    expect(result).toEqual({ saved: true });
    expect(clicked).toHaveLength(1);
    expect(clicked[0]?.download).toBe('logs.zip');
  });
});
