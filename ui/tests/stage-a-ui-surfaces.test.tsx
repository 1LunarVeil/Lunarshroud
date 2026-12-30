import { act, useEffect } from 'react';
import { createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { existsSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  BUILTIN_TOOL_NAMES,
  TOOL_GROUP_LABEL_KEYS,
  TOOL_GROUP_ORDER,
  TOOL_LABELS,
  toolDisplay,
  toolPackDescription,
  toolUnavailableText,
} from '@/features/tools/toolLabels';
import { toolPopoverGate } from '@/components/chat/ComposerPills';
import {
  buildSchedule,
  toLocalDatetimeInput,
} from '@/features/settings/tabs/ScheduledTasksTab';
import {
  ConfigDraftCacheContext,
  changedConfigKeys,
  isConfigDraftDirty,
  useConfigForm,
  type ConfigDraftCache,
} from '@/features/settings/useConfigForm';
import { Markdown } from '@/components/chat/Markdown';
import { CommandPalette } from '@/app/CommandPalette';
import { KnowledgePage } from '@/features/knowledge/KnowledgePage';
import { useUiStore } from '@/lib/stores/ui';
import { systemApi } from '@/lib/api';
import { translate } from '@/lib/i18n';
import type { AppConfig } from '@/lib/api/types';
import type { Schedule as TypesSchedule, ScheduledTask } from '@/lib/api/types';

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>();
  return {
    ...actual,
    systemApi: {
      ...actual.systemApi,
      getConfig: vi.fn(),
      updateConfig: vi.fn(),
    },
    knowledgeApi: {
      ...actual.knowledgeApi,
      list: vi.fn(async () => ({ bases: [] })),
      detail: vi.fn(),
      create: vi.fn(),
    },
  };
});

vi.mock('@/lib/api/client', () => ({
  pickPath: vi.fn(async () => null),
}));

