"""全局配置

启动器的全局配置项，含 llama-server.exe 路径、默认模型目录、端口等。
配置持久化到 data/config.json，首次运行时使用默认值自动生成。
"""
from __future__ import annotations

import base64
import json
import logging
import math
import os
import re
import shutil
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

from core.atomic_json import atomic_write_json, cleanup_orphan_tmp_files
from core.shortcuts import DEFAULT_SHORTCUTS

LOGGER = logging.getLogger("lunarshroud.backend.config")


# ========== PyInstaller 检测 ==========

def is_frozen() -> bool:
    """检测是否在 PyInstaller 打包环境中运行"""
    return getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS")


# ========== 路径常量 ==========

def _dir_is_writable(path: Path) -> bool:
    """能否在其中创建/写入一个探针文件（只用于选择用户数据目录）。"""
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".write-probe-{os.getpid()}-{threading.get_ident()}"
        probe.write_text("probe", encoding="utf-8")
        probe.unlink()
        return True
    except OSError as error:
        LOGGER.warning("write probe failed for %s: %s", path, error)
        return False


def _seed_fallback_data_dir(preferred: Path, chosen: Path) -> None:
    """受限环境回退时，把用户已有的配置复制一份，别让界面变空白。

    只做一次：目标已有 config.json 就以目标为准（用户在回退目录里的修改不能
    每次启动被真实 APPDATA 覆盖）。历史库不复制：可能很大、正被占用，而且
    旧的运行记录没有继续写入的意义。
    """
    if not preferred.is_dir() or (chosen / "config.json").exists():
        return
    try:
        source_config = preferred / "config.json"
        if source_config.is_file():
            chosen.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_config, chosen / "config.json")
    except OSError as error:
        LOGGER.warning("could not seed fallback data dir from %s: %s", preferred, error)


def _safe_temp_dir() -> Path | None:
    """``tempfile.gettempdir()``，失败时返回 ``None`` 而不是抛。

    ``gettempdir()`` **会抛** ``FileNotFoundError("No usable temporary
    directory found in [...])``：它在候选目录（``%TEMP%``/``%TMP%``/
    ``/tmp``…）里逐个试写，一个都不可写时直接放弃。这个调用点在
    ``_frozen_data_dir`` 里、而后者在**模块导入期**执行 —— 异常会从
    ``import config`` 冒出去，打包后端在任何日志建立之前就死掉，用户只看到
    "后端进程启动失败"（2026-11-03 实测：把 ``TEMP``/``TMP`` 指向不存在路径
    后，``config.py:93`` 抛 ``FileNotFoundError`` 并终止进程）。

    §2.16 的要求是"可写才用，打不开只能降级"——降级的前提是**不抛**。
    """
    try:
        return Path(tempfile.gettempdir())
    except (OSError, FileNotFoundError):
        return None


DATA_LOCATION_FILE = "data-location.txt"
PORTABLE_MARKER = "portable.txt"
ENV_DATA_DIR = "LUNARSHROUD_DATA_DIR"


