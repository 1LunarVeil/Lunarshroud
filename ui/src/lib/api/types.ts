/**
 * Backend response/request shapes.
 *
 * These mirror the FastAPI handlers exactly. Where a field is optional in the
 * backend it is optional here; where the backend returns `null` for "not
 * applicable" the type says `| null` rather than `| undefined`, so callers are
 * forced to handle it.
 */

// ---------------------------------------------------------------------------
// System
// ---------------------------------------------------------------------------

export type InstanceStatus =
  | 'idle'
  | 'starting'
  | 'running'
  | 'stopping'
  | 'stopped'
  | 'failed';

export interface DiagnosisEntry {
  severity: 'error' | 'warning' | 'info' | string;
  code: string;
  message: string;
  hint?: string;
}

export interface LogLine {
  timestamp: string;
  source: 'stdout' | 'stderr' | 'system' | string;
  line: string;
}

export interface Instance {
  id: string;
  name: string;
  preset_id: string | null;
  preset_name: string | null;
  restarted_from: string | null;
  runtime_id: string | null;
  runtime_label: string | null;
  model_key: string | null;
  variant_key: string | null;
  /** Instance that replaced this one after a restart (old → new generation). */
  replaced_by: string | null;
  /** First instance of this restart chain; null/equal to id for the root. */
  chain_root: string | null;
  status: InstanceStatus;
  pid: number | null;
  port: number | null;
  host: string;
  started_at: string | null;
  stopped_at: string | null;
  duration_seconds: number;
  /** False when readiness never succeeded — the UI hides the uptime row then. */
  ever_ready: boolean;
  exit_code: number | null;
  error_message: string | null;
  warnings: string[];
  model_path: string;
  /** False for embedding/rerank instances: they reject chat completions. */
  serves_chat: boolean;
  /** Effective context window actually passed to llama-server (after --fit). */
  effective_ctx_size: number;
  context_size: number;
  command: string | null;
  supports_vision: boolean;
  declared_tools: string[];
  diagnosis?: DiagnosisEntry[];
  logs?: LogLine[];
}

/**
 * One GPU row.
 *
 * **The names are the route's, not invented ones.** `gpu_monitor.snapshot()`
 * emits `utilization` and `temperature`; this interface used to say
 * `utilization_percent` / `temperature_c`, so the resource-monitor table
 * rendered `—` in both columns forever with no error (a §2.41-class silent
 * lie — `apiGet<T>` casts, so nothing complains).
 */
export interface GpuInfo {
  index: number;
  name: string;
  memory_total_mb: number;
  memory_used_mb: number;
  utilization: number | null;
  temperature: number | null;
}

/** GPU-owning process, as reported by `/api/system/overview`. */
export interface GpuProcess {
  pid: number;
  name: string;
  memory_used_mb: number;
  /** True when the pid belongs to an instance this launcher started. */
  managed?: boolean;
}

/**
 * `/api/system/overview`.
 *
 * Units are in the names the route sends: **GB** for the memory pair (not MB;
 * reading `memory_used_mb` off a GB field is how the status bar showed `—`
 * permanently) and **MB** for GPU memory.
 */
export interface SystemOverview {
  timestamp?: number;
  cpu_percent: number;
  memory_percent?: number;
  memory_used_gb: number;
  memory_total_gb: number;
  gpus: GpuInfo[];
  gpu_processes?: GpuProcess[];
}

/**
 * `/api/system/paths` — runtime locations the Developer tab lists so they can be
 * copied, plus version facts.
 *
 * **These names are the route's, not invented ones.** The previous version of this
 * interface declared `python` / `log_dir` / `launcher_port`, none of which the route
 * sends (`python_version` / `logs_dir` / `listening_port`). Because every read goes
 * through `String(value ?? '')`, nothing threw — the Developer tab showed blank rows
 * and `PendingPage` rendered `(listening )`. `test_frontend_contracts.py::
 * test_the_system_paths_type_names_the_fields_the_route_returns` compares this list
 * against the route in both directions.
 */
export interface SystemPaths {
  data_dir: string;
  logs_dir: string;
  backend_log: string;
  instances_log_dir: string;
  config_file: string;
  model_defaults_dir: string;
  chats_db: string;
  history_db: string;
  knowledge_db: string;
  app_version: string;
  python_version: string;
  platform: string;
  frozen: boolean;
  /** Port the backend is actually listening on; null until the server is up. */
  listening_port: number | null;
  configured_port: number;
}

/**
 * `/api/system/layout-limits` — the authoritative width/scale bounds.
 *
 * These numbers must never be written into a component again. They were once
 * duplicated in four places that disagreed: the backend validator said
 * (200,420)/(260,420), the drag handle said 224–440, the Appearance tab's
 * `<input max>` said 420, and `tokens.css` held a third pair nobody read. A user
 * who dragged the sidebar to 430 got a 400 from `PUT /api/system/config`, the
 * save mutation had no `onError`, and the layout was silently lost on restart.
 *
 * The route serves the same constants `validate_config` enforces, so the two
 * cannot drift.
 */
export interface LayoutLimits {
  sidebar: {
    min: number;
    max: number;
    default: number;
    /**
     * Fraction of the window the column may occupy. Intersected with `min`/`max`:
     * a fixed pixel range alone makes the same width 43% of a 1024px window and
     * 17% of a 2560px one, so "the width I tuned" never looks the same twice.
     */
    min_ratio: number;
    max_ratio: number;
  };
  panel: { min: number; max: number; default: number };
  scale: { min: number; max: number; step: number; default: number };
}

/**
 * `/api/system/storage` — whether the data directory and each SQLite database can
 * actually be written.
 *
 * `databases` is a **map keyed by label**, not an array: the route builds
 * `{chats: {...}, history: {...}, knowledge: {...}}`. Declaring it as a list is
 * what crashed the Developer tab in 2.0.0 (`s.data.databases.map is not a
 * function`) — `apiGet<T>` does not validate at runtime, so the lie survived to
 * render time.
 */
export interface StorageReport {
  writable: boolean;
  data_dir: string;
  data_dir_writable: boolean | null;
  reasons: string[];
  databases: Record<
    string,
    {
      path: string;
      writable: boolean;
      /** Empty string when the probe succeeded. */
      reason: string;
    }
  >;
  /**
   * Size + free space, added so the System tab can answer "is my knowledge base
   * going to fill the system drive" without three more probes. Optional because
   * an older backend (or a route stub in a test) may not send it.
   */
  usage?: DataUsage;
}

/** Directory size and the free space on its volume. */
export interface DataUsage {
  data_dir_bytes: number;
  data_dir_files: number;
  /** True when the walk hit its entry/time budget; the size is a lower bound. */
  truncated: boolean;
  volume_free_bytes: number | null;
  volume_total_bytes: number | null;
  database_bytes: Record<string, number>;
}

// ---------------------------------------------------------------------------
// Usage statistics (aggregated from chats.db message stats)
// ---------------------------------------------------------------------------

export interface UsageTotals {
  requests: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  /** Average predicted tokens/second across messages that reported it. */
  avg_tokens_per_second: number | null;
}

