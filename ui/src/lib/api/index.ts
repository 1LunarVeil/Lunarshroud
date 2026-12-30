/**
 * The whole backend surface the UI uses, typed.
 *
 * Every method here maps to a real route in `backend/api/*`. When a route's
 * response shape is not modelled in `types.ts` the method falls back to
 * `unknown` — silently pretending a shape exists is how the 1.0 frontend read
 * fields that were never sent.
 */

import {
  apiDelete,
  apiGet,
  apiPatch,
  apiPost,
  apiPut,
  INDEX_TIMEOUT_MS,
  LONG_TIMEOUT_MS,
  SEARCH_TIMEOUT_MS,
  watchSocket,
  type RequestOptions,
  type SocketHandlers,
  type SocketWatcher,
} from './client';
// pi runs as an external process; its typed surface lives with the agent
// client because it shares the stream/follow semantics with native runs.
import type {
  ApiServerLogEntry,
  ApiServerRecipes,
  ApiServerStatus,
  AppConfig,
  SystemConfigResponse,
  BackupEntry,
  BackupsResponse,
  BuildCommandResult,
  CacheClearResult,
  ChatAttachment,
  ChatExportBundle,
  ChatImportAllResult,
  ChatMessage,
  ChatPresetState,
  ChatSearchHit,
  ChatToolCall,
  Conversation,
  ConversationDetail,
  Preset,
  PresetParams,
  DiagnoseResult,
  DiagnosisReport,
  FitPreview,
  HistoryRecord,
  Instance,
  KnowledgeBase,
  KnowledgeChunk,
  KnowledgeDetail,
  KnowledgeDocument,
  KnowledgeSearchHit,
  KnowledgeServicesStatus,
  LayoutLimits,
  LogCleanupResult,
  ModelEntry,
  ModelDefaults,
  ModelScanResult,
  ParamRecipe,
  VramEstimate,
  ParamSchema,
  RuntimePreferences,
  RuntimeProfile,
  StorageReport,
  SystemOverview,
  SystemPaths,
  ToolPackInfo,
  ToolsCatalog,
  UsageSummary,
  McpProbeOutcome,
  McpServerInput,
  McpServerPublic,
  McpToolInfo,
} from './types';

/** Query-string builder; empty values are omitted, matching the 1.0 behaviour. */
function qs(params: Record<string, string | number | boolean | null | undefined>): string {
  const parts: string[] = [];
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue;
    parts.push(`${encodeURIComponent(key)}=${encodeURIComponent(String(value))}`);
  }
  return parts.length ? `?${parts.join('&')}` : '';
}

const enc = encodeURIComponent;

// ---------------------------------------------------------------------------
// System
// ---------------------------------------------------------------------------

export const systemApi = {
  getConfig: () => apiGet<SystemConfigResponse>('/api/system/config'),
  updateConfig: (body: Partial<AppConfig>) => apiPut<AppConfig>('/api/system/config', body),
  overview: () => apiGet<SystemOverview>('/api/system/overview'),
  paths: () => apiGet<SystemPaths>('/api/system/paths'),
  /**
   * The authoritative sidebar/panel width and UI-scale bounds.
   *
   * Fetched rather than hardcoded: the same numbers are enforced by
   * `validate_config`, and the two copies had already drifted far enough that a
   * 430px sidebar saved as a 400 and was lost on restart. A component that needs
   * a bound must read it from here.
   */
  layoutLimits: () => apiGet<LayoutLimits>('/api/system/layout-limits'),
  storage: () => apiGet<StorageReport>('/api/system/storage'),
  /**
   * URL for the zip of everything under `logs/`.
   *
   * Returned as a URL rather than fetched: the browser owns the download, so a 50 MiB
   * archive never becomes a Blob in the page's heap. The caller navigates an anchor to
   * it; the session token is added by `authorizedDownloadUrl` in the caller, because a
   * bare href cannot carry a header.
   */
  logsBundlePath: () => '/api/system/logs/bundle',
  /**
   * Delete (or preview, with `dryRun`) instance logs older than the configured
   * retention. The backend only touches `<data>/logs/instances`, never the rest
   * of `logs/`; `dryRun` returns the same counters without deleting.
   */
  logsCleanup: (dryRun = false) =>
    apiPost<LogCleanupResult>(
      `/api/system/logs/cleanup${dryRun ? '?dry_run=true' : ''}`,
      {},
    ),
  /** Clear regenerable caches only; databases, chats, knowledge and models are untouched. */
  cacheClear: () => apiPost<CacheClearResult>('/api/system/cache/clear', {}),
  capabilities: (model?: string, runtimeId?: string) =>
    apiGet<Record<string, unknown>>(
      `/api/system/capabilities${qs({ model, runtime_id: runtimeId })}`,
      { timeoutMs: LONG_TIMEOUT_MS },
    ),
  health: () => apiGet<{ status: string; session_id: string; pid: number }>('/api/system/health'),
  /** Copy the data directory elsewhere and point the launcher at it. */
  migrateDataDir: (target: string) =>
    apiPost<{
      source: string;
      target: string;
      files: Array<{ name: string; bytes: number; sha256: string }>;
      file_count: number;
      restart_required: boolean;
      pointer: string;
      free_bytes: number | null;
    }>('/api/system/data-dir/migrate', { target }, { timeoutMs: INDEX_TIMEOUT_MS }),
  /** Roll a migration back by deleting the pointer file. */
  clearDataDirLocation: () =>
    apiDelete<{ removed: boolean; restart_required: boolean }>('/api/system/data-dir/location'),
  /**
   * Remove the stored web-search API key.
   *
   * Its own route because an empty `web_search_api_key` in a config PUT means
   * "keep": the settings form seeds itself from a GET that never returns the key,
   * so saving an unrelated field must not erase the secret. The reply mirrors the
   * derived GET field, `web_search_key_configured: false`.
   */
  clearWebSearchKey: () =>
    apiDelete<{ cleared: boolean; web_search_key_configured: boolean }>(
      '/api/system/web-search/key',
    ),
};

// ---------------------------------------------------------------------------
// Params
// ---------------------------------------------------------------------------