def _app_dir() -> Path:
    """Directory the launcher/backend executable lives in.

    In frozen mode this is the extracted portable folder; in source mode it is
    the repository root. Used for the relocation pointer and the portability
    marker, both of which must be found *before* any of the fallbacks.
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _read_location_pointer(app_dir: Path) -> Path | None:
    """Read `<app>/data-location.txt` (one absolute path, optional BOM).

    Written by the migration route. A pointer that is unreadable or not absolute
    is ignored rather than obeyed: this file lives next to a user-writable exe, so
    it is exactly the kind of input an attacker could plant. Obeying it would let
    a planted file redirect the whole data directory — with the databases, the
    API key and the chat history — into a directory of someone else's choosing.
    Only an absolute, writable path is accepted, and the write probe runs on it
    like every other candidate.
    """
    pointer = app_dir / DATA_LOCATION_FILE
    try:
        text = pointer.read_text(encoding="utf-8-sig").strip()
    except OSError:
        return None
    if not text:
        return None
    candidate = Path(text)
    if not candidate.is_absolute():
        LOGGER.warning(
            "%s is not an absolute path; ignoring it (%s)", DATA_LOCATION_FILE, text
        )
        return None
    return candidate


def _portable_data_dir(app_dir: Path) -> Path | None:
    """`<app>/data` **only when** the package carries the portable marker.

    The marker is `portable.txt`, shipped inside the portable zip next to the
    launcher. The zip never contains `data/` (§2.34 excludes build output), so a
    fresh extraction has nothing to detect without the marker.

    **Two places are searched, and that is the point.** In a frozen build the
    backend lives at `<extract>/backend/backend.exe`, so *its* `_app_dir()` is
    `<extract>/backend` while the marker sits at `<extract>/portable.txt`. An
    earlier version only looked beside `backend.exe` and therefore never found it:
    the shell (which checks both levels) put data in `<extract>/data`, the backend
    silently kept using `%LOCALAPPDATA%`, and the two sides disagreed about which
    `config.json` was live. Measured 2026-11-25 on the first real portable launch:
    `<extract>/data/` existed but was empty while the backend served the previous
    install's data.

    **The marker is the only trigger; an existing `<app>/data` is deliberately not
    one.** A source checkout always has `<repo>/data` (the dev data directory), so
    "the directory exists" would make every developer's tree look like a portable
    install — measured 2026-11-24, it made `_frozen_data_dir()` return the
    repository's data directory in tests that expected the %APPDATA% fallback.
    """
    candidates = (app_dir, app_dir.parent)
    for candidate in candidates:
        if (candidate / PORTABLE_MARKER).is_file():
            return candidate / "data"
    return None


class DataDirError(RuntimeError):
    """``LUNARSHROUD_DATA_DIR`` was set but cannot be used.

    Frozen mode has a fallback chain (§2.47): a packaged install must come up
    even when %APPDATA% is unusable. Source mode is the opposite — the repository
    checkout is the default, so an unusable override is a broken explicit
    instruction. Raising a readable error here is what stops a verification run
    from silently writing into the developer's real ``<repo>/data``.
    """


def _source_data_dir() -> Path:
    """``<repo>/data``, unless ``LUNARSHROUD_DATA_DIR`` names a usable directory.

    The variable used to work only in packed mode, so a source-mode verification
    run had no way to redirect storage and wrote into the real ``data/``. Here it
    is honoured as an override, subject to the same "explicit intent only" rule
    as §2.47:

    * unset → ``<repo>/data``, byte-identical to the old behaviour;
    * relative or unwritable → :class:`DataDirError` instead of a silent fallback
      (falling back is exactly the failure that polluted real data);
    * ``data-location.txt`` / ``portable.txt`` are **not** consulted. §2.47 scopes
      them to the frozen layout, and a source checkout always has ``<repo>/data``,
      so "the directory exists" must never become an opt-in.
    """
    override = os.environ.get(ENV_DATA_DIR, "").strip()
    if not override:
        return PROJECT_ROOT / "data"
    candidate = Path(override)
    if not candidate.is_absolute():
        raise DataDirError(
            f"{ENV_DATA_DIR} must be an absolute path, got {override!r}"
        )
    if not _dir_is_writable(candidate):
        raise DataDirError(
            f"{ENV_DATA_DIR} must point at a writable directory, got {candidate}"
        )
    LOGGER.info("data directory overridden to %s", candidate)
    return candidate


def _frozen_data_dir() -> Path:
    """选一个真正可写的用户数据目录，而不是盲目信任 %APPDATA%。

    正常用户机器上第一个候选（%APPDATA%\\LunarShroud）就是历史数据目录；
    但启动器可能被 AI 编程工具的沙箱、受限令牌或异常环境变量启动 —— 那时
    %APPDATA% 可能是只读/不存在的路径。旧实现直接用它，backed 在 lifespan
    里创建日志/历史库失败，uvicorn 以 exit 3 退出，界面上却只剩“后端进程
    启动失败”，用户和我们都拿不到原因。按优先级探测可写性，最后退回 exe
    同目录/系统临时目录，保证后端至少能起来。

    2026-11-24 起多了三条**用户可控**的前置来源，顺序是：环境变量、
    迁移指针、便携标记。它们都在 %APPDATA% 之前，因为用户显式表达过
    “数据要放这里”；但每一个都必须**实测可写**才生效，不可写就落到既有
    候选链 —— §2.16 的保证不因此倒退。
    """
    app_dir = _app_dir()
    candidates: list[Path] = []

    override = os.environ.get(ENV_DATA_DIR, "").strip()
    if override and Path(override).is_absolute():
        candidates.append(Path(override))
    elif override:
        LOGGER.warning("%s is not absolute and was ignored: %r", ENV_DATA_DIR, override)

    pointer = _read_location_pointer(app_dir)
    if pointer is not None:
        candidates.append(pointer)

    portable = _portable_data_dir(app_dir)
    if portable is not None:
        candidates.append(portable)

    appdata = os.environ.get("APPDATA")
    local = os.environ.get("LOCALAPPDATA")
    home = os.path.expanduser("~")
    if appdata:
        candidates.append(Path(appdata) / "LunarShroud")
    if local:
        candidates.append(Path(local) / "LunarShroud")
    if home and home != "~":
        candidates.append(Path(home) / "LunarShroud")
    candidates.append(app_dir / "data")
    temp = _safe_temp_dir()
    if temp is not None:
        candidates.append(temp / "LunarShroud")
    for index, candidate in enumerate(candidates):
        if _dir_is_writable(candidate):
            # Seed only into an explicit override/pointer/portable directory that
            # ended up different from the historical one — the old behaviour of
            # copying config.json between %APPDATA% and a fallback stays intact.
            preferred = Path(appdata) / "LunarShroud" if appdata else None
            if preferred is not None and candidate != preferred and index >= 3:
                LOGGER.warning(
                    "preferred user data dir %s is not writable; using %s",
                    preferred,
                    candidate,
                )
                _seed_fallback_data_dir(preferred, candidate)
            elif index < 3:
                LOGGER.info("data directory overridden to %s", candidate)
            return candidate
    # 走到这里说明连 exe 同目录都不可写。临时目录也可能拿不到（见
    # `_safe_temp_dir`），此时返回 exe 旁的 `data`：它多半也不可写，
    # 但那是启动后 `ensure_dirs()` 能报出的、带路径的具体错误，
    # 比在 import 期直接抛一句 "No usable temporary directory" 可诊断得多。
    if temp is not None:
        return temp / "LunarShroud"
    return Path(sys.executable).resolve().parent / "data"


if is_frozen():
    # ── PyInstaller 打包模式 ──
    # 代码在 sys._MEIPASS（onedir 的 _internal，只读）
    # 运行时数据必须放在用户可写目录，避免安装到 Program Files 后无法写入
    _exe_dir = Path(sys.executable).resolve().parent
    PROJECT_ROOT = _exe_dir
    BACKEND_DIR = _exe_dir
    # 前端由 Tauri 托管，backend 不需要挂载前端静态文件
    FRONTEND_DIR = _exe_dir / "frontend"  # 不存在时跳过挂载
    # 数据目录优先 %APPDATA%/LunarShroud，但必须实测可写（见函数说明）。
    DATA_DIR = _frozen_data_dir()
else:
    # ── 正常 Python 开发模式 ──
    PROJECT_ROOT = Path(__file__).resolve().parent.parent
    BACKEND_DIR = PROJECT_ROOT / "backend"
    # 2.0 的前端是带构建步骤的 React 工程，构建产物在 ui/dist。
    #
    # `LUNARSHROUD_FRONTEND_DIR` 可覆盖（例如只用 Vite dev server、或要指向别的
    # 构建产物）。没有回退目录：1.0 的 `frontend/` 已在 2.0 中移除，指一个不存在
    # 的目录只会让 `resolve_frontend_file` 静默返回 404，而启动器看起来"没有界面"
    # 却没有任何错误信息。所以未构建时**明确报告**该跑哪条命令。
    _env_frontend = os.environ.get("LUNARSHROUD_FRONTEND_DIR", "").strip()
    if _env_frontend:
        FRONTEND_DIR = Path(_env_frontend).expanduser().resolve()
    else:
        FRONTEND_DIR = PROJECT_ROOT / "ui" / "dist"
    DATA_DIR = _source_data_dir()

# 数据子目录（运行时自动创建）
HISTORY_DB = DATA_DIR / "history.db"
CHATS_DB = DATA_DIR / "chats.db"
KNOWLEDGE_DB = DATA_DIR / "knowledge.db"
CONFIG_FILE = DATA_DIR / "config.json"


# ========== 默认配置 ==========

DEFAULT_CONFIG: dict[str, Any] = {
    # 已应用过的"一次性默认值修正"标记（见 `_apply_one_time_default_updates`）。
    # 存成列表而不是布尔：每次新增一条修正就加一个数字，老文件不会因为跑过旧
    # 版本而跳过新修正。**不是用户设置**，设置页不渲染它。
    "_default_migrations": [],
    # llama-server.exe 路径。**默认必须为空**：任何非空默认值都会让一个从未被
    # 用户选定的裸文件名进入解析流程，而解析的第一站是应用目录 —— 打包态下
    # 那就是用户可写的 <安装目录>\backend（NSIS 装在 %LOCALAPPDATA%，便携版更是
    # 用户自己挑的目录），main.py 的预热线程会在每次启动、零交互地执行它。
    # SECURITY_MODEL 声称信任"用户选定的 llama-server.exe"，只有这里留空、
    # 让用户显式选择，那句话才成立。
    "llama_server_path": "",
    # 默认模型扫描目录
    "default_model_dir": "",
    # 启动器自身监听配置
    "launcher_host": "127.0.0.1",
    "launcher_port": 17520,
    # 实例端口分配范围。
    #
    # 起始端口 **9931**，与 llama.cpp 自己改过的新默认值一致：上游把 `--port`
    # 的默认从 8080 改成 9931，理由写在它的帮助里——8080 是开发环境里最常见的
    # 工具端口（代理、调试服务、Docker 面板），模型服务抢到它会让工作环境连不上。
    # 启动器总是显式下发 `--port`（实例身份、健康检查、Chat 都读它），所以这个
    # 起始值就是用户实际会撞上的那一个。
    # 旧值 8080 由 `_default_migrations` 的 marker 3 处理。
    "instance_port_start": 9931,
    "instance_port_end": 10031,
    # On-demand model residency (the launcher's own take on llama-server's router).
    # `resident_max` is how many chat models may stay loaded at once; the least
    # recently used one is unloaded when a new model has to be brought in. 0 disables
    # on-demand loading entirely (the gateway then only talks to running instances).
    "resident_max": 2,
    # Idle unload in seconds. 0 = never unload an idle model (llama.cpp's default).
    "resident_idle_seconds": 900,
    # VRAM headroom kept free before the residency manager agrees to load a model.
    # Deliberately separate from `vram_estimate.fit_verdict`, which only warns:
    # refusing here is a load-time decision, and it must not be able to stop a
    # manual start the user asked for.
    "resident_vram_headroom_gib": 1.0,
    # 启动超时（秒）
    "startup_timeout": 60,
    # 健康探测间隔（毫秒）
    "health_check_interval_ms": 500,
    # 日志环形缓冲区大小（行数）
    "log_buffer_lines": 5000,
    # 实例日志保留天数：启动时与设置页「清理过期日志」只删除
    # ``data/logs/instances`` 下超过该天数的日志文件。0 = 永久保留。
    # 只作用于 logs 目录里的实例日志，绝不触碰配置、数据库或用户资料。
    "log_retention_days": 30,
    # 资源监控采集间隔（秒）
    "monitor_interval_seconds": 5,
    # 资源监控历史保留时长（秒）
    "monitor_history_seconds": 60,
    # 启动历史最大保留条数（超出自动裁剪最旧记录）
    "history_max_records": 1000,
    # 是否将实例日志持久化到 data/logs/instances/
    "persist_instance_logs": True,
    # 启动前检查策略：off 只弹错误；warn 弹错误与警告（警告可继续）；
    # strict 把警告也当阻断项。错误永远阻断，三种策略都不能绕过。
    "launch_guardrail": "warn",
    # 主题：light / dark / system
    "theme": "dark",
    # 界面密度：comfortable（默认）/ compact。compact 只收紧 --space-* 与
    # 控件高度令牌，不改字号与颜色 —— 密度是"同样的字排得更紧"，不是缩小界面。
    "ui_density": "comfortable",
    # 代码块外观。`code_theme` 是闭集：auto 跟随主题，light / dark 显式指定；
    # 只影响 Shiki 的着色主题，不改变页面主题。
    "code_theme": "auto",
    # 行号、自动换行、连字。换行仍可在每个代码块上临时切换，这里是默认值。
    "code_line_numbers": False,
    "code_wrap": False,
    "code_ligatures": True,
    # 关闭窗口时隐藏到托盘（托盘不可用时外壳会忽略）；默认关闭保持旧行为
    "close_to_tray": False,
    # 原生 Chat 里"模型思考过程"面板的默认开合：
    #   auto     流式生成时展开、结束后收起（默认）
    #   expand   始终展开
    #   collapse 始终折叠
    # 用户手动点过某一条之后，那一条以他的选择为准，不再被这个偏好覆盖。
    "chat_reasoning": "auto",
    # 输入框里哪个组合键发送消息：
    #   enter        Enter 发送 / Shift+Enter 换行（默认，与主流一致）
    #   ctrl-enter   Ctrl+Enter 发送 / Enter 换行
    # 存在后端而不是 localStorage：换机器后习惯不该丢（与侧栏宽度同一理由）。
    # 中文/日文输入法合成期间的 Enter 一律不发送，两种取值都如此。
    "chat_send_key": "enter",
    # ---------- 全局快捷键（2.2.1） ----------
    #
    # 除 "输入框发送键"（chat_send_key）之外的全局热键。取值是**
    # `core.shortcuts` 定义的规范写法**（如 `mod+shift+k`）：`mod` = Windows/
    # Linux 的 Ctrl、macOS 的 Cmd，与旧处理里 `ctrlKey || metaKey` 的语义一致。
    # 每个组合必须含 mod 或 alt，否则一个裸字母会在所有输入框里抢按键。
    #
    # 这四个键由后端校验、由前端窗口级处理函数读取（`ui/src/lib/shortcuts.ts`
    # 根据 GET 下发的目录匹配），设置页只负责编辑 —— 只有一份绑定表。
    "shortcut_command_palette": DEFAULT_SHORTCUTS["shortcut_command_palette"],
    "shortcut_toggle_sidebar": DEFAULT_SHORTCUTS["shortcut_toggle_sidebar"],
    "shortcut_model_picker": DEFAULT_SHORTCUTS["shortcut_model_picker"],
    "shortcut_launch_params": DEFAULT_SHORTCUTS["shortcut_launch_params"],
    # 每条回复下方的统计行（tokens · tok/s · 耗时）何时显示：
    #   always  始终显示（默认）
    #   never   不显示
    # 不给"仅悬停"取值：触摸设备没有悬停，那种取值在平板上等价于 never 而没有
    # 说明，这正是"设置看起来生效、实际不生效"的一类。
    "chat_show_stats": "always",
    # 是否在消息旁显示时间戳。
    "chat_show_timestamps": False,
    # ---------- 2.1.1 新增：聊天偏好（对标 Unsloth 的聊天设置分区） ----------
    #
    # 全部存在后端而不是 localStorage，理由与侧栏宽度、发送键一致：习惯不该
    # 因为清 webview 缓存或换机器而丢失。
    #
    # 流式生成中按发送键时做什么：
    #   queue  排队，本轮结束后自动发出（默认 —— 不丢用户刚打的字）
    #   steer  立刻中断当前生成并改用它（"插话"）
    # 不提供"丢弃"：用户按下发送却又被丢掉，是最难解释的一种行为。
    "chat_queue_mode": "queue",
    # 生成时是否自动滚到底。manual = 用户向上读过内容时不再把他拽回底部。
    "chat_auto_scroll": "auto",
    # 统计行何时刷新：live 在流式过程中就跳动，done 只在完成后更新一次。
    # live 会让每一帧都重排，低端机上明显掉帧，所以默认 done。
    "chat_stats_mode": "done",
    # 助手回复是否显示"由哪个模型回答"。多实例/对比场景下这是必需信息。
    "chat_show_model_name": False,
    # 回复是否显示完成时间（与 chat_show_timestamps 的"发送时间"不同）。
    "chat_show_reply_time": False,
    # 工具调用块与思考过程块默认展开策略：collapse / expand / streaming。
    "chat_tool_display": "collapse",
    # 粘贴超过该字符数时自动转成 .txt 附件。0 = 关闭。4000 与主流客户端一致：
    # 再长的代码块贴在输入框里会让它变成一块无法浏览的墙。
    "chat_paste_threshold": 4000,
    # 切换会话时是否共用同一份草稿。关闭时每个会话保留各自的草稿。
    "chat_share_draft": False,
    # 对话列宽度档位：narrow / default / wide / full。
    "chat_width": "default",
    # 输入框在页面中的位置：bottom（默认）/ top。
    "chat_composer_position": "bottom",
    # ---------- 2.2.1 新增：聊天侧全局设置（对标 Unsloth / Cherry Studio） ----------
    #
    # 全局系统提示：每轮对话都由**后端**把它并进首个 system 消息，顺序是
    # 「全局 → 技能/记忆/知识等后端注入 → 会话自己的提示」，所以越靠后越具体、
    # 越晚出现的内容越能覆盖前面的泛化指令。前端不再自行拼一份全局提示，
    # 否则同一段文本会有两个来源。空串 = 不注入。
    "global_system_prompt": "",
    # 每轮最多发送多少条历史消息（含 system 与最后一条用户消息）；0 = 不限。
    # 这是**消息条数**的硬上限，与下面的 token 预算各管一层：条数上限在
    # 计数之前生效，避免 500 条历史先被逐条分词再裁掉。
    "context_max_messages": 0,
    # 裁剪时预留的上下文预算百分比：0 = 用满预算；50 = 历史最多占用预算的一半，
    # 其余留给回复与模板开销。只在超预算时生效，正常对话不会被额外裁剪。
    "context_truncate_percent": 0,
    # 上下文压缩：用**当前实例上的本地模型**（同一个 llama-server）把较早的轮次
    # 总结成一条 system 消息，从而把"丢了什么"从裁剪变成"保留了要点"。
    #
    # 取值语义（2026-12-07 修订）：
    # - `"auto"`（默认）：用当前实例正在服务的那个模型。压缩本来就发生在**这个
    #   实例**上，所以"用哪个模型"唯一正确的答案就是它自己的——要求用户再填一个
    #   名字，等于让一个默认可用的能力在默认状态下永不生效。
    # - 具体模型名：显式指定（同一实例上可能加载了多个模型别名）。
    # - 空串：关闭，只做裁剪。
    #
    # 仍然不内置任何摘要模型、不发起外部请求：压缩是一个发往同一个 llama-server
    # 的普通 completion。
    "context_compress_model": "auto",
    # 历史占用超过预算的这个百分比时触发压缩（1–100）。压缩失败或无可用模型
    # 时降级为普通裁剪，并在响应头里说明原因。
    "context_compress_threshold": 80,
    # 首个流式 token 的等待上限（毫秒）；0 = 不设上限。
    # 触发时返回可读的 504，而不是让界面永远停在"正在生成"。
    "first_token_timeout_ms": 120000,
    # 单个工具结果最多交给模型多少字符（命令 / 工具包 / MCP 统一生效）；
    # 0 = 不限。**进程输出的采集上限仍是 agent_commands.MAX_COMMAND_OUTPUT_BYTES
    # （字节）**，这里只约束"模型能看到多少"，不改变子进程的读写边界。
    "tool_output_max_chars": 20000,
    # 强调色预设名（`data-accent` 属性的取值）。**闭集而不是取色器**：
    # `--accent` 同时用作填充色（上面压白/黑字）和页面上的文字色，两种用途需要
    # 不同的明度（现有蓝色是填充 #2c5fd6、文字 #1f4fc0），一个自由色值无法同时
    # 满足两者。每个预设是一对手工选过、并由 test_ui_tokens.py 逐个重算对比度的
    # 值；加预设必须同时证明它过 AA。
    "accent_preset": "blue",
    # 字体：三个**角色**各自一个族预设 + 一个 px 字号。闭集而不是"任意字体名"
    # ——每个预设是一串含中文字体的回退栈，只写一个拉丁字体名会让中文回退到
    # 不匹配的字形；`custom` 是唯一例外，指向用户导入的那一款（见下面两个键）。
    #
    # 为什么是三个角色而不是一个 `font_preset`：界面标签、对话正文和代码块
    # 的可读性需求不同（正文更需要中文字形与行高，代码需要等宽与连字），
    # 一个值只能让其中一处变好、另两处变差。
    "font_ui": "inter",
    "font_chat": "inter",
    "font_code": "jetbrains",
    "font_size_ui": 15,
    "font_size_chat": 15,
    "font_size_code": 13,
    # 用户导入的字体：family 名 + data URL。只允许 woff2/ttf/otf 且 ≤2 MiB
    # （解码后字节），因为它是 config.json 里的一段 base64，体积直接决定每次
    # 保存/备份/迁移的代价。空 family 表示没有导入字体。
    "font_custom_family": "",
    "font_custom_data": "",
    # 高对比模式：把文本色阶与边框加粗一级。与系统的 `forced-colors` 不是一回事
    # （后者只在 Windows 自身开了高对比时生效），这里允许用户在普通系统设置下
    # 主动要更强的文字与边框。
    "high_contrast": False,
    # 全局 UI 缩放（1.0 = 100%）。存后端而不是只放 localStorage：缩放是
    # 可访问性设置，换机器/清缓存后不该丢。范围与步长见 UI_SCALE_RANGE / STEP。
    "ui_scale": 1.0,
    # 侧栏导航项的自定义顺序（导航 id 列表，如 `["chat", "models"]`）。
    # 空列表 = 用产品默认顺序。存后端而不是只放 localStorage：顺序是用户
    # 配置的资产，重装/换机器后应该还在。
    #
    # 为什么是**完整 id 列表**而不是"权重"：权重表达不了"这两项换个位置"，
    # 而 id 列表天然可读、可手工编辑。代价是必须拒绝重复 id —— 重复项会让
    # 侧栏把同一个入口渲染两次（或跳过某一项），UI 无法自愈。
    "nav_order": [],
    # 原生 Chat 的显示身份。名字是短文本；头像既可以是短文本（emoji/首字母），
    # 也可以是 `data:image/…;base64,…` 图片 —— **不落盘**，避免 CSP 以外的
    # 路径校验与清理问题。图片尺寸在前端裁剪到 128×128、编码后 ≤ 64 KiB，
    # 上限见 CHAT_AVATAR_MAX_BYTES。空串 = 用默认值（前端回落到 i18n 文案
    # 与首字母头像），不是错误。
    "chat_assistant_name": "",
    "chat_user_name": "",
    "chat_assistant_avatar": "",
    "chat_user_avatar": "",
    # 两个侧栏的宽度（像素）。0 = 未设置，前端用各自默认值（见
    # CHAT_SIDEBAR_WIDTH_DEFAULT / CHAT_PANEL_WIDTH_DEFAULT，经
    # `GET /api/system/layout-limits` 下发）。
    # 存后端而不是 localStorage：换机器/清缓存后布局不该丢。
    "chat_sidebar_width": 0,
    "chat_panel_width": 0,
    # Chat 页的整页背景图。data URL，**不落盘**（与头像同一取舍：接真文件通道
    # 要同时解决路径校验、孤儿文件回收与清理，而这里只是一张装饰图）。
    # 前端缩放到 ≤1920×1080 再按 JPEG 0.82 编码，上限见
    # CHAT_BACKGROUND_MAX_BYTES；空串 = 无背景（默认）。
    "chat_background_image": "",
    # ---------- 壁纸（2026-11-29 重做） ----------
    # **可见度**取代了旧的 `chat_background_opacity`。旧键的语义是"主题色遮罩
    # 有多不透明"，于是 0.35 意味着图片只有 65% 可见 —— 但它同时在整窗与仅对话
    # 两条渲染路径上给出两种不同的含义，用户看到的就是"同一张图两种效果"。
    # 新键直接就是"图片有多可见"，与 Unsloth 的 70% 同义。
    "wallpaper_visibility": 70,
    # 对话中的可见度：进入一段有消息的对话后壁纸淡到多少。0 = 对话里不显示
    # （阅读优先），100 = 与首页一样。这是"渐隐至背景"之外的第二层控制。
    #
    # **出厂默认不是 0**（2026-12-06）。默认 `0` 与 `wallpaper_scope: "all"`
    # 自相矛盾：前者说"对话里不画图"，后者说"每个页面都画"。用户实际撞了两次，
    # 而且报成了两个不同的问题——点联网搜索 pìll、启动模型进对话，壁纸都"消失"。
    # 两个操作都只是进入对话态而已。现在默认取主可见度：想隐藏的人把主可见度
    # 调 0 或选 `scope: "new-chat"`，这两个都是界面上读得出来的决定。
    "wallpaper_conversation_visibility": 70,
    # 模糊半径（px）。
    "chat_background_blur": 0,
    # 渐隐至背景：用遮罩把图片顶部与底部淡出，而不是盖一层灰度。
    "wallpaper_fade": True,
    # 图片缩放方式与显示位置，与 CSS `background-size` / `background-position`
    # 一一对应（tile = `background-repeat: repeat`）。
    "wallpaper_fit": "cover",
    "wallpaper_position": "center",
    # 在哪些页面显示：所有页面 / 仅新对话首页 / 仅对话。
    "wallpaper_scope": "all",
    # ---------- 本地 API 服务（OpenAI 兼容网关） ----------
    # 是否开启对外网关。关闭时网关路由一律 503（不是 404：路由确实存在，
    # 只是服务没开，客户端据此能给出"去设置里打开"的提示）。
    #
    # **默认关闭**：开启意味着除启动器之外的程序也能花用户的显卡，
    # 那是一次明确的授权动作，不该在首次启动时静默发生。
    "api_server_enabled": False,
    # 网关监听端口。必须与 launcher_port 不冲突（校验里会拒绝）。
    "api_server_port": 1234,
    # 允许跨域的来源，逗号分隔；空串 = 只允许同源/回环页面。
    # 与 llama-server 的 --cors-origins 是同名概念，但作用在网关自己身上。
    "api_server_cors_origins": "",
    # 网关的访问密钥。**空串 = 拒绝服务**，不是"不校验"：2026-12-04 起空密钥会让
    # 网关拒绝启动、请求一律 503（见 `gateway.require_configured_key`），因为
    # "本机不校验"的旧口径在共享机器上等于没有边界。非空时要求
    # `Authorization: Bearer <key>` 或 `X-Api-Key`。
    # **不给默认值**：任何预置密钥都会变成一份公开的"可用凭据"（与
    # llama_server_path 默认留空同一个理由）。
    "api_server_key": "",
    # 是否把每个经过网关的请求记进请求日志（内存环形缓冲，不落盘）。
    "api_server_log_requests": True,
    # ---------- 开发者模式 ----------
    #
    # 开启后「设置 → 开发者工具」额外显示：Prometheus 指标、实时槽位、原始请求、
    # LoRA 管理、参数覆盖。**默认关闭**：这些能力会暴露内部状态、并允许绕过
    # 常规 UI 的校验，属于诊断用途的一次明确授权，不该在首次启动时静默打开。
    "developer_mode": False,
    # ---------- 可选联网搜索 ----------
    #
    # **联网搜索默认可用**（2026-11-30 修订；2026-12-30 起只读检索默认静默并留痕）。
    #
    # 此前的口径是"用户必须先自建 SearXNG 并填端点"，结果是这个功能开箱即死——
    # 用户的批评是对的："数据保存在本地，不意味着不能从外界获取信息"。产品提供
    # 搜索服务商目录（Bing 通用搜索免密钥 / Wikipedia / DuckDuckGo / SearXNG /
    # Tavily / 自定义），`enabled` 这一层只是"应用内是否启用搜索"的开关，不再是
    # "能否联网"的闸门。
    #
    # 真正拦住意外出站的仍然是三重条件：这里的 enabled + 选中服务商可用 +
    # 会话里勾选联网。联网检索默认静默执行并留痕，可在设置里改为逐次批准
    # （`web_tools_auto_approve`）；写入、命令与 MCP 仍走四档审批。
    "web_search_enabled": True,
    # 服务商：bing（免密钥，开箱可用的通用网页搜索）/ wikipedia / duckduckgo /
    # searxng / tavily / custom。
    "web_search_provider": "bing",
    # 联网检索（web_search / web_fetch）默认免逐次人工审批：只读、无本地副作用，
    # 每次调用仍完整记入对话与日志。设为 False 恢复旧行为：每次调用都停下询问。
    "web_tools_auto_approve": True,
    # `searxng` 与 `custom` 用的基础地址；其余服务商忽略此项。
    "web_search_endpoint": "",
    # Tavily 的 API key。空串 = 未配置，选中该服务商时给出可读拒绝。
    "web_search_api_key": "",
    # 单次返回条数与超时。条数同时是消息体积的上界（每条 snippet 有上限），
    # 超时短一点：搜索是对话中的一步，卡 30 秒的体验比"这次没搜到"更差。
    "web_search_max_results": 5,
    "web_search_timeout_seconds": 10,
    # ---------- 知识库全局默认模型（可选） ----------
    #
    # 知识库自己没有配置 embedding_model / rerank_model 时，检索与索引回落到
    # 这里的全局默认值。单一真相：库内的值永远优先；这两个键只是"库没填时
    # 用哪个"，不会反向写入任何知识库记录。
    "embedding_model": "",
    "rerank_model": "",
    # ---------- 可选 MCP 服务器（默认关闭） ----------
    #
    # 注册表与客户端核心在 core/mcp_registry.py + core/mcp_client.py；
    # 声明/执行/聊天路由的接入见 core/mcp_tools.py 与 api/tools.py。
    # 总开关先占位并沿用 web_search 的同一条纪律：默认离线，接入外部工具这类
    # 能力必须由用户显式开启，而不是新版本一升级就悄悄出现。
    "mcp_enabled": False,
    # llama-server 原生 --tools / --agent 能力默认关闭：原生工具在 llama-server
    # 进程内直接执行（含 exec_shell_command / write_file），绕过启动器的工具权限
    # 档位、审批门与执行审计。默认 False 时即使 params / 配方 / extra_args 写了
    # --tools / --agent 也不会出现在 argv 里；显式改为 True 才透传并记警告日志。
    "native_llama_tools_enabled": False,
    # ---------- 可选模型下载器（默认关闭） ----------
    #
    # 这是离线契约的第二个例外（见 docs/OFFLINE.md）。三条同时成立才可用：
    # 总开关为真、目标目录已配置、每次下载由用户显式给出源地址。代码里**没有**
    # 内置镜像或目录 —— "这些字节从哪来"必须永远有一个用户自己填过的答案。
    #
    # 默认关闭不是保守，是因为下载器会往磁盘写任意大小的第三方文件：开启必须是
    # 一次显式动作，和 api_server_enabled 同一条理由。
    "model_download_enabled": False,
    # 下载目标目录。空串 = 用 default_model_dir；两者都空则拒绝下载（不给
    # "随手落到某个默认位置"的余地，用户必须知道文件去了哪）。
    "model_download_dir": "",
    # 单次下载的字节上限。32 GiB 比任何个人机能加载的 GGUF 都大，但小到
    # 误配的源无法在摘要校验之前把磁盘写满。
    "model_download_max_bytes": 32 * 1024 * 1024 * 1024,
    # 首次运行引导是否已被用户关掉。
    #
    # 引导本身不写进这里 —— 这个键只记录"用户按过隐藏/知道了"。把它做成配置项
    # 而不是 localStorage：否则换机器、清缓存、或者在打包态换一个 webview2-data
    # 目录，引导就又在老用户面前弹一次；反过来 localStorage 在源码通道与打包
    # 通道是两个来源，同一个决定会各记一份（AGENTS §2.52 的同一类问题）。
    "onboarding_dismissed": False,
    # ---------- 电脑操作（默认关闭；本产品最高危的能力） ----------
    #
    # 屏幕捕获 + 鼠标键盘注入。关闭时所有相关路由直接 403，UI 不渲染面板。
    # 开启也不代表"什么都行"：白名单是必要条件，而且被阻止名单**优先于**白名单
    # —— 批准了记事本不等于批准了从记事本里点开密码管理器。
    "computer_use_enabled": False,
    # 允许被驱动的应用（进程名片段，如 "notepad.exe"）。默认空：开启后也必须
    # 先添加至少一个，才可能执行任何注入。
    "computer_use_allowed_apps": [],
    # 用户额外阻止的应用。与内置阻止名单（cmd/powershell/密码管理器/登录界面）
    # 合并，且优先级高于白名单。
    "computer_use_blocked_apps": [],
    # 每次截图都算一次动作，需要逐次审批；这个键只是允许多显示器选择。
    "computer_use_monitor": 0,
    # ---------- Agent 工具授权档位 ----------
    #
    # 四档，语义与边界见 core/tool_permissions.py 的模块文档。这里只重复两条
    # 必须让改配置的人看见的事实：
    #
    # 1. `full` 同时解除"逐次批准"与"只能动授权目录"两件事。它不是"更方便的
    #    auto"，而是把模型的写入范围扩大到本账户能到达的整个磁盘 —— 那是一次
    #    明确的、有代价的授权。
    # 2. 无论哪一档，四条边界都不变：裸名 executable 仍要解析成绝对路径、
    #    子进程环境仍剥离 LUNARSHROUD_*、仍不带 shell、未知档位仍拒绝而不是
    #    回落到更宽松的一档。
    #
    # 默认 `request`：与引入这个键之前的行为完全一致，升级不会静默放宽权限。
    "agent_tool_permission": "request",
}

# 这些字段的唯一约束是长度。上限是防御性的 —— 再长的名字在气泡里也放不下。
CHAT_IDENTITY_LIMITS = {
    "chat_assistant_name": 32,
    "chat_user_name": 32,
}

# 头像既可能是 emoji（≤8 码位），也可能是 data URL。分开限额，因为两者的
# 合理上限差三个数量级，混用一条会要么把小 emoji 卡死、要么让 config.json 爆掉。
CHAT_AVATAR_TEXT_MAX = 8
CHAT_AVATAR_MAX_BYTES = 64 * 1024

# 背景图额度比头像高两个数量级：它是铺满整页的图，128×128 那套参数会把它糊成
# 色块。前端按 1920×1080 / JPEG 0.82 编码，实测落在 150–350 KiB；这里给
# 上限按**解码后的图片字节数**算，不是按 base64 字符串长度。
#
# 这是一个真实缺陷的修正（2026-11-29）：常量原本叫 MAX_BYTES，比较的却是
# `len(background.encode("utf-8"))` —— 即 base64 文本的长度。base64 膨胀约
# 4/3，于是"400 KiB 上限"实际只允许 ~300 KiB 的图片，而错误信息报的又是
# 400 KiB，用户看到的是一张 340 KB 的图被拒绝并被告知"不能超过 409600 字节"
# （340,190 < 409,600，读数与报错自相矛盾）。现在解码后比较，限制也提到
# 8 MiB —— 现代壁纸（1920×1080 JPEG）本来就在 1–3 MB，压到 300 KB 会糊。
#
# 热路径的顾虑仍成立（config.json 每次 GET 都要拖着它），所以前端仍然先缩放到
# ≤1920×1080 再编码；这里是**拒绝荒谬输入**的边界，不是画质旋钮。
# 搜索服务商的闭集。与 `core/web_search_providers.PROVIDERS` 必须一致，
# 由 `test_web_search.py` 双向对账（多一个/少一个都红）。
WEB_SEARCH_PROVIDERS = ("bing", "wikipedia", "duckduckgo", "searxng", "tavily", "custom")

CHAT_BACKGROUND_MAX_BYTES = 8 * 1024 * 1024
# 壁纸可见度（百分比）与模糊半径的合法区间。
WALLPAPER_VISIBILITY_RANGE = (0, 100)
CHAT_BACKGROUND_BLUR_RANGE = (0, 40)
WALLPAPER_FITS = frozenset({"cover", "contain", "fill", "tile", "center"})
WALLPAPER_POSITIONS = frozenset(
    {"center", "top", "bottom", "left", "right", "top left", "top right", "bottom left", "bottom right"}
)
WALLPAPER_SCOPES = frozenset({"all", "new-chat", "conversation"})

# 界面密度与代码块主题的闭集。与前端设置页的选项一一对应；多一个取值意味着
# 界面选得到、CSS 没有对应块，用户会看到"设置生效了但外观没变"。
UI_DENSITIES = frozenset({"comfortable", "compact"})
CODE_THEMES = frozenset({"auto", "light", "dark"})
# 日志保留天数区间：0 = 永久保留；10 年上限足够覆盖任何真实归档，同时挡住
# 一个手写的天文数字让清理逻辑变成死代码。
LOG_RETENTION_DAYS_RANGE = (0, 3650)

# 宽度范围与默认值。**这里是唯一真相**：UI 不再硬编码，而是启动时从
# `GET /api/system/layout-limits` 取（见 `api/system.py::api_layout_limits`）。
#
# 为什么要单列一个端点：同一组约束曾同时写在四处并互相漂移 —— 后端是
# (200,420)/(260,420)，拖拽手柄是 224–440，外观设置页的 `<input max>` 是 420，
# `tokens.css` 里的 `--sidebar-w-min/max` 是一份**没人读**的第三份值。
# 结果是用户把侧栏拖到 430：PUT 被后端 400 拒掉、保存 mutation 没有 onError
# 所以错误被吞、重启后布局静默丢失。约束只能有一份，且必须由校验它的那一侧
# （后端）发出。
#
# 键名语义（保留旧名，避免旧配置失效与"每个键都能从 UI 改"的门禁变红）：
#   chat_sidebar_width → 左侧单列导航栏（导航项 + 当前页列表）
#   chat_panel_width   → Chat 右侧参数面板（实例/知识库/系统提示/采样/工具）
CHAT_SIDEBAR_WIDTH_RANGE = (224, 440)
# 侧栏宽度还必须随窗口等比缩放：固定 224–440 在 1024px 窗口上是 43% 宽，
# 在 2560px 上只有 17%，同一个"用户调好的宽度"在两种屏幕上体验完全不同。
# 下面这组比例给出设计允许的占比区间；实际生效的边界是它与上面像素区间的
# **交集**（窗口窄时像素下限起作用，窗口很宽时比例上限起作用）。
CHAT_SIDEBAR_WIDTH_RATIO = (0.16, 0.38)
CHAT_PANEL_WIDTH_RANGE = (264, 520)
# 默认宽度。与前端 store（`ui/src/lib/stores/ui.ts`）的初始值一致，由
# layout-limits 端点下发，前端不再各自写一份 272/320。
CHAT_SIDEBAR_WIDTH_DEFAULT = 272
CHAT_PANEL_WIDTH_DEFAULT = 320

# 字体角色的合法族名。`custom` 指向用户导入的那一款（`font_custom_family`）；
# 其余每个名字在 `ui/src/styles/tokens.css` 里都有一串**含中文字体**的回退栈，
# `test_ui_tokens.py` 双向对账（多一个名字没有 CSS、或有一段 CSS 没人能选到，
# 都会红）。
FONT_FAMILIES = frozenset(
    {"inter", "system", "segoe", "source-han", "yahei", "serif", "mono", "jetbrains", "custom"}
)
# 三个角色共用的 px 区间：小于 11 就低于可读下限，大于 22 时一行正文放不下
# 一个句子的开头，滚动变成逐字移动。
FONT_SIZE_RANGE = (11, 22)
# 导入字体的**解码后**字节上限。它是 config.json 里的一段 base64，会跟着每次
# 保存、备份、迁移走一遍；2 MiB 足够一款完整的字重，再大就是拿备份体积换装饰。
FONT_DATA_MAX_BYTES = 2 * 1024 * 1024
_FONT_DATA_URL_RE = re.compile(
    r"^data:font/(woff2|ttf|otf);base64,([A-Za-z0-9+/=\s]+)$"
)

# 全局 UI 缩放：驱动根字号，所以它同时改变所有 rem 尺寸。上下界是"再小读不清 /
# 再大布局开始挤爆"的实测边界，step 决定设置页滑杆的粒度（5%）。
UI_SCALE_RANGE = (0.8, 1.4)
UI_SCALE_STEP = 0.05
UI_SCALE_DEFAULT = 1.0


def _is_integer(value: Any) -> bool:
    """Return True for JSON integer values, excluding booleans."""
    return isinstance(value, int) and not isinstance(value, bool)


def _is_positive_number(value: Any) -> bool:
    """Return True for finite positive JSON numbers, excluding booleans."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and value > 0
    )