export interface UsageDay {
  /** `YYYY-MM-DD` in local time. */
  date: string;
  requests: number;
  tokens: number;
}

export interface UsageModelRow {
  model: string;
  requests: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  avg_tokens_per_second: number | null;
}

export interface UsageSummary {
  range_days: number;
  totals: UsageTotals;
  daily: UsageDay[];
  /** Per-model rows, largest token total first. At most 20 are sent. */
  models: UsageModelRow[];
  /** How many models appeared in the window; may exceed `models.length`. */
  models_total: number;
  active_days: number;
  longest_streak: number;
  top_model: { model: string; tokens: number } | null;
  peak_day: { date: string; tokens: number } | null;
  /** False when the database has no message stats yet. */
  has_data: boolean;
}

// ---------------------------------------------------------------------------
// Chat
// ---------------------------------------------------------------------------

export type ChatRole = 'system' | 'user' | 'assistant' | 'tool';

export interface ChatAttachment {
  id?: number;
  name: string;
  size: number;
  /**
   * Raw text, or a `data:image/...;base64,` URL for images.
   *
   * There is no persisted `kind` column: the backend decides by content shape
   * (`_normalize_attachments`), because a client-declared `kind` can lie. The UI
   * must therefore derive the kind with `classifyAttachmentContent()` on load —
   * 1.0 relied on a client-only `kind` field that was dropped on reload, so a
   * reloaded image was re-sent as a text block containing its base64.
   */
  content: string;
  created_at?: string;
}

export interface ChatToolCall {
  id: string;
  type: 'function';
  function: {
    name: string;
    arguments: string;
  };
}

/**
 * Metadata for one cached full tool output (`core/agent_artifacts.py`).
 *
 * The cache body is fetched on demand through `agentApi.artifact(id)`, never
 * embedded in a transcript row. `truncated` means the retained cache file is a
 * partial prefix (quota/per-file cap), not that the model saw a different limit.
 */
export interface AgentArtifactMetadata {
  id: string;
  run_id: string;
  conversation_id: string;
  call_id: string;
  tool: string;
  sha256: string;
  bytes: number;
  lines: number;
  truncated: boolean;
  created_at: string;
}

export interface ChatMessageStats {
  prompt_tokens?: number;
  completion_tokens?: number;
  total_tokens?: number;
  prompt_n?: number;
  predicted_n?: number;
  /** Native llama-server prefill/decode speed from its final `timings` chunk. */
  prompt_per_second?: number;
  predicted_per_second?: number;
  prompt_ms?: number;
  predicted_ms?: number;
  cache_n?: number;
  /** Assistant reasoning duration persisted by the agent run. */
  reasoning_ms?: number;
  elapsed_ms?: number;
  timings?: Record<string, number>;
  tool_calls?: ChatToolCall[];
  /** Present when the full tool output was retained in the agent cache. */
  artifact?: AgentArtifactMetadata;
  sources?: Citation[];
  stopped?: boolean;
  [key: string]: unknown;
}

export interface ChatMessage {
  id: number | string;
  conversation_id: string;
  role: ChatRole;
  content: string;
  /** First-class column in `messages`; empty string when absent. */
  reasoning: string;
  /** Only `tool` messages carry this; it pairs the result with its call. */
  tool_call_id: string | null;
  stats: ChatMessageStats;
  /** Unix epoch seconds. */
  created_at: number;
  attachments: ChatAttachment[];
}

export interface Conversation {
  id: string;
  title: string;
  instance_id: string | null;
  model: string | null;
  model_key: string | null;
  params: Record<string, unknown>;
  /** Mirrored primary binding: always `knowledge_base_ids[0] ?? null`. */
  knowledge_base_id: string | null;
  /**
   * Authoritative multi-base binding. **Always an array** on the wire — the
   * backend falls back to `[knowledge_base_id]` for rows written by a build that
   * only knew the single column, so the UI never has to ask which era wrote it.
   */
  knowledge_base_ids: string[];
  pinned: boolean;
  /** Session-scoped directory the model may read through tools. */
  tool_root: string | null;
  /** Project this conversation belongs to, or null when ungrouped. */
  project_id: string | null;
  /**
   * Unix epoch **seconds** as a float, straight from SQLite — not an ISO string.
   * Formatting for display goes through `formatTime`, which accepts both.
   */
  created_at: number;
  updated_at: number;
  message_count: number | null;
}

export interface ConversationDetail extends Conversation {
  messages: ChatMessage[];
}

// ---------------------------------------------------------------------------
// Chat presets (LM Studio-style named system prompt + generation parameters)
// ---------------------------------------------------------------------------

/**
 * The complete generation-parameter set a preset (and the global defaults)
 * carries. Mirrors `backend/api/chat_presets.py`; `thinking` is the same
 * three-state switch the inspector uses, and `seed` is only present when the
 * preset stored one.
 */
export interface PresetParams {
  temperature: number;
  top_p: number;
  top_k: number;
  min_p: number;
  repeat_penalty: number;
  max_tokens: number;
  thinking: 'on' | 'off' | 'auto';
  seed?: number;
}

export interface Preset {
  id: string;
  name: string;
  description: string;
  /** The system prompt; lives at the preset's top level, never inside params. */
  system: string;
  params: PresetParams;
  created_at: number;
  updated_at: number;
}

/** Alias used by callers that prefer the domain-qualified spelling. */
export type ChatPreset = Preset;

export interface ChatPresetDefaults {
  system: string;
  params: PresetParams;
}

/**
 * The full state `GET /api/chat-presets` and every mutation return.
 *
 * `default_preset_id` names the preset new conversations inherit; `null` means
 * the global `defaults` (edited by "设为新对话默认") are used instead.
 */
export interface ChatPresetState {
  schema_version?: number;
  presets: Preset[];
  defaults: ChatPresetDefaults;
  default_preset_id: string | null;
}

export interface ChatSearchHit {
  conversation_id: string;
  title: string;
  match_type: 'title' | 'message' | 'attachment' | 'attachment_name' | string;
  snippet: string;
  attachment_name?: string | null;
  message_count: number | null;
}

export interface Citation {
  index: number;
  title: string;
  page?: number | null;
  heading?: string | null;
  snippet: string;
  /** Present when the chunk came from OCR rather than a text layer. */
  ocr?: boolean;
  document_id?: string;
  /**
   * Which bound knowledge base produced this passage.
   *
   * Only present when the backend sent it: citations persisted by a pre-multi-base
   * build have neither field, and the UI must render those exactly as before
   * rather than inventing an empty attribution.
   */
  base_id?: string;
  base_name?: string;
}

// ---------------------------------------------------------------------------
// Streaming
// ---------------------------------------------------------------------------

export interface ChatStreamChunk {
  content: string;
  reasoning: string;
  toolCalls: ChatToolCall[];
  finishReason: string | null;
  usage: Record<string, number> | null;
  timings: Record<string, number> | null;
  error: string | null;
}

// ---------------------------------------------------------------------------
// Models, runtimes, params
// ---------------------------------------------------------------------------

