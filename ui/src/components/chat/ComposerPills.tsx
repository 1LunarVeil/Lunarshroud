import { useQuery } from '@tanstack/react-query';
import { BookOpen, FolderOpen, Globe, Loader2, Settings2, ShieldCheck, Wrench } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { knowledgeApi, toolsApi } from '@/lib/api';
import { PERMISSION_LEVELS, type PermissionLevel } from '@/features/chat/permissions';
import { translate } from '@/lib/i18n';
import { useUiStore } from '@/lib/stores/ui';
import { cn } from '@/lib/utils';
import { KnowledgeMultiSelect } from '@/features/chat/KnowledgeMultiSelect';
import {
  builtinCheckedState,
  mcpServerChecked,
  toggledEnabledMcpServers,
  toggledEnabledTools,
} from '@/features/chat/toolSelection';
import { CHAT_TOOLS_NEEDING_ROOT } from '@/lib/ported/chatTools';
import {
  TOOL_GROUP_LABEL_KEYS,
  TOOL_GROUP_ORDER,
  toolDisplay,
  toolUnavailableText,
  type ToolGroup,
} from '@/features/tools/toolLabels';

/**
 * The composer's pill row: the chat input becomes the first-class surface for
 * what this conversation may reach (Cherry Studio's composer pills).
 *
 * Four pills, each one a view of **the conversation's own record**:
 * - 工具 — a popover over `GET /api/tools/catalog`; writes `params.enabled_tools`
 *   (the per-conversation allow-list) and `params.enabled_mcp_servers`, and owns
 *   the authorized-folder picker (a folder is what unlocks the filesystem tools).
 * - 联网搜索 — toggles `params.web_search`; rendered only when the global gate
 *   could ever pass (`web_search_enabled`), because a pill that cannot work is
 *   worse than no pill.
 * - 知识库 — binds `knowledge_base_ids` (the multi-select the inspector shares),
 *   with the legacy `knowledge_base_id` column mirrored from `ids[0]`.
 * - 权限 — the consent dial. There is **no Agent-mode pill**: the toggle it used to
 *   write was consumed by nothing after the project model landed (2026-11-30).
 *
 * One load-bearing rule (AGENTS §2.27): the pills are floating controls, but they
 * never keep a parallel copy of the conversation state — every write goes through
 * `onPatchParams` / `onSetKnowledgeBases`, which are the same mutations the
 * inspector's IntegrationsView flows through. A pill and the inspector therefore
 * cannot disagree about what this conversation is allowed to do.
 */

/**
 * Composer tool icons (2026-11-28).
 *
 * **No rings.** The previous chrome was a bordered pill; the user read the pair of
 * outlined circles as decoration ("不用搞个圈圈"). These are bare glyphs: the icon
 * carries the meaning, colour carries the state (accent = on, tertiary = off), and
 * the name lives in the tooltip and `aria-label`. The hit target stays 28px so the
 * touch/click floor from §2.36 is unaffected.
 */
const PILL_BASE = cn(
  'relative grid size-7 place-items-center rounded-[var(--radius-sm)]',
  'transition-colors duration-100',
  'hover:bg-[var(--hover)]',
  'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
  'disabled:cursor-not-allowed',
);

function PillShell({
  testId,
  label,
  tip,
  active = false,
  unavailable = false,
  open = false,
  hasPopup = false,
  buttonRef,
  onClick,
  children,
}: {
  testId: string;
  label: string;
  tip: string;
  active?: boolean;
  /**
   * Rendered as `aria-disabled` rather than the native attribute: an unavailable
   * web-search pill must stay clickable so its click can explain the reason and
   * jump to the matching Settings tab. A native `disabled` button swallows the
   * click, which is exactly how the "go configure it" affordance silently died.
   */
  unavailable?: boolean;
  open?: boolean;
  hasPopup?: boolean;
  /** Popover anchors need the button node: the dismiss-on-outside-click check. */
  buttonRef?: React.Ref<HTMLButtonElement>;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      ref={buttonRef}
      data-testid={testId}
      onClick={onClick}
      aria-disabled={unavailable || undefined}
      aria-pressed={hasPopup ? undefined : active}
      aria-expanded={hasPopup ? open : undefined}
      aria-haspopup={hasPopup ? 'true' : undefined}
      aria-label={tip || label}
      title={tip || label}
      className={cn(
        PILL_BASE,
        active
          ? 'text-[var(--accent-text)]'
          : 'text-[var(--text-tertiary)] hover:text-[var(--text)]',
        unavailable && 'text-[var(--text-quaternary)] hover:bg-transparent hover:text-[var(--text-quaternary)]',
      )}
    >
      {children}
    </button>
  );
}

