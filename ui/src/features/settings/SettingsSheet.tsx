import { useEffect, useMemo, useState } from 'react';
import {
  BookOpenText,
  Check,
  Clock,
  Code2,
  Cpu,
  Download,
  Globe,
  HardDrive,
  Info,
  Keyboard,
  Laptop,
  MessageSquare,
  Moon,
  Search,
  Server,
  Settings as SettingsIcon,
  ShieldCheck,
  Sun,
  User,
  Wrench,
} from 'lucide-react';
import { toast } from 'sonner';
import { useUiStore } from '@/lib/stores/ui';
import { translate } from '@/lib/i18n';
import { apiServerApi, computerUseApi, runtimesApi, systemApi } from '@/lib/api';
import { cn, generateApiKey } from '@/lib/utils';
import { Dialog, DialogContent } from '@/components/ui/Dialog';
import { Button } from '@/components/ui/Button';
import { Badge, LoadingState, SectionHeader } from '@/components/ui/Feedback';
import { Field, Input, PathInput, Switch } from '@/components/ui/Input';
import {
  ConfigDraftCacheContext,
  useConfigForm,
  SaveRow,
  type ConfigDraftCache,
} from '@/features/settings/useConfigForm';
import { AppearanceTab } from '@/features/settings/tabs/AppearanceTab';
import { ChatSettingsTab } from '@/features/settings/tabs/ChatSettingsTab';
import { SystemTab } from '@/features/settings/tabs/SystemTab';
import { ScheduledTasksTab } from '@/features/settings/tabs/ScheduledTasksTab';
import { ToolsPage } from '@/features/tools/ToolsPage';
import { UsageTab } from '@/features/settings/tabs/UsageTab';
import { DataTab } from '@/features/settings/tabs/DataTab';
import { DiagnosticsTab } from '@/features/settings/tabs/DiagnosticsTab';
import { WebSearchTab } from '@/features/settings/tabs/WebSearchTab';
import { ComputerUsePanel } from '@/features/settings/tabs/ComputerUsePanel';
import { AboutTab } from '@/features/settings/tabs/AboutTab';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { localizeBackendError } from '@/lib/i18n';
import type { AppConfig } from '@/lib/api/types';
import {
  bindingFromEvent,
  findShortcutConflict,
  formatBinding,
  isModifierKey,
  shortcutValues,
  useShortcutBindings,
} from '@/lib/shortcuts';

/**
 * Settings sheet.
 *
 * A wide two-pane dialog rather than a route: settings are a detour, and closing
 * them must return to the conversation exactly as it was. `navigate('settings')`
 * opens it through the UI store (see `stores/ui.ts`), so every "open settings"
 * button in the app works — before that branch existed those buttons changed a
 * route that rendered the chat page underneath and appeared to do nothing.
 *
 * The tab set mirrors what the backend actually offers; a tab that had no backend
 * behind it would be a stub, and a stub in a settings page reads as a broken
 * feature.
 *
 * 语音分区不提供：外部语音于 2026-12-07 移除，2.3.1 开发期短暂接入的原生语音
 * 也于 2026-12-26 随全部语音能力撤下搁置。电脑操作仍是安全分区的实时面板，内置浏览器仍是不做的
 * 产品决定（AGENTS §4）——这两条没有变。
 *
 * **Grouped, searchable.** Eighteen flat entries is already more than anyone scans
 * by eye, and the list was ordered by the order the features happened to be
 * built. The four groups encode *intent* ("who am I", "what am I connected to",
 * "what can it do", "where is my data"), and the search box filters both the
 * entries and their keywords — that is how the reference apps make twenty
 * sections usable, and it costs one input.
 */
type SettingsTab =
  | 'profile'
  | 'general'
  | 'appearance'
  | 'chat'
  | 'shortcuts'
  | 'serving'
  | 'ports'
  | 'system'
  | 'knowledge'
  | 'search'
  | 'tools'
  | 'scheduled'
  | 'usage'
  | 'security'
  | 'data'
  | 'diagnostics'
  | 'about';

interface TabEntry {
  id: SettingsTab;
  labelKey: string;
  icon: typeof Sun;
  /** Extra words the search box matches, beyond the translated label. */
  keywords?: string[];
}

interface TabGroup {
  key: string;
  labelKey: string;
  items: TabEntry[];
}