vi.mock('@/features/knowledge/KnowledgeSettings', () => ({
  KnowledgeSettings: () => null,
  KnowledgeServices: () => null,
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const EXPECTED_24 = [
  'read_file',
  'file_glob_search',
  'grep_search',
  'list_directory',
  'get_file_info',
  'write_file',
  'edit_file',
  'create_directory',
  'move_path',
  'run_command',
  'sequential_thinking',
  'plan_write',
  'sub_agent',
  'memory_read_notes',
  'memory_add_note',
  'memory_remove_note',
  'kb_list',
  'kb_search',
  'kb_read',
  'kb_manage',
  'mcp_resource_list',
  'mcp_resource_read',
  'web_search',
  'web_fetch',
];

const patchPath = resolve(process.cwd(), '../../audit-reports/i18n-patch-A4.json');
const cssPath = resolve(process.cwd(), 'src/styles/app.css');

function makeQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
}

let container: HTMLDivElement | null = null;
let root: Root | null = null;

function mount(node: React.ReactNode): HTMLDivElement {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => {
    root!.render(node);
  });
  return container;
}

beforeEach(() => {
  act(() => {
    useUiStore.getState().setLocale('zh-CN');
    useUiStore.getState().setCommandPaletteOpen(false);
  });
});

afterEach(() => {
  act(() => {
    root?.unmount();
    useUiStore.getState().setCommandPaletteOpen(false);
    useUiStore.getState().setLocale('zh-CN');
  });
  root = null;
  container?.remove();
  container = null;
  vi.clearAllMocks();
});

describe('toolLabels bilingual metadata', () => {
  it('covers the exact 24 backend built-in tools with non-empty zh/en names and descriptions', () => {
    expect([...BUILTIN_TOOL_NAMES].sort()).toEqual([...EXPECTED_24].sort());
    expect(Object.keys(TOOL_LABELS).sort()).toEqual([...EXPECTED_24].sort());
    for (const name of BUILTIN_TOOL_NAMES) {
      const meta = TOOL_LABELS[name]!;
      expect(meta, name).toBeTruthy();
      expect(meta.nameZh.length).toBeGreaterThan(0);
      expect(meta.nameEn.length).toBeGreaterThan(0);
      expect(meta.descZh.length).toBeGreaterThan(0);
      expect(meta.descEn.length).toBeGreaterThan(0);
      expect(meta.nameZh).not.toBe(meta.nameEn);
      expect(TOOL_GROUP_ORDER).toContain(meta.group);
    }
  });

  it('localises toolDisplay by locale and falls back for dynamic MCP tools', () => {
    const zh = toolDisplay('web_search', 'zh-CN');
    const en = toolDisplay('web_search', 'en-US');
    expect(zh.name).toBe(TOOL_LABELS.web_search!.nameZh);
    expect(en.name).toBe(TOOL_LABELS.web_search!.nameEn);
    expect(en.desc).toBe(TOOL_LABELS.web_search!.descEn);

    const dynamic = toolDisplay('mcp__fs__read', 'en-US');
    expect(dynamic.known).toBe(false);
    expect(dynamic.name).toBe('mcp__fs__read');
  });

  it('localises known unavailable reasons and bundled pack descriptions in English', () => {
    expect(toolUnavailableText('MCP 未启用', 'zh-CN')).toBe('MCP 未启用');
    const enReasons = [
      'MCP 未启用',
      '没有启用的 MCP 服务器',
      '联网搜索已在设置里关闭',
      '搜索服务商「Tavily」需要填写端点地址',
      '搜索服务商「Tavily」需要填写 API Key',
    ].map((r) => toolUnavailableText(r, 'en-US'));
    for (const text of enReasons) {
      expect(text).not.toMatch(/[一-鿿]/);
    }
    expect(toolUnavailableText('custom reason', 'en-US')).toBe('custom reason');
    for (const pack of ['bundle-folder', 'folder-inventory', 'sha256-manifest']) {
      expect(toolPackDescription(pack, '中文描述', 'en-US')).not.toMatch(/[一-鿿]/);
      expect(toolPackDescription(pack, '中文描述', 'zh-CN')).toBe('中文描述');
    }
  });
});

describe('external i18n patch file', () => {
  it('has matching zh/en key sets and contains every new UI key', () => {
    // Once lead merges the patch into extra.ts the external file may be removed.
    if (!existsSync(patchPath)) return;
    const patch = JSON.parse(readFileSync(patchPath, 'utf-8')) as {
      zh: Record<string, string>;
      en: Record<string, string>;
    };
    expect(Object.keys(patch.zh).sort()).toEqual(Object.keys(patch.en).sort());
    for (const group of Object.values(TOOL_GROUP_LABEL_KEYS)) {
      expect(patch.zh[group]).toBeTruthy();
      expect(patch.en[group]).toBeTruthy();
    }
    for (const key of [
      'chat.pillToolsNeedRootAbove',
      'chat.pillToolsUsableCount',
      'chat.pillToolsFilterPlaceholder',
      'chat.pillToolsNoMatch',
      'chat.attachAudioUnsupported',
      'knowledge.noDocumentsUseFolder',
      'settings.scheduleRunAt',
      'settings.scheduleOnceRequired',
      'settings.scheduleOnceFuture',
    ]) {
      expect(patch.zh[key]).toBeTruthy();
      expect(patch.en[key]).toBeTruthy();
    }
  });
});

describe('toolPopoverGate root gating', () => {
  it('does not wrongly disable web_search, web_fetch or sub_agent without a root folder', () => {
    for (const name of ['web_search', 'web_fetch', 'sub_agent']) {
      expect(toolPopoverGate({ name, available: true }, false)).toEqual({
        disabled: false,
        needsRoot: false,
      });
    }
  });

  it('disables real root-gated tools without root and respects tool.available', () => {
    for (const name of ['read_file', 'write_file', 'run_command', 'kb_manage']) {
      expect(toolPopoverGate({ name, available: true }, false)).toEqual({
        disabled: true,
        needsRoot: true,
      });
      expect(toolPopoverGate({ name, available: true }, true)).toEqual({
        disabled: false,
        needsRoot: false,
      });
    }
    expect(toolPopoverGate({ name: 'web_search', available: false }, false).disabled).toBe(true);
  });
});

describe('Once scheduled-task run_at contract', () => {
  it('builds run_at epoch ms from datetime-local and round-trips toLocalDatetimeInput', () => {
    const future = Math.ceil((Date.now() + 90 * 60 * 1000) / 60_000) * 60_000;
    const local = toLocalDatetimeInput(future);
    expect(local).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/);

    const schedule = buildSchedule({
      kind: 'once',
      hours: 1,
      at: '09:00',
      weekday: 1,
      runAtLocal: local,
    });
    // Excess property check: a fresh literal with run_at must be assignable to types.ts Schedule.
    const typed: TypesSchedule = { kind: 'once', run_at: future };
    const task: ScheduledTask = {
      id: 'task_1',
      name: 'Once',
      prompt: 'hi',
      schedule: typed,
      anchored_at: null,
      instance_id: null,
      model: null,
      model_key: null,
      enabled: true,
      next_run_at: future,
      created_at: 1,
      updated_at: 1,
      schedule_label: 'once',
    };
    expect(schedule.kind).toBe('once');
    expect((schedule as { run_at?: number }).run_at).toBe(future);
    expect(new Date(future).getTime()).toBe(new Date(local).getTime());
    expect(task.schedule).toEqual(typed);
  });
});

