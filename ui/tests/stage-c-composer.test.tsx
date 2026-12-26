import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Composer } from '@/components/chat/Composer';
import {
  ComposerPills,
  FILE_CORE_PRESET_TOOLS,
  READ_ONLY_FILE_PRESET_TOOLS,
  WEB_PRESET_TOOLS,
  activeToolPreset,
} from '@/components/chat/ComposerPills';
import { EN_US_EXTRA, ZH_CN_EXTRA } from '@/lib/i18n/extra';
import { EN_US } from '@/lib/i18n/en-US';
import { ZH_CN } from '@/lib/i18n/zh-CN';
import { setLocale } from '@/lib/i18n';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const mocks = vi.hoisted(() => ({
  toolsApi: { catalog: vi.fn() },
  knowledgeApi: { list: vi.fn() },
  uiState: {
    locale: 'zh-CN',
    navigate: vi.fn(),
    openSettings: vi.fn(),
  },
}));

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>();
  return {
    ...actual,
    toolsApi: mocks.toolsApi,
    knowledgeApi: mocks.knowledgeApi,
  };
});
vi.mock('@/lib/stores/ui', () => ({
  useUiStore: Object.assign(
    (selector: (state: typeof mocks.uiState) => unknown) => selector(mocks.uiState),
    { getState: () => mocks.uiState },
  ),
}));

interface CatalogTool {
  name: string;
  summary: string;
  risk: string;
  approval: string;
  category: string;
  available: boolean;
  unavailable_reason: string | null;
}

function tool(
  name: string,
  overrides: Partial<CatalogTool> = {},
): CatalogTool {
  return {
    name,
    summary: name,
    risk: 'normal',
    approval: 'never',
    category: 'read',
    available: true,
    unavailable_reason: null,
    ...overrides,
  };
}

const CATALOG = {
  builtins: [
    tool('read_file'),
    tool('file_glob_search'),
    tool('grep_search'),
    tool('list_directory'),
    tool('get_file_info'),
    tool('write_file', { risk: 'write', approval: 'per_dial', category: 'write' }),
    tool('edit_file', { risk: 'write', approval: 'per_dial', category: 'write' }),
    tool('create_directory', { risk: 'write', approval: 'per_dial', category: 'write' }),
    tool('move_path', { risk: 'write', approval: 'per_dial', category: 'write' }),
    tool('run_command', { risk: 'command', approval: 'every_call', category: 'command' }),
    tool('kb_list'),
    tool('kb_search'),
    tool('kb_read'),
    tool('kb_manage', { risk: 'write' }),
    tool('mcp_resource_list', {
      available: false,
      unavailable_reason: 'MCP 未启用',
    }),
    tool('mcp_resource_read', {
      available: false,
      unavailable_reason: 'MCP 未启用',
    }),
    tool('web_search', {
      available: false,
      unavailable_reason: '联网搜索已在设置里关闭',
    }),
    tool('web_fetch', {
      available: false,
      unavailable_reason: '联网搜索已在设置里关闭',
    }),
  ],
  mcp_enabled: false,
  mcp_servers: [],
};

function pillsProps(overrides: Record<string, unknown> = {}) {
  return {
    disabled: false,
    params: {} as Record<string, unknown>,
    knowledgeBaseIds: [] as string[],
    onPatchParams: vi.fn(),
    onSetKnowledgeBases: vi.fn(),
    toolRoot: null as string | null,
    onChooseToolRoot: vi.fn(),
    onClearToolRoot: vi.fn(),
    webSearchAvailable: true,
    webSearchUnavailableReason: null as string | null,
    permissionLevel: 'request',
    onSetPermissionLevel: vi.fn(),
    ...overrides,
  };
}

function composerProps(overrides: Record<string, unknown> = {}) {
  return {
    value: 'hello',
    onValueChange: vi.fn(),
    onSend: vi.fn(),
    onStop: vi.fn(),
    streaming: false,
    supportsVision: false,
    modelLabel: 'Qwen3-8B',
    onOpenModel: vi.fn(),
    contextLabel: '上下文占用 12%',
    contextPercent: 12,
    statusStrip: createElement('div', { 'data-testid': 'status-strip' }, 'tools'),
    pills: createElement(
      ComposerPills,
      pillsProps({
        params: { web_search: true },
        webSearchAvailable: true,
        toolRoot: 'D:/work',
      }),
    ),
    ...overrides,
  };
}

const q = <T extends Element = HTMLElement>(testId: string): T => {
  const found = document.querySelector(`[data-testid="${testId}"]`);
  if (!found) throw new Error(`missing testid: ${testId}`);
  return found as T;
};

