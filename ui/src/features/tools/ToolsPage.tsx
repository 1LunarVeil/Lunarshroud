import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import {
  Activity,
  FolderOpen,
  Plus,
  RefreshCw,
  ScanSearch,
  SquarePen,
  Trash2,
  X,
} from 'lucide-react';
import { openPath } from '@/lib/api/client';
import { systemApi, toolsApi } from '@/lib/api';
import type {
  McpServerCatalogEntry,
  McpServerInput,
  ToolApproval,
  ToolPackInfo,
  ToolRisk,
  ToolsCatalogBuiltin,
} from '@/lib/api/types';
import { localizeBackendError, translate } from '@/lib/i18n';
import { useUiStore } from '@/lib/stores/ui';
import {
  toolDisplay,
  toolPackDescription,
  toolUnavailableText,
} from '@/features/tools/toolLabels';
import { Badge, EmptyState, ErrorState, LoadingState, SectionHeader } from '@/components/ui/Feedback';
import { Button } from '@/components/ui/Button';
import { Field, Input, Switch } from '@/components/ui/Input';
import { Dialog, DialogContent, DialogFooter } from '@/components/ui/Dialog';

/**
 * Tools: what the model can reach, and under which gate.
 *
 * Three sections, one aggregate reply (`GET /api/tools/catalog`):
 * - **Built-in tools** — rendered from the API, never hardcoded: the backend
 *   probes what this llama-server build actually supports, and a tool the binary
 *   lacks shows its reason instead of a control that cannot work.
 * - **MCP servers** — the registry behind `mcp_enabled` (config) plus per-server
 *   records. The master switch is necessary but not sufficient: each server has
 *   its own `enabled`, and every tool an MCP server exposes still goes through
 *   the same approval machinery as the built-ins.
 * - **Tool directory** — packs discovered on disk; each toggles independently.
 *
 * Two §2.20 rules shape the dialogs: an async action is **awaited** (a save that
 * fails keeps the dialog open with the input intact), and the edit dialog submits
 * a **patch** — `PUT /api/tools/mcp-servers/{id}` merges the body onto the stored
 * record, so untouched fields (above all the masked env values, which the client
 * can only see as `••••••`) are omitted rather than echoed back. Echoing the mask
 * would store literal dots as the secret; omission preserves the stored value.
 */

/** The mask `core/mcp_registry.to_public()` puts in place of every non-empty env value. */
const MCP_ENV_MASK = '••••••';

type McpType = 'stdio' | 'sse' | 'streamableHttp';

// ---------------------------------------------------------------------------
// Pills
// ---------------------------------------------------------------------------

/** Risk class → pill colour: normal neutral, write warning, command/high danger. */
function RiskPill({ risk }: { risk: ToolRisk }) {
  return (
    <Badge
      tone={
        risk === 'write'
          ? 'warning'
          : risk === 'command' || risk === 'high'
            ? 'danger'
            : 'neutral'
      }
    >
      {translate(`tools.risk.${risk}`)}
    </Badge>
  );
}

/** Approval mode → pill: never neutral, every_call warning, per_dial info. */
function ApprovalPill({ approval }: { approval: ToolApproval }) {
  return (
    <Badge tone={approval === 'never' ? 'neutral' : approval === 'every_call' ? 'warning' : 'info'}>
      {translate(`tools.approval.${approval}`)}
    </Badge>
  );
}

function McpStatusBadge({ status }: { status: 'ok' | 'error' | 'unprobed' }) {
  return (
    <Badge
      tone={status === 'ok' ? 'success' : status === 'error' ? 'danger' : 'neutral'}
      dot
      title={translate(
        status === 'ok'
          ? 'tools.mcp.statusOk'
          : status === 'error'
            ? 'tools.mcp.statusError'
            : 'tools.mcp.statusUnprobed',
      )}
    >
      {translate(
        status === 'ok'
          ? 'tools.mcp.statusOk'
          : status === 'error'
            ? 'tools.mcp.statusError'
            : 'tools.mcp.statusUnprobed',
      )}
    </Badge>
  );
}

// ---------------------------------------------------------------------------
// Built-in tools
// ---------------------------------------------------------------------------

