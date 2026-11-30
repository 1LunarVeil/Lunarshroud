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


def tool_declarations(
    *,
    web_search_enabled: bool = False,
    allowed_tools: list[str] | None = None,
    enabled_tools: list[str] | None = None,
    mcp_server_ids: list[str] | None = None,
    include_packs: bool = False,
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
    dynamic names, same "not in the static mirror" rule).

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
    declarations.extend(_memory_declarations())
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
    if include_packs:
        from core import tools_dir

        declarations.extend(tools_dir.pack_tool_declarations())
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
    return declarations
