import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Conversation } from '@/lib/api/types';
import { translate } from '@/lib/i18n';

/**
 * Wiring check for conversation export: the sidebar must save through the native
 * save flow, stay silent on cancel, and surface the shell's real write failure.
 * The save flow is the in-app dialog (not the OS Save dialog): the real
 * `SaveFileDialogHost` is mounted next to the sidebar and the bridge is mocked
 * at `window.__TAURI__.core.invoke`, the exact seam the packaged app uses.
 */

const mocks = vi.hoisted(() => ({
  conversations: [
    {
      id: 'conv_export',
      title: 'My chat',
      instance_id: null,
      model: null,
      model_key: null,
      params: {},
      knowledge_base_id: null,
      knowledge_base_ids: [],
      pinned: false,
      tool_root: null,
      project_id: null,
      created_at: 2,
      updated_at: 2,
      message_count: 1,
    },
    {
      id: 'conv_other',
      title: 'Another chat',
      instance_id: null,
      model: null,
      model_key: null,
      params: {},
      knowledge_base_id: null,
      knowledge_base_ids: [],
      pinned: false,
      tool_root: null,
      project_id: null,
      created_at: 1,
      updated_at: 1,
      message_count: 0,
    },
  ] as Conversation[],
  projectsList: vi.fn(async () => ({ projects: [] })),
  chatsExport: vi.fn(),
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
  toastWarning: vi.fn(),
}));

