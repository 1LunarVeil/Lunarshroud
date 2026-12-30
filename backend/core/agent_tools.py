"""Tool registry for the agent workbench.

No execution logic lives here. Each tool is registered once in `_HANDLERS` next to
the call that implements it, so "what the model may call" and "what runs" cannot
diverge: a name with no handler is not offered, and a handler with no name is
unreachable.

The implementations live in separate modules because each has a distinct review
concern:

* `chat_tools`      — read-only, already used by the chat page
* `agent_writes`    — workspace writes with atomic replace (and the directory-level
  writes `create_directory` / `move_path`)
* `agent_commands`  — process launch with no shell
* `chat_store`      — persistent memory notes (the same rows the UI memory panel
  manages; the model writes what the user sees)
* `mcp_tools` / `tools_dir` — the **dynamic** namespaces (`mcp__*` / `tool_*`).

**The dynamic namespaces are not in `_HANDLERS` on purpose.** `_HANDLERS` is the
static catalogue the frontend mirrors name-for-name; MCP tools and tool-dir packs
are data driven (they exist only when a server/pack is enabled), so putting them
in the dict would either publish dead entries or make the mirror chase a moving
set. Dispatch for them is by prefix in `run`, gated by `is_mcp_tool` /
`is_pack_tool` — and membership in `COMMAND_TOOLS` is what makes
`agent_batch.needs_approval` ask before running one, which is why that set is a
prefix-aware mapping rather than a plain frozenset.

Approval is not decided here. `agent_preview.describe` renders what a call would
touch, `agent/approvals.py` parks it until a human answers, and only then is the
handler invoked.
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from core import agent_commands, agent_writes, chat_store, chat_tools, tool_permissions
from core.agent_writes import AgentToolError

Handler = Callable[[dict[str, Any], Any], dict[str, Any]]


def _read_only(tool: str) -> Handler:
    """Adapt one read-only tool to the uniform (args, root) signature."""

    def call(args: dict[str, Any], root: Any) -> dict[str, Any]:
        try:
            return chat_tools.execute_tool(tool, args, root)
        except chat_tools.ToolError as error:
            raise AgentToolError(str(error)) from error

    return call


def _write(args: dict[str, Any], root: Any) -> dict[str, Any]:
    return agent_writes.write_file(root, args.get("path"), args.get("content"))


def _edit(args: dict[str, Any], root: Any) -> dict[str, Any]:
    return agent_writes.edit_file(
        root,
        args.get("path"),
        args.get("old_text"),
        args.get("new_text"),
        bool(args.get("replace_all", False)),
    )


def _create_directory(args: dict[str, Any], root: Any) -> dict[str, Any]:
    return agent_writes.create_directory(root, args.get("path"))


def _move_path(args: dict[str, Any], root: Any) -> dict[str, Any]:
    return agent_writes.move_path(root, args.get("source"), args.get("destination"))


def _move_path_confined(
    args: dict[str, Any], root: Any, *, confined: bool
) -> dict[str, Any]:
    """`move_path` with the level's two-endpoint confinement rule.

    Below `full` both endpoints must resolve inside the authorized root; at
    `full` the same rebase the single-`path` tools receive applies to both
    endpoints (UNC and the root itself remain refused).
    """
    return agent_writes.move_path(
        root,
        args.get("source"),
        args.get("destination"),
        confined=confined,
    )


def _command(args: dict[str, Any], root: Any) -> dict[str, Any]:
    return agent_commands.run_command(
        root, args.get("argv"), args.get("timeout_seconds"), args.get("cwd")
    )


def _command_confined(
    args: dict[str, Any],
    root: Any,
    *,
    confined: bool,
    cancel: Any | None = None,
    program_confined: bool | None = None,
    deadline: float | None = None,
    artifact: Any | None = None,
) -> dict[str, Any]:
    """`_command` plus the level's cwd rule.

    Separated so the plain handler keeps its two-argument signature: the level must
    not leak into the dispatch table, or a future handler could start consulting it
    by accident. Only `run` decides, and only for this one tool.

    `program_confined` is the **executable** rule, distinct from `confined` (the
    cwd). `agent_tools.run` passes True only for `auto` — the one level that shows
    no approval card — so an approved `request`/`delegate` call may still name
    `python -c …` or a script outside the folder (audit 2.2).

    `cancel` is forwarded to `agent_commands.run_command`, which polls it and kills
    the process **tree** when it trips (audit M14).
    """
    kwargs: dict[str, Any] = {}
    if artifact is not None:
        # Kept out of the call when unused so existing spies with the narrow
        # production signature keep working and no-artifact runs gain no I/O.
        kwargs["artifact"] = artifact
    return agent_commands.run_command(
        root,
        args.get("argv"),
        args.get("timeout_seconds"),
        args.get("cwd"),
        cancel=cancel,
        deadline=deadline,
        confined=confined,
        program_confined=program_confined,
        **kwargs,
    )


def _sequential_thinking(args: dict[str, Any], _root: Any) -> dict[str, Any]:
    """校验思考步骤参数并返回规范化记录。

    **刻意无状态**：不保存"这次推理进行到第几步"。理由有三——(1) 跨轮状态需要
    存储与清理，而模型的上下文里本来就有它自己报过的编号，存一份只会多一个
    失真源；(2) 并发会话共享一个全局计数器必然串号；(3) sequential-thinking
    服务器的真实价值在"强迫模型显式报进度"，那用纯校验就能得到。所以这一步
    只做参数校验 + 规范化 + 下一步建议。
    """
    thought = args.get("thought")
    if not isinstance(thought, str) or not thought.strip():
        raise AgentToolError("thought must be a non-empty string")
    thought = thought.strip()[:2000]
    number = args.get("thought_number")
    total = args.get("total_thoughts")
    for label, value in (("thought_number", number), ("total_thoughts", total)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise AgentToolError(f"{label} must be an integer of at least 1")
    next_needed = args.get("next_thought_needed")
    if not isinstance(next_needed, bool):
        raise AgentToolError("next_thought_needed must be a boolean")
    return {
        "tool": "sequential_thinking",
        "thought": thought,
        "thought_number": number,
        "total_thoughts": total,
        "next_thought_needed": next_needed,
        "next_thought_number": number + 1 if next_needed else None,
        "status": "continue" if next_needed else "complete",
    }


def _sub_agent(_args: dict[str, Any], _root: Any) -> dict[str, Any]:
    """The actual runner lives in `agent_batch`, which owns the parent run state
    and its model client. A direct dispatcher call cannot provide either, so it
    fails readably instead of pretending to have delegated."""
    raise AgentToolError("sub_agent can only run inside an active agent run")


#: The maximum number of steps a plan may carry.
#:
#: A plan is a contract the model is about to execute, so an unbounded list is both a
#: prompt problem (24 turns cannot honour 200 steps) and a UX one (the approval card
#: would be a wall). 40 is comfortably above a real multi-step task and far below
#: anything the loop's turn budget could not finish.
MAX_PLAN_STEPS = 40
MAX_PLAN_STEP_CHARS = 400


def _plan_write(args: dict[str, Any], _root: Any) -> dict[str, Any]:
    """Validate and normalise a plan the model wants to execute.

    **This is the plan-mode counterpart to `sequential_thinking`, and the difference
    is the whole point.** `sequential_thinking` is deliberately stateless: it forces
    the model to publish its progress, and nothing else. A plan is different — it is
    a *contract*: the user sees it, approves it, and then the loop is held to it.

    Three rules make that contract meaningful:

    - **Steps must be concrete and ordered.** Each is a string the user reads, so an
      empty or one-word step is refused instead of rendered as a blank row.
    - **The count is bounded.** The run has a 24-turn budget; a 200-step plan could
      never be honoured, and approving it would be approving a promise the loop
      cannot keep.
    - **No execution here.** This tool only records the plan. Running a step is an
      ordinary tool call, which goes through the normal approval gate.

    Returning the normalised plan (rather than storing it) keeps this function pure
    and lets the caller decide where to record it — the loop puts it on the run so
    the event stream and a reconnecting client can both see the same contract.
    """
    raw_steps = args.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise AgentToolError("steps must be a non-empty list")
    if len(raw_steps) > MAX_PLAN_STEPS:
        raise AgentToolError(f"a plan may have at most {MAX_PLAN_STEPS} steps")

    steps: list[str] = []
    for index, item in enumerate(raw_steps):
        if not isinstance(item, str) or not item.strip():
            raise AgentToolError(f"step {index + 1} must be a non-empty string")
        text = item.strip()
        if len(text) > MAX_PLAN_STEP_CHARS:
            raise AgentToolError(
                f"step {index + 1} is longer than {MAX_PLAN_STEP_CHARS} characters"
            )
        steps.append(text)

    goal = args.get("goal")
    if goal is not None and not isinstance(goal, str):
        raise AgentToolError("goal must be a string when provided")

    raw_completed = args.get("completed_steps", [])
    if raw_completed is None:
        raw_completed = []
    if not isinstance(raw_completed, list):
        raise AgentToolError("completed_steps must be a list of step numbers")
    completed: list[int] = []
    for item in raw_completed:
        if isinstance(item, bool) or not isinstance(item, int):
            raise AgentToolError("completed_steps must contain integer step numbers")
        if item < 1 or item > len(steps):
            raise AgentToolError(
                f"completed step {item} is out of range for a {len(steps)}-step plan"
            )
        completed.append(item)

    return {
        "tool": "plan_write",
        "goal": (goal or "").strip()[:MAX_PLAN_STEP_CHARS],
        "steps": steps,
        "total_steps": len(steps),
        "completed_steps": sorted(set(completed)),
        # Everything starts pending; the loop flips one to `done` as it goes, so a
        # resumed run can report how far it actually got rather than claiming the
        # whole plan was executed.
        "status": "pending_approval",
    }


def _memory_read_notes(args: dict[str, Any], _root: Any) -> dict[str, Any]:
    try:
        payload = chat_store.get_memory(args.get("scope"))
    except ValueError as error:
        raise AgentToolError(str(error)) from error
    return {
        "tool": "memory_read_notes",
        "scope": payload["scope"],
        # 1 起始的序号是 memory_remove_note 的句柄，必须在这里写明，否则模型
        # 只能靠猜。
        "entries": [
            {"index": position, "text": entry}
            for position, entry in enumerate(payload["entries"], start=1)
        ],
        "revision": payload["revision"],
    }


def _memory_add_note(args: dict[str, Any], _root: Any) -> dict[str, Any]:
    try:
        payload = chat_store.append_memory_note(args.get("scope"), args.get("text"))
    except ValueError as error:
        raise AgentToolError(str(error)) from error
    return {"tool": "memory_add_note", **payload}


def _memory_remove_note(args: dict[str, Any], _root: Any) -> dict[str, Any]:
    index = args.get("index")
    if isinstance(index, str) and index.strip().isdigit():
        index = int(index.strip())
    try:
        payload = chat_store.remove_memory_note(args.get("scope"), index)
    except ValueError as error:
        raise AgentToolError(str(error)) from error
    return {"tool": "memory_remove_note", **payload}


def _knowledge(tool: str) -> Handler:
    """Adapt one knowledge-base tool to the uniform (args, root) signature.

    The module is imported lazily: `kb_tools` pulls in the SQLite knowledge
    store (and, only when `semantic=true`, the embedding service), and the
    dispatch table is imported by nearly every backend module.
    """

    def call(args: dict[str, Any], _root: Any) -> dict[str, Any]:
        from core import kb_tools

        function = {
            "kb_list": kb_tools.list_knowledge,
            "kb_search": kb_tools.search_knowledge,
            "kb_read": kb_tools.read_knowledge,
            "kb_manage": kb_tools.manage_knowledge,
        }[tool]
        try:
            return function(args)
        except kb_tools.KbToolError as error:
            raise AgentToolError(str(error)) from error

    return call


_HANDLERS: dict[str, Handler] = {
    "read_file": _read_only("read_file"),
    "file_glob_search": _read_only("file_glob_search"),
    "grep_search": _read_only("grep_search"),
    "list_directory": _read_only("list_directory"),
    "get_file_info": _read_only("get_file_info"),
    "write_file": _write,
    "edit_file": _edit,
    "create_directory": _create_directory,
    "move_path": _move_path,
    "run_command": _command,
    "sequential_thinking": _sequential_thinking,
    "sub_agent": _sub_agent,
    "plan_write": _plan_write,
    "memory_read_notes": _memory_read_notes,
    "memory_add_note": _memory_add_note,
    "memory_remove_note": _memory_remove_note,
    "kb_list": _knowledge("kb_list"),
    "kb_search": _knowledge("kb_search"),
    "kb_read": _knowledge("kb_read"),
    "kb_manage": _knowledge("kb_manage"),
}

# Risk class per tool, used by the approval card and by the tool list in the UI.
# `write` and `command` always require an explicit approval; `normal` covers reads
# and pure-validation tools (sequential_thinking touches nothing).
RISK_LEVELS: dict[str, str] = {
    "read_file": "normal",
    "file_glob_search": "normal",
    "grep_search": "normal",
    "list_directory": "normal",
    "get_file_info": "normal",
    "write_file": "write",
    "edit_file": "write",
    "create_directory": "write",
    "move_path": "write",
    "run_command": "command",
    "sub_agent": "high",
    "sequential_thinking": "normal",
    # A plan touches nothing on disk; it records an intent the user then approves.
    # Grade it `normal` so `delegate` does not interrupt with a card for every plan
    # revision — the plan gets its own approval step once, not per edit.
    "plan_write": "normal",
    "memory_read_notes": "normal",
    "memory_add_note": "write",
    "memory_remove_note": "write",
    "kb_list": "normal",
    "kb_search": "normal",
    "kb_read": "normal",
    "kb_manage": "write",
    # MCP **resources** are the protocol's second half. They are read-only for the
    # local machine but come from third-party servers, so they ride the same
    # always-approve class as `mcp__*` (the catalog reports them as `command`).
    "mcp_resource_list": "command",
    "mcp_resource_read": "command",
}

WRITE_TOOLS = frozenset({
    "write_file",
    "edit_file",
    "create_directory",
    "move_path",
    "memory_add_note",
    "memory_remove_note",
    "kb_manage",
})


class _GatedNamespaces(frozenset):
    """`COMMAND_TOOLS` 的成员判定同时承认两个动态命名空间。

    **为什么是子类而不是改 `agent_batch.needs_approval`**：`needs_approval` 读的
    就是 ``tool in agent_tools.WRITE_TOOLS / COMMAND_TOOLS`` 这两处成员判定，而
    动态名字（``mcp__*`` / ``tool_*``）不能写进静态集合——它们是数据驱动的。
    让集合自己认识前缀，就把"动态工具也要过批准门"这件事钉在了派发表所在的
    文件里，批次的逻辑一行不用动。

    风险分级侧（`agent_preview`）对动态名字恒评 `high`，所以 `delegate` 档每次
    动态调用都会询问（`tool_permissions.DELEGATE_PROMPT_RISK` 只放行 `high`）。
    """

    def __contains__(self, item: Any) -> bool:
        if super().__contains__(item):
            return True
        from core import mcp_tools, tools_dir

        return (
            mcp_tools.is_mcp_tool(item)
            or mcp_tools.is_resource_tool(item)
            or tools_dir.is_pack_tool(item)
        )


COMMAND_TOOLS = _GatedNamespaces(
    {"run_command", "sub_agent", "mcp_resource_list", "mcp_resource_read"}
)
ALL_AGENT_TOOLS = frozenset(_HANDLERS)

#: Tools whose first argument is a filesystem path that must be resolved against a
#: root. Only these are rebased by `run` at the `full` permission level; the list is
#: explicit so adding a tool cannot silently acquire path semantics.
#: Tools whose confinement is lifted at `full`, all of which take a single `path`
#: argument that the rebase below can rewrite.
#:
#: **This used to be only `read_file`/`write_file`/`edit_file`** (security audit,
#: 2026-12-08), so `full` — documented as "anywhere the account can reach" — still
#: refused `list_directory`, `get_file_info`, `file_glob_search`, `grep_search` and
#: `create_directory` outside the authorized folder. A user who picked `full` to
#: reorganise a directory got a model that could read and write individual files
#: anywhere but could not list, search or create anything.
#:
#: `move_path` is deliberately absent: it takes `source` *and* `destination`, so it
#: needs two rebases and cannot reuse the single-`path` rewrite below.
_PATH_TOOLS = frozenset({
    "read_file",
    "write_file",
    "edit_file",
    "list_directory",
    "get_file_info",
    "file_glob_search",
    "grep_search",
    "create_directory",
})

#: Tools that need **no** authorized folder at all (no filesystem access). The chat
#: execute route consults this instead of grading only by risk, because
#: `memory_add_note` is a `write`-class tool that never touches the disk.
ROOTLESS_TOOLS = frozenset({
    "sequential_thinking",
    # Planning needs no folder: a plan about "what should I do here" is exactly what
    # a read-only exploration produces, and gating it on a root would mean the one
    # tool that adds structure is unavailable precisely when the run is unstructured.
    "plan_write",
    "memory_read_notes",
    "memory_add_note",
    "memory_remove_note",
    "kb_list",
    "kb_search",
    "kb_read",
    # **`kb_manage` is deliberately NOT rootless** (removed 2026-12-08).
    #
    # It read files: `manage_knowledge(action="add", paths=[...])` hands each path
    # to `knowledge_extract.collect_paths`, whose only requirement is that a path
    # be *absolute* — there is no `resolve_inside`, no `path_verdict`, no root
    # comparison anywhere in `kb_tools.py`. Being in this set meant the chat route
    # skipped its "needs an authorized root" check, so at `delegate`/`auto` the
    # model could ingest any absolute path with no approval card
    # (`requires_approval` returns False there because its risk is `write`).
    #
    # Measured end-to-end through the real HTTP route before the fix: a path
    # outside the authorized folder returned 200, and `kb_read` then echoed the
    # contents — including `api_server_key` from `config.json`. That is a silent
    # read of the whole data directory, which is exactly what `auto`'s "still
    # confined to the authorized folder" promise says cannot happen.
    #
    # Keeping it out of this set restores the root requirement; the confinement
    # itself is enforced in `kb_tools.manage_knowledge` via `chat_tools.path_verdict`
    # so that the `full` level still works.
    "mcp_resource_list",
    "mcp_resource_read",
})


def available_tools() -> list[str]:
    return sorted(_HANDLERS)


def run(
    name: Any,
    arguments: dict[str, Any] | None,
    root: Any,
    permission_level: str = "request",
    *,
    bound_mcp_server_ids: list[str] | None = None,
    include_tool_packs: bool = False,
    bound_tool_pack_ids: list[str] | None = None,
    cancel: Any | None = None,
    deadline: float | None = None,
    artifact: Any | None = None,
) -> dict[str, Any]:
    """Invoke one registered tool. Unknown names are refused, never guessed.

    The path tools resolve their target through `chat_tools.resolve_inside`, which
    requires it to sit under `root`. At the `full` permission level that
    confinement is lifted, so this function rebases the root the handler sees:
    the absolute target's parent becomes the root and the argument becomes its
    file name. The handler therefore ends up on exactly the path the preview
    showed, and no handler needs a second notion of "confined".

    Rewriting here rather than adding a parameter to every handler keeps one choke
    point, so a handler cannot disagree with the preview about which path a call
    names — both are decided by `chat_tools.path_verdict`.

    At every level below `full` this is a no-op: `root` is passed through
    untouched.

    The dynamic namespaces (`mcp__*` / `tool_*`) dispatch by prefix before the
    static table is consulted: their existence is decided by the registry/scan
    state, not by this dict. `mcp_tools.execute_mcp_tool` and
    `tools_dir.execute_pack_tool` re-check every gate themselves, so a name that
    arrived stale is refused with a readable error instead of running.
    """
    tool = str(name or "").strip()
    args = arguments if isinstance(arguments, dict) else {}
    handler = _HANDLERS.get(tool)
    if handler is None:
        # **The network pair is declared conditionally, not statically listed**
        # (`web_fetch.gate_reason`). The unified agent loop still dispatches every
        # call through this function, so this branch is the executor the model's
        # `web_search` / `web_fetch` calls need. Without it every call failed with
        # `unknown tool: web_fetch` while the declaration and preview looked fine.
        # `web_tools.execute` re-checks the config gate before any outbound request.
        if tool in tool_permissions.NETWORK_TOOLS:
            from core import web_tools

            try:
                return web_tools.execute(tool, args)
            except web_tools.WebToolError as error:
                raise AgentToolError(str(error)) from error
        # 静态表没有的名字先试动态命名空间，再拒绝：一个恰好以 `tool_` 开头的
        # 未来静态工具不会被这里抢走（上面已经命中了）。
        from core import mcp_tools

        if tool.startswith("mcp__"):
            # **Re-check the run's binding here, not only at declaration time**
            # (2026-11-29 audit H3). The declaration filter stops "the model calls
            # what it was offered"; it cannot stop a model that was talked into
            # naming a server it was never bound to. `bound_mcp_server_ids` is
            # `None` for callers that already enforced their own binding.
            return mcp_tools.execute_mcp_tool(
                tool, args, bound_server_ids=bound_mcp_server_ids
            )
        if mcp_tools.is_resource_tool(tool):
            # MCP resources share the MCP dispatch (one guarded executor, one
            # global gate, one binding re-check) but carry static names because
            # they are protocol-level operations, not per-server tools.
            return mcp_tools.execute_mcp_tool(
                tool, args, bound_server_ids=bound_mcp_server_ids
            )
        if tool.startswith("tool_"):
            from core import tools_dir

            if not include_tool_packs:
                raise AgentToolError(
                    f"tool {tool!r} is not enabled for this run"
                )
            return tools_dir.execute_pack_tool(
                tool, bound_pack_ids=bound_tool_pack_ids
            )
        raise AgentToolError("unknown tool: " + tool)

    # **`kb_manage` names arbitrary absolute paths, so it is confined here.**
    #
    # It used to be in `ROOTLESS_TOOLS`, which meant the chat route skipped its
    # "needs an authorized root" check entirely, and `kb_tools.manage_knowledge`
    # forwards `paths` straight to `knowledge_extract.collect_paths` — whose only
    # requirement is that a path be absolute. Measured end-to-end through the HTTP
    # route (2026-12-08): `action=add, paths=["<DATA_DIR>/config.json"]` returned
    # 200 with no approval card at `delegate` or `auto`, and `kb_read` then echoed
    # `api_server_key`. That is a silent read of the entire data directory.
    #
    # The check lives in `run()` rather than in `kb_tools` because this is the one
    # place that has both the authorized root and the permission level; at `full`
    # the confinement is intentionally lifted (AGENTS §2.37), and UNC stays refused
    # at every level because it is an outbound connection.
    if tool == "kb_manage":
        raw_paths = args.get("paths")
        if isinstance(raw_paths, list):
            confined = tool_permissions.confines_to_root(permission_level)
            for raw in raw_paths:
                if not isinstance(raw, str) or not raw.strip():
                    continue
                if chat_tools.is_unc_spelling(raw):
                    raise AgentToolError("UNC paths are not allowed")
                verdict = chat_tools.path_verdict(root, raw, confined=confined)
                if not verdict.get("ok"):
                    raise AgentToolError(
                        "knowledge source path refused: "
                        + str(verdict.get("reason") or "outside-root")
                    )

    if tool in _PATH_TOOLS and not tool_permissions.confines_to_root(permission_level):
        raw = args.get("path")
        if isinstance(raw, str) and raw.strip():
            # Same refusal the preview makes, through the same helper: a UNC share
            # is an outbound connection, not "elsewhere on this disk". The prefix
            # check alone missed mixed-separator spellings such as `/\server\x`,
            # which Windows normalizes to a share (measured 2026-11-27).
            if chat_tools.is_unc_spelling(raw):
                raise AgentToolError("UNC paths are not allowed")
            # Resolve through `path_verdict` rather than `Path(raw).resolve()`:
            # the latter resolves a *relative* path against the backend's current
            # directory (the user-writable install folder), which is the hijack
            # surface §2.1 protects. `path_verdict` anchors a relative path to the
            # authorized folder and only lets an absolute one escape — exactly what
            # the `full` level means, and exactly what the preview shows.
            verdict = chat_tools.path_verdict(root, raw, confined=False)
            if not verdict.get("ok"):
                raise AgentToolError(
                    str(verdict.get("reason") or "the path was rejected")
                )
            absolute = Path(str(verdict["path"]))
            args = {**args, "path": absolute.name}
            root = absolute.parent
            result = handler(args, root)
            # The handlers report a path **relative to the root they were given**,
            # which is `note.txt` after the rebase — so a transcript would name a
            # file that exists nowhere the user can find. Every level above `full`
            # reports root-relative paths because the root is the authorized folder
            # and the relative form is the useful one. Here the caller named an
            # absolute path, so the honest report is that absolute path.
            if isinstance(result, dict) and "path" in result:
                result = {**result, "path": str(absolute)}
            return result

    if tool == "move_path":
        return _move_path_confined(
            args,
            root,
            confined=tool_permissions.confines_to_root(permission_level),
        )

    if tool == "run_command":
        # The command handler needs the level for one thing only: how a `cwd` is
        # resolved. `full` must resolve it exactly as `agent_preview` does, or the
        # approval card and the real process disagree about where the command runs
        # (measured 2026-11-27).
        #
        # **The cancel flag must be forwarded** (audit M14, 2026-11-29).
        # `run_command` has supported cancellation since it was written, and the only
        # production caller never passed it: pressing Stop reported the run as
        # cancelled while the process kept writing files until its own timeout (up
        # to 300 s). A test that calls `run_command` directly and passes the flag by
        # hand stays green through that, which is why it went unnoticed.
        return _command_confined(
            args,
            root,
            confined=tool_permissions.confines_to_root(permission_level),
            cancel=cancel,
            deadline=deadline,
            artifact=artifact,
            # Only `auto` shows no card at all. `request`/`delegate` display the
            # full argv, so a program outside the folder is something the user
            # approved on sight (audit 2.2, 2026-12-08).
            program_confined=(tool_permissions.normalize(permission_level) == "auto"),
        )

    return handler(args, root)
