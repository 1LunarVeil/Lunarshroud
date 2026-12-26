import { readFileSync } from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  AGENT_TOOL_DECLARATIONS,
  buildToolResultMessage,
  CHAT_TOOLS_NEEDING_ROOT,
  chatToolDeclarations,
  describeToolExecution,
  isExecutableTool,
  needsApproval,
  parseToolCallArguments,
  pendingToolCalls,
  resolveSearchRoot,
  resolveToolPath,
  ROOTLESS_TOOL_NAMES,
  selectToolDeclarations,
  TOOL_DECLARATIONS,
  TOOL_RISK,
} from '@/lib/ported/chatTools';

/**
 * The path sandbox is the security boundary for model-requested tools. Every
 * rejection case below is a real escape shape, not a hypothetical: absolute paths,
 * `..` traversal, drive-relative paths and UNC paths.
 */

const ROOT = 'D:/fixture-root/project';

describe('resolveToolPath', () => {
  it('resolves a plain relative path inside the root', () => {
    expect(resolveToolPath(ROOT, 'notes/a.txt')).toEqual({ ok: true, path: 'D:/fixture-root/project/notes/a.txt' });
  });

  it('rejects absolute POSIX and Windows paths', () => {
    expect(resolveToolPath(ROOT, '/etc/passwd')).toEqual({ ok: false, reason: 'absolute-path' });
    expect(resolveToolPath(ROOT, 'C:\\Windows\\win.ini')).toEqual({ ok: false, reason: 'absolute-path' });
  });

  it('rejects drive-relative paths whose meaning depends on the process CWD', () => {
    expect(resolveToolPath(ROOT, 'D:foo')).toEqual({ ok: false, reason: 'absolute-path' });
  });

  it('rejects UNC paths before the generic absolute check', () => {
    // Order matters: normalizing first would report `absolute-path` and hide the
    // fact that this shape initiates a network request.
    expect(resolveToolPath(ROOT, '\\\\server\\share')).toEqual({ ok: false, reason: 'unc-path' });
    expect(resolveToolPath(ROOT, '//server/share')).toEqual({ ok: false, reason: 'unc-path' });
  });

  it('rejects .. traversal that climbs out of the root', () => {
    expect(resolveToolPath(ROOT, '../../secrets.txt')).toEqual({ ok: false, reason: 'outside-root' });
  });

  it('allows .. that stays inside the root', () => {
    expect(resolveToolPath(ROOT, 'notes/../a.txt')).toEqual({ ok: true, path: 'D:/fixture-root/project/a.txt' });
  });

  it('does not treat a prefix-sharing sibling as inside the root', () => {
    // `project-evil` shares the string prefix but is a different folder. The
    // fixture avoids a `<users>/<name>` shaped path on purpose: the release-mirror
    // privacy scanner treats that shape as leaked local data.
    expect(resolveToolPath(ROOT, '../project-evil/a.txt')).toEqual({ ok: false, reason: 'outside-root' });
  });

  it('rejects the root itself and empty input', () => {
    expect(resolveToolPath(ROOT, '.')).toEqual({ ok: false, reason: 'is-root' });
    expect(resolveToolPath(ROOT, '')).toEqual({ ok: false, reason: 'empty-path' });
    expect(resolveToolPath('', 'a.txt')).toEqual({ ok: false, reason: 'no-root' });
  });
});

describe('resolveSearchRoot', () => {
  it('accepts the root itself, because "search everything" is the common case', () => {
    expect(resolveSearchRoot(ROOT, '.')).toEqual({ ok: true, path: 'D:/fixture-root/project' });
    expect(resolveSearchRoot(ROOT, '')).toEqual({ ok: true, path: 'D:/fixture-root/project' });
  });

  it('still rejects escapes', () => {
    expect(resolveSearchRoot(ROOT, '../x')).toEqual({ ok: false, reason: 'outside-root' });
    expect(resolveSearchRoot(ROOT, '\\\\srv\\s')).toEqual({ ok: false, reason: 'unc-path' });
  });
});