const TAB_GROUPS: TabGroup[] = [
  {
    key: 'personal',
    labelKey: 'settings.groupPersonal',
    items: [
      { id: 'profile', labelKey: 'settings.catProfile', icon: User, keywords: ['name', 'avatar', 'identity', '昵称', '头像', '身份'] },
      { id: 'general', labelKey: 'settings.catGeneral', icon: SettingsIcon, keywords: ['llama-server', 'model dir', 'tray', 'download', 'guardrail', '路径', '模型目录', '托盘', '下载', '校验'] },
      { id: 'appearance', labelKey: 'settings.catAppearance', icon: Sun, keywords: ['theme', 'accent', 'font', 'wallpaper', 'contrast', 'ui scale', 'sidebar', 'panel', 'identity', '主题', '强调色', '壁纸', '字体', '对比度', '缩放', '侧栏', '身份'] },
      { id: 'chat', labelKey: 'settings.catChat', icon: MessageSquare, keywords: ['reasoning', 'send key', 'queue', 'auto scroll', 'paste', 'draft', 'stats', 'width', 'composer', 'timeout', 'log', 'memory', 'skill', '思考', '发送', '排队', '滚动', '粘贴', '草稿', '统计', '宽度', '输入框', '超时', '日志', '记忆', '技能'] },
      { id: 'shortcuts', labelKey: 'settings.catShortcuts', icon: Keyboard, keywords: ['keyboard', 'hotkey', 'send key', '快捷键', '热键'] },
    ],
  },
  {
    key: 'connections',
    labelKey: 'settings.groupConnections',
    items: [
      { id: 'serving', labelKey: 'settings.catApiServer', icon: Code2, keywords: ['openai', 'api', 'gateway', 'key', 'cors', '网关', '密钥', '跨域'] },
      { id: 'ports', labelKey: 'settings.catServer', icon: Server, keywords: ['port', 'listening', 'host', 'instance', '端口', '监听', '自动分配'] },
      { id: 'system', labelKey: 'settings.catSystem', icon: Cpu, keywords: ['runtime', 'engine', 'gpu', 'hardware', 'storage', 'monitor', '硬件', '引擎', '运行时', '显存', '存储', '监控'] },
    ],
  },
  {
    key: 'capabilities',
    labelKey: 'settings.groupCapabilities',
    items: [
      { id: 'knowledge', labelKey: 'settings.catKnowledge', icon: BookOpenText, keywords: ['rag', 'embedding', 'rerank', 'ocr', 'document', '向量', '嵌入', '重排', '文档', '知识库'] },
      /*
        Search used to be the last block of the System tab — three screens below
        the GPU meters, the data directory and the runtime registry. It is a chat
        capability, not a hardware fact, so it gets its own entry here.
      */
  { id: 'search', labelKey: 'settings.catWebSearch', icon: Globe, keywords: ['web', 'search', 'bing', 'tavily', 'duckduckgo', 'searxng', 'wikipedia', '联网', '搜索', '联网搜索'] },
      // pi is an external *process*, not a model runtime: its tab lives beside the
      // tools it can call and reports its own live state.
      { id: 'tools', labelKey: 'settings.catTools', icon: Wrench, keywords: ['mcp', 'tool', 'pack', '工具', '工具包'] },
      { id: 'scheduled', labelKey: 'settings.catScheduled', icon: Clock, keywords: ['cron', 'task', 'automation', '定时', '自动化'] },
      { id: 'usage', labelKey: 'settings.catUsage', icon: Info, keywords: ['tokens', 'statistics', 'speed', '用量', '统计', '速度', '请求'] },
    ],
  },
  {
    key: 'data',
    labelKey: 'settings.groupData',
    items: [
      { id: 'security', labelKey: 'settings.catSecurity', icon: ShieldCheck, keywords: ['approval', 'tool', 'sandbox', 'computer', 'privacy', '审批', '安全', '沙箱', '电脑操作', '隐私', '权限'] },
      { id: 'data', labelKey: 'settings.catData', icon: HardDrive, keywords: ['backup', 'restore', 'migrate', 'purge', '备份', '恢复', '迁移', '清理'] },
      { id: 'diagnostics', labelKey: 'settings.catDeveloper', icon: Cpu, keywords: ['paths', 'storage', 'debug', 'logs', 'bundle', 'python', '路径', '日志', '诊断', '存储'] },
      { id: 'about', labelKey: 'settings.catAbout', icon: Info, keywords: ['version', 'build', 'platform', '版本', '构建'] },
    ],
  },
];

export function SettingsSheet() {
  const open = useUiStore((state) => state.settingsOpen);
  const setOpen = useUiStore((state) => state.setSettingsOpen);
  const tab = useUiStore((state) => state.settingsTab) as SettingsTab;
  const setTab = useUiStore((state) => state.openSettings);
  const [query, setQuery] = useState('');
  // Unsaved drafts persist across tab switches within one open of the sheet,
  // and reset cleanly each time the sheet is reopened (audit P2-7).
  const draftCache = useMemo<ConfigDraftCache>(() => {
    void open;
    return new Map();
  }, [open]);

  /**
   * Filter by the translated label **and** the keyword list. For Latin keywords
   * match whole words/word prefixes rather than arbitrary substrings, so `rag`
   * matches the `rag` keyword and not `sto-rag-e` (`storage`) — audit P3-18.
   */
  const needle = query.trim().toLowerCase();
  const groups = useMemo(() => {
    if (!needle) return TAB_GROUPS;
    return TAB_GROUPS.map((group) => ({
      ...group,
      items: group.items.filter((entry) => {
        const label = translate(entry.labelKey).toLowerCase();
        if (label.includes(needle)) return true;
        const isCjk = /[\u3400-\u9fff]/.test(needle);
        return (entry.keywords ?? []).some((keyword) => {
          const kw = keyword.toLowerCase();
          if (isCjk) return kw.includes(needle);
          return (
            kw === needle ||
            kw.split(/[\s\-_/.]+/).some((word) => word.startsWith(needle))
          );
        });
      }),
    })).filter((group) => group.items.length > 0);
  }, [needle]);

  const visibleTabIds = new Set(groups.flatMap((group) => group.items.map((item) => item.id)));
  const effectiveTab: SettingsTab =
    needle && !visibleTabIds.has(tab) && groups[0]?.items[0]
      ? groups[0].items[0].id
      : tab;

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      {open ? (
        <DialogContent size="settings" title={translate('settings.title')} className="p-0">
          <ConfigDraftCacheContext.Provider value={draftCache}>
          <div className="flex h-full min-h-0">
            <nav
              aria-label={translate('settings.title')}
              className="flex w-[248px] shrink-0 flex-col gap-[2px] overflow-y-auto border-e border-[var(--border)] bg-[var(--panel)] p-2"
            >
              <div className="mb-1 px-0.5">
                <Input
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                  placeholder={translate('settings.searchPh')}
                  aria-label={translate('settings.searchPh')}
                  inputSize="sm"
                  data-testid="settings-search"
                  leading={<Search size={13} aria-hidden="true" />}
                />
              </div>
              {groups.map((group) => (
                <div key={group.key} className="mb-1">
                  <p className="px-2.5 pb-0.5 pt-1.5 text-[length:var(--text-2xs)] font-medium uppercase tracking-wide text-[var(--text-tertiary)]">
                    {translate(group.labelKey)}
                  </p>
                  {group.items.map((entry) => {
                    const Icon = entry.icon;
                    const active = effectiveTab === entry.id;
                    return (
                      <button
                        key={entry.id}
                        type="button"
                        data-testid={`settings-tab-${entry.id}`}
                        aria-current={active ? 'page' : undefined}
                        onClick={() => setTab(entry.id)}
                        className={cn(
                          'flex h-[var(--nav-row-h)] w-full items-center gap-2 rounded-[var(--radius-md)] px-2.5 text-start text-[length:var(--text-sm)]',
                          'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
                          active
                            ? 'bg-[var(--selected)] font-medium text-[var(--text)]'
                            : 'text-[var(--text-secondary)] hover:bg-[var(--hover)] hover:text-[var(--text)]',
                        )}
                      >
                        <Icon
                          size={15}
                          aria-hidden="true"
                          className="shrink-0 text-[var(--text-tertiary)]"
                        />
                        <span className="truncate">{translate(entry.labelKey)}</span>
                      </button>
                    );
                  })}
                </div>
              ))}
              {/*
                A search that matches nothing must say so. An empty column reads
                as "settings failed to load", which is the worst possible
                interpretation of a typo.
              */}
              {groups.length === 0 ? (
                <p className="px-2.5 py-2 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                  {translate('settings.searchEmpty')}
                </p>
              ) : null}
            </nav>
            <div className="min-h-0 flex-1 overflow-y-auto p-5" data-testid="settings-body">
              {effectiveTab === 'profile' && groups.length > 0 ? <ProfileTab /> : null}
              {effectiveTab === 'general' && groups.length > 0 ? <GeneralTab /> : null}
              {effectiveTab === 'appearance' && groups.length > 0 ? <AppearanceTab /> : null}
              {effectiveTab === 'chat' && groups.length > 0 ? <ChatSettingsTab /> : null}
              {effectiveTab === 'shortcuts' && groups.length > 0 ? <ShortcutsTab /> : null}
              {effectiveTab === 'system' && groups.length > 0 ? <SystemTab /> : null}
              {effectiveTab === 'ports' && groups.length > 0 ? <PortsTab /> : null}
              {effectiveTab === 'serving' && groups.length > 0 ? <ServingTab /> : null}
              {effectiveTab === 'knowledge' && groups.length > 0 ? <KnowledgeTab /> : null}
              {effectiveTab === 'search' && groups.length > 0 ? <WebSearchTab /> : null}
              {/*
                Tools moved out of the sidebar (2026-11-28). The page component
                itself is reused, not copied: a second tool-management surface is
                exactly the drift §2.34 warns about. `ToolsPage` renders its own
                section header, so this wrapper adds nothing but the scroll box.
              */}
              {effectiveTab === 'tools' && groups.length > 0 ? <ToolsTab /> : null}
              {effectiveTab === 'scheduled' && groups.length > 0 ? <ScheduledTasksTab /> : null}
              {effectiveTab === 'usage' && groups.length > 0 ? <UsageTab /> : null}
              {effectiveTab === 'security' && groups.length > 0 ? <SecurityTab /> : null}
              {effectiveTab === 'data' && groups.length > 0 ? <DataTab /> : null}
              {effectiveTab === 'diagnostics' && groups.length > 0 ? <DiagnosticsTab /> : null}
              {effectiveTab === 'about' && groups.length > 0 ? <AboutTab /> : null}
            </div>
          </div>
          </ConfigDraftCacheContext.Provider>
        </DialogContent>
      ) : null}
    </Dialog>
  );
}

