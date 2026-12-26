/**
 * Tool-call policy for the chat page: which tools may run, and what a call will
 * touch before the user approves it.
 *
 * Tool risk classes and call-preview helpers for rendering. Model-facing tool
 * *declarations* and tool execution live solely in the backend agent loop
 * (`agent_declarations.py` / `agent_tools.py`) — this file no longer mirrors
 * schemas or executes calls. `CHAT_TOOLS_NEEDING_ROOT` and `TOOL_RISK` are UI
 * display mirrors kept in parity with the backend by contract tests.
 *
 * Pure functions, no DOM, no filesystem: the browser has no `fs` access and every
 * verdict here must be exhaustively testable.
 */

/** Tools that may be executed. Names match llama-server's built-ins. */
export const READ_ONLY_TOOLS = Object.freeze(['read_file', 'file_glob_search', 'grep_search'] as const);

export type ReadOnlyTool = (typeof READ_ONLY_TOOLS)[number];

/**
 * Tools whose execution resolves paths inside the authorized folder — the ones
 * that cannot run without a `tool_root`. `web_search`/`web_fetch` leave the
 * machine instead of touching it, `sequential_thinking`/`memory_*` touch only the
 * local store, and `mcp__*`/`tool_*` run where their registry entry says, so none
 * of them belong on this list. Used by the composer/tool pill UI to mark which
 * tools stay unavailable until an authorized folder is chosen.
 */
export const CHAT_TOOLS_NEEDING_ROOT: ReadonlySet<string> = new Set([
  'read_file',
  'file_glob_search',
  'grep_search',
  'list_directory',
  'get_file_info',
  'create_directory',
  'move_path',
  'write_file',
  'edit_file',
  'run_command',
  'sub_agent',
]);

export const MAX_READ_BYTES = 256 * 1024;
export const MAX_SEARCH_RESULTS = 100;

export type ToolRejectionReason =
  | 'not-allowed'
  | 'not-a-name'
  | 'no-root'
  | 'empty-path'
  | 'absolute-path'
  | 'unc-path'
  | 'outside-root'
  | 'is-root'
  | 'bad-arguments'
  | 'missing-pattern'
  | 'missing-query'
  | 'pattern-escape'
  | 'tool-not-allowed'
  | 'tool-unknown';

export interface ToolPathVerdict {
  ok: boolean;
  path?: string;
  reason?: ToolRejectionReason;
}

function normalizeSlashes(value: string): string {
  return value.replace(/\\/g, '/');
}

/** Collapse `.` and `..`; escaping above the root yields a sentinel that cannot match. */
function normalizeSegments(value: string): string {
  const segments: string[] = [];
  for (const part of value.split('/')) {
    if (!part || part === '.') continue;
    if (part === '..') {
      if (!segments.length) return '\u0000escaped';
      segments.pop();
      continue;
    }
    segments.push(part);
  }
  return segments.join('/');
}

/**
 * Resolve a model-supplied path to an absolute path inside the authorized root,
 * or reject it.
 *
 * Every rejection below is a real attack surface, not pedantry:
 * - **absolute path** (`C:\Windows\...`, `/etc/passwd`): the model can invent any
 *   path, and there is no reason to read outside the authorized root;
 * - **`..` escape** (`../../secrets`): only visible after normalization, so the
 *   comparison must happen on the normalized form;
 * - **drive prefix** (`D:foo`, a legal *relative* path on Windows meaning "the
 *   current directory on D:") whose meaning depends on the process CWD;
 * - **UNC path** (`\\server\share`) which initiates a network request.
 */
export function resolveToolPath(root: string, candidate: string | null | undefined): ToolPathVerdict {
  const base = normalizeSlashes(String(root || '').trim());
  // Test UNC **before** normalization: `\\server\share` becomes `//server/share`,
  // which the "starts with / = absolute" rule would catch first, and the user
  // would see `absolute-path` instead of the more accurate `unc-path`.
  const rawInput = String(candidate ?? '').trim();
  if (rawInput.startsWith('\\\\') || rawInput.startsWith('//')) {
    return { ok: false, reason: 'unc-path' };
  }
  const raw = normalizeSlashes(rawInput);
  if (!base) return { ok: false, reason: 'no-root' };
  if (!raw) return { ok: false, reason: 'empty-path' };
  if (/^[a-z]:/i.test(raw)) return { ok: false, reason: 'absolute-path' };
  if (raw.startsWith('/')) return { ok: false, reason: 'absolute-path' };

  const joined = normalizeSegments(`${base}/${raw}`);
  const normalizedBase = normalizeSegments(base);
  // The prefix comparison must include the separator: `C:/data-evil` is not a
  // child of `C:/data`.
  if (joined !== normalizedBase && !joined.startsWith(`${normalizedBase}/`)) {
    return { ok: false, reason: 'outside-root' };
  }
  if (joined === normalizedBase) return { ok: false, reason: 'is-root' };
  return { ok: true, path: joined };
}