describe('settings draft cache and dirty tracking (P2-7)', () => {
  it('computes dirty only on real value differences and returns only changed keys', () => {
    const base = {
      launcher_port: 8080,
      launcher_host: 'a',
      paths: ['x', 'y'],
    } as unknown as AppConfig;
    const copy = { ...base, paths: ['x', 'y'] } as AppConfig & { paths: string[] };
    expect(isConfigDraftDirty(copy, base)).toBe(false);
    expect(changedConfigKeys(copy, base)).toEqual({});

    const edited = { ...copy, launcher_port: 9090 };
    expect(isConfigDraftDirty(edited, base)).toBe(true);
    expect(changedConfigKeys(edited, base)).toEqual({ launcher_port: 9090 });
  });

  it('keeps unsaved drafts across unmount/remount with a shared session cache and saves only diffs', async () => {
    const baseConfig = {
      launcher_port: 8080,
      launcher_host: 'alpha',
    } as unknown as AppConfig;
    vi.mocked(systemApi.getConfig).mockResolvedValue(baseConfig as never);
    vi.mocked(systemApi.updateConfig).mockImplementation(async (changes) =>
      ({
        ...baseConfig,
        ...changes,
      }) as never,
    );
    const cache: ConfigDraftCache = new Map();
    const client = makeQueryClient();
    const latest: Array<ReturnType<typeof useConfigForm>> = [];

    function Probe() {
      const form = useConfigForm('test-scope');
      useEffect(() => {
        latest.push(form);
      });
      return createElement('div', null, String(form.dirty));
    }

    const wrap = () =>
      createElement(
        QueryClientProvider,
        { client },
        createElement(
          ConfigDraftCacheContext.Provider,
          { value: cache },
          createElement(Probe),
        ),
      );

    mount(wrap());
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    latest.length = 0;

    // First mount: clean (not fake dirty from seeding), then patch one field.
    const probeRoot = root!;
    act(() => {
      probeRoot.unmount();
    });
    container!.remove();
    mount(wrap());
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    expect(latest.at(-1)!.dirty).toBe(false);

    act(() => {
      latest.at(-1)!.patch({ launcher_port: 9123 });
    });
    expect(latest.at(-1)!.dirty).toBe(true);

    act(() => {
      root!.unmount();
    });
    container!.remove();

    // Remount simulating switching back to the tab in the same SettingsSheet session.
    latest.length = 0;
    mount(wrap());
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    expect(latest.at(-1)!.draft?.launcher_port).toBe(9123);
    expect(latest.at(-1)!.dirty).toBe(true);

    await act(async () => {
      await latest.at(-1)!.save();
    });
    expect(systemApi.updateConfig).toHaveBeenCalledTimes(1);
    expect(systemApi.updateConfig).toHaveBeenCalledWith({ launcher_port: 9123 });
  });
});

