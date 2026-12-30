import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { applyNavOrder, NAV_GROUPS } from '@/app/navigation';
import { EN_US } from '@/lib/i18n/en-US';
import { ZH_CN } from '@/lib/i18n/zh-CN';
import { EN_US_EXTRA, ZH_CN_EXTRA } from '@/lib/i18n/extra';
import { translate } from '@/lib/i18n';
import { Markdown } from '@/components/chat/Markdown';
import type { Conversation } from '@/lib/api/types';
import type { Project } from '@/lib/api';

const cssPath = resolve(__dirname, '..', 'src', 'styles', 'app.css');

const BASE_CONVERSATIONS: Conversation[] = [
  {
    id: 'conv_a',
    title: 'First conversation',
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
    id: 'conv_b',
    title: 'Second conversation',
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
    message_count: 1,
  },
];

const mocks = vi.hoisted(() => ({
  conversations: [] as Conversation[],
  projects: [
    {
      id: 'proj_empty',
      name: 'Empty project',
      working_folder: null,
      created_at: 1,
      updated_at: 1,
    },
  ] as Project[],
  projectsList: vi.fn(async (): Promise<{ projects: Project[] }> => ({ projects: [] })),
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
    purge: vi.fn(),
    clear: vi.fn(),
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

function mount(element: ReturnType<typeof createElement>) {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);
  act(() => root.render(element));
  return { container, root };
}

describe('Stage C3: primary navigation', () => {
  const items = NAV_GROUPS.flatMap((group) => group.items);

  it('keeps chat first with nav-chat test id and restores Tools / MCP in the main flow', () => {
    expect(items[0]?.id).toBe('chat');
    const ids = items.map((item) => item.id);
    expect(ids).toContain('tools');
    expect(ids.indexOf('tools')).toBeGreaterThan(ids.indexOf('knowledge'));
    expect(ids.indexOf('tools')).toBeLessThan(ids.indexOf('serving'));
    expect(items.find((item) => item.id === 'tools')?.labelKey).toBe('nav.tools');
    // Sidebar derives its test id from `nav-${item.id}`.
    expect(`nav-${items[0]?.id}`).toBe('nav-chat');
  });

  it('resolves nav.tools in both locales without extending the dictionaries', () => {
    const zh = { ...ZH_CN, ...ZH_CN_EXTRA };
    const en = { ...EN_US, ...EN_US_EXTRA };
    expect(zh['nav.tools']).toBeTruthy();
    expect(en['nav.tools']).toBeTruthy();
    expect(translate('nav.tools')).not.toBe('nav.tools');
  });

  it('keeps tools visible for users with an older saved nav order', () => {
    const reordered = applyNavOrder(NAV_GROUPS, ['serving', 'chat', 'knowledge']);
    expect(reordered.flatMap((group) => group.items).map((item) => item.id)).toContain('tools');
    expect(reordered[0]?.items[0]?.id).toBe('serving');
  });
});

describe('Stage C3: markdown typography and tables', () => {
  const css = readFileSync(cssPath, 'utf-8');

  it('scopes list markers and indentation to .markdown', () => {
    expect(css).toMatch(/\.markdown ul\s*\{[^}]*list-style-type:\s*disc/);
    expect(css).toMatch(/\.markdown ol\s*\{[^}]*list-style-type:\s*decimal/);
    expect(css).toMatch(/\.markdown ul ul\s*\{[^}]*list-style-type:\s*circle/);
    expect(css).toMatch(/padding-inline-start:\s*1\.5em/);
  });

  it('gives headings a distinct size hierarchy and prevents wide table clipping', () => {
    const h1 = css.match(/\.markdown h1\s*\{([^}]*)\}/)?.[1] ?? '';
    const h2 = css.match(/\.markdown h2\s*\{([^}]*)\}/)?.[1] ?? '';
    const h3 = css.match(/\.markdown h3\s*\{([^}]*)\}/)?.[1] ?? '';
    expect(h1).toContain('var(--text-2xl)');
    expect(h2).toContain('var(--text-xl)');
    expect(h3).toContain('var(--text-lg)');
    const table = [...css.matchAll(/\.markdown table\s*\{([^}]*)\}/g)].at(-1)?.[1] ?? '';
    expect(table).toContain('width: max-content');
    expect(table).toContain('min-width: 100%');
    // No new hardcoded colour literals in the markdown section.
    const section = css.split('/* ---------- Long-form markdown')[1]?.split('/* ---------- Code blocks')[0] ?? '';
    expect(section).not.toMatch(/#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(/);
  });

  it('renders list elements, one pre per code block, and a scrollable table frame', async () => {
    const view = mount(
      createElement(Markdown, {
        text: [
          '# Title',
          '- one',
          '- two',
          '',
          '1. first',
          '2. second',
          '',
          '| A | B |',
          '| - | - |',
          '| 1 | 2 |',
          '',
          '```ts',
          'const x: number = 1;',
          '```',
        ].join('\n'),
      }),
    );
    try {
      expect(view.container.querySelectorAll('.markdown ul > li').length).toBe(2);
      expect(view.container.querySelectorAll('.markdown ol > li').length).toBe(2);
      expect(view.container.querySelectorAll('[data-testid="table-frame"] table').length).toBe(1);
      for (let i = 0; i < 30; i += 1) {
        if (view.container.querySelector('.code-block__highlighted pre.shiki')) break;
        await act(async () => {
          await new Promise((resolve) => setTimeout(resolve, 50));
        });
      }
      const codeBlock = view.container.querySelector('[data-testid="code-block"]')!;
      expect(codeBlock.querySelectorAll('pre').length).toBe(1);
      expect(codeBlock.querySelectorAll('pre pre').length).toBe(0);
    } finally {
      act(() => view.root.unmount());
      view.container.remove();
    }
  });
});