export const paramsApi = {
  schema: (runtimeId?: string) =>
    apiGet<ParamSchema>(`/api/params/schema${qs({ runtime_id: runtimeId })}`, {
      timeoutMs: LONG_TIMEOUT_MS,
    }),
  defaults: () => apiGet<Record<string, unknown>>('/api/params/defaults'),
  /**
   * Use-case recipes. The route answers `{recipes: [...]}` and each entry is
   * keyed by `id` with its intent values under `values` — not `key`/`params`,
   * which is what this used to declare. Nothing called it, so the lie never
   * surfaced; `test_the_param_recipes_call_matches_the_route` now pins it.
   */
  recipes: (runtimeId?: string) =>
    apiGet<{ recipes: ParamRecipe[] }>(
      `/api/params/recipes${qs({ runtime_id: runtimeId })}`,
    ),
  buildCommand: (params: Record<string, unknown>, runtimeId?: string) =>
    apiPost<BuildCommandResult>('/api/params/build-command', {
      params,
      runtime_id: runtimeId || undefined,
    }),
  /**
   * Ask llama.cpp's own fitter what `--fit` would choose for a model on this
   * machine. It starts `llama-fit-params.exe` beside the runtime that would
   * launch, so it can take as long as reading a large GGUF from a cold disk
   * (the backend gives the tool 90 s per run and runs it twice).
   */
  fitPreview: (body: {
    model: string;
    runtime_id?: string;
    fit_target?: string;
    fit_ctx?: number;
  }) => apiPost<FitPreview>('/api/params/fit-preview', body, { timeoutMs: LONG_TIMEOUT_MS * 5 }),
};

// ---------------------------------------------------------------------------
// Models
// ---------------------------------------------------------------------------

export const modelsApi = {
  scan: (directory?: string, withCapabilities = false, withManifest = false) =>
    apiGet<ModelScanResult>(
      `/api/models/scan${qs({
        directory,
        with_capabilities: withCapabilities ? 'true' : undefined,
        with_manifest: withManifest ? 'true' : undefined,
      })}`,
      { timeoutMs: LONG_TIMEOUT_MS },
    ),
  /**
   * Directory listing for a path picker.
   *
   * The route answers `{directory, items:[{name, path, type, size_bytes?, size_human?}]}`
   * — `items`, not `entries`, and `type: 'dir' | 'file' | 'link'`, not an
   * `is_dir` boolean. This was typed the other way round and stayed latent only
   * because `PathInput` uses the native dialog instead of this route; the freeze
   * list in `test_frontend_contracts.py` records that it is deliberately unwired.
   * A wrong type on an unwired method is still a trap for the next caller.
   */
  browse: (directory?: string) =>
    apiGet<{
      directory: string;
      items: Array<{
        name: string;
        path: string;
        /** `link` is a directory-shaped link: shown, never entered. */
        type: 'dir' | 'file' | 'link';
        size_bytes?: number;
        size_human?: string;
      }>;
    }>(`/api/models/browse${qs({ directory })}`),
  manifest: (modelPath: string) =>
    apiGet<Record<string, unknown>>(`/api/models/manifest${qs({ model: modelPath })}`),
  manifestRaw: (modelPath: string) =>
    apiGet<{ content: string; format: string }>(
      `/api/models/manifest/raw${qs({ model: modelPath })}`,
    ),
  validateManifest: (body: { model: string; content: string; format: string }) =>
    apiPost<{ ok: boolean; errors: string[]; warnings: string[]; model_key?: string | null }>(
      '/api/models/manifest/validate',
      body,
    ),
  saveManifest: (body: { model: string; content: string; format: string; overwrite?: boolean }) =>
    apiPut<Record<string, unknown>>('/api/models/manifest', body),
  deleteManifest: (modelPath: string, format = 'yaml') =>
    apiDelete<Record<string, unknown>>(
      `/api/models/manifest${qs({ model: modelPath, format })}`,
    ),
  defaults: (modelPath: string) =>
    apiGet<ModelDefaults>(`/api/models/defaults${qs({ model: modelPath })}`),
  saveDefaults: (modelPath: string, params: Record<string, unknown>, runtimeId?: string) =>
    apiPut<ModelDefaults>('/api/models/defaults', {
      model: modelPath,
      params,
      ...(runtimeId !== undefined ? { runtime_id: runtimeId } : {}),
    }),
  clearDefaults: (modelPath: string) =>
    apiDelete<ModelDefaults>(`/api/models/defaults${qs({ model: modelPath })}`),
  vramEstimate: (query: {    model?: string;
    ctx_size?: number | string;
    n_gpu_layers?: number | string;
    cache_type_k?: string;
    cache_type_v?: string;
    parallel?: number | string;
    mmproj?: string;
    mmproj_offload?: boolean;
    kv_offload?: boolean;
    cpu_moe?: boolean;
    n_cpu_moe?: number | string;
  }) =>
    apiGet<VramEstimate>(
      `/api/models/vram-estimate${qs({
        model: query.model,
        ctx_size: query.ctx_size,
        n_gpu_layers: query.n_gpu_layers,
        cache_type_k: query.cache_type_k,
        cache_type_v: query.cache_type_v,
        parallel: query.parallel,
        mmproj: query.mmproj,
        mmproj_offload: query.mmproj_offload,
        kv_offload: query.kv_offload,
        cpu_moe: query.cpu_moe,
        n_cpu_moe: query.n_cpu_moe,
      })}`,
    ),
  /**
   * Download one model file from a source **the user typed**.
   *
   * There is no catalogue here on purpose: the backend refuses when
   * `model_download_enabled` is false or no directory is configured, and it refuses
   * a source it cannot verify. The reply is the finished file's name, path, byte
   * count and SHA-256 — shown to the user so the digest is a fact they can check,
   * not a claim the UI makes on the downloader's behalf.
   *
   * `sha256` is optional. When supplied it is **compared** against the finished
   * file and a mismatch removes the partial file rather than renaming it; the reply
   * then says `sha256_verified: true`. Without it the digest is computed but never
   * compared, which is why that flag exists — the UI must not print "verified" for
   * a hash nothing checked.
   */
  download: (url: string, sha256?: string) =>
    apiPost<{
      name: string;
      path: string;
      bytes: number;
      sha256: string;
      /** True only when the digest was compared against a supplied value. */
      sha256_verified: boolean;
      state: string;
    }>(
      '/api/models/download',
      sha256 ? { url, sha256 } : { url },
      { timeoutMs: LONG_TIMEOUT_MS * 20 },
    ),
  cancelDownload: (name: string) =>
    apiPost<{ signalled: boolean }>('/api/models/download/cancel', { name }),
};