function GeneralTab() {
  const { draft, patch, save, saving, dirty, config } = useConfigForm('general');
  const openSettingsTab = useUiStore((state) => state.openSettings);
  const runtimes = useQuery({ queryKey: ['runtimes'], queryFn: runtimesApi.list });
  const preferences = useQuery({
    queryKey: ['runtimes', 'preferences'],
    queryFn: runtimesApi.preferences,
  });
  if (config.isPending || !draft) return <LoadingState label={translate('settings.loading')} />;

  /*
    **One place manages the build, and it is not this tab.**

    There used to be three surfaces for "which llama.cpp do I run": this single-file
    path field, the runtime list in System & engines, and the integration-package
    panel beside it. Saving this field also registered a runtime, so the same fact
    was expressed in three ways and the user had to work out which one was real.
    This row now states the current build and sends the user to the one screen that
    owns it (`settings-server-path` is gone with it).
  */
  const defaultId = String(preferences.data?.defaults?.gguf ?? '');
  const profiles = runtimes.data?.runtimes ?? [];
  const active = profiles.find((profile) => profile.id === defaultId) ?? profiles[0];
  const buildLabel = active
    ? `${active.display_name}${active.version ? ` · ${active.version}` : ''}`
    : translate('settings.generalNoBuild');

  return (
    <div className="flex flex-col gap-5">
      <SectionHeader title={translate('settings.catGeneral')} />

      <Field label={translate('settings.generalBuild')} hint={translate('settings.generalBuildHelp')}>
        <div className="flex flex-wrap items-center gap-[var(--space-2)]">
          <span
            data-testid="settings-build-summary"
            className="min-w-0 flex-1 truncate text-[length:var(--text-xs)] text-[var(--text-secondary)]"
          >
            {buildLabel}
          </span>
          <Button
            size="sm"
            variant="secondary"
            onClick={() => openSettingsTab('system')}
            data-testid="settings-open-builds"
          >
            {translate('settings.generalManageBuild')}
          </Button>
        </div>
      </Field>

      <Field
        label={translate('settings.modelDir')}
        hint={translate('settings.modelDirHelp')}
        htmlFor="settings-model-dir"
      >
        {/*
          The key is `default_model_dir` — the backend's own name. Sending
          `model_directory` made every save on this tab fail with
          "unsupported config key(s)", which is the defect the user reported on
          2026-11-24. `test_frontend_contracts.py` now pins the spelling.
        */}
        <PathInput
          id="settings-model-dir"
          kind="dir"
          value={String(draft.default_model_dir ?? '')}
          onValueChange={(next) => patch({ default_model_dir: next })}
        />
      </Field>

      {/*
        Optional model downloader. Off by default and hidden behind a switch that has
        its own description: the offline contract (`docs/OFFLINE.md`) permits exactly
        one more outbound feature, and only when the user opens it and supplies a
        source. Nothing here pre-fills a URL — a built-in catalogue would make "where
        did this file come from" unanswerable.
      */}
      <div className="border-t border-[var(--border)] pt-4">
        <SectionHeader
          title={translate('settings.downloadTitle')}
          description={translate('settings.downloadDesc')}
        />
        <div className="mt-3 flex flex-col gap-3">
          <Switch
            checked={Boolean(draft.model_download_enabled)}
            onCheckedChange={(next) => patch({ model_download_enabled: next })}
            label={translate('settings.downloadEnable')}
            description={translate('settings.downloadEnableHelp')}
            id="settings-download-enabled"
          />
          {draft.model_download_enabled ? (
            <>
              <Field
                label={translate('settings.downloadDir')}
                hint={translate('settings.downloadDirHelp')}
                htmlFor="settings-download-dir"
              >
                <PathInput
                  id="settings-download-dir"
                  kind="dir"
                  value={String(draft.model_download_dir ?? '')}
                  onValueChange={(next) => patch({ model_download_dir: next })}
                />
              </Field>
              <Field
                label={translate('settings.downloadMaxBytes')}
                hint={translate('settings.downloadMaxBytesHelp')}
                htmlFor="settings-download-max"
              >
                <Input
                  id="settings-download-max"
                  type="number"
                  min={1}
                  max={32768}
                  step={256}
                  value={Math.round(Number(draft.model_download_max_bytes ?? 0) / (1024 * 1024))}
                  onChange={(event) => {
                    const mib = Number(event.target.value);
                    if (Number.isFinite(mib) && mib >= 1 && mib <= 32768) {
                      patch({ model_download_max_bytes: Math.trunc(mib) * 1024 * 1024 });
                    }
                  }}
                />
              </Field>
            </>
          ) : null}
        </div>
      </div>

      <Field label={translate('settings.guardrail')} hint={translate('settings.guardrailHelp')}>
        <div className="flex gap-2">
          {(
            [
              ['off', 'settings.guardrailOff'],
              ['warn', 'settings.guardrailWarn'],
              ['strict', 'settings.guardrailStrict'],
            ] as const
          ).map(([level, labelKey]) => {
            const active = String(draft.launch_guardrail ?? 'warn') === level;
            return (
              <button
                key={level}
                type="button"
                aria-pressed={active}
                onClick={() => patch({ launch_guardrail: level })}
                className={cn(
                  'min-h-[var(--control-h)] flex-1 rounded-[var(--radius-md)] border px-2 text-[length:var(--text-sm)]',
                  'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--border-focus)]',
                  active
                    ? 'border-[var(--accent)] bg-[var(--accent-subtle)] font-medium text-[var(--accent-text)]'
                    : 'border-[var(--border-control)] text-[var(--text-secondary)] hover:bg-[var(--hover)]',
                )}
              >
                {translate(labelKey)}
              </button>
            );
          })}
        </div>
      </Field>

      <Switch
        checked={Boolean(draft.close_to_tray)}
        onCheckedChange={(next) => patch({ close_to_tray: next })}
        label={translate('settings.closeToTray')}
        description={translate('settings.closeToTrayHelp')}
      />

      <SaveRow onSave={() => void save()} saving={saving} dirty={dirty} />
    </div>
  );
}

