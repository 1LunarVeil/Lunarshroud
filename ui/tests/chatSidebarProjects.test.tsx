import { act, createElement } from 'react';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Conversation } from '@/lib/api/types';
import { chatsApi, type Project } from '@/lib/api';
import { translate } from '@/lib/i18n';

/**
 * The sidebar tree and its single scroll region (2026-12-29 live acceptance
 * #4/#5, redesigned after the sidebar-polish report).
 *
 * - A project's conversations are rendered **inside** that project's group, never
 *   in the plain "Conversations" section or in the pinned section. A chat created
 *   in a project used to appear in the flat conversation list, which made a
 *   project Agent session look like an ordinary rootless chat.
 * - Projects expand/collapse; a newly active project chat auto-expands its group
 *   and carries the active highlight.
 * - Projects and conversations now share **one** scroll region
 *   (`sidebar-scroll`). The two semantic sections inside it only group rows for
 *   a11y and layout; they must not become nested scroll containers again.
 * - Project management (folder / rename / delete) lives behind one overflow menu
 *   whose entries keep their original test ids; the actions strip is revealed by
 *   hover and `focus-within` so keyboard users can reach it.
 *
 * jsdom has no layout engine, so the *real* wheel/scroll geometry is exercised
 * by `tests/browser/sidebar-overflow.spec.ts`; here we pin the DOM contract that
 * makes it possible.
 */

interface SearchHit {
  conversation_id: string;
  match_type: string;
  title: string;
  snippet: string;
}

const mocks = vi.hoisted(() => ({
  conversations: [] as Conversation[],
  projects: [] as Project[],
  searchResults: [] as SearchHit[],
}));