// ---------------------------------------------------------------------------
// Computer use (screen capture + input injection, behind an approval gate)
// ---------------------------------------------------------------------------

export const computerUseApi = {
  /** Read-only: whether the driver exists and what the lists currently say. */
  status: () =>
    apiGet<{
      enabled: boolean;
      driver: boolean;
      allowed_apps: string[];
      blocked_apps: string[];
      monitor: number;
    }>('/api/computer/status'),
  /**
   * One screenshot. The backend refuses with 403 when the foreground process is on
   * the never-touch list or off the allow-list — the check happens **before** the
   * image is returned, because the image is the disclosure.
   *
   * No monitor argument: the configured `computer_use_monitor` is the only source
   * (the route ignores a body override). Two sources meant Settings could show one
   * screen while a caller captured another.
   */
  capture: () =>
    apiPost<{ width: number; height: number; png_base64: string; process: string }>(
      '/api/computer/capture',
      {},
      { timeoutMs: LONG_TIMEOUT_MS },
    ),
  /**
   * Inject one action. `approved` is per call on purpose: approving once must not
   * authorise the next one.
   */
  act: (body: { action: Record<string, unknown>; approved: boolean }) =>
    apiPost<{ ok: boolean; result?: unknown }>('/api/computer/act', body, {
      timeoutMs: LONG_TIMEOUT_MS,
    }),
};

// ---------------------------------------------------------------------------
// Runtimes
// ---------------------------------------------------------------------------

export const runtimesApi = {
  list: () =>
    apiGet<{
      runtimes: RuntimeProfile[];
      preferences: Record<string, string | null>;
    }>('/api/runtimes'),
  register: (body: { path: string; manifest_path?: string; display_name?: string }) =>
    apiPost<RuntimeProfile>('/api/runtimes', body, { timeoutMs: LONG_TIMEOUT_MS }),
  /**
   * Point an existing profile at a moved executable.
   *
   * The route keeps the profile id stable where it can, so the default
   * preference, history rows and in-flight `runtime_id` references stay valid.
   */
  relocate: (id: string, path: string) =>
    apiPost<RuntimeProfile>(`/api/runtimes/${enc(id)}/relocate`, { path }, {
      timeoutMs: LONG_TIMEOUT_MS,
    }),
  probe: (id: string) =>
    apiPost<RuntimeProfile>(`/api/runtimes/${enc(id)}/probe`, undefined, {
      timeoutMs: LONG_TIMEOUT_MS,
    }),
  rename: (id: string, displayName: string) =>
    apiPut<RuntimeProfile>(`/api/runtimes/${enc(id)}`, { display_name: displayName }),
  remove: (id: string) => apiDelete<Record<string, unknown>>(`/api/runtimes/${enc(id)}`),
  preferences: () => apiGet<RuntimePreferences>('/api/runtimes/preferences'),
  setPreferences: (body: Record<string, string | null>) =>
    apiPut<RuntimePreferences>('/api/runtimes/preferences', { defaults: body }),
};

// ---------------------------------------------------------------------------
// Instances
// ---------------------------------------------------------------------------

export const instancesApi = {
  list: () => apiGet<Instance[]>('/api/instances'),
  detail: (id: string) => apiGet<Instance>(`/api/instances/${enc(id)}`),
  create: (body: Record<string, unknown>) => apiPost<Instance>('/api/instances', body),
  diagnose: (body: Record<string, unknown>) =>
    apiPost<DiagnoseResult>('/api/diagnose', body, { timeoutMs: LONG_TIMEOUT_MS }),
  command: (id: string) =>
    apiGet<{ argv: string[]; command: string }>(`/api/instances/${enc(id)}/command`),
  diagnosis: (id: string) => apiGet<DiagnosisReport>(`/api/instances/${enc(id)}/diagnosis`),
  stop: (id: string, force = false) =>
    apiPost<Instance>(`/api/instances/${enc(id)}/stop`, { force }),
  restart: (id: string) => apiPost<Instance>(`/api/instances/${enc(id)}/restart`),
  remove: (id: string) => apiDelete<Record<string, unknown>>(`/api/instances/${enc(id)}`),
  watch: (handlers: SocketHandlers): SocketWatcher => watchSocket('/ws/instances', handlers),
  watchLogs: (id: string, handlers: SocketHandlers): SocketWatcher =>
    watchSocket(`/ws/instances/${enc(id)}/logs`, handlers),
  watchMetrics: (handlers: SocketHandlers): SocketWatcher =>
    watchSocket('/ws/system/metrics', handlers),
};

// ---------------------------------------------------------------------------
// Developer mode (gated server-side by `developer_mode`)
// ---------------------------------------------------------------------------

/** One instance's scrape target, as `/api/developer/status` reports it. */
export interface DeveloperInstance {
  id: string;
  name: string;
  status: string;
  port: number | null;
  /** Present only when the instance was started with `--metrics`. */
  metrics_url: string | null;
  serves_chat: boolean;
}

/** `/props` + `/slots` + `/lora-adapters` for one running instance. */
export interface DeveloperInstanceDetail {
  id: string;
  name: string;
  model_path: string;
  /** Redacted argv/command of the running generation (for debug display). */
  argv: string[];
  command: string;
  /** Tail typed in `extra_args`; editable from DeveloperPanel. */
  extra_args: string;
  /** Actual running argv contains `--metrics` (not just a requested param). */
  metrics_enabled: boolean;
  /** Launch-time LoRA fields; adding/removing requires a restart. */
  lora_launch: string[];
  lora_scaled: string;
  /** `null` = this build/model does not answer; the editor keeps its static list. */
  reasoning_effort_levels: string[] | null;
  reasoning_effort_rejected: string[];
  is_sleeping: boolean | null;
  /** `null` when the build was started with `--no-slots`. */
  slots:
    | Array<{
        id: number;
        is_processing: boolean;
        n_ctx: number | null;
        n_past: number | null;
        id_task: number | null;
        timings: Record<string, unknown> | null;
      }>
    | null;
  /** `null` when the build has no LoRA support (no `--lora` given). */
  lora_adapters: Array<{ id: number; path: string; scale: number }> | null;
  metrics_url: string | null;
}

export interface DeveloperRequestLogEntry {
  seq: number;
  at: string;
  source: 'gateway' | 'chat' | string;
  method: string;
  path: string;
  status: number | null;
  ms: number | null;
  instance_id: string | null;
  instance_name: string | null;
  body: unknown;
  body_chars: number;
  truncated: boolean;
}

