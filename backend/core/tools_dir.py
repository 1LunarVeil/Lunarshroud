"""工具目录：``DATA_DIR/tools/*/tool.json`` 里的命令包，扫出来就能跑。

**What this is.** 用户往数据目录的 ``tools/`` 里放一个子目录，带一份
``tool.json``（name / description / command / args / env），启动器扫出来、
用户启用之后，它就变成一个模型可调用的工具 ``tool_<名字>``。这是一条
"不开代码就能加工具"的通道，与 MCP 平行：MCP 是协议服务器，工具包是
**一条固定命令**。

三条刻意的设计决定：

1. **``enabled`` 状态不在 manifest 里。** ``tool.json`` 是用户手写的文件，
   启用/停用是启动器里的一个开关动作——写回 manifest 意味着启动器要改用户
   的文件（覆盖手写内容、坏掉 diff）。所以启用状态放在旁边的
   ``tools-state.json``（原子写），manifest 永不被本模块修改。

2. **每个包暴露**一个**不接受模型参数的工具。** ``command`` 与 ``args`` 完全由
   manifest 固定，模型只能"调用它"，不能"调用它并带参数"。理由：模型提供的
   argv 是命令注入的第一个来源，而工具包的定位是"用户封装好的常用命令"
   （比如"用 ffmpeg 转这段音频"）——参数化是以后在 manifest 里声明
   ``input`` 模板的事，不是让模型直接拼 argv 的事。

3. **执行时复检，不信任扫描缓存。** 扫描时 ``which_on_path`` 解析过一次命令，
   但 PATH 会变、文件会被删、manifest 是手编的——执行路径重新解析
   （``which_on_path`` 拒绝相对 PATH 项、永不命中 CWD，AGENTS §2.1/§2.37④），
   解析不出来就拒绝。子进程环境先 ``minimal_child_env()``（= ``sanitized_child_env()``
   的允许清单收紧版，2026-11-23 实测继承环境会把 ``OPENAI_API_KEY`` 泄进工具
   结果），再叠 manifest 的 ``env``——用户配置的值赢。

风险分级：`high`（第三条理由同 ``mcp_tools``——行为不可知的第三方代码），
所以 `delegate` 档每次都询问；输出与时长上限直接引用
``agent_commands`` 的常量（300 s / 64 KB），两处定义漂移就会让"工具包能做的事
超过 run_command 能做的事"。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import config as _config

from core import agent_commands, agent_kill
from core.atomic_json import atomic_write_json
from core.server_probe import which_on_path

PACKS_DIRNAME = "tools"
STATE_FILENAME = "tools-state.json"

WIRE_PREFIX = "tool_"
MAX_WIRE_NAME_CHARS = 63
MAX_PACK_NAME_CHARS = 80
MAX_PACK_DESCRIPTION_CHARS = 500
MAX_PACK_ARGS = 32
MAX_PACK_ARG_CHARS = 2048
MAX_PACK_ENV_ENTRIES = 32
MAX_PACK_ENV_VALUE_CHARS = 4096

_SLUG_OK_RE = re.compile(r"[^A-Za-z0-9_-]+")
_SLUG_DASHES_RE = re.compile(r"-{2,}")

# 一个包的错误信息是展示给用户的，不是日志行。
MAX_PACK_ERROR_CHARS = 400


class ToolPackError(Exception):
    """工具包扫描/启用/执行的可读失败原因。"""


def packs_root() -> Path:
    return Path(_config.DATA_DIR) / PACKS_DIRNAME


def dir_path() -> str:
    """产品工具目录（UI 的"打开目录"按钮与目录页头部都要用）。"""
    return str(packs_root())


# ---------------------------------------------------------------------------
# 随产品附带的工具包（seeded packs）
# ---------------------------------------------------------------------------
#
# 产品应该**自带一批可用工具**，而不是让用户面对一个空目录。仓库里的
# ``backend/tool_packs/<id>/tool.json`` 是随包发布的种子；首次打开工具页 /
# 扫描时把它们复制进 ``DATA_DIR/tools``。
#
# 只补缺失的目录、绝不覆盖已有目录：用户改过的 manifest（或自己写的同名包）
# 永远赢。复制是本地文件操作，不 spawn、不联网。
SHIPPED_PACKS_DIRNAME = "tool_packs"

_SEED_LOCK = threading.Lock()


def shipped_packs_root() -> Path | None:
    """种子目录的候选位置（源码模式与 PyInstaller onedir 都能找到）。"""
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(str(meipass)) / SHIPPED_PACKS_DIRNAME)
    candidates.append(Path(_config.BACKEND_DIR) / SHIPPED_PACKS_DIRNAME)
    candidates.append(Path(_config.PROJECT_ROOT) / "backend" / SHIPPED_PACKS_DIRNAME)
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return None


def ensure_shipped_packs() -> int:
    """把种子包复制进 ``DATA_DIR/tools``；返回本次新增的包数量。

    幂等：已存在的目录一律跳过（`tool.json` 是用户可编辑的文件，播种不能
    覆盖它）。种子目录不存在（例如裁剪过的打包产物）时安静返回 0——工具目录
    仍可用，只是没有预装包，这是可降级的。
    """
    source = shipped_packs_root()
    if source is None:
        return 0
    with _SEED_LOCK:
        target = packs_root()
        copied = 0
        try:
            target.mkdir(parents=True, exist_ok=True)
            for pack_dir in sorted(source.iterdir()):
                if not pack_dir.is_dir():
                    continue
                destination = target / pack_dir.name
                if destination.exists():
                    continue
                shutil.copytree(pack_dir, destination)
                copied += 1
        except OSError:
            # 数据目录不可写是启动期就存在的大问题，由其它健康检查报告；
            # 播种失败不该让工具页 500。
            return copied
        return copied


def _slugify(text: Any) -> str:
    cleaned = _SLUG_DASHES_RE.sub("-", _SLUG_OK_RE.sub("-", str(text or "").strip()))
    return cleaned.strip("-_")[:40]


def pack_wire_name(name: Any) -> str:
    slug = _slugify(name) or "pack"
    return (WIRE_PREFIX + slug)[:MAX_WIRE_NAME_CHARS - 3]


def is_pack_tool(name: Any) -> bool:
    text = str(name or "")
    return text.startswith(WIRE_PREFIX) and len(text) > len(WIRE_PREFIX)


# ---------------------------------------------------------------------------
# 启用状态（side file）。
# ---------------------------------------------------------------------------

_STATE_LOCK = threading.Lock()


def _state_path() -> Path:
    return Path(_config.DATA_DIR) / STATE_FILENAME


def _read_state() -> dict[str, bool]:
    try:
        raw = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        # 手编坏的状态文件按"全部停用"处理：重新启用是两次点击，误启用一个
        # 损坏的包是一次任意命令执行。
        return {}
    enabled = raw.get("enabled") if isinstance(raw, dict) else None
    if not isinstance(enabled, dict):
        return {}
    return {str(key): bool(value) for key, value in enabled.items()}


def _write_state(enabled: dict[str, bool]) -> None:
    with _STATE_LOCK:
        atomic_write_json(_state_path(), {"version": 1, "enabled": enabled})


# ---------------------------------------------------------------------------
# 扫描与校验。
# ---------------------------------------------------------------------------


def _read_manifest(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError) as error:
        raise ToolPackError(f"tool.json 无法读取: {error}") from error
    if not isinstance(raw, dict):
        raise ToolPackError("tool.json 必须是一个对象")
    return raw


def _scan_one(pack_dir: Path) -> dict[str, Any]:
    """校验一个包目录，返回 catalog 形状的 dict；结构问题变成 ``error`` 字段。"""
    pack: dict[str, Any] = {
        "id": pack_dir.name,
        "name": pack_dir.name,
        "description": "",
        "command": "",
        "args": [],
        "enabled": False,
        "error": None,
        "command_display": "",
        "path": str(pack_dir),
    }
    manifest_path = pack_dir / "tool.json"
    if not manifest_path.is_file():
        pack["error"] = "目录里没有 tool.json"
        return pack
    try:
        raw = _read_manifest(manifest_path)
        name = str(raw.get("name") or "").strip()
        if not name:
            raise ToolPackError("name 必须是非空字符串")
        if len(name) > MAX_PACK_NAME_CHARS:
            raise ToolPackError(f"name 最多 {MAX_PACK_NAME_CHARS} 个字符")
        description = str(raw.get("description") or "").strip()
        if len(description) > MAX_PACK_DESCRIPTION_CHARS:
            raise ToolPackError(f"description 最多 {MAX_PACK_DESCRIPTION_CHARS} 个字符")
        command = str(raw.get("command") or "").strip()
        if not command:
            raise ToolPackError("command 必须是非空字符串")
        if len(command) > 4096:
            raise ToolPackError("command 太长")
        args_raw = raw.get("args")
        args: list[str] = []
        if args_raw is not None:
            if not isinstance(args_raw, list):
                raise ToolPackError("args 必须是字符串数组")
            for item in args_raw:
                if not isinstance(item, str):
                    raise ToolPackError("args 必须是字符串数组")
                if len(item) > MAX_PACK_ARG_CHARS:
                    raise ToolPackError("args 里有一项太长")
                args.append(item)
            if len(args) > MAX_PACK_ARGS:
                raise ToolPackError(f"args 最多 {MAX_PACK_ARGS} 项")
        env_raw = raw.get("env")
        env: dict[str, str] = {}
        if env_raw is not None:
            if not isinstance(env_raw, dict):
                raise ToolPackError("env 必须是字符串到字符串的对象")
            for key, value in env_raw.items():
                key_text = str(key)
                if not key_text.strip():
                    raise ToolPackError("env 的键不能为空")
                if isinstance(value, str):
                    env[key_text] = value
                elif isinstance(value, bool):
                    env[key_text] = "true" if value else "false"
                elif isinstance(value, (int, float)):
                    env[key_text] = str(value)
                else:
                    raise ToolPackError("env 的值必须是字符串")
                if len(env[key_text]) > MAX_PACK_ENV_VALUE_CHARS:
                    raise ToolPackError("env 的某个值太长")
            if len(env) > MAX_PACK_ENV_ENTRIES:
                raise ToolPackError(f"env 最多 {MAX_PACK_ENV_ENTRIES} 项")
        resolved = _resolve_command(command)
        pack.update(
            name=name,
            description=description,
            command=command,
            args=args,
            command_display=" ".join([command, *args]).strip(),
        )
        pack["resolved_command"] = resolved
        pack["env"] = env
    except ToolPackError as error:
        pack["error"] = str(error)[:MAX_PACK_ERROR_CHARS]
        # 错误包的 env 不进任何响应。
        pack["env"] = {}
    return pack


def _resolve_command(raw: str) -> str:
    """``argv[0]`` 的绝对解析；解析不出来就是可读错误，绝不退回裸名。

    **`.bat` / `.cmd` 一律拒绝**（2026-12-08 安全审计）：`CreateProcess` 会把这类
    镜像交给 `cmd.exe`，于是 manifest 里配置的 ``args`` 变成 shell 语法——实测一个
    只 ``echo %1`` 的批处理能从**参数里**的 payload 创建出文件。工具包的契约是
    "命令与参数完全由 manifest 固定、模型不能提供 argv"，而 shell 化让参数里的
    `%VAR%` 变成了代码。复用 `agent_commands` 的同一张表，不另建一份。
    """
    text = str(raw or "").strip()
    import os

    from core import agent_commands

    if os.path.isabs(text):
        if not os.path.isfile(text):
            raise ToolPackError("command 指向的文件不存在: " + text)
        agent_commands.assert_executable_image(text, error=ToolPackError)
        return text
    resolved = which_on_path(text)
    if resolved is None:
        raise ToolPackError(
            "无法按裸名运行 " + text + "（不在 PATH 上）；请写绝对路径"
        )
    agent_commands.assert_executable_image(resolved, error=ToolPackError)
    return resolved


def list_packs() -> list[dict[str, Any]]:
    """扫描工具目录，返回全部包（含错误包与未启用的包）。

    ``enabled`` = 状态文件里的开关 **且** 包没有扫描错误——错误包永远不可能被
    启用，所以即使状态文件里残留 True，这里也按停用呈现。
    """
    root = packs_root()
    state = _read_state()
    packs: list[dict[str, Any]] = []
    if not root.is_dir():
        return packs
    try:
        directories = sorted(
            (entry for entry in root.iterdir() if entry.is_dir()),
            key=lambda item: item.name.lower(),
        )
    except OSError:
        return packs
    for pack_dir in directories:
        pack = _scan_one(pack_dir)
        pack["enabled"] = bool(state.get(pack["id"])) and not pack["error"]
        packs.append(pack)
    return packs


def _pack_or_none(pack_id: str) -> dict[str, Any] | None:
    for pack in list_packs():
        if pack["id"] == pack_id:
            return pack
    return None


def set_pack_enabled(pack_id: str, enabled: bool) -> dict[str, Any]:
    """设置一个包的启用开关。错误的包**拒绝启用**（可读的 ValueError）。"""
    pack = _pack_or_none(str(pack_id or ""))
    if pack is None:
        raise ValueError(f"unknown tool pack: {pack_id}")
    if enabled and pack.get("error"):
        raise ValueError(f"cannot enable a pack with errors: {pack['error']}")
    state = _read_state()
    state[pack["id"]] = bool(enabled)
    _write_state(state)
    pack["enabled"] = bool(enabled)
    return pack


def _enabled_packs() -> list[dict[str, Any]]:
    return [pack for pack in list_packs() if pack["enabled"]]


def _build_index() -> dict[str, dict[str, Any]]:
    """wire 名 → 包的全局索引，消解同名冲突（理由同 ``mcp_tools``）。"""
    index: dict[str, dict[str, Any]] = {}
    used: set[str] = set()
    for pack in _enabled_packs():
        wire = pack_wire_name(pack["name"])
        candidate = wire
        serial = 2
        while candidate in used:
            candidate = f"{wire}-{serial}"
            serial += 1
        used.add(candidate)
        index[candidate] = pack
    return index


def pack_tool_declarations(
    pack_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """已启用包的工具声明。参数恒为空 object（docstring 第 2 条）。

    ``pack_ids`` 为 None 时保持历史行为（全部已启用包）；给出列表时只返回
    包 id（或 wire 名）在列表中的包，供按会话显式绑定工具包使用。
    """
    selected = (
        {str(item) for item in pack_ids if str(item).strip()}
        if pack_ids is not None
        else None
    )
    declarations: list[dict[str, Any]] = []
    for wire, pack in _build_index().items():
        if selected is not None and pack["id"] not in selected and wire not in selected:
            continue
        description = str(pack.get("description") or "").strip()
        declarations.append(
            {
                "type": "function",
                "function": {
                    "name": wire,
                    "description": (
                        f"[工具包:{pack['name']}] {description[:MAX_PACK_DESCRIPTION_CHARS]}"
                        or f"[工具包:{pack['name']}] 运行用户配置好的固定命令。"
                    ),
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        )
    return declarations


# ---------------------------------------------------------------------------
# 执行。
# ---------------------------------------------------------------------------


def execute_pack_tool(
    wire_name: Any,
    timeout_seconds: Any = None,
    *,
    bound_pack_ids: list[str] | None = None,
) -> dict[str, Any]:
    """运行一个已启用包的固定命令。返回结构与 ``agent_commands.run_command`` 对齐。

    执行边界逐条复检（docstring 第 3 条）：包仍然启用、命令此刻仍可解析、
    环境走允许清单。任何一条不过都是可读错误。

    ``bound_pack_ids`` 是本次运行被授权的包集合（id 或 wire 名）。``None`` 表示
    调用方已经做过绑定校验（例如直接使用工具目录的调用者）；显式列表则要求包
    必须在列表内。声明表过滤只是"模型看到的列表"，模型可能被诱导说出一个本 run
    没有授权的包名，所以派发点必须再次核对（与 MCP 的 ``bound_server_ids`` 同理）。
    """
    name = str(wire_name or "").strip()
    if not is_pack_tool(name):
        raise ToolPackError("not a tool-pack name: " + name)
    index = _build_index()
    pack = index.get(name)
    if pack is None:
        raise ToolPackError("unknown tool pack: " + name)
    if bound_pack_ids is not None:
        allowed = {str(item) for item in bound_pack_ids}
        if name not in allowed and str(pack.get("id")) not in allowed:
            raise ToolPackError(
                f"tool {name!r} is not enabled for this run"
            )
    # 执行时重解析（扫描缓存没有"现在 PATH 长什么样"的时效性）。
    try:
        program = _resolve_command(pack["command"])
    except ToolPackError as error:
        raise ToolPackError(f"工具包 {pack['name']} 的命令无法解析: {error}") from error

    budget = agent_commands.MAX_COMMAND_SECONDS
    if timeout_seconds is not None:
        try:
            requested = int(timeout_seconds)
        except (TypeError, ValueError) as error:
            raise ToolPackError("timeout_seconds must be an integer") from error
        if requested <= 0:
            raise ToolPackError("timeout_seconds must be positive")
        budget = min(requested, agent_commands.MAX_COMMAND_SECONDS)

    # ``minimal_child_env`` 内部先过 ``sanitized_child_env``（§2.4），再按允许清单
    # 收紧；manifest 的 env 叠在最上层，用户配置的值赢。
    child_env = agent_commands.minimal_child_env()
    for key, value in (pack.get("env") or {}).items():
        child_env[str(key)] = str(value)

    workdir = str(packs_root() / pack["id"])
    argv = [program, *[str(item) for item in (pack.get("args") or [])]]
    try:
        process = subprocess.Popen(  # noqa: S603 - argv 列表、shell=False、允许清单环境
            argv,
            cwd=workdir,
            env=child_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError as error:
        raise ToolPackError("command not found: " + program) from error
    except OSError as error:
        raise ToolPackError("could not start pack command: " + str(error)) from error

    out_reader = agent_commands._BoundedReader(  # noqa: SLF001 - 同一预算的一份实现
        process.stdout, agent_commands.MAX_COMMAND_OUTPUT_BYTES
    )
    err_reader = agent_commands._BoundedReader(  # noqa: SLF001
        process.stderr, agent_commands.MAX_COMMAND_OUTPUT_BYTES
    )
    out_reader.start()
    err_reader.start()

    started = time.monotonic()
    timed_out = False
    while process.poll() is None:
        if time.monotonic() - started > budget:
            timed_out = True
            agent_kill.kill_process_tree(process.pid)
            break
        time.sleep(0.05)
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        agent_kill.kill_process_tree(process.pid)
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
    out_reader.join(timeout=2)
    err_reader.join(timeout=2)
    stdout_bytes, out_truncated = out_reader.snapshot()
    stderr_bytes, err_truncated = err_reader.snapshot()
    for reader, stream in ((out_reader, process.stdout), (err_reader, process.stderr)):
        # 读线程还活着时不得从本线程 close（管道 IO 锁互等，见 _BoundedReader）；
        # 正常情况下它已在 finally 里自行关闭。
        if stream is not None and not reader.is_alive():
            try:
                stream.close()
            except OSError:
                pass
    stdout = stdout_bytes.decode("utf-8", "replace")
    stderr = stderr_bytes.decode("utf-8", "replace")
    if out_truncated:
        stdout += f"\n[output truncated at {agent_commands.MAX_COMMAND_OUTPUT_BYTES} bytes]"
    if err_truncated:
        stderr += f"\n[output truncated at {agent_commands.MAX_COMMAND_OUTPUT_BYTES} bytes]"
    return {
        "tool": name,
        "pack": pack["name"],
        "argv": argv,
        "cwd": workdir,
        "exit_code": None if timed_out else process.returncode,
        "timed_out": timed_out,
        "stdout": stdout,
        "stderr": stderr,
        "truncated": out_truncated or err_truncated,
    }
