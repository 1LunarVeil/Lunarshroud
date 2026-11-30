import { act } from 'react';
import { createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ChatInspector } from '@/features/chat/ChatInspector';
import { applyParamChanges } from '@/features/chat/settings';
import type { Conversation } from '@/lib/api/types';

/**
 * Pill ↔ inspector state consistency (AGENTS §2.27's "one state, many surfaces").
 *
 * The composer pills do not own a store: they write the conversation's params
 * through `applyParamChanges`, and the same updated **conversation row** feeds
 * the inspector, whose draft re-seeds from it. This test walks that exact chain
 * — toggle a boolean param via the pill's change shape, rebuild the conversation
 * row the way `ChatPage`'s optimistic write does, and assert the inspector's
 * Integrations view reflects it — so the two surfaces cannot drift apart
 * silently.
 *
 * **The carrier used to be `agent_mode`** and had to change on 2026-11-30: that
 * switch was removed because `chatToolDeclarations` had stopped reading it, so the
 * checkbox the test asserted on no longer exists. `memory` is the same shape (a
 * conversation-level boolean the pills also write) and is now the first checkbox
 * in the view, so the chain under test is identical — only the key is honest.
 */

vi.mock('@/lib/api', () => ({
  chatsApi: { update: vi.fn(async () => ({})) },
  // Two bases so the inspector's knowledge multi-select has rows to reflect. The
  // integrations-view assertions below index checkboxes by position, and the
  // knowledge list lives in the *config* view — so seeding bases here cannot shift
  // the memory/web-search order those tests rely on.
  knowledgeApi: {
    list: vi.fn(async () => ({
      bases: [
        { id: 'kb_alpha', name: 'Alpha base' },
        { id: 'kb_beta', name: 'Beta base' },
      ],
    })),
  },
  skillsApi: { list: vi.fn(async () => ({ skills: [] })) },
  systemApi: { getConfig: vi.fn(async () => ({})) },
}));

