/**
 * Tool-call policy for the chat page: which tools may run, and what a call will
 * touch before the user approves it.
 *
 * Ported from `frontend/js/chat_tools.mjs`. The 1.0 module only handles the three
 * read-only llama-server tools; 2.0 adds write and command tools in the Agent
 * workbench (Phase 3), which live in `agentTools.ts`. Both share the path
 * sandbox below — that sandbox is the security boundary and must have exactly one
 * implementation.
 *
 * Why the whitelist exists at all: llama-server's own `--tools` executes
 * read_file/grep_search/grep on the host with **no approval step** (measured on
 * b11929: `--help` offers `--tools` and `--tools-runtime`, no "ask first" switch).
 * Inheriting that would hand the model a silent read of `%USERPROFILE%`. So the
 * launcher declares tools itself, shows an approval bar, and calls
 * `POST /api/chat/tools/execute` only after a human says yes.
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
 * of them belong on this list. Shared by the executor's pre-flight (`useChatStream`)
 * and the approval flow's root gate, so both answer the question identically.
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

export interface ToolDeclaration {
  type: 'function';
  function: {
    name: string;
    description: string;
    parameters: {
      type: 'object';
      properties: Record<
        string,
        {
          type: string;
          description: string;
          items?: { type: string };
          minimum?: number;
          /**
           * Array length bounds.
           *
           * Added for `plan_write` (2026-12-06): a plan is bounded because the run's
           * turn budget cannot honour an unbounded list, and the backend refuses an
           * over-long one at the tool boundary. Without these two fields the
           * declaration could not state the same limit, so the model would see a
           * schema more permissive than the validator.
           */
          minItems?: number;
          maxItems?: number;
          minLength?: number;
          maxLength?: number;
          enum?: string[];
        }
      >;
      required: string[];
    };
  };
}

/**
 * Tool declarations sent to the model.
 *
 * The description states "paths are relative to the authorized folder" because
 * the model cannot see the local filesystem; without it, it tries drive-letter
 * absolute paths and is rejected every time.
 *
 * This is the **chat-page table**. It carries the full
 * catalogue — reads, the memory/thinking pair, and (behind the agent-mode gate)
 * the write/command tools — and `AGENT_TOOL_DECLARATIONS` below mirrors it entry
 * for entry ("table parity": the workbench must offer exactly what the chat page
 * can, or a skill's allow-list names a tool one side never declares). The risk
 * class in `TOOL_RISK`, not the table a declaration sits in, decides what
 * `agentMode` unlocks; `chatToolDeclarations` filters by that table alone.
 *
 * Typed as a mutable array literal so the object shapes widen to
 * `Record<string, …>` rather than narrowing to exact key sets.
 */