/**
 * Same as `resolveToolPath`, but the root itself is legal.
 *
 * Search tools default to `path: '.'` ("search the whole authorized folder"),
 * which is the common case, not an escape. Read tools must not accept it — "read
 * a directory" is meaningless.
 */
export function resolveSearchRoot(
  root: string,
  candidate: string | null | undefined,
): ToolPathVerdict {
  const base = normalizeSlashes(String(root || '').trim());
  const rawInput = String(candidate ?? '').trim();
  if (rawInput.startsWith('\\\\') || rawInput.startsWith('//')) {
    return { ok: false, reason: 'unc-path' };
  }
  const raw = normalizeSlashes(rawInput);
  if (!base) return { ok: false, reason: 'no-root' };
  if (/^[a-z]:/i.test(raw)) return { ok: false, reason: 'absolute-path' };
  if (raw.startsWith('/')) return { ok: false, reason: 'absolute-path' };
  const normalizedBase = normalizeSegments(base);
  // Empty or "." explicitly means "the whole authorized folder".
  if (!raw || raw === '.') return { ok: true, path: normalizedBase };
  const joined = normalizeSegments(`${base}/${raw}`);
  if (joined !== normalizedBase && !joined.startsWith(`${normalizedBase}/`)) {
    return { ok: false, reason: 'outside-root' };
  }
  return { ok: true, path: joined };
}

export interface ExecutableVerdict {
  ok: boolean;
  reason?: 'not-allowed' | 'not-a-name';
}

export function isExecutableTool(name: unknown): ExecutableVerdict {
  if (typeof name !== 'string' || !name.trim()) return { ok: false, reason: 'not-a-name' };
  const tool = name.trim();
  if (!(READ_ONLY_TOOLS as ReadonlyArray<string>).includes(tool) && !(tool in TOOL_RISK)) {
    return { ok: false, reason: 'not-allowed' };
  }
  return { ok: true };
}

/**
 * Parse a model-supplied argument string.
 *
 * Returns `null` rather than throwing: the model occasionally emits malformed
 * JSON, and the UI must show "arguments are not valid JSON" and block execution
 * instead of letting the whole render crash.
 */
export function parseToolCallArguments(raw: unknown): Record<string, unknown> | null {
  if (raw && typeof raw === 'object' && !Array.isArray(raw)) {
    return raw as Record<string, unknown>;
  }
  const text = String(raw ?? '').trim();
  if (!text) return {};
  try {
    const parsed: unknown = JSON.parse(text);
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : null;
  } catch {
    return null;
  }
}

export interface ToolExecutionPlan {
  ok: boolean;
  tool: string;
  summary: string;
  path?: string;
  reason?: ToolRejectionReason;
  /**
   * Risk as classified by `agent_preview.describe` — **only ever set from a
   * server reply**.
   *
   * The client-side describe cannot produce it (it does not run the backend's
   * `command_risk` / `target_risk` tables), and guessing was the defect found on
   * 2026-12-08: call sites passed a literal `'write'`, so `delegate` treated a
   * `python x.py` command as routine and never asked. Consumers must pass this
   * through to `requiresApproval`, or use the fail-closed `'high'` when it is
   * absent.
   */
  risk?: string;
}

/**
 * Readable preview of what approving this call would do.
 *
 * An approval bar that only says "allow get_weather" gives the user nothing to
 * judge. AGENTS §2.3's "a capability is not an escalation hatch" lands here: the
 * actual arguments must be laid out before the decision.
 */