/**
 * Display identity.
 *
 * These four keys were sitting in the **chat** section, which is the wrong place:
 * a name and an avatar are who *you* are across the whole app, not a property of
 * one conversation. The controls moved; the keys did not change, so existing
 * values keep working.
 */
function ProfileTab() {
  const { draft, patch, save, saving, dirty, config } = useConfigForm('profile');
  if (config.isPending || !draft) return <LoadingState label={translate('settings.loading')} />;

  return (
    <div className="flex flex-col gap-5">
      <SectionHeader
        title={translate('settings.catProfile')}
        description={translate('settings.profileSubtitle')}
      />
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label={translate('settings.userName')} htmlFor="settings-user-name">
          <Input
            id="settings-user-name"
            value={draft.chat_user_name ?? ''}
            maxLength={32}
            onChange={(event) => patch({ chat_user_name: event.target.value })}
          />
        </Field>
        <Field label={translate('settings.assistantName')} htmlFor="settings-assistant-name">
          <Input
            id="settings-assistant-name"
            value={draft.chat_assistant_name ?? ''}
            maxLength={32}
            onChange={(event) => patch({ chat_assistant_name: event.target.value })}
          />
        </Field>
      </div>
      <SaveRow onSave={() => void save()} saving={saving} dirty={dirty} />
    </div>
  );
}

/**
 * Shortcut reference **and editor**.
 *
 * The catalogue comes from `GET /api/system/config` (`shortcuts`), which is the
 * same list the shell and the parameter editor match against. Nothing here
 * describes a binding the handlers do not read: that mismatch — a printed
 * `Ctrl + ,` with no listener — is why the tab used to be read-only.
 *
 * Rebinding records the next chord in the capture phase, so the shell's global
 * dispatcher cannot fire while the user is choosing a key. A bare key is
 * rejected (it would hijack typing), and a chord already used by another action
 * is refused with the other action's name instead of silently overwriting it.
 */
const SHORTCUT_LABEL_KEYS: Record<string, string> = {
  command_palette: 'settings.shortcutPalette',
  toggle_sidebar: 'settings.shortcutSidebar',
  model_picker: 'settings.shortcutModelPicker',
  launch_params: 'settings.shortcutLaunchParams',
};

function shortcutLabel(action: string): string {
  return translate(SHORTCUT_LABEL_KEYS[action] ?? action);
}