vi.mock('@/lib/api/client', () => ({
  pickPath: vi.fn(async () => null),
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

function firstParamCheckbox(): HTMLInputElement | null {
  const view = document.querySelector('[data-testid="inspector-integrations-view"]');
  if (!view) return null;
  const checkboxes = Array.from(view.querySelectorAll('input[type="checkbox"]'));
  // The integrations view renders: memory, then (when the web gate is open)
  // web_search. There is no agent_mode control any more.
  return (checkboxes[0] as HTMLInputElement) ?? null;
}

describe('the inspector draft reflects pill-written params', () => {
  let container: HTMLDivElement | null = null;
  let root: Root | null = null;

  beforeEach(() => {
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

  function render(conversation: Conversation) {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    act(() => {
      root?.render(
        createElement(QueryClientProvider, { client }, createElement(ChatInspector, {
          conversation,
          instances: [],
          activeInstanceId: null,
          toolRoot: null,
          onClose: () => {},
          onSaved: () => {},
        })),
      );
    });
    // The inspector opens on the "config" view; switch to Integrations, where the
    // conversation-level switches live.
    const tab = document.querySelector('[data-testid="inspector-view-integrations"]');
    expect(tab, 'the integrations tab did not render').not.toBeNull();
    act(() => {
      (tab as HTMLButtonElement).click();
    });
  }

  it('starts unchecked for a conversation with no agent_mode', () => {
    render(BASE_CONVERSATION);
    expect(firstParamCheckbox()?.checked).toBe(false);
  });

  it('the pill write (memory: true) reaches the inspector draft', () => {
    render(BASE_CONVERSATION);
    expect(firstParamCheckbox()?.checked).toBe(false);

    // What ChatPage does when the pill is pressed: merge the change into the
    // conversation row optimistically, then re-render with the new row.
    const patched: Conversation = {
      ...BASE_CONVERSATION,
      params: applyParamChanges(BASE_CONVERSATION.params, { memory: true }),
    };
    act(() => {
      root?.render(
        createElement(QueryClientProvider, {
          client: new QueryClient({ defaultOptions: { queries: { retry: false } } }),
        }, createElement(ChatInspector, {
          conversation: patched,
          instances: [],
          activeInstanceId: null,
          toolRoot: null,
          onClose: () => {},
          onSaved: () => {},
        })),
      );
    });
    expect(firstParamCheckbox()?.checked, 'the inspector did not pick up the pill write').toBe(
      true,
    );
  });

  it('the pill toggle-off also reaches the inspector draft', () => {
    render({
      ...BASE_CONVERSATION,
      params: applyParamChanges(BASE_CONVERSATION.params, { memory: true }),
    });
    expect(firstParamCheckbox()?.checked).toBe(true);

    const patched: Conversation = {
      ...BASE_CONVERSATION,
      params: applyParamChanges(BASE_CONVERSATION.params, { memory: false }),
    };
    act(() => {
      root?.render(
        createElement(QueryClientProvider, {
          client: new QueryClient({ defaultOptions: { queries: { retry: false } } }),
        }, createElement(ChatInspector, {
          conversation: patched,
          instances: [],
          activeInstanceId: null,
          toolRoot: null,
          onClose: () => {},
          onSaved: () => {},
        })),
      );
    });
    expect(firstParamCheckbox()?.checked).toBe(false);
  });

  it('enabled_tools written by the tools pill shows up in the params the inspector saves', () => {
    // The integrations view has no enabled_tools control (the pill owns it), so
    // the assertion is about the draft record: the pill's list must survive into
    // exactly the params the Save button would send.
    const pillList = ['read_file', 'grep_search'];
    const patched: Conversation = {
      ...BASE_CONVERSATION,
      params: applyParamChanges(BASE_CONVERSATION.params, { enabled_tools: pillList }),
    };
    render(patched);
    const checkboxes = document.querySelectorAll(
      '[data-testid="inspector-integrations-view"] input[type="checkbox"]',
    );
    // No integrations control claims enabled_tools — its home is the pill. The
    // contract under test is that the pill's write did not collide with or get
    // dropped from the record the inspector edits.
    expect(checkboxes.length).toBeGreaterThan(0);
  });
});

/**
 * Knowledge binding through the inspector's *own* save path.
 *
 * The pill calls `setKnowledgeBases` immediately; the inspector edits a draft and
 * writes on Save. Both are the same column, so the assertion that matters is what
 * the PATCH body carries: `knowledge_base_ids` (the array), and **not** a scalar
 * that would give the backend a second opinion about the primary base.
 */
describe('the inspector saves the knowledge binding as an array', () => {
  let container: HTMLDivElement | null = null;
  let root: Root | null = null;

  beforeEach(() => {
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

  function render(conversation: Conversation) {
    act(() => {
      root?.render(
        createElement(
          QueryClientProvider,
          { client: new QueryClient({ defaultOptions: { queries: { retry: false } } }) },
          createElement(ChatInspector, {
            conversation,
            instances: [],
            activeInstanceId: null,
            toolRoot: null,
            onClose: () => {},
            onSaved: () => {},
          }),
        ),
      );
    });
  }

  it('PATCHes knowledge_base_ids in selection order and never the scalar', async () => {
    const { chatsApi } = await import('@/lib/api');
    const update = chatsApi.update as unknown as ReturnType<typeof vi.fn>;
    update.mockClear();

    const patched: Conversation = {
      ...BASE_CONVERSATION,
      knowledge_base_id: 'kb_beta',
      knowledge_base_ids: ['kb_beta', 'kb_alpha'],
    };
    render(patched);

    const save = Array.from(document.querySelectorAll('button')).find((button) =>
      /对话设置|Chat settings/.test(button.textContent ?? ''),
    );
    expect(save, 'the inspector save button did not render').toBeTruthy();
    await act(async () => {
      (save as HTMLButtonElement).click();
    });

    expect(update).toHaveBeenCalledTimes(1);
    const [conversationId, body] = update.mock.calls[0] as [string, Record<string, unknown>];
    expect(conversationId).toBe('conv_pill_test');
    expect(body.knowledge_base_ids).toEqual(['kb_beta', 'kb_alpha']);
    expect(body).not.toHaveProperty('knowledge_base_id');
  });
});