describe('Stage C3: conversation sidebar list', () => {
  let container: HTMLDivElement | null = null;
  let root: Root | null = null;

  beforeEach(() => {
    mocks.conversations = BASE_CONVERSATIONS.map((item) => ({ ...item }));
    mocks.projectsList.mockResolvedValue({ projects: mocks.projects });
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

  /** `settle` advances timers appropriately for the real/fake timer mode. */
  const renderList = async (settle?: () => void | Promise<void>) => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    await act(async () => {
      root?.render(
        createElement(
          QueryClientProvider,
          { client },
          createElement(ChatSidebarList, {
            activeId: 'conv_a',
            onSelect: () => {},
            onNew: () => {},
            onNewInProject: () => {},
          }),
        ),
      );
    });
    // React Query batches notifications through a macrotask, so the projects
    // query needs one timer turn before its rows appear.
    if (settle) await act(settle);
    return client;
  };
  const settleReal = async () => {
    await new Promise((resolve) => setTimeout(resolve, 10));
  };

  it('does not duplicate the central hero guidance when there are no conversations', async () => {
    mocks.conversations = [];
    await renderList();
    expect(container?.textContent).not.toContain(translate('chat.noConversations'));
    expect(container?.textContent).not.toContain(translate('chat.emptyHint2'));
    // The header actions remain available.
    expect(document.querySelector('[data-testid="conversation-new"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="project-create-open"]')).not.toBeNull();
  });

  it('offers rename/delete on empty projects and keeps export menu out of row clipping', async () => {
    await renderList(settleReal);
    // Project management is collapsed behind one overflow trigger on the row:
    // open it before asserting that folder/rename/delete entries exist. Entries
    // keep their original test ids and are portalled to <body> like every menu.
    const projectMenu = document.querySelector(
      '[data-testid="project-menu-proj_empty"]',
    ) as HTMLButtonElement;
    expect(projectMenu).not.toBeNull();
    await act(async () => {
      projectMenu.click();
    });
    expect(document.querySelector('[data-testid="project-rename-proj_empty"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="project-delete-proj_empty"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="project-folder-proj_empty"]')).not.toBeNull();
    expect(document.querySelector('[role="menu"][aria-label="' + translate('chat.projectActions') + '"]')?.parentElement).toBe(document.body);
    await act(async () => {
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    });
    expect(document.querySelector('[data-testid="project-rename-proj_empty"]')).toBeNull();

    expect(document.querySelector('[data-testid="conversation-conv_a"]')).not.toBeNull();

    // One shared hover toolbar per row (no overlapping absolute islands).
    const row = document.querySelector('[data-testid="conversation-conv_a"]')!.closest('li')!;
    expect(row.querySelectorAll(':scope > div.absolute').length).toBe(1);

    await act(async () => {
      (document.querySelector('[data-testid="conversation-export-conv_a"]') as HTMLButtonElement).click();
    });
    const menu = document.querySelector('[role="menu"][aria-label="' + translate('chat.export') + '"]');
    expect(menu).not.toBeNull();
    // Portalled to body, not trapped inside the overflow-y-auto conversation list.
    expect(menu?.parentElement).toBe(document.body);
    expect(container?.contains(menu!)).toBe(false);
    expect(document.querySelector('[data-testid="conversation-export-json-conv_a"]')).not.toBeNull();
    expect(document.querySelector('[data-testid="conversation-export-md-conv_a"]')).not.toBeNull();
  });

  it('refreshes the list while a conversation is still waiting for its auto-title', async () => {
    mocks.conversations = [{ ...BASE_CONVERSATIONS[0]!, title: '' }];
    vi.useFakeTimers();
    try {
      const client = await renderList(() => {
        vi.advanceTimersByTime(10);
      });
      const invalidate = vi.spyOn(client, 'invalidateQueries');
      await act(async () => {
        vi.advanceTimersByTime(2500);
      });
      expect(invalidate).toHaveBeenCalledWith({ queryKey: ['chats'] });
    } finally {
      vi.useRealTimers();
    }
  });
});