vi.mock('@/features/chat/queries', () => ({
  useConversations: () => ({ isPending: false, data: mocks.conversations }),
  useChatSearch: () => ({ data: { results: mocks.searchResults } }),
}));
vi.mock('@/lib/api', () => ({
  chatsApi: {
    remove: vi.fn(),
    update: vi.fn(),
    export: vi.fn(),
    import: vi.fn(),
    purge: vi.fn(),
    clear: vi.fn(),
  },
  projectsApi: { list: vi.fn(async () => ({ projects: mocks.projects })) },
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

function conversation(
  id: string,
  partial: Partial<Conversation> = {},
): Conversation {
  return {
    id,
    title: id,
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
    ...partial,
  };
}

function project(id: string, name: string, folder: string | null): Project {
  return {
    id,
    name,
    description: '',
    knowledge_base_id: null,
    working_folder: folder,
    memory_scope: `project:${id}`,
    conversation_count: null,
    created_at: 1,
    updated_at: 1,
  };
}

describe('ChatSidebarList project tree and unified scroll region', () => {
  let container: HTMLDivElement | null = null;
  let root: Root | null = null;
  let client: QueryClient | null = null;

  const renderList = async (props: Partial<Parameters<typeof ChatSidebarList>[0]> = {}) => {
    const onNewInProject = vi.fn();
    const onSelect = vi.fn();
    await act(async () => {
      root?.render(
        createElement(
          QueryClientProvider,
          { client: client! },
          createElement(ChatSidebarList, {
            activeId: null,
            onSelect,
            onNew: () => {},
            onNewInProject,
            ...props,
          }),
        ),
      );
    });
    // React Query settles the projects query on its own microtask/macrotask.
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    return { onNewInProject, onSelect };
  };

  beforeEach(() => {
    mocks.projects = [
      project('proj_1', 'aimisi', 'D:\\aimisi'),
      project('proj_2', 'empty', null),
    ];
    mocks.conversations = [
      conversation('c_proj_pinned', { project_id: 'proj_1', pinned: true, updated_at: 9 }),
      conversation('c_proj', { project_id: 'proj_1', updated_at: 8, tool_root: 'D:\\aimisi' }),
      conversation('c_plain_pinned', { pinned: true, updated_at: 7 }),
      conversation('c_plain', { updated_at: 6 }),
      // A chat whose project was deleted must stay reachable in the plain list.
      conversation('c_orphan', { project_id: 'proj_gone', updated_at: 5 }),
    ];
    mocks.searchResults = [];
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  });

  afterEach(() => {
    act(() => root?.unmount());
    container?.remove();
    container = null;
    root = null;
    client = null;
    mocks.searchResults = [];
  });

  it('nests project chats under a two-line project node and keeps the plain list free of them', async () => {
    await renderList({ activeId: 'c_proj' });

    const proj1 = document.querySelector('[data-testid="project-group-proj_1"]')!;
    expect(proj1.querySelector('[data-testid="conversation-c_proj"]')).not.toBeNull();
    expect(proj1.querySelector('[data-testid="conversation-c_proj_pinned"]')).not.toBeNull();
    expect(proj1.querySelector('[data-testid="conversation-c_plain"]')).toBeNull();

    // The group toggle is the semantic tree label: folder, name, count and the
    // working folder belong to it, so clicking any of them expands/collapses.
    const toggle = proj1.querySelector('[data-testid="project-toggle-proj_1"]') as HTMLButtonElement;
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
    expect(toggle.getAttribute('aria-controls')).toBe('project-conversations-proj_1');
    expect(toggle.textContent).toContain('aimisi');
    expect(toggle.textContent).toContain('2');
    // Working folder is shown on the row, not only in a tooltip, on its own muted
    // line (not styled like the project name).
    const folderLabel = proj1.querySelector('[data-testid="project-folder-label-proj_1"]')!;
    expect(folderLabel.textContent).toBe('D:\\aimisi');
    expect(folderLabel.getAttribute('title')).toBe('D:\\aimisi');
    expect(folderLabel.className).toContain('truncate');
    expect(folderLabel.className).toContain('text-[var(--text-tertiary)]');
    expect(folderLabel.className).not.toContain('font-medium');
    expect(
      document.querySelector('[data-testid="project-folder-label-proj_2"]')?.textContent,
    ).toBe(translate('chat.projectFolderNone'));

    // The nested list is indented with a quiet guide line and reuses the same
    // conversation row renderer as the plain list.
    const nested = proj1.querySelector('[data-testid="project-conversations-proj_1"] ul')!;
    expect(nested.className).toContain('border-s');
    expect(nested.className).toContain('border-[var(--border)]');
    expect(
      nested.querySelector('[data-testid="conversation-c_proj"]')?.className,
    ).toContain('h-7');

    // The active project chat is highlighted inside its nesting.
    const active = document.querySelector('[data-testid="conversation-c_proj"]')!;
    expect(active.getAttribute('aria-current')).toBe('true');
    expect(active.className).toContain('bg-[var(--selected)]');

    // Pinned project chat stays inside the project group, not the pinned section.
    const pinnedSection = document.querySelector('[data-testid="conversation-group-__pinned"]');
    expect(pinnedSection?.textContent).toContain('c_plain_pinned');
    expect(pinnedSection?.querySelector('[data-testid="conversation-c_proj_pinned"]')).toBeNull();

    // Plain section: ungrouped + orphan, never project members.
    const ungrouped = document.querySelector('[data-testid="conversation-group-__ungrouped"]');
    expect(ungrouped?.querySelector('[data-testid="conversation-c_plain"]')).not.toBeNull();
    expect(ungrouped?.querySelector('[data-testid="conversation-c_orphan"]')).not.toBeNull();
    expect(ungrouped?.querySelector('[data-testid="conversation-c_proj"]')).toBeNull();
    expect(
      document.querySelector('[data-testid="project-group-proj_1"] [data-testid="conversation-c_plain"]'),
    ).toBeNull();

    // Empty project is visible as a row and says it has no chats.
    expect(document.querySelector('[data-testid="project-row-proj_2"]')).not.toBeNull();
    expect(
      document.querySelector('[data-testid="project-conversations-proj_2"]')?.textContent,
    ).toContain(translate('chat.projectNoChats'));
  });

  it('keeps project management behind one hover/focus menu and reachable by keyboard', async () => {
    await renderList();

    // The frequent action (new chat in project) stays on the row; the three
    // management actions live in a portal that only mounts when opened.
    const actions = document
      .querySelector('[data-testid="project-row-proj_1"] > div:last-child') as HTMLElement;
    expect(actions.className).toContain('opacity-0');
    expect(actions.className).toContain('group-hover/projrow:opacity-100');
    expect(actions.className).toContain('group-focus-within/projrow:opacity-100');
    expect(actions.className).toContain('[@media(hover:none)]:opacity-100');

    const newChat = document.querySelector('[data-testid="project-row-new-chat-proj_1"]') as HTMLButtonElement;
    expect(newChat.tagName).toBe('BUTTON');
    expect(newChat.getAttribute('aria-label')).toContain('aimisi');
    expect(newChat.tabIndex).toBe(0);

    const menuTrigger = document.querySelector('[data-testid="project-menu-proj_1"]') as HTMLButtonElement;
    expect(menuTrigger.tagName).toBe('BUTTON');
    expect(menuTrigger.getAttribute('aria-haspopup')).toBe('menu');
    expect(menuTrigger.getAttribute('aria-expanded')).toBe('false');
    expect(menuTrigger.tabIndex).toBe(0);
    expect(menuTrigger.getAttribute('aria-label')).toBe(translate('chat.projectActions'));

    // Closed: no management entries in the DOM.
    expect(document.querySelector('[data-testid="project-rename-proj_1"]')).toBeNull();
    expect(document.querySelector('[data-testid="project-delete-proj_1"]')).toBeNull();
    expect(document.querySelector('[data-testid="project-folder-proj_1"]')).toBeNull();

    await act(async () => {
      menuTrigger.click();
    });
    expect(menuTrigger.getAttribute('aria-expanded')).toBe('true');
    const menu = document.querySelector('[role="menu"][aria-label="' + translate('chat.projectActions') + '"]');
    expect(menu).not.toBeNull();
    // Portalled to <body> so the scrolling list cannot clip it.
    expect(menu?.parentElement).toBe(document.body);
    expect(menu?.querySelector('[data-testid="project-folder-proj_1"]')).not.toBeNull();
    expect(menu?.querySelector('[data-testid="project-rename-proj_1"]')).not.toBeNull();
    expect(menu?.querySelector('[data-testid="project-delete-proj_1"]')).not.toBeNull();

    // Escape closes the menu and returns focus to its trigger.
    await act(async () => {
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    });
    expect(menuTrigger.getAttribute('aria-expanded')).toBe('false');
    expect(document.querySelector('[data-testid="project-rename-proj_1"]')).toBeNull();
    expect(document.activeElement).toBe(menuTrigger);

    // Choosing "rename" closes the menu and puts the inline field on the row.
    await act(async () => {
      menuTrigger.click();
    });
    await act(async () => {
      (document.querySelector('[data-testid="project-rename-proj_1"]') as HTMLButtonElement).click();
    });
    expect(document.querySelector('[data-testid="project-rename-proj_1"]')).toBeNull();
    const renameInput = document.querySelector(
      'input[aria-label="' + translate('chat.projectRename') + '"]',
    );
    expect(renameInput).not.toBeNull();
  });

  it('toggles a project, auto-expands a newly active project chat and starts a chat from the row', async () => {
    await renderList({ activeId: null });
    const toggle = document.querySelector('[data-testid="project-toggle-proj_1"]') as HTMLButtonElement;
    expect(toggle.getAttribute('aria-expanded')).toBe('true');

    await act(async () => {
      toggle.click();
    });
    expect(
      document.querySelector('[data-testid="project-conversations-proj_1"]'),
    ).toBeNull();
    // Collapsing must not lose its chats — they are hidden, not dropped.
    expect(document.querySelector('[data-testid="conversation-c_proj"]')).toBeNull();

    // A new conversation created as active in that folded project re-expands it.
    mocks.conversations = [
      ...mocks.conversations,
      conversation('c_new', { project_id: 'proj_1', updated_at: 99 }),
    ];
    const { onNewInProject } = await renderList({ activeId: 'c_new' });
    const nested = document.querySelector('[data-testid="project-conversations-proj_1"]');
    expect(nested).not.toBeNull();
    const row = nested?.querySelector('[data-testid="conversation-c_new"]');
    expect(row?.getAttribute('aria-current')).toBe('true');
    expect(row?.className).toContain('bg-[var(--selected)]');

    // The project "+" asks the page to create a chat in *that* project and does
    // not also toggle the row (the row's click handler ignores buttons).
    await act(async () => {
      (
        document.querySelector('[data-testid="project-row-new-chat-proj_1"]') as HTMLButtonElement
      ).click();
    });
    expect(onNewInProject).toHaveBeenCalledWith('proj_1');
    expect(document.querySelector('[data-testid="project-conversations-proj_1"]')).not.toBeNull();
    // And its accessible name names the project, not a bare icon.
    expect(
      document
        .querySelector('[data-testid="project-row-new-chat-proj_1"]')
        ?.getAttribute('aria-label'),
    ).toContain('aimisi');

    // Clicking the row body (outside its controls) is the alternative pointer
    // path for folding, and the toggle reports the new state.
    const rowBody = document.querySelector('[data-testid="project-row-proj_1"]') as HTMLElement;
    await act(async () => {
      rowBody.click();
    });
    expect(
      document.querySelector('[data-testid="project-toggle-proj_1"]')?.getAttribute('aria-expanded'),
    ).toBe('false');
  });

  it('keeps projects and conversations in one scroll region with no nested scrollers', async () => {
    // 15 projects and 80 conversations with a mix of project/plain memberships.
    mocks.projects = Array.from({ length: 15 }, (_, index) =>
      project(`proj_${index}`, `p${index}`, `D:\\work\\p${index}`),
    );
    mocks.conversations = Array.from({ length: 80 }, (_, index) =>
      conversation(`c_${index}`, {
        project_id: index % 4 === 0 ? `proj_${index % 15}` : null,
        pinned: index % 13 === 0,
        updated_at: 1000 - index,
      }),
    );
    await renderList();

    const listRoot = document.querySelector('[data-testid="chat-sidebar-list"]')!;
    expect(listRoot.className).toContain('h-full');
    expect(listRoot.className).toContain('min-h-0');
    expect(listRoot.className).toContain('flex-col');

    // Exactly one scrollable region, and it owns the bounded height.
    const scroller = document.querySelector('[data-testid="sidebar-scroll"]') as HTMLElement;
    expect(scroller).not.toBeNull();
    expect(scroller.className).toContain('sidebar-scroll');
    expect(scroller.className).toContain('min-h-0');
    expect(scroller.className).toContain('flex-1');
    expect(scroller.className).toContain('overflow-y-auto');
    expect(scroller.getAttribute('tabindex')).toBe('0');
    expect(scroller.getAttribute('role')).toBe('region');
    expect(scroller.getAttribute('aria-label')).toBe(translate('chat.sidebarRegion'));
    expect(listRoot.querySelectorAll('.sidebar-scroll').length).toBe(1);
    expect(listRoot.querySelectorAll('.overflow-y-auto').length).toBe(1);

    const projectList = document.querySelector('[data-testid="project-list"]') as HTMLElement;
    const conversationList = document.querySelector(
      '[data-testid="conversation-list"]',
    ) as HTMLElement;
    expect(scroller.contains(projectList)).toBe(true);
    expect(scroller.contains(conversationList)).toBe(true);
    // Semantic sections only — they must not scroll on their own.
    expect(projectList.className).not.toContain('overflow-y-auto');
    expect(projectList.className).not.toContain('sidebar-scroll');
    expect(projectList.style.maxHeight).toBe('');
    expect(conversationList.className).not.toContain('overflow-y-auto');
    expect(conversationList.className).not.toContain('sidebar-scroll');
    expect(projectList.getAttribute('tabindex')).toBeNull();
    expect(conversationList.getAttribute('tabindex')).toBeNull();

    // Every project and every conversation is rendered (scrolling, not pagination).
    expect(
      projectList.querySelectorAll('[data-testid^="project-group-proj_"]').length,
    ).toBe(15);
    expect(document.querySelectorAll('[data-testid^="conversation-c_"]').length).toBe(80);
    expect(projectList.querySelectorAll('[data-testid^="conversation-c_"]').length).toBe(20);
    expect(conversationList.querySelectorAll('[data-testid^="conversation-c_"]').length).toBe(60);

    // Search and list-level actions stay outside the scroller; the two headings
    // and the "create project" action live inside it as sticky group headers.
    const search = document.querySelector(
      'input[aria-label="' + translate('chat.searchConversations') + '"]',
    );
    expect(search).not.toBeNull();
    expect(scroller.contains(search!)).toBe(false);
    const newChat = document.querySelector('[data-testid="conversation-new"]') as HTMLElement;
    const listMenu = document.querySelector('[data-testid="conversation-menu"]') as HTMLElement;
    expect(newChat).not.toBeNull();
    expect(listMenu).not.toBeNull();
    expect(scroller.contains(newChat)).toBe(false);
    expect(scroller.contains(listMenu)).toBe(false);
    expect(newChat.closest('[data-testid="chat-sidebar-list"]')).toBe(listRoot);
    expect(listMenu.closest('[data-testid="chat-sidebar-list"]')).toBe(listRoot);

    const projectsHeading = Array.from(document.querySelectorAll('h2')).find(
      (node) => node.textContent === translate('chat.projects'),
    );
    const conversationsHeading = Array.from(document.querySelectorAll('h2')).find(
      (node) => node.textContent === translate('chat.conversations'),
    );
    expect(projectsHeading).toBeTruthy();
    expect(conversationsHeading).toBeTruthy();
    expect(scroller.contains(projectsHeading!)).toBe(true);
    expect(scroller.contains(conversationsHeading!)).toBe(true);
    expect(projectsHeading!.closest('.sidebar-sticky')).not.toBeNull();
    expect(conversationsHeading!.closest('.sidebar-sticky')).not.toBeNull();
    expect(
      scroller.contains(document.querySelector('[data-testid="project-create-open"]')!),
    ).toBe(true);

    // The scrollbar styling and sticky-heading rule are token-driven.
    const css = readFileSync(resolve(__dirname, '..', 'src', 'styles', 'app.css'), 'utf-8');
    expect(css).toMatch(/\.sidebar-scroll\s*\{[^}]*scrollbar-color:\s*var\(--border-control\)/);
    expect(css).toMatch(/\.sidebar-scroll::-webkit-scrollbar-thumb\s*\{[^}]*var\(--border-control\)/);
    expect(css).toMatch(/\.sidebar-sticky\s*\{[^}]*position:\s*sticky/);
    expect(css).toMatch(/\.sidebar-sticky\s*\{[^}]*background-color:\s*var\(--panel\)/);
  });

  it('replaces the one list with search results while keeping the scroll region and focus', async () => {
    mocks.searchResults = [
      {
        conversation_id: 'c_plain',
        match_type: 'title',
        title: 'c_plain',
        snippet: 'a matching phrase',
      },
    ];
    await renderList();
    const scrollerBefore = document.querySelector('[data-testid="sidebar-scroll"]');
    const input = document.querySelector(
      'input[data-testid="conversation-search"]',
    ) as HTMLInputElement;
    input.focus();
    expect(document.activeElement).toBe(input);
    expect(document.querySelector('[data-testid="project-list"]')).not.toBeNull();

    // React tracks the value through its own setter, so drive the native one.
    const setValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!;
    await act(async () => {
      setValue.call(input, 'matching');
      input.dispatchEvent(new Event('input', { bubbles: true }));
    });

    // The very same input node stays focused while the list re-renders; the
    // scroller node is not remounted either (one stable scroll position).
    expect(document.activeElement).toBe(input);
    expect(document.querySelector('input[data-testid="conversation-search"]')).toBe(input);
    expect(document.querySelector('[data-testid="sidebar-scroll"]')).toBe(scrollerBefore);
    // Search mode shows only results: no project tree behind them.
    expect(document.querySelector('[data-testid="project-list"]')).toBeNull();
    const results = document.querySelector('[data-testid="conversation-list"]')!;
    expect(results.textContent).toContain('a matching phrase');
    const heading = Array.from(document.querySelectorAll('h2')).find(
      (node) => node.textContent === translate('chat.searchResults'),
    );
    expect(heading).toBeTruthy();
    expect(heading!.closest('.sidebar-sticky')).not.toBeNull();
    expect(scrollerBefore!.contains(heading!)).toBe(true);

    // Only the plain conversation row for that hit is rendered (not its full
    // project context), and clicking it selects the conversation.
    const resultButton = results.querySelector('button')!;
    const { onSelect } = await renderList({ activeId: 'c_plain' });
    await act(async () => {
      resultButton.click();
    });
    expect(onSelect).toHaveBeenCalledWith('c_plain');

    // Clearing the query restores the project tree in the same scroller.
    await act(async () => {
      setValue.call(input, '');
      input.dispatchEvent(new Event('input', { bubbles: true }));
    });
    expect(document.querySelector('[data-testid="project-list"]')).not.toBeNull();
    expect(document.activeElement).toBe(input);
  });

  it('invalidates search caches and tells the page when the active chat is deleted or cleared', async () => {
    mocks.conversations = [
      conversation('c_plain', { updated_at: 6 }),
      conversation('c_other', { updated_at: 5 }),
    ];
    const onActiveRemoved = vi.fn();
    const onAllRemoved = vi.fn();
    await renderList({ activeId: 'c_plain', onActiveRemoved, onAllRemoved });
    // Seed the caches the old `['chats','list']` invalidation never matched.
    const keys = [
      ['chats', 'search', 'pin'],
      ['chats', 'search', 'delete'],
      ['chats', 'search', 'clear'],
    ] as const;
    for (const key of keys) client!.setQueryData(key, { results: [] });

    vi.mocked(chatsApi.update).mockResolvedValue({} as never);
    vi.mocked(chatsApi.remove).mockResolvedValue({} as never);
    vi.mocked(chatsApi.clear).mockResolvedValue({ deleted: 2 } as never);
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    const row = () => document.querySelector('[data-testid="conversation-c_plain"]')!.closest('li')!;

    // Pin: the search query is invalidated with the domain prefix.
    await act(async () => {
      (row().querySelector(`button[aria-label="${translate('chat.pinned')}"]`) as HTMLButtonElement).click();
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    expect(client!.getQueryState(keys[0])?.isInvalidated).toBe(true);

    // Delete the active conversation: callback fires and search refreshes.
    await act(async () => {
      (row().querySelector(`button[aria-label="${translate('common.delete')}"]`) as HTMLButtonElement).click();
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    expect(client!.getQueryState(keys[1])?.isInvalidated).toBe(true);
    expect(onActiveRemoved).toHaveBeenCalledWith('c_plain');

    // Clear all: both callbacks fire and the search cache refreshes again.
    await act(async () => {
      (document.querySelector('[data-testid="conversation-menu"]') as HTMLButtonElement).click();
    });
    const clearButton = Array.from(document.querySelectorAll('button')).find(
      (button) => button.textContent?.trim() === translate('chat.purgeAll'),
    );
    expect(clearButton).toBeTruthy();
    await act(async () => {
      clearButton!.click();
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    expect(client!.getQueryState(keys[2])?.isInvalidated).toBe(true);
    expect(onAllRemoved).toHaveBeenCalled();
    confirm.mockRestore();
  });
});
