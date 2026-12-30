import { useEffect, useId, useRef, useState } from 'react';
import { toast } from 'sonner';
import { appExportDirectory, openPath, type PathFilter, type SaveFileResult } from '@/lib/api/client';
import {
  completeSaveRequest,
  useSaveDialogStore,
} from '@/lib/stores/saveDialog';
import { translate } from '@/lib/i18n';
import { Dialog, DialogContent, DialogFooter } from '@/components/ui/Dialog';
import { Button } from '@/components/ui/Button';
import { Field, Input, PathInput } from '@/components/ui/Input';

/**
 * Global in-app "Save as…" dialog.
 *
 * Replaces the OS Save dialog as the main save path. On Windows the system
 * dialog's own pre-flight rejected the user profile folder, Desktop, Documents and
 * Downloads with "你没有权限在此位置中保存文件" even though the same account
 * could write there, so the file never reached Rust. This dialog collects the
 * file name and folder in the app, previews the exact destination, and lets
 * `write_user_file` write it directly. If the chosen folder refuses the write,
 * Rust falls back to the app export folder and this host warns with the actual
 * path and the OS reason.
 *
 * Mounted once in `App.tsx`; callers reach it through `requestSaveFile` (see
 * `saveDialog.ts`), never by rendering their own copy.
 */

/** localStorage key for the folder the user confirmed last time. */
export const LAST_SAVE_FOLDER_KEY = 'lunarshroud_save_dialog_folder';

const RESERVED_FILE_STEMS = [
  'CON',
  'PRN',
  'AUX',
  'NUL',
  'COM1',
  'COM2',
  'COM3',
  'COM4',
  'COM5',
  'COM6',
  'COM7',
  'COM8',
  'COM9',
  'LPT1',
  'LPT2',
  'LPT3',
  'LPT4',
  'LPT5',
  'LPT6',
  'LPT7',
  'LPT8',
  'LPT9',
];

/**
 * Mirror of Rust's `sanitize_save_file_name`.
 *
 * The shell sanitises again before writing (that is the security boundary);
 * doing it here too means the preview shows the name that will actually be
 * written and the user sees path separators / reserved names handled as they
 * type. `fallback` is returned when nothing usable is left (`''` = invalid).
 */