def _is_one_of(value: Any, allowed: frozenset[str] | set[str]) -> bool:
    """Membership test that never raises on unhashable values.

    ``value in {"a", "b"}`` raises ``TypeError: unhashable type: 'list'`` for a
    JSON array, which used to escape ``validate_config(repair=True)`` and brick
    the startup (a hand-edited ``"theme": []`` was enough). A config value of
    the wrong *type* is a validation failure, not an internal error, so it must
    come back as ``False`` and let the caller repair or report it.
    """
    try:
        return value in allowed
    except TypeError:
        return False


def _is_number_in_range(value: Any, low: float, high: float) -> bool:
    """A finite JSON number (int or float, never bool) inside ``[low, high]``.

    Bool is excluded for the same reason as ``_is_integer``: ``True == 1``, so a
    hand-edited ``"ui_scale": true`` would otherwise silently mean 100 %.
    ``NaN``/``inf`` are excluded because they compare false against both bounds
    yet would be written back to ``config.json`` as invalid JSON.

    The bounds are compared with a tiny tolerance because a slider computes its
    value as ``min + step * n`` in binary floats: with ``min=0.8, step=0.05`` the
    top position is ``1.4000000000000001``, one ULP above the advertised maximum.
    Rejecting that would mean the endpoint tells the UI "1.4 is allowed" and then
    the UI's own slider produces a value the backend refuses — the same
    "unsaveable at max" defect this module's range change set out to fix, just
    moved into floating point. The tolerance is 1e-9: ~7 orders of magnitude
    above the ULP at 1.4, and ~7 orders below the 0.05 step, so it cannot admit a
    genuinely out-of-range value.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return False
    if not math.isfinite(number):
        return False
    tolerance = 1e-9
    return low - tolerance <= number <= high + tolerance


# 导航 id：小写 kebab，首字符必须是字母。前端路由 id 就是这个形状
# （`chat`、`models`、`scheduled-tasks`），收紧到这条正则同时也挡住把
# `"../x"` 或带空白的字符串塞进顺序表。
_NAV_ID_PATTERN = re.compile(r"^[a-z][a-z0-9-]{0,31}$")


def _is_string_list(value: Any, max_items: int, max_len: int) -> bool:
    """A JSON array of lowercase-kebab strings, bounded in count and length.

    Rejects non-lists (a bare string is iterable but must not be accepted: the
    caller would then treat ``"chat"`` as a four-item order), non-strings inside
    the list, overlong items, and items that are not a nav id at all. ``max_len``
    is applied first so the message can name the real limit; the regex carries
    the same ceiling (32) because a nav id longer than that has no route.
    """
    if not isinstance(value, list):
        return False
    if len(value) > max_items:
        return False
    for item in value:
        if not isinstance(item, str) or not item:
            return False
        if len(item) > max_len:
            return False
        if not _NAV_ID_PATTERN.match(item):
            return False
    return True


def _decoded_image_bytes(data_url: str) -> int:
    """How many bytes the image itself is, not how long its base64 text is.

    The previous check compared the base64 string length against a limit named in
    *image* bytes. base64 inflates by ~4/3, so the effective ceiling was 75% of the
    advertised one and the refusal message quoted a number the payload was below
    (measured: a 340 KB PNG rejected as "must be at most 409600 bytes").

    Returns the payload size without decoding it: 3 bytes per 4 base64 characters,
    minus padding. Malformed payloads are the caller's problem — the regex above
    already gated the alphabet — so a bad string just yields a large-ish number and
    is refused by the size check.
    """
    _, _, payload = data_url.partition(",")
    if not payload:
        return 0
    stripped = payload.strip()
    padding = len(stripped) - len(stripped.rstrip("="))
    return max(0, (len(stripped) * 3) // 4 - padding)


def validate_config(cfg: dict[str, Any], *, repair: bool = False) -> dict[str, Any]:
    """Validate persisted/runtime settings.

    ``repair=True`` is used only while loading an existing file: a damaged
    setting is replaced with its default so one bad JSON value cannot prevent
    the launcher from starting. Runtime updates fail fast and leave the
    current config untouched.
    """
    candidate = dict(cfg)
    # 缺失的键补成默认值。
    #
    # 这不是"顺手清理"：``DEFAULT_CONFIG`` 会随版本增长（本轮加了
    # 壁纸/字体键），而用户机器上的 ``config.json`` 是旧版本写的。
    # 校验里那些 ``candidate.get(field, default)`` 只对**该键存在但值坏**生效，
    # 键**整个缺失**时流程走到最后会把 None 原样返回 —— 实测旧配置读出来
    # ``wallpaper_visibility is None``，设置页渲染成空输入框，保存时才炸。
    # 补默认值让"升级后第一次启动"与"全新安装"拿到同一份形状。
    for key, value in DEFAULT_CONFIG.items():
        candidate.setdefault(key, value)
    errors: list[str] = []

    def check(key: str, valid: bool, message: str) -> None:
        if valid:
            return
        if repair:
            candidate[key] = DEFAULT_CONFIG[key]
        else:
            errors.append(message)

    def reject(key: str, message: str) -> None:
        """Record a bad value, repairing it on the load path.

        ``repair=True`` promises "one bad JSON value must not prevent startup"
        (see the docstring). The chat/appearance block used to raise
        unconditionally instead, so a single hand-edited value — a
        ``wallpaper_visibility: 300``, a ``chat_assistant_name: null`` —
        escaped ``_load_config_from_file`` and killed the packaged backend with
        exit 3 *before* uvicorn and before any log line. That is exactly the
        shape of the 2026-11-02 sidebar-width incident; this helper applies the
        same clamp/replace policy to the rest of the block.
        """
        if repair:
            candidate[key] = DEFAULT_CONFIG[key]
        else:
            errors.append(message)

    check(
        "llama_server_path",
        # 允许为空 = "用户尚未选择"。启动时会给出明确报错，而不是默默解析出一个
        # 裸文件名去执行。非空时只校验类型与长度，路径是否有效由启动前校验判定。
        isinstance(candidate.get("llama_server_path"), str)
        and len(candidate.get("llama_server_path", "")) <= 1024,
        "llama_server_path must be a string of at most 1024 characters",
    )
    check(
        "default_model_dir",
        isinstance(candidate.get("default_model_dir"), str),
        "default_model_dir must be a string",
    )
    check(
        "launcher_host",
        candidate.get("launcher_host") == "127.0.0.1",
        "launcher_host must be 127.0.0.1; the launcher API must not be exposed to the network",
    )
    check(
        "launcher_port",
        _is_integer(candidate.get("launcher_port"))
        and 1 <= candidate.get("launcher_port", 0) <= 65535,
        "launcher_port must be an integer between 1 and 65535",
    )
    check(
        "instance_port_start",
        _is_integer(candidate.get("instance_port_start"))
        and 1 <= candidate.get("instance_port_start", 0) <= 65535,
        "instance_port_start must be an integer between 1 and 65535",
    )
    check(
        "instance_port_end",
        _is_integer(candidate.get("instance_port_end"))
        and 1 <= candidate.get("instance_port_end", 0) <= 65535,
        "instance_port_end must be an integer between 1 and 65535",
    )
    if (
        not repair
        and isinstance(candidate.get("instance_port_start"), int)
        and isinstance(candidate.get("instance_port_end"), int)
        and candidate["instance_port_start"] > candidate["instance_port_end"]
    ):
        errors.append("instance_port_start must not exceed instance_port_end")
    elif repair and candidate["instance_port_start"] > candidate["instance_port_end"]:
        candidate["instance_port_start"] = DEFAULT_CONFIG["instance_port_start"]
        candidate["instance_port_end"] = DEFAULT_CONFIG["instance_port_end"]

    check(
        "resident_max",
        _is_integer(candidate.get("resident_max")) and 0 <= candidate.get("resident_max", -1) <= 16,
        "resident_max must be an integer between 0 and 16",
    )
    check(
        "resident_idle_seconds",
        _is_integer(candidate.get("resident_idle_seconds"))
        and 0 <= candidate.get("resident_idle_seconds", -1) <= 86400,
        "resident_idle_seconds must be an integer between 0 and 86400",
    )
    check(
        "resident_vram_headroom_gib",
        _is_number_in_range(candidate.get("resident_vram_headroom_gib"), 0, 64),
        "resident_vram_headroom_gib must be a number between 0 and 64",
    )
    check(
        "startup_timeout",
        _is_positive_number(candidate.get("startup_timeout"))
        and 1 <= candidate.get("startup_timeout", 0) <= 600,
        "startup_timeout must be between 1 and 600 seconds",
    )
    check(
        "health_check_interval_ms",
        _is_integer(candidate.get("health_check_interval_ms"))
        and 1 <= candidate.get("health_check_interval_ms", 0) <= 60000,
        "health_check_interval_ms must be an integer between 1 and 60000",
    )
    check(
        "log_buffer_lines",
        _is_integer(candidate.get("log_buffer_lines"))
        and 100 <= candidate.get("log_buffer_lines", 0) <= 100000,
        "log_buffer_lines must be between 100 and 100000",
    )
    check(
        "monitor_interval_seconds",
        _is_positive_number(candidate.get("monitor_interval_seconds"))
        and 0.25 <= candidate.get("monitor_interval_seconds", 0) <= 3600,
        "monitor_interval_seconds must be between 0.25 and 3600 seconds",
    )
    check(
        "monitor_history_seconds",
        _is_positive_number(candidate.get("monitor_history_seconds"))
        and 1 <= candidate.get("monitor_history_seconds", 0) <= 86400,
        "monitor_history_seconds must be between 1 and 86400 seconds",
    )
    check(
        "history_max_records",
        _is_integer(candidate.get("history_max_records"))
        and 100 <= candidate.get("history_max_records", 0) <= 100000,
        "history_max_records must be between 100 and 100000",
    )
    check(
        "persist_instance_logs",
        isinstance(candidate.get("persist_instance_logs"), bool),
        "persist_instance_logs must be a boolean",
    )
    # 日志保留天数：0 = 永久保留。只影响实例日志文件的清理，不改变日志内容。
    retention_days = candidate.get("log_retention_days")
    retention_low, retention_high = LOG_RETENTION_DAYS_RANGE
    check(
        "log_retention_days",
        _is_integer(retention_days)
        and retention_low <= retention_days <= retention_high,
        f"log_retention_days must be an integer between {retention_low} and "
        f"{retention_high} (0 keeps logs forever)",
    )
    check(
        "launch_guardrail",
        _is_one_of(candidate.get("launch_guardrail"), {"off", "warn", "strict"}),
        "launch_guardrail must be 'off', 'warn' or 'strict'",
    )
    # 闭集，且**不**接受空值以外的回落：`tool_permissions.normalize` 对未知档位
    # 抛错而不是夹到最近的一档，这里必须与它同一套取值，否则界面能选、启动却
    # 400（或更糟：静默变成更宽松的一档）。
    check(
        "agent_tool_permission",
        _is_one_of(
            candidate.get("agent_tool_permission"),
            {"request", "delegate", "auto", "full"},
        ),
        "agent_tool_permission must be 'request', 'delegate', 'auto' or 'full'",
    )
    check(
        "theme",
        _is_one_of(candidate.get("theme"), {"light", "dark", "system"}),
        "theme must be 'light', 'dark' or 'system'",
    )
    check(
        "ui_density",
        _is_one_of(candidate.get("ui_density"), UI_DENSITIES),
        "ui_density must be one of: " + ", ".join(sorted(UI_DENSITIES)),
    )
    check(
        "code_theme",
        _is_one_of(candidate.get("code_theme"), CODE_THEMES),
        "code_theme must be one of: " + ", ".join(sorted(CODE_THEMES)),
    )
    for key in ("code_line_numbers", "code_wrap", "code_ligatures"):
        check(key, isinstance(candidate.get(key), bool), f"{key} must be a boolean")
    check(
        "close_to_tray",
        isinstance(candidate.get("close_to_tray"), bool),
        "close_to_tray must be a boolean",
    )
    # ---------- 本地 API 服务 ----------
    check(
        "api_server_enabled",
        isinstance(candidate.get("api_server_enabled"), bool),
        "api_server_enabled must be a boolean",
    )
    check(
        "api_server_log_requests",
        isinstance(candidate.get("api_server_log_requests"), bool),
        "api_server_log_requests must be a boolean",
    )
    check(
        "developer_mode",
        isinstance(candidate.get("developer_mode"), bool),
        "developer_mode must be a boolean",
    )
    api_port = candidate.get("api_server_port")
    check(
        "api_server_port",
        _is_integer(api_port) and 1 <= api_port <= 65535,
        "api_server_port must be an integer between 1 and 65535",
    )
    # 网关不能与启动器自己抢端口：两者都监听回环，占同一个地址时后起的
    # 那个绑定失败，而失败方是悄悄降级的（uvicorn 报 exit 3）。这里在写入
    # 配置时就拒绝，用户能在设置页看到明确原因。
    if not repair and _is_integer(api_port) and api_port == candidate.get("launcher_port"):
        errors.append("api_server_port must differ from launcher_port")
    origins = candidate.get("api_server_cors_origins", "")
    if not isinstance(origins, str):
        reject("api_server_cors_origins", "api_server_cors_origins must be a string")
    elif len(origins) > 2048:
        reject(
            "api_server_cors_origins",
            "api_server_cors_origins must be at most 2048 characters",
        )
    key = candidate.get("api_server_key", "")
    if not isinstance(key, str):
        reject("api_server_key", "api_server_key must be a string")
    elif len(key) > 256:
        reject("api_server_key", "api_server_key must be at most 256 characters")
    elif any(ch in key for ch in ("\x00", "\r", "\n")):
        reject(
            "api_server_key", "api_server_key must not contain control characters"
        )
    check(
        "chat_reasoning",
        _is_one_of(candidate.get("chat_reasoning"), {"auto", "expand", "collapse"}),
        "chat_reasoning must be 'auto', 'expand' or 'collapse'",
    )
    check(
        "chat_send_key",
        _is_one_of(candidate.get("chat_send_key"), {"enter", "ctrl-enter"}),
        "chat_send_key must be 'enter' or 'ctrl-enter'",
    )
    # 全局快捷键：逐个解析成规范写法，再检查彼此冲突（见 core.shortcuts）。
    #
    # 解析失败用 reject()：repair=True 时回落默认值（旧 config.json 里一个手写
    # 错的组合不能让后端起不来），正常保存时返回可读错误而不是静默接受一个
    # 前端永远匹配不到的值。冲突同样在保存时拒绝：两个动作绑同一个组合时，
    # 用户按下去只会命中先注册的那个，另一个看起来"改了但没生效"。
    from core.shortcuts import SHORTCUTS, ShortcutError, normalize_binding

    shortcut_bindings: dict[str, str | None] = {}
    for shortcut in SHORTCUTS:
        key = shortcut.config_key
        try:
            canonical = normalize_binding(candidate.get(key))
        except ShortcutError as error:
            reject(key, f"{key}: {error}")
            shortcut_bindings[key] = (
                normalize_binding(DEFAULT_SHORTCUTS[key]) if repair else None
            )
            continue
        candidate[key] = canonical
        shortcut_bindings[key] = canonical

    seen_bindings: dict[str, str] = {}
    shortcut_conflicts: list[str] = []
    for shortcut in SHORTCUTS:
        key = shortcut.config_key
        binding = shortcut_bindings.get(key)
        if binding is None:
            continue
        other = seen_bindings.get(binding)
        if other is not None:
            shortcut_conflicts.append(
                f"{key} conflicts with {other}: both use {binding}"
            )
        else:
            seen_bindings[binding] = key
    if shortcut_conflicts:
        if repair:
            # 冲突无法只修一侧而不改变用户显式保存的另一个值；启动路径整体
            # 回到出厂组合，保证"能启动且每个动作都能触发"。
            for shortcut in SHORTCUTS:
                candidate[shortcut.config_key] = DEFAULT_SHORTCUTS[shortcut.config_key]
        else:
            errors.extend(shortcut_conflicts)
    check(
        "chat_show_stats",
        _is_one_of(candidate.get("chat_show_stats"), {"always", "never"}),
        "chat_show_stats must be 'always' or 'never'",
    )
    check(
        "chat_show_timestamps",
        isinstance(candidate.get("chat_show_timestamps"), bool),
        "chat_show_timestamps must be a boolean",
    )
    # 2.1.1 新增的聊天偏好。全部是闭集或布尔/数值 —— 不给自由字符串，理由同 accent_preset：
    # 一个前端不认识的取值会让控件静默回落到默认，用户以为设置生效了。
    check(
        "chat_queue_mode",
        _is_one_of(candidate.get("chat_queue_mode"), {"queue", "steer"}),
        "chat_queue_mode must be 'queue' or 'steer'",
    )
    check(
        "chat_auto_scroll",
        _is_one_of(candidate.get("chat_auto_scroll"), {"auto", "manual"}),
        "chat_auto_scroll must be 'auto' or 'manual'",
    )
    check(
        "chat_stats_mode",
        _is_one_of(candidate.get("chat_stats_mode"), {"done", "live"}),
        "chat_stats_mode must be 'done' or 'live'",
    )
    for key in ("chat_show_model_name", "chat_show_reply_time", "chat_share_draft"):
        check(key, isinstance(candidate.get(key), bool), f"{key} must be a boolean")
    check(
        "chat_tool_display",
        _is_one_of(candidate.get("chat_tool_display"), {"collapse", "expand", "streaming"}),
        "chat_tool_display must be 'collapse', 'expand' or 'streaming'",
    )
    # 粘贴阈值：0 表示关闭；上限 200_000 字符。超过上限的值不是"更大方"，
    # 而是一个让输入框卡死几百毫秒的配置错误。
    paste_threshold = candidate.get("chat_paste_threshold")
    check(
        "chat_paste_threshold",
        isinstance(paste_threshold, int)
        and not isinstance(paste_threshold, bool)
        and 0 <= paste_threshold <= 200_000,
        "chat_paste_threshold must be an integer in 0..200000 (0 disables)",
    )
    check(
        "chat_width",
        _is_one_of(candidate.get("chat_width"), {"narrow", "default", "wide", "full"}),
        "chat_width must be one of narrow/default/wide/full",
    )
    check(
        "chat_composer_position",
        _is_one_of(candidate.get("chat_composer_position"), {"bottom", "top"}),
        "chat_composer_position must be 'bottom' or 'top'",
    )
    # ---------- 聊天侧全局设置（2.2.1） ----------
    # 全局系统提示允许换行（它本来就是一整段指令），但拒绝 NUL：控制字符会被
    # 写进每一轮 prompt 与日志，而 NUL 在多数下游会被静默截断或报错。
    global_prompt = candidate.get("global_system_prompt", "")
    if not isinstance(global_prompt, str):
        reject("global_system_prompt", "global_system_prompt must be a string")
    elif len(global_prompt) > 20_000:
        reject("global_system_prompt", "global_system_prompt must be at most 20000 characters")
    elif "\x00" in global_prompt:
        reject("global_system_prompt", "global_system_prompt must not contain NUL")
    # 消息条数上限不得超过传输层单次请求的形状上限（chat_proxy.CHAT_MAX_MESSAGES），
    # 否则配置会允许一个请求本身就构造不出来的值。
    for key, low, high in (
        ("context_max_messages", 0, 500),
        # 90 是上限：留 10% 给回复是"还能答"的最低线，再高就只是把输入饿死。
        ("context_truncate_percent", 0, 90),
        ("context_compress_threshold", 1, 100),
        # 10 分钟：本地大模型冷启动 + 长 prompt 预填充的极端情况下限。
        ("first_token_timeout_ms", 0, 600_000),
        # 与 chat_store 单条消息上限（200,000 字符）对齐，再大就等于没有上限。
        ("tool_output_max_chars", 0, 200_000),
    ):
        value = candidate.get(key)
        if isinstance(value, bool) or not _is_integer(value):
            reject(key, f"{key} must be an integer")
        elif not (low <= value <= high):
            reject(key, f"{key} must be within {low}-{high}")
    compress_model = candidate.get("context_compress_model", "")
    if not isinstance(compress_model, str):
        reject("context_compress_model", "context_compress_model must be a string")
    elif len(compress_model) > 256:
        reject("context_compress_model", "context_compress_model must be at most 256 characters")
    elif any(ord(ch) < 0x20 for ch in compress_model):
        reject("context_compress_model", "context_compress_model must not contain control characters")
    check(
        "accent_preset",
        _is_one_of(
            candidate.get("accent_preset"),
            {"blue", "violet", "teal", "amber", "rose", "green"},
        ),
        "accent_preset must be one of the declared presets",
    )
    for key in ("font_ui", "font_chat", "font_code"):
        check(
            key,
            _is_one_of(candidate.get(key), FONT_FAMILIES),
            f"{key} must be one of: {', '.join(sorted(FONT_FAMILIES))}",
        )
    for key, low, high in (
        ("font_size_ui", FONT_SIZE_RANGE[0], FONT_SIZE_RANGE[1]),
        ("font_size_chat", FONT_SIZE_RANGE[0], FONT_SIZE_RANGE[1]),
        ("font_size_code", FONT_SIZE_RANGE[0], FONT_SIZE_RANGE[1]),
    ):
        value = candidate.get(key)
        check(
            key,
            isinstance(value, int) and not isinstance(value, bool) and low <= value <= high,
            f"{key} must be an integer between {low} and {high}",
        )
    family = candidate.get("font_custom_family", "")
    check(
        "font_custom_family",
        isinstance(family, str) and len(family) <= 128 and not any(
            ord(ch) < 0x20 for ch in family
        ),
        "font_custom_family must be a string of at most 128 characters",
    )
    font_data = candidate.get("font_custom_data", "")
    if not isinstance(font_data, str):
        reject("font_custom_data", "font_custom_data must be a string")
    elif font_data:
        # Shape check only; the *decoded* size is enforced here too (not the
        # base64 length) because 78% more bytes on the wire is a different limit
        # than the one the user is told about.
        match = _FONT_DATA_URL_RE.match(font_data)
        if match is None:
            reject(
                "font_custom_data",
                "font_custom_data must be a data:font/(woff2|ttf|otf) base64 URL",
            )
        else:
            decoded = len(base64.b64decode(match.group(2), validate=False))
            if decoded > FONT_DATA_MAX_BYTES:
                reject(
                    "font_custom_data",
                    "font_custom_data must be at most "
                    f"{FONT_DATA_MAX_BYTES // 1024} KiB decoded",
                )
    check(
        "high_contrast",
        isinstance(candidate.get("high_contrast"), bool),
        "high_contrast must be a boolean",
    )
    # 全局缩放：有限数字且在区间内。运行期越界报错（用户拖滑杆拖不出界，
    # 越界说明前端或手工编辑坏了）；**加载旧配置时必须夹取**，理由与下面的
    # 宽度字段完全相同 —— 2026-11-02 那次事故就是"区间变了，老配置变砖头"。
    # 夹取而不是回落 1.0：用户的 1.5 被改成 1.4 是"缩放变小了一点"，
    # 改成 1.0 是"设置丢了"，前者更接近用户意图。
    ui_scale = candidate.get("ui_scale", UI_SCALE_DEFAULT)
    scale_low, scale_high = UI_SCALE_RANGE
    if not _is_number_in_range(ui_scale, scale_low, scale_high):
        if repair:
            if isinstance(ui_scale, bool) or not isinstance(ui_scale, (int, float)):
                candidate["ui_scale"] = UI_SCALE_DEFAULT
            else:
                try:
                    numeric = float(ui_scale)
                except (TypeError, ValueError, OverflowError):
                    numeric = UI_SCALE_DEFAULT
                if not math.isfinite(numeric):
                    candidate["ui_scale"] = UI_SCALE_DEFAULT
                else:
                    candidate["ui_scale"] = min(scale_high, max(scale_low, numeric))
        else:
            errors.append(
                f"ui_scale must be a number within {scale_low}-{scale_high}"
            )
    # 导航顺序：数组 + 元素形状 + 无重复。重复必须单独判 —— 形状合法的
    # `["chat","chat"]` 会让侧栏把同一个入口渲染两次，而界面没有任何办法
    # 从这个状态恢复（用户只能手工改 config.json）。
    #
    # repair 分支写 `[]` 而**不是** `DEFAULT_CONFIG["nav_order"]`：后者是同一个
    # list 对象，`_config` 会长期持有它，一次意外的 append 就会悄悄改掉
    # "全新安装"的默认值。其余默认值都是不可变标量，只有这一个有该风险。
    nav_order = candidate.get("nav_order", [])
    if not _is_string_list(nav_order, 32, 32):
        if repair:
            candidate["nav_order"] = []
        else:
            errors.append(
                "nav_order must be a list of at most 32 lowercase kebab-case ids "
                "(a-z first, then a-z0-9-, at most 32 characters each)"
            )
    elif len(set(nav_order)) != len(nav_order):
        if repair:
            candidate["nav_order"] = []
        else:
            errors.append("nav_order must not contain duplicate ids")
    else:
        # 拷贝一份再放回去：`setdefault` 上面把 `DEFAULT_CONFIG["nav_order"]`
        # 这个**共享 list** 塞进了 candidate，返回后 `_config` 与
        # `DEFAULT_CONFIG` 会指向同一个对象。一次 `_config["nav_order"].append()`
        # 就会污染"全新安装"的默认值。
        candidate["nav_order"] = list(nav_order)
    # 联网搜索：布尔 + 短字符串 + 两个数值。端点本身在**使用时**由
    # `web_search.validate_endpoint` 再做一次完整校验（httpx 解析、回环策略），
    # 这里只保证形状合法——配置可以手工编辑，形状检查挡住的是"类型撒谎"。
    check(
        "web_search_enabled",
        isinstance(candidate.get("web_search_enabled"), bool),
        "web_search_enabled must be a boolean",
    )
    check(
        "web_tools_auto_approve",
        isinstance(candidate.get("web_tools_auto_approve"), bool),
        "web_tools_auto_approve must be a boolean",
    )
    check(
        "web_search_provider",
        _is_one_of(candidate.get("web_search_provider"), set(WEB_SEARCH_PROVIDERS)),
        "web_search_provider must be one of: " + ", ".join(sorted(WEB_SEARCH_PROVIDERS)),
    )
    search_key = candidate.get("web_search_api_key", "")
    if not isinstance(search_key, str):
        reject("web_search_api_key", "web_search_api_key must be a string")
    elif len(search_key) > 256:
        reject("web_search_api_key", "web_search_api_key must be at most 256 characters")
    elif any(ord(ch) < 0x20 for ch in search_key):
        reject("web_search_api_key", "web_search_api_key must not contain control characters")
    endpoint = candidate.get("web_search_endpoint", "")
    if not isinstance(endpoint, str):
        reject("web_search_endpoint", "web_search_endpoint must be a string")
    elif len(endpoint) > 2048:
        reject("web_search_endpoint", "web_search_endpoint must be at most 2048 characters")
    elif any(ch in endpoint for ch in ("\x00", "\r", "\n")):
        reject("web_search_endpoint", "web_search_endpoint must not contain control characters")
    results = candidate.get("web_search_max_results", 5)
    if isinstance(results, bool) or not _is_integer(results):
        reject("web_search_max_results", "web_search_max_results must be an integer")
    elif not (1 <= results <= 10):
        reject("web_search_max_results", "web_search_max_results must be within 1-10")
    timeout = candidate.get("web_search_timeout_seconds", 10)
    if isinstance(timeout, bool) or not _is_integer(timeout):
        reject("web_search_timeout_seconds", "web_search_timeout_seconds must be an integer")
    elif not (1 <= timeout <= 60):
        # The upper bound is 60 because that is what `core/web_search.py` enforces
        # (`MAX_TIMEOUT_SECONDS`). It used to accept 120 here while the module
        # clamped to 60, so a user entering 90 silently got 60 with no indication.
        # Two bounds that disagree make one of them a lie; the module's is the one
        # the tests exercise, so the validator follows it.
        reject(
            "web_search_timeout_seconds",
            "web_search_timeout_seconds must be within 1-60",
        )
    # MCP 总开关：api/tools.py 的目录与 mcp_tools.py 的声明合并都读它。
    # 与其它布尔键同一条规则——配置可手工编辑，形状检查挡住的是"类型撒谎"
    # （字符串 "false" 落进 bool() 会变成 True）。
    check(
        "mcp_enabled",
        isinstance(candidate.get("mcp_enabled"), bool),
        "mcp_enabled must be a boolean",
    )
    check(
        "native_llama_tools_enabled",
        isinstance(candidate.get("native_llama_tools_enabled"), bool),
        "native_llama_tools_enabled must be a boolean",
    )
    # 知识库全局默认模型：空串 = 不提供默认值。路径合法性留给运行时
    # （knowledge_services 会给出"文件不存在"的可读错误）；这里只挡住控制字符，
    # 因为它们会进入日志、导出与子进程参数。
    for key in ("embedding_model", "rerank_model"):
        value = candidate.get(key, "")
        if not isinstance(value, str):
            reject(key, f"{key} must be a string")
        elif len(value) > 4096:
            reject(key, f"{key} must be at most 4096 characters")
        elif any(ord(ch) < 0x20 for ch in value):
            reject(key, f"{key} must not contain control characters")
    # 可选模型下载器。开关是布尔；目录是字符串且不得含控制字符（它会被拼进
    # 路径）；上限是整数且必须在 1 MiB 与 32 GiB 之间 —— 允许 0 会让每次下载
    # 立刻失败，而放开上限就失去了"摘要校验之前不能写满磁盘"这条保护。
    check(
        "model_download_enabled",
        isinstance(candidate.get("model_download_enabled"), bool),
        "model_download_enabled must be a boolean",
    )
    check(
        "onboarding_dismissed",
        isinstance(candidate.get("onboarding_dismissed", False), bool),
        "onboarding_dismissed must be a boolean",
    )
    download_dir = candidate.get("model_download_dir", "")
    if not isinstance(download_dir, str):
        reject("model_download_dir", "model_download_dir must be a string")
    elif len(download_dir) > 4096:
        reject("model_download_dir", "model_download_dir must be at most 4096 characters")
    elif any(ch in download_dir for ch in ("\x00", "\r", "\n")):
        reject("model_download_dir", "model_download_dir must not contain control characters")
    max_bytes = candidate.get("model_download_max_bytes", 32 * 1024 * 1024 * 1024)
    if isinstance(max_bytes, bool) or not _is_integer(max_bytes):
        reject("model_download_max_bytes", "model_download_max_bytes must be an integer")
    elif not (1024 * 1024 <= max_bytes <= 32 * 1024 * 1024 * 1024):
        reject(
            "model_download_max_bytes",
            "model_download_max_bytes must be within 1 MiB and 32 GiB",
        )
    # 语音（STT/TTS）在 2026-12-07 整体移除后，2.3.1 开发期短暂加入的原生 `/tts`
    # 配置（`tts_*`）也于 2026-12-26 随全部语音能力再次撤下搁置（显存与部署成本）。
    # `speech_*`、`tts_*` 与 `tts_gpt_sovits_*` 都不再是配置键：旧 config.json 里
    # 的残留键在 load 时被 `DEFAULT_CONFIG` 过滤；显式 PUT 未知键仍按 400 拒绝。
    # 电脑操作：开关是布尔；两个名单都是字符串数组，逐项过 normalize 规则。
    # 名单的合法性在这里校验而不是只在运行时，因为一份坏名单会让"我批准过
    # 记事本"变成"什么都没批准"，而用户看不到差异。
    from core.computer_use import ComputerUseError, normalize_allow_list

    check(
        "computer_use_enabled",
        isinstance(candidate.get("computer_use_enabled"), bool),
        "computer_use_enabled must be a boolean",
    )
    for key in ("computer_use_allowed_apps", "computer_use_blocked_apps"):
        try:
            normalize_allow_list(candidate.get(key, []))
        except ComputerUseError as error:
            reject(key, f"{key}: {error}")
    monitor = candidate.get("computer_use_monitor", 0)
    if isinstance(monitor, bool) or not _is_integer(monitor):
        reject("computer_use_monitor", "computer_use_monitor must be an integer")
    elif not (0 <= monitor <= 15):
        reject("computer_use_monitor", "computer_use_monitor must be within 0-15")
    # 显示身份：只校验类型与长度。控制字符必须拒绝——它们能把名字渲染成
    # 不可见内容（U+202E 之类还能把整行视觉顺序反转），而这个名字会被写进
    # 聊天记录并随导出外发。
    for field, limit in CHAT_IDENTITY_LIMITS.items():
        value = candidate.get(field, "")
        if not isinstance(value, str):
            reject(field, f"{field} must be a string")
            continue
        if len(value) > limit:
            reject(field, f"{field} must be at most {limit} characters")
            continue
        if any(ch in value for ch in ("\x00", "\r", "\n", "\u2028", "\u2029")):
            reject(field, f"{field} must not contain control characters")
            continue
        if value != value.strip():
            reject(field, f"{field} must not have leading or trailing whitespace")

    # 头像：短文本（emoji）或 data:image 的 base64。两种格式分开校验 ——
    # 混用一条长度上限会要么把小 emoji 卡死、要么让 config.json 无限膨胀。
    # 拒绝非 data: 的 URL：那会让界面去请求远程地址（隐私泄漏 + 断网即失效），
    # 而头像这种纯本地装饰没有理由联网。
    for field in ("chat_assistant_avatar", "chat_user_avatar"):
        value = candidate.get(field, "")
        if not isinstance(value, str):
            reject(field, f"{field} must be a string")
            continue
        if value.startswith("data:"):
            if not value.startswith("data:image/"):
                reject(field, f"{field} must be a data:image/* URL")
                continue
            if len(value.encode("utf-8")) > CHAT_AVATAR_MAX_BYTES:
                reject(
                    field,
                    f"{field} image must be at most {CHAT_AVATAR_MAX_BYTES} bytes",
                )
                continue
        else:
            if len(value) > CHAT_AVATAR_TEXT_MAX:
                reject(
                    field,
                    f"{field} must be at most {CHAT_AVATAR_TEXT_MAX} characters "
                    "(or a data:image URL)",
                )
                continue
            # 控制字符 + 双向文本覆盖符（U+202A-U+202E / U+2066-U+2069）。
            # 后者不在 C0 区间里，但能把整行文字的视觉顺序反转；头像字段
            # 没有任何理由需要它。前端 avatar.mjs 有同一份判断，两处都拦
            # 是因为配置可被手工编辑，不能只信任一侧。
            if any(
                ch in value
                for ch in (
                    "\x00", "\r", "\n", "\u2028", "\u2029",
                    "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",
                    "\u2066", "\u2067", "\u2068", "\u2069",
                )
            ):
                reject(field, f"{field} must not contain control characters")

    # 侧栏宽度：0 = 未设置（前端用默认）。非 0 必须在区间内；
    # 静默夹取比报错好还是坏，取决于意图 —— 这里是用户拖出来的值，
    # 超出区间说明前端/配置被改坏了，报错比悄悄改成边界更容易被发现。
    # 超出区间：运行期更新报错（用户拖出来的值，越界说明前端/配置被改坏了，
    # 报错比悄悄改成边界更容易被发现）；**加载旧配置时必须夹取**。
    #
    # 2026-11-02 实测事故：区间从 (160,420) 提到 (200,420) 后，一个存着
    # chat_sidebar_width=220 的旧配置在 repair=True 下仍然走 raise 分支，
    # 打包后端在 lifespan 前就以 exit 3 退出，启动器只显示"后端启动失败"。
    # 版本升级改变区间是正常运维，不能让老配置变成砖头 —— 夹到最近边界即可。
    for field, (low, high) in (
        ("chat_sidebar_width", CHAT_SIDEBAR_WIDTH_RANGE),
        ("chat_panel_width", CHAT_PANEL_WIDTH_RANGE),
    ):
        value = candidate.get(field, 0)
        if not _is_integer(value):
            if repair:
                candidate[field] = 0
                continue
            errors.append(f"{field} must be an integer")
            continue
        if value != 0 and not (low <= value <= high):
            if repair:
                candidate[field] = min(high, max(low, value))
                continue
            errors.append(f"{field} must be 0 or within {low}-{high}")

    # 背景图：空串（无背景）或 data:image/* 的 base64。与头像同样拒绝远程
    # URL —— 界面没有理由为一个纯本地装饰去联网（隐私 + 断网即失效）。
    # 这里只放 img/jpeg/png/webp：前端编码器只产出这两种，其余格式留着
    # 只会让"配置里能存、界面上显示不出"的组合成为可能。
    background = candidate.get("chat_background_image", "")
    if not isinstance(background, str):
        reject("chat_background_image", "chat_background_image must be a string")
    elif background:
        if not re.match(
            r"^data:image/(?:jpeg|jpg|png|webp);base64,[A-Za-z0-9+/=\s]+$", background
        ):
            reject(
                "chat_background_image",
                "chat_background_image must be a data:image/(jpeg|png|webp) URL",
            )
        elif _decoded_image_bytes(background) > CHAT_BACKGROUND_MAX_BYTES:
            reject(
                "chat_background_image",
                "chat_background_image must be at most "
                f"{CHAT_BACKGROUND_MAX_BYTES} bytes",
            )

    # 可见度：0–100 的整数百分比。布尔要拒（True 在 Python 里等于 1，会让
    # "忘记填"变成"完全不可见"这种看不出来的错）。
    for key, default in (
        ("wallpaper_visibility", 70),
        ("wallpaper_conversation_visibility", 0),
    ):
        value = candidate.get(key, default)
        low, high = WALLPAPER_VISIBILITY_RANGE
        if isinstance(value, bool) or not _is_integer(value):
            reject(key, f"{key} must be an integer percentage")
        elif not (low <= value <= high):
            reject(key, f"{key} must be within {low}-{high}")
    for key, allowed in (
        ("wallpaper_fit", WALLPAPER_FITS),
        ("wallpaper_position", WALLPAPER_POSITIONS),
        ("wallpaper_scope", WALLPAPER_SCOPES),
    ):
        check(key, _is_one_of(candidate.get(key), allowed),
              f"{key} must be one of: {', '.join(sorted(allowed))}")
    check(
        "wallpaper_fade",
        isinstance(candidate.get("wallpaper_fade"), bool),
        "wallpaper_fade must be a boolean",
    )

    # 模糊半径：整数像素。超过 40 就等于把图糊成一片，没有实际用途。
    blur = candidate.get("chat_background_blur", 0)
    blur_low, blur_high = CHAT_BACKGROUND_BLUR_RANGE
    if not _is_integer(blur):
        reject("chat_background_blur", "chat_background_blur must be an integer")
    elif not (blur_low <= blur <= blur_high):
        reject(
            "chat_background_blur",
            f"chat_background_blur must be within {blur_low}-{blur_high}",
        )


    if errors:
        raise ValueError("; ".join(errors))
    return candidate


def ensure_dirs() -> None:
    """确保所有必要目录存在"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not is_frozen():
        FRONTEND_DIR.mkdir(parents=True, exist_ok=True)