export interface DeveloperRequestLogResponse {
  entries: DeveloperRequestLogEntry[];
  capacity: number;
  body_chars: number;
}

export const developerApi = {
  /**
   * Mode state plus each instance's scrape target.
   *
   * Reachable while the mode is **off** (it answers `enabled: false`) so the page
   * can render the switch itself; every other developer route refuses with 403.
   */
  status: () =>
    apiGet<{ enabled: boolean; instances: DeveloperInstance[] }>('/api/developer/status'),
  instance: (id: string) =>
    apiGet<DeveloperInstanceDetail>(`/api/developer/instance/${enc(id)}`, {
      timeoutMs: LONG_TIMEOUT_MS,
    }),
  /**
   * Change adapter scales on a **running** process. A new adapter file needs a
   * restart (`--lora` is a launch argument), so this only takes `{id, scale}`.
   */
  setLora: (id: string, adapters: Array<{ id: number; scale: number }>) =>
    apiPost<{ adapters: Array<{ id: number; path: string; scale: number }> }>(
      `/api/developer/instance/${enc(id)}/lora`,
      { adapters },
      { timeoutMs: LONG_TIMEOUT_MS },
    ),
  /** Restart with schema-known launch overrides (metrics, LoRA list, extra_args, …). */
  launch: (id: string, overrides: Record<string, unknown>) =>
    apiPost<Instance>(
      `/api/developer/instance/${enc(id)}/launch`,
      { overrides },
      { timeoutMs: LONG_TIMEOUT_MS },
    ),
  /** Add/remove a launch-time LoRA adapter; both actions restart the instance. */
  loraAdapter: (id: string, action: 'add' | 'remove', path: string) =>
    apiPost<Instance>(
      `/api/developer/instance/${enc(id)}/lora/adapters`,
      { action, path },
      { timeoutMs: LONG_TIMEOUT_MS },
    ),
  /** Redacted Gateway/Chat requests captured while developer mode is on. */
  requests: (limit = 30, source?: 'gateway' | 'chat') =>
    apiGet<DeveloperRequestLogResponse>(`/api/developer/requests${qs({ limit, source })}`),
  clearRequests: (source?: 'gateway' | 'chat') =>
    apiDelete<{ cleared: boolean }>(`/api/developer/requests${qs({ source })}`),
};

// ---------------------------------------------------------------------------
// Chat
// ---------------------------------------------------------------------------

export interface AppendMessageBody {
  role: 'user' | 'assistant' | 'tool' | 'system';
  content: string;
  stats?: Record<string, unknown>;
  attachments?: Array<{ name: string; content: string }>;
  reasoning?: string;
  tool_call_id?: string;
}

export const chatsApi = {
  /**
   * Conversation list.
   *
   * The backend wraps it in `{conversations: [...]}`. Typing the reply as a bare
   * `Conversation[]` here made `conversations.data ?? []` an **object**, so
   * `sortConversations` threw inside the sidebar's `useMemo` and every user saw
   * "No conversations yet" no matter how many they had. Only a real browser caught
   * it: the API reply is a valid 200 and the shape error happens downstream
   * (2026-11-23).
   */
  /**
   * Conversation list.
   *
   * The backend replies with `{conversations: [...]}`; this unwraps it. Typing the
   * reply as a bare array made `conversations.data ?? []` an **object**, so
   * `sortConversations` threw inside the sidebar's `useMemo` and every user saw
   * "No conversations yet" regardless of how many they had. The reply was a valid
   * 200, so only a real browser could see it (2026-11-23).
   */
  list: (limit = 200) =>
    apiGet<{ conversations: Conversation[] }>(`/api/chats${qs({ limit })}`).then(
      (payload) => payload.conversations ?? [],
    ),
  search: (query: string, limit = 30) =>
    apiGet<{ results: ChatSearchHit[] }>(`/api/chats/search${qs({ q: query, limit })}`),
  create: (body: {
    title?: string;
    instance_id?: string | null;
    model?: string | null;
    params?: Record<string, unknown>;
    knowledge_base_id?: string | null;
    /** Multi-base binding; takes precedence over `knowledge_base_id` when present. */
    knowledge_base_ids?: string[];
    model_key?: string | null;
    /**
     * Create the chat **inside** a project. The backend copies that project's
     * `working_folder` into the chat's `tool_root` in the same transaction, which
     * is how a project chat gets file access without the user picking a folder
     * again. Omitting it creates a plain chat with no root.
     */
    project_id?: string | null;
  }) => apiPost<Conversation>('/api/chats', body),
  detail: (id: string) => apiGet<ConversationDetail>(`/api/chats/${enc(id)}`),
  update: (id: string, body: Partial<Pick<Conversation, 'title' | 'pinned' | 'params' | 'instance_id' | 'model' | 'model_key' | 'knowledge_base_id' | 'knowledge_base_ids' | 'tool_root' | 'project_id'>>) =>
    apiPatch<Conversation>(`/api/chats/${enc(id)}`, body),
  remove: (id: string) => apiDelete<Record<string, unknown>>(`/api/chats/${enc(id)}`),
  appendMessage: (id: string, body: AppendMessageBody) =>
    apiPost<ChatMessage>(`/api/chats/${enc(id)}/messages`, body),
  /**
   * Edit a message. `truncate_after` drops every message that follows it.
   *
   * The reply carries three fields, and the names matter:
   * - `message` — the edited row
   * - `deleted` — how many later messages the truncation removed
   * - `conversation_title` — the title **may have been re-derived** when the
   *   edited row was the first user message, so the caller must refresh it
   *
   * It used to be typed `{deleted, title}`; `title` was never sent and
   * `conversation_title` was ignored, so an edited first message left a stale
   * title until the next reload.
   */
  updateMessage: (
    id: string,
    messageId: string | number,
    body: { content?: string; truncate_after?: boolean; reasoning?: string },
  ) =>
    apiPatch<{ message: ChatMessage; deleted: number; conversation_title: string | null }>(
      `/api/chats/${enc(id)}/messages/${enc(String(messageId))}`,
      body,
    ),
  deleteMessage: (id: string, messageId: string | number) =>
    apiDelete<Record<string, unknown>>(`/api/chats/${enc(id)}/messages/${enc(String(messageId))}`),
  branch: (id: string, body: { message_id?: number | string; title?: string } = {}) =>
    apiPost<ConversationDetail>(`/api/chats/${enc(id)}/branch`, body),
  clear: () => apiPost<{ deleted: number }>('/api/chats/clear'),
  purge: (body: { older_than_days?: number; keep?: number }) =>
    apiPost<{ deleted: number }>('/api/chats/purge', body),
  export: (id: string) => apiGet<Record<string, unknown>>(`/api/chats/${enc(id)}/export`),
  import: (payload: unknown) =>
    apiPost<{ imported: number; skipped?: number }>('/api/chats/import', payload),
  exportAll: () => apiGet<ChatExportBundle>('/api/chats/export-all'),
  /** Idempotent: existing conversations are never overwritten or duplicated. */
  importAll: (payload: unknown) =>
    apiPost<ChatImportAllResult>('/api/chats/import-all', payload),
};