export function sanitizeSaveFileName(raw: string, fallback: string): string {
  const lastComponent = raw.split(/[\\/]/).pop() ?? '';
  let base = lastComponent;
  if (/^[A-Za-z]:/.test(base)) base = base.slice(2);
  base = base.split(':')[0] ?? '';
  let cleaned = Array.from(base)
    .filter((char) => !/[\p{Cc}<>:"/\\|?*]/u.test(char))
    .join('');
  // NTFS limits one path segment to 255 UTF-16 code units; Rust budgets the
  // sanitized name to 180 **UTF-16 units** (not code points). Mirroring that
  // keeps the preview equal to the name the shell writes and never cuts a
  // surrogate pair in half.
  if (cleaned.length > 180) {
    cleaned = cleaned.slice(0, 180);
    if (/[\uD800-\uDBFF]$/.test(cleaned)) cleaned = cleaned.slice(0, -1);
  }
  cleaned = cleaned.trim().replace(/[. ]+$/g, '');
  if (!cleaned || cleaned === '.' || cleaned === '..') return fallback;
  const dot = cleaned.lastIndexOf('.');
  const stem = (dot >= 0 ? cleaned.slice(0, dot) : cleaned).toUpperCase();
  if (RESERVED_FILE_STEMS.includes(stem)) cleaned = `_${cleaned}`;
  return cleaned;
}

/**
 * Append the first filter's extension when the name has none (e.g. `report`
 * with a Markdown filter becomes `report.md`). Existing extensions are kept:
 * `archive.tar.gz` is already a name the user chose.
 */
export function ensureFileExtension(name: string, filters: PathFilter[] | undefined): string {
  if (!filters?.length) return name;
  if (/\.[^./\\]+$/.test(name)) return name;
  const extension = (filters[0]?.extensions[0] ?? '').trim().replace(/^\.+/, '');
  if (!extension || !/^[A-Za-z0-9+_-]+$/.test(extension)) return name;
  const next = `${name}.${extension}`;
  return next.length <= 180 ? next : name;
}

/** `null` when the typed folder is usable (or empty); otherwise a readable reason. */
function folderProblem(folder: string): string | null {
  if (!folder) return null;
  if (folder.startsWith('\\\\') || folder.startsWith('//')) {
    return translate('saveDialog.folderInvalid');
  }
  // Windows drive-absolute (`C:\dir`, `C:/dir`) or a rooted POSIX path. The
  // shell's `is_absolute` check is the authority; this only catches obviously
  // relative / drive-relative input before an IPC round trip.
  if (!/^[A-Za-z]:[\\/]/.test(folder) && !folder.startsWith('/')) {
    return translate('saveDialog.folderInvalid');
  }
  return null;
}

function joinPath(folder: string, name: string): string {
  if (/[\\/]$/.test(folder)) return `${folder}${name}`;
  return `${folder}${folder.includes('\\') ? '\\' : '/'}${name}`;
}

function readLastFolder(): string {
  try {
    return localStorage.getItem(LAST_SAVE_FOLDER_KEY) ?? '';
  } catch {
    return '';
  }
}

function writeLastFolder(folder: string): void {
  try {
    if (folder) localStorage.setItem(LAST_SAVE_FOLDER_KEY, folder);
    else localStorage.removeItem(LAST_SAVE_FOLDER_KEY);
  } catch {
    // A read-only profile must not break saving itself.
  }
}

export function SaveFileDialogHost() {
  const request = useSaveDialogStore((state) => state.current);
  const requestId = request?.id ?? null;
  const [fileName, setFileName] = useState('');
  const [folder, setFolder] = useState('');
  const [exportDir, setExportDir] = useState<string | null>(null);
  const [exportResolved, setExportResolved] = useState(false);
  const [error, setError] = useState<string | null>(null);
  /**
   * True after the shell answered `exists: true` for this exact target: the next
   * confirm retries `write_user_file` with `overwrite: true`. Changing the file
   * name/folder, cancelling or completing the save resets it (audit D5-1).
   */
  const [overwriteArmed, setOverwriteArmed] = useState(false);
  const [busy, setBusy] = useState(false);
  // Synchronous guard alongside `busy`: two clicks in the same tick both see
  // the old `busy` closure before React re-renders the disabled button.
  const busyRef = useRef(false);
  const nameId = useId();
  const folderId = useId();
  // The request this render is showing. A close callback that arrives after a
  // successful save (when the store has already moved to the next request) must
  // not cancel the next one.
  const activeIdRef = useRef<number | null>(requestId);
  activeIdRef.current = requestId;

  useEffect(() => {
    if (!request) return;
    setFileName(request.filename);
    setFolder(readLastFolder());
    setError(null);
    setOverwriteArmed(false);
    setBusy(false);
    busyRef.current = false;
    setExportDir(null);
    setExportResolved(false);
    let cancelled = false;
    void appExportDirectory().then((dir) => {
      if (cancelled) return;
      setExportDir(dir);
      setExportResolved(true);
    });
    return () => {
      cancelled = true;
    };
  }, [request]);

  /** Settle only the request still on screen; ignore stale callbacks. */
  const settle = (result: SaveFileResult) => {
    const current = useSaveDialogStore.getState().current;
    if (!current || current.id !== activeIdRef.current) return;
    completeSaveRequest(result);
  };

  const handleCancel = () => {
    if (busyRef.current) return;
    settle({ saved: false });
  };

  const handleOpenChange = (open: boolean) => {
    if (open || busyRef.current) return;
    settle({ saved: false });
  };

  const handleConfirm = async () => {
    if (!request || busyRef.current) return;
    const cleaned = sanitizeSaveFileName(fileName, '');
    if (!cleaned) {
      setError(translate('saveDialog.nameRequired'));
      return;
    }
    const finalName = ensureFileExtension(cleaned, request.filters);
    const chosenFolder = folder.trim();
    const invalid = folderProblem(chosenFolder);
    if (invalid) {
      setError(invalid);
      return;
    }
    if (finalName !== fileName) setFileName(finalName);
    busyRef.current = true;
    setBusy(true);
    setError(null);
    const confirmingOverwrite = overwriteArmed;
    try {
      const result = await request.commit(
        chosenFolder,
        finalName,
        confirmingOverwrite ? { overwrite: true } : undefined,
      );
      if (result?.exists === true && !result.saved && !confirmingOverwrite) {
        // The target already exists and the shell refused to overwrite it. Show
        // the inline confirmation and wait for a second confirm instead of
        // reporting failure or silently replacing the file.
        busyRef.current = false;
        setBusy(false);
        setOverwriteArmed(true);
        return;
      }
      if (!result || !result.saved) {
        busyRef.current = false;
        setBusy(false);
        setOverwriteArmed(false);
        settle({ saved: false });
        return;
      }
      setOverwriteArmed(false);
      writeLastFolder(chosenFolder);
      busyRef.current = false;
      setBusy(false);
      settle(result);
      if (result.fallback) {
        const targetFolder = result.folder ?? '';
        toast.warning(translate('saveDialog.fallbackTitle'), {
          description: translate('saveDialog.fallbackDescription', {
            path: result.path ?? '',
            reason: result.originalError ?? '',
          }),
          action: targetFolder
            ? {
                label: translate('saveDialog.openFolder'),
                onClick: () => {
                  void openPath(targetFolder).then((opened) => {
                    if (!opened.ok) {
                      toast.error(
                        translate('saveDialog.openFailed', { reason: opened.error ?? '' }),
                      );
                    }
                  });
                },
              }
            : undefined,
        });
      }
    } catch (cause) {
      // Keep the dialog open: the user can correct the folder or name and try
      // again, or cancel. The shell's reason is shown verbatim because it is
      // the one fact (permission, disk full, missing folder) they can act on.
      const reason = cause instanceof Error ? cause.message : String(cause);
      busyRef.current = false;
      setError(reason);
      setBusy(false);
      toast.error(reason);
    }
  };

  const previewName = sanitizeSaveFileName(fileName, '');
  const finalPreviewName = previewName
    ? ensureFileExtension(previewName, request?.filters)
    : '';
  const trimmedFolder = folder.trim();
  const targetFolder = trimmedFolder || exportDir || '';
  const previewPath =
    finalPreviewName && targetFolder ? joinPath(targetFolder, finalPreviewName) : null;
  const previewText =
    previewPath ??
    (!trimmedFolder && !exportResolved
      ? translate('saveDialog.targetPending')
      : translate('saveDialog.targetMissing'));

  return (
    <Dialog open={Boolean(request)} onOpenChange={handleOpenChange}>
      {request ? (
        <DialogContent
          title={translate('saveDialog.title')}
          description={translate('saveDialog.description')}
          size="md"
          showClose={!busy}
          testId="save-file-dialog"
        >
          <div className="flex flex-col gap-3 p-5">
            <Field label={translate('saveDialog.fileName')} htmlFor={nameId}>
              <Input
                id={nameId}
                data-testid="save-file-name"
                value={fileName}
                onChange={(event) => {
                  setFileName(event.target.value);
                  setError(null);
                  setOverwriteArmed(false);
                }}
                onBlur={() => {
                  const cleaned = sanitizeSaveFileName(fileName, '');
                  if (cleaned && cleaned !== fileName) setFileName(cleaned);
                }}
                placeholder={translate('saveDialog.fileNamePlaceholder')}
                disabled={busy}
                autoFocus
              />
            </Field>

            <Field label={translate('saveDialog.folder')} htmlFor={folderId}>
              <div className="flex items-center gap-2">
                <PathInput
                  kind="dir"
                  id={folderId}
                  testId="save-file-folder"
                  value={folder}
                  onValueChange={(next) => {
                    setFolder(next);
                    setError(null);
                    setOverwriteArmed(false);
                  }}
                  placeholder={translate('saveDialog.folderPlaceholder')}
                  disabled={busy}
                  className="min-w-0 flex-1"
                />
                <Button
                  variant="secondary"
                  data-testid="save-file-default-folder"
                  disabled={busy || folder === ''}
                  onClick={() => {
                    setFolder('');
                    setError(null);
                    setOverwriteArmed(false);
                  }}
                >
                  {translate('saveDialog.useDefaultFolder')}
                </Button>
              </div>
            </Field>

            <p
              data-testid="save-file-export-hint"
              className="text-[length:var(--text-xs)] text-[var(--text-tertiary)]"
            >
              {exportDir
                ? translate('saveDialog.exportHint', { path: exportDir })
                : translate('saveDialog.exportHintUnknown')}
            </p>

            <div className="rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--surface-sunken)] px-3 py-2">
              <p
                data-testid="save-file-path-preview"
                className="break-all font-mono text-[length:var(--text-xs)] text-[var(--text)]"
              >
                {previewText}
              </p>
            </div>

            <p
              data-testid="save-file-fallback-hint"
              className="text-[length:var(--text-xs)] text-[var(--text-tertiary)]"
            >
              {translate('saveDialog.fallbackHint')}
            </p>

            {error ? (
              <p
                role="alert"
                data-testid="save-file-error"
                className="break-words rounded-[var(--radius-sm)] bg-[var(--danger-subtle)] px-2.5 py-2 text-[length:var(--text-xs)] text-[var(--danger)]"
              >
                {error}
              </p>
            ) : null}
            {overwriteArmed ? (
              <div
                role="alert"
                data-testid="save-file-overwrite-confirm"
                className="rounded-[var(--radius-sm)] bg-[var(--warning-subtle)] px-2.5 py-2 text-[length:var(--text-xs)] text-[var(--warning)]"
              >
                <p className="font-medium">{translate('saveDialog.overwriteTitle')}</p>
                <p className="mt-0.5">{translate('saveDialog.overwriteHint')}</p>
              </div>
            ) : null}
          </div>
          <DialogFooter>
            <Button
              variant="secondary"
              data-testid="save-file-cancel"
              disabled={busy}
              onClick={handleCancel}
            >
              {translate('saveDialog.cancel')}
            </Button>
            <Button
              variant="primary"
              data-testid="save-file-confirm"
              loading={busy}
              disabled={busy}
              onClick={() => void handleConfirm()}
            >
              {busy
                ? translate('saveDialog.saving')
                : overwriteArmed
                  ? translate('saveDialog.overwriteConfirm')
                  : translate('saveDialog.save')}
            </Button>
          </DialogFooter>
        </DialogContent>
      ) : null}
    </Dialog>
  );
}