vi.mock('@/features/chat/queries', () => ({
  useConversations: () => ({ isPending: false, data: mocks.conversations }),
  useChatSearch: () => ({ data: { results: [] } }),
}));
vi.mock('@/lib/api', () => ({
  chatsApi: {
    remove: vi.fn(),
    update: vi.fn(),
    export: mocks.chatsExport,
    import: vi.fn(),
  },
  projectsApi: { list: mocks.projectsList },
  chatPresetsApi: { list: vi.fn(async () => ({ presets: [], default_preset_id: null })) },
}));
vi.mock('sonner', () => ({
  toast: {
    success: mocks.toastSuccess,
    error: mocks.toastError,
    warning: mocks.toastWarning,
    info: vi.fn(),
  },
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

import { ChatSidebarList } from '@/features/chat/ChatSidebarList';
import { SaveFileDialogHost } from '@/components/ui/SaveFileDialog';
import { resetSaveDialog } from '@/lib/stores/saveDialog';

const EXPORTED_PAYLOAD = {
  format: 'lunarshroud-chat',
  version: 1,
  conversation: {
    title: 'My chat',
    model: 'test-model',
    messages: [{ role: 'user', content: 'hello' }],
  },
};

describe('ChatSidebarList conversation export', () => {
  let container: HTMLDivElement | null = null;
  let root: Root | null = null;
  let invoke: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    mocks.chatsExport.mockReset();
    mocks.chatsExport.mockResolvedValue(EXPORTED_PAYLOAD);
    mocks.toastSuccess.mockReset();
    mocks.toastError.mockReset();
    mocks.toastWarning.mockReset();
    resetSaveDialog();
    invoke = vi.fn(async (command: string, args?: unknown) => {
      if (command === 'export_directory') return 'D:\\LunaData\\exports';
      if (command === 'write_user_file') {
        const payload = args as { folder: string; filename: string };
        const folder = payload.folder || 'D:\\LunaData\\exports';
        return { path: `${folder}\\${payload.filename}`, folder, fallback: false };
      }
      if (command === 'open_path') return null;
      throw new Error(`unexpected command ${command}`);
    });
    window.__TAURI__ = {
      core: { invoke: invoke as unknown as (cmd: string, args?: unknown) => Promise<unknown> },
    };
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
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
  });

  async function renderAndExport(format: 'json' | 'md'): Promise<void> {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    await act(async () => {
      root?.render(
        createElement(
          QueryClientProvider,
          { client },
          createElement(
            'div',
            null,
            createElement(ChatSidebarList, {
              activeId: null,
              onSelect: () => {},
              onNew: () => {},
              onNewInProject: () => {},
            }),
            createElement(SaveFileDialogHost),
          ),
        ),
      );
    });
    const exportButton = document.querySelector<HTMLButtonElement>(
      '[data-testid="conversation-export-conv_export"]',
    );
    expect(exportButton).not.toBeNull();
    await act(async () => {
      exportButton?.click();
    });
    const item = document.querySelector<HTMLButtonElement>(
      `[data-testid="conversation-export-${format}-conv_export"]`,
    );
    expect(item, 'export menu item should be open').not.toBeNull();
    await act(async () => {
      item?.click();
    });
    await vi.waitFor(() =>
      expect(document.querySelector('[data-testid="save-file-dialog"]')).not.toBeNull(),
    );
  }

  async function confirmSave(): Promise<void> {
    const confirm = document.querySelector<HTMLButtonElement>(
      '[data-testid="save-file-confirm"]',
    );
    expect(confirm).not.toBeNull();
    await act(async () => {
      confirm?.click();
    });
  }

  function writeCalls(): Array<Record<string, unknown>> {
    return (invoke.mock.calls as Array<[string, Record<string, unknown>]>)
      .filter(([command]) => command === 'write_user_file')
      .map(([, args]) => args);
  }

  it('saves JSON through the in-app dialog and reports the saved path', async () => {
    await renderAndExport('json');
    await confirmSave();
    await vi.waitFor(() => expect(mocks.toastSuccess).toHaveBeenCalledTimes(1));

    expect(writeCalls()).toEqual([
      {
        folder: '',
        filename: 'My chat.lunarshroud.json',
        contents: JSON.stringify(EXPORTED_PAYLOAD, null, 2),
      },
    ]);
    expect(mocks.toastSuccess).toHaveBeenCalledWith(translate('chat.exported'), {
      description: translate('chat.exportedTo', {
        path: 'D:\\LunaData\\exports\\My chat.lunarshroud.json',
      }),
    });
    expect(mocks.toastError).not.toHaveBeenCalled();
    expect(mocks.toastWarning).not.toHaveBeenCalled();
  });

  it('saves Markdown with a .md filename through the in-app dialog', async () => {
    await renderAndExport('md');
    await confirmSave();
    await vi.waitFor(() => expect(mocks.toastSuccess).toHaveBeenCalledTimes(1));

    const calls = writeCalls();
    expect(calls).toHaveLength(1);
    expect(calls[0]?.filename).toBe('My chat.md');
    expect(String(calls[0]?.contents)).toContain('# My chat');
    expect(mocks.toastError).not.toHaveBeenCalled();
  });

  it('does not write or toast when the user cancels the in-app dialog', async () => {
    await renderAndExport('json');
    const cancel = document.querySelector<HTMLButtonElement>(
      '[data-testid="save-file-cancel"]',
    );
    expect(cancel).not.toBeNull();
    await act(async () => {
      cancel?.click();
    });
    // Let the resolve({saved:false}) continuation and every microtask after it run.
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    expect(writeCalls()).toEqual([]);
    expect(mocks.toastSuccess).not.toHaveBeenCalled();
    expect(mocks.toastError).not.toHaveBeenCalled();
  });

  it('shows the shell write failure through toast.error and keeps the dialog open', async () => {
    const reason =
      'could not save to C:\\locked\\My chat.lunarshroud.json: Access is denied. (os error 5)';
    invoke.mockImplementation(async (command: string) => {
      if (command === 'export_directory') return 'D:\\LunaData\\exports';
      if (command === 'write_user_file') throw new Error(reason);
      if (command === 'open_path') return null;
      throw new Error(`unexpected command ${command}`);
    });
    await renderAndExport('json');
    await confirmSave();
    await vi.waitFor(() => expect(mocks.toastError).toHaveBeenCalledTimes(1));

    expect(mocks.toastError).toHaveBeenCalledWith(reason);
    expect(mocks.toastSuccess).not.toHaveBeenCalled();
    expect(document.querySelector('[data-testid="save-file-dialog"]')).not.toBeNull();

    const cancel = document.querySelector<HTMLButtonElement>(
      '[data-testid="save-file-cancel"]',
    );
    await act(async () => {
      cancel?.click();
    });
    expect(mocks.toastSuccess).not.toHaveBeenCalled();
  });
});