function BuiltinsSection({ builtins }: { builtins: ToolsCatalogBuiltin[] }) {
  const locale = useUiStore((state) => state.locale);
  return (
    <section data-testid="tools-builtins">
      <SectionHeader
        title={translate('tools.builtins.title')}
        description={translate('tools.builtins.subtitle')}
      />
      <div className="mt-3 grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
        {builtins.map((tool) => {
          const display = toolDisplay(tool.name, locale);
          return (
            <div
              key={tool.name}
              data-testid={`tools-builtin-${tool.name}`}
              className="rounded-[var(--radius-md)] border border-[var(--border)] bg-[var(--surface)] p-3"
            >
              <div className="flex flex-wrap items-start justify-between gap-1.5">
                <div className="min-w-0">
                  <p
                    className="text-[length:var(--text-xs)] font-medium text-[var(--text)]"
                    title={tool.name}
                  >
                    {display.known ? display.name : tool.name}
                  </p>
                  {display.known ? (
                    <code className="mt-0.5 block font-mono text-[length:var(--text-2xs)] text-[var(--text-quaternary)]">
                      {tool.name}
                    </code>
                  ) : null}
                </div>
                <span className="flex shrink-0 flex-wrap items-center gap-1">
                  <RiskPill risk={tool.risk} />
                  <ApprovalPill approval={tool.approval} />
                </span>
              </div>
              <p className="mt-1.5 text-[length:var(--text-2xs)] leading-[var(--leading-relaxed)] text-[var(--text-tertiary)]">
                {display.known ? display.desc : tool.summary}
              </p>
              {tool.available ? null : (
                <p
                  data-testid={`tools-builtin-unavailable-${tool.name}`}
                  className="mt-1.5 break-anywhere text-[length:var(--text-2xs)] text-[var(--warning)]"
                >
                  {toolUnavailableText(tool.unavailable_reason, locale) ||
                    translate('tools.unavailable')}
                </p>
              )}
            </div>
          );
        })}
      </div>
    </section>
  );
}

// ---------------------------------------------------------------------------
// MCP server editor dialog
// ---------------------------------------------------------------------------

interface EnvRow {
  key: string;
  /** What the input shows. Empty for a stored (masked) secret until retyped. */
  value: string;
  /** True while the stored value has not been retyped. */
  masked: boolean;
}

type FieldError = 'name' | 'command' | 'url' | 'envUntouched';

interface ServerDraft {
  /** `null` = create; otherwise the server being edited. */
  id: string | null;
  name: string;
  type: McpType;
  command: string;
  args: string[];
  env: EnvRow[];
  url: string;
  timeoutSeconds: string;
  enabled: boolean;
  disabledTools: string;
  disabledAutoApprove: string;
  /**
   * Baseline the catalog reported, for changed-field detection on edit. `PUT`
   * **merges** the body onto the stored record, so untouched fields are omitted
   * rather than echoed — the client can only see masked env values and a display
   * endpoint, and echoing either back would corrupt the record.
   */
  baseName: string;
  baseType: McpType;
  baseCommand: string;
  baseUrl: string;
  baseEnabled: boolean;
  baseDisabledTools: string;
  /** Lists whose stored value the catalog does not carry: omitted unless edited. */
  argsTouched: boolean;
  envTouched: boolean;
  timeoutTouched: boolean;
  autoTouched: boolean;
}

function emptyDraft(): ServerDraft {
  return {
    id: null,
    name: '',
    type: 'stdio',
    command: '',
    args: [],
    env: [],
    url: '',
    timeoutSeconds: '',
    enabled: false,
    disabledTools: '',
    disabledAutoApprove: '',
    baseName: '',
    baseType: 'stdio',
    baseCommand: '',
    baseUrl: '',
    baseEnabled: false,
    baseDisabledTools: '',
    argsTouched: true,
    envTouched: true,
    timeoutTouched: true,
    autoTouched: true,
  };
}

/**
 * Edit draft from a **catalog entry** — the only server data the UI can read.
 *
 * `endpoint` is the stored command (stdio) or URL (http), so those two prefill
 * exactly. Everything else the catalog does not carry: args, timeout and the
 * auto-approve list start empty and are omitted from the PUT unless the user
 * edits them; env rows start from `env_keys` with the mask as placeholder.
 */
