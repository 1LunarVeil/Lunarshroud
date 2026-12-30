"""Tool declarations for the agent loop.

Kept apart from `agent_tools` (the dispatch table) so the schema the model sees and
the code that executes can be reviewed independently.

The read-only descriptions are defined **here** rather than imported from
`chat_tools`: that module holds the executor, and in 1.0 the declarations lived in the
frontend. Defining them next to the dispatch table's names — and asserting in a test
that the two sets match — is what keeps "what the model is offered" and "what can
actually run" the same list.
"""
from __future__ import annotations

from typing import Any

from core import agent_commands

# Tools that read/write the authorized folder, run commands in it, or ingest local
# files into knowledge bases. Never declared or executed for a rootless run.
ROOT_REQUIRED_BUILTIN_TOOLS: frozenset[str] = frozenset({
    "read_file",
    "file_glob_search",
    "grep_search",
    "list_directory",
    "get_file_info",
    "write_file",
    "edit_file",
    "create_directory",
    "move_path",
    "run_command",
    "kb_manage",
})

# Minimal default set for a chat with an authorized folder. `write_file` (like
# `move_path`) creates missing parent directories inside the root on its own
# (`agent_writes.write_file`), so `create_directory` is not needed by default.
CORE_DEFAULT_ROOT_TOOLS: tuple[str, ...] = (
    "read_file",
    "grep_search",
    "file_glob_search",
    "list_directory",
    "write_file",
    "edit_file",
    "run_command",
)


def default_chat_enabled_tools(
    *,
    has_root: bool,
    knowledge_base_ids: list[str] | None,
    web_search_enabled: bool,
) -> list[str]:
    """Minimal default `enabled_tools` for a chat, deduplicated preserving order.

    Root gives the 7 core file/command tools; bound knowledge bases add read-only
    `kb_list`/`kb_search`/`kb_read` (never `kb_manage`); network egress adds
    `web_search`/`web_fetch` only when enabled. Thinking/plan/memory/sub-agent
    tools are never defaulted.

    **Legacy helper.** Chat runs no longer use this minimal set: an absent /
    ``null`` ``params.enabled_tools`` now means unrestricted (``None`` in
    `tool_declarations`), with the declaration layer applying the folder/network/
    sub-agent gates. Kept for explicit callers and its matrix tests.
    """
    names: list[str] = list(CORE_DEFAULT_ROOT_TOOLS) if has_root else []
    kb_ids = [
        str(item).strip()
        for item in (knowledge_base_ids or [])
        if item is not None and str(item).strip()
    ]
    if kb_ids:
        names.extend(["kb_list", "kb_search", "kb_read"])
    if web_search_enabled:
        names.extend(["web_search", "web_fetch"])
    seen: set[str] = set()
    result: list[str] = []
    for name in names:
        if name not in seen:
            seen.add(name)
            result.append(name)
    return result


def _read_only_declarations() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": (
                    "Read a UTF-8 text file inside the authorized folder. The path "
                    "must be relative to that folder."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "Path relative to the authorized folder.",
                        }
                    },
                    "required": ["path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "file_glob_search",
                "description": (
                    "List files inside the authorized folder whose name or relative "
                    "path matches a glob pattern, e.g. '*.md'."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "pattern": {"type": "string", "description": "Glob pattern."},
                        "path": {
                            "type": "string",
                            "description": "Optional subfolder, relative to the root.",
                        },
                    },
                    "required": ["pattern"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "grep_search",
                "description": (
                    "Search for a literal string in text files inside the authorized folder."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Literal text to find."},
                        "path": {
                            "type": "string",
                            "description": "Optional subfolder, relative to the root.",
                        },
                        "pattern": {
                            "type": "string",
                            "description": "Optional file name filter, e.g. '*.log'.",
                        },
                    },
                    "required": ["query"],
                },
            },
        },
    ]


def _write_declarations() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": "write_file",
                "description": (
                    "Create or replace a file inside the authorized folder. "
                    "The path must be relative to that folder."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "Path relative to the authorized folder.",
                        },
                        "content": {"type": "string", "description": "Full file content."},
                    },
                    "required": ["path", "content"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "edit_file",
                "description": (
                    "Replace an exact substring in a file inside the authorized "
                    "folder. The text must match exactly; read the file first."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "old_text": {"type": "string", "description": "Exact text to replace."},
                        "new_text": {"type": "string", "description": "Replacement text."},
                        "replace_all": {
                            "type": "boolean",
                            "description": (
                                "Replace every occurrence instead of requiring uniqueness."
                            ),
                        },
                    },
                    "required": ["path", "old_text", "new_text"],
                },
            },
        },
    ]


