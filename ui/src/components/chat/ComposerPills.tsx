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
 * The composer's capability cluster (Stage C2).
 *
 * The always-visible row keeps a single compact group instead of a crowd of
 * labelled pills:
 * - 权限 — a small mode/permission badge at the left edge (the consent dial);
 * - 工具 / 知识库 / 联网搜索 — one icon cluster sharing the attachment button's
 *   surface, with a closable chip while web search is on;
 * - the popovers below are the full capability editors.
 *
 * Four controls, each a view of **the conversation's own record**:
 * - 工具 — a popover over `GET /api/tools/catalog`; writes `params.enabled_tools`
 *   and `params.enabled_mcp_servers`, and owns the authorized-folder picker.
 * - 联网搜索 — toggles `params.web_search`; `aria-disabled` with the backend's
 *   reason when the global gate is closed, clicking then opens Settings → search.
 * - 知识库 — binds `knowledge_base_ids` (the multi-select the inspector shares).
 * - 权限 — the consent dial (`agent_tool_permission`).
 *
 * One load-bearing rule (AGENTS §2.27): these are floating controls, but they
 * never keep a parallel copy of the conversation state — every write goes through
 * `onPatchParams` / `onSetKnowledgeBases`, the same mutations the inspector uses.
 */

/**
 * Bare glyphs, no rings: the icon carries the meaning, colour carries the state
 * (accent = on, tertiary = off), and the name lives in the tooltip and
 * `aria-label`. The 28px hit target keeps the §2.36 floor intact.
 */
const PILL_BASE = cn(
  'relative grid size-7 shrink-0 place-items-center rounded-[var(--radius-sm)]',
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
   * jump to the matching Settings tab.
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
        unavailable &&
          'text-[var(--text-quaternary)] hover:bg-transparent hover:text-[var(--text-quaternary)]',
      )}
    >
      {children}
    </button>
  );
}

/**
 * Popover anchored above the pill (the composer sits at the window's bottom
 * edge; opening downward would clip). Width is capped so the panel never
 * outgrows a narrow pane, and the body scrolls.
 */