function draftFromEntry(entry: McpServerCatalogEntry): ServerDraft {
  const isStdio = entry.type === 'stdio';
  return {
    id: entry.id,
    name: entry.name,
    type: entry.type,
    command: isStdio ? entry.endpoint : '',
    args: [],
    env: entry.env_keys.map((key) => ({ key, value: '', masked: true })),
    url: isStdio ? '' : entry.endpoint,
    timeoutSeconds: '',
    enabled: entry.enabled,
    disabledTools: entry.tools
      .filter((tool) => tool.disabled)
      .map((tool) => tool.name)
      .join(', '),
    disabledAutoApprove: '',
    baseName: entry.name,
    baseType: entry.type,
    baseCommand: isStdio ? entry.endpoint : '',
    baseUrl: isStdio ? '' : entry.endpoint,
    baseEnabled: entry.enabled,
    baseDisabledTools: entry.tools
      .filter((tool) => tool.disabled)
      .map((tool) => tool.name)
      .join(', '),
    argsTouched: false,
    envTouched: false,
    timeoutTouched: false,
    autoTouched: false,
  };
}

function splitList(raw: string): string[] {
  return raw
    .split(/[,，]/)
    .map((item) => item.trim())
    .filter(Boolean);
}

/**
 * Build the request body for create (the whole record) or edit (a **patch**:
 * only what the user actually changed — the backend merges it onto the stored
 * record, so omission is preservation).
 */
function buildSubmit(
  draft: ServerDraft,
): { body: McpServerInput | Partial<McpServerInput> } | { error: FieldError; keys?: string[] } {
  const name = draft.name.trim();
  if (!name) return { error: 'name' };
  if (draft.type === 'stdio' && !draft.command.trim()) return { error: 'command' };
  if (draft.type !== 'stdio' && !draft.url.trim()) return { error: 'url' };

  const env: Record<string, string> = {};
  for (const row of draft.env) {
    const key = row.key.trim();
    if (!key) continue;
    env[key] = row.value;
  }
  const untouched = draft.env.filter((row) => row.masked && !row.value && row.key.trim());
  if (draft.id !== null && draft.envTouched && untouched.length) {
    // Editing env replaces the WHOLE list, and an untouched masked row would be
    // replaced by its mask (the API stores what it receives). Refuse instead of
    // silently storing literal dots as the secret.
    return { error: 'envUntouched', keys: untouched.map((row) => row.key.trim()) };
  }

  if (draft.id === null) {
    const body: McpServerInput = {
      name,
      type: draft.type,
      enabled: draft.enabled,
      timeout_seconds: Number(draft.timeoutSeconds) > 0 ? Number(draft.timeoutSeconds) : undefined,
      disabled_tools: splitList(draft.disabledTools),
      disabled_auto_approve_tools: splitList(draft.disabledAutoApprove),
      env,
    };
    if (draft.type === 'stdio') {
      body.command = draft.command.trim();
      body.args = draft.args.map((arg) => arg.trim()).filter(Boolean);
    } else {
      body.url = draft.url.trim();
    }
    return { body };
  }

  const patch: Partial<McpServerInput> = {};
  if (name !== draft.baseName) patch.name = name;
  if (draft.type !== draft.baseType) patch.type = draft.type;
  if (draft.enabled !== draft.baseEnabled) patch.enabled = draft.enabled;
  if (draft.disabledTools !== draft.baseDisabledTools) {
    patch.disabled_tools = splitList(draft.disabledTools);
  }
  if (draft.autoTouched) patch.disabled_auto_approve_tools = splitList(draft.disabledAutoApprove);
  if (draft.timeoutTouched && Number(draft.timeoutSeconds) > 0) {
    patch.timeout_seconds = Number(draft.timeoutSeconds);
  }
  if (draft.envTouched) patch.env = env;
  if (draft.type === 'stdio') {
    if (draft.command.trim() !== draft.baseCommand) patch.command = draft.command.trim();
    if (draft.argsTouched) patch.args = draft.args.map((arg) => arg.trim()).filter(Boolean);
  } else if (draft.url.trim() !== draft.baseUrl) {
    patch.url = draft.url.trim();
  }
  return { body: patch };
}

const MCP_TYPE_OPTIONS: McpType[] = ['stdio', 'sse', 'streamableHttp'];