function ShortcutsTab() {
  const { draft, patch, save, saving, dirty, config } = useConfigForm('shortcuts');
  const { catalog } = useShortcutBindings();
  const [recording, setRecording] = useState<string | null>(null);
  const [error, setError] = useState<{ action: string; message: string } | null>(null);

  const values = useMemo(
    () => (draft ? shortcutValues(catalog, draft) : {}),
    [catalog, draft],
  );

  /*
    Capture phase, not bubble: the shell listens on `window` too, and the chord
    being recorded must not toggle the command palette underneath the dialog.
    Escape cancels without changing anything; modifier-only presses are ignored
    until the user adds the actual key.
  */
  useEffect(() => {
    if (!recording) return;
    const onKeyDown = (event: KeyboardEvent) => {
      event.preventDefault();
      event.stopPropagation();
      if (event.key === 'Escape') {
        setRecording(null);
        setError(null);
        return;
      }
      if (isModifierKey(event.key)) return;
      const binding = bindingFromEvent(event);
      if (!binding) {
        setError({ action: recording, message: translate('settings.shortcutInvalid') });
        return;
      }
      const entry = catalog.find((row) => row.action === recording);
      if (!entry) {
        setRecording(null);
        return;
      }
      const other = findShortcutConflict(catalog, values, entry.config_key, binding);
      if (other) {
        setError({
          action: recording,
          message: translate('settings.shortcutConflict', {
            action: shortcutLabel(other.action),
          }),
        });
        return;
      }
      patch({ [entry.config_key]: binding } as Partial<AppConfig>);
      setError(null);
      setRecording(null);
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, [recording, catalog, values, patch]);

  if (config.isPending || !draft) return <LoadingState label={translate('settings.loading')} />;

  const allAtDefault =
    catalog.length > 0 &&
    catalog.every(
      (entry) => (values[entry.config_key] ?? entry.default) === entry.default,
    );

  return (
    <div className="flex flex-col gap-5">
      <SectionHeader
        title={translate('settings.catShortcuts')}
        description={translate('settings.shortcutsSubtitle')}
      />
      <Field
        label={translate('settings.chatSendKey')}
        hint={translate('settings.chatSendKeyHelp')}
        htmlFor="settings-shortcuts-send-key"
      >
        <div className="flex gap-2">
          {(
            [
              ['enter', 'settings.chatSendKeyEnter'],
              ['ctrl-enter', 'settings.chatSendKeyCtrlEnter'],
            ] as const
          ).map(([value, key]) => {
            const active = (draft.chat_send_key ?? 'enter') === value;
            return (
              <button
                key={value}
                type="button"
                id={value === 'enter' ? 'settings-shortcuts-send-key' : undefined}
                aria-pressed={active}
                onClick={() => patch({ chat_send_key: value })}
                className={cn(
                  'min-h-[var(--control-h)] flex-1 rounded-[var(--radius-md)] border px-2 text-[length:var(--text-xs)]',
                  active
                    ? 'border-[var(--accent)] bg-[var(--accent-subtle)] font-medium text-[var(--accent-text)]'
                    : 'border-[var(--border-control)] text-[var(--text-secondary)] hover:bg-[var(--hover)]',
                )}
              >
                {translate(key)}
              </button>
            );
          })}
        </div>
      </Field>

      <div className="flex flex-col gap-2">
        <div className="flex items-center justify-between gap-2">
          <p className="text-[length:var(--text-xs)] font-medium text-[var(--text-secondary)]">
            {translate('settings.shortcutGlobal')}
          </p>
          <Button
            type="button"
            size="sm"
            variant="ghost"
            data-testid="shortcut-reset-all"
            disabled={allAtDefault}
            onClick={() => {
              const changes: Record<string, string> = {};
              for (const entry of catalog) changes[entry.config_key] = entry.default;
              patch(changes as Partial<AppConfig>);
              setError(null);
            }}
          >
            {translate('settings.shortcutResetAll')}
          </Button>
        </div>
        {catalog.map((entry) => {
          const current = values[entry.config_key] ?? entry.default;
          const conflict = findShortcutConflict(
            catalog,
            values,
            entry.config_key,
            current,
          );
          const problem =
            error?.action === entry.action
              ? error.message
              : conflict
                ? translate('settings.shortcutConflict', {
                    action: shortcutLabel(conflict.action),
                  })
                : null;
          return (
            <div
              key={entry.action}
              className="rounded-[var(--radius-md)] border border-[var(--border)] p-2.5"
            >
              <div className="flex flex-wrap items-center gap-2">
                <span className="min-w-0 flex-1 text-[length:var(--text-xs)]">
                  {shortcutLabel(entry.action)}
                </span>
                {recording === entry.action ? (
                  <span
                    aria-live="polite"
                    className="rounded-[var(--radius-xs)] bg-[var(--accent-subtle)] px-1.5 py-0.5 text-[length:var(--text-2xs)] text-[var(--accent-text)]"
                  >
                    {translate('settings.shortcutRecording')}
                  </span>
                ) : (
                  <kbd
                    data-testid={`shortcut-binding-${entry.action}`}
                    className="rounded-[var(--radius-xs)] border border-[var(--border-control)] bg-[var(--surface-sunken)] px-1.5 py-0.5 font-mono text-[length:var(--text-2xs)]"
                  >
                    {formatBinding(current)}
                  </kbd>
                )}
                <Button
                  type="button"
                  size="sm"
                  variant="secondary"
                  data-testid={`shortcut-rebind-${entry.action}`}
                  disabled={recording !== null && recording !== entry.action}
                  onClick={() => {
                    setRecording(entry.action);
                    setError(null);
                  }}
                >
                  {translate('settings.shortcutChange')}
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  data-testid={`shortcut-reset-${entry.action}`}
                  disabled={current === entry.default}
                  onClick={() => {
                    patch({ [entry.config_key]: entry.default } as Partial<AppConfig>);
                    setError(null);
                  }}
                >
                  {translate('settings.shortcutReset')}
                </Button>
              </div>
              {problem ? (
                <p
                  role="alert"
                  className="mt-1.5 text-[length:var(--text-2xs)] text-[var(--danger)]"
                >
                  {problem}
                </p>
              ) : null}
            </div>
          );
        })}
      </div>
      <SaveRow onSave={() => void save()} saving={saving} dirty={dirty} />
    </div>
  );
}

/**
 * Tool safety, in one place.
 *
 * Nothing here is a new switch — the point is that the rules were scattered
 * across the chat inspector, the settings sheet and the docs, so a user could not
 * answer "what is allowed to run without asking me?" without reading source. The
 * answer is fixed by design (AGENTS §2.37), and this page states it rather than
 * offering a way to weaken it: a single "run everything automatically" toggle
 * would turn a structural invariant into advice.
 */
function SecurityTab() {
  const { draft, patch, save, saving, dirty, config } = useConfigForm('security');
  /**
   * Whether the **shell** can actually capture the screen. The setting can be on in
   * a build with no driver (the source-run channel has none), and a switch that
   * appears functional while every capture would answer 503 is a lie about
   * capability — so the panel states which case it is.
   */
  const computer = useQuery({
    queryKey: ['computer', 'status'],
    queryFn: computerUseApi.status,
    staleTime: 30_000,
    retry: false,
  });
  if (config.isPending || !draft) return <LoadingState label={translate('settings.loading')} />;

  return (
    <div className="flex flex-col gap-5">
      <SectionHeader
        title={translate('settings.catSecurity')}
        description={translate('settings.securitySubtitle')}
      />

      {/*
        Tool consent level, four tiers.

        This replaces a block that stated, as a product fact, "there is no way to
        turn the approval prompt off". That was true of the implementation and false
        as a policy: an agent workbench needs a middle setting (approve the routine
        calls, ask about the risky ones) and an explicit high-trust setting, and
        users were reaching for one that did not exist.

        Each row states its **scope**, not just its name, because the two axes are
        independent and conflating them is how someone selects "full" expecting
        "stop asking about my folder". `request`/`delegate`/`auto` all keep the
        authorized-folder boundary; only `full` lifts it.
      */}
      <div className="rounded-[var(--radius-md)] border border-[var(--border)] p-3">
        <p className="text-[length:var(--text-xs)] font-medium">
          {translate('settings.toolPermissionTitle')}
        </p>
        <p className="mt-1 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
          {translate('settings.toolPermissionHint')}
        </p>
        <div className="mt-2.5 flex flex-col gap-1.5" role="radiogroup"
             aria-label={translate('settings.toolPermissionTitle')}>
          {(
            [
              ['request', 'settings.toolPermRequest', 'settings.toolPermRequestHelp'],
              ['delegate', 'settings.toolPermDelegate', 'settings.toolPermDelegateHelp'],
              ['auto', 'settings.toolPermAuto', 'settings.toolPermAutoHelp'],
              ['full', 'settings.toolPermFull', 'settings.toolPermFullHelp'],
            ] as const
          ).map(([level, labelKey, helpKey]) => {
            const active = (draft.agent_tool_permission ?? 'request') === level;
            return (
              <button
                key={level}
                type="button"
                role="radio"
                aria-checked={active}
                data-testid={`tool-permission-${level}`}
                onClick={() => patch({ agent_tool_permission: level })}
                className={cn(
                  'rounded-[var(--radius-sm)] border p-2 text-start transition-colors',
                  'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
                  active
                    ? 'border-[var(--accent)] bg-[var(--accent-subtle)]'
                    : 'border-[var(--border-control)] hover:bg-[var(--hover)]',
                )}
              >
                <span className="flex items-center gap-1.5">
                  {/*
                    The radio dot uses `--accent` (a plain colour token) for both the
                    ring and the inner dot, not `--on-primary` on `--primary-fill`.
                    Those two are *theme-scoped role pairs* (AGENTS §2.36): applied
                    through a utility they compile to the light values and stop
                    tracking the dark override. This element has no text on it, so it
                    does not need the pair — one token is both correct and safe.
                  */}
                  <span
                    className={cn(
                      'grid size-3.5 shrink-0 place-items-center rounded-full border',
                      active ? 'border-[var(--accent)]' : 'border-[var(--border-strong)]',
                    )}
                    aria-hidden="true"
                  >
                    {active ? (
                      <span className="size-1.5 rounded-full bg-[var(--accent)]" />
                    ) : null}
                  </span>
                  <span className="text-[length:var(--text-xs)] font-medium">
                    {translate(labelKey)}
                  </span>
                  {/* `full` is the only level that leaves the authorized folder, so
                      it carries a visible mark rather than relying on the prose. */}
                  {level === 'full' ? (
                    <Badge tone="warning">{translate('settings.toolPermFullTag')}</Badge>
                  ) : null}
                </span>
                <span className="mt-0.5 block ps-5 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                  {translate(helpKey)}
                </span>
              </button>
            );
          })}
        </div>
        {/* The four guards that no level changes. Stated here because the point of
            the tiers is that they are a *consent* dial, not a sandbox off-switch. */}
        <p className="mt-2 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
          {translate('settings.toolPermInvariants')}
        </p>
      </div>

      {/*
        Computer use. The most dangerous capability in the product, so the switch sits
        in the Security section rather than beside chat preferences, and the lists are
        rendered as plain text rather than chips the user can mis-click.
      */}
      <div className="border-t border-[var(--border)] pt-4">
        <SectionHeader
          title={translate('settings.computerTitle')}
          description={translate('settings.computerDesc')}
        />
        <div className="mt-3 flex flex-col gap-3">
          <Switch
            checked={Boolean(draft.computer_use_enabled)}
            onCheckedChange={(next) => patch({ computer_use_enabled: next })}
            label={translate('settings.computerEnable')}
            description={translate('settings.computerEnableHelp')}
            id="settings-computer-enabled"
          />
          {/*
            The driver's presence is a fact about this build, not a setting. Stating
            it prevents the worst reading of a silent failure: "I turned it on and
            nothing happened, so the app is broken".
          */}
          {computer.data && !computer.data.driver ? (
            <p className="rounded-[var(--radius-sm)] bg-[var(--warning-subtle)] px-2.5 py-1.5 text-[length:var(--text-2xs)] text-[var(--warning)]">
              {translate('settings.computerNoDriver')}
            </p>
          ) : null}
          {draft.computer_use_enabled ? (
            <>
              {/*
                The captured screen. Backend validation is 0–15 and the routes read
                this key for both the screenshot and the input injection that is
                approved against it; the request body no longer overrides it, so the
                value here is the only source.
              */}
              <Field
                label={translate('settings.computerMonitor')}
                hint={translate('settings.computerMonitorHelp')}
                htmlFor="settings-computer-monitor"
              >
                <Input
                  id="settings-computer-monitor"
                  type="number"
                  inputMode="numeric"
                  min={0}
                  max={15}
                  step={1}
                  value={String(draft.computer_use_monitor ?? 0)}
                  onChange={(event) => {
                    const raw = event.target.value;
                    if (raw === '') return;
                    const next = Number.parseInt(raw, 10);
                    // Same bound `validate_config` enforces; an out-of-range value
                    // is never written into the draft, so Save cannot 400 on it.
                    if (Number.isInteger(next) && next >= 0 && next <= 15) {
                      patch({ computer_use_monitor: next });
                    }
                  }}
                />
              </Field>
              <Field
                label={translate('settings.computerAllowed')}
                hint={translate('settings.computerAllowedHelp')}
                htmlFor="settings-computer-allowed"
              >
                <textarea
                  id="settings-computer-allowed"
                  rows={3}
                  value={(draft.computer_use_allowed_apps ?? []).join('\n')}
                  onChange={(event) =>
                    patch({
                      computer_use_allowed_apps: event.target.value
                        .split('\n')
                        .map((line) => line.trim())
                        .filter(Boolean),
                    })
                  }
                  placeholder="notepad.exe"
                  className="w-full resize-y rounded-[var(--radius-md)] border border-[var(--border-control)] bg-[var(--surface)] px-2 py-1.5 font-mono text-[length:var(--text-xs)]"
                />
              </Field>
              <Field
                label={translate('settings.computerBlocked')}
                hint={translate('settings.computerBlockedHelp')}
                htmlFor="settings-computer-blocked"
              >
                <textarea
                  id="settings-computer-blocked"
                  rows={2}
                  value={(draft.computer_use_blocked_apps ?? []).join('\n')}
                  onChange={(event) =>
                    patch({
                      computer_use_blocked_apps: event.target.value
                        .split('\n')
                        .map((line) => line.trim())
                        .filter(Boolean),
                    })
                  }
                  className="w-full resize-y rounded-[var(--radius-md)] border border-[var(--border-control)] bg-[var(--surface)] px-2 py-1.5 font-mono text-[length:var(--text-xs)]"
                />
              </Field>
              <p className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                {translate('settings.computerBuiltinBlocked')}
              </p>
              {/*
                The live panel only mounts when the switch is on: it captures the
                screen on demand, and mounting it while the feature is off would be a
                control that always fails.
              */}
              <div className="border-t border-[var(--border)] pt-3">
                <ComputerUsePanel />
              </div>
            </>
          ) : null}
        </div>
      </div>

      <Field
        label={translate('settings.guardrail')}
        hint={translate('settings.guardrailHelp')}
        htmlFor="settings-security-guardrail"
      >
        <select
          id="settings-security-guardrail"
          value={draft.launch_guardrail ?? 'warn'}
          onChange={(event) =>
            patch({ launch_guardrail: event.target.value as 'off' | 'warn' | 'strict' })
          }
          className="h-[var(--control-h)] w-full rounded-[var(--radius-md)] border border-[var(--border-control)] bg-[var(--surface)] px-2 text-[length:var(--text-sm)] outline-none"
        >
          <option value="off">{translate('settings.guardrailOff')}</option>
          <option value="warn">{translate('settings.guardrailWarn')}</option>
          <option value="strict">{translate('settings.guardrailStrict')}</option>
        </select>
      </Field>

      <SaveRow onSave={() => void save()} saving={saving} dirty={dirty} />
    </div>
  );
}

/**
 * Knowledge-base defaults.
 *
 * Per-base editing stays on the knowledge page (a pointer, not a duplicate).
 * The two fields here are **global fallbacks**: a base that leaves its own
 * `embedding_model` / `rerank_model` empty uses these, and the base's own value
 * always wins. They are not written back into any base, so there is still only
 * one place a given base's model is stored.
 */
function KnowledgeTab() {
  const navigate = useUiStore((state) => state.navigate);
  const { draft, patch, save, saving, dirty, config } = useConfigForm('knowledge');
  if (config.isPending || !draft) {
    return <SectionHeader title={translate('settings.catKnowledge')} />;
  }
  return (
    <div className="flex flex-col gap-5">
      <SectionHeader
        title={translate('settings.catKnowledge')}
        description={translate('settings.knowledgeTabSubtitle')}
      />
      <Button variant="secondary" className="self-start" onClick={() => navigate('knowledge')}>
        {translate('settings.knowledgeOpen')}
      </Button>
      <SectionHeader title={translate('settings.knowledgeDefaultsTitle')} />
      <Field
        label={translate('settings.embeddingDefault')}
        hint={translate('settings.embeddingDefaultHelp')}
        htmlFor="settings-embedding-default"
      >
        <Input
          id="settings-embedding-default"
          data-testid="embedding-default"
          className="font-mono"
          maxLength={4096}
          value={draft.embedding_model}
          onChange={(event) => patch({ embedding_model: event.target.value })}
        />
      </Field>
      <Field
        label={translate('settings.rerankDefault')}
        hint={translate('settings.rerankDefaultHelp')}
        htmlFor="settings-rerank-default"
      >
        <Input
          id="settings-rerank-default"
          data-testid="rerank-default"
          className="font-mono"
          maxLength={4096}
          value={draft.rerank_model}
          onChange={(event) => patch({ rerank_model: event.target.value })}
        />
      </Field>
      <SaveRow onSave={() => void save()} saving={saving} dirty={dirty} />
    </div>
  );
}

/**
 * Tools inside Settings.
 *
 * The tools page brings its own heading, catalog queries and dialogs; wrapping it
 * here (instead of re-implementing MCP server management in a settings form) is
 * what keeps one source of truth for the catalog. `overflow-auto` because the
 * sheet's content area is a fixed height and the server list can be long.
 */
function ToolsTab() {
  return (
    <div className="min-h-0 overflow-auto">
      <ToolsPage />
    </div>
  );
}

function PortsTab() {  const { draft, patch, save, saving, dirty, config } = useConfigForm('ports');
  if (config.isPending || !draft) return <LoadingState label={translate('settings.loading')} />;

  return (
    <div className="flex flex-col gap-5">
      <SectionHeader title={translate('settings.catServer')} />
      <div className="grid grid-cols-2 gap-3">
        <Field
          label={translate('settings.launcherPort')}
          hint={translate('settings.launcherPortHelp')}
          htmlFor="settings-launcher-port"
        >
          <Input
            id="settings-launcher-port"
            type="number"
            min={1}
            max={65535}
            value={draft.launcher_port}
            onChange={(event) => patch({ launcher_port: Number(event.target.value) })}
          />
        </Field>
        <Field label={translate('settings.launcherHost')} hint={translate('settings.launcherHostHelp')}>
          <Input value={draft.launcher_host} readOnly disabled />
        </Field>
        <Field
          label={translate('settings.portStart')}
          hint={translate('settings.portStartHelp')}
          htmlFor="settings-port-start"
        >
          <Input
            id="settings-port-start"
            type="number"
            value={draft.instance_port_start}
            onChange={(event) => patch({ instance_port_start: Number(event.target.value) })}
          />
        </Field>
        <Field
          label={translate('settings.portEnd')}
          hint={translate('settings.portEndHelp')}
          htmlFor="settings-port-end"
        >
          <Input
            id="settings-port-end"
            type="number"
            value={draft.instance_port_end}
            onChange={(event) => patch({ instance_port_end: Number(event.target.value) })}
          />
        </Field>
        <Field
          label={translate('settings.residentMax')}
          hint={translate('settings.residentMaxHelp')}
          htmlFor="settings-resident-max"
        >
          <Input
            id="settings-resident-max"
            type="number"
            min={0}
            max={16}
            value={draft.resident_max}
            onChange={(event) => patch({ resident_max: Number(event.target.value) })}
          />
        </Field>
        <Field
          label={translate('settings.residentIdleSeconds')}
          hint={translate('settings.residentIdleSecondsHelp')}
          htmlFor="settings-resident-idle"
        >
          <Input
            id="settings-resident-idle"
            type="number"
            min={0}
            max={86400}
            value={draft.resident_idle_seconds}
            onChange={(event) => patch({ resident_idle_seconds: Number(event.target.value) })}
          />
        </Field>
        <Field
          label={translate('settings.residentHeadroom')}
          hint={translate('settings.residentHeadroomHelp')}
          htmlFor="settings-resident-headroom"
        >
          <Input
            id="settings-resident-headroom"
            type="number"
            min={0}
            max={64}
            step={0.5}
            value={draft.resident_vram_headroom_gib}
            onChange={(event) => patch({ resident_vram_headroom_gib: Number(event.target.value) })}
          />
        </Field>
      </div>
      <p className="text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
        {translate('settings.restartHint')}
      </p>
      <SaveRow onSave={() => void save()} saving={saving} dirty={dirty} />
    </div>
  );
}

function ServingTab() {
  const { draft, patch, save, saving, dirty, config } = useConfigForm('serving');
  const client = useQueryClient();
  const [draftKey, setDraftKey] = useState('');
  // Same source of truth as `ServingPage`: the key itself is redacted everywhere,
  // so "is it set" comes from the status route, not from the config draft.
  const status = useQuery({
    queryKey: ['api-server', 'status'],
    queryFn: apiServerApi.status,
    refetchInterval: 5_000,
  });
  const keyConfigured = Boolean(status.data?.key_configured);

  const applyKey = useMutation({
    mutationFn: async (next: string) => {
      await systemApi.updateConfig({ api_server_key: next });
      await apiServerApi.restart();
    },
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ['system', 'config'] });
      void client.invalidateQueries({ queryKey: ['api-server'] });
      toast.success(translate('settings.saved'));
    },
    onError: (error) =>
      toast.error(localizeBackendError(error instanceof Error ? error.message : error)),
  });

  const clearKey = useMutation({
    mutationFn: () => apiServerApi.clearKey(),
    onSuccess: () => {
      setDraftKey('');
      void client.invalidateQueries({ queryKey: ['system', 'config'] });
      void client.invalidateQueries({ queryKey: ['api-server'] });
      toast.success(translate('settings.apiServerKeyCleared'));
    },
    onError: (error) =>
      toast.error(localizeBackendError(error instanceof Error ? error.message : error)),
  });

  if (config.isPending || !draft) return <LoadingState label={translate('settings.loading')} />;

  return (
    <div className="flex flex-col gap-5">
      <SectionHeader title={translate('settings.catApiServer')} />
      <Switch
        checked={Boolean(draft.api_server_enabled)}
        onCheckedChange={(next) => patch({ api_server_enabled: next })}
        label={translate('settings.apiServerEnabled')}
        description={translate('settings.apiServerEnabledHelp')}
      />
      <div className="grid grid-cols-2 gap-3">
        <Field
          label={translate('settings.apiServerPort')}
          hint={translate('settings.apiServerPortHelp')}
          htmlFor="settings-api-port"
        >
          <Input
            id="settings-api-port"
            type="number"
            value={draft.api_server_port}
            onChange={(event) => patch({ api_server_port: Number(event.target.value) })}
          />
        </Field>
        <Field label={translate('apiServer.key')} hint={translate('apiServer.keyKeepHint')}>
          <div className="flex flex-col gap-2">
            <p
              className="text-[length:var(--text-xs)] text-[var(--text-secondary)]"
              data-testid="settings-api-server-key-state"
            >
              {keyConfigured
                ? translate('apiServer.keySet')
                : translate('apiServer.keyUnset')}
            </p>
            {!keyConfigured ? (
              <p className="text-[length:var(--text-2xs)] text-[var(--warning)]">
                {translate('apiServer.keyRequired')}
              </p>
            ) : null}
            <Input
              id="settings-api-key"
              type="password"
              autoComplete="new-password"
              value={draftKey}
              onChange={(event) => setDraftKey(event.target.value)}
              placeholder={
                keyConfigured ? translate('apiServer.keyKeepHint') : translate('apiServer.keyRequired')
              }
              trailing={
                draftKey ? (
                  <Button
                    size="sm"
                    variant="ghost"
                    loading={applyKey.isPending}
                    onClick={() => {
                      applyKey.mutate(draftKey);
                      setDraftKey('');
                    }}
                  >
                    {translate('apiServer.save')}
                  </Button>
                ) : undefined
              }
            />
            <div className="flex flex-wrap gap-2">
              <Button
                type="button"
                size="sm"
                variant="secondary"
                data-testid="settings-api-key-generate"
                loading={applyKey.isPending}
                onClick={() => {
                  // A gateway with an empty key refuses to start, so generating one
                  // and applying it in the same click keeps the switch honest.
                  const next = generateApiKey();
                  setDraftKey(next);
                  applyKey.mutate(next);
                }}
              >
                {translate('apiServer.keyGenerate')}
              </Button>
              {keyConfigured ? (
                <Button
                  type="button"
                  size="sm"
                  variant="dangerGhost"
                  loading={clearKey.isPending}
                  onClick={() => clearKey.mutate()}
                >
                  {translate('settings.apiServerClearKey')}
                </Button>
              ) : null}
            </div>
          </div>
        </Field>
      </div>
      <Field
        label={translate('settings.apiServerCors')}
        hint={translate('settings.apiServerCorsHelp')}
        htmlFor="settings-cors"
      >
        <Input
          id="settings-cors"
          value={draft.api_server_cors_origins}
          onChange={(event) => patch({ api_server_cors_origins: event.target.value })}
          placeholder="http://127.0.0.1:3000"
          className="font-mono"
        />
      </Field>
      <Switch
        checked={Boolean(draft.api_server_log_requests)}
        onCheckedChange={(next) => patch({ api_server_log_requests: next })}
        label={translate('settings.apiServerLogRequests')}
        description={translate('settings.apiServerLogRequestsHelp')}
      />
      <SaveRow onSave={() => void save()} saving={saving} dirty={dirty} />
    </div>
  );
}

export { Check, Download, Laptop, Moon };