export interface ModelCapabilitiesSummary {
  probed?: boolean;
  error?: string;
  /** Native context length read from the GGUF header. */
  n_ctx_train?: number | null;
  context_length?: number | null;
  quant?: string | null;
  architecture?: string | null;
  has_vision_encoder?: boolean;
  is_mmproj?: boolean;
  is_draft?: boolean;
  companion_count?: number;
  /** Absent in the list view and present only on the detail endpoint. */
  [key: string]: unknown;
}

/**
 * One row from `GET /api/models/scan`.
 *
 * Field names come from `core/model_scanner.scan_models`, which emits
 * `filename` / `size_bytes` / `size_human` / `quant` / `modified` — not
 * `name` / `size`. `capabilities` and `manifest` are attached by the route only
 * when the caller asked for them.
 */
export interface ModelEntry {
  filename: string;
  path: string;
  size_bytes: number;
  size_human: string;
  quant: string | null;
  modified: string | null;
  capabilities?: ModelCapabilitiesSummary | null;
  manifest?: {
    found?: boolean;
    format?: string | null;
    model_key?: string | null;
    display_name?: string | null;
    [key: string]: unknown;
  } | null;
  companions?: Array<{ path: string; filename?: string; kind: string }>;
}

export interface ModelScanResult {
  directory: string;
  models: ModelEntry[];
  /** True when capability summaries were cut off at the backend's limit. */
  capabilities_truncated?: boolean;
  manifests_truncated?: boolean;
}

/**
 * A registered llama-server build.
 *
 * Field names follow `runtime_registry._build_profile` exactly: the executable
 * path is `executable_path` (not `path`), the backend family lives in
 * `backend.family`, and probe state is nested under `probe`.
 */
/**
 * Response of `GET`/`PUT /api/runtimes/preferences`.
 *
 * `defaults` maps capability keys (`gguf`, `embedding`, `rerank`, `llm`) to a
 * runtime profile id. PUT merges its `defaults` patch into the stored map;
 * `null` or `""` deletes a key.
 */
export interface RuntimePreferences {
  schema_version: number;
  defaults: Record<string, string>;
}

export interface RuntimeProfile {
  schema_version?: number;
  id: string;
  display_name: string;
  executable_path: string;
  manifest_path: string | null;
  engine: string;
  runtime_kind: string;
  version: string | null;
  build: number | null;
  build_text: string | null;
  backend: { family: string; [key: string]: unknown };
  /** Devices this build actually enumerates on this machine (`--list-devices`). */
  devices: Array<{ name: string; description?: string; selected?: boolean; [key: string]: unknown }>;
  domains: string[];
  supported_model_formats: string[];
  target_libraries: string[];
  manifest: Record<string, unknown> | null;
  warnings: string[];
  probe: {
    probed: boolean;
    complete: boolean;
    option_count: number;
    version: string | null;
    build: number | null;
    error: string | null;
    probed_at: number | null;
  };
  /**
   * `unprobed` means "registered, never asked". The settings form's sync registers
   * a path without spawning `--help`/`--list-devices` (that would make saving the
   * form cost two child processes), so a freshly synced profile starts here and the
   * Runtimes page offers a probe button. It is **not** a failure: `probe_failed`
   * means a probe ran and the binary did not answer.
   */
  status: 'ok' | 'probe_failed' | 'unprobed' | string;
  artifacts: Array<{ relative_path: string; size: number | null; mtime: number | null; executable: boolean }>;
  created_at: number;
  updated_at: number;
}

export type ParamType =
  | 'text'
  | 'password'
  | 'number'
  | 'boolean'
  | 'select'
  | 'multi'
  | 'file'
  | 'dir';

export interface ParamMeta {
  key: string;
  label: string;
  label_en?: string;
  cli: string | null;
  group: string;
  /**
   * Where this parameter belongs: `launch` (the editor shows it), `runtime`
   * (sampling, tuned per turn in the chat inspector), `service` (listen address,
   * owned by the API server page) or `conversation` (tool switches).
   *
   * Emitted by `get_schema_for_frontend` from `GROUP_SCOPE`. The editor filters on
   * this instead of hard-coding group keys, so adding a group cannot silently
   * lengthen the launch form.
   */
  scope: 'launch' | 'runtime' | 'service' | 'conversation' | string;
  type: ParamType | string;
  default?: unknown;
  min?: number | null;
  max?: number | null;
  step?: number | null;
  options?: string[] | null;
  option_labels?: Record<string, string> | null;
  option_labels_en?: Record<string, string> | null;
  placeholder?: string | null;
  /**
   * Full explanation. Shown only on request — the collapsed row shows `summary`.
   *
   * The backend has always sent this one prose blob per parameter, so the UI had
   * nothing shorter to display and printed all of it under every control (92
   * parameters → a wall of text). `summary` is the missing short line.
   */
  help?: string | null;
  help_en?: string | null;
  /** One-line description; falls back to the first sentence of `help`. */
  summary?: string | null;
  summary_en?: string | null;
  required?: boolean;
  /**
   * Conditional visibility. The backend models these and applies them when building
   * the command line, but the UI rendered every dependent parameter regardless.
   */
  depends_on?: Record<string, unknown> | null;
  depends_on_any?: Record<string, unknown[]> | null;
  depends_on_nonempty?: string | null;
  multiple?: boolean;
  cli_reverse?: string | null;
  cli_no_value?: boolean;
  unit?: string | null;
  order?: number;
  /** `true` / `false` from the selected build; `null` = not probed (never disable). */
  supported?: boolean | null;
  upstream_options?: string[] | null;
  append_raw?: boolean;
}

export interface ParamSchema {
  groups: Array<{
    key: string;
    label: string;
    label_en?: string;
    /** Whether this section starts expanded. Honoured by the 2.0.1 layout. */
    default_open?: boolean;
    order?: number;
  }>;
  params: ParamMeta[];
  probed?: boolean;
  probe_complete?: boolean;
}

export interface BuildCommandResult {
  argv: string[];
  command: string;
  /** Params the user set that this build does not accept. Must be shown. */
  suppressed: string[];
  /**
   * Params this build cannot honour, which the launcher replaced with its default
   * instead of dropping them (today: `ctx_size` = 0 on a build without `--fit`).
   * Must be shown — the command line differs from what the user typed.
   */
  adjusted: string[];
  /**
   * Effective-command differences from the launcher's VRAM-aware fit (context
   * lowered so an explicit all-GPU-layer request fits, or the auto-layer
   * fallback). The stored params are never rewritten; these must be shown.
   */
  warnings?: string[];
  /** Structured details of the same fit; absent when nothing was adapted. */
  ctx_fit?: {
    requested_ctx: number;
    effective_ctx: number;
    adjusted: boolean;
    fallback_auto_layers: boolean;
    fit_ctx: number;
    fit_target_mib: number;
    safety_mib: number;
    free_mib: number;
    budget_mib: number;
    estimated_gib: number;
  } | null;
}

/**
 * llama.cpp's own answer to "what would `--fit` choose for this model, here and
 * now" (`POST /api/params/fit-preview`). The VRAM band above the editor is
 * arithmetic on the file; these numbers come from the engine's fitter and
 * include the memory free at this moment.
 */