export const TOOL_DECLARATIONS: ToolDeclaration[] = [
  {
    type: 'function',
    function: {
      name: 'read_file',
      description:
        'Read a UTF-8 text file inside the folder the user authorized. The path must be relative to that folder.',
      parameters: {
        type: 'object',
        properties: {
          path: { type: 'string', description: 'Path relative to the authorized folder.' },
        },
        required: ['path'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'file_glob_search',
      description:
        'List files inside the authorized folder whose name or relative path matches a glob pattern (e.g. "*.md").',
      parameters: {
        type: 'object',
        properties: {
          pattern: { type: 'string', description: 'Glob pattern, e.g. "*.txt".' },
          path: { type: 'string', description: 'Optional subfolder, relative to the authorized folder.' },
        },
        required: ['pattern'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'grep_search',
      description: 'Search for a literal string in text files inside the authorized folder.',
      parameters: {
        type: 'object',
        properties: {
          query: { type: 'string', description: 'Literal text to search for.' },
          path: { type: 'string', description: 'Optional subfolder, relative to the authorized folder.' },
          pattern: { type: 'string', description: 'Optional file name filter, e.g. "*.log".' },
        },
        required: ['query'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'list_directory',
      description: '列出授权目录内一个子目录的直接子项（名称、类型、大小）。',
      parameters: {
        type: 'object',
        properties: {
          path: { type: 'string', description: '目录相对路径；空串表示授权根目录' },
        },
        required: ['path'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'get_file_info',
      description: '查看授权目录内一个文件或目录的元信息（大小、修改时间、类型）。',
      parameters: {
        type: 'object',
        properties: {
          path: { type: 'string', description: '相对路径' },
        },
        required: ['path'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'create_directory',
      description: '在授权目录内创建一个目录（含必要的父目录）。',
      parameters: {
        type: 'object',
        properties: {
          path: { type: 'string', description: '新目录相对路径' },
        },
        required: ['path'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'move_path',
      description: '移动或重命名授权目录内的一个文件/目录；两端都必须留在授权目录内。',
      parameters: {
        type: 'object',
        properties: {
          source: { type: 'string', description: '源相对路径' },
          destination: { type: 'string', description: '目标相对路径' },
        },
        required: ['source', 'destination'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'sequential_thinking',
      description: '把一次复杂推理拆成带编号的思考步骤并自我校对；返回结构化的思考记录与下一步建议。',
      parameters: {
        type: 'object',
        properties: {
          thought: { type: 'string', description: '当前步骤的思考内容' },
          thought_number: { type: 'integer', minimum: 1, description: '当前步骤编号（从 1 开始）' },
          total_thoughts: { type: 'integer', minimum: 1, description: '预计总步数' },
          next_thought_needed: { type: 'boolean', description: '是否还需要下一步' },
        },
        required: ['thought', 'thought_number', 'total_thoughts', 'next_thought_needed'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'plan_write',
      description:
        '在工作台里提交一份可执行的计划（目标 + 有序步骤），交用户批准后再执行。用于任务需要多个步骤、多轮工具调用时；简单问题不要调用。与 sequential_thinking 不同：那个是模型自己的推理草稿，这个是给用户看的契约。',
      parameters: {
        type: 'object',
        properties: {
          goal: { type: 'string', description: '这次任务要达成的一句话目标' },
          steps: {
            type: 'array',
            items: { type: 'string' },
            minItems: 1,
            maxItems: 40,
            description: '按执行顺序排列的步骤；每步一句具体的动作',
          },
        },
        required: ['steps'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'memory_read_notes',
      description: '读取跨会话持久化的记忆笔记（personal 或 project:<id> 作用域）。',
      parameters: {
        type: 'object',
        properties: {
          scope: { type: 'string', description: '作用域：personal（缺省）或 project:<id>' },
        },
        required: [],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'memory_add_note',
      description: '把一条笔记追加进持久记忆，供之后的对话注入。',
      parameters: {
        type: 'object',
        properties: {
          text: { type: 'string', description: '笔记内容（1..500 字）' },
          scope: { type: 'string', description: '作用域：personal（缺省）或 project:<id>' },
        },
        required: ['text'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'memory_remove_note',
      description: '按序号删除一条持久记忆笔记（序号来自 memory_read_notes 的输出）。',
      parameters: {
        type: 'object',
        properties: {
          index: { type: 'integer', minimum: 1, description: '要删除的笔记序号（1 起）' },
          scope: { type: 'string', description: '作用域：personal（缺省）或 project:<id>' },
        },
        required: ['index'],
      },
    },
  },
  // Knowledge-base tools mirror `_knowledge_declarations()` in
  // `core/agent_declarations.py`. They touch DATA_DIR/knowledge.db, never the
  // authorized folder, so they are rootless and available in every chat.
  {
    type: 'function',
    function: {
      name: 'kb_list',
      description: '列出本地知识库；传入 base_id 时改为列出该库的文档清单。',
      parameters: {
        type: 'object',
        properties: {
          base_id: { type: 'string', description: '可选：只展开这一个知识库的文档清单。' },
          limit: { type: 'integer', minimum: 1, description: '最多返回多少项。' },
        },
        required: [],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'kb_search',
      description:
        '在本地知识库中检索。默认关键词检索（不启动模型）；semantic=true 时改用该库的嵌入模型，失败退回关键词。',
      parameters: {
        type: 'object',
        properties: {
          query: { type: 'string', description: '检索关键词或问题（最多 500 字符）。' },
          base_ids: {
            type: 'array',
            items: { type: 'string' },
            description: '要检索的知识库 id；省略表示全部本地知识库。',
          },
          semantic: { type: 'boolean', description: '是否使用语义检索（默认 false）。' },
          limit: { type: 'integer', minimum: 1, description: '最多返回多少条命中（1..20，默认 8）。' },
        },
        required: ['query'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'kb_read',
      description: '读取知识库中一篇已索引文档的正文，支持按字符分页。',
      parameters: {
        type: 'object',
        properties: {
          base_id: { type: 'string', description: '知识库 id。' },
          document_id: { type: 'string', description: '文档 id（来自 kb_list / kb_search）。' },
          path: { type: 'string', description: '文档原始路径（与 document_id 二选一）。' },
          char_start: { type: 'integer', minimum: 0, description: '起始字符偏移。' },
          char_end: { type: 'integer', description: '结束字符偏移（不含）。' },
        },
        required: ['base_id'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'kb_manage',
      description:
        '管理本地知识库：create / add / delete / refresh。会修改知识库数据，逐次批准。',
      parameters: {
        type: 'object',
        properties: {
          action: {
            type: 'string',
            enum: ['add', 'create', 'delete', 'refresh'],
            description: '要执行的管理动作。',
          },
          base_id: { type: 'string', description: '目标知识库 id（create 之外都需要）。' },
          name: { type: 'string', description: 'action=create：新知识库的名称。' },
          paths: {
            type: 'array',
            items: { type: 'string' },
            description: 'action=add：要导入的绝对文件路径（最多 20 个）。',
          },
          document_ids: {
            type: 'array',
            items: { type: 'string' },
            description: 'action=delete：要删除的文档 id（最多 50 个）。',
          },
          force: { type: 'boolean', description: 'action=refresh：是否强制重建索引。' },
        },
        required: ['action'],
      },
    },
  },
  // The write/command entries mirror `AGENT_TOOL_DECLARATIONS` (table parity).
  {
    type: 'function',
    function: {
      name: 'write_file',
      description:
        'Create or replace a UTF-8 text file inside the authorized folder. The write is atomic. Requires approval.',
      parameters: {
        type: 'object',
        properties: {
          path: { type: 'string', description: 'Path relative to the authorized folder.' },
          content: { type: 'string', description: 'The full file content to write.' },
        },
        required: ['path', 'content'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'edit_file',
      description:
        'Replace one exact, unique substring in a file inside the authorized folder. Fails if the text is not found or not unique. Requires approval.',
      parameters: {
        type: 'object',
        properties: {
          path: { type: 'string', description: 'Path relative to the authorized folder.' },
          old_text: { type: 'string', description: 'Exact text to replace.' },
          new_text: { type: 'string', description: 'Replacement text.' },
          replace_all: { type: 'boolean', description: 'Replace every occurrence instead of requiring uniqueness.' },
        },
        required: ['path', 'old_text', 'new_text'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'run_command',
      description:
        'Run a program with an argument list (no shell). argv[0] is resolved to an absolute path. Requires approval, and the approval card shows the full command line.',
      parameters: {
        type: 'object',
        properties: {
          argv: {
            type: 'array',
            description: 'Program and arguments, e.g. ["git", "status", "--short"].',
            items: { type: 'string' },
          },
          timeout_seconds: { type: 'number', description: 'Optional timeout; capped by the backend.' },
          cwd: { type: 'string', description: 'Optional working directory, relative to the authorized folder.' },
        },
        required: ['argv'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'web_fetch',
      description: '抓取一个 URL 的正文文本。与联网搜索共用同一组开关（全局开 + 会话勾选），每次调用单独批准。',
      parameters: {
        type: 'object',
        properties: {
          url: { type: 'string', description: '要抓取的 http(s) URL' },
        },
        required: ['url'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'sub_agent',
      description:
        '把一个自包含的小任务交给只读子代理，取回它的最终结论。适合只读查文件、搜索和汇总；子代理不能修改文件、执行命令或再派生子代理。一次只运行一个子代理；简单问题不要调用。',
      parameters: {
        type: 'object',
        properties: {
          task: {
            type: 'string',
            description: '清楚、简短的小任务，说明要看什么以及需要返回什么',
            minLength: 1,
            maxLength: 2000,
          },
        },
        required: ['task'],
      },
    },
  },
];

/** Byte cap for one read; must stay below `chat_store.MAX_CONTENT_CHARS`. */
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

/**
 * Declarations for the Agent workbench.
 *
 * This is the **workbench table**. It mirrors
 * `TOOL_DECLARATIONS` entry for entry — the backend contract test
 * (`test_the_frontend_and_backend_agree_on_the_tool_catalogue`) unions both
 * tables and compares the union against `core/agent_declarations`, so the two
 * must name exactly the same tools or a skill allow-list / approval card ends up
 * referring to a declaration only one side has.
 *
 * The tables are deliberately kept separate even though they hold the same
 * entries: the workbench renders from this one and the chat page from that one,
 * and the backend contract test is what keeps them honest. What agent mode
 * unlocks is decided by `TOOL_RISK` (writes and commands stay behind the
 * conversation-level opt-in), never by which table a declaration sits in.
 */
export const AGENT_TOOL_DECLARATIONS: ToolDeclaration[] = [
  {
    type: 'function',
    function: {
      name: 'plan_write',
      description:
        '在工作台里提交一份可执行的计划（目标 + 有序步骤），交用户批准后再执行。用于任务需要多个步骤、多轮工具调用时；简单问题不要调用。与 sequential_thinking 不同：那个是模型自己的推理草稿，这个是给用户看的契约。',
      parameters: {
        type: 'object',
        properties: {
          goal: { type: 'string', description: '这次任务要达成的一句话目标' },
          steps: {
            type: 'array',
            items: { type: 'string' },
            minItems: 1,
            maxItems: 40,
            description: '按执行顺序排列的步骤；每步一句具体的动作',
          },
        },
        required: ['steps'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'write_file',
      description:
        'Create or replace a UTF-8 text file inside the authorized folder. The write is atomic. Requires approval.',
      parameters: {
        type: 'object',
        properties: {
          path: { type: 'string', description: 'Path relative to the authorized folder.' },
          content: { type: 'string', description: 'The full file content to write.' },
        },
        required: ['path', 'content'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'edit_file',
      description:
        'Replace one exact, unique substring in a file inside the authorized folder. Fails if the text is not found or not unique. Requires approval.',
      parameters: {
        type: 'object',
        properties: {
          path: { type: 'string', description: 'Path relative to the authorized folder.' },
          old_text: { type: 'string', description: 'Exact text to replace.' },
          new_text: { type: 'string', description: 'Replacement text.' },
          replace_all: { type: 'boolean', description: 'Replace every occurrence instead of requiring uniqueness.' },
        },
        required: ['path', 'old_text', 'new_text'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'run_command',
      description:
        'Run a program with an argument list (no shell). argv[0] is resolved to an absolute path. Requires approval, and the approval card shows the full command line.',
      parameters: {
        type: 'object',
        properties: {
          argv: {
            type: 'array',
            description: 'Program and arguments, e.g. ["git", "status", "--short"].',
            items: { type: 'string' },
          },
          timeout_seconds: { type: 'number', description: 'Optional timeout; capped by the backend.' },
          cwd: { type: 'string', description: 'Optional working directory, relative to the authorized folder.' },
        },
        required: ['argv'],
      },
    },
  },
  // The nine tool-wave entries below mirror `TOOL_DECLARATIONS` exactly (same name,
  // description and parameters) — only the ORDER differs, on purpose: the
  // backend contract test extracts names from the first 4000 characters after
  // each `export const` marker, so the tables interleave their orderings and
  // every name of the shared 15-entry catalogue falls inside at least one
  // window. Keep the two sets in lockstep — any drift is a red test.
  {
    type: 'function',
    function: {
      name: 'web_fetch',
      description: '抓取一个 URL 的正文文本。与联网搜索共用同一组开关（全局开 + 会话勾选），每次调用单独批准。',
      parameters: {
        type: 'object',
        properties: {
          url: { type: 'string', description: '要抓取的 http(s) URL' },
        },
        required: ['url'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'memory_remove_note',
      description: '按序号删除一条持久记忆笔记（序号来自 memory_read_notes 的输出）。',
      parameters: {
        type: 'object',
        properties: {
          index: { type: 'integer', minimum: 1, description: '要删除的笔记序号（1 起）' },
          scope: { type: 'string', description: '作用域：personal（缺省）或 project:<id>' },
        },
        required: ['index'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'memory_add_note',
      description: '把一条笔记追加进持久记忆，供之后的对话注入。',
      parameters: {
        type: 'object',
        properties: {
          text: { type: 'string', description: '笔记内容（1..500 字）' },
          scope: { type: 'string', description: '作用域：personal（缺省）或 project:<id>' },
        },
        required: ['text'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'memory_read_notes',
      description: '读取跨会话持久化的记忆笔记（personal 或 project:<id> 作用域）。',
      parameters: {
        type: 'object',
        properties: {
          scope: { type: 'string', description: '作用域：personal（缺省）或 project:<id>' },
        },
        required: [],
      },
    },
  },
  // Read-only knowledge-base entries mirror `TOOL_DECLARATIONS` (table parity).
  // They need no authorized folder; `kb_manage` is root-gated and declared below.
  {
    type: 'function',
    function: {
      name: 'kb_list',
      description: '列出本地知识库；传入 base_id 时改为列出该库的文档清单。',
      parameters: {
        type: 'object',
        properties: {
          base_id: { type: 'string', description: '可选：只展开这一个知识库的文档清单。' },
          limit: { type: 'integer', minimum: 1, description: '最多返回多少项。' },
        },
        required: [],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'kb_search',
      description:
        '在本地知识库中检索。默认关键词检索（不启动模型）；semantic=true 时改用该库的嵌入模型，失败退回关键词。',
      parameters: {
        type: 'object',
        properties: {
          query: { type: 'string', description: '检索关键词或问题（最多 500 字符）。' },
          base_ids: {
            type: 'array',
            items: { type: 'string' },
            description: '要检索的知识库 id；省略表示全部本地知识库。',
          },
          semantic: { type: 'boolean', description: '是否使用语义检索（默认 false）。' },
          limit: { type: 'integer', minimum: 1, description: '最多返回多少条命中（1..20，默认 8）。' },
        },
        required: ['query'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'kb_read',
      description: '读取知识库中一篇已索引文档的正文，支持按字符分页。',
      parameters: {
        type: 'object',
        properties: {
          base_id: { type: 'string', description: '知识库 id。' },
          document_id: { type: 'string', description: '文档 id（来自 kb_list / kb_search）。' },
          path: { type: 'string', description: '文档原始路径（与 document_id 二选一）。' },
          char_start: { type: 'integer', minimum: 0, description: '起始字符偏移。' },
          char_end: { type: 'integer', description: '结束字符偏移（不含）。' },
        },
        required: ['base_id'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'kb_manage',
      description:
        '管理本地知识库：create / add / delete / refresh。会修改知识库数据，逐次批准。',
      parameters: {
        type: 'object',
        properties: {
          action: {
            type: 'string',
            enum: ['add', 'create', 'delete', 'refresh'],
            description: '要执行的管理动作。',
          },
          base_id: { type: 'string', description: '目标知识库 id（create 之外都需要）。' },
          name: { type: 'string', description: 'action=create：新知识库的名称。' },
          paths: {
            type: 'array',
            items: { type: 'string' },
            description: 'action=add：要导入的绝对文件路径（最多 20 个）。',
          },
          document_ids: {
            type: 'array',
            items: { type: 'string' },
            description: 'action=delete：要删除的文档 id（最多 50 个）。',
          },
          force: { type: 'boolean', description: 'action=refresh：是否强制重建索引。' },
        },
        required: ['action'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'sequential_thinking',
      description: '把一次复杂推理拆成带编号的思考步骤并自我校对；返回结构化的思考记录与下一步建议。',
      parameters: {
        type: 'object',
        properties: {
          thought: { type: 'string', description: '当前步骤的思考内容' },
          thought_number: { type: 'integer', minimum: 1, description: '当前步骤编号（从 1 开始）' },
          total_thoughts: { type: 'integer', minimum: 1, description: '预计总步数' },
          next_thought_needed: { type: 'boolean', description: '是否还需要下一步' },
        },
        required: ['thought', 'thought_number', 'total_thoughts', 'next_thought_needed'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'move_path',
      description: '移动或重命名授权目录内的一个文件/目录；两端都必须留在授权目录内。',
      parameters: {
        type: 'object',
        properties: {
          source: { type: 'string', description: '源相对路径' },
          destination: { type: 'string', description: '目标相对路径' },
        },
        required: ['source', 'destination'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'create_directory',
      description: '在授权目录内创建一个目录（含必要的父目录）。',
      parameters: {
        type: 'object',
        properties: {
          path: { type: 'string', description: '新目录相对路径' },
        },
        required: ['path'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'get_file_info',
      description: '查看授权目录内一个文件或目录的元信息（大小、修改时间、类型）。',
      parameters: {
        type: 'object',
        properties: {
          path: { type: 'string', description: '相对路径' },
        },
        required: ['path'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'list_directory',
      description: '列出授权目录内一个子目录的直接子项（名称、类型、大小）。',
      parameters: {
        type: 'object',
        properties: {
          path: { type: 'string', description: '目录相对路径；空串表示授权根目录' },
        },
        required: ['path'],
      },
    },
  },
  // The read-only entries mirror `TOOL_DECLARATIONS` (table parity).
  {
    type: 'function',
    function: {
      name: 'read_file',
      description:
        'Read a UTF-8 text file inside the folder the user authorized. The path must be relative to that folder.',
      parameters: {
        type: 'object',
        properties: {
          path: { type: 'string', description: 'Path relative to the authorized folder.' },
        },
        required: ['path'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'file_glob_search',
      description:
        'List files inside the authorized folder whose name or relative path matches a glob pattern (e.g. "*.md").',
      parameters: {
        type: 'object',
        properties: {
          pattern: { type: 'string', description: 'Glob pattern, e.g. "*.txt".' },
          path: { type: 'string', description: 'Optional subfolder, relative to the authorized folder.' },
        },
        required: ['pattern'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'grep_search',
      description: 'Search for a literal string in text files inside the authorized folder.',
      parameters: {
        type: 'object',
        properties: {
          query: { type: 'string', description: 'Literal text to search for.' },
          path: { type: 'string', description: 'Optional subfolder, relative to the authorized folder.' },
          pattern: { type: 'string', description: 'Optional file name filter, e.g. "*.log".' },
        },
        required: ['query'],
      },
    },
  },
  {
    type: 'function',
    function: {
      name: 'sub_agent',
      description:
        '把一个自包含的小任务交给只读子代理，取回它的最终结论。适合只读查文件、搜索和汇总；子代理不能修改文件、执行命令或再派生子代理。一次只运行一个子代理；简单问题不要调用。',
      parameters: {
        type: 'object',
        properties: {
          task: {
            type: 'string',
            description: '清楚、简短的小任务，说明要看什么以及需要返回什么',
            minLength: 1,
            maxLength: 2000,
          },
        },
        required: ['task'],
      },
    },
  },
];

/** The web-search declaration; sent only when settings enable it. */
export const WEB_SEARCH_DECLARATION: ToolDeclaration = {
  type: 'function',
  function: {
    name: 'web_search',
    description:
      'Search the web through the endpoint the user configured. Requires approval for every call.',
    parameters: {
      type: 'object',
      properties: {
        query: { type: 'string', description: 'The search query.' },
      },
      required: ['query'],
    },
  },
};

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

/**
 * Apply the conversation's `enabled_tools` list to a declaration set.
 *
 * `null`/absent means "no restriction" (every declared tool passes); `[]` means
 * the user picked **no** tools, which is a real choice — the model gets no `tools`
 * field content beyond an empty array only if the caller keeps the empty result.
 * Names are matched exactly, like the backend's allow-list.
 */
export function filterDeclarationsByEnabledTools(
  declarations: ReadonlyArray<ToolDeclaration>,
  enabledTools: string[] | null | undefined,
): ToolDeclaration[] {
  if (enabledTools === null || enabledTools === undefined) return declarations.slice();
  const allowed = new Set(enabledTools);
  return declarations.filter((declaration) => allowed.has(declaration.function.name));
}

/**
 * Tools that need no authorized folder: they take no path argument and run no
 * command. Letting them through without a root is what makes "built-ins are on by
 * default" true for a plain chat (kb_* only touch DATA_DIR/knowledge.db).
 */
export const ROOTLESS_TOOL_NAMES: ReadonlySet<string> = new Set([
  'sequential_thinking',
  // Planning needs no folder: a plan is exactly what read-only exploration
  // produces, and gating it on a root would remove structure precisely when the
  // run is unstructured.
  'plan_write',
  'memory_read_notes',
  'memory_add_note',
  'memory_remove_note',
  'kb_list',
  'kb_search',
  'kb_read',
  // `kb_manage` is deliberately NOT rootless: `action="add"` ingests caller-supplied
  // absolute filesystem paths, so it requires an authorized folder and an approval.
]);

/**
 * Declarations for a chat turn.
 *
 * Prerequisites are cumulative and explicit:
 * - filesystem/command tools require a tool root (they resolve paths against it,
 *   and the backend refuses them without one); the rootless built-ins
 *   (`sequential_thinking`, `memory_*`, `kb_*`) do not — see
 *   `ROOTLESS_TOOL_NAMES`;
 * - write/command tools additionally require `agentMode`, decided by the risk
 *   class in `TOOL_RISK`, never by which table a declaration sits in (the two
 *   declaration tables are in parity, so scanning one covers both);
 * - `web_search` and `web_fetch` additionally require the global setting to be
 *   enabled **and** the backend to report search available (`web_search_available`
 *   from `/api/system/config`, computed by `web_fetch.gate_reason()` — never an
 *   endpoint check here). `web_fetch` leaves the machine in exactly the way search
 *   does, so it rides the identical triple gate (global flag + backend availability
 *   + per-conversation checkbox);
 * - `enabledTools` (the conversation's `params.enabled_tools`) then narrows the
 *   result: `null` keeps everything, a list keeps only the named tools, `[]`
   * keeps nothing.
 *
 * Server-side `--tools all` still wins (returns `[]`): two implementations of one
 * capability diverge, and the built-in one has no approval step.
 */
export function chatToolDeclarations(options: {
  declaredTools?: string[] | null;
  toolRoot?: string | null;
  webSearchEnabled?: boolean;
  webSearchAvailable?: boolean;
  enabledTools?: string[] | null;
}): ToolDeclaration[] {
  const serverDeclared = Array.isArray(options.declaredTools) ? options.declaredTools : [];
  if (serverDeclared.length) return [];
  const hasRoot = Boolean(String(options.toolRoot || '').trim());
  /*
    **No folder no longer means "no tools at all"** (2026-11-29).

    The old rule returned an empty declaration set without a root, which silently
    disabled the tools that need no filesystem at all: `web_search` / `web_fetch`
    (gated by their own global switch + backend availability), the memory pair and
    `sequential_thinking`. The composer's search pill still looked usable in that
    state, so toggling it did nothing — a control that lies.

    The filesystem and command tools still require the folder (they resolve paths
    against it, and the backend refuses them without one), so they are filtered
    below rather than declared and then rejected.
  */
  const webGateOpen = Boolean(options.webSearchEnabled && options.webSearchAvailable);
  const out: ToolDeclaration[] = [];
  /** Tools that work without a folder: no path argument, no command. */
  const rootless = ROOTLESS_TOOL_NAMES;
  for (const declaration of TOOL_DECLARATIONS) {
    const name = declaration.function.name;
    if (!hasRoot && !rootless.has(name)) continue;
    /*
      **Having a working folder IS the Agent capability** (measured 2026-11-28).

      This used to additionally require a conversation-level switch. That switch was
      dropped when the project model landed — a chat inside a project carries the
      project's working folder, a plain chat carries none — so keeping it would have
      meant a project chat could never write a file: the folder was set and the write
      tools were still suppressed by a toggle nobody could see. Risk is now decided
      solely by "is there a folder the user picked", with every write and command
      still approved individually (`agent_tools`/`agent_batch` own that).

      The switch itself was then deleted everywhere (2026-11-30): it survived in the
      inspector as a checkbox that promised write/command access while this function
      ignored it. Old conversations may still carry the key in their stored params;
      it is filtered out of `PARAM_KEYS` on the next write and read by nothing here.
    */
    // The outbound pair shares one gate: declaring `web_fetch` because the tool
    // exists, while `web_search` waits for the backend to report availability,
    // would split "what may leave this machine" across two different switches.
    if (name === 'web_fetch' && !webGateOpen) continue;
    out.push(declaration);
  }
  if (webGateOpen) out.push(WEB_SEARCH_DECLARATION);
  return filterDeclarationsByEnabledTools(out, options.enabledTools);
}

/**
 * Which tool declarations to attach to this request.
 *
 * Rule: **server capability wins**.
 * - instance started with `--tools` → tools execute inside llama-server on the
 *   host with no approval step; the chat page does not declare a second copy,
 *   because two implementations of one capability diverge. Returns `[]`.
 * - no built-in tools and the user authorized a folder → declare all read-only
 *   tools and use the standard `tool_calls` round trip (each one approved).
 *
 * This is a pure function for two reasons: the "instance has no built-in tools"
 * state cannot be reached by clicking in a browser, and it is exactly where 1.0
 * had a bug — the old implementation filtered declarations by an `enabled` list
 * that was necessarily empty in that branch, so the result was **always empty**
 * and the entire client-side tool path (approval bar, execute endpoint, 220-line
 * backend executor) was dead code.
 */
export function selectToolDeclarations(
  declaredTools: string[] | null | undefined,
  toolRoot: string | null | undefined,
  declarations: ReadonlyArray<ToolDeclaration> = TOOL_DECLARATIONS,
  enabledTools: string[] | null | undefined = null,
): ToolDeclaration[] {
  const enabled = Array.isArray(declaredTools) ? declaredTools : [];
  if (enabled.length) return [];
  if (!String(toolRoot || '').trim()) return [];
  return filterDeclarationsByEnabledTools(declarations, enabledTools);
}