/**
 * A popover panel anchored above the pill (the composer sits at the window's
 * bottom edge; opening downward would clip). Width is capped so the panel never
 * outgrows a narrow pane, and the body scrolls.
 */
function PillPopover({
  open,
  panelRef,
  children,
  width = 'w-[min(20rem,calc(100vw-2rem))]',
}: {
  open: boolean;
  panelRef: React.RefObject<HTMLDivElement | null>;
  children: React.ReactNode;
  width?: string;
}) {
  if (!open) return null;
  return (
    <div
      ref={panelRef}
      className={cn(
        'absolute bottom-[calc(100%+6px)] start-0 z-[var(--z-popover)] flex flex-col',
        'overflow-hidden rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--surface)]',
        'shadow-[var(--shadow-pop)]',
        width,
      )}
    >
      {children}
    </div>
  );
}

function PopoverSection({ title }: { title: string }) {
  return (
    <p className="border-b border-[var(--border)] bg-[var(--surface-sunken)] px-2.5 py-1 text-[length:var(--text-2xs)] font-medium text-[var(--text-tertiary)]">
      {title}
    </p>
  );
}

function CheckRow({
  label,
  description,
  hint,
  onHintClick,
  badge,
  checked,
  disabled = false,
  onToggle,
  testId,
}: {
  label: string;
  description?: string;
  hint?: string;
  onHintClick?: () => void;
  badge?: React.ReactNode;
  checked: boolean;
  disabled?: boolean;
  onToggle: () => void;
  testId?: string;
}) {
  return (
    <label
      className={cn(
        'flex items-start gap-2 px-2.5 py-1.5',
        disabled
          ? 'cursor-not-allowed opacity-70'
          : 'cursor-pointer hover:bg-[var(--hover)]',
      )}
    >
      <input
        type="checkbox"
        data-testid={testId}
        checked={checked}
        disabled={disabled}
        onChange={() => onToggle()}
        className="mt-0.5 shrink-0 accent-[var(--accent)]"
      />
      <span className="min-w-0 flex-1">
        <span className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5">
          <span className="text-[length:var(--text-xs)] text-[var(--text)]">{label}</span>
          {badge}
        </span>
        {description ? (
          <span className="mt-0.5 block text-[length:var(--text-2xs)] leading-[var(--leading-relaxed)] text-[var(--text-secondary)]">
            {description}
          </span>
        ) : null}
        {hint ? (
          onHintClick ? (
            <button
              type="button"
              onClick={(event) => {
                // Inside a <label>: never toggle the checkbox when following the hint.
                event.preventDefault();
                event.stopPropagation();
                onHintClick();
              }}
              className="mt-0.5 block text-start text-[length:var(--text-2xs)] text-[var(--accent-text)] hover:underline"
            >
              {hint}
            </button>
          ) : (
            <span className="mt-0.5 block text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
              {hint}
            </span>
          )
        ) : null}
      </span>
    </label>
  );
}

/**
 * Root-folder gate for the tools popover. Mirrors the tools whose execution
 * actually resolves against the authorized folder — never `risk !== 'normal'`
 * (which wrongly disabled `memory_*`, `web_*` and `sub_agent`).
 */
const ROOT_GATED_TOOL_NAMES: ReadonlySet<string> = new Set(
  [...CHAT_TOOLS_NEEDING_ROOT, 'kb_manage'].filter((name) => name !== 'sub_agent'),
);

/** Exported pure predicate so tests can pin the popover's disable rule. */
export function toolPopoverGate(
  tool: { name: string; available: boolean },
  hasRoot: boolean,
): { disabled: boolean; needsRoot: boolean } {
  const needsRoot = !hasRoot && ROOT_GATED_TOOL_NAMES.has(tool.name);
  return { disabled: !tool.available || needsRoot, needsRoot };
}

/** Explicit 7-tool file preset; matches CORE_DEFAULT_ROOT_TOOLS on the server. */
export const FILE_CORE_PRESET_TOOLS: readonly string[] = [
  'read_file',
  'grep_search',
  'file_glob_search',
  'list_directory',
  'write_file',
  'edit_file',
  'run_command',
];

export type ToolPresetId = 'smart' | 'chat-only' | 'file-core' | 'custom';