describe('Markdown code blocks and list CSS', () => {
  it('mounts Shiki output in a div wrapper so there is only one <pre> per code block', async () => {
    const view = mount(
      createElement(Markdown, {
        text: '## Heading 2\n### Heading 3\n\n- item\n\n```ts\nconst x: number = 1;\n```\n',
      }),
    );
    let highlighted: Element | null = null;
    for (let i = 0; i < 60; i += 1) {
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 50));
      });
      highlighted = view.querySelector('.code-block__highlighted pre.shiki');
      if (highlighted) break;
    }
    expect(highlighted).not.toBeNull();
    const codeBlock = view.querySelector('[data-testid="code-block"]')!;
    expect(codeBlock.querySelectorAll('pre').length).toBe(1);
    expect(codeBlock.querySelectorAll('pre pre').length).toBe(0);
    expect(codeBlock.querySelector('button[aria-label="Wrap lines"], button[aria-label="Unwrap lines"]')).not.toBeNull();
    expect(codeBlock.querySelector(`button[title="${translate('chat.copyCode')}"]`)).not.toBeNull();
  });

  it('restores list markers in app.css using nested styles', () => {
    const css = readFileSync(cssPath, 'utf-8');
    expect(css).toMatch(/\.markdown ul\s*\{[^}]*list-style-type:\s*disc/);
    expect(css).toMatch(/\.markdown ol\s*\{[^}]*list-style-type:\s*decimal/);
    expect(css).toMatch(/\.markdown ul ul\s*\{[^}]*list-style-type:\s*circle/);
  });
});

describe('CommandPalette locale and keyword matching (P2-4)', () => {
  function setInputValue(input: HTMLInputElement, value: string) {
    const setter = Object.getOwnPropertyDescriptor(
      HTMLInputElement.prototype,
      'value',
    )!.set!;
    act(() => {
      setter.call(input, value);
      input.dispatchEvent(new Event('input', { bubbles: true }));
    });
  }

  it('refreshes labels on locale switch and matches 加载模型 / help aliases', () => {
    useUiStore.getState().setCommandPaletteOpen(true);
    const view = mount(createElement(CommandPalette));

    const settingsZh = translate('nav.settings');
    expect(view.textContent).toContain(settingsZh);
    const settingsOptionBefore = Array.from(view.querySelectorAll('[role="option"]')).find(
      (el) => el.textContent?.includes(settingsZh),
    );
    expect(settingsOptionBefore).toBeTruthy();

    act(() => {
      useUiStore.getState().setLocale('en-US');
    });
    const settingsEn = translate('nav.settings');
    expect(settingsEn).not.toBe(settingsZh);
    const settingsOptionAfter = Array.from(view.querySelectorAll('[role="option"]')).find(
      (el) => el.textContent?.includes(settingsEn),
    );
    expect(settingsOptionAfter).toBeTruthy();

    const input = view.querySelector('input[role="combobox"]') as HTMLInputElement;
    setInputValue(input, 'help');
    expect(view.querySelector('#command-nav-help')).not.toBeNull();

    setInputValue(input, '加载模型');
    expect(view.querySelector('#command-nav-params')).not.toBeNull();
  });
});

describe('KnowledgePage create dialog accessibility (P2-5)', () => {
  it('exposes modal dialog semantics, Escape closes + restores focus, and Tab cycles inside', async () => {
    const client = makeQueryClient();
    const view = mount(
      createElement(
        QueryClientProvider,
        { client },
        createElement(KnowledgePage),
      ),
    );
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20));
    });

    const label = translate('knowledge.create');
    const trigger = Array.from(view.querySelectorAll('button')).find(
      (btn) => btn.textContent?.includes(label),
    ) as HTMLButtonElement | undefined;
    expect(trigger).toBeTruthy();

    act(() => {
      trigger!.focus();
      trigger!.click();
    });
    const dialog = view.querySelector('[role="dialog"][aria-modal="true"]') as HTMLElement;
    expect(dialog).toBeTruthy();
    expect(dialog.getAttribute('aria-label')).toBeTruthy();

    const focusables = () =>
      Array.from(
        dialog.querySelectorAll<HTMLElement>(
          'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled])',
        ),
      ).filter((el) => el.offsetParent !== null || true);

    const items = focusables();
    expect(items.length).toBeGreaterThan(1);
    const first = items[0]!;
    const last = items[items.length - 1]!;

    last.focus();
    act(() => {
      dialog.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }),
      );
    });
    expect(document.activeElement).toBe(first);

    first.focus();
    act(() => {
      dialog.dispatchEvent(
        new KeyboardEvent('keydown', {
          key: 'Tab',
          shiftKey: true,
          bubbles: true,
          cancelable: true,
        }),
      );
    });
    expect(document.activeElement).toBe(last);

    act(() => {
      dialog.dispatchEvent(
        new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }),
      );
    });
    expect(view.querySelector('[role="dialog"][aria-modal="true"]')).toBeNull();
    expect(document.activeElement).toBe(trigger);
  });
});