// ---------------------------------------------------------------------------
// Chat presets
// ---------------------------------------------------------------------------

/** Body accepted by `PUT /api/chat-presets/{id}`: every field is optional. */
export interface ChatPresetUpdateBody {
  name?: string;
  description?: string;
  system?: string;
  /**
   * Complete replacement, not a partial merge: omitted keys fall back to the
   * factory defaults and omitting `seed` removes it. `null` is a no-op the route
   * accepts; callers should simply omit the field when they mean "unchanged".
   */
  params?: PresetParams;
}

/**
 * Named system prompt + generation parameter sets (the LM Studio-style preset
 * manager), plus the global defaults new conversations inherit.
 *
 * `list` is the state envelope itself (not `{presets: [...]}` alone) so every
 * caller — inspector, sidebar, manager — sees the same default id and defaults.
 * Mutations return `{preset, state}` or `state`; the manager writes that state
 * straight into the query cache and invalidates `['chat', 'presets']`.
 */
export const chatPresetsApi = {
  list: () => apiGet<ChatPresetState>('/api/chat-presets'),
  create: (body: {
    name: string;
    description?: string;
    system?: string;
    params?: Partial<PresetParams>;
    set_default?: boolean;
  }) => apiPost<{ preset: Preset; state: ChatPresetState }>('/api/chat-presets', body),
  update: (id: string, body: ChatPresetUpdateBody) =>
    apiPut<{ preset: Preset; state: ChatPresetState }>(
      `/api/chat-presets/${enc(id)}`,
      body,
    ),
  remove: (id: string) => apiDelete<ChatPresetState>(`/api/chat-presets/${enc(id)}`),
  /** Replace the global defaults (also clears `default_preset_id` server-side). */
  saveDefaults: (body: { system?: string; params?: Partial<PresetParams> }) =>
    apiPut<ChatPresetState>('/api/chat-presets/defaults', body),
  /** Mark a preset as the default for new conversations, or clear it with null. */
  setDefault: (presetId: string | null) =>
    apiPut<ChatPresetState>('/api/chat-presets/default', { preset_id: presetId }),
};

// ---------------------------------------------------------------------------
// Persistent memory
// ---------------------------------------------------------------------------

export interface MemoryScope {
  scope: string;
  revision: number;
  entries: string[];
  bytes: number;
  max_bytes: number;
  updated_at: number | null;
}

export const memoryApi = {
  get: (scope = 'personal') =>
    apiGet<MemoryScope>(`/api/memory${qs({ scope })}`),
  replace: (scope: string, entries: string[]) =>
    apiPut<MemoryScope>('/api/memory', { scope, entries }),
  clear: (scope = 'personal') => apiDelete<{ removed: boolean }>(`/api/memory${qs({ scope })}`),
};

// ---------------------------------------------------------------------------
// Projects
// ---------------------------------------------------------------------------

export interface Project {
  id: string;
  name: string;
  description: string;
  knowledge_base_id: string | null;
  /**
   * Absolute directory every chat created inside this project inherits as its
   * `tool_root` — that inheritance *is* the Agent capability in the project
   * model. `null` means "grouping only, no file access".
   */
  working_folder: string | null;
  /** Derived from the id (`project:<id>`), never stored separately. */
  memory_scope: string;
  conversation_count: number | null;
  created_at: number;
  updated_at: number;
}

export const projectsApi = {
  list: () => apiGet<{ projects: Project[] }>('/api/projects'),
  detail: (id: string) => apiGet<Project>(`/api/projects/${enc(id)}`),
  create: (body: {
    name: string;
    description?: string;
    knowledge_base_id?: string | null;
    working_folder?: string | null;
  }) => apiPost<Project>('/api/projects', body),
  update: (
    id: string,
    body: {
      name?: string;
      description?: string;
      knowledge_base_id?: string | null;
      working_folder?: string | null;
    },
  ) => apiPatch<Project>(`/api/projects/${enc(id)}`, body),
  /** Deletes the grouping only; its conversations become ungrouped. */
  remove: (id: string) => apiDelete<{ deleted: boolean; conversations_kept: boolean }>(`/api/projects/${enc(id)}`),
};

// ---------------------------------------------------------------------------
// Skills
// ---------------------------------------------------------------------------

export interface Skill {
  id: string;
  name: string;
  description: string;
  instructions: string;
  /** `null` = no restriction; `[]` = no tools at all. */
  allowed_tools: string[] | null;
  enabled: boolean;
  created_at: number;
  updated_at: number;
}

export const skillsApi = {
  list: (enabledOnly = false) =>
    apiGet<{ skills: Skill[] }>(`/api/skills${qs({ enabled_only: enabledOnly ? 'true' : undefined })}`),
  /**
   * One skill by id.
   *
   * `GET /api/skills/{id}` existed with no client method at all, so it was
   * invisible to both the caller sweep and its freeze list — the sweep only parsed
   * `index.ts` and a route with no method is not a method without a caller. Listed
   * here so the gate can see it and hold it to the same rule as everything else.
   */
  detail: (id: string) => apiGet<Skill>(`/api/skills/${enc(id)}`),
  create: (body: {
    name: string;
    instructions?: string;
    allowed_tools?: string[] | null;
    description?: string;
    enabled?: boolean;
  }) => apiPost<Skill>('/api/skills', body),
  update: (id: string, body: Partial<Omit<Skill, 'id' | 'created_at' | 'updated_at'>>) =>
    apiPatch<Skill>(`/api/skills/${enc(id)}`, body),
  remove: (id: string) => apiDelete<{ deleted: boolean }>(`/api/skills/${enc(id)}`),
};