/** Identify which scenario preset `params.enabled_tools` currently expresses. */
export function activeToolPreset(params: Record<string, unknown> | null | undefined): ToolPresetId {
  const value = params?.enabled_tools;
  if (!Array.isArray(value)) return 'smart';
  if (value.length === 0) return 'chat-only';
  if (
    value.length === FILE_CORE_PRESET_TOOLS.length &&
    FILE_CORE_PRESET_TOOLS.every((name) => value.includes(name))
  ) {
    return 'file-core';
  }
  return 'custom';
}

function riskBadge(risk: string): React.ReactNode {
  const key =
    risk === 'write'
      ? 'tools.risk.write'
      : risk === 'command'
        ? 'tools.risk.command'
        : risk === 'high'
          ? 'tools.risk.high'
          : 'tools.risk.normal';
  return (
    <span className="shrink-0 rounded-[var(--radius-pill)] bg-[var(--surface-sunken)] px-1.5 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
      {translate(key)}
    </span>
  );
}

function ToolsPopoverBody({
  params,
  onPatchParams,
  toolRoot,
  onChooseToolRoot,
  onClearToolRoot,
  close,
}: {
  params: Record<string, unknown>;
  onPatchParams: (changes: Record<string, unknown>) => void | Promise<void>;
  toolRoot: string | null;
  onChooseToolRoot: () => void | Promise<void>;
  onClearToolRoot: () => void | Promise<void>;
  close: () => void;
}) {
  const catalog = useQuery({
    queryKey: ['tools', 'catalog'],
    queryFn: toolsApi.catalog,
    staleTime: 30_000,
  });
  const builtins = catalog.data?.builtins ?? [];
  const mcpEnabled = catalog.data?.mcp_enabled !== false;
  const servers = catalog.data?.mcp_servers ?? [];
  const names = builtins.map((item) => item.name);
  const { allChecked, checked } = builtinCheckedState(params, names);
  const preset = activeToolPreset(params);
  const presetHintKey =
    preset === 'smart'
      ? 'chat.toolPresetHintSmart'
      : preset === 'chat-only'
        ? 'chat.toolPresetHintChatOnly'
        : preset === 'file-core'
          ? 'chat.toolPresetHintFileCore'
          : 'chat.toolPresetHintCustom';
  const navigate = useUiStore((state) => state.navigate);
  const locale = useUiStore((state) => state.locale);
  const hasRoot = Boolean(String(toolRoot ?? '').trim());
  const [filter, setFilter] = useState('');

  const readyCount = builtins.filter(
    (tool) => !toolPopoverGate(tool, hasRoot).disabled,
  ).length;
  const needle = filter.trim().toLowerCase();
  const filteredBuiltins = needle
    ? builtins.filter((tool) => {
        const display = toolDisplay(tool.name, locale);
        return [tool.name, display.nameZh, display.nameEn, display.descZh, display.descEn]
          .join(' ')
          .toLowerCase()
          .includes(needle);
      })
    : builtins;
  const groupedBuiltins = TOOL_GROUP_ORDER.map((group) => ({
    group,
    items: filteredBuiltins.filter((tool) => toolDisplay(tool.name, locale).group === group),
  })).filter((entry) => entry.items.length > 0);

  return (
    <>
      <div data-testid="pill-tool-presets" className="border-b border-[var(--border)] px-2.5 py-2">
        <p className="mb-1 text-[length:var(--text-2xs)] font-medium text-[var(--text-tertiary)]">
          {translate('chat.toolPresetTitle')}
        </p>
        <div className="flex flex-wrap gap-1">
          {(
            [
              ['smart', 'chat.toolPresetSmart', 'pill-tool-preset-smart'],
              ['chat-only', 'chat.toolPresetChatOnly', 'pill-tool-preset-chat-only'],
              ['file-core', 'chat.toolPresetFileCore', 'pill-tool-preset-file-core'],
            ] as const
          ).map(([id, labelKey, testId]) => (
            <button
              key={id}
              type="button"
              data-testid={testId}
              aria-pressed={preset === id}
              onClick={() =>
                void onPatchParams({
                  enabled_tools:
                    id === 'smart' ? null : id === 'chat-only' ? [] : [...FILE_CORE_PRESET_TOOLS],
                })
              }
              className={cn(
                'rounded-[var(--radius-pill)] border px-2 py-0.5 text-[length:var(--text-2xs)]',
                preset === id
                  ? 'border-[var(--accent)] bg-[var(--accent-subtle)] text-[var(--accent-text)]'
                  : 'border-[var(--border-control)] text-[var(--text-secondary)] hover:bg-[var(--hover)]',
              )}
            >
              {translate(labelKey)}
            </button>
          ))}
        </div>
        <p
          data-testid="pill-tool-preset-desc"
          className="mt-1 text-[length:var(--text-2xs)] leading-[var(--leading-relaxed)] text-[var(--text-secondary)]"
        >
          {translate(presetHintKey)}
        </p>
      </div>
      {/*
        **The authorized folder lives here now** (2026-11-30).

        It used to be a permanent strip under the transcript (`ToolFolderBar`) that
        stated the same sentence in every conversation. That was a status bar for a
        *capability*, and the user's report was blunt: "工具目录提醒更是云里雾里".

        This popover is where the capability is decided — it lists the tools, and a
        write/command tool is disabled with "needs a folder" right above it. Keeping
        the folder picker in the same panel means the explanation and the fix sit
        together, instead of a sentence the reader cannot act on.
      */}
      <div
        data-testid="pill-tool-root"
        className="flex items-center gap-1.5 border-b border-[var(--border)] px-2.5 py-2"
      >
        <FolderOpen size={12} aria-hidden="true" className="shrink-0 text-[var(--text-tertiary)]" />
        <span
          className="min-w-0 flex-1 truncate text-[length:var(--text-2xs)] text-[var(--text-secondary)]"
          title={toolRoot ?? undefined}
        >
          {toolRoot || translate('chat.toolNoRoot')}
        </span>
        <button
          type="button"
          data-testid="pill-choose-tool-root"
          onClick={() => void onChooseToolRoot()}
          className="h-5 shrink-0 rounded-[var(--radius-xs)] border border-[var(--border-control)] px-1.5 text-[length:var(--text-2xs)] text-[var(--text-secondary)] hover:bg-[var(--hover)]"
        >
          {translate('settings.browse')}
        </button>
        {hasRoot ? (
          <button
            type="button"
            data-testid="pill-clear-tool-root"
            onClick={() => void onClearToolRoot()}
            className="h-5 shrink-0 rounded-[var(--radius-xs)] px-1.5 text-[length:var(--text-2xs)] text-[var(--text-tertiary)] hover:bg-[var(--hover)]"
          >
            {translate('chat.toolRootClear')}
          </button>
        ) : null}
      </div>
      <div className="min-h-0 max-h-[min(28rem,60vh)] overflow-y-auto" data-testid="pill-tools-panel">
        <PopoverSection title={translate('chat.pillSectionBuiltins')} />
        {catalog.isLoading ? (
          <p className="flex items-center gap-1.5 px-2.5 py-2 text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
            <Loader2 size={12} className="animate-spin" aria-hidden="true" />
            {translate('common.loading')}
          </p>
        ) : null}
        <p className="px-2.5 pt-1 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
          {translate('chat.pillToolsUsableCount', {
            total: builtins.length,
            ready: readyCount,
          })}
        </p>
        <div className="px-2.5 pt-1.5">
          <input
            type="search"
            data-testid="pill-tools-filter"
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
            placeholder={translate('chat.pillToolsFilterPlaceholder')}
            aria-label={translate('chat.pillToolsFilterPlaceholder')}
            className="h-7 w-full rounded-[var(--radius-sm)] border border-[var(--border-control)] bg-[var(--surface)] px-2 text-[length:var(--text-2xs)] outline-none placeholder:text-[var(--text-tertiary)] focus-visible:border-[var(--border-focus)]"
          />
        </div>
        <div title={translate('chat.pillToolsMasterHint')}>
          <CheckRow
            testId="pill-tools-all"
            label={translate('chat.pillMasterAll')}
            checked={allChecked}
            onToggle={() => {
              // The master row writes null (absent = server smart default); the
              // preset row above states what smart default vs pure chat means.
              void onPatchParams({ enabled_tools: null });
            }}
          />
        </div>
        {groupedBuiltins.map(({ group, items }) => (
          <div key={group}>
            <p className="bg-[var(--surface-sunken)] px-2.5 py-0.5 text-[length:var(--text-2xs)] font-medium text-[var(--text-tertiary)]">
              {translate(TOOL_GROUP_LABEL_KEYS[group])}
            </p>
            {items.map((tool) => {
              const { disabled, needsRoot } = toolPopoverGate(tool, hasRoot);
              const display = toolDisplay(tool.name, locale);
              const hint = !tool.available
                ? (toolUnavailableText(tool.unavailable_reason, locale) ||
                  translate('tools.unavailable'))
                : needsRoot
                  ? translate('chat.pillToolsNeedRootAbove')
                  : undefined;
              return (
                <CheckRow
                  key={tool.name}
                  testId={`pill-tool-${tool.name}`}
                  label={display.name}
                  description={`${display.desc} (${tool.name})`}
                  hint={hint}
                  onHintClick={needsRoot ? () => void onChooseToolRoot() : undefined}
                  badge={
                    <>
                      {group === 'web' ? (
                        <span className="shrink-0 rounded-[var(--radius-pill)] bg-[var(--surface-sunken)] px-1.5 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                          {translate(TOOL_GROUP_LABEL_KEYS[group as ToolGroup])}
                        </span>
                      ) : (
                        riskBadge(tool.risk)
                      )}
                      <span className="shrink-0 text-[length:var(--text-2xs)] text-[var(--text-quaternary)]">
                        {translate(
                          tool.approval === 'every_call'
                            ? 'tools.approval.every_call'
                            : tool.approval === 'per_dial'
                              ? 'tools.approval.per_dial'
                              : 'tools.approval.never',
                        )}
                      </span>
                    </>
                  }
                  // A greyed-out row never shows a blue checkmark: it cannot run now.
                  checked={!disabled && checked.has(tool.name)}
                  disabled={disabled}
                  onToggle={() => {
                    const next = toggledEnabledTools(
                      params,
                      tool.name,
                      !checked.has(tool.name),
                      names,
                    );
                    void onPatchParams({ enabled_tools: next });
                  }}
                />
              );
            })}
          </div>
        ))}
        {builtins.length > 0 && groupedBuiltins.length === 0 ? (
          <p className="px-2.5 py-3 text-center text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
            {translate('chat.pillToolsNoMatch')}
          </p>
        ) : null}

        <PopoverSection title={translate('chat.pillSectionMcp')} />
        {!mcpEnabled ? (
          <p className="px-2.5 py-2 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
            {translate('chat.pillMcpDisabled')}
          </p>
        ) : servers.length === 0 ? (
          <p className="px-2.5 py-2 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
            {translate('tools.mcp.emptyTitle')}
          </p>
        ) : (
          servers.map((server) => (
            <CheckRow
              key={server.id}
              testId={`pill-mcp-${server.id}`}
              label={server.name}
              badge={
                <span className="shrink-0 text-[length:var(--text-2xs)] tnum text-[var(--text-tertiary)]">
                  {translate('tools.mcp.toolCount', { count: server.tool_count })}
                </span>
              }
              checked={mcpServerChecked(params, server.id)}
              onToggle={() => {
                const next = toggledEnabledMcpServers(params, server.id, !mcpServerChecked(params, server.id));
                void onPatchParams({ enabled_mcp_servers: next });
              }}
            />
          ))
        )}
      </div>
      <button
        type="button"
        data-testid="pill-manage-tools"
        onClick={() => {
          close();
          navigate('tools');
        }}
        className="flex items-center gap-1.5 border-t border-[var(--border)] px-2.5 py-2 text-start text-[length:var(--text-xs)] text-[var(--text-secondary)] hover:bg-[var(--hover)]"
      >
        <Settings2 size={13} aria-hidden="true" />
        {translate('chat.pillManageTools')}
      </button>
    </>
  );
}

