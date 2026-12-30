import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Conversation } from '@/lib/api/types';
import { translate } from '@/lib/i18n';

const mocks = vi.hoisted(() => ({
  conversations: [
    {
      id: 'conv_unread',
      title: 'Unread chat',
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
      id: 'conv_calm',
      title: 'Calm chat',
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
}));

vi.mock('@/features/chat/queries', () => ({
  useConversations: () => ({ isPending: false, data: mocks.conversations }),
  useChatSearch: () => ({ data: { results: [] } }),
}));
vi.mock('@/lib/api', () => ({
  chatsApi: {
    remove: vi.fn(),
    update: vi.fn(),
    export: vi.fn(),
    import: vi.fn(),
  },
  projectsApi: { list: mocks.projectsList },
  chatPresetsApi: {
    list: vi.fn(async () => ({
      presets: [],
      defaults: { system: '', params: {} },
      default_preset_id: null,
    })),
  },
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

import { ChatSidebarList } from '@/features/chat/ChatSidebarList';

describe('ChatSidebarList unread and pending-approval badges', () => {
  let container: HTMLDivElement | null = null;
  let root: Root | null = null;

  beforeEach(() => {
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    act(() => root?.unmount());
    container?.remove();
    container = null;
    root = null;
  });

  it('renders a numeric unread badge and a distinct pending-approval warning on the right conversation only', async () => {
    const onSelect = vi.fn();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    await act(async () => {
      root?.render(
        createElement(
          QueryClientProvider,
          { client },
          createElement(ChatSidebarList, {
            activeId: null,
            onSelect,
            onNew: () => {},
            onNewInProject: () => {},
            unreadByConversation: {
              conv_unread: { unread: 2, pending: 1 },
              conv_calm: { unread: 0, pending: 0 },
            },
          }),
        ),
      );
    });

    const unread = document.querySelector('[data-testid="conversation-unread-conv_unread"]');
    expect(unread?.textContent).toBe('2');
    expect(unread?.getAttribute('aria-label')).toBe(
      translate('chat.unreadBadge', { count: 2 }),
    );
    const pending = document.querySelector('[data-testid="conversation-pending-conv_unread"]');
    expect(pending?.getAttribute('aria-label')).toBe(
      translate('chat.pendingApprovalBadge', { count: 1 }),
    );
    expect(pending?.getAttribute('title')).toBe(
      translate('chat.pendingApprovalBadge', { count: 1 }),
    );
    expect(document.querySelector('[data-testid="conversation-unread-conv_calm"]')).toBeNull();
    expect(document.querySelector('[data-testid="conversation-pending-conv_calm"]')).toBeNull();

    // Existing row behaviour (selection by title/button) still works.
    const row = document.querySelector(
      '[data-testid="conversation-conv_unread"]',
    ) as HTMLButtonElement;
    expect(row.textContent).toContain('Unread chat');
    await act(async () => {
      row.click();
    });
    expect(onSelect).toHaveBeenCalledWith('conv_unread');
  });
});