// ---------------------------------------------------------------------------
// Scheduled tasks
// ---------------------------------------------------------------------------

/** Mirrors `core.schedule_rules.Schedule`; `kind` is the discriminant. */
export type Schedule =
  | { kind: 'once'; run_at?: number }
  | { kind: 'hourly'; hours: number }
  | { kind: 'daily'; at: string; timezone?: string }
  | { kind: 'weekly'; at: string; weekday: number; timezone?: string };

export interface ScheduledTask {
  id: string;
  name: string;
  prompt: string;
  schedule: Schedule;
  /** Epoch **milliseconds**, like `next_run_at` — not seconds. */
  anchored_at: number | null;
  instance_id: string | null;
  /** Frozen model target resolved when the task was created (null for old rows). */
  model: string | null;
  /** Model key paired with `model`, frozen at creation. */
  model_key: string | null;
  enabled: boolean;
  next_run_at: number | null;
  created_at: number;
  updated_at: number;
  schedule_label: string;
}

export interface ScheduledTaskRun {
  id: string;
  task_id: string;
  status: 'running' | 'ok' | 'failed';
  started_at: number;
  finished_at: number | null;
  conversation_id: string | null;
  error: string | null;
  error_code: string | null;
}

export const scheduledApi = {
  list: () => apiGet<{ tasks: ScheduledTask[] }>('/api/scheduled-tasks'),
  detail: (id: string) => apiGet<ScheduledTask>(`/api/scheduled-tasks/${enc(id)}`),
  create: (body: {
    name: string;
    prompt: string;
    schedule: Schedule;
    instance_id?: string | null;
    enabled?: boolean;
  }) => apiPost<ScheduledTask>('/api/scheduled-tasks', body),
  update: (
    id: string,
    body: Partial<{
      name: string;
      prompt: string;
      schedule: Schedule;
      instance_id: string | null;
      enabled: boolean;
    }>,
  ) => apiPatch<ScheduledTask>(`/api/scheduled-tasks/${enc(id)}`, body),
  remove: (id: string) => apiDelete<{ removed: boolean }>(`/api/scheduled-tasks/${enc(id)}`),
  runs: (id: string, limit = 20) =>
    apiGet<{ runs: ScheduledTaskRun[] }>(
      `/api/scheduled-tasks/${enc(id)}/runs${qs({ limit })}`,
    ),
  /** Execute now. A refused run answers 409 with `{code, message}`. */
  runNow: (id: string) =>
    apiPost<{ run_id: string; conversation_id: string }>(
      `/api/scheduled-tasks/${enc(id)}/run`,
      {},
      { timeoutMs: LONG_TIMEOUT_MS },
    ),
};

export const chatApi = {
  /**
   * Execute one **user-approved** call.
   *
   * `enabled_mcp_servers` is the conversation's MCP binding and is required
   * context for `mcp__*` names: the backend enforces its triple gate (global
   * `mcp_enabled` + registry-enabled + this binding) with it. Absent/empty keeps
   * the legacy semantics for builtin tools, which is why it is optional.
   */
  executeTool: (body: {
    name: string;
    arguments: Record<string, unknown>;
    root: string;
    conversation_id?: string;
    enabled_tools?: string[];
    enabled_mcp_servers?: string[];
    /** Consent level for this run; `full` also lifts the root requirement. */
    permission_level?: string;
  }) =>
    apiPost<{ ok: boolean; result?: unknown; error?: string }>('/api/chat/tools/execute', body, {
      timeoutMs: LONG_TIMEOUT_MS,
    }),
  /**
   * Describe what an approved call would touch — resolved path, full argv, risk.
   * Pure: no execution. Called when the approval card renders.
   */
  previewTool: (body: {
    name: string;
    arguments: Record<string, unknown>;
    root: string;
    permission_level?: string;
  }) =>
    apiPost<{
      ok: boolean;
      risk?: string;
      summary?: string;
      target?: string;
      argv?: string[];
      cwd?: string;
      reason?: string;
      diff?: { added?: number; removed?: number };
    }>('/api/chat/tools/preview', body, { timeoutMs: LONG_TIMEOUT_MS }),
};

// ---------------------------------------------------------------------------
// Knowledge
// ---------------------------------------------------------------------------

export const knowledgeApi = {
  list: () => apiGet<{ bases: KnowledgeBase[] }>('/api/knowledge'),
  /** Detail returns `{ base, documents }` — not a merged object. */
  detail: (id: string) => apiGet<KnowledgeDetail>(`/api/knowledge/${enc(id)}`),
  create: (body: Record<string, unknown>) => apiPost<KnowledgeBase>('/api/knowledge', body),
  update: (id: string, body: Record<string, unknown>) =>
    apiPatch<KnowledgeBase>(`/api/knowledge/${enc(id)}`, body),
  remove: (id: string) => apiDelete<Record<string, unknown>>(`/api/knowledge/${enc(id)}`),
  addDocuments: (id: string, paths: string[]) =>
    apiPost<{ added: number }>(
      `/api/knowledge/${enc(id)}/documents`,
      { paths },
      { timeoutMs: INDEX_TIMEOUT_MS },
    ),
  removeDocument: (id: string, documentId: string) =>
    apiDelete<Record<string, unknown>>(
      `/api/knowledge/${enc(id)}/documents/${enc(documentId)}`,
    ),
  chunks: (id: string, documentId: string, limit = 200) =>
    apiGet<{ document: KnowledgeDocument; chunks: KnowledgeChunk[] }>(
      `/api/knowledge/${enc(id)}/documents/${enc(documentId)}/chunks${qs({ limit })}`,
    ),
  index: (id: string, force = false) =>
    apiPost<{ scheduled: boolean; force: boolean }>(`/api/knowledge/${enc(id)}/index`, { force }),
  cancel: (id: string) =>
    apiPost<{ cancelled: boolean }>(`/api/knowledge/${enc(id)}/cancel`),
  search: (id: string, query: string, limit?: number) =>
    apiGet<{ results: KnowledgeSearchHit[] }>(
      `/api/knowledge/${enc(id)}/search${qs({ q: query, limit })}`,
      { timeoutMs: SEARCH_TIMEOUT_MS },
    ),
  unloadServices: () =>
    apiPost<{ released: number }>('/api/knowledge/services/unload'),
  servicesStatus: () => apiGet<KnowledgeServicesStatus>('/api/knowledge/services/status'),
};

