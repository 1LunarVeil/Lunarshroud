import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ChatPresetState, Conversation, Preset } from '@/lib/api/types';
import { translate } from '@/lib/i18n';
import { applyPresetToConversationParams, parsePresetImport } from '@/features/chat/presetParams';
import { useChatPresetHandoff } from '@/lib/stores/chatPreset';

/**
 * Preset manager + sidebar one-click apply.
 *
 * The manager is driven through its real DOM controls (not by calling helpers),
 * because the bugs this area has are wiring bugs: a button that never calls the
 * API, a save that omits a field, an import that accepts garbage. The sidebar
 * tests pin the two apply paths: an active conversation is PATCHed while keeping
 * its capability params, and a new-chat state parks the preset in the handoff.
 */

const BASE_DEFAULTS = {
  system: '',
  params: {
    temperature: 0.8,
    top_p: 0.95,
    top_k: 40,
    min_p: 0.05,
    repeat_penalty: 1.1,
    max_tokens: 8192,
    thinking: 'auto' as const,
  },
};

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  create: vi.fn(),
  updatePreset: vi.fn(),
  remove: vi.fn(),
  setDefault: vi.fn(),
  saveDefaults: vi.fn(),
  update: vi.fn(),
  detail: vi.fn(),
  projectsList: vi.fn(async () => ({ projects: [] })),
  saveTextAsFile: vi.fn(),
  conversations: [] as Conversation[],
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
}));

vi.mock('@/lib/api', () => ({
  chatPresetsApi: {
    list: mocks.list,
    create: mocks.create,
    update: mocks.updatePreset,
    remove: mocks.remove,
    setDefault: mocks.setDefault,
    saveDefaults: mocks.saveDefaults,
  },
  chatsApi: { update: mocks.update, detail: mocks.detail },
  projectsApi: { list: mocks.projectsList },
}));
vi.mock('@/lib/api/client', () => ({
  saveTextAsFile: mocks.saveTextAsFile,
}));
vi.mock('@/features/chat/queries', () => ({
  useConversations: () => ({ isPending: false, data: mocks.conversations }),
  useChatSearch: () => ({ data: { results: [] } }),
}));
vi.mock('sonner', () => ({
  toast: { success: mocks.toastSuccess, error: mocks.toastError },
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

import { PresetManager } from '@/features/chat/PresetManager';
import { ChatSidebarList } from '@/features/chat/ChatSidebarList';

const PRESET_A: Preset = {
  id: 'preset_a',
  name: 'Whale',
  description: 'deep sea',
  system: 'You are a whale.',
  params: {
    temperature: 0.3,
    top_p: 0.8,
    top_k: 20,
    min_p: 0.01,
    repeat_penalty: 1.2,
    max_tokens: 4096,
    thinking: 'on',
  },
  created_at: 1,
  updated_at: 1,
};

const PRESET_B: Preset = {
  ...PRESET_A,
  id: 'preset_b',
  name: 'Code auditor',
  description: '',
  system: 'Review code.',
  params: { ...PRESET_A.params, temperature: 0.1, max_tokens: 2048, thinking: 'auto' },
};

function emptyState(presets: Preset[] = [], defaultPresetId: string | null = null): ChatPresetState {
  return {
    schema_version: 1,
    presets,
    defaults: BASE_DEFAULTS,
    default_preset_id: defaultPresetId,
  };
}

const flush = async (ms = 15) => {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, ms));
  });
};

function inputValue(testId: string): string {
  return (
    document.querySelector<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>(
      `[data-testid="${testId}"]`,
    )?.value ?? ''
  );
}

function setInput(testId: string, value: string) {
  const el = document.querySelector<HTMLInputElement | HTMLTextAreaElement>(
    `[data-testid="${testId}"]`,
  )!;
  const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
  act(() => {
    setter?.call(el, value);
    el.dispatchEvent(new Event('input', { bubbles: true }));
  });
}

function setSelect(testId: string, value: string) {
  const select = document.querySelector<HTMLSelectElement>(`[data-testid="${testId}"]`)!;
  const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')?.set;
  act(() => {
    setter?.call(select, value);
    select.dispatchEvent(new Event('change', { bubbles: true }));
  });
}

async function click(testId: string) {
  const el = document.querySelector<HTMLButtonElement>(`[data-testid="${testId}"]`)!;
  await act(async () => {
    el.click();
    await new Promise((resolve) => setTimeout(resolve, 15));
  });
}