export interface FitPreview {
  model: string;
  n_ctx: number;
  n_gpu_layers: number;
  /** Set only when the fit had to split the model across devices (`-ts`). */
  tensor_split: number[] | null;
  /** Set only when some tensors had to stay on the host (`-ot "pattern=CPU,…"`). */
  tensor_overrides: string | null;
  /**
   * False when the fit needed `tensor_split` or `tensor_overrides`: the editor
   * has no control for either, so `-c` / `-ngl` alone would not launch.
   */
  expressible_in_editor: boolean;
  /** One row per device the fitter saw, then a `Host` row. All values are MiB. */
  devices: Array<{ name: string; model_mib: number; context_mib: number; compute_mib: number }>;
  gpu_visible: boolean;
  build_has_gpu_backend: boolean;
  /**
   * The build ships a GPU backend but the fitter saw only the host, so the
   * numbers describe a CPU-only launch and not this machine. Must be shown
   * instead of the numbers.
   */
  devices_missing: boolean;
}

export interface DiagnoseResult {
  blocking: DiagnosisEntry[];
  warnings: DiagnosisEntry[];
  guardrail?: 'off' | 'warn' | 'strict';
}

// ---------------------------------------------------------------------------
// History / backups
// ---------------------------------------------------------------------------

/**
 * A row from `launch_history`. `/api/history` returns a bare array (not an
 * envelope) and the row set is fixed by `history_store.list_history`: it selects
 * `id, instance_id, preset_id, preset_name, model_path, port, started_at,
 * stopped_at, duration_seconds, status, exit_code, error_message, runtime_id,
 * runtime_label, model_key, variant_key`.
 */
export interface HistoryRecord {
  id: number;
  instance_id: string | null;
  preset_id: string | null;
  preset_name: string | null;
  model_path: string | null;
  port: number | null;
  status: string;
  started_at: string | null;
  stopped_at: string | null;
  duration_seconds: number | null;
  exit_code: number | null;
  error_message: string | null;
  runtime_id: string | null;
  runtime_label: string | null;
  model_key: string | null;
  variant_key: string | null;
  /** Present only on the detail endpoint. */
  command_text?: string | null;
  params?: Record<string, unknown> | null;
}

// ---------------------------------------------------------------------------
// Knowledge
//
// Column names follow `knowledge_bases` / `documents` in
// `backend/core/knowledge_store.py` verbatim. Two differences from a naive guess:
// the chunk size column is `chunk_chars` (not `chunk_size`), and documents carry
// `display_name` + `size_bytes` + `chunk_count` rather than `name`/`size`/`chunks`.
// ---------------------------------------------------------------------------

export type KnowledgeStatus = 'idle' | 'indexing' | 'ready' | 'error' | 'cancelled' | string;

export interface KnowledgeDocument {
  id: string;
  base_id: string;
  path: string;
  display_name: string;
  kind: string;
  size_bytes: number;
  mtime: number;
  sha256: string;
  status: string;
  error: string;
  chunk_count: number;
  indexed_at: number | null;
  created_at: number;
  updated_at: number;
}

export interface KnowledgeBase {
  id: string;
  name: string;
  description: string;
  embedding_model: string;
  embedding_dim: number;
  ocr_model: string;
  ocr_mmproj: string;
  ocr_prompt: string;
  chunk_chars: number;
  chunk_overlap: number;
  top_k: number;
  min_score: number;
  rerank_enabled: boolean;
  rerank_model: string;
  status: KnowledgeStatus;
  /** 0–100. */
  progress: number;
  error: string;
  created_at: number;
  updated_at: number;
  document_count: number;
  chunk_count: number;
  /** Whether the SQLite build provided FTS5 for this base. */
  _fts?: boolean;
}

export interface KnowledgeDetail {
  base: KnowledgeBase;
  documents: KnowledgeDocument[];
  /** Unlabelled chunks that start a line with an article marker (legacy index). */
  legacy_article_chunks: number;
}

export interface KnowledgeChunk {
  id: number;
  chunk_index?: number;
  text: string;
  page?: number | null;
  heading?: string | null;
  ocr?: boolean;
}

export interface KnowledgeSearchHit {
  chunk_id?: number;
  document_id?: string;
  document_name?: string;
  text: string;
  score: number;
  page?: number | null;
  heading?: string | null;
  ocr?: boolean;
  /** Present when reranking reordered the fused result. */
  rerank_score?: number | null;
}

export interface KnowledgeServicesStatus {
  services: Array<{
    instance_id?: string;
    kind: 'embedding' | 'rerank' | 'ocr' | string;
    name?: string;
    status?: string;
    port?: number | null;
    model?: string | null;
  }>;
  count?: number;
}

// ---------------------------------------------------------------------------
// Local API server (OpenAI-compatible gateway)
// ---------------------------------------------------------------------------

export interface ApiServerStatus {
  enabled: boolean;
  running: boolean;
  error: string | null;
  port: number;
  base_url: string;
  cors_origins: string[];
  key_configured: boolean;
  log_requests: boolean;
  logs_capacity: number;
  models: Array<{ id: string; name: string; instance_id: string; port: number }>;
}

export interface ApiServerLogEntry {
  at: string;
  method: string;
  path: string;
  status: number;
  model: string | null;
  stream: boolean;
  ms: number;
  error: string | null;
}

/**
 * Everything a client needs to call the local gateway, generated server-side.
 *
 * **A flat object, not a list of `{label, language, code}` records.** The route
 * returns one dictionary because the three snippets share context a list would
 * have to repeat (base URL, which env var holds the key, whether a key is set at
 * all, and the note explaining that). The UI typed it as `{recipes: [...]}`, so
 * `recipes.data?.recipes` was `undefined` and the whole block never rendered.
 *
 * Snippets are generated on the server on purpose: the port and key state live
 * there, and a client-side template drifts from the real configuration. None of
 * them contains a key literal — they read `key_env_var` from the environment.
 */
export interface ApiServerRecipes {
  base_url: string;
  enabled: boolean;
  running: boolean;
  key_configured: boolean;
  /** Name of the environment variable the snippets read the key from. */
  key_env_var: string;
  chat_completions: string;
  models: string;
  curl: string;
  python: string;
  powershell: string;
  /** Other gateway endpoints: Responses and Messages convert to chat; embeddings forwards. */
  responses_url: string;
  messages_url: string;
  embeddings_url: string;
  responses_python: string;
  messages_python: string;
  /** Human-readable statement about the key (set vs. not set). */
  note: string;
}

/**
 * `GET /api/models/vram-estimate` — `core/vram_estimate.py::estimate_for_model`.
 *
 * Every number is **gibibytes**, and the total is split into the GPU-resident and
 * CPU-resident halves. The panel used to read `estimated_bytes`, which no route
 * has ever sent, so it rendered `—` for every model while the estimate itself was
 * correct and tested.
 *
 * `probed: false` means the file was not a parsable GGUF; `error` carries why.
 */