def _command_declarations() -> list[dict[str, Any]]:
    limit = agent_commands.MAX_COMMAND_SECONDS
    return [
        {
            "type": "function",
            "function": {
                "name": "run_command",
                "description": (
                    "Run a program inside the authorized folder. argv is a list: "
                    "the program first, then its arguments. No shell is used."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "argv": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": 'Program and arguments, e.g. ["npm", "test"].',
                        },
                        "cwd": {
                            "type": "string",
                            "description": (
                                "Optional subfolder to run in, relative to the "
                                "authorized folder."
                            ),
                        },
                        "timeout_seconds": {
                            "type": "integer",
                            "description": "Optional timeout, capped at " + str(limit) + " seconds.",
                        },
                    },
                    "required": ["argv"],
                },
            },
        }
    ]


def _fs_extra_declarations() -> list[dict[str, Any]]:
    """目录浏览、元信息与目录级写操作。

    描述文本是**契约**：前端镜像（ui/src/lib/ported/chatTools.ts）逐字对齐，
    改这里的文案必须同步改那边（test_frontend_contracts 的目录一致性测试会红）。
    """
    return [
        {
            "type": "function",
            "function": {
                "name": "list_directory",
                "description": "列出授权目录内一个子目录的直接子项（名称、类型、大小）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "目录相对路径；空串表示授权根目录",
                        }
                    },
                    "required": ["path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "get_file_info",
                "description": "查看授权目录内一个文件或目录的元信息（大小、修改时间、类型）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "相对路径"}
                    },
                    "required": ["path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "create_directory",
                "description": "在授权目录内创建一个目录（含必要的父目录）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "新目录相对路径"}
                    },
                    "required": ["path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "move_path",
                "description": "移动或重命名授权目录内的一个文件/目录；两端都必须留在授权目录内。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "source": {"type": "string", "description": "源相对路径"},
                        "destination": {"type": "string", "description": "目标相对路径"},
                    },
                    "required": ["source", "destination"],
                },
            },
        },
    ]


def _sequential_thinking_declarations() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": "sequential_thinking",
                "description": (
                    "把一次复杂推理拆成带编号的思考步骤并自我校对；返回结构化的思考记录与下一步建议。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "thought": {"type": "string", "description": "当前步骤的思考内容"},
                        "thought_number": {
                            "type": "integer",
                            "minimum": 1,
                            "description": "当前步骤编号（从 1 开始）",
                        },
                        "total_thoughts": {
                            "type": "integer",
                            "minimum": 1,
                            "description": "预计总步数",
                        },
                        "next_thought_needed": {
                            "type": "boolean",
                            "description": "是否还需要下一步",
                        },
                    },
                    "required": ["thought", "thought_number", "total_thoughts", "next_thought_needed"],
                },
            },
        }
    ]


def _plan_declarations() -> list[dict[str, Any]]:
    """The plan-mode tool.

    Distinct from `sequential_thinking`, and the description says so: thinking is how
    the model reasons, a plan is what the **user** approves. The reference workbenches
    all have this step, and its absence is why "the agent did seven things I did not
    ask for" was possible — the loop acted as it thought, with no artifact the human
    could look at first.
    """
    return [
        {
            "type": "function",
            "function": {
                "name": "plan_write",
                "description": (
                    "在工作台里提交一份可执行的计划（目标 + 有序步骤），交用户批准后再执行。"
                    "用于任务需要多个步骤、多轮工具调用时；简单问题不要调用。"
                    "与 sequential_thinking 不同：那个是模型自己的推理草稿，这个是给用户看的契约。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "goal": {
                            "type": "string",
                            "description": "这次任务要达成的一句话目标",
                        },
                        "steps": {
                            "type": "array",
                            "items": {"type": "string"},
                            "minItems": 1,
                            "maxItems": 40,
                            "description": "按执行顺序排列的步骤；每步一句具体的动作",
                        },
                        "completed_steps": {
                            "type": "array",
                            "items": {"type": "integer", "minimum": 1, "maximum": 40},
                            "description": (
                                "可选：已经完成的步骤编号（从 1 开始）。"
                                "同一份计划再次调用 plan_write 时用它上报进度。"
                            ),
                        },
                    },
                    "required": ["steps"],
                },
            },
        }
    ]


def _sub_agent_declarations() -> list[dict[str, Any]]:
    """One serial, read-only helper for self-contained reading/search tasks.

    Only the main agent receives this declaration; `tool_declarations` drops it
    when `sub_agent_allowed` is false, and the dispatch gate refuses an echoed
    call as well. The child cannot see write/command tools, so a mistaken call
    cannot become a mistaken deletion.
    """
    return [
        {
            "type": "function",
            "function": {
                "name": "sub_agent",
                "description": (
                    "把一个自包含的小任务交给只读子代理，取回它的最终结论。"
                    "适合只读查文件、搜索和汇总；子代理不能修改文件、执行命令或再派生子代理。"
                    "一次只运行一个子代理；简单问题不要调用。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "task": {
                            "type": "string",
                            "description": "清楚、简短的小任务，说明要看什么以及需要返回什么",
                            "minLength": 1,
                            "maxLength": 2000,
                        }
                    },
                    "required": ["task"],
                },
            },
        }
    ]