describe('isExecutableTool', () => {
  it('allows the three read-only tools', () => {
    expect(isExecutableTool('read_file').ok).toBe(true);
    expect(isExecutableTool('grep_search').ok).toBe(true);
    expect(isExecutableTool('file_glob_search').ok).toBe(true);
  });

  it('also allows the agent-mode tools, because they have an approval gate', () => {
    // 1.0 could answer "not allowed" for writes/commands because the chat page had
    // no way to run them. 2.1 added them behind a per-call approval (the same gate
    // the Agent workbench uses), so the name check must let them through and the
    // **risk class** decides the approval requirement instead.
    for (const name of ['write_file', 'edit_file', 'run_command', 'web_search']) {
      expect(isExecutableTool(name).ok).toBe(true);
      expect(needsApproval(name)).toBe(true);
    }
    for (const name of ['read_file', 'grep_search', 'file_glob_search']) {
      expect(needsApproval(name)).toBe(false);
    }
  });

  it('rejects names that are not in the tool registry, including shell verbs', () => {
    for (const name of ['exec', 'shell', 'powershell', '', null, 'read_file2']) {
      expect(isExecutableTool(name).ok).toBe(false);
    }
  });

  it('rejects a name with surrounding whitespace that is not in the list', () => {
    expect(isExecutableTool(' read_file ').ok).toBe(true);
    expect(isExecutableTool(' read_file2 ').ok).toBe(false);
  });
});

describe('chatToolDeclarations', () => {
  /*
    **A working folder IS the Agent capability** (2026-11-28).

    These two tests used to split the declaration set: reads with a folder, and
    writes/commands only with a folder *plus* an `agent_mode` toggle. The toggle
    was removed from the UI in favour of the project model — a chat inside a
    project carries the project's folder, a plain chat carries none — so the old
    split would have left a project chat unable to write: the folder was set and
    the write tools were still suppressed by a switch nobody could reach.

    The rule the tests now pin is the user-visible one: the folder decides *which*
    tools exist; approval decides *whether each call runs*.
  */
  it('offers every tool that reaches the folder once a folder is authorized', () => {
    const names = chatToolDeclarations({ toolRoot: ROOT }).map((tool) => tool.function.name);
    expect(names).toEqual([
      'read_file',
      'file_glob_search',
      'grep_search',
      'list_directory',
      'get_file_info',
      'create_directory',
      'move_path',
      'sequential_thinking',
      'plan_write',
      'memory_read_notes',
      'memory_add_note',
      'memory_remove_note',
      'kb_list',
      'kb_search',
      'kb_read',
      'kb_manage',
      'write_file',
      'edit_file',
      'run_command',
      'sub_agent',
    ]);
  });

  it('offers the rootless built-ins without a folder, and nothing that touches the filesystem', () => {
    // No folder ⇒ no file tools; the knowledge/memory/thinking tools still work
    // because they only read or write the launcher's own store.
    expect(chatToolDeclarations({ toolRoot: null }).map((tool) => tool.function.name)).toEqual([
      'sequential_thinking',
      'plan_write',
      'memory_read_notes',
      'memory_add_note',
      'memory_remove_note',
      'kb_list',
      'kb_search',
      'kb_read',
      'kb_manage',
    ]);
    expect(chatToolDeclarations({ toolRoot: '   ' }).map((tool) => tool.function.name)).toEqual([
      'sequential_thinking',
      'plan_write',
      'memory_read_notes',
      'memory_add_note',
      'memory_remove_note',
      'kb_list',
      'kb_search',
      'kb_read',
      'kb_manage',
    ]);
  });

  it('offers web search when the global flag and backend availability are both true', () => {
    /*
      可用性由**后端**判定（`GET /api/system/config` 的 `web_search_available`，
      来自 `core.web_fetch.gate_reason()`），不再看端点是否非空：默认服务商
      wikipedia 免端点，端点为空也必须能声明 `web_search`。
    */
    const available = chatToolDeclarations({
      toolRoot: ROOT,
      webSearchEnabled: true,
      webSearchAvailable: true,
    }).map((tool) => tool.function.name);
    expect(available).toContain('web_search');

    // 后端判定不可用（如 searxng 缺端点、tavily 缺 key、总开关关闭）：不声明。
    const unavailable = chatToolDeclarations({
      toolRoot: ROOT,
      webSearchEnabled: true,
      webSearchAvailable: false,
    }).map((tool) => tool.function.name);
    expect(unavailable).not.toContain('web_search');

    const disabled = chatToolDeclarations({
      toolRoot: ROOT,
      webSearchEnabled: false,
      webSearchAvailable: true,
    }).map((tool) => tool.function.name);
    expect(disabled).not.toContain('web_search');
  });

  it('web_fetch rides the exact same gate as web_search', () => {
    // Both gates open: the outbound pair appears together.
    const open = chatToolDeclarations({
      toolRoot: ROOT,
      webSearchEnabled: true,
      webSearchAvailable: true,
    }).map((tool) => tool.function.name);
    expect(open).toContain('web_search');
    expect(open).toContain('web_fetch');

    // Backend says unavailable: neither outbound tool is declared — declaring the
    // fetch while the search waits for a prerequisite would split "what may leave
    // the machine" across two switches.
    const unavailable = chatToolDeclarations({
      toolRoot: ROOT,
      webSearchEnabled: true,
      webSearchAvailable: false,
    }).map((tool) => tool.function.name);
    expect(unavailable).not.toContain('web_search');
    expect(unavailable).not.toContain('web_fetch');

    // Global switch off: same.
    const disabled = chatToolDeclarations({
      toolRoot: ROOT,
      webSearchEnabled: false,
      webSearchAvailable: true,
    }).map((tool) => tool.function.name);
    expect(disabled).not.toContain('web_fetch');
  });

  it('enabledTools=null keeps everything, [] keeps nothing, a list filters by name', () => {
    const all = chatToolDeclarations({ toolRoot: ROOT, enabledTools: null }).map(
      (tool) => tool.function.name,
    );
    expect(all).toContain('read_file');

    expect(chatToolDeclarations({ toolRoot: ROOT, enabledTools: [] })).toEqual([]);

    const narrowed = chatToolDeclarations({
      toolRoot: ROOT,
      enabledTools: ['read_file', 'run_command'],
    }).map((tool) => tool.function.name);
    expect(narrowed).toEqual(['read_file', 'run_command']);
  });

  it('offers only the rootless built-ins without an authorized folder', () => {
    // No folder no longer means no tools: sequential_thinking, memory_* and kb_*
    // take no path and touch no filesystem path, so they stay available.
    expect(
      chatToolDeclarations({ toolRoot: '' }).map((tool) => tool.function.name),
    ).toEqual([
      'sequential_thinking',
      'plan_write',
      'memory_read_notes',
      'memory_add_note',
      'memory_remove_note',
      'kb_list',
      'kb_search',
      'kb_read',
      'kb_manage',
    ]);
  });

  it('server-side --tools still wins over every client declaration', () => {
    expect(
      chatToolDeclarations({ declaredTools: ['read_file'], toolRoot: ROOT }),
    ).toEqual([]);
  });
});