def _apply_one_time_default_updates(cfg: dict[str, Any]) -> dict[str, Any]:
    """Re-apply defaults that were **wrong** in an older release, exactly once.

    Problem this solves, measured on a packaged build 2026-11-30: the user's
    `config.json` still said `web_search_enabled: false`, because that was the
    shipped default when the file was created. Changing `DEFAULT_CONFIG` cannot
    reach it — `_load_config_from_file` merges defaults only for keys that are
    **absent**, and an old default is present. The user therefore kept seeing "联网
    搜索是关的" after a release that was supposed to open it, which is the worst
    possible outcome: the fix shipped and looked broken.

    Rules, so this cannot become a way to silently overwrite a choice:

    - Runs **once per marker value**, recorded in `_default_migrations` inside the
      file. A user who turns search back off afterwards stays off.
    - Only touches keys whose old default was a product mistake, never arbitrary
      preferences.
    - **Each marker is a separate step**, not one boolean. A file that already
      carries `[1]` must still receive a later correction: gating every future fix
      behind the first marker would ship it to new installs only and leave every
      existing user on the broken value — the exact failure this function exists to
      prevent. Adding a correction therefore means adding a **new** marker.

    Marker history:

    - `1` (2026-11-30) — `web_search_enabled: false` → `true`; a
      `scope: "conversation"` + visibility 0 pair adopted the master visibility.
    - `2` (2026-12-06) — `scope: "all"` + visibility 0 also adopted the master
      visibility. The shipped default was that contradictory pair, so this is not a
      hypothetical: users reported it as "the wallpaper disappears when I search"
      and, separately, "when I launch a model". Both just open a conversation.
      `scope: "new-chat"` is left alone — hiding the picture there is what that
      scope says.
    - `3` (2026-12-12) — `instance_port_start: 8080` → `9931`, and the matching
      end of the shipped 8080–8090 range → 10031. Upstream changed `--port`'s
      default from 8080 to 9931 because 8080 is the most common *tool* port on a
      developer machine; a model server that grabs it breaks the surrounding
      environment. Only the exact shipped pair is migrated, so a range the user
      actually chose is never rewritten.
    - `4` (2026-12-30) — `web_search_provider: "wikipedia"` → `"bing"`. Wikipedia
      now answers HTTP 403 robot policy and has no current web coverage, so the
      shipped default looked like "search returns nothing". Only the exact old
      default is migrated; once, so a later manual choice of Wikipedia sticks.
    """
    applied = cfg.get("_default_migrations")
    applied_list = [m for m in applied if isinstance(m, int)] if isinstance(applied, list) else []

    from copy import deepcopy

    updated = deepcopy(cfg)
    notes: list[str] = []

    if 1 not in applied_list:
        # Search shipped disabled and unusable (it also required a hand-configured
        # endpoint). It is the in-app switch that now expresses the user's intent.
        if updated.get("web_search_enabled") is False:
            updated["web_search_enabled"] = True
            notes.append("web_search_enabled: false -> true (search now ships usable)")

        # An image with `scope: conversation` but zero conversation visibility shows
        # nothing anywhere.
        scope = str(updated.get("wallpaper_scope") or "")
        if (
            updated.get("chat_background_image")
            and scope == "conversation"
            and updated.get("wallpaper_conversation_visibility") == 0
        ):
            updated["wallpaper_conversation_visibility"] = updated.get(
                "wallpaper_visibility", DEFAULT_CONFIG["wallpaper_visibility"]
            )
            notes.append(
                "wallpaper_conversation_visibility: 0 -> master visibility "
                "(scope was 'conversation', so the picture could never appear)"
            )

    if 2 not in applied_list:
        # `scope: "all"` is a promise about *pages*; the conversation slider is only
        # a strength. A stored 0 therefore must not silently cancel the promise —
        # and the shipped default was exactly that pair, so real files carry it.
        # `new-chat` is deliberately excluded: "hide it in conversations" is the
        # whole meaning of that scope.
        scope = str(updated.get("wallpaper_scope") or "")
        if (
            updated.get("chat_background_image")
            and scope == "all"
            and updated.get("wallpaper_conversation_visibility") == 0
        ):
            updated["wallpaper_conversation_visibility"] = updated.get(
                "wallpaper_visibility", DEFAULT_CONFIG["wallpaper_visibility"]
            )
            notes.append(
                "wallpaper_conversation_visibility: 0 -> master visibility "
                "(scope was 'all', so the shipped pair contradicted itself)"
            )

    if 3 not in applied_list:
        # The shipped range was 8080–8090; only that exact pair is migrated. A user
        # who moved the start but kept the end (or the opposite) made a choice, and
        # rewriting one half of it would silently shrink their range.
        if (
            updated.get("instance_port_start") == 8080
            and updated.get("instance_port_end") == 8090
        ):
            updated["instance_port_start"] = DEFAULT_CONFIG["instance_port_start"]
            updated["instance_port_end"] = DEFAULT_CONFIG["instance_port_end"]
            notes.append(
                "instance_port_start/end: 8080-8090 -> "
                f"{DEFAULT_CONFIG['instance_port_start']}-{DEFAULT_CONFIG['instance_port_end']} "
                "(8080 is the most common tool port; upstream moved its own default off it)"
            )

    if 4 not in applied_list:
        # Only the shipped default is rewritten. A user who later chooses Wikipedia
        # again keeps it, because the marker is written once and never repeated.
        if str(updated.get("web_search_provider") or "").strip().lower() == "wikipedia":
            updated["web_search_provider"] = DEFAULT_CONFIG["web_search_provider"]
            notes.append(
                "web_search_provider: wikipedia -> bing "
                "(the old keyless default has no general web results)"
            )

    updated["_default_migrations"] = [
        *applied_list, *[m for m in (1, 2, 3, 4) if m not in applied_list]
    ]
    if notes:
        LOGGER.info(
            "applied one-time default updates (%s): %s", CONFIG_FILE, "; ".join(notes)
        )
    return updated