export function describeToolExecution(
  name: unknown,
  rawArguments: unknown,
  root: string,
): ToolExecutionPlan {
  const verdict = isExecutableTool(name);
  const tool = String(name ?? '').trim();
  if (!verdict.ok) {
    return {
      ok: false,
      tool,
      summary: '',
      reason: verdict.reason === 'not-allowed' ? 'tool-not-allowed' : 'tool-unknown',
    };
  }
  const args = parseToolCallArguments(rawArguments);
  if (args === null) return { ok: false, tool, summary: '', reason: 'bad-arguments' };

  if (tool === 'read_file') {
    const resolved = resolveToolPath(root, String(args.path ?? ''));
    if (!resolved.ok) return { ok: false, tool, summary: '', ...(resolved.reason ? { reason: resolved.reason } : {}) };
    return { ok: true, tool, summary: resolved.path ?? '', ...(resolved.path ? { path: resolved.path } : {}) };
  }

  if (tool === 'file_glob_search') {
    const pattern = String(args.pattern ?? args.glob ?? '').trim();
    if (!pattern) return { ok: false, tool, summary: '', reason: 'missing-pattern' };
    // The glob itself is never resolved to a path (it walks a directory), but a
    // `..` in the pattern is meaningless and could make some implementations walk
    // outside the root.
    if (pattern.includes('..')) return { ok: false, tool, summary: '', reason: 'pattern-escape' };
    const resolved = resolveSearchRoot(root, String(args.path ?? '.'));
    if (!resolved.ok) return { ok: false, tool, summary: '', ...(resolved.reason ? { reason: resolved.reason } : {}) };
    return {
      ok: true,
      tool,
      summary: `${resolved.path ?? ''} :: ${pattern}`,
      ...(resolved.path ? { path: resolved.path } : {}),
    };
  }

  if (tool === 'grep_search') {
    const query = String(args.query ?? args.pattern ?? '').trim();
    if (!query) return { ok: false, tool, summary: '', reason: 'missing-query' };
    const resolved = resolveSearchRoot(root, String(args.path ?? '.'));
    if (!resolved.ok) return { ok: false, tool, summary: '', ...(resolved.reason ? { reason: resolved.reason } : {}) };
    return {
      ok: true,
      tool,
      summary: `${resolved.path ?? ''} :: ${query}`,
      ...(resolved.path ? { path: resolved.path } : {}),
    };
  }

  if (tool === 'write_file' || tool === 'edit_file') {
    const resolved = resolveToolPath(root, String(args.path ?? ''));
    if (!resolved.ok) return { ok: false, tool, summary: '', ...(resolved.reason ? { reason: resolved.reason } : {}) };
    if (tool === 'write_file' && typeof args.content !== 'string') {
      return { ok: false, tool, summary: '', reason: 'bad-arguments' };
    }
    if (tool === 'edit_file') {
      const oldText = args.old_text ?? args.oldText;
      const newText = args.new_text ?? args.newText;
      if (typeof oldText !== 'string' || !oldText) {
        return { ok: false, tool, summary: '', reason: 'bad-arguments' };
      }
      if (typeof newText !== 'string') {
        return { ok: false, tool, summary: '', reason: 'bad-arguments' };
      }
    }
    // The path is what the user is agreeing to overwrite; that is the whole point
    // of showing a preview for a write.
    return {
      ok: true,
      tool,
      summary: resolved.path ?? '',
      ...(resolved.path ? { path: resolved.path } : {}),
    };
  }

  if (tool === 'run_command') {
    const argv = Array.isArray(args.argv) ? args.argv.map((item) => String(item)) : [];
    if (!argv.length) return { ok: false, tool, summary: '', reason: 'bad-arguments' };
    // No shell: the raw argv is what will run, and it is what the user must see.
    // Joining with spaces is for display only; the executor passes the list.
    const cwd = String(args.cwd ?? '.').trim() || '.';
    const resolved = resolveSearchRoot(root, cwd);
    if (!resolved.ok) return { ok: false, tool, summary: '', ...(resolved.reason ? { reason: resolved.reason } : {}) };
    return {
      ok: true,
      tool,
      summary: `${resolved.path ?? ''}> ${argv.join(' ')}`,
      ...(resolved.path ? { path: resolved.path } : {}),
    };
  }

  if (tool === 'sub_agent') {
    const task = String(args.task ?? '').trim();
    if (!task) return { ok: false, tool, summary: '', reason: 'bad-arguments' };
    return { ok: true, tool, summary: task };
  }

  if (tool === 'web_search') {
    const query = String(args.query ?? '').trim();
    if (!query) return { ok: false, tool, summary: '', reason: 'missing-query' };
    // The query itself is the sensitive part: it is about to leave the machine,
    // so it is spelled out in full on the card.
    return { ok: true, tool, summary: query };
  }

  if (tool === 'web_fetch') {
    const url = String(args.url ?? '').trim();
    if (!url) return { ok: false, tool, summary: '', reason: 'missing-query' };
    // Same disclosure rule as the search query: the URL is what is about to
    // leave the machine, so the card shows it in full.
    return { ok: true, tool, summary: url };
  }

  // Both accept the empty path ("the authorized root itself"), which is exactly
  // what `resolveSearchRoot` allows and `resolveToolPath` rejects.
  if (tool === 'list_directory' || tool === 'get_file_info') {
    const resolved = resolveSearchRoot(root, String(args.path ?? ''));
    if (!resolved.ok) return { ok: false, tool, summary: '', ...(resolved.reason ? { reason: resolved.reason } : {}) };
    return { ok: true, tool, summary: resolved.path ?? '', ...(resolved.path ? { path: resolved.path } : {}) };
  }

  if (tool === 'create_directory') {
    const resolved = resolveToolPath(root, String(args.path ?? ''));
    if (!resolved.ok) return { ok: false, tool, summary: '', ...(resolved.reason ? { reason: resolved.reason } : {}) };
    return { ok: true, tool, summary: resolved.path ?? '', ...(resolved.path ? { path: resolved.path } : {}) };
  }

  if (tool === 'move_path') {
    // Both ends must stay inside the root — a move is two writes, and approving
    // only the source would hide where the content lands.
    const source = resolveToolPath(root, String(args.source ?? ''));
    if (!source.ok) return { ok: false, tool, summary: '', ...(source.reason ? { reason: source.reason } : {}) };
    const destination = resolveToolPath(root, String(args.destination ?? ''));
    if (!destination.ok) return { ok: false, tool, summary: '', ...(destination.reason ? { reason: destination.reason } : {}) };
    return {
      ok: true,
      tool,
      summary: `${source.path ?? ''} → ${destination.path ?? ''}`,
      ...(destination.path ? { path: destination.path } : {}),
    };
  }

  if (tool === 'sequential_thinking') {
    const thought = String(args.thought ?? '').trim();
    if (!thought) return { ok: false, tool, summary: '', reason: 'missing-query' };
    const step = Number(args.thought_number);
    const total = Number(args.total_thoughts);
    if (!Number.isFinite(step) || step < 1 || !Number.isFinite(total) || total < 1) {
      return { ok: false, tool, summary: '', reason: 'bad-arguments' };
    }
    return { ok: true, tool, summary: `${step}/${total} ${thought}` };
  }

  if (tool === 'memory_read_notes' || tool === 'memory_add_note' || tool === 'memory_remove_note') {
    const scope = String(args.scope ?? '').trim() || 'personal';
    if (tool === 'memory_read_notes') return { ok: true, tool, summary: scope };
    if (tool === 'memory_add_note') {
      const text = String(args.text ?? '').trim();
      if (!text) return { ok: false, tool, summary: '', reason: 'missing-query' };
      // The note is what persists across sessions — the card shows it whole.
      return { ok: true, tool, summary: `${scope} :: ${text}` };
    }
    const index = Number(args.index);
    if (!Number.isFinite(index) || index < 1) {
      return { ok: false, tool, summary: '', reason: 'bad-arguments' };
    }
    return { ok: true, tool, summary: `${scope} :: #${index}` };
  }

  return { ok: false, tool, summary: '', reason: 'tool-not-allowed' };
}