def _memory_declarations() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": "memory_read_notes",
                "description": "读取跨会话持久化的记忆笔记（personal 或 project:<id> 作用域）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "scope": {
                            "type": "string",
                            "description": "作用域：personal（缺省）或 project:<id>",
                        }
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "memory_add_note",
                "description": "把一条笔记追加进持久记忆，供之后的对话注入。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string", "description": "笔记内容（1..500 字）"},
                        "scope": {
                            "type": "string",
                            "description": "作用域：personal（缺省）或 project:<id>",
                        },
                    },
                    "required": ["text"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "memory_remove_note",
                "description": "按序号删除一条持久记忆笔记（序号来自 memory_read_notes 的输出）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "index": {
                            "type": "integer",
                            "minimum": 1,
                            "description": "要删除的笔记序号（1 起）",
                        },
                        "scope": {
                            "type": "string",
                            "description": "作用域：personal（缺省）或 project:<id>",
                        },
                    },
                    "required": ["index"],
                },
            },
        },
    ]


def _knowledge_declarations() -> list[dict[str, Any]]:
    """本地知识库工具（与 Cherry Studio 的 ``kb_*`` 同名同职责）。

    它们全部**不碰授权目录**：数据在 ``DATA_DIR/knowledge.db``，与聊天记忆
    一样属于启动器自己的存储。因此它们是无根工具，默认对每一个会话可用。

    ``kb_search`` 默认走关键词（纯 SQLite 读），``semantic=true`` 才复用知识库
    页面同一条嵌入服务路径——一个读工具不该在每次调用时悄悄拉起一个
    ``llama-server``。``kb_manage`` 是唯一的写工具，按逐次批准处理。
    """
    return [
        {
            "type": "function",
            "function": {
                "name": "kb_list",
                "description": (
                    "列出本地知识库；传入 base_id 时改为列出该库的文档清单。"
                    "文档清单里的 document_id 可交给 kb_read，base_id 可交给 kb_search。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "base_id": {
                            "type": "string",
                            "description": "可选：只展开这一个知识库的文档清单。",
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "description": "最多返回多少项（库最多 50，文档最多 200）。",
                        },
                    },
                    "required": [],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "kb_search",
                "description": (
                    "在本地知识库中检索。默认关键词检索（快速、不启动模型）；"
                    "semantic=true 时改用该库配置的嵌入模型做语义检索，失败会退回关键词。"
                    "命中带 base_id / document_id，可继续用 kb_read 读全文。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "检索关键词或问题（最多 500 字符）。",
                        },
                        "base_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "要检索的知识库 id；省略表示检索全部本地知识库。",
                        },
                        "semantic": {
                            "type": "boolean",
                            "description": "是否使用语义检索（默认 false，仅关键词）。",
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "description": "最多返回多少条命中（1..20，默认 8）。",
                        },
                    },
                    "required": ["query"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "kb_read",
                "description": (
                    "读取知识库中一篇已索引文档的正文，支持按字符分页；"
                    "content 未读完时 next_char_start 是下一页的起点。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "base_id": {"type": "string", "description": "知识库 id。"},
                        "document_id": {
                            "type": "string",
                            "description": "文档 id（来自 kb_list / kb_search 的命中）。",
                        },
                        "path": {
                            "type": "string",
                            "description": "文档的原始路径（与 document_id 二选一）。",
                        },
                        "char_start": {
                            "type": "integer",
                            "minimum": 0,
                            "description": "起始字符偏移（0 起）。",
                        },
                        "char_end": {
                            "type": "integer",
                            "description": "结束字符偏移（不含）；省略则最多读 20000 字符。",
                        },
                    },
                    "required": ["base_id"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "kb_manage",
                "description": (
                    "管理本地知识库：create（新建库，需 name）/ add（把绝对路径的文件导入库，"
                    "需 paths）/ delete（按 document_ids 删除文档）/ refresh（重建索引）。"
                    "这是会修改知识库数据的写操作，逐次批准。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["add", "create", "delete", "refresh"],
                            "description": "要执行的管理动作。",
                        },
                        "base_id": {
                            "type": "string",
                            "description": "目标知识库 id（create 之外都需要）。",
                        },
                        "name": {
                            "type": "string",
                            "description": "action=create：新知识库的名称。",
                        },
                        "paths": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "action=add：要导入的绝对文件路径（最多 20 个）。",
                        },
                        "document_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "action=delete：要删除的文档 id（最多 50 个）。",
                        },
                        "force": {
                            "type": "boolean",
                            "description": "action=refresh：是否强制重建全部文档索引。",
                        },
                    },
                    "required": ["action"],
                },
            },
        },
    ]