def load_config() -> dict[str, Any]:
    """加载配置，不存在则用默认值创建。

    ``LUNARSHROUD_LAUNCHER_PORT`` 环境变量存在且合法时，``launcher_port``
    以它为准（Tauri 外壳启动 sidecar 时注入自己探测用的同一端口，
    保证"外壳探测端口"与"后端监听端口"永远来自同一个决策点）。
    覆盖只作用于本进程内存，**不回写** config.json —— 用户的文件值保持原样。
    """
    global _env_port_override_value
    cfg = _load_config_from_file()
    override = _env_port_override()
    _env_port_override_value = override
    if override is not None and cfg.get("launcher_port") != override:
        LOGGER.warning(
            "launcher_port 以环境变量 LUNARSHROUD_LAUNCHER_PORT=%d 为准"
            "（config.json 中的 %r 不改写）",
            override,
            cfg.get("launcher_port"),
        )
        cfg["launcher_port"] = override
    return cfg


def _env_port_override() -> int | None:
    """读取并校验 LUNARSHROUD_LAUNCHER_PORT；缺失/非法一律返回 None（不生效）。"""
    raw = os.environ.get("LUNARSHROUD_LAUNCHER_PORT", "").strip()
    if not raw:
        return None
    try:
        port = int(raw)
    except ValueError:
        LOGGER.warning("LUNARSHROUD_LAUNCHER_PORT=%r 不是整数，忽略", raw)
        return None
    if not 1 <= port <= 65535:
        LOGGER.warning("LUNARSHROUD_LAUNCHER_PORT=%d 超出 1-65535，忽略", port)
        return None
    return port


