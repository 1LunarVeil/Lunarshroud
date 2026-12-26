import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Conversation } from '@/lib/api/types';
import { resolveChatSettings } from '@/features/chat/settings';
import {
  boundModelAvailable,
  sameModelPath,
  selectAgentRunTarget,
} from '@/features/chat/agentRunTarget';

const mocks = vi.hoisted(() => ({
  update: vi.fn(async () => ({})),
  knowledgeList: vi.fn(async () => ({ bases: [] })),
  skillsList: vi.fn(async () => ({ skills: [] })),
  pickPath: vi.fn(async () => null),
}));

vi.mock('@/lib/api', () => ({
  chatsApi: { update: mocks.update },
  knowledgeApi: { list: mocks.knowledgeList },
  skillsApi: { list: mocks.skillsList },
}));
vi.mock('@/lib/api/client', () => ({ pickPath: mocks.pickPath }));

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

  function render(row: Conversation) {
    act(() => {
      root?.render(
        createElement(
          QueryClientProvider,
          { client: new QueryClient({ defaultOptions: { queries: { retry: false } } }) },
          createElement(ChatInspector, {
            conversation: row,
            instances,
            activeInstanceId: null,
            toolRoot: null,
            onClose: () => {},
            onSaved: () => {},
          }),
        ),
      );
    });
  }

  function select(): HTMLSelectElement {
    return document.querySelector(
      'select[aria-label]',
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
});