describe('Stage C2 — slim composer toolbar', () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    setLocale('zh-CN');
    mocks.uiState.locale = 'zh-CN';
    mocks.toolsApi.catalog.mockResolvedValue(CATALOG);
    mocks.knowledgeApi.list.mockResolvedValue({ bases: [] });
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
    vi.clearAllMocks();
  });

  it('keeps the real model trigger, permission badge and a single compact capability cluster', async () => {
    const props = composerProps();
    await act(async () => {
      root.render(createElement(Composer, props));
    });

    expect(container.querySelector('[data-variant]')?.getAttribute('data-variant')).toBe('docked');
    expect(q('status-strip')).toBeTruthy();
    const model = q<HTMLButtonElement>('composer-model');
    expect(model.textContent).toContain('Qwen3-8B');
    await act(async () => model.click());
    expect(props.onOpenModel).toHaveBeenCalledTimes(1);

    const pills = q('composer-pills');
    // Four capability buttons, never a crowd of separate labelled pills.
    expect(pills.querySelectorAll('button')).toHaveLength(4);
    expect(q('pill-permission')).toBeTruthy();
    expect(q('pill-tools')).toBeTruthy();
    expect(q('pill-knowledge')).toBeTruthy();
    expect(q('pill-web-search')).toBeTruthy();
    expect(q('composer-send')).toBeTruthy();
    expect(q('composer-web-chip')).toBeTruthy();
    expect(q('composer-web-chip').textContent).toContain('联网搜索');
  });

  it('preserves send/stop, sendKey, pasteThreshold and hero/variant semantics', async () => {
    const onSend = vi.fn();
    const onValueChange = vi.fn();
    const props = composerProps({ value: '', onSend, onValueChange, sendKey: 'ctrl-enter', pasteThreshold: 4 });
    await act(async () => {
      root.render(createElement(Composer, props));
    });
    expect(q('composer-send').hasAttribute('disabled')).toBe(true);

    const textarea = container.querySelector('textarea')!;
    await act(async () => {
      textarea.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }),
      );
    });
    // With ctrl-enter, a bare Enter must not send.
    expect(onSend).not.toHaveBeenCalled();

    await act(async () => {
      Object.defineProperty(textarea, 'selectionStart', { value: 0, configurable: true });
      Object.defineProperty(textarea, 'selectionEnd', { value: 0, configurable: true });
      textarea.focus();
      const paste = new Event('paste', { bubbles: true, cancelable: true });
      Object.defineProperty(paste, 'clipboardData', {
        value: { files: [], getData: () => 'a long pasted text' },
      });
      textarea.dispatchEvent(paste);
    });
    expect(container.querySelector('[aria-label="待发送附件"]')?.textContent).toContain('pasted-');

    await act(async () => {
      root.render(createElement(Composer, composerProps({ streaming: true, variant: 'hero' })));
    });
    expect(q('composer-stop')).toBeTruthy();
    expect(container.querySelector('[data-variant]')?.getAttribute('data-variant')).toBe('hero');
  });

  it('closes the web-search chip through the same params writer', async () => {
    const onPatchParams = vi.fn();
    await act(async () => {
      root.render(
        createElement(
          ComposerPills,
          pillsProps({
            params: { web_search: true },
            onPatchParams,
            webSearchAvailable: true,
          }),
        ),
      );
    });
    expect(q('composer-web-chip')).toBeTruthy();
    await act(async () => {
      q<HTMLButtonElement>('composer-web-chip-close').click();
    });
    expect(onPatchParams).toHaveBeenCalledWith({ web_search: false });
  });
});