describe('the chat page wires the gate at the call site', () => {
  /*
    纯函数测试只证明"传对参数时行为正确"，不证明调用点传的参数来自后端。
    AGENTS §2.49 / `test_frontend_contracts.py` 的调用点门禁是这里的模板：
    对源码钉住 ChatPage 的发送链，而不是只测 `chatToolDeclarations`。

    - 可用性读后端字段，不再出现 `web_search_endpoint`；
    - `webSearchEnabled` 仍是"全局开关 AND 本会话 params.web_search === true"，
      即一次勾选了联网搜索的发送必须带着它。
  */
  const source = readFileSync(
    path.resolve(__dirname, '..', 'src', 'features', 'chat', 'ChatPage.tsx'),
    'utf-8',
  );

  it('reads availability from the backend, not the endpoint', () => {
    expect(source).toContain('web_search_available');
    expect(source).not.toContain('web_search_endpoint');
  });

  it('gates the send on the global flag AND the conversation checkbox', () => {
    expect(source).toContain('Boolean(config.data?.web_search_enabled)');
    expect(source).toContain('settings.params.web_search === true');
    // 该布尔值必须真的进入请求（`useChatStream` 的 `webSearchEnabled`）。
    expect(source).toContain('webSearchEnabled:');
    expect(source).toContain('webSearchAvailable,');
  });
});

describe('parseToolCallArguments', () => {
  it('accepts an object as-is', () => {
    expect(parseToolCallArguments({ a: 1 })).toEqual({ a: 1 });
  });

  it('parses JSON text', () => {
    expect(parseToolCallArguments('{"path":"a"}')).toEqual({ path: 'a' });
  });

  it('returns null for malformed JSON so execution is blocked', () => {
    expect(parseToolCallArguments('{"path":')).toBeNull();
  });

  it('returns {} for empty input', () => {
    expect(parseToolCallArguments('')).toEqual({});
  });
});