export interface VramEstimate {
  probed: boolean;
  error: string | null;
  model?: string;
  /** Weights that fit on the GPU after `n_gpu_layers` is applied. */
  weights_gib?: number;
  kv_cache_gib?: number;
  compute_gib?: number;
  /** GPU total = weights + kv + compute for the offloaded layers. */
  gpu_gib?: number;
  /** The remainder that stays in system RAM. */
  cpu_gib?: number;
  /** The whole thing, GPU + CPU parts. */
  total_gib?: number;
  gpu_ratio?: number;
  slots?: number;
  kv_heads?: number | null;
  head_dim?: number | null;
  kv_layers?: number;
  /** `declared` vs a conservative upper bound — the UI says which it is. */
  kv_layers_source?: string;
  kv_source?: string;
  /** True when the KV figure is an upper bound rather than the model's declaration. */
  partial?: boolean;
  /*
    MoE accounting (2026-11-29). A sparse model's file size is not its working set:
    Ling-3.0-tiny is 4.49 GiB on disk but routes each token through 8 of 128
    experts, so only ~11% of the weights participate. Without these fields the
    panel cannot explain why the estimate is not "file size + KV".
  */
  is_moe?: boolean;
  /** Share of the file's weights touched per forward pass (1.0 for dense). */
  active_weight_fraction?: number;
  active_weights_gib?: number;
  expert_count?: number | null;
  expert_used_count?: number | null;
  expert_shared_count?: number | null;
  dense_blocks?: number | null;
  moe_blocks?: number | null;
  /** `head` for ordinary attention, `mla-latent` when KV is one compressed vector. */
  kv_kind?: string;
  model_bytes?: number;
  mmproj_bytes?: number;
  ctx_size?: number;
  cache_type_k?: string;
  cache_type_v?: string;
  /**
   * The model's native context ceiling from its GGUF header.
   *
   * `null`/absent means the probe could not read it — treat as "unknown", never as
   * zero. The parameter page uses this to warn (and to bound the field) when
   * `ctx_size` exceeds what the model was trained for.
   */
  context_length?: number | null;
}

/**
 * One entry of `GET /api/instances/{id}/diagnosis`.
 *
 * `code` is a **closed vocabulary** that `core/diagnostics.py` owns; the UI maps it
 * to `diag.<code>.title` / `diag.<code>.fix`, so a code with no translation must
 * render as the code itself rather than as a raw i18n key.
 */
export interface DiagnosisCheck {
  code: string;
  severity: 'error' | 'warning' | 'info' | string;
  /** The evidence: which log line matched, which exit code, which path. */
  detail: string;
}

export interface DiagnosisReport {
  instance_id: string;
  status: string;
  diagnosis: DiagnosisCheck[];
}

// ---------------------------------------------------------------------------
// Parameter recipes / per-model defaults
// ---------------------------------------------------------------------------

/**
 * One use-case recipe from `core/param_recipes.py`.
 *
 * A recipe carries **intent only**: it flips flags like `embeddings` / `rerank` /
 * `agent` and never writes tuning numbers, context sizes or model paths. That is
 * deliberate — those drift with every llama.cpp build. `unsupported` lists the
 * keys *this* build rejects; the UI greys them out instead of pretending the
 * switch took effect. `null` (probe unavailable) means "disable nothing".
 */
export interface ParamRecipe {
  id: string;
  label: string;
  label_en: string;
  hint: string;
  hint_en: string;
  /** Intents to write into the form; keys are `ParamMeta.key` values. */
  values: Record<string, unknown>;
  unsupported: string[];
}

/**
 * `GET /api/models/defaults` — global < manifest < user, resolved, plus where
 * each value came from. Advisory: the editor applies these only when asked.
 */
export interface ModelDefaults {
  model: string;
  model_key: string | null;
  /** Runtime profile remembered for this model (fork builds for special quants). */
  runtime_id?: string | null;
  params: Record<string, unknown>;
  /** Per-key provenance: `global` | `manifest` | `user`. */
  sources: Record<string, string>;
  unknown_fields: string[];
  warnings: string[];
}


/**
 * `GET/PUT /api/system/config` — the whole persisted settings file.
 *
 * **Every field name here is a key of `backend/config.DEFAULT_CONFIG`, spelled
 * identically.** `update_config()` rejects unknown keys with
 * `400 unsupported config key(s): …`, so a typo does not degrade — it makes the
 * whole settings form unsaveable. That is exactly what shipped in 2.0.0: the
 * model directory was sent as `model_directory` while the backend key is
 * `default_model_dir`, so "save" always failed with 不支持配置项 and the field
 * also rendered empty (the GET never returns the invented name).
 *
 * There is deliberately **no index signature**: it would let a typo typecheck.
 * `test_frontend_contracts.py` reconciles this interface against
 * `DEFAULT_CONFIG` in both directions, so adding a backend key without adding a
 * field (or vice versa) is a red test rather than a silent mismatch.
 */
