import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Conversation, ModelEntry } from '@/lib/api/types';
import { resolveChatSettings } from '@/features/chat/settings';
import { translate } from '@/lib/i18n';
import {
  boundModelAvailable,
  buildModelBindingUpdate,
  instanceMatchesBinding,
  libraryModelKey,
  sameModelPath,
  selectAgentRunTarget,
  selectChatRunInstance,
} from '@/features/chat/agentRunTarget';

const mocks = vi.hoisted(() => ({
  update: vi.fn(async () => ({})),
  knowledgeList: vi.fn(async () => ({ bases: [] })),
  skillsList: vi.fn(async () => ({ skills: [] })),
  presetsList: vi.fn(async () => ({
    presets: [],
    defaults: { system: '', params: {} },
    default_preset_id: null,
  })),
  pickPath: vi.fn(async () => null),
  saveTextAsFile: vi.fn(async () => ({ saved: true })),
  toast: { success: vi.fn(), error: vi.fn() },
}));

vi.mock('@/lib/api', () => ({
  chatsApi: { update: mocks.update },
  knowledgeApi: { list: mocks.knowledgeList },
  chatPresetsApi: { list: mocks.presetsList },
  skillsApi: { list: mocks.skillsList },
}));
vi.mock('@/lib/api/client', () => ({
  pickPath: mocks.pickPath,
  saveTextAsFile: mocks.saveTextAsFile,
}));
vi.mock('sonner', () => ({ toast: mocks.toast }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

import { ChatInspector } from '@/features/chat/ChatInspector';

describe('selectAgentRunTarget (explicit model binding → run payload)', () => {
  const instanceA = {
    id: 'inst_a',
    model_path: 'D:/models/alpha.gguf',
    model_key: 'alpha-key',
  };
  const instanceB = {
    id: 'inst_b',
    model_path: 'D:/models/beta.gguf',
    model_key: 'beta-key',
  };

  it('sends only model/model_key when the bound model has no running instance', () => {
    const target = selectAgentRunTarget({
      binding: { model: 'D:/models/alpha.gguf', modelKey: 'alpha-key' },
      activeInstance: null,
    });
    expect(target).toEqual({ model: 'D:/models/alpha.gguf', modelKey: 'alpha-key' });
    expect(target).not.toHaveProperty('instanceId');
  });

  it('never names a running instance whose path or key differs from the binding', () => {
    expect(
      selectAgentRunTarget({
        binding: { model: 'D:/models/alpha.gguf', modelKey: 'alpha-key' },
        activeInstance: instanceB,
      }),
    ).toEqual({ model: 'D:/models/alpha.gguf', modelKey: 'alpha-key' });
    expect(
      selectAgentRunTarget({
        binding: { model: 'D:/models/alpha.gguf', modelKey: 'other-key' },
        activeInstance: instanceA,
      }),
    ).toEqual({ model: 'D:/models/alpha.gguf', modelKey: 'other-key' });
  });

  it('names the instance when the bound model and key match it', () => {
    expect(
      selectAgentRunTarget({
        binding: { model: 'D:\\Models\\Alpha.GGUF', modelKey: 'alpha-key' },
        activeInstance: instanceA,
      }),
    ).toEqual({
      instanceId: 'inst_a',
      model: 'D:\\Models\\Alpha.GGUF',
      modelKey: 'alpha-key',
    });
  });

  it('keeps the legacy instance-only shape when the conversation has no binding', () => {
    expect(
      selectAgentRunTarget({ binding: { model: null, modelKey: null }, activeInstance: instanceA }),
    ).toEqual({ instanceId: 'inst_a' });
    expect(
      selectAgentRunTarget({ binding: { model: null, modelKey: null }, activeInstance: null }),
    ).toBeNull();
    expect(boundModelAvailable({ model: '   ' })).toBe(false);
    expect(boundModelAvailable({ model: 'D:/models/a.gguf' })).toBe(true);
    expect(sameModelPath('D:\\models\\a.gguf', 'd:/models/a.gguf')).toBe(true);
  });
});

describe('resolveChatSettings reads the explicit model binding', () => {
  it('keeps model and model_key off the stored conversation', () => {
    const settings = resolveChatSettings({
      instance_id: null,
      model: 'D:/models/bound.gguf',
      model_key: 'bound-key',
      knowledge_base_id: null,
      params: {},
    });
    expect(settings.model).toBe('D:/models/bound.gguf');
    expect(settings.modelKey).toBe('bound-key');
  });
});

describe('buildModelBindingUpdate (same-conversation model switch payload)', () => {
  it('binds a running instance by id together with its model path and key', () => {
    expect(
      buildModelBindingUpdate({
        kind: 'instance',
        instance: {
          id: 'inst_mimo',
          model_path: 'D:/models/mimo.gguf',
          model_key: 'mimo-key',
        },
      }),
    ).toEqual({
      instance_id: 'inst_mimo',
      model: 'D:/models/mimo.gguf',
      model_key: 'mimo-key',
    });
  });

  it('clears instance_id for a stopped/library model so residency owns the next run', () => {
    expect(
      buildModelBindingUpdate({
        kind: 'model',
        model: 'D:/models/ling.gguf',
        modelKey: 'ling-key',
      }),
    ).toEqual({
      instance_id: null,
      model: 'D:/models/ling.gguf',
      model_key: 'ling-key',
    });
    // A GGUF with no manifest has no key; null must overwrite any old key.
    expect(
      buildModelBindingUpdate({ kind: 'model', model: 'D:/models/plain.gguf', modelKey: '' }),
    ).toEqual({ instance_id: null, model: 'D:/models/plain.gguf', model_key: null });
  });
});

describe('instanceMatchesBinding', () => {
  const alpha = {
    id: 'inst_a',
    model_path: 'D:/models/alpha.gguf',
    model_key: 'alpha-key',
  };

  it('matches by path when keys are compatible and rejects a different variant key', () => {
    expect(
      instanceMatchesBinding(alpha, { model: 'd:\\models\\ALPHA.gguf', modelKey: 'alpha-key' }),
    ).toBe(true);
    expect(instanceMatchesBinding(alpha, { model: 'D:/models/alpha.gguf', modelKey: null })).toBe(
      true,
    );
    expect(
      instanceMatchesBinding(alpha, { model: 'D:/models/alpha.gguf', modelKey: 'other-key' }),
    ).toBe(false);
    expect(
      instanceMatchesBinding(alpha, { model: 'D:/models/beta.gguf', modelKey: 'alpha-key' }),
    ).toBe(false);
  });
});

describe('libraryModelKey', () => {
  it('uses the manifest key and falls back to local:<path> like the backend', () => {
    expect(libraryModelKey('D:/models/gamma.gguf', 'gamma-key')).toBe('gamma-key');
    // The canonical local key mirrors the backend's path normalization: forward
    // slashes become backslashes, the drive letter is lowercased (audit D-08).
    expect(libraryModelKey('D:/models/plain.gguf', null)).toBe('local:d:\\models\\plain.gguf');
    expect(libraryModelKey('D:/models/plain.gguf', '')).toBe('local:d:\\models\\plain.gguf');
    expect(libraryModelKey('d:\\models//plain.gguf\\', null)).toBe('local:d:\\models\\plain.gguf');
    expect(libraryModelKey('', null)).toBe('');
  });

  it('treats the same local file as one model despite case and separator differences', () => {
    const instance = {
      id: 'inst_plain',
      model_path: 'D:\\Models\\plain.gguf',
      model_key: 'local:D:\\Models\\plain.gguf',
    };
    expect(
      instanceMatchesBinding(instance, {
        model: 'd:/models/plain.gguf',
        modelKey: 'local:d:\\models\\plain.gguf',
      }),
    ).toBe(true);
    // A manifest key on the instance with a local binding for the same path is the
    // same file too; two *different* manifest keys still mean different variants.
    expect(
      instanceMatchesBinding(
        { ...instance, model_key: 'gamma-key' },
        { model: 'D:/models/plain.gguf', modelKey: 'local:d:\\models\\plain.gguf' },
      ),
    ).toBe(true);
    expect(
      instanceMatchesBinding(
        { ...instance, model_key: 'variant-a' },
        { model: 'D:/models/plain.gguf', modelKey: 'variant-b' },
      ),
    ).toBe(false);
  });
});

describe('selectChatRunInstance (queued/retried turns)', () => {
  const a = {
    id: 'inst_a',
    model_path: 'D:/models/a.gguf',
    model_key: 'key-a',
    status: 'running',
    serves_chat: true,
  };
  const b = {
    id: 'inst_b',
    model_path: 'D:/models/b.gguf',
    model_key: 'key-b',
    status: 'running',
    serves_chat: true,
  };
  const embedding = {
    id: 'inst_emb',
    model_path: 'D:/models/a.gguf',
    model_key: 'key-a',
    status: 'running',
    serves_chat: false,
  };

  it('never picks an unrelated running instance for a legacy (unbound) conversation', () => {
    expect(selectChatRunInstance([a], { model: null, modelKey: null }, null)).toBeNull();
  });

  it('picks only an instance matching the conversation binding', () => {
    expect(
      selectChatRunInstance(
        [a],
        { model: 'D:/models/b.gguf', modelKey: 'key-b' },
        null,
      ),
    ).toBeNull();
    expect(
      selectChatRunInstance(
        [a, b],
        { model: 'D:/models/b.gguf', modelKey: 'key-b' },
        null,
      )?.id,
    ).toBe('inst_b');
  });

  it('follows the restart chain and skips non-chat instances', () => {
    const old = { ...a, id: 'inst_old', status: 'stopped', replaced_by: 'inst_new' };
    const fresh = { ...a, id: 'inst_new', status: 'running' };
    expect(
      selectChatRunInstance(
        [old, fresh],
        { model: 'D:/models/a.gguf', modelKey: 'key-a' },
        'inst_old',
      )?.id,
    ).toBe('inst_new');
    // A legacy instance-only binding (empty model) resolves its own chain tail.
    expect(
      selectChatRunInstance([old, fresh], { model: null, modelKey: null }, 'inst_old')?.id,
    ).toBe('inst_new');
    // Embedding/rerank rows never serve chat even when the path matches.
    expect(
      selectChatRunInstance([embedding], { model: 'D:/models/a.gguf', modelKey: 'key-a' }, null),
    ).toBeNull();
    // A stopped tail without a successor is unavailable.
    expect(
      selectChatRunInstance(
        [{ ...a, status: 'stopped' }],
        { model: 'D:/models/a.gguf', modelKey: 'key-a' },
        null,
      ),
    ).toBeNull();
  });
});

describe('ChatInspector keeps instance selection and model binding in sync', () => {
  let container: HTMLDivElement | null = null;
  let root: Root | null = null;

  const instances = [
    {
      id: 'inst_a',
      name: 'Alpha',
      model_path: 'D:/models/alpha.gguf',
      model_key: 'alpha-key',
      status: 'running',
      serves_chat: true,
    },
    {
      id: 'inst_b',
      name: 'Beta',
      model_path: 'D:/models/beta.gguf',
      model_key: 'beta-key',
      status: 'running',
      serves_chat: true,
    },
  ] as never[];

  const conversation = (overrides: Partial<Conversation> = {}): Conversation => ({
    id: 'conv_bind',
    title: 'Binding',
    instance_id: null,
    model: null,
    model_key: null,
    params: {},
    knowledge_base_id: null,
    knowledge_base_ids: [],
    pinned: false,
    tool_root: null,
    project_id: 'proj_1',
    created_at: 1,
    updated_at: 1,
    message_count: 0,
    ...overrides,
  });

  function render(
    row: Conversation,
    extra: {
      libraryModels?: ModelEntry[];
      onLoadOtherModel?: () => void;
      modelSwitchBlocked?: boolean;
      onSaved?: (settings: unknown) => void;
    } = {},
  ) {
    act(() => {
      root?.render(
        createElement(
          QueryClientProvider,
          { client: new QueryClient({ defaultOptions: { queries: { retry: false } } }) },
          createElement(ChatInspector, {
            conversation: row,
            instances,
            activeInstanceId: null,
            onClose: () => {},
            onSaved: extra.onSaved ?? (() => {}),
            libraryModels: extra.libraryModels ?? [],
            onLoadOtherModel: extra.onLoadOtherModel,
            modelSwitchBlocked: extra.modelSwitchBlocked ?? false,
          }),
        ),
      );
    });
  }

  function select(): HTMLSelectElement {
    // The inspector also renders a preset selector; target the model select by
    // its stable test id rather than "the first labelled select".
    return document.querySelector(
      '[data-testid="inspector-model-select"]',
    ) as HTMLSelectElement;
  }

  function chooseInstance(id: string) {
    const node = select();
    act(() => {
      const setter = Object.getOwnPropertyDescriptor(
        HTMLSelectElement.prototype,
        'value',
      )?.set;
      setter?.call(node, id);
      node.dispatchEvent(new Event('change', { bubbles: true }));
    });
  }

  function chooseValue(value: string) {
    const node = select();
    act(() => {
      const setter = Object.getOwnPropertyDescriptor(
        HTMLSelectElement.prototype,
        'value',
      )?.set;
      setter?.call(node, value);
      node.dispatchEvent(new Event('change', { bubbles: true }));
    });
  }

  async function save() {
    const button = Array.from(document.querySelectorAll('button')).find((item) =>
      /对话设置|Chat settings/.test(item.textContent ?? ''),
    ) as HTMLButtonElement;
    await act(async () => {
      button.click();
    });
  }

  beforeEach(() => {
    mocks.update.mockClear();
    mocks.toast.success.mockClear();
    mocks.toast.error.mockClear();
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    act(() => {
      root?.unmount();
    });
    container?.remove();
    container = null;
    root = null;
  });

  it('choosing an instance updates model/model_key and sends them on save', async () => {
    render(conversation());
    expect(
      document.querySelector('[data-testid="inspector-model-binding-value"]')?.textContent,
    ).toMatch(/No model bound|未绑定模型/);
    chooseInstance('inst_b');
    expect(
      document.querySelector('[data-testid="inspector-model-binding-value"]')?.textContent,
    ).toBe('D:/models/beta.gguf');
    await save();
    expect(mocks.update).toHaveBeenCalledTimes(1);
    const [id, body] = mocks.update.mock.calls[0] as unknown as [string, Record<string, unknown>];
    expect(id).toBe('conv_bind');
    expect(body).toMatchObject({
      instance_id: 'inst_b',
      model: 'D:/models/beta.gguf',
      model_key: 'beta-key',
    });
  });

  it('choosing no instance keeps the conversation binding and shows the residency hint', async () => {
    render(
      conversation({
        instance_id: 'inst_a',
        model: 'D:/models/bound.gguf',
        model_key: 'bound-key',
      }),
    );
    chooseInstance('inst_b');
    expect(
      document.querySelector('[data-testid="inspector-model-binding-value"]')?.textContent,
    ).toBe('D:/models/beta.gguf');
    chooseInstance('');
    expect(
      document.querySelector('[data-testid="inspector-model-binding-value"]')?.textContent,
    ).toBe('D:/models/bound.gguf');
    expect(document.querySelector('[data-testid="inspector-model-binding-residency"]')).not.toBeNull();
    await save();
    const [, body] = mocks.update.mock.calls[0] as unknown as [string, Record<string, unknown>];
    expect(body).toMatchObject({
      instance_id: null,
      model: 'D:/models/bound.gguf',
      model_key: 'bound-key',
    });
  });

  it('choosing a library model clears the instance and saves model/model_key for residency', async () => {
    const libraryModels = [
      {
        filename: 'gamma.gguf',
        path: 'D:/models/gamma.gguf',
        size_bytes: 1,
        size_human: '1 B',
        quant: 'Q4_K_M',
        modified: null,
        manifest: { found: true, model_key: 'gamma-key' },
      },
    ];
    render(
      conversation({
        instance_id: 'inst_a',
        model: 'D:/models/alpha.gguf',
        model_key: 'alpha-key',
      }),
      { libraryModels },
    );
    // Running instance source is shown before the switch.
    expect(
      document.querySelector('[data-testid="inspector-model-binding-source"]')?.textContent,
    ).toMatch(/Alpha|Running instance|运行实例/);
    chooseValue('model:D:/models/gamma.gguf');
    expect(
      document.querySelector('[data-testid="inspector-model-binding-value"]')?.textContent,
    ).toBe('D:/models/gamma.gguf');
    expect(
      document.querySelector('[data-testid="inspector-model-binding-source"]')?.textContent,
    ).toMatch(/on demand|按需加载/i);
    await save();
    const [, body] = mocks.update.mock.calls[0] as unknown as [string, Record<string, unknown>];
    expect(body).toMatchObject({
      instance_id: null,
      model: 'D:/models/gamma.gguf',
      model_key: 'gamma-key',
    });
  });

  it('shows the running-instance source after picking a running instance', () => {
    render(conversation({ instance_id: 'inst_a', model: 'D:/models/alpha.gguf' }));
    chooseInstance('inst_b');
    expect(
      document.querySelector('[data-testid="inspector-model-binding-source"]')?.textContent,
    ).toMatch(/Beta|Running instance|运行实例/);
  });

  it('offers "load another model" and disables switching while a run is active', () => {
    const onLoadOtherModel = vi.fn();
    render(conversation({ instance_id: 'inst_a', model: 'D:/models/alpha.gguf' }), {
      onLoadOtherModel,
    });
    const loadButton = document.querySelector(
      '[data-testid="inspector-load-other-model"]',
    ) as HTMLButtonElement | null;
    expect(loadButton).not.toBeNull();
    act(() => {
      loadButton?.click();
    });
    expect(onLoadOtherModel).toHaveBeenCalledTimes(1);
    expect((select() as HTMLSelectElement).disabled).toBe(false);
  });

  it('disables the model select and explains why while a run is active', () => {
    render(conversation({ instance_id: 'inst_a', model: 'D:/models/alpha.gguf' }), {
      modelSwitchBlocked: true,
    });
    expect((select() as HTMLSelectElement).disabled).toBe(true);
    expect(
      document.querySelector('[data-testid="inspector-model-switch-blocked"]'),
    ).not.toBeNull();
  });

  it('reports the real backend error and does not call onSaved when the switch fails', async () => {
    mocks.update.mockRejectedValueOnce(new Error('conversation not found'));
    const onSaved = vi.fn();
    render(
      conversation({
        instance_id: 'inst_a',
        model: 'D:/models/alpha.gguf',
        model_key: 'alpha-key',
      }),
      { onSaved },
    );
    chooseInstance('inst_b');
    await save();
    expect(onSaved).not.toHaveBeenCalled();
    expect(mocks.toast.error).toHaveBeenCalledWith(translate('err.conversationNotFound'));
  });
});