def _quarantine_unparsable_config(reason: str) -> dict[str, Any]:
    """把读不懂的 config.json 改名为 .corrupt 保留取证，再用默认值继续启动。

    重建本身写不了盘也不能抛：lifespan 之外，``main`` 在**导入期**就会调
    ``get_config()``（算 LISTENING_PORT / 可信来源表），异常穿透就是
    "后端启动失败"，而用户连日志都看不到（AGENTS §2.12 / §2.16）。
    """
    backup = CONFIG_FILE.with_name(CONFIG_FILE.name + ".corrupt")
    try:
        os.replace(CONFIG_FILE, backup)
    except OSError:
        LOGGER.exception(
            "config.json 无法解析（%s）且隔离失败，使用内存默认配置", reason
        )
        return DEFAULT_CONFIG.copy()
    LOGGER.warning(
        "config.json 无法解析（%s），已备份为 %s 并重建默认配置", reason, backup.name
    )
    try:
        save_config(DEFAULT_CONFIG)
    except OSError:
        LOGGER.exception("默认配置写盘失败；本次仅使用内存默认值")
    return DEFAULT_CONFIG.copy()


def _read_config_text() -> str | None:
    """解出 config.json 的文本；解不出返回 ``None``（调用方按损坏处理）。

    ``UnicodeDecodeError`` 既不是 ``json.JSONDecodeError`` 也不是 ``OSError``，
    所以只捕获那两者的旧版本会让它直接穿透到模块导入 —— 记事本用 ANSI(GBK)
    或 Unicode 保存过含中文路径的配置，就足以让整个后端起不来。
    UTF-16 只在**带 BOM**时才尝试：无 BOM 时任意偶数字节的 GBK 内容也能"解成功"，
    得到一串乱码，那比明确失败更糟。
    """
    raw = CONFIG_FILE.read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            return None
    try:
        # utf-8-sig：记事本/Set-Content -Encoding utf8 会写 BOM，带 BOM 的配置
        # 曾是"整个文件被当损坏、静默重建默认值"的根因。
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def _load_config_from_file() -> dict[str, Any]:
    """加载 config.json，不存在则用默认值创建（不含环境变量覆盖逻辑）。"""
    global _config_load_failed
    ensure_dirs()
    # 启动时清扫中断遗留的 .tmp 写入件：放在这里而不是 lifespan，
    # 因为所有入口（后端进程、工具脚本）都必经这一次配置加载。
    cleanup_orphan_tmp_files(DATA_DIR)
    if not CONFIG_FILE.exists():
        save_config(DEFAULT_CONFIG)
        return DEFAULT_CONFIG.copy()
    try:
        text = _read_config_text()
    except OSError as exc:
        # 读不了不等于损坏：可能是 AV/共享锁、ACL 或路径被替换成目录。
        # 绝不能在后续保存时用默认值覆盖真实配置 —— 标记后 update_config 拒绝落盘。
        _config_load_failed = True
        LOGGER.warning(
            "无法读取配置文件 %s（%s）；本次使用默认值，且不会覆盖原文件",
            CONFIG_FILE,
            exc,
        )
        return DEFAULT_CONFIG.copy()
    if text is None:
        return _quarantine_unparsable_config("不是 UTF-8/UTF-16 编码")
    try:
        cfg = json.loads(text)
    except json.JSONDecodeError:
        return _quarantine_unparsable_config("JSON 语法错误")
    try:
        # 合并默认值（新增的默认键也能生效），只保留已知键，
        # 避免历史遗留的未知键被继续持久化；并修复旧配置中的坏值
        merged = DEFAULT_CONFIG.copy()
        if isinstance(cfg, dict):
            merged.update({k: v for k, v in cfg.items() if k in DEFAULT_CONFIG})
        # Defaults that were **wrong** in an earlier release cannot be fixed by
        # editing `DEFAULT_CONFIG`: an existing file carries the old value, so the
        # merge above keeps it and the user sees no change. This runs once, guarded
        # by a marker stored in the file (see the docstring).
        merged = _apply_one_time_default_updates(merged)
        repaired = validate_config(merged, repair=True)
        if repaired != cfg:
            save_config(repaired)
        return repaired
    except OSError as exc:
        # 回写修复结果失败同样不等于损坏：不能覆盖原文件，但**必须使用已修复的
        # 值**。旧实现返回 merged（未经 validate_config 的原始字典），于是只读
        # 配置里的 startup_timeout="not-a-number" 会进入监控线程、非法
        # launcher_host 会进入 uvicorn 的 bind。修复结果只在磁盘上缺失，内存里
        # 没有任何理由继续使用已知非法的值。
        _config_load_failed = True
        LOGGER.warning(
            "配置文件回写失败（%s）；本次使用已修复的内存配置，且不会覆盖原文件",
            exc,
        )
        return repaired


