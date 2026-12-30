import { act } from 'react';
import { createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ChatInspector } from '@/features/chat/ChatInspector';
import {
  applyParamChanges,
  CHAT_PARAM_DEFAULTS,
  resolveChatSettings,
} from '@/features/chat/settings';
import type { Conversation, Preset } from '@/lib/api/types';

/**
 * The inspector is one configuration panel (2.3.1).
 *
 * The old two-view split (Configuration / Integrations) is gone: tool root,
 * skills and the web-search switch duplicated the composer pills, and the
 * product is replacing the tool/integration surface wholesale. These tests pin
 * both directions: the removed controls/tabs must not come back, and the
 * single panel must carry the complete, persistent generation settings.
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
  update: vi.fn(async () => ({})),
  saveDefaults: vi.fn(async () => ({
    presets: [],
    defaults: { system: '', params: {} },
    default_preset_id: null,
  })),
  presetsList: vi.fn(async () => ({
    presets: [] as Preset[],
    defaults: { system: '', params: {} },
    default_preset_id: null as string | null,
  })),
  knowledgeList: vi.fn(async () => ({
    bases: [
      { id: 'kb_alpha', name: 'Alpha base' },
      { id: 'kb_beta', name: 'Beta base' },
    ],
  })),
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
}));

vi.mock('@/lib/api', () => ({
  chatsApi: { update: mocks.update },
  chatPresetsApi: {
    list: mocks.presetsList,
    saveDefaults: mocks.saveDefaults,
  },
  knowledgeApi: { list: mocks.knowledgeList },
}));
vi.mock('@/lib/api/client', () => ({
  saveTextAsFile: vi.fn(async () => ({ saved: true })),
}));
vi.mock('sonner', () => ({
  toast: { success: mocks.toastSuccess, error: mocks.toastError },
}));

// React's act() requires the environment flag outside react-dom/test-utils.
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const BASE_CONVERSATION: Conversation = {
  id: 'conv_pill_test',
  title: 'Pill consistency',
  instance_id: null,
  model: null,
  model_key: null,
  knowledge_base_id: null,
  knowledge_base_ids: [],
  tool_root: null,
  pinned: false,
  project_id: null,
  params: {},
  created_at: 1,
  updated_at: 1,
  message_count: 0,
};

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

const flush = async () => {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 10));
  });
};

function memoryCheckbox(): HTMLInputElement | null {
  return document.querySelector<HTMLInputElement>('[data-testid="inspector-memory"]');
}

function inputValue(testId: string): string {
  return (
    document.querySelector<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>(
      `[data-testid="${testId}"]`,
    )?.value ?? ''
  );
}

function setNumber(testId: string, value: string) {
  const input = document.querySelector<HTMLInputElement>(`[data-testid="${testId}"]`)!;
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
  act(() => {
    setter?.call(input, value);
    input.dispatchEvent(new Event('input', { bubbles: true }));
  });
}

function setText(testId: string, value: string) {
  const el = document.querySelector<HTMLTextAreaElement>(`[data-testid="${testId}"]`)!;
  const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')?.set;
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

describe('the inspector is a single complete configuration panel', () => {
  let container: HTMLDivElement | null = null;
  let root: Root | null = null;

  beforeEach(() => {
    mocks.update.mockClear();
    mocks.saveDefaults.mockClear();
    mocks.toastSuccess.mockClear();
    mocks.toastError.mockClear();
    mocks.presetsList.mockResolvedValue({
      presets: [],
      defaults: BASE_DEFAULTS,
      default_preset_id: null,
    });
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
    document.body.innerHTML = '';
  });

  async function render(conversation: Conversation) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    await act(async () => {
      root?.render(
        createElement(
          QueryClientProvider,
          { client },
          createElement(ChatInspector, {
            conversation,
            instances: [],
            activeInstanceId: null,
            onClose: () => {},
            onSaved: () => {},
          }),
        ),
      );
    });
    await flush();
  }

  it('has no view tabs, no integrations view, no tool root / skills / web-search controls', async () => {
    await render(BASE_CONVERSATION);
    expect(document.querySelector('[data-testid="inspector-view-tabs"]')).toBeNull();
    expect(document.querySelector('[data-testid="inspector-view-config"]')).toBeNull();
    expect(document.querySelector('[data-testid="inspector-view-integrations"]')).toBeNull();
    expect(document.querySelector('[data-testid="inspector-integrations-view"]')).toBeNull();
    // The old integrations controls must stay gone.
    expect(document.querySelector('input[type="checkbox"][data-testid*="web"]')).toBeNull();
    expect(document.querySelector('[data-testid="inspector-tool-root"]')).toBeNull();
    expect(document.querySelector('[data-testid="inspector-skill-select"]')).toBeNull();
    const text = container?.textContent ?? '';
    expect(text).not.toContain('联网搜索');
    expect(text).not.toContain('工具根目录');
    expect(text).not.toContain('技能');
    // Memory is the one capability that had no other surface, so it stays.
    expect(memoryCheckbox()).not.toBeNull();
  });

  it('renders every configuration field with the shared 8192-token defaults', async () => {
    await render(BASE_CONVERSATION);
    expect(document.querySelector('[data-testid="inspector-config-view"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="inspector-model-select"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="inspector-preset-select"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="inspector-preset-manage"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="inspector-knowledge-list"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="inspector-system-prompt"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="inspector-thinking-auto"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="inspector-thinking-on"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="inspector-thinking-off"]')).not.toBeNull();

    expect(inputValue('inspector-temperature')).toBe('0.8');
    expect(inputValue('inspector-top-p')).toBe('0.95');
    expect(inputValue('inspector-top-k')).toBe('40');
    expect(inputValue('inspector-min-p')).toBe('0.05');
    expect(inputValue('inspector-repeat-penalty')).toBe('1.1');
    expect(inputValue('inspector-max-tokens')).toBe('8192');
    expect(
      document
        .querySelector('[data-testid="inspector-thinking-auto"]')
        ?.getAttribute('aria-pressed'),
    ).toBe('true');
  });

  it('resolveChatSettings falls back to the same shared defaults for old rows', () => {
    const resolved = resolveChatSettings({
      instance_id: null,
      model: null,
      model_key: null,
      knowledge_base_id: null,
      params: {},
    });
    expect(resolved.params).toMatchObject({
      temperature: 0.8,
      top_p: 0.95,
      top_k: 40,
      min_p: 0.05,
      repeat_penalty: 1.1,
      max_tokens: 8192,
    });
    expect(resolved.thinking).toBe('auto');
    expect(CHAT_PARAM_DEFAULTS.max_tokens).toBe(8192);
  });

  it('starts unchecked for a conversation with no memory param', async () => {
    await render(BASE_CONVERSATION);
    expect(memoryCheckbox()?.checked).toBe(false);
  });

  it('the pill write (memory: true) reaches the inspector draft', async () => {
    await render(BASE_CONVERSATION);
    expect(memoryCheckbox()?.checked).toBe(false);

    const patched: Conversation = {
      ...BASE_CONVERSATION,
      params: applyParamChanges(BASE_CONVERSATION.params, { memory: true }),
    };
    await render(patched);
    expect(memoryCheckbox()?.checked, 'the inspector did not pick up the pill write').toBe(true);
  });

  it('the pill toggle-off also reaches the inspector draft', async () => {
    await render({
      ...BASE_CONVERSATION,
      params: applyParamChanges(BASE_CONVERSATION.params, { memory: true }),
    });
    expect(memoryCheckbox()?.checked).toBe(true);
    await render({
      ...BASE_CONVERSATION,
      params: applyParamChanges(BASE_CONVERSATION.params, { memory: false }),
    });
    expect(memoryCheckbox()?.checked).toBe(false);
  });

  it('enabled_tools written by the tools pill survives into the saved params', async () => {
    const pillList = ['read_file', 'grep_search'];
    await render({
      ...BASE_CONVERSATION,
      params: applyParamChanges(BASE_CONVERSATION.params, { enabled_tools: pillList }),
    });
    const save = document.querySelector<HTMLButtonElement>('[data-testid="inspector-save"]')!;
    await act(async () => {
      save.click();
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    expect(mocks.update).toHaveBeenCalledTimes(1);
    const [, body] = mocks.update.mock.calls[0] as unknown as [string, Record<string, unknown>];
    expect(body.params).toMatchObject({ enabled_tools: pillList, thinking: 'auto' });
  });

  it('PATCHes knowledge_base_ids in selection order and never the scalar', async () => {
    const patched: Conversation = {
      ...BASE_CONVERSATION,
      knowledge_base_id: 'kb_beta',
      knowledge_base_ids: ['kb_beta', 'kb_alpha'],
    };
    await render(patched);

    const save = Array.from(document.querySelectorAll('button')).find((button) =>
      /对话设置|Chat settings/.test(button.textContent ?? ''),
    );
    expect(save, 'the inspector save button did not render').toBeTruthy();
    await act(async () => {
      (save as HTMLButtonElement).click();
      await new Promise((resolve) => setTimeout(resolve, 10));
    });

    expect(mocks.update).toHaveBeenCalledTimes(1);
    const [conversationId, body] = mocks.update.mock.calls[0] as unknown as [
      string,
      Record<string, unknown>,
    ];
    expect(conversationId).toBe('conv_pill_test');
    expect(body.knowledge_base_ids).toEqual(['kb_beta', 'kb_alpha']);
    expect(body).not.toHaveProperty('knowledge_base_id');
  });

  it('saves system, thinking and the complete sampling parameter set', async () => {
    await render({
      ...BASE_CONVERSATION,
      params: {
        system: 'be brief',
        thinking: 'off',
        max_tokens: 12000,
        min_p: 0.1,
        temperature: 0,
      },
    });
    const save = document.querySelector<HTMLButtonElement>('[data-testid="inspector-save"]')!;
    await act(async () => {
      save.click();
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    expect(mocks.update).toHaveBeenCalledTimes(1);
    const [id, body] = mocks.update.mock.calls[0] as unknown as [string, Record<string, unknown>];
    expect(id).toBe('conv_pill_test');
    expect(body.params).toMatchObject({
      system: 'be brief',
      thinking: 'off',
      max_tokens: 12000,
      min_p: 0.1,
      // 0 is a legal temperature and must not be replaced by the fallback.
      temperature: 0,
      top_p: 0.95,
      top_k: 40,
      repeat_penalty: 1.1,
    });
    expect(mocks.toastSuccess).toHaveBeenCalledTimes(1);
  });

  it('save-as-default saves the conversation first, then PUTs the draft system + generation params', async () => {
    await render({
      ...BASE_CONVERSATION,
      params: {
        system: 'You are a whale.',
        thinking: 'on',
        max_tokens: 12000,
        min_p: 0.1,
        temperature: 0.2,
        memory: true,
        enabled_tools: ['read_file'],
      },
    });
    const button = document.querySelector<HTMLButtonElement>(
      '[data-testid="inspector-save-default"]',
    )!;
    await act(async () => {
      button.click();
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    expect(mocks.update).toHaveBeenCalledTimes(1);
    expect(mocks.saveDefaults).toHaveBeenCalledTimes(1);
    expect(mocks.saveDefaults.mock.invocationCallOrder[0]!).toBeGreaterThan(
      mocks.update.mock.invocationCallOrder[0]!,
    );
    const [body] = mocks.saveDefaults.mock.calls[0] as unknown as [
      { system: string; params: Record<string, unknown> },
    ];
    expect(body.system).toBe('You are a whale.');
    expect(body.params).toEqual({
      temperature: 0.2,
      top_p: 0.95,
      top_k: 40,
      min_p: 0.1,
      repeat_penalty: 1.1,
      max_tokens: 12000,
      thinking: 'on',
    });
    // Per-conversation capability params are not part of the global defaults.
    expect(body.params).not.toHaveProperty('memory');
    expect(body.params).not.toHaveProperty('enabled_tools');
  });

  it('refuses to submit an out-of-range parameter and reports it', async () => {
    await render(BASE_CONVERSATION);
    setNumber('inspector-max-tokens', '0');
    const save = document.querySelector<HTMLButtonElement>('[data-testid="inspector-save"]')!;
    await act(async () => {
      save.click();
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    expect(mocks.update).not.toHaveBeenCalled();
    expect(mocks.toastError).toHaveBeenCalled();
  });

  it('choosing a preset fills the draft (system, thinking, sampling) without saving yet', async () => {
    mocks.presetsList.mockResolvedValue({
      presets: [PRESET_A],
      defaults: BASE_DEFAULTS,
      default_preset_id: 'preset_a',
    });
    await render(BASE_CONVERSATION);
    setSelect('inspector-preset-select', 'preset_a');
    expect(inputValue('inspector-system-prompt')).toBe('You are a whale.');
    expect(inputValue('inspector-temperature')).toBe('0.3');
    expect(inputValue('inspector-top-p')).toBe('0.8');
    expect(inputValue('inspector-top-k')).toBe('20');
    expect(inputValue('inspector-min-p')).toBe('0.01');
    expect(inputValue('inspector-repeat-penalty')).toBe('1.2');
    expect(inputValue('inspector-max-tokens')).toBe('4096');
    expect(
      document.querySelector('[data-testid="inspector-thinking-on"]')?.getAttribute('aria-pressed'),
    ).toBe('true');
    // Selecting a preset only edits the draft.
    expect(mocks.update).not.toHaveBeenCalled();
    // The selector reflects the matched preset; editing makes it "custom".
    expect(inputValue('inspector-preset-select')).toBe('preset_a');
    setNumber('inspector-temperature', '0.4');
    expect(inputValue('inspector-preset-select')).toBe('');

    const save = document.querySelector<HTMLButtonElement>('[data-testid="inspector-save"]')!;
    await act(async () => {
      save.click();
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    const [, body] = mocks.update.mock.calls[0] as unknown as [string, Record<string, unknown>];
    expect(body.params).toMatchObject({
      system: 'You are a whale.',
      thinking: 'on',
      temperature: 0.4,
      max_tokens: 4096,
      min_p: 0.01,
    });
  });

  it('keeps unsaved edits when the same conversation is refreshed by a pill write', async () => {
    await render({
      ...BASE_CONVERSATION,
      params: { system: 'ORIGINAL_SAVED_SYSTEM', temperature: 0.8 },
    });
    setText('inspector-system-prompt', 'UNSAVED_DRAFT_SYSTEM_EDIT');
    // A pill write produces a new conversation object for the SAME id.
    await render({
      ...BASE_CONVERSATION,
      params: { system: 'ORIGINAL_SAVED_SYSTEM', temperature: 0.8, memory: true },
    });
    expect(inputValue('inspector-system-prompt')).toBe('UNSAVED_DRAFT_SYSTEM_EDIT');
    // Fields the user has not touched still follow the server value.
    expect(memoryCheckbox()?.checked).toBe(true);
  });

  it('re-seeds the draft when the inspector switches to another conversation', async () => {
    await render({ ...BASE_CONVERSATION, params: { system: 'CONVERSATION_A' } });
    setText('inspector-system-prompt', 'UNSAVED_A');
    await render({
      ...BASE_CONVERSATION,
      id: 'conv_pill_test_b',
      params: { system: 'CONVERSATION_B' },
    });
    expect(inputValue('inspector-system-prompt')).toBe('CONVERSATION_B');
  });

  it('shows an optional seed input, keeps seed=0 distinct from unset and saves edits', async () => {
    await render({
      ...BASE_CONVERSATION,
      params: { ...BASE_CONVERSATION.params, seed: 0, system: 'seeded' },
    });
    expect(inputValue('inspector-seed')).toBe('0');
    setNumber('inspector-seed', '5');
    const save = document.querySelector<HTMLButtonElement>('[data-testid="inspector-save"]')!;
    await act(async () => {
      save.click();
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    expect(mocks.update).toHaveBeenCalledTimes(1);
    const [, body] = mocks.update.mock.calls[0] as unknown as [string, Record<string, unknown>];
    expect(body.params).toMatchObject({ seed: 5 });

    // Clearing the field removes the seed key instead of writing 0.
    mocks.update.mockClear();
    await render({
      ...BASE_CONVERSATION,
      params: { ...BASE_CONVERSATION.params, seed: 0, system: 'seeded' },
    });
    setNumber('inspector-seed', '');
    const saveAgain = document.querySelector<HTMLButtonElement>('[data-testid="inspector-save"]')!;
    await act(async () => {
      saveAgain.click();
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    expect(mocks.update).toHaveBeenCalledTimes(1);
    const [, cleared] = mocks.update.mock.calls[0] as unknown as [
      string,
      { params: Record<string, unknown> },
    ];
    expect(cleared.params).not.toHaveProperty('seed');
  });

  it('rejects a non-integer or out-of-safe-range seed instead of saving it', async () => {
    await render({ ...BASE_CONVERSATION, params: { system: 'seeded' } });
    for (const bad of ['1.5', '9007199254740992', '-2']) {
      setNumber('inspector-seed', bad);
      const save = document.querySelector<HTMLButtonElement>('[data-testid="inspector-save"]')!;
      await act(async () => {
        save.click();
        await new Promise((resolve) => setTimeout(resolve, 10));
      });
      expect(mocks.update).not.toHaveBeenCalled();
      expect(mocks.toastError).toHaveBeenCalled();
      expect(document.querySelector('[data-testid="inspector-params-error"]')).not.toBeNull();
    }
  });
});