export interface AppConfig {
  llama_server_path: string;
  default_model_dir: string;
  launcher_host: string;
  launcher_port: number;
  instance_port_start: number;
  instance_port_end: number;
  /** Max chat models kept loaded at once; `0` disables on-demand loading. */
  resident_max: number;
  /** Seconds an unused on-demand model stays loaded; `0` = never unload. */
  resident_idle_seconds: number;
  /** Free VRAM (GiB) the residency manager leaves before agreeing to load. */
  resident_vram_headroom_gib: number;
  startup_timeout: number;
  health_check_interval_ms: number;
  log_buffer_lines: number;
  /** Days to keep instance logs under `logs/instances`; `0` keeps them forever. */
  log_retention_days: number;
  monitor_interval_seconds: number;
  monitor_history_seconds: number;
  history_max_records: number;
  persist_instance_logs: boolean;
  launch_guardrail: 'off' | 'warn' | 'strict';
  theme: string;
  /** Token-driven spacing scale: `compact` tightens spacing, not type size. */
  ui_density: 'comfortable' | 'compact';
  /** Shiki theme for fenced code; `auto` follows the resolved app theme. */
  code_theme: 'auto' | 'light' | 'dark';
  code_line_numbers: boolean;
  code_wrap: boolean;
  code_ligatures: boolean;
  close_to_tray: boolean;
  chat_reasoning: 'auto' | 'expand' | 'collapse';
  /** Which key combo sends: Enter, or Ctrl+Enter (Enter inserts a newline). */
  chat_send_key: 'enter' | 'ctrl-enter';
  /**
   * Global shortcut bindings, in the backend's canonical notation
   * (`core.shortcuts`): `mod` is Ctrl on Windows/Linux and Cmd on macOS, the
   * remaining tokens are `alt`, `shift` and one key name. The settings page
   * renders the catalogue delivered by `GET /api/system/config`, so these keys
   * are typed here but the action/key/default mapping lives only in the backend.
   */
  shortcut_command_palette: string;
  shortcut_toggle_sidebar: string;
  shortcut_model_picker: string;
  shortcut_launch_params: string;
  /** Whether the per-message stats row is shown at all. */
  chat_show_stats: 'always' | 'never';
  chat_show_timestamps: boolean;
  // --- Chat preferences, new in 2.1.1. Every one is a closed set or a boolean,
  // matching `validate_config`; a free string would let the UI render a control
  // the backend then rejects with 400.
  /** What the send key does while a reply is streaming. */
  chat_queue_mode: 'queue' | 'steer';
  /** `manual` stops pulling the view down while the user is reading upwards. */
  chat_auto_scroll: 'auto' | 'manual';
  /** `live` updates the stats row during streaming; `done` only at the end. */
  chat_stats_mode: 'done' | 'live';
  /** Show which model produced an assistant reply. */
  chat_show_model_name: boolean;
  /** Show the completion time under a reply (distinct from the sent-at stamp). */
  chat_show_reply_time: boolean;
  /** Default open state for tool-call and reasoning blocks. */
  chat_tool_display: 'collapse' | 'expand' | 'streaming';
  /** Paste above this many characters becomes a `.txt` attachment; `0` disables. */
  chat_paste_threshold: number;
  /** One draft shared across conversations instead of one per conversation. */
  chat_share_draft: boolean;
  /** Conversation column width. */
  chat_width: 'narrow' | 'default' | 'wide' | 'full';
  /** Where the composer sits in the transcript. */
  chat_composer_position: 'bottom' | 'top';
  /**
   * Global system prompt prepended by the **backend** to every turn.
   *
   * The page never sends it: the conversation's own prompt travels as
   * `messages[0]`, and the backend prepends this one before it. Keeping the
   * global prompt out of the page is what makes a single truth possible.
   */
  global_system_prompt: string;
  /** Max messages sent per turn (including system and the last user turn); 0 = unlimited. */
  context_max_messages: number;
  /** Share of the token budget truncation may free (0 = use the whole budget). */
  context_truncate_percent: number;
  /** Local model name used to summarise older turns; empty disables compression. */
  context_compress_model: string;
  /** History occupancy (% of the budget) at which compression starts, 1–100. */
  context_compress_threshold: number;
  /** Max wait for the first streamed token, ms; 0 disables the bound. */
  first_token_timeout_ms: number;
  /** Max characters of one tool result handed to the model; 0 = unlimited. */
  tool_output_max_chars: number;
  /**
   * Optional model downloader. **Off by default** — see `docs/OFFLINE.md`.
   *
   * Enabled, a directory and a per-request source URL are all required: there is no
   * built-in catalogue, so "where these bytes came from" always has an answer the
   * user typed.
   */
  model_download_enabled: boolean;
  /** Download target directory; empty means `default_model_dir`. */
  model_download_dir: string;
  /** Per-download byte ceiling, 1 MiB .. 32 GiB. */
  model_download_max_bytes: number;
  /**
   * The first-run guide was dismissed.
   *
   * Stored in `config.json`, not `localStorage`: the guide is about the machine's
   * setup, so it should not reappear because the WebView's storage profile changed.
   */
  onboarding_dismissed: boolean;
  /**
   * Computer use — screen capture plus input injection. **Off by default**; when
   * off every related route is a 403 and the panel does not render.
   *
   * Enabling is necessary but not sufficient: the foreground process must be on
   * `computer_use_allowed_apps`, and the built-in never-touch list (shells,
   * credential managers, the logon UI) wins over the allow-list.
   */
  computer_use_enabled: boolean;
  /** Process-name fragments the model may drive, e.g. `notepad.exe`. */
  computer_use_allowed_apps: string[];
  /** Extra never-touch entries, merged with the built-in list. */
  computer_use_blocked_apps: string[];
  /** Monitor index for capture, 0..15. */
  computer_use_monitor: number;
  /**
   * Agent tool consent level. Closed set; see `core/tool_permissions.py`.
   *
   * `request` asks for every write and command; `delegate` asks only about risky
   * calls; `auto` never asks but keeps the authorized-folder boundary; `full` also
   * lifts that boundary. The last two are not interchangeable — treating them as
   * one is how someone picks "full" expecting "stop asking about my folder".
   */
  agent_tool_permission: 'request' | 'delegate' | 'auto' | 'full';
  /** Closed set; each preset is a hand-checked (fill, text) pair per theme. */
  accent_preset: 'blue' | 'violet' | 'teal' | 'amber' | 'rose' | 'green';
  /**
   * One family choice per reading role (2026-11-29), each from the closed set in
   * `backend/config.FONT_FAMILIES`; `custom` points at `font_custom_family`.
   *
   * Three roles rather than one: labels, prose and code have different needs, and
   * a single value improved one while degrading the other two.
   */
  font_ui: 'inter' | 'system' | 'segoe' | 'source-han' | 'yahei' | 'serif' | 'mono' | 'jetbrains' | 'custom';
  font_chat: 'inter' | 'system' | 'segoe' | 'source-han' | 'yahei' | 'serif' | 'mono' | 'jetbrains' | 'custom';
  font_code: 'inter' | 'system' | 'segoe' | 'source-han' | 'yahei' | 'serif' | 'mono' | 'jetbrains' | 'custom';
  /** px, `backend/config.FONT_SIZE_RANGE`; typographic, not scaled by ui_scale. */
  font_size_ui: number;
  font_size_chat: number;
  font_size_code: number;
  /** Family name of an imported font; empty = none imported. */
  font_custom_family: string;
  /** `data:font/(woff2|ttf|otf);base64,…`, ≤2 MiB decoded. */
  font_custom_data: string;
  /** Strengthen the text ramp and borders without changing hues. */
  high_contrast: boolean;
  /** Global UI scale; drives the root font size. 1.0 = 100%. */
  ui_scale: number;
  /** Sidebar nav item ids in the user's order. Empty = default order. */
  nav_order: string[];
  chat_assistant_name: string;
  chat_user_name: string;
  chat_assistant_avatar: string;
  chat_user_avatar: string;
  chat_sidebar_width: number;
  chat_panel_width: number;
  chat_background_image: string;
  /**
   * Wallpaper controls (2026-11-29). `wallpaper_visibility` is the *image alpha*
   * (0–100), not a veil: the old `chat_background_opacity` meant "how much theme
   * colour covers it" in one renderer and "how much scrim" in the other, so one
   * stored value produced two looks.
   */
  wallpaper_visibility: number;
  wallpaper_conversation_visibility: number;
  wallpaper_fade: boolean;
  wallpaper_fit: string;
  wallpaper_position: string;
  wallpaper_scope: string;
  chat_background_blur: number;
  api_server_enabled: boolean;
  api_server_port: number;
  api_server_cors_origins: string;
  api_server_key: string;
  api_server_log_requests: boolean;
  /**
   * Reveals the developer sections under Settings → Developer tools (Prometheus
   * target, live slots, LoRA scales, raw request bodies) and opens the matching
   * `/api/developer/*` routes. Off by default: those answers expose internal state.
   */
  developer_mode: boolean;
  /** Escape hatch for llama.cpp's own unsandboxed `--tools`/`--agent`; off by default. */
  native_llama_tools_enabled: boolean;
  web_search_enabled: boolean;
  /** Run read-only web_search/web_fetch without per-call approval (default on). */
  web_tools_auto_approve: boolean;
  /** Provider id from the backend's closed set (`WEB_SEARCH_PROVIDERS`). */
  web_search_provider: 'bing' | 'wikipedia' | 'duckduckgo' | 'searxng' | 'tavily' | 'custom';
  /** API key for providers that need one (Tavily). Empty = not configured. */
  web_search_api_key: string;
  web_search_endpoint: string;
  web_search_max_results: number;
  web_search_timeout_seconds: number;
  /**
   * MCP (Model Context Protocol) master switch. **Off by default**.
   *
   * Off, no MCP server is ever spawned or contacted and the catalog answers
   * `mcp_servers: []`; on, the servers the user registered in
   * `mcp_servers.json` are launched/probed per their own records. The global
   * flag is necessary but not sufficient — each server record carries its own
   * `enabled`, and every tool a server exposes is still named, approved and
   * sandboxed like the built-in ones.
   */
  mcp_enabled: boolean;
  /**
   * Global knowledge-base model defaults (2026-12-05). A knowledge base's own
   * `embedding_model` / `rerank_model` always wins; these are only the fallback
   * used when that base leaves them empty. Empty means "no default".
   */
  embedding_model: string;
  rerank_model: string;
  // The `pi_*` keys were removed on 2026-12-08 together with the integration.
  // Keeping them here would have been the §2.46 failure mode: `apiGet<T>` does no
  // runtime validation, so a type naming fields the backend no longer returns reads
  // as `undefined` at the call site with no error anywhere.
}