describe('Stage C2 — advanced tool popover', () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    setLocale('zh-CN');
    mocks.uiState.locale = 'zh-CN';
    mocks.toolsApi.catalog.mockResolvedValue(CATALOG);
    mocks.knowledgeApi.list.mockResolvedValue({ bases: [] });
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    await act(async () => root.unmount());
    container.remove();
    vi.clearAllMocks();
  });

  async function openTools(props: Record<string, unknown> = {}) {
    await act(async () => {
      root.render(
        createElement(
          QueryClientProvider,
          { client: new QueryClient({ defaultOptions: { queries: { retry: false } } }) },
          createElement(ComposerPills, pillsProps(props)),
        ),
      );
    });
    await act(async () => {
      q<HTMLButtonElement>('pill-tools').click();
    });
    // React Query notifies subscribers on a 0ms batch timer.
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }

  it('puts the directory selector and search box above the four scenario presets', async () => {
    await openTools({ toolRoot: 'D:/work' });
    await act(async () => undefined);

    const rootBar = q('pill-tool-root');
    const filter = q<HTMLInputElement>('pill-tools-filter');
    const presets = q('pill-tool-presets');
    expect(rootBar.textContent).toContain('D:/work');
    expect(q('pill-choose-tool-root')).toBeTruthy();
    expect(q('pill-clear-tool-root')).toBeTruthy();
    // DOM order: directory selector → search → presets → tool list.
    expect(
      rootBar.compareDocumentPosition(filter) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(
      filter.compareDocumentPosition(presets) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(
      presets.compareDocumentPosition(q('pill-tools-panel')) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();

    expect(q('pill-tool-preset-chat-only')).toBeTruthy();
    expect(q('pill-tool-preset-read-only')).toBeTruthy();
    expect(q('pill-tool-preset-web')).toBeTruthy();
    expect(q('pill-tool-preset-file-core')).toBeTruthy();
    expect(q('pill-tool-preset-smart')).toBeTruthy();
    expect(q('pill-tool-preset-desc').textContent?.length).toBeGreaterThan(0);
    expect(q('pill-tools-all')).toBeTruthy();
  });

  it('writes the four scenario presets and keeps smart/master semantics', async () => {
    const onPatchParams = vi.fn();
    await openTools({ onPatchParams, toolRoot: 'D:/work' });

    const clickPreset = async (id: string) => {
      await act(async () => q<HTMLButtonElement>(id).click());
    };
    await clickPreset('pill-tool-preset-chat-only');
    expect(onPatchParams).toHaveBeenLastCalledWith({ enabled_tools: [] });
    expect(activeToolPreset({ enabled_tools: [] })).toBe('chat-only');

    await clickPreset('pill-tool-preset-read-only');
    expect(onPatchParams).toHaveBeenLastCalledWith({
      enabled_tools: [...READ_ONLY_FILE_PRESET_TOOLS],
    });
    expect(activeToolPreset({ enabled_tools: [...READ_ONLY_FILE_PRESET_TOOLS] })).toBe(
      'read-only-files',
    );

    await clickPreset('pill-tool-preset-web');
    expect(onPatchParams).toHaveBeenLastCalledWith({ enabled_tools: [...WEB_PRESET_TOOLS] });
    expect(activeToolPreset({ enabled_tools: [...WEB_PRESET_TOOLS] })).toBe('web');

    await clickPreset('pill-tool-preset-file-core');
    expect(onPatchParams).toHaveBeenLastCalledWith({ enabled_tools: [...FILE_CORE_PRESET_TOOLS] });
    expect(activeToolPreset({ enabled_tools: [...FILE_CORE_PRESET_TOOLS] })).toBe('file-core');

    await clickPreset('pill-tool-preset-smart');
    expect(onPatchParams).toHaveBeenLastCalledWith({ enabled_tools: null });
    expect(activeToolPreset({ enabled_tools: null })).toBe('smart');
  });

  it('renders Chinese names with one-line descriptions, grouped sections and no blue check on disabled rows', async () => {
    await openTools({ toolRoot: null });

    const panel = q('pill-tools-panel');
    const readFile = q<HTMLInputElement>('pill-tool-read_file');
    expect(readFile.disabled).toBe(true);
    expect(readFile.checked).toBe(false);
    expect(panel.textContent).toContain('读取文件');
    expect(panel.textContent).toContain('读取授权目录内的文本文件内容');
    expect(panel.textContent).toContain('文件读取与查找');

    const kbList = q<HTMLInputElement>('pill-tool-kb_list');
    expect(kbList.disabled).toBe(false);
    expect(kbList.checked).toBe(true);
    expect(kbList.className).toContain('accent-[var(--accent)]');
    expect(readFile.className).not.toContain('accent-[var(--accent)]');
  });

  it('lists unavailable tools and unbound KB / MCP-off reasons in a separate group', async () => {
    await openTools({ toolRoot: 'D:/work', knowledgeBaseIds: [] });

    const unavailable = q('pill-tools-unavailable');
    expect(unavailable.textContent).toContain('当前不可用');
    expect(unavailable.textContent).toContain('还没有知识库');
    expect(unavailable.textContent).toContain('MCP 未启用');
    expect(unavailable.textContent).toContain('联网搜索已在设置里关闭');
    const webFetch = q<HTMLInputElement>('pill-tool-web_fetch');
    expect(webFetch.disabled).toBe(true);
    expect(webFetch.checked).toBe(false);
    expect(unavailable.contains(webFetch)).toBe(true);

    // Search filters across available and unavailable rows alike.
    const filter = q<HTMLInputElement>('pill-tools-filter');
    const setValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
    await act(async () => {
      setValue?.call(filter, 'web_fetch');
      filter.dispatchEvent(new Event('input', { bubbles: true }));
    });
    expect(q('pill-tool-web_fetch')).toBeTruthy();
    expect(document.querySelector('[data-testid="pill-tool-read_file"]')).toBeNull();
  });

  it('uses only i18n keys present in both dictionaries', () => {
    const dict = { ...ZH_CN, ...EN_US, ...ZH_CN_EXTRA, ...EN_US_EXTRA };
    expect(Object.keys(ZH_CN_EXTRA).sort()).toEqual(Object.keys(EN_US_EXTRA).sort());
    // Sanity-check the reused keys this component relies on.
    for (const key of [
      'chat.toolPresetChatOnly',
      'chat.toolFriendlyWebSearch',
      'agent.risk.normal',
      'tools.groupFiles',
      'chat.toolPresetSmart',
      'chat.toolPresetTitle',
      'chat.pillKnowledgeEmpty',
      'chat.pillMcpDisabled',
      'tools.unavailable',
      'agent.folder',
    ]) {
      expect(dict[key], key).toBeTruthy();
    }
  });
});
