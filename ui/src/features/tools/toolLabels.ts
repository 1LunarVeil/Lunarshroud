/**
 * Bilingual presentation metadata for the 24 static built-in tools returned by
 * `GET /api/tools/catalog` (`backend/api/tools.py` `_BUILTIN_SUMMARIES`).
 *
 * The backend catalogue's `summary` strings are Chinese-only prose written for
 * humans, so an English locale cannot render `tool.summary` verbatim without
 * mixing languages on every card. Keeping a keyed bilingual table on the client
 * (keyed by tool name, never by position) localises name, one-line description
 * and group without mirroring any execution/risk/approval fact — those stay
 * owned by the backend catalogue. Dynamic tools (`mcp__*`, `tool_*` pack tools)
 * are NOT in this table and keep their own backend-supplied summary.
 */

export type ToolGroup =
  | 'files'
  | 'write'
  | 'command'
  | 'kb'
  | 'memory'
  | 'plan'
  | 'web'
  | 'mcp';

export interface ToolLabelMeta {
  nameZh: string;
  nameEn: string;
  descZh: string;
  descEn: string;
  group: ToolGroup;
}

export interface ToolDisplay extends ToolLabelMeta {
  /** Localised friendly name for the active locale. */
  name: string;
  /** Localised one-sentence purpose description. */
  desc: string;
  /** True when `toolName` is one of the 24 known built-in tools. */
  known: boolean;
}