def save_config(cfg: dict[str, Any]) -> None:
    """保存配置到文件"""
    cfg = validate_config(cfg)
    ensure_dirs()
    atomic_write_json(CONFIG_FILE, cfg, dumper=json.dump)


# 全局配置单例（首次导入时加载）
_config: dict[str, Any] | None = None
# 配置文件存在但读取失败（锁/权限/路径类型）。此时内存里是默认值，后续保存
# 必须拒绝，否则会把用户真实配置覆盖成默认值。
_config_load_failed = False

# update_config 的"读-改-写-重绑"必须整体串行：并发 PUT 各自基于旧快照
# 计算 candidate，后落盘者会把先落盘者的键覆盖回去，静默丢更新。
_update_lock = threading.Lock()

# `LUNARSHROUD_LAUNCHER_PORT` 的生效值（None = 没有覆盖）。
#
# 记下来是为了把它**排除在落盘之外**：`load_config` 把覆盖写进内存 cfg，而
# `update_config` 用 `dict(get_config())` 当基线做读-改-写，于是用户改任何一个
# 无关设置（换主题、改字体）都会顺手把这个环境变量的值固化进 config.json。
# 后果是下一次不带该环境变量启动时后端去绑一个错误的端口，或者与外壳探测的端口
# 不一致 —— 2026-11-26 在打包态实测到：手动用
# `LUNARSHROUD_LAUNCHER_PORT=17777` 起了一次后端并保存了一次设置，config.json
# 里就留下了 `launcher_port: 17777`，随后正常启动外壳时后端抢不到端口、以
# exit code 3 退出，界面只报"后端启动失败"。
_env_port_override_value: int | None = None