// ---------------------------------------------------------------------------
// Presets / history / backups
// ---------------------------------------------------------------------------

/**
 * History.
 *
 * The id is a **number**: `history.db.launch_history.id` is a SQLite AUTOINCREMENT
 * and the route declares `record_id: int`. This client used to type every id as
 * `string` (copied from the other domains, whose ids are opaque `chat_…`/`proj_…`
 * tokens), which typechecked fine and would have shipped a call site passing the
 * wrong shape to `enc()`. §2.41: a type that disagrees with the route is a lie the
 * compiler cannot catch.
 */
export const historyApi = {
  /**
   * A **bare array**, not an envelope. `GET /api/history` forwards
   * `history_store.list_history()`'s list directly.
   *
   * This was typed `{records: HistoryRecord[]}` and the History tab read
   * `data.records`, which is `undefined` — the tab reported "no records" for
   * every user no matter how many launches were stored. A 200 with a valid JSON
   * body, no error, no console message: exactly the silent shape §2.46 warns
   * about. `test_the_history_list_call_matches_the_bare_array_route` pins it.
   *
   * There is no total to page on: the route is LIMIT/OFFSET only, so "is there
   * another page" is answered by a full page coming back.
   */
  list: (limit = 50, offset = 0) =>
    apiGet<HistoryRecord[]>(`/api/history${qs({ limit, offset })}`),
  detail: (id: number) => apiGet<HistoryRecord>(`/api/history/${enc(String(id))}`),
  remove: (id: number) => apiDelete<Record<string, unknown>>(`/api/history/${enc(String(id))}`),
  /**
   * Clear the whole launch history.
   *
   * The route answers `{deleted_count}`, not `{deleted}`. No caller reads the
   * number today, which is exactly why the wrong name survived: a response field
   * nobody consumes cannot fail loudly.
   */
  clear: () => apiPost<{ deleted_count: number }>('/api/history/clear'),
  relaunch: (id: number) => apiPost<Instance>(`/api/history/${enc(String(id))}/relaunch`),
};

export const backupsApi = {
  list: () => apiGet<BackupsResponse>('/api/backups'),
  create: (includeLogs = false) =>
    apiPost<BackupEntry>('/api/backups', { include_logs: includeLogs }, {
      timeoutMs: INDEX_TIMEOUT_MS,
    }),
  inspect: (name: string) => apiGet<Record<string, unknown>>(`/api/backups/${enc(name)}`),
  remove: (name: string) => apiDelete<Record<string, unknown>>(`/api/backups/${enc(name)}`),
  restore: (name: string) =>
    apiPost<{ restart_required: boolean }>('/api/backups/restore', { name }),
  cancelPending: () => apiDelete<Record<string, unknown>>('/api/backups/pending'),
};

// ---------------------------------------------------------------------------
// Local API server (management plane only)
// ---------------------------------------------------------------------------

export const apiServerApi = {
  status: () => apiGet<ApiServerStatus>('/api/api-server/status'),
  logs: (limit = 100) =>
    apiGet<{ entries: ApiServerLogEntry[]; capacity: number }>(
      `/api/api-server/logs${qs({ limit })}`,
    ),
  clearLogs: () => apiDelete<Record<string, unknown>>('/api/api-server/logs'),
  restart: () => apiPost<ApiServerStatus>('/api/api-server/restart', {}),
  /** Flat dictionary (see `ApiServerRecipes`), not `{recipes: [...]}`. */
  recipes: () => apiGet<ApiServerRecipes>('/api/api-server/recipes'),
  /** Remove the gateway key. Its own route: an empty key in a config PUT means "keep". */
  clearKey: () => apiDelete<{ cleared: boolean }>('/api/api-server/key'),
};

// ---------------------------------------------------------------------------
// Usage statistics
// ---------------------------------------------------------------------------

export const usageApi = {
  summary: (days = 30) => apiGet<UsageSummary>(`/api/usage/summary${qs({ days })}`),
};

// ---------------------------------------------------------------------------
// Tools: builtin catalogue, MCP servers, tool packs
// ---------------------------------------------------------------------------

/**
 * The Tools page's data layer.
 *
 * Every mutating route invalidates `['tools', 'catalog']` in the caller — the
 * catalog is one aggregate reply, so a partial update anywhere (server toggled,
 * pack flipped, probe recorded) is expressed as a refetch rather than a
 * hand-merged cache patch that can drift from the server.
 *
 * Probe and refresh spawn an MCP client connection (and, for stdio, a process),
 * so they carry the long timeout: a slow server must time out with a readable
 * probe record, not with the default 20 s client timeout mid-handshake.
 */
export const toolsApi = {
  /** One aggregate reply for the whole page; see `ToolsCatalog` for the shape. */
  catalog: () => apiGet<ToolsCatalog>('/api/tools/catalog'),
  createMcpServer: (body: McpServerInput) =>
    apiPost<{ server: McpServerPublic }>('/api/tools/mcp-servers', body, {
      timeoutMs: LONG_TIMEOUT_MS,
    }),
  /**
   * Update one server. **The body is merged onto the stored record** — every
   * field the client omits keeps its stored value, which is how the edit dialog
   * preserves secrets it can only see masked: an untouched `env` is omitted, not
   * echoed back (the mask is display-only; storing it would break the server's
   * auth silently). The reply is the merged, masked public record.
   */
  updateMcpServer: (id: string, body: Partial<McpServerInput>) =>
    apiPut<{ server: McpServerPublic }>(`/api/tools/mcp-servers/${enc(id)}`, body, {
      timeoutMs: LONG_TIMEOUT_MS,
    }),
  /** The reply's `deleted` is the removed id (a truthy string), not a boolean. */
  deleteMcpServer: (id: string) =>
    apiDelete<{ deleted: string }>(`/api/tools/mcp-servers/${enc(id)}`),
  /**
   * Connectivity + tool-list check. The reply is the bare outcome — `at` does not
   * exist until `record_probe` stores it, after which the catalog's `last_probe`
   * carries it.
   */
  probeMcpServer: (id: string) =>
    apiPost<{ probe: McpProbeOutcome }>(`/api/tools/mcp-servers/${enc(id)}/probe`, undefined, {
      timeoutMs: LONG_TIMEOUT_MS,
    }),
  /** Re-read the server's tool list without a full probe round trip. */
  refreshMcpServer: (id: string) =>
    apiPost<{ tools: McpToolInfo[]; tool_count: number; error?: string }>(
      `/api/tools/mcp-servers/${enc(id)}/refresh`,
      undefined,
      { timeoutMs: LONG_TIMEOUT_MS },
    ),
  /**
   * Enable/disable one synced tool. A dedicated endpoint instead of round-tripping
   * the whole `disabled_tools` list: the catalog only caches the tools listed this
   * round, so rebuilding the list here would drop stale entries silently.
   */
  setMcpToolDisabled: (id: string, name: string, disabled: boolean) =>
    apiPost<{ server: McpServerPublic }>(`/api/tools/mcp-servers/${enc(id)}/tools`, {
      name,
      disabled,
    }),
  setToolPackEnabled: (id: string, enabled: boolean) =>
    apiPut<{ pack: ToolPackInfo }>(`/api/tools/dir-packs/${enc(id)}`, { enabled }),
  /** Rescan the tool directory; answers the new pack list, not a delta. */
  scanToolDir: () =>
    apiPost<{ path: string; packs: ToolPackInfo[] }>('/api/tools/dir-packs/scan', undefined, {
      timeoutMs: LONG_TIMEOUT_MS,
    }),
};

