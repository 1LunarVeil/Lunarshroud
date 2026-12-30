import { create } from 'zustand';
import type { PathFilter, SaveFileResult } from '@/lib/api/client';

/**
 * Global "Save as…" request queue.
 *
 * The packaged app used to open the OS Save dialog through Rust. In this
 * environment that dialog's own pre-flight rejects folders the account can
 * actually write to ("你没有权限在此位置中保存文件" for the user profile folder,
 * Desktop, Documents), so the file never reached Rust at all. Saving is now an
 * in-app dialog (one global host so every caller gets the same behaviour); this
 * store is the imperative bridge from plain functions like `saveTextAsFile` to
 * that host.
 *
 * The request carries only *what* to save. Confirming the destination calls
 * `commit`, which lives in the API client and performs the IPC. Cancelling
 * resolves `{ saved: false }` and never calls `commit`, so a cancel can never
 * write a file or show a success toast.
 */

export interface SaveFilePrompt {
  /** Suggested file name, shown in the dialog's name field. */
  filename: string;
  /** Which payload shape the caller supplied (only affects dialog copy). */
  kind: 'text' | 'binary';
  /** Type filters used for the suggested extension and the file-type label. */
  filters?: PathFilter[];
  /** Kept for parity with the browser fallback; not sent to Rust. */
  mimeType?: string;
  /**
   * Write the payload into `folder` (empty = the app export folder) as
   * `filename`. Resolves with the actual destination; rejects with a readable
   * reason when both the chosen folder and the export fallback failed.
   */
  commit: (
    folder: string,
    filename: string,
    options?: { overwrite?: boolean },
  ) => Promise<SaveFileResult>;
}

interface ActiveSaveRequest extends SaveFilePrompt {
  id: number;
  resolve: (result: SaveFileResult) => void;
}

interface SaveDialogState {
  current: ActiveSaveRequest | null;
  activate: (request: ActiveSaveRequest | null) => void;
}

export const useSaveDialogStore = create<SaveDialogState>((set) => ({
  current: null,
  activate: (current) => set({ current }),
}));

let nextId = 1;
const waiting: ActiveSaveRequest[] = [];

/**
 * Ask the host to show the save dialog and resolve once the user confirms or
 * cancels. Concurrent requests are queued so two exports never fight over one
 * modal (the second one opens after the first is settled).
 */
export function requestSaveFile(prompt: SaveFilePrompt): Promise<SaveFileResult> {
  return new Promise<SaveFileResult>((resolve) => {
    const request: ActiveSaveRequest = { ...prompt, id: nextId, resolve };
    nextId += 1;
    waiting.push(request);
    const store = useSaveDialogStore.getState();
    if (!store.current) {
      store.activate(waiting.shift() ?? null);
    }
  });
}

/**
 * Settle the visible request with `result` and show the next queued one.
 *
 * Safe to call when nothing is visible: it does nothing.
 */
export function completeSaveRequest(result: SaveFileResult): void {
  const current = useSaveDialogStore.getState().current;
  if (!current) return;
  // Switch the modal to the next request *before* resolving: a continuation
  // that immediately starts another save must not see the finished request as
  // "current" and be dropped.
  useSaveDialogStore.getState().activate(waiting.shift() ?? null);
  current.resolve(result);
}

/** Cancel the visible request (used by Esc, the close button and Cancel). */
export function cancelSaveRequest(): void {
  completeSaveRequest({ saved: false });
}

/**
 * Drop every pending request as cancelled. Tests call this between cases so a
 * rendered host from a previous test cannot leave a stale modal or a dangling
 * promise behind.
 */
export function resetSaveDialog(): void {
  const store = useSaveDialogStore.getState();
  const pending = [...(store.current ? [store.current] : []), ...waiting.splice(0)];
  store.activate(null);
  for (const request of pending) request.resolve({ saved: false });
}