def tool_declarations(
    *,
    web_search_enabled: bool = False,
    allowed_tools: list[str] | None = None,
    enabled_tools: list[str] | None = None,
    mcp_server_ids: list[str] | None = None,
    include_packs: bool = False,
    enabled_tool_packs: list[str] | None = None,
    sub_agent_allowed: bool = True,
    has_root: bool = True,
) -> list[dict[str, Any]]:
    """Every tool the workbench may offer the model, in a stable order.

    `web_search` **and** `web_fetch` are appended only when the network-egress
    gate passes (`web_search_enabled`): the two share one gate variable on
    purpose — see `core/web_fetch.py` for why splitting it would be a switch
    that does not control the real boundary. Offering either one otherwise
    produces a declaration the model can call and the executor must refuse — a
    dead entry in the tool list, and a failed turn for the user.

    `allowed_tools` (a skill's allow-list) and `enabled_tools` (the conversation's
    own tool selection) both narrow the result, and they share the same semantics:
    ``None`` means "no restriction" (every tool), `[]` means "no tools at all".
    Those are different answers, so a caller must not pass `[]` to mean "unset".
    Both filters apply when both are given.

    `mcp_server_ids` merges the MCP servers bound to this run: ``None`` or `[]`
    means MCP is off for the run; a non-empty list merges
    `mcp_tools.mcp_tool_declarations(ids)` **only when the global `mcp_enabled`
    config gate passes**. The dynamic `mcp__<server>__<tool>` names are data
    driven — they are never part of the static catalogue the UI mirrors.

    `include_packs` merges the enabled tool-directory packs (`tool_<name>`
    dynamic names, same "not in the static mirror" rule). `enabled_tool_packs`
    narrows that merge to the run's bound pack ids/wire names (`None` = every
    globally enabled pack, `[]` = none); dispatch re-checks the same binding.

    `has_root=False` drops every `ROOT_REQUIRED_BUILTIN_TOOLS` entry plus
    `sub_agent` unconditionally — even an explicit `enabled_tools` selection
    cannot offer a file/command tool when there is no authorized folder. The
    `/api/tools/catalog` 24-builtin catalogue is unaffected; callers that omit
    `has_root` keep the historical behaviour.

    **The filter is applied here, not at the executor.** A declaration the
    executor would refuse is worse than no declaration: the model spends a turn
    forming a call that cannot run, and the approval card has nothing valid to
    show.
    """
    declarations: list[dict[str, Any]] = []
    declarations.extend(_read_only_declarations())
    declarations.extend(_fs_extra_declarations())
    declarations.extend(_write_declarations())
    declarations.extend(_command_declarations())
    declarations.extend(_sequential_thinking_declarations())
    declarations.extend(_plan_declarations())
    if sub_agent_allowed:
        declarations.extend(_sub_agent_declarations())
    declarations.extend(_memory_declarations())
    declarations.extend(_knowledge_declarations())
    if web_search_enabled:
        from core import web_fetch, web_search

        # 一扇门、两个声明（见 web_fetch 模块 docstring 第 1 条）。
        declarations.append(web_search.declaration())
        declarations.append(web_fetch.declaration())
    if mcp_server_ids:
        from config import get_config

        from core import mcp_tools

        if get_config().get("mcp_enabled"):
            declarations.extend(mcp_tools.mcp_tool_declarations(list(mcp_server_ids)))
            # MCP resources are a second half of the protocol (tools are the
            # first). They are only meaningful while at least one server is bound
            # and the global gate is open, and their names are static — the
            # per-request server scope is the `server_ids` argument / the
            # conversation binding, not a wire-name fragment.
            declarations.extend(mcp_tools.mcp_resource_declarations())
    if include_packs:
        from core import tools_dir

        declarations.extend(
            tools_dir.pack_tool_declarations(enabled_tool_packs)
        )
    if enabled_tools is not None:
        permitted = {str(name) for name in enabled_tools}
        declarations = [
            declaration
            for declaration in declarations
            if declaration["function"]["name"] in permitted
        ]
    if allowed_tools is not None:
        permitted = {str(name) for name in allowed_tools}
        declarations = [
            declaration
            for declaration in declarations
            if declaration["function"]["name"] in permitted
        ]
    if not has_root:
        forbidden = ROOT_REQUIRED_BUILTIN_TOOLS | {"sub_agent"}
        declarations = [
            declaration
            for declaration in declarations
            if declaration["function"]["name"] not in forbidden
        ]
    return declarations