describe('describeToolExecution', () => {
  it('summarizes a resolved read target', () => {
    const plan = describeToolExecution('read_file', '{"path":"a.txt"}', ROOT);
    expect(plan).toMatchObject({ ok: true, tool: 'read_file', path: 'D:/fixture-root/project/a.txt' });
  });

  it('refuses a read outside the root and says why', () => {
    const plan = describeToolExecution('read_file', '{"path":"../../x"}', ROOT);
    expect(plan.ok).toBe(false);
    expect(plan.reason).toBe('outside-root');
  });

  it('refuses an unknown tool before parsing arguments', () => {
    expect(describeToolExecution('rm_rf', '{}', ROOT)).toMatchObject({
      ok: false,
      reason: 'tool-not-allowed',
    });
  });

  it('refuses malformed arguments', () => {
    expect(describeToolExecution('read_file', '{"path":', ROOT)).toMatchObject({
      ok: false,
      reason: 'bad-arguments',
    });
  });

  it('rejects a glob pattern containing ..', () => {
    expect(
      describeToolExecution('file_glob_search', '{"pattern":"../**/*.txt"}', ROOT),
    ).toMatchObject({ ok: false, reason: 'pattern-escape' });
  });

  it('requires a query for grep', () => {
    expect(describeToolExecution('grep_search', '{}', ROOT)).toMatchObject({
      ok: false,
      reason: 'missing-query',
    });
  });

  it('includes the pattern and the search root in the summary', () => {
    const plan = describeToolExecution('file_glob_search', '{"pattern":"*.md"}', ROOT);
    expect(plan.summary).toBe('D:/fixture-root/project :: *.md');
  });

  it('previews the 2.2 tools instead of refusing them as unknown', () => {
    // An empty path means "the authorized root itself" for the listing/info pair.
    expect(
      describeToolExecution('list_directory', '{"path":""}', ROOT),
    ).toMatchObject({ ok: true, summary: ROOT });
    expect(
      describeToolExecution('get_file_info', '{"path":"a.txt"}', ROOT),
    ).toMatchObject({ ok: true, summary: 'D:/fixture-root/project/a.txt' });
    expect(
      describeToolExecution('create_directory', '{"path":"new/dir"}', ROOT),
    ).toMatchObject({ ok: true, summary: 'D:/fixture-root/project/new/dir' });
    const moved = describeToolExecution(
      'move_path',
      '{"source":"a.txt","destination":"b.txt"}',
      ROOT,
    );
    expect(moved.ok).toBe(true);
    expect(moved.summary).toContain('a.txt');
    expect(moved.summary).toContain('b.txt');
    // A move out of the root is refused on either end.
    expect(
      describeToolExecution('move_path', '{"source":"a.txt","destination":"../b.txt"}', ROOT),
    ).toMatchObject({ ok: false, reason: 'outside-root' });
    expect(
      describeToolExecution('sequential_thinking', '{"thought":"x","thought_number":1,"total_thoughts":3,"next_thought_needed":true}', ROOT),
    ).toMatchObject({ ok: true, summary: '1/3 x' });
    expect(
      describeToolExecution('memory_add_note', '{"text":"remember this"}', ROOT),
    ).toMatchObject({ ok: true, summary: 'personal :: remember this' });
    expect(
      describeToolExecution('memory_remove_note', '{"index":2,"scope":"project:p1"}', ROOT),
    ).toMatchObject({ ok: true, summary: 'project:p1 :: #2' });
    // The URL is the sensitive part of a fetch; it is shown in full.
    expect(
      describeToolExecution('web_fetch', '{"url":"https://example.com/a"}', ROOT),
    ).toMatchObject({ ok: true, summary: 'https://example.com/a' });
  });
});

describe('declaration table parity', () => {
  // The backend contract test unions both tables; this is the UI-side canary so a
  // tool added to one table without the other reds here first, with names.
  it('TOOL_DECLARATIONS and AGENT_TOOL_DECLARATIONS name the same tools', () => {
    const chatNames = TOOL_DECLARATIONS.map((entry) => entry.function.name).sort();
    const workbenchNames = AGENT_TOOL_DECLARATIONS.map((entry) => entry.function.name).sort();
    expect(workbenchNames).toEqual(chatNames);
  });

  it('every declared name carries a risk class', () => {
    for (const entry of [...TOOL_DECLARATIONS, ...AGENT_TOOL_DECLARATIONS]) {
      expect(TOOL_RISK[entry.function.name]).toBeDefined();
    }
  });
});