/**
 * `GET /api/system/config` 的响应：`AppConfig` 加两个**派生**字段。
 *
 * 它们不是配置键，所以不能进 `AppConfig`——那个接口被
 * `test_the_app_config_type_matches_the_backend_config_keys` 双向钉住（多一个字段
 * 就是 PUT 400）。联网搜索是否可用由后端 `core/web_fetch.gate_reason()` 判定，
 * 这里只负责把它下发；`PUT` 会在写入前剔除它们。
 */
export interface SystemConfigResponse extends AppConfig {
  web_search_available: boolean;
  web_search_unavailable_reason: string | null;
  /**
   * Whether a web-search API key is stored. The key itself is **never** returned:
   * `GET`/`PUT /api/system/config` blank `web_search_api_key` exactly like
   * `api_server_key` (AGENTS §2.40), and an empty value in a PUT means "keep".
   * Clearing therefore has its own route, `DELETE /api/system/web-search/key`.
   */
  web_search_key_configured: boolean;
  /**
   * The remappable global shortcuts (`core.shortcuts.describe`). One row per
   * action in display order; the settings tab and the window handlers both read
   * this list, so the UI never keeps a second binding/default table.
   */
  shortcuts: ShortcutBindingInfo[];
}

/** One row of the shortcut catalogue delivered with the system config. */
export interface ShortcutBindingInfo {
  /** Action id the handlers match on (`command_palette`, `toggle_sidebar`, …). */
  action: string;
  /** The `AppConfig` key that stores this binding. */
  config_key: keyof AppConfig;
  /** Factory binding; the row's Reset action writes it back. */
  default: string;
  /** The stored, canonical binding the handlers currently match. */
  value: string;
}

/**
 * One backup directory, as `core/user_backup.py` reports it.
 *
 * The field names are the backend's (`bytes`, `valid`, `include_logs`), not a
 * prettier invented set. They used to be `size` / `verified` / `includes_logs`,
 * none of which the route ever sends: the list rendered a literal `-` for every
 * backup's size and the "verified" badge could never appear. `created_at` is a
 * **float mtime in epoch seconds**, which `toDate()` already handles.
 */
/**
 * One backup directory, as `core/user_backup.py` reports it.
 *
 * The field names are the backend's (`bytes`, `valid`, `include_logs`), not a
 * prettier invented set. They used to be `size` / `verified` / `includes_logs`,
 * none of which the route ever sends: the list rendered a literal `-` for every
 * backup's size and the "verified" badge could never appear. `created_at` is a
 * **float mtime in epoch seconds**, which `toDate()` already handles.
 */
export interface BackupEntry {
  name: string;
  path?: string;
  /** File count inside the archive. */
  files?: number;
  bytes: number;
  created_at: number;
  /** `true` when the manifest re-verified; absent on a freshly created row. */
  valid?: boolean;
  include_logs?: boolean;
}

/** A staged restore waiting for the next startup (`GET /api/backups` → `pending`). */
export interface PendingRestore {
  name: string;
  requested_at: number;
  files: number;
}

/** Outcome of the last applied restore, including a failed attempt. */
export interface RestoreResult {
  status: 'restored' | 'failed' | string;
  name: string;
  error?: string;
  rolled_back?: boolean;
  backup_path?: string;
  pre_restore?: string | null;
  pre_restore_path?: string | null;
  rollback_error?: string;
  /** Kept only when the rollback itself failed (original pre-restore bytes). */
  rollback_snapshot?: string;
  failed_marker?: string;
}

/** `GET /api/backups`: list + staged restore + the last restore outcome. */
export interface BackupsResponse {
  backups: BackupEntry[];
  pending: PendingRestore | null;
  last_restore: RestoreResult | null;
}


// ---------------------------------------------------------------------------
// Tools: built-in catalogue, MCP servers, tool packs (`GET /api/tools/catalog`)
// ---------------------------------------------------------------------------

/** Risk class of one tool; the same vocabulary `TOOL_RISK` in `chatTools.ts` uses. */
export type ToolRisk = 'normal' | 'write' | 'command' | 'high';

/**
 * When a call needs a human answer.
 *
 * `never` runs without approval (read-only tools), `every_call` shows the
 * approval card each time (writes, commands, anything that leaves the machine),
 * and `per_dial` follows the agent tool-permission dial (`agent_tool_permission`):
 * `request` asks every time, `delegate` only for high-risk previews, `auto`/`full`
 * do not ask.
 */
export type ToolApproval = 'never' | 'every_call' | 'per_dial';

/** One built-in tool as the catalog reports it. Built from the backend, never hardcoded in the UI. */
export interface ToolsCatalogBuiltin {
  name: string;
  summary: string;
  risk: ToolRisk;
  approval: ToolApproval;
  category: string;
  available: boolean;
  /** Why the tool is unavailable right now; `null` when it is available. */
  unavailable_reason: string | null;
}

/** One tool an MCP server exposes. `disabled` mirrors the server's `disabled_tools` list. */
export interface McpToolInfo {
  name: string;
  description: string;
  disabled: boolean;
}

/** Outcome of a connectivity/tool-list check against one MCP server. */
export interface McpProbeOutcome {
  status: string;
  tool_count: number;
  error: string | null;
}

/**
 * The probe outcome as **stored** on the server record (`last_probe`): the same
 * fields plus the ISO timestamp `record_probe` writes. The probe route's own
 * reply carries the outcome **without** `at` — it has not been stored yet.
 */
export interface McpProbeRecord extends McpProbeOutcome {
  /** ISO timestamp of the probe. */
  at: string;
}