export interface ToolResultMessage {
  role: 'tool';
  tool_call_id: string;
  content: string;
}

/** Wrap one execution result into the `tool` message fed back to the model. */
export function buildToolResultMessage(
  call: { id?: string; tool_call_id?: string } | null | undefined,
  { content }: { ok?: boolean; content?: unknown },
): ToolResultMessage | null {
  const id = call && (call.id || call.tool_call_id);
  if (!id) return null;
  return {
    role: 'tool',
    tool_call_id: String(id),
    content: String(content ?? '').slice(0, MAX_READ_BYTES),
  };
}

/** Whether every call in an assistant message already has a result (no re-prompt). */
export function pendingToolCalls(message: {
  toolCalls?: Array<{ id?: string; tool_call_id?: string }> | null;
  toolResults?: Record<string, unknown> | null;
} | null | undefined): Array<{ id?: string; tool_call_id?: string }> {
  const calls = Array.isArray(message?.toolCalls) ? message.toolCalls : [];
  const results =
    message?.toolResults && typeof message.toolResults === 'object' ? message.toolResults : {};
  return calls.filter((call) => {
    const id = call && (call.id || call.tool_call_id);
    return Boolean(id) && !(id && id in results);
  });
}

/** Risk class per tool, mirroring `backend/core/agent_tools.RISK_LEVELS`. */
export const TOOL_RISK: Readonly<Record<string, 'normal' | 'write' | 'command' | 'high'>> = Object.freeze({
  read_file: 'normal',
  file_glob_search: 'normal',
  grep_search: 'normal',
  list_directory: 'normal',
  get_file_info: 'normal',
  sequential_thinking: 'normal',
  // Touches nothing; the plan is approved as its own step, not per revision.
  plan_write: 'normal',
  memory_read_notes: 'normal',
  kb_list: 'normal',
  kb_search: 'normal',
  kb_read: 'normal',
  // Same class as `write_file`: a mutation of the user's own store. The catalog
  // reports it as every-call approval; the chat page still asks before running it.
  kb_manage: 'write',
  write_file: 'write',
  edit_file: 'write',
  create_directory: 'write',
  move_path: 'write',
  memory_add_note: 'write',
  memory_remove_note: 'write',
  run_command: 'command',
  // Read-only helper, but it runs a nested model loop over the workspace: ask
  // at request/delegate and keep it out of standing session grants.
  sub_agent: 'high',
  web_search: 'command',
  web_fetch: 'command',
});

/** Tools that always need a human answer before running. */
export function needsApproval(toolName: string): boolean {
  return TOOL_RISK[toolName] !== 'normal';
}