describe('buildToolResultMessage', () => {
  it('pairs the result with its call id', () => {
    expect(buildToolResultMessage({ id: 'call-1' }, { content: 'body' })).toEqual({
      role: 'tool',
      tool_call_id: 'call-1',
      content: 'body',
    });
  });

  it('returns null without an id, because the model cannot pair it', () => {
    expect(buildToolResultMessage({ id: '' }, { content: 'x' })).toBeNull();
    expect(buildToolResultMessage(null, { content: 'x' })).toBeNull();
  });
});

describe('pendingToolCalls', () => {
  it('returns calls that have no recorded result', () => {
    const pending = pendingToolCalls({
      toolCalls: [{ id: 'a' }, { id: 'b' }],
      toolResults: { a: { ok: true, content: '' } },
    });
    expect(pending.map((call) => call.id)).toEqual(['b']);
  });

  it('ignores calls without an id', () => {
    expect(pendingToolCalls({ toolCalls: [{}], toolResults: {} })).toEqual([]);
  });
});

describe('selectToolDeclarations', () => {
  it('declares nothing when the instance already has built-in tools', () => {
    // Server-side tools run on the host without approval; declaring a second copy
    // would create two implementations of one capability.
    expect(selectToolDeclarations(['read_file'], ROOT)).toEqual([]);
  });

  it('declares nothing when no folder is authorized', () => {
    expect(selectToolDeclarations([], '')).toEqual([]);
  });

  it('declares the full chat-page table when the instance has none and a root is set', () => {
    // The 1.0 bug: filtering by an `enabled` list that was necessarily empty in
    // this branch, so the whole client-side tool path was dead code.
    const declarations = selectToolDeclarations([], ROOT);
    expect(declarations).toHaveLength(TOOL_DECLARATIONS.length);
    expect(declarations.map((entry) => entry.function.name)).toEqual([
      'read_file',
      'file_glob_search',
      'grep_search',
      'list_directory',
      'get_file_info',
      'create_directory',
      'move_path',
      'sequential_thinking',
      'plan_write',
      'memory_read_notes',
      'memory_add_note',
      'memory_remove_note',
      'kb_list',
      'kb_search',
      'kb_read',
      'kb_manage',
      'write_file',
      'edit_file',
      'run_command',
      'web_fetch',
      'sub_agent',
    ]);
  });

  it('enabledTools narrows the table without touching the gates', () => {
    const narrowed = selectToolDeclarations([], ROOT, TOOL_DECLARATIONS, ['grep_search']);
    expect(narrowed.map((entry) => entry.function.name)).toEqual(['grep_search']);
    // [] is "none", not "no restriction" — collapsing the two would silently
    // re-enable everything the user just turned off.
    expect(selectToolDeclarations([], ROOT, TOOL_DECLARATIONS, [])).toEqual([]);
  });
});

describe('sub_agent mirror (P4 Phase 4)', () => {
  it('is declared in both tables with a required string task, high risk, and needs root/approval', () => {
    for (const table of [TOOL_DECLARATIONS, AGENT_TOOL_DECLARATIONS]) {
      const declaration = table.find((item) => item.function.name === 'sub_agent');
      expect(declaration).toBeTruthy();
      expect(declaration?.function.parameters.required).toEqual(['task']);
      expect(declaration?.function.parameters.properties.task?.type).toBe('string');
    }
    expect(TOOL_RISK.sub_agent).toBe('high');
    expect(needsApproval('sub_agent')).toBe(true);
    expect(CHAT_TOOLS_NEEDING_ROOT.has('sub_agent')).toBe(true);
    expect(ROOTLESS_TOOL_NAMES.has('sub_agent')).toBe(false);
    // Without a folder it is not offered at all; with one it is offered for approval.
    expect(chatToolDeclarations({ toolRoot: null }).map((t) => t.function.name)).not.toContain(
      'sub_agent',
    );
    expect(chatToolDeclarations({ toolRoot: ROOT }).map((t) => t.function.name)).toContain(
      'sub_agent',
    );
  });

  it('previews the task string and rejects an empty task', () => {
    expect(isExecutableTool('sub_agent')).toEqual({ ok: true });
    expect(describeToolExecution('sub_agent', { task: 'read the notes' }, ROOT)).toMatchObject({
      ok: true,
      summary: 'read the notes',
    });
    expect(describeToolExecution('sub_agent', { task: '   ' }, ROOT)).toMatchObject({
      ok: false,
      reason: 'bad-arguments',
    });
  });
});