function McpServerDialog({ draft, onClose }: { draft: ServerDraft; onClose: () => void }) {
  const client = useQueryClient();
  const [state, setState] = useState<ServerDraft>(draft);
  const [fieldError, setFieldError] = useState<'name' | 'command' | 'url' | null>(null);
  const [envError, setEnvError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const patch = (changes: Partial<ServerDraft>) =>
    setState((current) => ({ ...current, ...changes }));

  const patchEnv = (index: number, changes: Partial<EnvRow>) =>
    setState((current) => ({
      ...current,
      envTouched: true,
      env: current.env.map((row, i) => (i === index ? { ...row, ...changes } : row)),
    }));

  const submit = async (): Promise<void> => {
    const built = buildSubmit(state);
    if ('error' in built) {
      if (built.error === 'envUntouched') {
        setEnvError(translate('tools.mcp.envUntouched', { keys: (built.keys ?? []).join(', ') }));
      } else {
        setFieldError(built.error);
      }
      return;
    }
    setFieldError(null);
    setEnvError(null);
    setBusy(true);
    try {
      if (state.id) {
        // Edit: the patch form — only changed fields, merged onto the stored record.
        await toolsApi.updateMcpServer(state.id, built.body as Partial<McpServerInput>);
      } else {
        await toolsApi.createMcpServer(built.body as McpServerInput);
      }
      await client.invalidateQueries({ queryKey: ['tools', 'catalog'] });
      toast.success(translate(state.id ? 'tools.mcp.serverSaved' : 'tools.mcp.created'));
      onClose();
    } catch (error) {
      // §2.20: a failed save keeps the dialog open with the input intact —
      // closing it would silently discard everything the user typed.
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      open
      onOpenChange={(next) => {
        if (!next) onClose();
      }}
    >
      <DialogContent
        size="lg"
        title={translate(state.id ? 'tools.mcp.editTitle' : 'tools.mcp.addTitle')}
        description={translate('tools.mcp.dialogHint')}
      >
        <div className="flex flex-col gap-4 px-5 py-4">
          <div className="grid gap-4 sm:grid-cols-2">
            <Field
              label={translate('tools.mcp.name')}
              htmlFor="mcp-name"
              error={fieldError === 'name' ? translate('tools.mcp.errorName') : undefined}
            >
              <Input
                id="mcp-name"
                value={state.name}
                onChange={(event) => patch({ name: event.target.value })}
                data-testid="mcp-name"
              />
            </Field>
            <Field label={translate('tools.mcp.type')} htmlFor="mcp-type">
              <select
                id="mcp-type"
                value={state.type}
                onChange={(event) => patch({ type: event.target.value as McpType })}
                className="h-[var(--control-h)] rounded-[var(--radius-md)] border border-[var(--border-control)] bg-[var(--surface)] px-2 text-[length:var(--text-sm)] text-[var(--text)] outline-none focus:ring-2 focus:ring-[var(--focus-ring)]"
              >
                {MCP_TYPE_OPTIONS.map((option) => (
                  <option key={option} value={option}>
                    {option}
                  </option>
                ))}
              </select>
            </Field>
          </div>

          {state.type === 'stdio' ? (
            <>
              <Field
                label={translate('tools.mcp.command')}
                htmlFor="mcp-command"
                error={fieldError === 'command' ? translate('tools.mcp.errorCommand') : undefined}
              >
                <Input
                  id="mcp-command"
                  className="font-mono"
                  value={state.command}
                  onChange={(event) => patch({ command: event.target.value })}
                  placeholder="npx -y @modelcontextprotocol/server-filesystem D:/data"
                  data-testid="mcp-command"
                />
              </Field>
              <Field label={translate('tools.mcp.args')} hint={translate('tools.mcp.argsHint')}>
                <div className="flex flex-col gap-1.5">
                  {state.args.map((arg, index) => (
                    <div key={index} className="flex items-center gap-1.5">
                      <Input
                        value={arg}
                        inputSize="sm"
                        className="font-mono"
                        aria-label={translate('tools.mcp.args')}
                        onChange={(event) =>
                          patch({
                            argsTouched: true,
                            args: state.args.map((item, i) =>
                              i === index ? event.target.value : item,
                            ),
                          })
                        }
                      />
                      <Button
                        size="iconSm"
                        variant="ghost"
                        aria-label={translate('tools.mcp.removeRow')}
                        onClick={() =>
                          patch({
                            argsTouched: true,
                            args: state.args.filter((_, i) => i !== index),
                          })
                        }
                      >
                        <X size={12} aria-hidden="true" />
                      </Button>
                    </div>
                  ))}
                  <div>
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => patch({ argsTouched: true, args: [...state.args, ''] })}
                    >
                      <Plus size={12} aria-hidden="true" />
                      {translate('tools.mcp.addRow')}
                    </Button>
                  </div>
                </div>
              </Field>
            </>
          ) : (
            <Field
              label={translate('tools.mcp.url')}
              htmlFor="mcp-url"
              error={fieldError === 'url' ? translate('tools.mcp.errorUrl') : undefined}
            >
              <Input
                id="mcp-url"
                className="font-mono"
                value={state.url}
                onChange={(event) => patch({ url: event.target.value })}
                placeholder="http://127.0.0.1:8000/mcp"
                data-testid="mcp-url"
              />
            </Field>
          )}

          <Field
            label={translate('tools.mcp.env')}
            hint={translate('tools.mcp.envHint')}
            error={envError ?? undefined}
          >
            <div className="flex flex-col gap-1.5">
              {state.env.map((row, index) => (
                <div key={index} className="flex items-center gap-1.5">
                  <Input
                    value={row.key}
                    inputSize="sm"
                    className="font-mono"
                    placeholder="KEY"
                    aria-label={translate('tools.mcp.envKey')}
                    onChange={(event) => patchEnv(index, { key: event.target.value })}
                  />
                  <Input
                    type="password"
                    autoComplete="new-password"
                    value={row.value}
                    inputSize="sm"
                    className="font-mono"
                    // A stored secret shows the mask as the placeholder until the
                    // user types a replacement. The mask itself is never sent:
                    // an untouched env is omitted from the PUT body instead.
                    placeholder={row.masked ? MCP_ENV_MASK : ''}
                    aria-label={translate('tools.mcp.envValue')}
                    onChange={(event) =>
                      patchEnv(index, { value: event.target.value, masked: false })
                    }
                  />
                  <Button
                    size="iconSm"
                    variant="ghost"
                    aria-label={translate('tools.mcp.removeRow')}
                    onClick={() =>
                      setState((current) => ({
                        ...current,
                        envTouched: true,
                        env: current.env.filter((_, i) => i !== index),
                      }))
                    }
                  >
                    <X size={12} aria-hidden="true" />
                  </Button>
                </div>
              ))}
              <div>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() =>
                    setState((current) => ({
                      ...current,
                      envTouched: true,
                      env: [...current.env, { key: '', value: '', masked: false }],
                    }))
                  }
                >
                  <Plus size={12} aria-hidden="true" />
                  {translate('tools.mcp.addRow')}
                </Button>
              </div>
            </div>
          </Field>

          <div className="grid gap-4 sm:grid-cols-2">
            <Field
              label={translate('tools.mcp.disabledTools')}
              hint={translate('tools.mcp.listHint')}
              htmlFor="mcp-disabled-tools"
            >
              <Input
                id="mcp-disabled-tools"
                className="font-mono"
                value={state.disabledTools}
                onChange={(event) => patch({ disabledTools: event.target.value })}
                placeholder="write_file, run_command"
              />
            </Field>
            <Field
              label={translate('tools.mcp.disabledAuto')}
              hint={translate('tools.mcp.listHint')}
              htmlFor="mcp-disabled-auto"
            >
              <Input
                id="mcp-disabled-auto"
                className="font-mono"
                value={state.disabledAutoApprove}
                onChange={(event) =>
                  patch({ autoTouched: true, disabledAutoApprove: event.target.value })
                }
                placeholder="search, fetch"
              />
            </Field>
            <Field label={translate('tools.mcp.timeout')} htmlFor="mcp-timeout">
              <Input
                id="mcp-timeout"
                type="number"
                min={1}
                value={state.timeoutSeconds}
                onChange={(event) =>
                  patch({ timeoutTouched: true, timeoutSeconds: event.target.value })
                }
              />
            </Field>
            <div className="flex items-end pb-1">
              <Switch
                checked={state.enabled}
                onCheckedChange={(next) => patch({ enabled: next })}
                label={translate('tools.mcp.enabled')}
                id="mcp-enabled"
              />
            </div>
          </div>
        </div>
        <DialogFooter>
          <Button variant="secondary" onClick={onClose}>
            {translate('common.cancel')}
          </Button>
          <Button variant="primary" loading={busy} onClick={() => void submit()}>
            {translate('common.save')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

// ---------------------------------------------------------------------------
// Delete confirmation
// ---------------------------------------------------------------------------

function McpDeleteDialog({
  server,
  onClose,
}: {
  server: McpServerCatalogEntry;
  onClose: () => void;
}) {
  const client = useQueryClient();
  const [busy, setBusy] = useState(false);

  const confirm = async (): Promise<void> => {
    setBusy(true);
    try {
      await toolsApi.deleteMcpServer(server.id);
      await client.invalidateQueries({ queryKey: ['tools', 'catalog'] });
      toast.success(translate('tools.mcp.deleted'));
      onClose();
    } catch (error) {
      // §2.20: the row still exists after a failed delete, so the dialog stays
      // open instead of pretending the server is gone.
      toast.error(localizeBackendError(error instanceof Error ? error.message : error));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog
      open
      onOpenChange={(next) => {
        if (!next) onClose();
      }}
    >
      <DialogContent
        size="sm"
        title={translate('tools.mcp.deleteTitle')}
        description={translate('tools.mcp.deleteConfirm', { name: server.name })}
      >
        <DialogFooter>
          <Button variant="secondary" onClick={onClose}>
            {translate('common.cancel')}
          </Button>
          <Button variant="danger" loading={busy} onClick={() => void confirm()}>
            {translate('common.delete')}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

export function ToolsPage() {
  const locale = useUiStore((state) => state.locale);
  const client = useQueryClient();
  const [editorDraft, setEditorDraft] = useState<ServerDraft | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<McpServerCatalogEntry | null>(null);

  const catalog = useQuery({ queryKey: ['tools', 'catalog'], queryFn: toolsApi.catalog });

  const invalidateCatalog = () =>
    client.invalidateQueries({ queryKey: ['tools', 'catalog'] });

  const onErrorToast = (error: unknown) =>
    toast.error(localizeBackendError(error instanceof Error ? error.message : error));

  const setMcpEnabled = useMutation({
    mutationFn: (enabled: boolean) => systemApi.updateConfig({ mcp_enabled: enabled }),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ['system', 'config'] });
      await invalidateCatalog();
      toast.success(translate('tools.mcp.switchSaved'));
    },
    onError: onErrorToast,
  });

  const toggleServer = useMutation({
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) =>
      toolsApi.updateMcpServer(id, { enabled }),
    onSuccess: async () => {
      await invalidateCatalog();
      toast.success(translate('tools.mcp.serverSaved'));
    },
    onError: onErrorToast,
  });

  const probeServer = useMutation({
    mutationFn: (id: string) => toolsApi.probeMcpServer(id),
    onSuccess: async (result) => {
      await invalidateCatalog();
      if (result.probe.status === 'ok') {
        toast.success(translate('tools.mcp.probeOk', { count: result.probe.tool_count }));
      } else {
        toast.error(result.probe.error || translate('tools.mcp.probeFailed'));
      }
    },
    onError: onErrorToast,
  });

  const refreshServer = useMutation({
    mutationFn: (id: string) => toolsApi.refreshMcpServer(id),
    onSuccess: async (result) => {
      await invalidateCatalog();
      if (result.error) toast.error(result.error);
      else toast.success(translate('tools.mcp.refreshOk', { count: result.tool_count }));
    },
    onError: onErrorToast,
  });

  /** Per-tool disable. A dedicated endpoint, so the rest of the list is untouched. */
  const toggleServerTool = useMutation({
    mutationFn: ({ id, name, disabled }: { id: string; name: string; disabled: boolean }) =>
      toolsApi.setMcpToolDisabled(id, name, disabled),
    onSuccess: async () => {
      await invalidateCatalog();
    },
    onError: onErrorToast,
  });

  const togglePack = useMutation({
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) =>
      toolsApi.setToolPackEnabled(id, enabled),
    onSuccess: async () => {
      await invalidateCatalog();
    },
    onError: onErrorToast,
  });

  const scanDir = useMutation({
    mutationFn: () => toolsApi.scanToolDir(),
    onSuccess: async (result) => {
      await invalidateCatalog();
      toast.success(translate('tools.dir.scanOk', { count: result.packs.length }));
    },
    onError: onErrorToast,
  });

  /** The catalog entry carries everything the dialog can honestly prefill. */
  const openEditor = (entry: McpServerCatalogEntry) => setEditorDraft(draftFromEntry(entry));

  const openDir = async () => {
    const path = catalog.data?.dir_path ?? catalog.data?.tool_dir.path;
    if (!path) return;
    const result = await openPath(path);
    if (!result.ok) toast.error(result.error || translate('tools.dir.openFailed'));
  };

  if (catalog.isPending) return <LoadingState label={translate('tools.loading')} />;

  const data = catalog.data;
  const servers = data?.mcp_servers ?? [];
  const packs = data?.tool_dir.packs ?? [];

  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto w-full max-w-[64rem] px-6 py-5">
        <SectionHeader
          title={translate('tools.title')}
          description={translate('tools.subtitle')}
          action={
            <Button
              size="sm"
              variant="ghost"
              loading={catalog.isFetching}
              onClick={() => void catalog.refetch()}
              aria-label={translate('common.refresh')}
              title={translate('common.refresh')}
            >
              <RefreshCw size={13} aria-hidden="true" />
            </Button>
          }
        />

        {catalog.isError && !data ? (
          <div className="mt-4">
            <ErrorState
              title={translate('tools.loadFailed')}
              message={localizeBackendError(
                catalog.error instanceof Error ? catalog.error.message : catalog.error,
              )}
              action={
                <Button variant="secondary" size="sm" onClick={() => void catalog.refetch()}>
                  {translate('common.retry')}
                </Button>
              }
            />
          </div>
        ) : (
          <div className="mt-4 flex flex-col gap-8">
            <BuiltinsSection builtins={data?.builtins ?? []} />

            <section data-testid="tools-mcp">
              <SectionHeader
                title={translate('tools.mcp.title')}
                description={translate('tools.mcp.subtitle')}
                action={
                  <Button
                    size="sm"
                    variant="secondary"
                    data-testid="tools-mcp-add"
                    onClick={() => setEditorDraft(emptyDraft())}
                  >
                    <Plus size={13} aria-hidden="true" />
                    {translate('tools.mcp.add')}
                  </Button>
                }
              />
              <div className="mt-3 rounded-[var(--radius-lg)] border border-[var(--border)] bg-[var(--surface)] p-4">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div>
                    <p className="text-[length:var(--text-sm)] font-medium">
                      {translate('tools.mcp.master')}
                    </p>
                    <p className="mt-0.5 text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
                      {translate('tools.mcp.masterHint')}
                    </p>
                  </div>
                  <Switch
                    checked={Boolean(data?.mcp_enabled)}
                    disabled={setMcpEnabled.isPending}
                    onCheckedChange={(next) => setMcpEnabled.mutate(next)}
                    label={translate('tools.mcp.master')}
                    id="tools-mcp-enabled"
                  />
                </div>

                <div className="mt-3 flex flex-col gap-2">
                  {servers.length === 0 ? (
                    <EmptyState
                      compact
                      icon={<Plus size={16} />}
                      title={translate('tools.mcp.emptyTitle')}
                      description={translate('tools.mcp.emptyHint')}
                      action={
                        <Button
                          size="sm"
                          variant="secondary"
                          data-testid="tools-mcp-add-empty"
                          onClick={() => setEditorDraft(emptyDraft())}
                        >
                          {translate('tools.mcp.add')}
                        </Button>
                      }
                    />
                  ) : (
                    servers.map((server) => (
                      <div
                        key={server.id}
                        data-testid={`tools-mcp-server-${server.id}`}
                        className="rounded-[var(--radius-md)] border border-[var(--border-faint,var(--border))] p-3"
                      >
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-[length:var(--text-sm)] font-medium text-[var(--text)]">
                            {server.name}
                          </span>
                          <Badge tone="neutral">{server.type}</Badge>
                          <McpStatusBadge status={server.status} />
                          <span className="text-[length:var(--text-2xs)] tnum text-[var(--text-tertiary)]">
                            {translate('tools.mcp.toolCount', { count: server.tool_count })}
                          </span>
                          <span className="flex-1" />
                          <Switch
                            checked={server.enabled}
                            disabled={toggleServer.isPending}
                            onCheckedChange={(next) =>
                              toggleServer.mutate({ id: server.id, enabled: next })
                            }
                            label={translate('tools.mcp.enabledSwitch')}
                            id={`tools-mcp-enabled-${server.id}`}
                          />
                          <Button
                            size="iconSm"
                            variant="ghost"
                            loading={probeServer.isPending && probeServer.variables === server.id}
                            onClick={() => probeServer.mutate(server.id)}
                            aria-label={translate('tools.mcp.probe')}
                            title={translate('tools.mcp.probe')}
                          >
                            <Activity size={13} aria-hidden="true" />
                          </Button>
                          <Button
                            size="iconSm"
                            variant="ghost"
                            loading={
                              refreshServer.isPending && refreshServer.variables === server.id
                            }
                            onClick={() => refreshServer.mutate(server.id)}
                            aria-label={translate('tools.mcp.refresh')}
                            title={translate('tools.mcp.refresh')}
                          >
                            <RefreshCw size={13} aria-hidden="true" />
                          </Button>
                          <Button
                            size="iconSm"
                            variant="ghost"
                            onClick={() => openEditor(server)}
                            aria-label={translate('common.edit')}
                            title={translate('common.edit')}
                          >
                            <SquarePen size={13} aria-hidden="true" />
                          </Button>
                          <Button
                            size="iconSm"
                            variant="ghost"
                            className="hover:bg-[var(--danger-subtle)] hover:text-[var(--danger)]"
                            onClick={() => setDeleteTarget(server)}
                            aria-label={translate('common.delete')}
                            title={translate('common.delete')}
                          >
                            <Trash2 size={13} aria-hidden="true" />
                          </Button>
                        </div>
                        <p
                          className="mt-1 break-anywhere font-mono text-[length:var(--text-2xs)] text-[var(--text-tertiary)]"
                          title={server.endpoint}
                        >
                          {server.endpoint}
                        </p>
                        {server.last_probe ? (
                          <p className="mt-1 break-anywhere text-[length:var(--text-2xs)] text-[var(--text-tertiary)]">
                            {translate('tools.mcp.lastProbe', {
                              time: new Date(server.last_probe.at).toLocaleString(),
                              detail:
                                server.last_probe.error ||
                                translate('tools.mcp.probeTools', {
                                  count: server.last_probe.tool_count,
                                }),
                            })}
                          </p>
                        ) : null}
                        {server.tools.length ? (
                          <div className="mt-2 flex flex-col gap-1.5">
                            {server.tools.map((tool) => (
                              <Switch
                                key={tool.name}
                                checked={!tool.disabled}
                                disabled={toggleServerTool.isPending}
                                onCheckedChange={(next) =>
                                  toggleServerTool.mutate({
                                    id: server.id,
                                    name: tool.name,
                                    disabled: !next,
                                  })
                                }
                                label={tool.name}
                                description={tool.description || undefined}
                                id={`tools-mcp-tool-${server.id}-${tool.name}`}
                              />
                            ))}
                          </div>
                        ) : null}
                      </div>
                    ))
                  )}
                </div>
              </div>
            </section>

            <section data-testid="tools-dir">
              <SectionHeader
                title={translate('tools.dir.title')}
                description={translate('tools.dir.subtitle')}
              />
              <div className="mt-3 rounded-[var(--radius-lg)] border border-[var(--border)] bg-[var(--surface)] p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <p
                    data-testid="tools-dir-path"
                    className="min-w-0 flex-1 break-anywhere font-mono text-[length:var(--text-xs)] text-[var(--text-secondary)]"
                    title={data?.dir_path}
                  >
                    {data?.dir_path ?? '—'}
                  </p>
                  <div className="flex shrink-0 gap-1.5">
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => void openDir()}
                      aria-label={translate('tools.dir.open')}
                      title={translate('tools.dir.open')}
                    >
                      <FolderOpen size={13} aria-hidden="true" />
                      {translate('tools.dir.open')}
                    </Button>
                    <Button
                      size="sm"
                      variant="secondary"
                      loading={scanDir.isPending}
                      onClick={() => scanDir.mutate()}
                      data-testid="tools-dir-scan"
                    >
                      <ScanSearch size={13} aria-hidden="true" />
                      {translate('tools.dir.scan')}
                    </Button>
                  </div>
                </div>
                <div className="mt-3 flex flex-col gap-2">
                  {packs.length === 0 ? (
                    <EmptyState
                      compact
                      title={translate('tools.dir.emptyTitle')}
                      description={translate('tools.dir.emptyHint')}
                    />
                  ) : (
                    packs.map((pack: ToolPackInfo) => (
                      <div
                        key={pack.id}
                        className="rounded-[var(--radius-md)] border border-[var(--border-faint,var(--border))] p-3"
                      >
                        <Switch
                          checked={pack.enabled}
                          disabled={Boolean(pack.error) || togglePack.isPending}
                          onCheckedChange={(next) =>
                            togglePack.mutate({ id: pack.id, enabled: next })
                          }
                          label={pack.name}
                          description={
                            pack.error
                              ? `${translate('tools.packError')}: ${pack.error}`
                              : [
                                    toolPackDescription(
                                      pack.id,
                                      pack.description,
                                      locale,
                                    ),
                                    pack.command_display,
                                  ]
                                  .filter(Boolean)
                                  .join(' · ')
                          }
                          id={`tools-pack-${pack.id}`}
                        />
                      </div>
                    ))
                  )}
                </div>
              </div>
            </section>
          </div>
        )}
      </div>

      {editorDraft ? <McpServerDialog draft={editorDraft} onClose={() => setEditorDraft(null)} /> : null}
      {deleteTarget ? (
        <McpDeleteDialog server={deleteTarget} onClose={() => setDeleteTarget(null)} />
      ) : null}
    </div>
  );
}

export default ToolsPage;