function KnowledgePopoverBody({
  knowledgeBaseIds,
  onSetKnowledgeBases,
  close,
}: {
  knowledgeBaseIds: string[];
  onSetKnowledgeBases: (ids: string[]) => void | Promise<void>;
  close: () => void;
}) {
  const knowledge = useQuery({ queryKey: ['knowledge'], queryFn: knowledgeApi.list, staleTime: 30_000 });
  const bases = knowledge.data?.bases ?? [];
  const navigate = useUiStore((state) => state.navigate);
  return (
    <div data-testid="pill-knowledge-panel" className="flex min-h-0 flex-col">
      <KnowledgeMultiSelect
        bases={bases}
        value={knowledgeBaseIds}
        onChange={(ids) => void onSetKnowledgeBases(ids)}
        testIdPrefix="pill-knowledge"
        onManage={() => {
          close();
          navigate('knowledge');
        }}
        className="max-h-[min(20rem,50vh)]"
      />
    </div>
  );
}

export interface ComposerPillsProps {
  /** The composer's own disable state (no instance) — pills never exceed it. */
  disabled: boolean;
  params: Record<string, unknown>;
  /** The conversation's full binding, in selection order (first = primary). */
  knowledgeBaseIds: string[];
  /** Same mutation the inspector flows through — never a parallel store. */
  onPatchParams: (changes: Record<string, unknown>) => void | Promise<void>;
  onSetKnowledgeBases: (ids: string[]) => void | Promise<void>;
  toolRoot: string | null;
  /** Authorize / revoke the folder the filesystem tools resolve against. */
  onChooseToolRoot: () => void | Promise<void>;
  onClearToolRoot: () => void | Promise<void>;
  /**
   * 联网搜索可用性，**由后端判定**（`/api/system/config` 的
   * `web_search_available`，来自 `core.web_fetch.gate_reason()`）。全局开关关闭、
   * 服务商缺端点（searxng/custom）或缺密钥（tavily）时均为 false；默认的
   * wikipedia 免端点，因此端点为空也可以为 true。
   */
  webSearchAvailable: boolean;
  /** 不可用时后端给出的可读原因；可用时为 null。直接作为图标 tooltip。 */
  webSearchUnavailableReason: string | null;
  /**
   * The consent dial (`agent_tool_permission`), shown and changeable here.
   *
   * It used to live only in Settings → Security, and only the (nonexistent)
   * workbench read it — so the most consequential per-turn decision in an agent
   * UI was three screens away from the composer and had no effect on chat. The
   * reference workbenches put it exactly here, next to the model name, because it
   * is a property of *this turn's* autonomy.
   */
  permissionLevel: string;
  onSetPermissionLevel: (level: PermissionLevel) => void;
}

