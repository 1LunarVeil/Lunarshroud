"""Pre-approval preview: what would this tool call touch, and how risky is that?

The approval card renders this verbatim. A prompt that only says "allow
run_command" gives the user nothing to judge, so the resolved path, the full argv,
the working directory and a coarse risk level are all included. AGENTS §2.3's "a
capability is not an escalation hatch" lands here: the actual arguments are laid
out before the decision, not after.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from core import agent_commands, agent_writes, chat_tools, tool_permissions

# Bounds an edit preview so a large file does not bloat the approval payload that
# travels over the event stream and is stored with the message.
PREVIEW_CHARS = 400


class PreviewError(Exception):
    """The call cannot be described, which also means it must not be approved."""


def _root(root: Any) -> Path:
    try:
        return chat_tools._normalize_root(root)  # noqa: SLF001 - one sandbox
    except chat_tools.ToolError as error:
        raise PreviewError(str(error)) from error


def _preview_text(value: Any) -> str:
    text = "" if value is None else str(value)
    if len(text) <= PREVIEW_CHARS:
        return text
    return text[:PREVIEW_CHARS] + " … (" + str(len(text) - PREVIEW_CHARS) + " more characters)"


def _path_plan(
    name: str, args: dict[str, Any], base: Path, *, confined: bool = True
) -> dict[str, Any]:
    """
    ``confined=False`` (the `full` permission level) resolves the path but does not
    require it to sit inside `base`. Absolute paths become legal here and nowhere
    else.

    Note what is *still* enforced: the value is resolved through
    `path_verdict`, so a symlink/junction is followed to its real target and the
    risk classification (`target_risk`) still considers whether the target is
    executable. Lifting the root does not lift "tell the truth about where this
    lands".
    """
    verdict = chat_tools.path_verdict(base, args.get("path"), confined=confined)
    if not verdict.get("ok"):
        raise PreviewError(str(verdict.get("reason") or "path rejected"))
    resolved = str(verdict.get("path") or "")
    plan: dict[str, Any] = {
        "ok": True,
        "path": resolved,
        "summary": resolved,
        "risk": "normal" if name == "read_file" else agent_writes.target_risk(resolved),
    }
    if name == "write_file":
        # **The card must show what would be written.** Measured in the 2026-11-23
        # audit: it showed only a byte count, so "write 4.1 KB to notes.txt" was the
        # whole story — a model could stage any content, including a script, and the
        # human approved a number. The first PREVIEW_CHARS come from the actual
        # content, clearly marked as elided when longer, like the edit preview.
        content = args.get("content")
        if isinstance(content, str):
            plan["bytes"] = len(content.encode("utf-8"))
            plan["content"] = _preview_text(content)
            plan["content_chars"] = len(content)
    if name == "edit_file":
        plan["replace_all"] = bool(args.get("replace_all", False))
        plan["preview"] = {
            "old": _preview_text(args.get("old_text")),
            "new": _preview_text(args.get("new_text")),
        }
    return plan


def _search_plan(name: str, args: dict[str, Any], base: Path) -> dict[str, Any]:
    verdict = chat_tools.search_root_verdict(base, args.get("path"))
    if not verdict.get("ok"):
        raise PreviewError(str(verdict.get("reason") or "path rejected"))
    resolved = str(verdict.get("path") or "")
    if name == "grep_search":
        needle_arg, _filter = chat_tools.resolve_grep_args(args)
        needle = str(needle_arg or "").strip()
        if not needle:
            raise PreviewError("query must not be empty")
        if len(needle) > 500:
            raise PreviewError("query is too long")
        if not Path(resolved).is_dir():
            raise PreviewError("search path must be a directory")
    else:
        needle = str(args.get("pattern") or "").strip()
        if not needle:
            raise PreviewError("pattern must not be empty")
        if ".." in needle:
            raise PreviewError("pattern must not contain '..'")
    return {
        "ok": True,
        "path": resolved,
        "summary": resolved + " :: " + needle,
        "risk": "normal",
    }


def _command_plan(
    args: dict[str, Any],
    base: Path,
    *,
    confined: bool = True,
    permission_level: str = "request",
) -> dict[str, Any]:
    argv = args.get("argv")
    if not isinstance(argv, list) or not argv:
        raise PreviewError("argv must be a non-empty list of strings")
    if not all(isinstance(item, str) for item in argv):
        raise PreviewError("every argv element must be a string")

    cwd = args.get("cwd")
    if cwd in (None, ""):
        workdir = str(base)
    elif not confined:
        # `full` lifts the working-directory confinement together with the path
        # confinement: "the model may write anywhere but must run from the
        # authorized folder" is a distinction nobody asked for.
        #
        # Resolution must match `agent_commands._workdir(confined=False)` exactly,
        # or the card and the process disagree. Measured 2026-11-27: a *relative*
        # cwd resolved here against the backend's own directory while execution
        # resolved it against the authorized folder.
        text = str(cwd).strip()
        is_absolute = Path(text).is_absolute() or (len(text) > 1 and text[1] == ":")
        try:
            workdir = str(
                Path(text).resolve(strict=False)
                if is_absolute
                else (base / text).resolve(strict=False)
            )
        except (OSError, RuntimeError) as error:
            raise PreviewError(f"could not resolve cwd: {error}") from error
    else:
        verdict = chat_tools.search_root_verdict(base, cwd)
        if not verdict.get("ok"):
            raise PreviewError(str(verdict.get("reason") or "cwd rejected"))
        workdir = str(verdict.get("path") or base)

    # The program itself is confined too — but only where nothing is shown. An
    # approved card at `request`/`delegate` displays the full argv, so a program
    # outside the folder is a deliberate, visible choice; `auto` shows no card, and
    # that is the level audit 2.2 found running `cmd.exe` unconfined. Sharing
    # `resolve_program` keeps the card and the executor on one rule.
    program_confined = confined and permission_level == "auto"
    if program_confined:
        try:
            agent_commands.resolve_program(
                argv[0], Path(workdir), confined=True, root=base
            )
        except agent_commands.AgentToolError as error:
            raise PreviewError(str(error)) from error

    return {
        "ok": True,
        "argv": argv,
        "cwd": workdir,
        "risk": agent_commands.command_risk(argv, base),
        "summary": " ".join(argv),
    }


def _web_search_plan(args: dict[str, Any]) -> dict[str, Any]:
    """Preview a web search.

    There is no path or argv here — the thing the user is agreeing to is **the
    query text leaving the machine**, so that is the whole preview. Risk is
    `command` because it is an outbound action, not a local read.

    This branch exists because the chat approval card now asks the server for its
    preview (the client used to keep a second copy of this judgement). Without it
    `describe` answered "tool is not available" for `web_search`, which would have
    removed the Allow button from a tool the user can validly approve.
    """
    query = str(args.get("query") or "").strip()
    if not query:
        raise PreviewError("query must not be empty")
    return {
        "ok": True,
        "summary": query[:200],
        "risk": "command",
        "query": query[:500],
    }


def _web_fetch_plan(args: dict[str, Any]) -> dict[str, Any]:
    """Preview a web fetch：批准卡上必须出现**完整 URL**。

    fetch 与 search 同为出站动作，但预览的信息量不同：search 的查询词就是全部
    内容，fetch 的目标主机才是关键（用户要判断"这是不是我希望它去的地方"），
    所以 summary 是 URL 本身，而不是截断的正文占位。
    """
    from core import web_fetch

    url = str(args.get("url") or "").strip()
    if not url:
        raise PreviewError("url must not be empty")
    try:
        web_fetch.validate_url(url)
    except web_fetch.WebFetchError as error:
        raise PreviewError(str(error)) from error
    return {
        "ok": True,
        "summary": url,
        "risk": "command",
        "url": url,
    }


def _directory_plan(name: str, args: dict[str, Any], base: Path) -> dict[str, Any]:
    """`list_directory` / `get_file_info` 的路径预解析。

    两个工具的根语义不同，**必须走不同的 verdict**：`list_directory` 的空串
    表示授权根目录本身（声明显式写明），`get_file_info` 的根没有意义（与
    执行路径 `resolve_inside` 的拒绝一致）。预览与执行在这里不一致的话，
    批准卡会为一个跑不通的调用亮绿灯。
    """
    if name == "list_directory":
        verdict = chat_tools.search_root_verdict(base, args.get("path"))
    else:
        verdict = chat_tools.path_verdict(base, args.get("path"))
    if not verdict.get("ok"):
        raise PreviewError(str(verdict.get("reason") or "path rejected"))
    resolved = str(verdict.get("path") or "")
    return {
        "ok": True,
        "path": resolved,
        "summary": resolved,
        "risk": "normal",
    }


def _create_directory_plan(args: dict[str, Any], base: Path) -> dict[str, Any]:
    verdict = chat_tools.path_verdict(base, args.get("path"))
    if not verdict.get("ok"):
        raise PreviewError(str(verdict.get("reason") or "path rejected"))
    resolved = str(verdict.get("path") or "")
    return {
        "ok": True,
        "path": resolved,
        "summary": resolved,
        "risk": "write",
    }


def _move_path_plan(
    args: dict[str, Any], base: Path, *, confined: bool = True
) -> dict[str, Any]:
    source = chat_tools.path_verdict(base, args.get("source"), confined=confined)
    if not source.get("ok"):
        raise PreviewError("source: " + str(source.get("reason") or "path rejected"))
    destination = chat_tools.path_verdict(
        base, args.get("destination"), confined=confined
    )
    if not destination.get("ok"):
        raise PreviewError(
            "destination: " + str(destination.get("reason") or "path rejected")
        )
    source_path = str(source.get("path") or "")
    destination_path = str(destination.get("path") or "")
    if source_path and Path(source_path) == base:
        raise PreviewError("source: path must not be the root itself")
    if destination_path and Path(destination_path) == base:
        raise PreviewError("destination: path must not be the root itself")
    # The **destination** decides the risk, for the same reason `write_file` grades
    # its target: `a.txt -> run.bat` creates a double-clickable batch file, and a
    # constant `write` made it indistinguishable from renaming a note. At the
    # `delegate` level that meant zero prompts for staging an executable — the exact
    # bypass the suffix table exists to close (audit M13, 2026-11-29).
    #
    # `target_risk` on the destination, not the source: the file that will exist
    # afterwards is what the human is being asked about.
    return {
        "ok": True,
        "source": source_path,
        "destination": destination_path,
        "summary": f"{source_path} -> {destination_path}",
        "risk": agent_writes.target_risk(destination_path),
    }


def _sequential_thinking_plan(args: dict[str, Any]) -> dict[str, Any]:
    thought = str(args.get("thought") or "").strip()
    if not thought:
        raise PreviewError("thought must not be empty")
    return {
        "ok": True,
        "summary": thought[:PREVIEW_CHARS],
        "risk": "normal",
        "thought_number": args.get("thought_number"),
        "total_thoughts": args.get("total_thoughts"),
    }


def _plan_write_plan(args: dict[str, Any]) -> dict[str, Any]:
    """Preview for `plan_write`: show the plan the user is being asked to accept.

    **This branch was missing** (found 2026-12-08), and its absence made plan mode
    unreachable: `describe` raised "tool is not available" for a tool that IS
    declared, `agent_batch` skips any call whose preview is not `ok`, so
    `plan_write` was refused before it could ever record a plan. The contract,
    the `plan` event, `state.set_plan` and the UI card were all implemented and
    all dead. A test that only reconciled *declarations* could not see it —
    `test_every_declared_tool_can_actually_run` checks `available_tools()`, not
    `describe()`, and `describe()` is the gate the loop actually consults.

    The validation deliberately mirrors `agent_tools._plan_write` rule for rule
    (non-empty list, bounded count, concrete steps). A preview that accepts what
    the handler rejects produces a card for a call that then fails; a preview that
    rejects what the handler accepts makes the tool unreachable, which is the
    defect this function exists to fix. `test_plan_write_preview_and_handler_
    agree` pins the two together.

    `risk` is `normal`: recording a plan touches nothing. What stops at `request`
    is the *consent* question, which is `tool_permissions.CONTRACT_TOOLS`'s job —
    orthogonal to risk.
    """
    from core.agent_tools import MAX_PLAN_STEP_CHARS, MAX_PLAN_STEPS

    raw_steps = args.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise PreviewError("steps must be a non-empty list")
    if len(raw_steps) > MAX_PLAN_STEPS:
        raise PreviewError(f"a plan may have at most {MAX_PLAN_STEPS} steps")
    steps: list[str] = []
    for index, item in enumerate(raw_steps):
        if not isinstance(item, str) or not item.strip():
            raise PreviewError(f"step {index + 1} must be a non-empty string")
        text = item.strip()
        if len(text) > MAX_PLAN_STEP_CHARS:
            raise PreviewError(
                f"step {index + 1} is longer than {MAX_PLAN_STEP_CHARS} characters"
            )
        steps.append(text)
    goal = args.get("goal")
    if goal is not None and not isinstance(goal, str):
        raise PreviewError("goal must be a string when provided")
    raw_completed = args.get("completed_steps", [])
    if raw_completed is None:
        raw_completed = []
    if not isinstance(raw_completed, list):
        raise PreviewError("completed_steps must be a list of step numbers")
    completed: list[int] = []
    for item in raw_completed:
        if isinstance(item, bool) or not isinstance(item, int):
            raise PreviewError("completed_steps must contain integer step numbers")
        if item < 1 or item > len(steps):
            raise PreviewError(
                f"completed step {item} is out of range for a {len(steps)}-step plan"
            )
        completed.append(item)

    heading = str(goal or "").strip() or steps[0]
    summary = f"{len(steps)} 步：{heading}"[:PREVIEW_CHARS]
    return {
        "ok": True,
        "summary": summary,
        "risk": "normal",
        "goal": str(goal or "").strip()[:MAX_PLAN_STEP_CHARS],
        "steps": steps,
        "total_steps": len(steps),
        "completed_steps": sorted(set(completed)),
    }


def _sub_agent_plan(args: dict[str, Any]) -> dict[str, Any]:
    task = args.get("task")
    if not isinstance(task, str) or not task.strip():
        raise PreviewError("task must be a non-empty string")
    clean = " ".join(task.split())
    if len(clean) > 2000:
        raise PreviewError("task is longer than 2000 characters")
    return {
        "ok": True,
        "summary": "只读子代理：" + clean[:120],
        "risk": "high",
    }


def _memory_plan(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """记忆工具的预览：用户批准的是"模型写进我记忆里的那句话"。

    记忆与 UI 的记忆面板是**同一份存储**，所以卡上的文本就是将来注入到每次
    请求、并在面板里可见的内容。删除动作显示作用域与序号——序号的含义只能
    结合 memory_read_notes 的输出理解，卡上把作用域写清楚。
    """
    scope = str(args.get("scope") or "personal（缺省）")
    if name == "memory_read_notes":
        return {"ok": True, "summary": f"读取记忆（{scope}）", "risk": "normal", "scope": scope}
    if name == "memory_add_note":
        text = str(args.get("text") or "").strip()
        if not text:
            raise PreviewError("text must not be empty")
        return {
            "ok": True,
            "summary": f"记忆（{scope}）+= {text[:PREVIEW_CHARS]}",
            "risk": "write",
            "scope": scope,
            "text": text[:PREVIEW_CHARS],
        }
    index = args.get("index")
    return {
        "ok": True,
        "summary": f"删除记忆第 {index} 条（{scope}）",
        "risk": "write",
        "scope": scope,
        "index": index,
    }


def _knowledge_plan(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """知识库工具的预览。

    读工具（list/search/read）没有副作用；``kb_manage`` 会改知识库数据，卡片
    必须写出**具体动作与目标**（新建的库名、导入的绝对路径、要删的文档 id），
    这样"逐次批准"才有内容可判。预览不打开数据库、不启动嵌入服务。
    """
    if name == "kb_list":
        base_id = str(args.get("base_id") or "").strip()
        return {
            "ok": True,
            "summary": ("列出知识库文档：" + base_id) if base_id else "列出本地知识库",
            "risk": "normal",
            "base_id": base_id,
        }
    if name == "kb_search":
        query = str(args.get("query") or "").strip()
        if not query:
            raise PreviewError("query must not be empty")
        return {
            "ok": True,
            "summary": "知识库检索：" + query[:PREVIEW_CHARS],
            "risk": "normal",
            "query": query[:500],
            "semantic": bool(args.get("semantic", False)),
        }
    if name == "kb_read":
        base_id = str(args.get("base_id") or "").strip()
        target = str(args.get("document_id") or args.get("path") or "").strip()
        if not base_id:
            raise PreviewError("base_id is required")
        if not target:
            raise PreviewError("document_id or path is required")
        return {
            "ok": True,
            "summary": "读取知识库文档：" + base_id + " / " + target[:PREVIEW_CHARS],
            "risk": "normal",
            "base_id": base_id,
        }
    action = str(args.get("action") or "").strip()
    if action == "create":
        name_value = str(args.get("name") or "").strip()
        if not name_value:
            raise PreviewError("name is required for action=create")
        summary = "新建知识库：" + name_value
    elif action == "add":
        paths = args.get("paths")
        if not isinstance(paths, list) or not paths:
            raise PreviewError("paths must be a non-empty list")
        summary = "导入到知识库 " + str(args.get("base_id") or "") + "：" + "、".join(
            str(item) for item in paths[:5]
        )
    elif action == "delete":
        ids = args.get("document_ids")
        if not isinstance(ids, list) or not ids:
            raise PreviewError("document_ids must be a non-empty list")
        summary = "删除知识库文档：" + "、".join(str(item) for item in ids[:5])
    elif action == "refresh":
        summary = "重建知识库索引：" + str(args.get("base_id") or "")
    else:
        raise PreviewError("action must be one of: add, create, delete, refresh")
    return {
        "ok": True,
        "summary": summary,
        "risk": "write",
        "action": action,
        "base_id": str(args.get("base_id") or ""),
    }


def _resource_plan(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """MCP 资源的预览：服务器、uri（list 则列出范围），风险恒 `high`。

    与 `_mcp_plan` 一样只读参数，不连服务器——批准卡不能因为渲染而 spawn。
    """
    from core import mcp_tools

    if name == mcp_tools.RESOURCE_LIST_TOOL:
        requested = args.get("server_ids")
        scope = "、".join(str(item) for item in requested) if isinstance(requested, list) else "本次运行绑定的服务器"
        return {
            "ok": True,
            "summary": "列出 MCP 资源：" + scope,
            "risk": "high",
            "scope": scope,
        }
    server_id = str(args.get("server_id") or "").strip()
    uri = str(args.get("uri") or "").strip()
    if not server_id:
        raise PreviewError("server_id is required")
    if not uri:
        raise PreviewError("uri is required")
    return {
        "ok": True,
        "summary": "读取 MCP 资源：" + server_id + " · " + uri[:PREVIEW_CHARS],
        "risk": "high",
        "server": server_id,
        "uri": uri[:500],
    }


def _mcp_plan(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """MCP 工具的预览：服务器、真实工具名、参数 JSON——**只读缓存，不起进程**。

    渲染一张批准卡不该有 spawn 一个 MCP 服务器的副作用（`describe_wire` 只读
    缓存；缓存没覆盖到就退回 wire 名本身）。风险恒 `high`（`mcp_tools` 的决定），
    所以 `delegate` 档每次 MCP 调用都会停下来问。
    """
    from core import mcp_tools

    resolved = mcp_tools.describe_wire(name)
    arguments_json = ""
    try:
        import json as _json

        arguments_json = _json.dumps(args, ensure_ascii=False)
    except (TypeError, ValueError):
        arguments_json = str(args)
    arguments_json = arguments_json[:PREVIEW_CHARS]
    if resolved is None:
        summary = f"{name} {arguments_json}".strip()
        server_label = name
        mcp_tool = ""
    else:
        server_label = resolved["server"]
        mcp_tool = str(resolved.get("tool") or "")
        summary = f"{server_label} · {mcp_tool} {arguments_json}".strip()
    return {
        "ok": True,
        "summary": summary,
        "risk": "high",
        "server": server_label,
        # **Both fields are required by `agent_approvals.approval_scope`** (audit
        # 2.1, 2026-12-08). It builds the session allowance from `mcp=<server>/<tool>`
        # plus the `arguments` dict; this preview used to emit neither — `arguments`
        # was a truncated *string* and `mcp_tool` was absent — so every tool on one
        # server shared the scope `mcp=<server>/`, and one "allow for this session"
        # click covered all of them.
        "mcp_tool": mcp_tool,
        # Truncated string for the card, full dict for the scope. `_truncate` on the
        # dict side would change the key per argument length, which is worse than a
        # long key.
        "arguments": dict(args) if isinstance(args, dict) else {},
        "arguments_preview": arguments_json,
    }


def _pack_plan(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """工具包的预览：包名 + 完整命令行（与 run_command 的卡同一信息量）。"""
    from core import tools_dir

    for wire, pack in tools_dir._build_index().items():  # noqa: SLF001 - 展示用索引
        if wire == name:
            return {
                "ok": True,
                "summary": f"{pack['name']}: {pack.get('command_display') or pack['command']}",
                "risk": "high",
                "pack": pack["name"],
            }
    # 不在索引里：包可能刚被停用或删除。预览照样画卡（显示名字），执行时的
    # 复检会用可读错误拒绝。
    return {
        "ok": True,
        "summary": name,
        "risk": "high",
        "pack": name,
    }


def describe(
    name: str,
    arguments: dict[str, Any] | None,
    root: Any,
    permission_level: str = "request",
) -> dict[str, Any]:
    """Describe a call without executing it.

    Returns ``{ok, risk, summary, ...}``. ``ok: false`` means the call is invalid
    or unsafe and the approval UI must not offer it — a rejection reason is
    included so the model can correct itself.

    ``permission_level`` decides **only root confinement**. At ``full`` the path
    tools may name a path outside the authorized folder, which is the defining
    difference between that level and ``auto``. Everything else in this function —
    resolving the real path, classifying risk, resolving a bare executable name,
    refusing a shell — is identical at every level, because those are integrity
    checks rather than trust decisions. See `core/tool_permissions.py`.
    """
    args = arguments if isinstance(arguments, dict) else {}
    confined = tool_permissions.confines_to_root(permission_level)
    try:
        # These tools need no authorized root: web_search/web_fetch touch no local
        # path, sequential_thinking and memory_* touch only the local store, and
        # the dynamic namespaces run where their registry entry says. All are
        # checked before `_root(root)` so a conversation without a tool folder can
        # still preview and approve them.
        if name == "web_search":
            plan = _web_search_plan(args)
        elif name == "web_fetch":
            plan = _web_fetch_plan(args)
        elif name == "sequential_thinking":
            plan = _sequential_thinking_plan(args)
        elif name == "plan_write":
            plan = _plan_write_plan(args)
        elif name == "sub_agent":
            plan = _sub_agent_plan(args)
        elif name in ("memory_read_notes", "memory_add_note", "memory_remove_note"):
            plan = _memory_plan(name, args)
        elif name in ("kb_list", "kb_search", "kb_read", "kb_manage"):
            plan = _knowledge_plan(name, args)
        elif name.startswith("mcp__"):
            plan = _mcp_plan(name, args)
        elif name in ("mcp_resource_list", "mcp_resource_read"):
            plan = _resource_plan(name, args)
        elif name.startswith("tool_"):
            plan = _pack_plan(name, args)
        else:
            base = _root(root)
            if name in ("read_file", "write_file", "edit_file"):
                plan = _path_plan(name, args, base, confined=confined)
            elif name in ("file_glob_search", "grep_search"):
                plan = _search_plan(name, args, base)
            elif name in ("list_directory", "get_file_info"):
                plan = _directory_plan(name, args, base)
            elif name == "create_directory":
                plan = _create_directory_plan(args, base)
            elif name == "move_path":
                plan = _move_path_plan(args, base, confined=confined)
            elif name == "run_command":
                plan = _command_plan(
                    args, base, confined=confined, permission_level=permission_level
                )
            else:
                raise PreviewError("tool is not available")
    except PreviewError as error:
        return {"tool": name, "ok": False, "risk": "normal", "summary": "", "reason": str(error)}
    return {"tool": name, **plan}