function conversation(id: string, params: Record<string, unknown> = {}): Conversation {
  return {
    id,
    title: id,
    instance_id: null,
    model: null,
    model_key: null,
    params,
    knowledge_base_id: null,
    knowledge_base_ids: [],
    pinned: false,
    tool_root: null,
    project_id: null,
    created_at: 1,
    updated_at: 1,
    message_count: 0,
  };
}

describe('PresetManager', () => {
  let container: HTMLDivElement | null = null;
  let root: Root | null = null;

  beforeEach(() => {
    for (const fn of Object.values(mocks)) {
      if (typeof fn === 'function' && 'mockReset' in fn) (fn as ReturnType<typeof vi.fn>).mockReset();
    }
    mocks.projectsList.mockResolvedValue({ projects: [] });
    mocks.conversations = [];
    mocks.list.mockResolvedValue(emptyState());
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root?.unmount());
    container?.remove();
    container = null;
    root = null;
    document.body.innerHTML = '';
  });

  async function renderManager(onApply = vi.fn(), onClose = vi.fn()) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    await act(async () => {
      root?.render(
        createElement(
          QueryClientProvider,
          { client },
          createElement(PresetManager, { open: true, onClose, onApply }),
        ),
      );
    });
    await flush();
    return { onApply, onClose };
  }

  it('creates a preset with the complete params payload', async () => {
    let state = emptyState();
    mocks.list.mockImplementation(async () => state);
    mocks.create.mockImplementation(async (body: Record<string, unknown>) => {
      const preset = {
        id: 'preset_new',
        name: body.name,
        description: body.description ?? '',
        system: body.system ?? '',
        params: body.params,
        created_at: 1,
        updated_at: 1,
      } as Preset;
      state = emptyState([...state.presets, preset]);
      return { preset, state };
    });
    await renderManager();
    expect(document.querySelector('[data-testid="preset-manager"]')).not.toBeNull();

    await click('preset-new');
    setInput('preset-name', 'Code auditor');
    setInput('preset-system', 'Review code.');
    setInput('preset-temperature', '0.2');
    setInput('preset-max-tokens', '12000');
    await click('preset-save');

    expect(mocks.create).toHaveBeenCalledTimes(1);
    expect(mocks.create.mock.calls[0]![0]).toEqual({
      name: 'Code auditor',
      description: '',
      system: 'Review code.',
      params: {
        temperature: 0.2,
        top_p: 0.95,
        top_k: 40,
        min_p: 0.05,
        repeat_penalty: 1.1,
        max_tokens: 12000,
        thinking: 'auto',
      },
    });
    expect(mocks.toastSuccess).toHaveBeenCalledWith(translate('chat.presetCreated'));
  });

  it('updates a preset, sets it as default and clears the default again', async () => {
    let state = emptyState([PRESET_A]);
    mocks.list.mockImplementation(async () => state);
    mocks.updatePreset.mockImplementation(async (id: string, body: Record<string, unknown>) => {
      const next = { ...PRESET_A, ...body, id, updated_at: 2 } as Preset;
      state = emptyState([next], state.default_preset_id);
      return { preset: next, state };
    });
    mocks.setDefault.mockImplementation(async (presetId: string | null) => {
      // Like a real JSON response: new preset objects, same updated_at.
      state = {
        ...state,
        presets: state.presets.map((preset) => ({ ...preset, params: { ...preset.params } })),
        default_preset_id: presetId,
      };
      return state;
    });
    await renderManager();
    expect(document.querySelector('[data-testid="preset-item-preset_a"]')).not.toBeNull();

    setInput('preset-name', 'Whale 2');
    setInput('preset-temperature', '0.4');
    await click('preset-save');
    expect(mocks.updatePreset).toHaveBeenCalledWith('preset_a', {
      name: 'Whale 2',
      description: 'deep sea',
      system: 'You are a whale.',
      params: { ...PRESET_A.params, temperature: 0.4 },
    });

    // Setting the default replaces the query state without changing the preset's
    // updated_at; unsaved editor edits must survive that refresh.
    setInput('preset-description', 'unsaved edit');
    await click('preset-set-default');
    expect(mocks.setDefault).toHaveBeenCalledWith('preset_a');
    expect(inputValue('preset-description')).toBe('unsaved edit');
    expect(document.querySelector('[data-testid="preset-set-default"]')?.textContent).toContain(
      translate('chat.presetUnsetDefault'),
    );
    await click('preset-set-default');
    expect(mocks.setDefault).toHaveBeenLastCalledWith(null);
  });

  it('deletes a preset only after a second confirming click', async () => {
    let state = emptyState([PRESET_A, PRESET_B]);
    mocks.list.mockImplementation(async () => state);
    mocks.remove.mockImplementation(async (id: string) => {
      state = emptyState(state.presets.filter((preset) => preset.id !== id), null);
      return state;
    });
    await renderManager();

    await click('preset-delete');
    expect(mocks.remove).not.toHaveBeenCalled();
    expect(document.querySelector('[data-testid="preset-delete"]')?.textContent).toContain(
      translate('chat.presetDeleteConfirm'),
    );
    await click('preset-delete');
    expect(mocks.remove).toHaveBeenCalledWith('preset_a');
    expect(mocks.toastSuccess).toHaveBeenCalledWith(translate('chat.presetDeleted'));
    // The remaining preset is selected so the editor does not go blank.
    expect(document.querySelector('[data-testid="preset-item-preset_b"]')).not.toBeNull();
  });

  it('applies the editor values (including unsaved edits) to the current conversation', async () => {
    mocks.list.mockResolvedValue(emptyState([PRESET_A], 'preset_a'));
    const onApply = vi.fn();
    const onClose = vi.fn();
    await renderManager(onApply, onClose);
    setInput('preset-temperature', '0.45');
    await click('preset-apply');
    expect(onApply).toHaveBeenCalledTimes(1);
    const applied = onApply.mock.calls[0]![0] as Preset;
    expect(applied.name).toBe('Whale');
    expect(applied.system).toBe('You are a whale.');
    expect(applied.params).toMatchObject({ temperature: 0.45, max_tokens: 4096, thinking: 'on' });
    expect(onClose).toHaveBeenCalled();
  });

  it('imports a valid preset file and rejects an invalid one', async () => {
    let state = emptyState();
    mocks.list.mockImplementation(async () => state);
    mocks.create.mockImplementation(async (body: Record<string, unknown>) => {
      const preset = {
        id: 'preset_imported',
        name: body.name,
        description: body.description ?? '',
        system: body.system ?? '',
        params: body.params,
        created_at: 1,
        updated_at: 1,
      } as Preset;
      state = emptyState([...state.presets, preset]);
      return { preset, state };
    });
    await renderManager();
    const input = document.querySelector<HTMLInputElement>('[data-testid="preset-import-input"]')!;
    const payload = {
      format: 'lunarshroud-preset',
      version: 1,
      name: 'Imported',
      description: 'from disk',
      system: 'hi',
      params: { temperature: 0.5, max_tokens: 4096 },
    };
    const good = new File([JSON.stringify(payload)], 'good.json', { type: 'application/json' });
    Object.defineProperty(good, 'text', { value: async () => JSON.stringify(payload) });
    Object.defineProperty(input, 'files', { value: [good], configurable: true });
    await act(async () => {
      input.dispatchEvent(new Event('change', { bubbles: true }));
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    expect(mocks.create).toHaveBeenCalledTimes(1);
    expect(mocks.create.mock.calls[0]![0]).toEqual({
      name: 'Imported',
      description: 'from disk',
      system: 'hi',
      params: {
        temperature: 0.5,
        top_p: 0.95,
        top_k: 40,
        min_p: 0.05,
        repeat_penalty: 1.1,
        max_tokens: 4096,
        thinking: 'auto',
      },
    });

    mocks.create.mockClear();
    mocks.toastError.mockClear();
    const bad = new File(['not json'], 'bad.json', { type: 'application/json' });
    Object.defineProperty(bad, 'text', { value: async () => 'not json' });
    Object.defineProperty(input, 'files', { value: [bad], configurable: true });
    await act(async () => {
      input.dispatchEvent(new Event('change', { bubbles: true }));
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    expect(mocks.create).not.toHaveBeenCalled();
    expect(mocks.toastError).toHaveBeenCalled();
  });

  it('exports through saveTextAsFile and only reports success when the file was saved', async () => {
    mocks.list.mockResolvedValue(emptyState([PRESET_A], 'preset_a'));
    mocks.saveTextAsFile.mockResolvedValueOnce({ saved: false });
    await renderManager();
    await click('preset-export');
    expect(mocks.saveTextAsFile).toHaveBeenCalledTimes(1);
    expect(mocks.toastSuccess).not.toHaveBeenCalled();

    mocks.saveTextAsFile.mockResolvedValueOnce({ saved: true, path: 'D:/out/Whale.json' });
    await click('preset-export');
    expect(mocks.saveTextAsFile).toHaveBeenCalledTimes(2);
    const [filename, text] = mocks.saveTextAsFile.mock.calls[0] as [string, string];
    expect(filename).toContain('Whale');
    expect(filename.endsWith('.lunarshroud-preset.json')).toBe(true);
    expect(JSON.parse(text)).toMatchObject({
      format: 'lunarshroud-preset',
      name: 'Whale',
      system: 'You are a whale.',
      params: PRESET_A.params,
    });
    expect(mocks.toastSuccess).toHaveBeenCalledWith(
      translate('chat.exportedTo', { path: 'D:/out/Whale.json' }),
    );
  });

  it('shows the real backend error and does not claim success', async () => {
    mocks.list.mockResolvedValue(emptyState());
    mocks.create.mockRejectedValue(new Error("a preset named 'Whale' already exists"));
    await renderManager();
    await click('preset-new');
    setInput('preset-name', 'Whale');
    await click('preset-save');
    expect(mocks.toastError).toHaveBeenCalledWith("a preset named 'Whale' already exists");
    expect(mocks.toastSuccess).not.toHaveBeenCalled();
  });

  it('refuses to submit an invalid parameter value', async () => {
    mocks.list.mockResolvedValue(emptyState([PRESET_A], 'preset_a'));
    await renderManager();
    setInput('preset-max-tokens', '0');
    await click('preset-save');
    expect(mocks.updatePreset).not.toHaveBeenCalled();
    expect(mocks.toastError).toHaveBeenCalled();
    expect(document.querySelector('[data-testid="preset-params-error"]')).not.toBeNull();
  });

  it('shows the optional seed input, keeps seed=0 visible and saves/clears it explicitly', async () => {
    const seeded: Preset = { ...PRESET_A, id: 'preset_seeded', params: { ...PRESET_A.params, seed: 0 } };
    let state = emptyState([seeded]);
    mocks.list.mockImplementation(async () => state);
    mocks.updatePreset.mockImplementation(async (id: string, body: Record<string, unknown>) => {
      const next = { ...seeded, ...body, id, updated_at: 2 } as Preset;
      state = emptyState([next]);
      return { preset: next, state };
    });
    await renderManager();
    expect(inputValue('preset-seed')).toBe('0');
    setInput('preset-seed', '5');
    await click('preset-save');
    expect(mocks.updatePreset).toHaveBeenCalledWith(
      'preset_seeded',
      expect.objectContaining({
        params: expect.objectContaining({ seed: 5 }),
      }),
    );

    // Clearing the field removes seed from the payload.
    mocks.updatePreset.mockClear();
    setInput('preset-seed', '');
    await click('preset-save');
    const [, clearedBody] = mocks.updatePreset.mock.calls[0] as [
      string,
      { params: Record<string, unknown> },
    ];
    expect(clearedBody.params).not.toHaveProperty('seed');
  });

  it('rejects a non-integer or out-of-safe-range seed in the editor', async () => {
    mocks.list.mockResolvedValue(emptyState([PRESET_A], 'preset_a'));
    await renderManager();
    for (const bad of ['1.5', '9007199254740992', '-2']) {
      setInput('preset-seed', bad);
      await click('preset-save');
      expect(mocks.updatePreset).not.toHaveBeenCalled();
      expect(mocks.toastError).toHaveBeenCalled();
      expect(document.querySelector('[data-testid="preset-params-error"]')).not.toBeNull();
      mocks.toastError.mockClear();
    }
  });

  it('blocks export with the same field checks as save (system/description length)', async () => {
    mocks.list.mockResolvedValue(emptyState([PRESET_A], 'preset_a'));
    await renderManager();
    setInput('preset-system', 'x'.repeat(20001));
    await click('preset-export');
    expect(mocks.saveTextAsFile).not.toHaveBeenCalled();
    expect(mocks.toastError).toHaveBeenCalled();
    mocks.toastError.mockClear();

    setInput('preset-system', 'ok');
    setInput('preset-description', 'd'.repeat(2001));
    await click('preset-export');
    expect(mocks.saveTextAsFile).not.toHaveBeenCalled();
    expect(mocks.toastError).toHaveBeenCalled();
  });

  it('exports seed=0 so the file re-imports unchanged', async () => {
    const seeded: Preset = { ...PRESET_A, id: 'preset_seeded', params: { ...PRESET_A.params, seed: 0 } };
    mocks.list.mockResolvedValue(emptyState([seeded]));
    mocks.saveTextAsFile.mockResolvedValueOnce({ saved: true, path: 'D:/out/Seeded.json' });
    await renderManager();
    await click('preset-export');
    expect(mocks.saveTextAsFile).toHaveBeenCalledTimes(1);
    const [, text] = mocks.saveTextAsFile.mock.calls[0] as [string, string];
    const payload = JSON.parse(text) as { params: { seed?: number } };
    expect(payload.params.seed).toBe(0);
    expect(parsePresetImport(text)).toMatchObject({ ok: true });
  });
});

describe('ChatSidebarList presets', () => {
  let container: HTMLDivElement | null = null;
  let root: Root | null = null;

  beforeEach(() => {
    for (const fn of Object.values(mocks)) {
      if (typeof fn === 'function' && 'mockReset' in fn) (fn as ReturnType<typeof vi.fn>).mockReset();
    }
    mocks.projectsList.mockResolvedValue({ projects: [] });
    mocks.conversations = [];
    mocks.list.mockResolvedValue(emptyState([PRESET_A], 'preset_a'));
    useChatPresetHandoff.setState({ pendingPreset: null });
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root?.unmount());
    container?.remove();
    container = null;
    root = null;
    document.body.innerHTML = '';
  });

  async function renderList(props: Partial<Parameters<typeof ChatSidebarList>[0]> = {}) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    await act(async () => {
      root?.render(
        createElement(
          QueryClientProvider,
          { client },
          createElement(ChatSidebarList, {
            activeId: null,
            onSelect: () => {},
            onNew: () => {},
            onNewInProject: () => {},
            ...props,
          }),
        ),
      );
    });
    await flush(20);
  }

  it('applies a preset to the active conversation, preserving capability params', async () => {
    const existing = {
      enabled_tools: ['read_file'],
      memory: true,
      knowledge_base_ids: ['kb_x'],
      temperature: 0.1,
      system: 'old prompt',
      thinking: 'off',
    };
    const conv = conversation('conv_1', existing);
    mocks.conversations = [conv];
    mocks.detail.mockResolvedValue({ ...conv, messages: [] });
    mocks.update.mockResolvedValue({});
    const onPresetApplied = vi.fn();
    await renderList({ activeId: 'conv_1', onPresetApplied });

    const scroller = document.querySelector('[data-testid="sidebar-scroll"]')!;
    const select = document.querySelector('[data-testid="sidebar-preset-select"]')!;
    expect(scroller.contains(select)).toBe(false);
    expect(document.querySelectorAll('.sidebar-scroll').length).toBe(1);

    setSelect('sidebar-preset-select', 'preset_a');
    await flush(25);

    expect(mocks.update).toHaveBeenCalledTimes(1);
    const [id, body] = mocks.update.mock.calls[0] as unknown as [string, { params: Record<string, unknown> }];
    expect(id).toBe('conv_1');
    expect(body.params).toEqual({
      enabled_tools: ['read_file'],
      memory: true,
      knowledge_base_ids: ['kb_x'],
      temperature: 0.3,
      top_p: 0.8,
      top_k: 20,
      min_p: 0.01,
      repeat_penalty: 1.2,
      max_tokens: 4096,
      thinking: 'on',
      system: 'You are a whale.',
    });
    expect(onPresetApplied).toHaveBeenCalledWith('conv_1');
    expect(mocks.toastSuccess).toHaveBeenCalledWith(translate('chat.presetApplied'));
  });

  it('parks a preset for the next new conversation when none is active', async () => {
    const onNew = vi.fn();
    await renderList({ activeId: null, onNew });
    setSelect('sidebar-preset-select', 'preset_a');
    await flush(25);
    expect(onNew).toHaveBeenCalledTimes(1);
    expect(mocks.update).not.toHaveBeenCalled();
    expect(mocks.toastSuccess).toHaveBeenCalledWith(translate('chat.presetApplyPending'));
    const pending = useChatPresetHandoff.getState().pendingPreset;
    expect(pending?.id).toBe('preset_a');
    // What ChatPage will send when its createConversation consumes the handoff.
    const params = applyPresetToConversationParams({}, pending!);
    expect(params).toEqual({
      temperature: 0.3,
      top_p: 0.8,
      top_k: 20,
      min_p: 0.01,
      repeat_penalty: 1.2,
      max_tokens: 4096,
      thinking: 'on',
      system: 'You are a whale.',
    });
  });

  it('opens the preset manager from the fixed preset row', async () => {
    await renderList({ activeId: null });
    await click('sidebar-preset-manage');
    expect(document.querySelector('[data-testid="preset-manager"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="preset-item-preset_a"]')).not.toBeNull();
  });
});