// The `pi_*` type re-exports were removed on 2026-12-08. The integration is gone
// end to end (AGENTS §4): ten backend routes, nine config keys and `followPiSession`
// all deleted, so exporting six types for a 404 was dead surface that a future
// caller would have trusted.

// ---------------------------------------------------------------------------
// Integration packages and speech synthesis (2.3.1)
// ---------------------------------------------------------------------------

/** One thing that stops a feature from working, and the features it stops. */
export interface PackageGap {
  category: 'component' | 'runtime' | 'model' | 'build';
  key: string;
  /**
   * Stable identifier: the page shows `packages.gapText.<code>` with `params`
   * interpolated, and falls back to `detail` only when there is no translation.
   * `detail` is Chinese, written for the API and the log.
   */
  code: string;
  detail: string;
  /** A `name` param here is itself a key suffix: `packages.dep.<name>`. */
  params: Record<string, string>;
  /**
   * Runtime gaps only. `missing` = not loadable anywhere on this machine; `path` =
   * loadable here because an installation outside the package is on PATH, which
   * says nothing about the next machine. Empty for every other kind of gap.
   */
  resolution: '' | 'missing' | 'path';
  blocks: string[];
}

/**
 * Whether the launcher has a working path for an entry point a package ships.
 * `registered` means the build ships the tool and no feature runs it.
 */
export type PackageInterfaceStatus = 'wired' | 'registered';

/**
 * A whole llama.cpp build output directory, inventoried as one unit.
 *
 * Deliberately not a `RuntimeProfile`: a profile is one executable, a package is
 * many artifacts plus the gaps that decide which features work.
 */
export interface PackageManifest {
  schema_version: number;
  id: string;
  path: string;
  version: string | null;
  build: number | null;
  components: Array<{ name: string; layer: string; size: number | null }>;
  layers: Record<string, string[]>;
  counts: Record<string, number>;
  total_bytes: number;
  build_flags: {
    cpu_variants: number;
    cpu_multiversion: boolean;
    backends: string[];
    has_openmp_lib: boolean;
    has_gguf_quantize: boolean;
    cuda_has_ptx: boolean | null;
  };
  capabilities: string[];
  /**
   * One row per capability, saying whether this launcher has a working path for
   * it. A file in the directory is not a feature: `llama-quantize.exe` is listed
   * as `registered`, and nothing in the product runs it.
   */
  interfaces: Array<{ name: string; status: PackageInterfaceStatus }>;
  gaps: PackageGap[];
  gaps_by_category?: Record<string, PackageGap[]>;
  /** Launchable on this machine. */
  ready: boolean;
  /** `ready` **and** free of build/runtime gaps — safe to hand to someone else. */
  distributable: boolean;
  server_executable: string | null;
  probes: Array<{ name: string; ok: boolean; exit_code: number | null; error: string | null }>;
  /** Present only when read from the saved list. */
  directory_exists?: boolean;
  available?: boolean;
  availability_reason?: string;
}

export const packagesApi = {
  list: () => apiGet<{ packages: PackageManifest[] }>('/api/packages'),
  /** Inventory a directory without saving it, so the page can show the result first. */
  detect: (path: string) =>
    apiPost<PackageManifest>('/api/packages/detect', { path }, { timeoutMs: LONG_TIMEOUT_MS }),
  create: (path: string) =>
    apiPost<PackageManifest>('/api/packages', { path }, { timeoutMs: LONG_TIMEOUT_MS }),
  detail: (id: string) => apiGet<PackageManifest>(`/api/packages/${enc(id)}`),
  /** Register the package's own llama-server.exe; also makes it the default. */
  bind: (id: string) =>
    apiPost<{ package: PackageManifest; runtime: RuntimeProfile }>(
      `/api/packages/${enc(id)}/bind`,
      undefined,
      { timeoutMs: LONG_TIMEOUT_MS },
    ),
  remove: (id: string) => apiDelete<{ removed: string }>(`/api/packages/${enc(id)}`),
};

// ---------------------------------------------------------------------------
// Aggregate export, for call sites that prefer one object
// ---------------------------------------------------------------------------

export const api = {
  system: systemApi,
  params: paramsApi,
  models: modelsApi,
  runtimes: runtimesApi,
  instances: instancesApi,
  developer: developerApi,
  chats: chatsApi,
  chatPresets: chatPresetsApi,
  chat: chatApi,
  knowledge: knowledgeApi,
  history: historyApi,
  backups: backupsApi,
  apiServer: apiServerApi,
  usage: usageApi,
  memory: memoryApi,
  projects: projectsApi,
  skills: skillsApi,
  scheduled: scheduledApi,
  tools: toolsApi,
  packages: packagesApi,
} as const;

export type { RequestOptions, SocketWatcher, SocketHandlers };
export type {
  ChatAttachment,
  ChatMessage,
  ChatPresetState,
  ChatToolCall,
  Conversation,
  ConversationDetail,
  Instance,
  ModelEntry,
  ParamSchema,
  Preset,
  PresetParams,
  RuntimePreferences,
  RuntimeProfile,
};