function PillPopover({
  open,
  panelRef,
  align = 'start',
  children,
  width = 'w-[min(20rem,calc(100vw-2rem))]',
}: {
  open: boolean;
  panelRef: React.RefObject<HTMLDivElement | null>;
  align?: 'start' | 'end';
  children: React.ReactNode;
  width?: string;
}) {
  if (!open) return null;
  return (
    <div
      ref={panelRef}
      className={cn(
        'absolute bottom-[calc(100%+6px)] z-[var(--z-popover)] flex flex-col',
        align === 'end' ? 'end-0' : 'start-0',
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
      data-disabled={disabled || undefined}
      className={cn(
        'flex items-start gap-2 px-2.5 py-1.5',
        disabled
          ? 'cursor-not-allowed opacity-60'
          : 'cursor-pointer hover:bg-[var(--hover)]',
      )}
    >
      {/*
        Disabled rows keep a native (disabled, unchecked) checkbox so the existing
        test contract can assert `toBeDisabled()`, but they never paint the accent
        blue that means "checked and usable". Checked rows alone use
        `accent-[var(--accent)]`; disabled rows use a neutral tertiary accent and
        the reason text below the label.
      */}
      <input
        type="checkbox"
        data-testid={testId}
        checked={disabled ? false : checked}
        disabled={disabled}
        onChange={() => onToggle()}
        className={cn(
          'mt-0.5 shrink-0 accent-[var(--accent)]',
          disabled && 'accent-[var(--text-quaternary)]',
        )}
      />
      <span className="min-w-0 flex-1">
        <span className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5">
          <span className="text-[length:var(--text-xs)] text-[var(--text)]">{label}</span>
          {badge}
        </span>
        {description ? (
          <span className="mt-0.5 block truncate text-[length:var(--text-2xs)] leading-[var(--leading-relaxed)] text-[var(--text-secondary)]">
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

/** Explicit 5-tool read-only file inspection preset. */
export const READ_ONLY_FILE_PRESET_TOOLS: readonly string[] = [
  'read_file',
  'file_glob_search',
  'grep_search',
  'list_directory',
  'get_file_info',
];

/** Web-only scenario preset. */
export const WEB_PRESET_TOOLS: readonly string[] = ['web_search', 'web_fetch'];

export type ToolPresetId =
  | 'smart'
  | 'chat-only'
  | 'read-only-files'
  | 'web'
  | 'file-core'
  | 'custom';

function sameToolSet(value: unknown, expected: readonly string[]): boolean {
  return (
    Array.isArray(value) &&
    value.length === expected.length &&
    expected.every((name) => value.includes(name))
  );
}

/** Identify which scenario preset `params.enabled_tools` currently expresses. */
export function activeToolPreset(params: Record<string, unknown> | null | undefined): ToolPresetId {
  const value = params?.enabled_tools;
  if (!Array.isArray(value)) return 'smart';
  if (value.length === 0) return 'chat-only';
  if (sameToolSet(value, FILE_CORE_PRESET_TOOLS)) return 'file-core';
  if (sameToolSet(value, READ_ONLY_FILE_PRESET_TOOLS)) return 'read-only-files';
  if (sameToolSet(value, WEB_PRESET_TOOLS)) return 'web';
  return 'custom';
}

/** Scenario preset labels and descriptions, all from the bilingual dictionary (§2.42). */
function presetLabel(id: Exclude<ToolPresetId, 'smart' | 'custom'>): string {
  switch (id) {
    case 'chat-only':
      return translate('chat.toolPresetChatOnly');
    case 'read-only-files':
      return translate('chat.toolPresetReadOnlyFiles');
    case 'web':
      return translate('chat.toolFriendlyWebSearch');
    case 'file-core':
      return translate('chat.toolPresetFullFileAssistant');
  }
}

function presetDescription(preset: ToolPresetId, _locale: string): string {
  switch (preset) {
    case 'smart':
      return translate('chat.toolPresetHintSmart');
    case 'chat-only':
      return translate('chat.toolPresetHintChatOnly');
    case 'file-core':
      return translate('chat.toolPresetHintFileCore');
    case 'custom':
      return translate('chat.toolPresetHintCustom');
    case 'read-only-files':
      return translate('chat.toolPresetReadOnlyFilesDesc');
    case 'web':
      return translate('chat.toolPresetWebDesc');
  }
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
  knowledgeBaseIds,
  close,
}: {
  params: Record<string, unknown>;
  onPatchParams: (changes: Record<string, unknown>) => void | Promise<void>;
  toolRoot: string | null;
  onChooseToolRoot: () => void | Promise<void>;
  onClearToolRoot: () => void | Promise<void>;
  knowledgeBaseIds: string[];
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
  const availableBuiltins = filteredBuiltins.filter((tool) => tool.available);
  const unavailableBuiltins = filteredBuiltins.filter((tool) => !tool.available);
  const groupedBuiltins = TOOL_GROUP_ORDER.map((group) => ({
    group,
    items: availableBuiltins.filter((tool) => toolDisplay(tool.name, locale).group === group),
  })).filter((entry) => entry.items.length > 0);

  return (
    <>
      {/*
        **The authorized folder lives at the top of this panel** (Stage C2).
        It used to be a permanent strip under the transcript (`ToolFolderBar`);
        then it sat below the presets. Putting the directory selector first means
        the capability gate is visible before the long list of tools it unlocks.
      */}
      <div
        data-testid="pill-tool-root"
        className="flex items-center gap-1.5 border-b border-[var(--border)] px-2.5 py-2"
      >
        <FolderOpen size={12} aria-hidden="true" className="shrink-0 text-[var(--text-tertiary)]" />
        <span className="shrink-0 text-[length:var(--text-2xs)] font-medium text-[var(--text-secondary)]">
          {translate('agent.folder')}
        </span>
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

      {/*
        Top search box, above the presets and the grouped list, so a known tool
        can be found without scrolling past every scenario.
      */}
      <div className="border-b border-[var(--border)] px-2.5 py-1.5">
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

      <div data-testid="pill-tool-presets" className="border-b border-[var(--border)] px-2.5 py-2">
        <div className="mb-1 flex items-center justify-between gap-1.5">
          <p className="text-[length:var(--text-2xs)] font-medium text-[var(--text-tertiary)]">
            {translate('chat.toolPresetTitle')}
          </p>
          {/* Keeps the smart-default reset reachable alongside the 4 scenarios. */}
          <button
            type="button"
            data-testid="pill-tool-preset-smart"
            aria-pressed={preset === 'smart'}
            onClick={() => void onPatchParams({ enabled_tools: null })}
            className={cn(
              'rounded-[var(--radius-pill)] border px-1.5 py-0.5 text-[length:var(--text-2xs)]',
              preset === 'smart'
                ? 'border-[var(--accent)] bg-[var(--accent-subtle)] text-[var(--accent-text)]'
                : 'border-[var(--border-control)] text-[var(--text-secondary)] hover:bg-[var(--hover)]',
            )}
          >
            {translate('chat.toolPresetSmart')}
          </button>
        </div>
        <div className="flex flex-wrap gap-1">
          {(
            [
              ['chat-only', 'pill-tool-preset-chat-only', [...[] as string[]]],
              ['read-only-files', 'pill-tool-preset-read-only', [...READ_ONLY_FILE_PRESET_TOOLS]],
              ['web', 'pill-tool-preset-web', [...WEB_PRESET_TOOLS]],
              ['file-core', 'pill-tool-preset-file-core', [...FILE_CORE_PRESET_TOOLS]],
            ] as const
          ).map(([id, testId, tools]) => (
            <button
              key={id}
              type="button"
              data-testid={testId}
              aria-pressed={preset === id}
              onClick={() => void onPatchParams({ enabled_tools: tools })}
              className={cn(
                'rounded-[var(--radius-pill)] border px-2 py-0.5 text-[length:var(--text-2xs)]',
                preset === id
                  ? 'border-[var(--accent)] bg-[var(--accent-subtle)] text-[var(--accent-text)]'
                  : 'border-[var(--border-control)] text-[var(--text-secondary)] hover:bg-[var(--hover)]',
              )}
            >
              {presetLabel(id)}
            </button>
          ))}
        </div>
        <p
          data-testid="pill-tool-preset-desc"
          className="mt-1 text-[length:var(--text-2xs)] leading-[var(--leading-relaxed)] text-[var(--text-secondary)]"
        >
          {presetDescription(preset, locale)}
        </p>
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
        <div title={translate('chat.pillToolsMasterHint')}>
          <CheckRow
            testId="pill-tools-all"
            label={translate('chat.pillMasterAll')}
            checked={allChecked}
            onToggle={() => {
              // The master row writes null (absent = server smart default).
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
              const hint = needsRoot ? translate('chat.pillToolsNeedRootAbove') : undefined;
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

        {/*
          Unavailable items live in their own group with the reason beside them,
          so "why can't I tick this" never hides inside a mixed list. Unbound
          knowledge bases and MCP-off are named explicitly even when the catalog
          still declares those tools available.
        */}
        {unavailableBuiltins.length > 0 || knowledgeBaseIds.length === 0 || !mcpEnabled ? (
          <div data-testid="pill-tools-unavailable">
            <PopoverSection title={translate('tools.unavailable')} />
            {knowledgeBaseIds.length === 0 ? (
              <p
                data-testid="pill-tools-kb-unbound"
                className="px-2.5 py-1.5 text-[length:var(--text-2xs)] leading-[var(--leading-relaxed)] text-[var(--text-tertiary)]"
              >
                {translate('chat.pillKnowledgeEmpty')}
              </p>
            ) : null}
            {!mcpEnabled ? (
              <p
                data-testid="pill-tools-mcp-off"
                className="px-2.5 py-1.5 text-[length:var(--text-2xs)] leading-[var(--leading-relaxed)] text-[var(--text-tertiary)]"
              >
                {translate('chat.pillMcpDisabled')}
              </p>
            ) : null}
            {unavailableBuiltins.map((tool) => {
              const display = toolDisplay(tool.name, locale);
              const reason =
                toolUnavailableText(tool.unavailable_reason, locale) || translate('tools.unavailable');
              return (
                <CheckRow
                  key={tool.name}
                  testId={`pill-tool-${tool.name}`}
                  label={display.name}
                  description={`${display.desc} (${tool.name})`}
                  hint={reason}
                  badge={
                    <span className="shrink-0 rounded-[var(--radius-pill)] bg-[var(--surface-sunken)] px-1.5 text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                      {translate('tools.unavailable')}
                    </span>
                  }
                  checked={false}
                  disabled
                  onToggle={() => undefined}
                />
              );
            })}
          </div>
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
   * `web_search_available`，来自 `core.web_fetch.gate_reason()`）。
   */
  webSearchAvailable: boolean;
  /** 不可用时后端给出的可读原因；可用时为 null。直接作为图标 tooltip。 */
  webSearchUnavailableReason: string | null;
  /**
   * The consent dial (`agent_tool_permission`), shown and changeable here.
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
    The pill row is never inert: every control is a *preparation* for a chat —
    the consent level, the tool set, the knowledge binding, the search preference
    — and gating them on a launched model made the whole row dead for a new user.
    Individual controls keep their own gates (web search and its backend reason).
  */
  const noInstance = disabled;
  const webSearchOn = params.web_search === true;

  return (
    <div className="flex min-w-0 items-center gap-1">
      <div
        data-testid="composer-pills"
        className={cn('flex min-w-0 items-center gap-1')}
        role="group"
        aria-label={translate('chat.pillRow')}
      >
        {/*
          **Consent level badge.** A short text badge, not a bare icon: the level's
          name is the information, while hiding it behind an icon would make the
          most consequential setting invisible on wide panes.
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
              'flex h-7 min-w-0 items-center gap-1 rounded-[var(--radius-pill)] bg-[var(--surface-sunken)] px-2',
              'text-[length:var(--text-xs)] transition-colors',
              'hover:bg-[var(--hover-strong)]',
              'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]',
              permissionLevel === 'full'
                ? 'text-[var(--danger)]'
                : 'text-[var(--text-secondary)] hover:text-[var(--text)]',
            )}
          >
            <ShieldCheck size={13} aria-hidden="true" className="shrink-0" />
            <span className="hidden max-w-[7rem] truncate sm:inline">
              {translate(`chat.permissionLevel.${permissionLevel}`)}
            </span>
          </button>
          <PillPopover
            open={permissionOpen}
            panelRef={permissionPanelRef}
            width="w-[min(21rem,calc(100vw-2rem))]"
          >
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
          **Small context icon group** — tools / knowledge / web share one surface
          with the attachment button (rendered by Composer immediately before this
          slot). Three bare glyphs never crowd or wrap even on a 360px pane.
        */}
        <div className="relative flex min-w-0 items-center gap-0.5 rounded-[var(--radius-pill)] bg-[var(--surface-sunken)] px-0.5">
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
            <BookOpen size={14} aria-hidden="true" />
          </PillShell>

          {/*
            Web search is **always shown**: enabled (toggles), or unavailable
            (dimmed, with the **backend's** reason as tooltip and a click that
            opens the search settings). Hiding a capability is not the same as
            explaining why it is unavailable.
          */}
          <PillShell
            testId="pill-web-search"
            label={translate('chat.pillWebSearch')}
            tip={
              !webSearchAvailable
                ? webSearchUnavailableReason ?? translate('chat.pillWebSearchDisabled')
                : noInstance
                  ? translate('chat.pillNeedsInstance')
                  : translate('chat.pillWebSearchTip')
            }
            unavailable={!webSearchAvailable}
            active={webSearchOn && webSearchAvailable}
            onClick={() => {
              if (!webSearchAvailable) {
                openSettings('search');
                return;
              }
              void onPatchParams({ web_search: !webSearchOn });
            }}
          >
            <Globe size={14} aria-hidden="true" />
          </PillShell>

          {/*
            Popovers anchor to the cluster's trailing edge so a wide panel never
            spills outside a narrow pane, whichever glyph opened it.
          */}
          <PillPopover
            open={toolsOpen}
            panelRef={toolsPanelRef}
            align="end"
            width="w-[min(26rem,calc(100vw-2rem))]"
          >
            <ToolsPopoverBody
              params={params}
              onPatchParams={onPatchParams}
              toolRoot={toolRoot}
              onChooseToolRoot={onChooseToolRoot}
              onClearToolRoot={onClearToolRoot}
              knowledgeBaseIds={knowledgeBaseIds}
              close={() => setOpenPill(null)}
            />
          </PillPopover>
          <PillPopover open={knowledgeOpen} panelRef={knowledgePanelRef} align="end">
            <KnowledgePopoverBody
              knowledgeBaseIds={knowledgeBaseIds}
              onSetKnowledgeBases={onSetKnowledgeBases}
              close={() => setOpenPill(null)}
            />
          </PillPopover>
        </div>
      </div>

      {/*
        Closable chip while web search is on: keeps an active, potentially
        egress-capable toggle visible at a glance with one-click dismissal.
        Sits outside `composer-pills` so the four pill buttons stay stable.
      */}
      {webSearchOn ? (
        <span
          data-testid="composer-web-chip"
          className={cn(
            'inline-flex max-w-[9rem] shrink-0 items-center gap-1 rounded-[var(--radius-pill)] px-2 py-1',
            'text-[length:var(--text-2xs)]',
            webSearchAvailable
              ? 'bg-[var(--accent-subtle)] text-[var(--accent-text)]'
              : 'bg-[var(--surface-sunken)] text-[var(--text-tertiary)]',
          )}
        >
          <Globe size={11} aria-hidden="true" className="shrink-0" />
          <span className="truncate">{translate('chat.pillWebSearch')}</span>
          <button
            type="button"
            data-testid="composer-web-chip-close"
            onClick={() => void onPatchParams({ web_search: false })}
            aria-label={translate('common.close')}
            title={translate('common.close')}
            className="grid size-4 shrink-0 place-items-center rounded-full hover:bg-[var(--hover-strong)] focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)]"
          >
            ×
          </button>
        </span>
      ) : null}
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