/** One MCP server row embedded in the catalog (display shape, secrets stripped). */
export interface McpServerCatalogEntry {
  id: string;
  name: string;
  type: 'stdio' | 'sse' | 'streamableHttp';
  /** What the server is reached through: the resolved command line or the URL. */
  endpoint: string;
  enabled: boolean;
  status: 'ok' | 'error' | 'unprobed';
  tool_count: number;
  last_probe: McpProbeRecord | null;
  /** Environment variable **names** only — values are never sent to the catalog. */
  env_keys: string[];
  tools: McpToolInfo[];
  /**
   * How the server would actually be launched, resolved without spawning it.
   *
   * Present for stdio servers (absolute program, argv, cwd, env names) and for
   * URL transports (`url`). `error` carries the readable reason when the launch
   * could not be resolved; `resolved_command` is null in that case.
   */
  launch?: {
    type: string;
    command: string;
    args: string[];
    cwd: string;
    env_keys: string[];
    resolved_command: string | null;
    error: string | null;
    url?: string;
  };
}

/** One tool pack found in the tool directory. */
export interface ToolPackInfo {
  id: string;
  name: string;
  description: string;
  enabled: boolean;
  /** Why the pack failed to load; `null` when it loaded. */
  error: string | null;
  /** The pack's launch command, for display. */
  command_display: string;
}

/**
 * `GET /api/tools/catalog` — everything the Tools page renders, in one reply.
 *
 * Both `mcp_servers[].endpoint` and `tool_dir.packs[].command_display` are
 * backend-computed display strings: the UI must not reassemble a command line
 * from fragments, because the backend is the one that knows how it will invoke it.
 */
export interface ToolsCatalog {
  builtins: ToolsCatalogBuiltin[];
  mcp_enabled: boolean;
  mcp_servers: McpServerCatalogEntry[];
  tool_dir: { path: string; packs: ToolPackInfo[] };
  /** The tool-directory path, again at the top level for the "open directory" affordance. */
  dir_path: string;
}

/**
 * The full MCP server record, as create/update return it.
 *
 * Every non-empty `env` value arrives **masked** (`"••••••"`, content-level — the
 * whole dict is rebuilt, `core/mcp_registry.to_public`). The mask is a display
 * value only: `PUT /api/tools/mcp-servers/{id}` **merges** the body onto the
 * stored record and does not unwrap the mask, so echoing it back would store the
 * literal dots as the secret. The Tools page edit dialog therefore omits `env`
 * (and any other untouched field) from the PUT body — omission is what preserves
 * the stored values.
 */
export interface McpServerPublic {
  id: string;
  name: string;
  type: 'stdio' | 'sse' | 'streamableHttp';
  command: string;
  args: string[];
  env: Record<string, string>;
  url: string;
  timeout_seconds: number;
  enabled: boolean;
  disabled_tools: string[];
  disabled_auto_approve_tools: string[];
  created_at: string;
  last_probe: McpProbeRecord | null;
}

/** Body for `POST /api/tools/mcp-servers`; PUT accepts the same fields as a patch. */
export interface McpServerInput {
  name: string;
  type: 'stdio' | 'sse' | 'streamableHttp';
  /** stdio only: the executable to spawn. */
  command?: string;
  args?: string[];
  env?: Record<string, string>;
  /** `sse` / `streamableHttp` only. Loopback by default; remote needs the backend opt-in. */
  url?: string;
  timeout_seconds?: number;
  enabled?: boolean;
  /** Tool names this server exposes that must never be offered. */
  disabled_tools?: string[];
  /** Tool names excluded from MCP auto-approval — they always ask. */
  disabled_auto_approve_tools?: string[];
}

// ---------------------------------------------------------------------------
// Messages pushed over WebSocket
// ---------------------------------------------------------------------------

export interface InstancesMessage {
  type: 'instances';
  instances: Instance[];
}

export interface PingMessage {
  type: 'ping';
  timestamp: number;
}

/**
 * One log row. **The fields are flat on the frame**, not nested under `line`.
 *
 * The backend sends `{type:'logs', timestamp, source, line}` and always has for
 * the payload — what it did *not* send was `type`, so a consumer gating on
 * `type === 'logs'` dropped every row. Both halves are now pinned:
 * `backend/api/instances.py::log_frame` is the only producer, and
 * `test_every_instance_log_frame_carries_its_type` asserts all three frame types.
 *
 * `line` is the text of a single row, which is why this interface does not nest
 * a `LogLine` under a `line` key: that shape existed in this file only, never on
 * the wire, and it made the mismatch above impossible to see.
 */
export interface LogsMessage {
  type: 'logs';
  timestamp: string;
  source: LogLine['source'];
  line: string;
}

export interface LogsDroppedMessage {
  type: 'logs_dropped';
  /** Rows the server dropped since the previous notice. Field is `count`, not `dropped`. */
  count: number;
}

export type InstanceSocketMessage =
  | InstancesMessage
  | PingMessage
  | LogsMessage
  | LogsDroppedMessage;

// ---------------------------------------------------------------------------
// Housekeeping (`POST /api/system/logs/cleanup`, `POST /api/system/cache/clear`)
// ---------------------------------------------------------------------------

/**
 * Result of an instance-log retention pass.
 *
 * `matched_*` is what the threshold selected; `removed_*` is what was actually
 * deleted. They are reported separately so the UI can show "would remove" and
 * "removed" in one round trip (the same shape serves the `dry_run` preview).
 */
export interface LogCleanupResult {
  logs_dir: string;
  instances_dir: string;
  retention_days: number;
  dry_run: boolean;
  /** `true` when retention is `0` — nothing was considered. */
  retention_disabled: boolean;
  /** `true` when `logs/instances` does not exist (nothing to do, not an error). */
  directory_missing: boolean;
  matched_files: number;
  matched_bytes: number;
  removed_files: number;
  removed_bytes: number;
  /** File names (not full paths) that matched the threshold. */
  files: string[];
}

export interface CacheClearEntry {
  name: string;
  scope: 'memory' | 'disk';
  files?: number;
  bytes?: number;
}

export interface CacheClearResult {
  cleared: CacheClearEntry[];
  freed_bytes: number;
  freed_files: number;
}

/**
 * Versioned, all-conversations export bundle.
 *
 * Conversations are the same objects `GET /api/chats/{id}` returns, so the
 * single-conversation import endpoint stays able to read any entry of a bundle.
 */
export interface ChatExportBundle {
  format: string;
  version: number;
  exported_at: number;
  conversation_count: number;
  conversations: Conversation[];
}

export interface ChatImportAllResult {
  created: number;
  skipped: number;
  invalid: number;
  total: number;
  version: number;
}

/**
 * Scheduled task schedule rule — mirrors `core/schedule_rules.Schedule`.
 * One-time schedules carry `run_at` in epoch **milliseconds**; omitted `run_at`
 * stays legal for backward compatibility with bare `{kind:'once'}`.
 */
export type Schedule =
  | { kind: 'once'; run_at?: number }
  | { kind: 'hourly'; hours: number }
  | { kind: 'daily'; at: string; timezone?: string }
  | { kind: 'weekly'; at: string; weekday: number; timezone?: string };

/** Mirrors a `ScheduledTask` row returned by `/api/scheduled-tasks`. */
export interface ScheduledTask {
  id: string;
  name: string;
  prompt: string;
  schedule: Schedule;
  /** Epoch milliseconds. */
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