def get_config() -> dict[str, Any]:
    """获取全局配置单例"""
    global _config
    if _config is None:
        _config = load_config()
    return _config


def reload_config() -> dict[str, Any]:
    """Re-read config.json after an out-of-band restore.

    A restore that changed config.json must not leave the previous in-memory
    singleton (port/theme/close_to_tray) active until the next restart.
    """
    global _config, _config_load_failed
    with _update_lock:
        _config_load_failed = False
        _config = _load_config_from_file()
        return _config


def update_config(updates: dict[str, Any]) -> dict[str, Any]:
    """更新配置项并持久化（仅接受已知配置键，防止污染 config.json）"""
    unknown = [key for key in updates if key not in DEFAULT_CONFIG]
    if unknown:
        raise ValueError(f"unsupported config key(s): {', '.join(sorted(unknown))}")
    if _config_load_failed:
        # 当前内存配置来自"读取失败后的默认值"；保存会把用户真实配置覆盖掉。
        raise ValueError(
            "configuration file could not be read; refusing to overwrite it with "
            "defaults. Fix the file permission/lock and restart the launcher."
        )
    global _config
    # 读-改-写-重绑整体持锁：否则并发 PUT 各自基于旧快照算 candidate，
    # 后落盘者会把先落盘者的键覆盖回去 —— 静默丢更新。
    with _update_lock:
        candidate = dict(get_config())
        candidate.update(updates)
        validated = validate_config(candidate)
        # The env override is process-scoped, so it must not be written to the file.
        # `get_config()` above already folded it into `candidate`; restore the file's
        # own value in a **copy** and persist that copy. `validated` keeps the override
        # in memory so this process keeps listening where the shell probes — the whole
        # point of the override. Without this split, changing an unrelated setting
        # (theme, font) while the shell had injected a port rewrote the user's
        # `launcher_port`; see the note on `_env_port_override_value`.
        to_persist = validated
        if _env_port_override_value is not None:
            to_persist = dict(validated)
            to_persist["launcher_port"] = _load_config_from_file().get(
                "launcher_port", DEFAULT_CONFIG["launcher_port"]
            )
        # 重绑模块全局，而不是 clear() + update() 就地改。
        # 就地改会在这两行之间把共享单例暴露成空 dict：并发的
        # process_manager.py:221 直接 cfg["llama_server_path"] 会 KeyError → 500，
        # 用 .get() 的调用点则会静默回落默认值。名字重绑是原子的，
        # 且已经拿到旧 dict 的调用者读到的是"上一份完整配置"，不是半成品。
        #
        # 先落盘再重绑：持久化失败时内存配置保持不变，
        # 不会出现"界面显示已保存、重启后又是旧值"。
        save_config(to_persist)
        _config = validated
        return _config