export function ComposerPills({
  disabled,
  params,
  knowledgeBaseIds,
  onPatchParams,
  onSetKnowledgeBases,
  toolRoot,
  onChooseToolRoot,
  onClearToolRoot,
  webSearchAvailable,
  webSearchUnavailableReason,
  permissionLevel,
  onSetPermissionLevel,
}: ComposerPillsProps) {
  const [openPill, setOpenPill] = useState<'tools' | 'knowledge' | 'permission' | null>(null);
  const openSettings = useUiStore((state) => state.openSettings);
  const toolsButtonRef = useRef<HTMLButtonElement | null>(null);
  const toolsPanelRef = useRef<HTMLDivElement | null>(null);
  const knowledgeButtonRef = useRef<HTMLButtonElement | null>(null);
  const knowledgePanelRef = useRef<HTMLDivElement | null>(null);
  const permissionButtonRef = useRef<HTMLButtonElement | null>(null);
  const permissionPanelRef = useRef<HTMLDivElement | null>(null);

  /*
    One dismissal effect for whichever popover is open. Two independent effects
    (one per popover) would cross-fire: with the knowledge popover open, the tools
    effect would also see "open", find the click outside *its* panel, and close
    the knowledge popover the moment the user pressed anything.
  */
  useEffect(() => {
    if (!openPill) return;
    const button =
      openPill === 'tools'
        ? toolsButtonRef
        : openPill === 'knowledge'
          ? knowledgeButtonRef
          : permissionButtonRef;
    const panel =
      openPill === 'tools'
        ? toolsPanelRef
        : openPill === 'knowledge'
          ? knowledgePanelRef
          : permissionPanelRef;
    const onOutsideClick = (event: MouseEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (panel.current?.contains(target)) return;
      if (button.current?.contains(target)) return;
      setOpenPill(null);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setOpenPill(null);
        button.current?.focus();
      }
    };
    // `click`, not `pointerdown` — see ChatSidebarList: dismissing on pointerdown
    // unmounts the row mid-click and the row's own handler never runs.
    document.addEventListener('click', onOutsideClick);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('click', onOutsideClick);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [openPill]);

  const toolsOpen = openPill === 'tools';
  const knowledgeOpen = openPill === 'knowledge';
  const permissionOpen = openPill === 'permission';

  /*
    **The pill row is never inert** (2026-11-29).

    It was `pointer-events-none` whenever there was no conversation *or* no running
    instance. Both conditions are wrong for these controls:

    - No conversation yet is the normal state of a new chat; the page now creates
      one on first pill use.
    - No instance is also fine: choosing a tool set, binding a knowledge base or
      pre-setting the consent level are **preparations for a chat that does not
      exist yet**. Gating them on a running model meant the entire panel was dead
      until the user had launched one, which is backwards — you configure first,
      then start.

    Individual controls still respect their own gates (web search needs its global
    switch and endpoint; the popovers need their data). What is gone is a blanket
    "this row does nothing" state that swallowed clicks without saying why.
  */
  /*
    Two different disabled states, because the controls fall into two groups:

    - **Preparation** (permission level, tool set, knowledge base, web-search
      preference) is meaningful before a model exists. These are never inert; the
      page materialises a conversation on first use.
    - **Live-only** actions (none in this row today) would need a running instance.

    `disabled` therefore only reflects "the composer itself is unusable". The web
    search pill has its own extra gate and says why it is off.
  */
  /*
    Deliberately not derived from `disabled` (no running instance): every control in
    this row is a *preparation* for a chat — the consent level, the tool set, the
    knowledge binding, the search preference — and gating them on a launched model
    made the whole panel dead until one existed. That is the state a new user starts
    in, and four of the composer's five controls were unclickable there.
  */
  const inert = false;
  // `disabled` (no instance) no longer gates preparation controls. It is kept for
  // the one action that would write into a stream: toggling search while the gate
  // is open still needs a conversation, which the page creates on demand — so the
  // prop is used only to reflect "nothing to talk to" in the tooltip.
  const noInstance = disabled;
  const webSearchOn = params.web_search === true;

  return (
    <div
      data-testid="composer-pills"
      className={cn('flex min-w-0 items-center gap-1')}
      role="group"
      aria-label={translate('chat.pillRow')}
    >
      {/*
        **Consent level.** A text pill, not a bare icon: the level's name is the
        information ("Approve for me" vs "Ask me"), and hiding it behind an icon
        would make the single most consequential setting invisible. Reads like
        Unsloth's / LM Studio's control at the left edge of the composer.
      */}
      <div className="relative flex min-w-0">
        <button
          type="button"
          ref={permissionButtonRef}
          data-testid="pill-permission"
          aria-haspopup="true"
          aria-expanded={permissionOpen}
          aria-label={translate('chat.pillPermission', {
            level: translate(`chat.permissionLevel.${permissionLevel}`),
          })}
          title={translate(`chat.permissionLevelHelp.${permissionLevel}`)}
          disabled={false}
          onClick={() => setOpenPill(permissionOpen ? null : 'permission')}
          className={cn(
            'flex h-7 min-w-0 items-center gap-1.5 rounded-[var(--radius-sm)] px-1.5',
            'text-[length:var(--text-xs)] transition-colors',
            'hover:bg-[var(--hover)]',
            'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
            inert && 'cursor-not-allowed text-[var(--text-quaternary)]',
            permissionLevel === 'full'
              ? 'text-[var(--danger)]'
              : 'text-[var(--text-tertiary)] hover:text-[var(--text)]',
          )}
        >
          <ShieldCheck size={14} aria-hidden="true" />
          <span className="hidden max-w-[9rem] truncate sm:inline">
            {translate(`chat.permissionLevel.${permissionLevel}`)}
          </span>
        </button>
        <PillPopover open={permissionOpen} panelRef={permissionPanelRef} width="w-[min(21rem,calc(100vw-2rem))]">
          <p className="border-b border-[var(--border)] bg-[var(--surface-sunken)] px-2.5 py-1.5 text-[length:var(--text-2xs)] font-medium text-[var(--text-secondary)]">
            {translate('chat.pillPermissionTitle')}
          </p>
          <div className="flex flex-col p-1" role="radiogroup" aria-label={translate('chat.pillPermissionTitle')}>
            {PERMISSION_LEVELS.map((level) => {
              const active = permissionLevel === level;
              return (
                <button
                  key={level}
                  type="button"
                  role="radio"
                  aria-checked={active}
                  data-testid={`permission-${level}`}
                  onClick={() => {
                    onSetPermissionLevel(level);
                    setOpenPill(null);
                  }}
                  className={cn(
                    'flex flex-col gap-0.5 rounded-[var(--radius-sm)] px-2 py-1.5 text-start',
                    active ? 'bg-[var(--selected)]' : 'hover:bg-[var(--hover)]',
                  )}
                >
                  <span className="flex items-center gap-1.5 text-[length:var(--text-xs)] font-medium text-[var(--text)]">
                    {translate(`chat.permissionLevel.${level}`)}
                    {level === 'full' ? (
                      <span className="rounded-[var(--radius-pill)] bg-[var(--danger-subtle)] px-1.5 text-[length:var(--text-2xs)] text-[var(--danger)]">
                        {translate('chat.permissionFullBadge')}
                      </span>
                    ) : null}
                  </span>
                  <span className="text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                    {translate(`chat.permissionLevelHelp.${level}`)}
                  </span>
                </button>
              );
            })}
          </div>
          <p className="border-t border-[var(--border)] px-2.5 py-1.5 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
            {translate('chat.pillPermissionEgress')}
          </p>
        </PillPopover>
      </div>

      {/*
        Tools pill. A popover (aria-haspopup), not a toggle: its state lives in the
        checkbox rows, not in the pill itself.
      */}
      <div className="relative flex min-w-0">
        <PillShell
          testId="pill-tools"
          label={translate('chat.pillTools')}
          tip={translate('chat.pillToolsTip')}
          hasPopup
          open={toolsOpen}
          active={toolsOpen || hasAnyToolRestriction(params)}
          buttonRef={toolsButtonRef}
          onClick={() => setOpenPill(toolsOpen ? null : 'tools')}
        >
          <Wrench size={14} aria-hidden="true" />
        </PillShell>
        <PillPopover
          open={toolsOpen}
          panelRef={toolsPanelRef}
          width="w-[min(26rem,calc(100vw-2rem))]"
        >
          <ToolsPopoverBody
            params={params}
            onPatchParams={onPatchParams}
            toolRoot={toolRoot}
            onChooseToolRoot={onChooseToolRoot}
            onClearToolRoot={onClearToolRoot}
            close={() => setOpenPill(null)}
          />
        </PillPopover>
      </div>

      {/*
        Web search is **always shown** (2026-11-28). It used to render only when
        the global gate could pass, so a user who had never opened Settings saw
        three icons and no way to discover that search existed. Now the icon is
        present in all states: enabled (toggles), or unavailable (dimmed, with the
        **backend's** reason as the tooltip and a click that opens the search
        settings). 可用性判定只来自 `web_search_available`，不再用端点是否非空
        推断（默认服务商 wikipedia 免端点）。Hiding a capability is not the same
        as explaining why it is unavailable.
      */}
      <PillShell
        testId="pill-web-search"
        label={translate('chat.pillWebSearch')}
        tip={
          // Availability first: when the backend says search cannot run, that is
          // the reason the user must act on — "start an instance first" would be
          // false advice, because the pill stays unusable after one is running.
          !webSearchAvailable
            ? webSearchUnavailableReason ?? translate('chat.pillWebSearchDisabled')
            : noInstance
              ? translate('chat.pillNeedsInstance')
              : translate('chat.pillWebSearchTip')
        }
        unavailable={inert || !webSearchAvailable}
        active={webSearchOn && webSearchAvailable}
        onClick={() => {
          if (!webSearchAvailable) {
            // 不可用时跳到设置里的 Web search 分区（provider / 端点 / 密钥 / 总开关
            // 都在 `search` tab，System 早已只放硬件与运行时）。
            openSettings('search');
            return;
          }
          void onPatchParams({ web_search: !webSearchOn });
        }}
      >
        <Globe size={15} aria-hidden="true" />
      </PillShell>

      {/*
        Knowledge pill: the same multi-select component the inspector renders, so
        the two surfaces cannot drift. Active while at least one base is bound.
      */}
      <div className="relative flex min-w-0">
        <PillShell
          testId="pill-knowledge"
          label={translate('chat.pillKnowledge')}
          tip={translate('chat.pillKnowledgeTip')}
          hasPopup
          open={knowledgeOpen}
          active={knowledgeBaseIds.length > 0}
          buttonRef={knowledgeButtonRef}
          onClick={() => setOpenPill(knowledgeOpen ? null : 'knowledge')}
        >
          <BookOpen size={15} aria-hidden="true" />
        </PillShell>
        <PillPopover open={knowledgeOpen} panelRef={knowledgePanelRef}>
          <KnowledgePopoverBody
            knowledgeBaseIds={knowledgeBaseIds}
            onSetKnowledgeBases={onSetKnowledgeBases}
            close={() => setOpenPill(null)}
          />
        </PillPopover>
      </div>
    </div>
  );
}

/**
 * The tools pill reads as "active" when the conversation restricts or binds
 * tools, so a user who set a restriction can see at a glance that it is still in
 * force without reopening the popover. Pure and catalog-free on purpose: the
 * active hint must not depend on a fetch that may not have happened.
 */
function hasAnyToolRestriction(params: Record<string, unknown>): boolean {
  if (Array.isArray(params.enabled_tools)) return true;
  if (Array.isArray(params.enabled_mcp_servers) && params.enabled_mcp_servers.length) return true;
  return false;
}