/** Exact 24 names in `GET /api/tools/catalog` static `builtins` order. */
export const BUILTIN_TOOL_NAMES: readonly string[] = [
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

export const TOOL_GROUP_ORDER: readonly ToolGroup[] = [
  'files',
  'write',
  'command',
  'kb',
  'memory',
  'web',
  'plan',
  'mcp',
];

export const TOOL_GROUP_LABEL_KEYS: Record<ToolGroup, string> = {
  files: 'tools.groupFiles',
  write: 'tools.groupWrite',
  command: 'tools.groupCommand',
  kb: 'tools.groupKb',
  memory: 'tools.groupMemory',
  plan: 'tools.groupPlan',
  web: 'tools.groupWeb',
  mcp: 'tools.groupMcp',
};

export const TOOL_LABELS: Readonly<Record<string, ToolLabelMeta>> = {
  read_file: {
    nameZh: '读取文件',
    nameEn: 'Read file',
    descZh: '读取授权目录内的文本文件内容。',
    descEn: 'Read the text content of a file inside the authorized folder.',
    group: 'files',
  },
  file_glob_search: {
    nameZh: '按通配符找文件',
    nameEn: 'Find files by pattern',
    descZh: '按通配符模式（如 *.py）列出授权目录内的文件。',
    descEn: 'Find files matching a wildcard pattern (such as *.py) in the authorized folder.',
    group: 'files',
  },
  grep_search: {
    nameZh: '搜索文件内容',
    nameEn: 'Search file contents',
    descZh: '在授权目录的文本文件中查找指定字符串。',
    descEn: 'Search text files in the authorized folder for a string.',
    group: 'files',
  },
  list_directory: {
    nameZh: '列出目录内容',
    nameEn: 'List folder contents',
    descZh: '查看授权目录中某个子目录的直接子项。',
    descEn: 'List the immediate entries of a folder inside the authorized folder.',
    group: 'files',
  },
  get_file_info: {
    nameZh: '查看文件信息',
    nameEn: 'Get file info',
    descZh: '查看文件或目录的大小、修改时间和类型。',
    descEn: 'Check a file or folder’s size, modified time and type.',
    group: 'files',
  },
  write_file: {
    nameZh: '写入文件',
    nameEn: 'Write file',
    descZh: '在授权目录内创建或覆盖一个文本文件（原子写入）。',
    descEn: 'Create or overwrite a text file inside the authorized folder (atomic write).',
    group: 'write',
  },
  edit_file: {
    nameZh: '修改文件',
    nameEn: 'Edit file',
    descZh: '精确替换文件中匹配的一段文本，其余内容保持不变。',
    descEn: 'Replace an exact snippet of text in a file while keeping the rest unchanged.',
    group: 'write',
  },
  create_directory: {
    nameZh: '新建文件夹',
    nameEn: 'Create folder',
    descZh: '在授权目录内新建目录（含缺失的父目录）。',
    descEn: 'Create a folder inside the authorized folder (including parent folders).',
    group: 'write',
  },
  move_path: {
    nameZh: '移动或重命名',
    nameEn: 'Move or rename',
    descZh: '在授权目录内移动文件/目录或修改其名称。',
    descEn: 'Move or rename a file or folder inside the authorized folder.',
    group: 'write',
  },
  run_command: {
    nameZh: '运行终端命令',
    nameEn: 'Run a command',
    descZh: '在授权目录内运行一个程序并返回输出（无 shell，逐次批准）。',
    descEn: 'Run a program in the authorized folder and return its output (no shell, approved each time).',
    group: 'command',
  },
  sequential_thinking: {
    nameZh: '分步思考',
    nameEn: 'Step-by-step thinking',
    descZh: '把复杂推理拆成带编号的步骤逐一推进与校对（无副作用）。',
    descEn: 'Break complex reasoning into numbered steps to work through and verify (no side effects).',
    group: 'plan',
  },
  plan_write: {
    nameZh: '制定计划',
    nameEn: 'Write a plan',
    descZh: '发布多步骤执行计划作为契约，批准后按步骤执行。',
    descEn: 'Publish a multi-step execution plan as a contract to follow after approval.',
    group: 'plan',
  },
  sub_agent: {
    nameZh: '委派子代理',
    nameEn: 'Delegate to sub-agent',
    descZh: '把自包含的只读调查交给子代理并取回结论（只读、不可再派生）。',
    descEn: 'Delegate a self-contained read-only investigation to a sub-agent and collect its findings.',
    group: 'plan',
  },
  memory_read_notes: {
    nameZh: '读取记忆',
    nameEn: 'Read memory',
    descZh: '查看跨会话保存的长期记忆笔记。',
    descEn: 'Read persistent memory notes saved across conversations.',
    group: 'memory',
  },
  memory_add_note: {
    nameZh: '新增记忆',
    nameEn: 'Add memory note',
    descZh: '把一条用户偏好或重要事实写入持久记忆。',
    descEn: 'Save a preference or important fact to persistent memory.',
    group: 'memory',
  },
  memory_remove_note: {
    nameZh: '删除记忆',
    nameEn: 'Remove memory note',
    descZh: '按序号删除一条不再需要的持久记忆。',
    descEn: 'Delete a persistent memory note by its number.',
    group: 'memory',
  },
  kb_list: {
    nameZh: '列出知识库',
    nameEn: 'List knowledge bases',
    descZh: '列出本地知识库，或展开一个库里的文档清单。',
    descEn: 'List local knowledge bases or expand the document list of one base.',
    group: 'kb',
  },
  kb_search: {
    nameZh: '检索知识库',
    nameEn: 'Search knowledge bases',
    descZh: '在本地知识库中检索资料（默认关键词，可选语义）。',
    descEn: 'Search local knowledge bases (keyword by default, optional semantic search).',
    group: 'kb',
  },
  kb_read: {
    nameZh: '读取知识库文档',
    nameEn: 'Read knowledge document',
    descZh: '读取知识库中一篇文档的正文（支持分页）。',
    descEn: 'Read the body of a document in a knowledge base (supports paging).',
    group: 'kb',
  },
  kb_manage: {
    nameZh: '管理知识库',
    nameEn: 'Manage knowledge bases',
    descZh: '新建库、导入文件、删除文档或重建索引（逐次批准）。',
    descEn: 'Create bases, import files, remove documents or rebuild indexes (approved each time).',
    group: 'kb',
  },
  mcp_resource_list: {
    nameZh: '列出 MCP 资源',
    nameEn: 'List MCP resources',
    descZh: '列出已启用的 MCP 服务器对外发布的资源。',
    descEn: 'List resources exposed by enabled MCP servers.',
    group: 'mcp',
  },
  mcp_resource_read: {
    nameZh: '读取 MCP 资源',
    nameEn: 'Read MCP resource',
    descZh: '按 URI 读取一个 MCP 资源的内容（逐次批准）。',
    descEn: 'Read the contents of an MCP resource by URI (approved each time).',
    group: 'mcp',
  },
  web_search: {
    nameZh: '联网搜索',
    nameEn: 'Web search',
    descZh: '通过所选服务商查找实时网页结果（默认静默执行并留痕）。',
    descEn: 'Search the web for live results using the selected provider (runs silently and is recorded by default).',
    group: 'web',
  },
  web_fetch: {
    nameZh: '读取网页',
    nameEn: 'Fetch web page',
    descZh: '抓取指定 URL 并提取网页正文文本（默认静默执行并留痕）。',
    descEn: 'Fetch a URL and extract its main text content (runs silently and is recorded by default).',
    group: 'web',
  },
};

export function toolDisplay(toolName: string, locale: string): ToolDisplay {
  const meta = TOOL_LABELS[toolName];
  const isZh = locale === 'zh-CN';
  if (!meta) {
    const group: ToolGroup = toolName.startsWith('mcp__') ? 'mcp' : 'command';
    return {
      nameZh: toolName,
      nameEn: toolName,
      descZh: '',
      descEn: '',
      name: toolName,
      desc: '',
      group,
      known: false,
    };
  }
  return {
    ...meta,
    name: isZh ? meta.nameZh : meta.nameEn,
    desc: isZh ? meta.descZh : meta.descEn,
    known: true,
  };
}

/**
 * Localise the handful of backend-generated `unavailable_reason` strings that
 * `/api/tools/catalog` returns in Chinese. Unrecognised strings pass through so
 * dynamic/provider-specific messages are never swallowed.
 */
export function toolUnavailableText(
  reason: string | null | undefined,
  locale: string,
): string {
  if (!reason) return '';
  if (locale === 'zh-CN') return reason;
  if (reason === 'MCP 未启用') return 'MCP is disabled in Settings.';
  if (reason === '没有启用的 MCP 服务器') return 'No MCP servers are enabled.';
  if (reason === '联网搜索已在设置里关闭') return 'Web search is turned off in Settings.';
  const endpointMatch = /^搜索服务商「(.+)」需要填写端点地址$/.exec(reason);
  if (endpointMatch) return `The ${endpointMatch[1]} search provider needs an endpoint URL.`;
  const keyMatch = /^搜索服务商「(.+)」需要填写 API Key$/.exec(reason);
  if (keyMatch) return `The ${keyMatch[1]} search provider needs an API key.`;
  return reason;
}

/** English text for the three bundled tool packs whose `tool.json` ships Chinese prose. */
const BUNDLED_PACK_EN_DESCRIPTIONS: Record<string, string> = {
  'bundle-folder':
    'Pack files placed in this tool pack folder into bundle.tar.gz (uses built-in tar, fixed arguments).',
  'folder-inventory':
    'List files in this tool pack folder sorted by size (name, bytes, modified time; fixed arguments).',
  'sha256-manifest':
    'Generate a SHA-256 manifest for each file in this tool pack folder (fixed arguments).',
};

export function toolPackDescription(
  packId: string,
  fallback: string,
  locale: string,
): string {
  if (locale === 'zh-CN') return fallback;
  return BUNDLED_PACK_EN_DESCRIPTIONS[packId] ?? fallback;
}
