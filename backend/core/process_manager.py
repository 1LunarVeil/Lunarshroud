"""进程管理器

管理 llama-server 子进程的生命周期：
- 启动（参数校验 → 端口探测 → Popen → 就绪探测）
- 停止（优雅停止 → 强制 kill）
- 重启
- 日志收集（环形缓冲 + WebSocket 推送）
- 状态变更广播
"""
from __future__ import annotations

import ipaddress
import json
import logging
import os
import socket
import subprocess
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, TextIO

import config as _config
import httpx
from config import get_config

from core import history_store
from core.config_resolver import model_identity, model_variant_key
from core.gpu_fit import prepare_launch_params
from core.param_builder import (
    build_argv,
    build_command_string,
    effective_api_key,
    effective_host_and_key,
    find_forbidden_extra_args,
    fit_is_on,
    split_cli_snippet,
    validate_api_key_files,
    validate_extra_managed_values,
    validate_param_values,
)
from core.param_schema import SPEC_TYPES_REQUIRING_DRAFT_MODEL, split_multi_value
from core.probe_target import refuse_non_loopback
from core.server_probe import (
    list_devices,
    probe_server_cached,
    resolve_server_path,
    sanitized_child_env,
    system_tool,
)

LOGGER = logging.getLogger("lunarshroud.backend.processes")

# 附加参数（手填的自由文本）最多允许拆出多少个片段：给它一个上限，
# 免得一个手滑的粘贴把命令行撑到无法诊断的长度。
MAX_EXTRA_ARG_TOKENS = 64

# 启动前能力探测的超时（秒）。``server_probe.DEFAULT_TIMEOUT`` 是 15s，
# 而一次启动最多要等 --help + --version 两轮；探测失败仅仅意味着"这次没有
# 能力表可用"，不值得把一次本来能成功的启动拖成看起来像界面死了。
LAUNCH_PROBE_TIMEOUT = 5.0

#: How long ``start_instance`` watches a freshly launched child for an early
#: bind failure or the server's own listening line before returning control to
#: the normal readiness monitor.  Port conflicts exit almost immediately; a
#: healthy server prints "listening on" before loading the model.
_BIND_OUTCOME_TIMEOUT_SECONDS = 1.0

#: Name prefixes of instances the launcher starts **for its own features** rather
#: than for a conversation. Such a process is an ordinary llama-server (same argv
#: builder, same port pool, same stop path) but it must never appear where a model
#: is chosen: picking it in Chat or routing a gateway request to it produces a 400
#: because the endpoints it serves are not `/v1/chat/completions`.
#:
#: Kept here as one tuple so `is_serving_model`, the knowledge service's
#: `_reuse_running`, and the test doubles that mirror this predicate all agree.
AUXILIARY_INSTANCE_PREFIXES = ("[KB] ", "[TTS] ")

# Windows 异常退出码。llama.cpp 在"草稿模型与主模型不兼容"这类情况下不会优雅
# 报错，而是直接段错误（实测：gemma 的 MTP 头配 Qwen 主模型 → 0xC0000005），
# 用户对着 3221225477 完全无从下手。
_WINDOWS_EXCEPTION_NAMES = {
    0xC0000005: "访问冲突 ACCESS_VIOLATION",
    0xC0000006: "入页错误 IN_PAGE_ERROR",
    0xC000001D: "非法指令 ILLEGAL_INSTRUCTION",
    0xC0000094: "整数除零 INTEGER_DIVIDE_BY_ZERO",
    0xC00000FD: "栈溢出 STACK_OVERFLOW",
    0xC0000409: "栈缓冲区越界 STACK_BUFFER_OVERRUN",
}

# llama-server 自己打出的、能直接指向死因的关键字（小写匹配）。
# 只用来判断"日志里是否已有明确死因"，不参与任何预测。
_FATAL_LOG_PATTERNS = (
    "cuda error",
    "out of memory",
    "ggml_abort",
    "ggml_assert",
    "abort()",
    "assertion",
    "failed to alloc",
    "could not allocate",
    "std::bad_alloc",
    "illegal memory access",
    "unspecified launch failure",
)


# 断言行 → 可行动的规避办法。只在**日志里确实出现这条断言**时才说，绝不预测
# "哪种组合会崩"（那是 llama.cpp 的内部状态，复刻必然误伤）。每条都对应一次
# 本机实测复现与实测规避，见 tests/test_crash_hint.py。
_ASSERT_WORKAROUNDS: tuple[tuple[str, str], ...] = (
    (
        "n_outputs_max",
        "这条断言在 llama.cpp v0.7.0（build 11698）上实测出现于「嵌入/池化模型 + "
        "单槽位（-np 1）且未开启嵌入端点」的组合：服务端把所有输入 token 都标成"
        "输出，超出了上下文预留的上限。规避：勾选「启用嵌入端点」（--embeddings），"
        "或把「并行槽位」设为 2 以上 —— 两种本机实测都能正常启动。",
    ),
)


def explain_fatal_line(fatal: str) -> str:
    """给认得的断言补一句规避办法；认不得就返回空串（不编造）。"""
    lowered = (fatal or "").lower()
    for needle, advice in _ASSERT_WORKAROUNDS:
        if needle in lowered:
            return advice
    return ""


# System32 工具与 llama-server 的路径解析都归 core.server_probe 一处实现，
# 理由见 system_tool / resolve_server_path 的文档。
# 实例落盘日志的单文件上限；超过则轮转出 .1（覆盖上一份）再开新文件。
# 单个备份足够：实例日志是排障材料，不是历史取证材料。
INSTANCE_LOG_MAX_BYTES = 5 * 1024 * 1024

# 允许作为健康探测目标的地址。
#
# 探测问的是"我刚启动的那个子进程起来了吗"，目标永远在本机。`instance.host`
# 却是用户可编辑的启动参数，所以这里用**白名单**而不是"排除 0.0.0.0"：
# 后者会放行任何写进来的域名或远程地址，让探测器替调用方对外发请求。
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})

# 健康探测的**主机常量表**：键是用户参数里可能出现的监听地址，值是唯一会被
# 拼进探测 URL 的字面量。不在表里的键回落到 127.0.0.1 —— 于是"探测哪个主机"
# 永远由这张表决定，用户输入只能在这几个常量之间选择，无法引入新目标。
# IPv6 字面量在这里就已经带上方括号：URL 里的 `::1` 不加括号会被 urlsplit
# 解析成 hostname=None（端口串变成 ":1:8080"），探测将永远失败。
_PROBE_HOSTS = {
    "127.0.0.1": "127.0.0.1",
    "localhost": "127.0.0.1",   # 探测直接连地址，不必再做一次名字解析
    "::1": "[::1]",
    "[::1]": "[::1]",
}

# 单条日志行的字符上限。llama-server/GGUF 元数据可能吐出一行几十 MB 的内容；
# 环形缓冲只限制行数，不限制单行大小，于是这一行会被原样 JSON 序列化进
# WebSocket、再塞进一个 DOM 文本节点。截断并显式标注，比让 UI 卡死好。
MAX_LOG_LINE_CHARS = 16 * 1024
# Byte budget for one instance's in-memory log buffer. The line count alone is
# not a memory bound: 100k configured lines x 16 KiB would be ~1.6 GiB.
MAX_LOG_BUFFER_BYTES = 8 * 1024 * 1024



def _rotate_instance_log_file(path: Path) -> None:
    """把超限的实例日志挪成 .1（覆盖旧备份）。失败不影响主流程。"""
    try:
        os.replace(path, path.with_name(path.name + ".1"))
    except OSError:
        pass


def _gpu_devices_for_fit() -> list[dict[str, Any]] | None:
    """GPU headroom for the launcher-side ctx fit; None when unreadable."""
    try:
        from core.gpu_monitor import get_monitor

        return get_monitor().snapshot_cached(max_age=2.0).gpus
    except Exception:  # noqa: BLE001 - no GPU data simply means no adaptation
        return None


def _child_env() -> dict[str, str]:
    """llama-server 子进程的环境：剔除全部 ``LUNARSHROUD_*``。

    会话令牌是经环境送到后端的（lib.rs:540-541）。子进程若继承它，等于把整套
    管理 API 的钥匙交给一个由用户指定路径的第三方构建 —— 它可以据此改写
    config.json 里的 llama_server_path，让**之后每一次启动**都执行自己的载荷，
    把一次性执行升级成持久化。子进程不需要其中任何一个变量。
    """
    return sanitized_child_env()


# OpenVINO 后端的设备不是用 `--device` 选的，而是读 `GGML_OPENVINO_DEVICE`
# 环境变量（实测 b11929：传 `--device OPENVINO1` 会直接报错
# "OPENVINO1 is not the selected OpenVINO device (CPU). The OpenVINO device is
# chosen with the GGML_OPENVINO_DEVICE environment variable, not -dev"）。
#
# 用户在参数面板「计算设备」里看到的设备名来自 `--list-devices`（OPENVINO0/1/2…），
# 但**真正的取值**是这些设备背后的 `GGML_OPENVINO_DEVICE` 值（CPU / GPU.0 / GPU.1…），
# 后者写在 `--list-devices` 每行描述的前缀里。所以启动器必须做一次翻译：
# 设备的显示名 → 环境变量值；翻不出来就明确报错，绝不静默用错设备。
OPENVINO_DEVICE_ENV = "GGML_OPENVINO_DEVICE"
_OPENVINO_DEVICE_PREFIX = "GGML_OPENVINO_DEVICE="


def _is_openvino_build(server_path: str) -> bool:
    """这份 llama-server 是不是 OpenVINO 后端。

    判据是同级 `ggml-openvino.dll`（权威），不是目录名——用户可能把 exe 拷到
    任意目录。只用于决定"设备怎么传给后端"，判错时最坏结果是继续用 `--device`，
    不会执行任何额外代码。
    """
    try:
        directory = Path(server_path).parent
    except (OSError, TypeError, ValueError):
        return False
    return (directory / "ggml-openvino.dll").is_file()


def _is_rocm_build(server_path: str | None) -> bool:
    """这份 llama-server 是不是 ROCm/HIP 后端（判据：同级 ggml-hip.dll）。"""
    if not server_path:
        return False
    try:
        directory = Path(server_path).parent
    except (OSError, TypeError, ValueError):
        return False
    return (directory / "ggml-hip.dll").is_file()


def openvino_device_env_value(device_name: str, devices: list[dict[str, Any]]) -> str:
    """把 ``--list-devices`` 的设备名翻译成 ``GGML_OPENVINO_DEVICE`` 的取值。

    例：``OPENVINO1`` → ``GPU.0``（描述里写着
    ``GGML_OPENVINO_DEVICE=GPU.0 - NVIDIA GeForce RTX 5060 ...``）。
    找不到该设备或描述里没有这个前缀时返回空串，由调用方拒绝启动——
    猜一个设备等于让用户以为自己在用 GPU、实际在跑 CPU。
    """
    wanted = str(device_name or "").strip()
    if not wanted:
        return ""
    for device in devices or []:
        if str(device.get("name") or "").strip() != wanted:
            continue
        description = str(device.get("description") or "")
        if _OPENVINO_DEVICE_PREFIX not in description:
            return ""
        after = description.split(_OPENVINO_DEVICE_PREFIX, 1)[1]
        value = after.split(" - ", 1)[0].strip()
        # `--list-devices` 给**当前选中**的设备加 " (selected)" 后缀
        # （实测：`GGML_OPENVINO_DEVICE=CPU (selected) - AMD Ryzen 9 ...`）。
        # 它只是显示标记，不是设备值的一部分；带进环境变量会让 OpenVINO
        # 认为设备名非法。
        for marker in (" (selected)", "(selected)"):
            if value.endswith(marker):
                value = value[: -len(marker)].strip()
        return value
    return ""


def last_fatal_log_line(instance: Instance) -> str:
    """从实例日志尾部找出最能说明死因的一行；找不到返回空串。

    退出码本身几乎没有信息量（`exit=3221226505` 没人看得懂），而真正的死因
    通常就在 llama-server 自己打出的最后几行里 —— 实测 8GB 卡上 9B 模型配
    `-c 32768` 崩在首次推理，界面上只有裸退出码，而 `CUDA error: device not
    ready` 就在它上一行，用户必须点进日志页才看得见。
    """
    for entry in reversed(list(instance.logs)):
        # system 行是我们自己写的状态记录，不是进程的死因
        if entry.source == "system":
            continue
        text = entry.line.strip()
        if not text:
            continue
        lowered = text.lower()
        if any(pattern in lowered for pattern in _FATAL_LOG_PATTERNS):
            return text[:300]
    return ""


def server_reported_listening(instance: Instance) -> bool:
    """llama-server 自己是否已经说过"我在监听了"。

    这是判断"探测为什么失败"的分水岭：说过 listening 却探测不通，方向是
    端口/地址不一致或进程随后卡死；没说过，才是模型真的还没加载完。

    **必须快照**（``list(...)``）。``logs`` 是 ``deque``，``_read_stdout``
    线程在另一端持续 ``append``；直接迭代会在"监控线程正走到超时分支、子进程
    仍在打印加载进度"时抛 ``RuntimeError: deque mutated during iteration``。
    这个异常从 ``describe_probe_failure`` 冒出去会跳过监控线程里的
    ``_terminate_process_tree`` / ``_release_port`` / ``_finalize_process_resources``
    —— 结果是活的 llama-server 没人回收、FAILED 记录因持有活句柄免于裁剪、
    端口预留永不释放（实测复现）。本文件其它读点是 ``reversed(list(...))`` 与
    ``list(self.logs)``，这里是唯一的例外。
    """
    return any(
        "listening on" in entry.line
        for entry in list(instance.logs)
        if entry.source != "system"
    )


def describe_probe_failure(instance: Instance) -> str:
    """把"就绪探测到底为什么没通过"写清楚；只有一句"启动超时"等于没说。"""
    attempts = instance._probe_attempts
    last = instance._last_probe or "无（一次都没探测到）"
    if server_reported_listening(instance):
        reading = (
            "但 llama-server 自己已经报告 listening，也就是进程在监听而启动器连不上它的 "
            "/health —— 优先怀疑端口被别的进程占用、或探测目标与实际监听地址不一致，"
            "**不要**当成模型加载失败去排查"
        )
    else:
        reading = "llama-server 尚未报告 listening，多半是模型确实没有加载完（显存不足、文件过大或磁盘慢）"
    return f"；共探测 {attempts} 次，最后一次 {last}。{reading}"


def append_crash_detail(instance: Instance) -> None:
    """给正在崩溃的实例补上「具体死因 + 人话翻译」。

    启动失败和运行中崩溃**两条路径共用这一份实现** —— 此前翻译只挂在启动路径
    上，结果最常见的那一类（加载成功、就绪通过、第一次推理才崩）反而只剩一个
    裸退出码。合成一个函数是为了让"某条路径忘了调"不再可能。
    """
    fatal = last_fatal_log_line(instance)
    if fatal:
        instance.error_message = f"{instance.error_message}；最后一条错误输出：{fatal}"
        advice = explain_fatal_line(fatal)
        if advice:
            instance.error_message = f"{instance.error_message} —— {advice}"
    hint = explain_startup_crash(
        instance.exit_code,
        instance.params,
        concrete_cause_found=bool(fatal),
    )
    if hint:
        instance.error_message = f"{instance.error_message} —— {hint}"


def explain_startup_crash(
    exit_code: int | None,
    params: dict[str, Any],
    *,
    concrete_cause_found: bool = False,
) -> str:
    """把异常退出码翻译成可行动的说明；没有把握时返回空串（不乱猜）。

    判据是 llama.cpp 自己的 ``common_speculative_are_compatible``：草稿模型与
    目标模型必须**词表一致**（vocab 类型、BOS/EOS token、vocab 大小差 ≤128、
    token 文本相同）。不满足时它只打一行 SPC_WRN，而某些路径会直接崩 ——
    所以我们不去预测"哪个组合合法"（会误伤），只在真的崩了之后给人一句线索。

    ``concrete_cause_found`` 为真时只报异常名、不再追加"常见原因"：日志里已经
    有具体死因（如 CUDA 显存分配失败）的情况下，还去怪 mmproj/草稿词表就是
    把用户往错方向带 —— 实测那次崩溃就是显存不够，而 mmproj 恰好挂着。
    """
    if exit_code is None:
        return ""
    code = exit_code & 0xFFFFFFFF
    name = _WINDOWS_EXCEPTION_NAMES.get(code)
    if name is None:
        return ""
    hint = f"进程崩溃：{name}（0x{code:08X}）"
    if concrete_cause_found:
        return hint
    if str(params.get("model_draft", "")).strip():
        hint += (
            "。常见原因：草稿模型与主模型不兼容 —— llama.cpp 要求两者词表一致"
            "（vocab 类型、BOS/EOS、token 文本），不满足时可能直接崩溃而不是报错。"
            "请确认草稿模型与该主模型是同一系列 / 同一词表。"
        )
    if str(params.get("mmproj", "")).strip():
        hint += " 另外请确认 mmproj 与主模型配套。"
    return hint


# ========== 状态枚举 ==========

def supports_vision(params: Mapping[str, Any] | None) -> bool:
    """这台实例能不能接收图片输入。

    判据只有一条：**启动参数里给了 mmproj**。不能看同目录有没有 mmproj 文件
    —— 文件存在但没传给 llama-server 时它照样只接受文本；也不能看主模型
    名字里有 "vl"/"vision" —— 那只是命名习惯，不是能力承诺。

    实测依据（llama-server b11698）：不带 `--mmproj` 时 `/props` 返回
    `modalities: {vision: false, ...}`，即使同目录有 mmproj 文件。

    `no_mmproj=True` 显式禁用时返回 False，与"没给"同一个结论 ——
    两者都不产生视觉能力。
    """
    if not isinstance(params, Mapping):
        return False
    if params.get("no_mmproj"):
        return False
    value = params.get("mmproj")
    return isinstance(value, str) and bool(value.strip())


# 前端唯一允许执行的三类工具（与 frontend/js/chat_tools.mjs 的
# READ_ONLY_TOOLS、backend/core/chat_tools.py 的 READ_ONLY_TOOLS 三处一致）。
# 写文件 / 执行命令不在其中，所以即使实例用 `--tools all` 启动，这里也只回
# 这三个名字 —— 界面上不会有"能点但不敢点"的按钮。
READ_ONLY_TOOL_NAMES = frozenset({"read_file", "file_glob_search", "grep_search"})


def declared_read_only_tools(argv: list[str] | None) -> list[str]:
    """实例启动参数里声明了哪些**只读**工具。

    解析 ``--tools a,b`` 与 ``--tools=a,b``，``all`` 展开成全部只读工具。
    只回只读的那几个：``llama-server`` 的 ``--tools`` 里如果还有写类工具，
    本产品不执行它们，也就不该告诉前端"这台实例有这个能力"。
    """
    if not argv:
        return []
    value = ""
    for index, token in enumerate(argv):
        text = str(token)
        if text == "--tools" and index + 1 < len(argv):
            value = str(argv[index + 1])
            break
        if text.startswith("--tools="):
            value = text[len("--tools="):]
            break
    names = {item.strip() for item in value.split(",") if item.strip()}
    if "all" in names:
        return sorted(READ_ONLY_TOOL_NAMES)
    return sorted(names & READ_ONLY_TOOL_NAMES)


class InstanceStatus(str, Enum):
    IDLE = "idle"              # 待启动（保留用于未来）
    STARTING = "starting"      # 启动中（已 Popen，等待就绪）
    RUNNING = "running"        # 运行中
    STOPPING = "stopping"      # 停止中
    STOPPED = "stopped"        # 已停止
    FAILED = "failed"          # 启动失败或异常退出


# ========== 日志条目 ==========

@dataclass
class LogEntry:
    timestamp: float           # Unix 时间戳
    source: str                # stdout / stderr / system
    line: str                  # 日志内容


_CTX_CLI_FLAGS = ("-c", "--ctx-size")
_NGL_CLI_FLAGS = ("-ngl", "--gpu-layers")
_FIT_CLI_FLAGS = ("--fit",)
_FIT_TARGET_CLI_FLAGS = ("--fit-target",)


def _last_cli_value(tokens: list[str], flags: tuple[str, ...]) -> str | None:
    """Last value written for any of ``flags`` (llama-server is last-wins).

    Both ``flag value`` and ``flag=value`` spellings are recognised, because
    ``extra_args`` is free text and upstream accepts both. A bare flag at the end
    has no value and is returned as ``""`` so validation can reject it instead of
    silently ignoring the override.
    """
    value: str | None = None
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if not isinstance(token, str):
            index += 1
            continue
        head, sep, tail = token.partition("=")
        if head in flags:
            if sep:
                value = tail
                index += 1
                continue
            if index + 1 < len(tokens):
                value = str(tokens[index + 1])
                index += 2
                continue
            value = ""
        index += 1
    return value


def _flag_present(tokens: list[str], flags: tuple[str, ...]) -> bool:
    for token in tokens:
        if not isinstance(token, str):
            continue
        if token.partition("=")[0] in flags:
            return True
    return False


def _ctx_size_from_argv(argv: list[str]) -> int | None:
    raw = _last_cli_value(argv, _CTX_CLI_FLAGS)
    if raw is None:
        return None
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _validate_managed_override_values(extra_tokens: list[str]) -> None:
    """Validate the last-wins values extra_args is allowed to override."""
    validate_extra_managed_values(
        extra_tokens,
        ctx_flags=_CTX_CLI_FLAGS,
        ngl_flags=_NGL_CLI_FLAGS,
        fit_flags=_FIT_CLI_FLAGS,
    )


def _parse_extra_tokens(params: Mapping[str, Any]) -> list[str]:
    raw = params.get("extra_args", "")
    if isinstance(raw, str) and raw.strip():
        return split_cli_snippet(raw)
    return []


def _final_launch_warnings(
    *,
    params: Mapping[str, Any],
    extra_tokens: list[str],
    argv: list[str],
    fit_warnings: list[str],
    launch_ctx: int,
    effective_ctx: int,
) -> list[str]:
    """Make warnings describe the command line that will actually be launched.

    ``gpu_fit`` runs before ``extra_args`` are appended. If a trailing ``-c`` or
    ``-ngl`` changes what is effective, a warning that still names the fitted
    value would be a false statement. Drop that claim and state the real value /
    the override instead; never print a fitted value as if it were effective.
    """
    warnings = list(fit_warnings)
    extra_ctx = _flag_present(extra_tokens, _CTX_CLI_FLAGS)
    extra_ngl = _flag_present(extra_tokens, _NGL_CLI_FLAGS)
    extra_fit = _flag_present(extra_tokens, _FIT_CLI_FLAGS)
    extra_fit_target = _flag_present(extra_tokens, _FIT_TARGET_CLI_FLAGS)

    fit_raw = _last_cli_value(argv, _FIT_CLI_FLAGS)
    fit_now = fit_is_on({"fit": fit_raw}) if fit_raw is not None else fit_is_on(dict(params))

    if extra_ctx and (effective_ctx != launch_ctx or not warnings):
        # The fit warning names a context value that is not what -c ends up as.
        # Never keep a number that contradicts the launched command.
        warnings = [w for w in warnings if not str(w).startswith("GPU fit:")]
        warnings.append(
            "extra_args overrides the context size: "
            f"the effective -c is {effective_ctx}"
        )
    elif not extra_ctx and effective_ctx != launch_ctx and warnings:
        warnings = [w for w in warnings if not str(w).startswith("GPU fit:")]
        warnings.append(f"the effective context size is {effective_ctx}")

    panel_ngl = str(params.get("n_gpu_layers", "") or "").strip().lower()
    auto_ngl = ("", "-1", "auto")
    final_ngl_raw = _last_cli_value(argv, _NGL_CLI_FLAGS)
    if extra_ngl and final_ngl_raw is not None:
        final_ngl = str(final_ngl_raw).strip()
        if final_ngl and final_ngl.lower() not in ("-1", "auto"):
            # An explicit trailing -ngl makes llama.cpp abandon its own --fit
            # layer adjustment. Saying nothing here is how `-ngl 99` in
            # extra_args silently disabled the layer fitter.
            warnings = [w for w in warnings if "(-ngl omitted)" not in str(w)]
            if fit_now:
                warnings.append(
                    f"extra_args sets GPU layers -ngl {final_ngl}; "
                    "llama.cpp --fit will not adjust GPU layers automatically"
                )
            else:
                warnings.append(f"extra_args sets GPU layers -ngl {final_ngl}")
        elif fit_now and panel_ngl not in auto_ngl:
            warnings = [w for w in warnings if "(-ngl omitted)" not in str(w)]
            warnings.append(
                "extra_args sets -ngl auto; the explicit panel GPU layer count is overridden"
            )

    if extra_fit:
        if not fit_now:
            warnings.append(
                "extra_args sets --fit off; llama.cpp's own context/layer fitting is disabled"
            )
        elif not any("--fit" in str(w) for w in warnings):
            warnings.append(
                "extra_args overrides the --fit setting; it remains on in the final command"
            )
    if extra_fit_target and fit_warnings:
        warnings.append(
            "extra_args overrides --fit-target; the launcher's GPU-fit calculation "
            "used the panel value, not this trailing value"
        )
    return warnings


def finalize_launch_metadata(
    *,
    params: Mapping[str, Any],
    launch_prep: Mapping[str, Any],
    argv: list[str],
    extra_tokens: list[str] | None = None,
) -> dict[str, Any]:
    """Single source of truth for effective ctx + warnings after extra_args.

    Used by ``ProcessManager.start_instance`` and by the command preview route
    so the warning shown before launching cannot disagree with the argv that is
    actually launched (last-wins extra_args / GPU-fit interplay).
    """
    base_params = dict(params or {})
    effective_params = dict(launch_prep.get("params") or base_params)
    try:
        launch_ctx = max(0, int(effective_params.get("ctx_size") or 0))
    except (TypeError, ValueError):
        launch_ctx = 0
    effective_ctx = _ctx_size_from_argv(list(argv or []))
    if effective_ctx is None:
        effective_ctx = launch_ctx
    warnings = _final_launch_warnings(
        params=base_params,
        extra_tokens=(
            list(extra_tokens) if extra_tokens is not None else _parse_extra_tokens(base_params)
        ),
        argv=list(argv or []),
        fit_warnings=list(launch_prep.get("warnings") or []),
        launch_ctx=launch_ctx,
        effective_ctx=effective_ctx,
    )
    return {
        "effective_ctx_size": effective_ctx,
        "launch_ctx": launch_ctx,
        "warnings": warnings,
    }


# ========== 实例数据 ==========

@dataclass
class Instance:
    id: str                                   # 实例 UUID
    name: str                                 # 实例显示名（默认 = 模型文件名）
    preset_id: str | None                     # 来源预设 ID
    preset_name: str | None                   # 来源预设名
    params: dict[str, Any]                    # 运行参数快照
    argv: list[str]                           # 命令行 argv
    command_string: str                       # 可读命令行字符串
    restarted_from: str | None = None         # 重启来源实例 ID（重启链路追踪）
    # 本次启动实际使用的运行时（用户可切换多个 llama.cpp 构建）。
    # server_path 是解析后的绝对路径，重启必须沿用它而不是重新读全局配置。
    runtime_id: str | None = None
    runtime_label: str | None = None
    server_path: str | None = None
    # Logical model identity (manifest model: or local:<path>) and variant
    # (usually the filename stem). Paths alone change when a file moves; these
    # keys let history/instance grouping survive that.
    model_key: str | None = None
    variant_key: str | None = None
    # 反向指针：本实例已被哪一代替换。没有它，"重启"就没有"当前代次"的概念 ——
    # 对着一个已经换代的 ID 再按一次重启，会去抢同一端口并抛出莫名其妙的
    # "port is already in use"。见 restart_instance。
    replaced_by: str | None = None
    # 本实例所属重启链的**根**。重启必须按"逻辑实例"而不是"被点名的那一代"串行，
    # 否则从旧 ID 进来的线程和从当前 ID 进来的线程会各自解析链路，结果是两条
    # 记录同时标记 running、两个进程同时占同一个端口（实测复现，见 restart_instance）。
    chain_root: str | None = None
    status: InstanceStatus = InstanceStatus.IDLE
    process: subprocess.Popen | None = None
    pid: int | None = None
    port: int = 0
    host: str = "127.0.0.1"
    started_at: float | None = None
    stopped_at: float | None = None
    # 通过就绪探测的时刻。started_at 只代表"进程被创建了"，两者必须区分开：
    # 一个启动超时、从未服务过的实例，不该被显示成"运行了 1 分 1 秒"。
    ready_at: float | None = None
    exit_code: int | None = None
    error_message: str = ""
    # 非致命提示（例如"ROCm 构建退回了 CPU"）：实例本身正常运行，界面不该把它
    # 渲染成红色错误。前端在 `ui/src/features/observability/` 里按 `warnings`
    # 与 `error_message` 分开渲染（`dashboard.js` 是 1.0 的文件，2026-12-08 更正）。
    warnings: list[str] = field(default_factory=list)
    # Effective launch values after GPU-fit and extra_args last-wins overrides.
    # `params` keeps the user's requested values; these are what actually ran.
    effective_ctx_size: int | None = None
    # Never serialized/logged: the resolved bearer key (including --api-key-file
    # content) so the chat proxy can authenticate without re-reading secrets.
    effective_api_key: str = field(default="", repr=False)
    history_record_id: int | None = None  # 启动历史记录 ID（用于状态同步）
    logs: deque[LogEntry] = field(default_factory=lambda: deque(maxlen=5000))
    _log_buffer_max_lines: int = 5000
    _log_buffer_bytes: int = 0
    # `_append_log` 的"追加 + 计数 + 裁剪"必须原子完成：stdout 读线程、监控
    # 线程与 stop_instance（asyncio.to_thread）会并发追加同一个实例。无锁时
    # 字节计数会漂移（实测差一个数量级），§2.21 的字节预算失效。
    _log_buffer_lock: threading.Lock = field(
        default_factory=threading.Lock, repr=False
    )
    _log_subscribers: list[Callable[[LogEntry], None]] = field(default_factory=list)
    _monitor_thread: threading.Thread | None = None
    _stdout_thread: threading.Thread | None = None
    # 读线程在 process 被并发置空后仍需要这个句柄；finalize 只有在读线程
    # 已退出时才关闭/清空它。
    _stdout_stream: TextIO | None = field(default=None, repr=False)
    _stop_event: threading.Event = field(default_factory=threading.Event)
    _operation_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    _log_file: TextIO | None = field(default=None, repr=False)
    _log_file_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _log_persist_enabled: bool = field(default=True, repr=False)
    _log_persist_failed: bool = field(default=False, repr=False)
    # finalize/删除后永久停止落盘：迟到的 stdout 行不得重新打开日志文件。
    _log_persist_closed: bool = field(default=False, repr=False)
    # 就绪探测的留痕。曾经有一次启动超时：服务器 8 秒就打印了 listening，
    # 探测却失败约 100 次，而**一条记录都没留下** —— 事后连"是超时、被拒绝、
    # 还是返回了非 200"都无从判断，只能靠猜。这两个字段就是为了下次不用猜。
    _probe_attempts: int = field(default=0, repr=False)
    _last_probe: str = field(default="", repr=False)
    # 失败归因的缓存（见 to_dict）。只在 FAILED 时计算一次，避免 WS 每次推送
    # 都重跑一遍日志正则。
    _diagnosis: list[dict[str, str]] | None = field(default=None, repr=False)

    @property
    def model_path(self) -> str:
        """模型的绝对路径（来自启动参数的 `model` 键）。

        为什么要有这个属性：`to_dict()` 一直用 `self.params.get("model", "")`
        派生 `model_path`，但**对象本身没有这个属性**。网关
        （`api/gateway.py`、`api_server_admin.py`）直接用
        `getattr(inst, "model_path", "")`，于是永远拿到空串 ——
        `/v1/models` 返回空 id、按模型名路由一律 404。

        2026-11-02 实测缺陷。测试没抓到是因为当时的 FakeInstance 手动设了
        `self.model_path`，替身形状与真实对象不一致（假绿）。
        """
        try:
            return str(self.params.get("model") or "")
        except AttributeError:  # params 被外部改坏时的兜底
            return ""

    @property
    def is_serving_model(self) -> bool:
        """这台实例能否接受 `/v1/chat/completions`。

        embedding / rerank 实例虽然也是 llama-server，但不提供对话补全；
        网关与 Chat 的实例下拉都必须排除它们，否则用户选中后会收到 400。

        判据是启动参数里的 `embeddings` / `rerank`（与 param_schema 的 G6
        分组一致），外加启动器自己拉起的辅助服务约定的名字前缀
        （`AUXILIARY_INSTANCE_PREFIXES`：知识库 `[KB] ` 与语音 `[TTS] `）。

        前缀放在**一个元组**里而不是散在多处：网关、定时任务、实例下拉、
        `to_dict().serves_chat` 都读这个属性，而测试里的替身也复制了同一份
        判定 —— 两处各写一份字符串必然漂移（`test_api_server_gateway.py` 的
        FakeInstance 就是那份副本）。
        """
        try:
            params = self.params or {}
        except AttributeError:
            return True
        if params.get("embeddings") or params.get("rerank"):
            return False
        name = str(self.name or "")
        return not any(name.startswith(prefix) for prefix in AUXILIARY_INSTANCE_PREFIXES)

    def to_dict(self, include_logs: bool = False, log_limit: int = 200) -> dict[str, Any]:
        """转为字典（用于 API 响应）"""
        effective_ctx = getattr(self, "effective_ctx_size", None)
        if effective_ctx is None:
            effective_ctx = _ctx_size_from_argv(list(self.argv or []))
        if effective_ctx is None:
            try:
                effective_ctx = max(0, int(self.params.get("ctx_size") or 0))
            except (TypeError, ValueError):
                effective_ctx = 0
        try:
            context_size = max(0, int(effective_ctx or 0))
        except (TypeError, ValueError):
            context_size = 0
        d = {
            "id": self.id,
            "name": self.name,
            "preset_id": self.preset_id,
            "preset_name": self.preset_name,
            "restarted_from": self.restarted_from,
            "replaced_by": self.replaced_by,
            "chain_root": self.chain_root,
            "runtime_id": self.runtime_id,
            "runtime_label": self.runtime_label,
            "model_key": self.model_key,
            "variant_key": self.variant_key,
            "status": self.status.value,
            "pid": self.pid,
            "port": self.port,
            "host": self.host,
            "started_at": datetime.fromtimestamp(self.started_at).isoformat() if self.started_at else None,
            "stopped_at": datetime.fromtimestamp(self.stopped_at).isoformat() if self.stopped_at else None,
            "duration_seconds": (self.stopped_at - self.started_at) if (self.started_at and self.stopped_at) else (time.time() - self.started_at if self.started_at else 0),
            # 从未通过就绪探测的实例其实"没运行过"，给它一个 61 秒的
            # "运行时长"是在误导 —— 前端据此隐藏这一行。
            "ever_ready": self.ready_at is not None,
            "exit_code": self.exit_code,
            "error_message": self.error_message,
            "warnings": list(self.warnings),
            "model_path": self.params.get("model", ""),
            # 能否接受对话补全。前端（Chat 的实例下拉、网关的 /v1/models）
            # 靠它排除 embedding / rerank 实例 —— 那些也是 llama-server，
            # 但选中后发消息只会收到 400。
            #
            # 只回布尔，不回 `params` 整包：params 里含 api_key。
            "serves_chat": self.is_serving_model,
            "context_size": context_size,
            "effective_ctx_size": context_size,
            "command": self.command_string,
            # 图片附件只在这台实例真的带视觉编码器时才可用。判据是**启动参数
            # 里是否传了 mmproj**：llama-server 只有带 `--mmproj` 时才会把
            # `modalities.vision` 置 true（实测 b11698：文本模型返回 false，
            # 即使同目录躺着 mmproj 文件）。前端据此显示或置灰图片按钮 ——
            # 让用户传了图却收到 400，比按钮一开始就不可用糟得多。
            "supports_vision": supports_vision(self.params),
            # 实例声明了哪些**只读**内置工具。前端据此决定要不要在请求里附
            # tools 声明：模型看不到清单就不会发起调用；而把声明发给一个没启用
            # 工具的实例，只会让它请求一个不会被执行的能力。
            #
            # 只回工具名而不是整个 argv：argv 里还有路径、端口与凭据形态，前端
            # 需要的只是"有没有这个能力"。
            "declared_tools": declared_read_only_tools(self.argv),
        }
        if self.status == InstanceStatus.FAILED:
            if self._diagnosis is None:
                # 延迟导入：diagnostics 只依赖 core 里的只读模块，但放在函数内
                # 可以保证即使将来它反向需要 process_manager 也不会形成环。
                from core.diagnostics import diagnose_instance

                try:
                    self._diagnosis = diagnose_instance(self)
                except Exception:  # noqa: BLE001 - 归因失败不能把状态接口打成 500
                    LOGGER.warning(
                        "diagnosis failed for instance %s", self.id, exc_info=True
                    )
                    self._diagnosis = []
            d["diagnosis"] = self._diagnosis
        if include_logs:
            d["logs"] = [
                {"timestamp": e.timestamp, "source": e.source, "line": e.line}
                for e in list(self.logs)[-log_limit:]
            ]
        return d


# ========== 进程管理器 ==========

class ProcessManager:
    """单例进程管理器，管理所有实例"""

    def __init__(self, terminal_retention: int = 100) -> None:
        self._instances: dict[str, Instance] = {}
        self._lock = threading.RLock()
        self._terminal_retention = max(0, terminal_retention)
        # Reserve selected ports until the corresponding child has exited.
        # A bind probe alone has a race between selection and Popen.
        self._reserved_ports: set[tuple[str, int]] = set()
        # Manager-level listeners fire on every instance status change and
        # feed the /ws/instances broadcast (push instead of client polling).
        self._instance_change_listeners: list[Callable[[], None]] = []
        # Persisted child registry for orphan recovery after a backend crash.
        self._registry_lock = threading.RLock()
        self._orphans_reconciled = False
        self._orphan_reports: list[dict[str, Any]] = []
        # model path (normalized) -> pid of an unverified/undeniable leftover
        # that still blocks a duplicate start of the same model.
        self._unresolved_orphan_models: dict[str, int] = {}

    # ========== 实例查询 ==========

    def list_instances(self) -> list[Instance]:
        with self._lock:
            return list(self._instances.values())

    def get_instance(self, instance_id: str) -> Instance | None:
        with self._lock:
            return self._instances.get(instance_id)

    @staticmethod
    def _exited_with_port_conflict(instance: Instance) -> bool:
        """Classify an early exit using the existing diagnostics rules."""
        from core.diagnostics import diagnose_instance

        try:
            checks = diagnose_instance(instance)
        except Exception:
            LOGGER.warning(
                "port-conflict diagnosis failed for instance %s", instance.id, exc_info=True
            )
            return False
        return any(
            isinstance(check, dict) and check.get("code") == "port_in_use"
            for check in checks
        )

    def _await_initial_bind_outcome(self, instance: Instance) -> str:
        """Wait briefly, outside the instance lock, for bind success or exit."""
        deadline = time.monotonic() + _BIND_OUTCOME_TIMEOUT_SECONDS
        while True:
            if instance._stop_event.is_set() or instance.status in (
                InstanceStatus.STOPPING,
                InstanceStatus.STOPPED,
            ):
                return "stopped"
            process = instance.process
            if process is None or process.poll() is not None:
                return "exited"
            if server_reported_listening(instance):
                return "listening"
            reader = instance._stdout_thread
            if reader is not None and not reader.is_alive():
                # A closed pipe with a live process has no more startup output
                # to classify; readiness probing remains the monitor's job.
                return "settled"
            if time.monotonic() >= deadline:
                return "running"
            time.sleep(0.01)

    def _discard_conflicted_candidate(self, instance: Instance) -> None:
        """Finalize one auto-port attempt that lost the bind race."""
        process = instance.process
        if process is not None and process.poll() is not None:
            instance.exit_code = process.returncode
        instance.stopped_at = time.time()
        instance.status = InstanceStatus.FAILED
        with self._lock:
            self._instances.pop(instance.id, None)
        self._release_port(instance)
        self._finalize_process_resources(instance)

    # ========== 启动流程 ==========

    def start_instance(
        self,
        params: dict[str, Any],
        preset_id: str | None = None,
        preset_name: str | None = None,
        name: str | None = None,
        on_launched: Callable[[Instance], None] | None = None,
        restarted_from: str | None = None,
        chain_root: str | None = None,
        server_path: str | None = None,
        runtime_id: str | None = None,
        runtime_label: str | None = None,
    ) -> Instance:
        """启动一个新实例。

        Args:
            params: 参数字典
            preset_id: 来源预设 ID（可空）
            preset_name: 来源预设名（可空）
            name: 实例名（可空，默认用模型文件名）
            on_launched: 进程创建成功后的回调（在监控线程启动前调用，
                用于写入启动历史，避免快速退出的实例错过状态同步）
            restarted_from: 重启来源实例 ID（可空，用于重启链路追踪）

        Returns:
            Instance 对象

        Raises:
            ValueError: 参数校验失败或端口被占用
            FileNotFoundError: llama-server.exe 不存在或模型文件不存在
        """
        cfg = get_config()
        # 显式选择的 runtime profile 优先；没有则保持原有全局配置行为。
        llama_server_path = server_path or cfg["llama_server_path"]

        # Recover/clean leftover launcher-owned children from a crashed backend
        # before spawning anything new (a direct ProcessManager never went
        # through get_process_manager's startup reconcile).
        self._ensure_orphans_reconciled()
        requested_model = str(params.get("model") or "").strip()
        if requested_model:
            norm_requested = os.path.normcase(os.path.abspath(requested_model))
            if norm_requested in self._unresolved_orphan_models:
                # Never trust a stale in-memory blocker: re-inspect right before
                # refusing/spawning. A process that has exited (or can now be
                # verified and stopped) must not wedge this model for the whole
                # backend session.
                self.recheck_orphan_blockers(requested_model)
            blocker_pid = self._unresolved_orphan_models.get(norm_requested)
            if blocker_pid is not None:
                raise RuntimeError(
                    "a process from a previous launcher session (pid "
                    f"{blocker_pid}) may still be serving this model; its identity "
                    "could not be verified safely and it was left untouched, so "
                    "starting a duplicate is refused"
                )

        # 1. 校验
        llama_server_path = self._validate_start(params, llama_server_path)

        # 2. 端口处理：port=0 或未指定时自动分配。自动端口在探测后仍可能被
        #    外部进程抢占；只有这种 bind 失败才重试下一个未尝试端口。
        host = params.get("host", "127.0.0.1")
        requested_port = int(params.get("port", 0) or 0)
        auto_port = requested_port == 0
        base_params = dict(params)
        # Launcher-side VRAM-aware context fit for `fit=on` + explicit all-layer
        # requests. The user's saved params stay untouched; only the effective
        # argv gets the adjusted -c (or the fallback -ngl omission), and the
        # change is surfaced through instance warnings + launch log.
        launch_prep = prepare_launch_params(
            base_params, devices_provider=_gpu_devices_for_fit
        )
        effective_base_params = launch_prep["params"]
        extra_tokens = _parse_extra_tokens(base_params)
        tried_ports: set[int] = set()
        attempts = 0

        while True:
            # 加锁串行化端口探测，避免并发启动时两个请求抢到同一端口
            with self._lock:
                if auto_port:
                    try:
                        port = self.find_available_port(host, exclude=tried_ports)
                    except RuntimeError as exc:
                        if attempts:
                            raise RuntimeError(
                                f"{exc} after {attempts} bind conflict retry attempt(s)"
                            ) from None
                        raise
                    tried_ports.add(port)
                else:
                    port = requested_port
                    if attempts == 0 and self._is_port_in_use(host, port):
                        raise ValueError(f"port {host}:{port} is already in use")
                attempts += 1
                self._reserved_ports.add((host, port))

            params_for_instance = dict(base_params)
            params_for_instance["port"] = port
            argv_params = dict(effective_base_params)
            argv_params["port"] = port

            # 3. 构建 argv 并注册实例；任一失败都必须释放已预留的端口，
            #    否则它会永久占用自动分配范围或让后续显式启动误报冲突
            try:
                argv = build_argv(argv_params, llama_server_path)
                command_string = build_command_string(argv)
                launch_metadata = finalize_launch_metadata(
                    params=base_params,
                    launch_prep=launch_prep,
                    argv=argv,
                    extra_tokens=extra_tokens,
                )
                effective_ctx = int(launch_metadata["effective_ctx_size"])
                final_warnings = list(launch_metadata["warnings"])
                # Resolve the bearer credential from the final argv (including
                # --api-key-file). Only the in-memory Instance keeps it; it is
                # never serialized into to_dict/history/warnings/logs.
                resolved_api_key = effective_api_key(params_for_instance, argv)

                # 4. 创建实例（完整 UUID，避免截断 ID 碰撞时静默覆盖旧实例）
                instance_id = str(uuid.uuid4())
                model_path = params_for_instance.get("model", "")
                instance_name = name or (model_path.split("\\")[-1].split("/")[-1] if model_path else f"instance-{instance_id[:8]}")
                model_key = model_identity(model_path) if model_path else None
                variant_key = model_variant_key(model_path) if model_path else None

                instance = Instance(
                    id=instance_id,
                    name=instance_name,
                    preset_id=preset_id,
                    preset_name=preset_name,
                    params=dict(params_for_instance),
                    argv=argv,
                    command_string=command_string,
                    host=host,
                    port=port,
                    restarted_from=restarted_from,
                    chain_root=chain_root,
                    runtime_id=runtime_id,
                    runtime_label=runtime_label,
                    server_path=llama_server_path,
                    model_key=model_key,
                    variant_key=variant_key,
                    effective_ctx_size=effective_ctx,
                    effective_api_key=resolved_api_key,
                )
                # 日志环形缓冲按配置分配（config: log_buffer_lines，默认 5000）
                try:
                    buffer_lines = max(100, int(cfg.get("log_buffer_lines", 5000) or 5000))
                except (TypeError, ValueError):
                    buffer_lines = 5000
                instance.logs = deque()
                instance._log_buffer_max_lines = buffer_lines
                # OpenVINO 构建：把「计算设备」翻译成 GGML_OPENVINO_DEVICE。
                # 只在该构建确实是 OpenVINO 且有设备选择时才做；翻译不出来就拒绝
                # 启动——静默忽略会让用户以为在用 GPU，实际在跑 CPU。
                instance._openvino_device_env = ""
                requested_device = str(params_for_instance.get("device") or "").strip()
                if requested_device and _is_openvino_build(llama_server_path):
                    if "," in requested_device:
                        raise ValueError(
                            "OpenVINO 只支持单个计算设备（GGML_OPENVINO_DEVICE 只接受一个值）；"
                            "请只填一个设备名，例如 OPENVINO1"
                        )
                    available = list_devices(llama_server_path)
                    translated = openvino_device_env_value(requested_device, available)
                    if not translated:
                        names = ", ".join(str(d.get("name") or "") for d in available) or "（无）"
                        raise ValueError(
                            f"OpenVINO 构建不认识设备 {requested_device!r}；"
                            f"本机可用设备：{names}。请到「运行环境」页确认设备名。"
                        )
                    instance._openvino_device_env = translated
                # 实例日志是否落盘（config: persist_instance_logs）
                instance._log_persist_enabled = bool(cfg.get("persist_instance_logs", True))

                with self._lock:
                    self._instances[instance_id] = instance
                for warning in final_warnings:
                    instance.warnings.append(warning)
                    self._append_log(instance, "system", f"vram fit: {warning}")
                    LOGGER.warning("instance %s %s", instance_id, warning)
            except BaseException:
                with self._lock:
                    self._reserved_ports.discard((host, port))
                raise

            # 5. 启动子进程
            LOGGER.info(
                "instance %s (%s) launching on %s:%s", instance_id, instance_name, host, port
            )
            try:
                # 必须持 instance._operation_lock —— stop_instance 持的是同一把锁。
                # _launch_process 先 clear 停止事件再 Popen；若 stop 落在这两步之间，
                # stop 会去 terminate 一个尚未赋值的 instance.process（什么都没杀掉），
                # 随后 Popen 造出活子进程，而监控线程见到 _stop_event.is_set() 会直接
                # return 不做回收 —— 留下占着显存的孤儿 llama-server，端口预留也不释放。
                with instance._operation_lock:
                    self._launch_process(instance)
            except Exception as e:
                # Popen 成功后 _launch_process 仍可能抛（最典型：stdout 读取线程
                # 启动失败）。此时子进程是活的：必须先终止，否则会留下一个
                # 没有监控线程的孤儿 llama-server，端口预留也不能释放。
                process = instance.process
                if process is not None and process.poll() is None:
                    self._terminate_process_tree(instance, force=True)
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        pass
                if process is None or process.poll() is not None:
                    self._release_port(instance)
                    self._finalize_process_resources(instance)
                instance.status = InstanceStatus.FAILED
                instance.error_message = f"launch failed: {e}"
                self._append_log(instance, "system", f"launch failed: {e}")
                LOGGER.warning("instance %s failed to launch: %s", instance_id, e)
                self._notify_status(instance)
                # 本路径没有监控线程，不会有人替它触发终态剪枝；
                # 只失败不成功的会话会让 FAILED 实例无限累积
                self._prune_terminal_instances()
                raise
            LOGGER.info("instance %s started pid=%s", instance_id, instance.pid)
            # Persist the child identity so a crash of the backend (which skips
            # lifespan cleanup) leaves enough evidence to find and safely retire
            # the orphan next time instead of spawning a duplicate beside it.
            self._register_instance(instance)

            # 只在锁外观察启动初期的 bind 结果；不能持 instance._operation_lock
            # 阻塞等待，否则并发 stop 会被锁挡住。
            outcome = self._await_initial_bind_outcome(instance)
            if outcome == "stopped":
                # 等 stop 路径完成后再返回，调用方不能拿到一个仍显示 STARTING、
                # 稍后又被后台线程改写的对象。
                with instance._operation_lock:
                    pass
                return instance

            if outcome == "exited":
                reader = instance._stdout_thread
                if reader is not None and reader.is_alive():
                    reader.join(timeout=2.0)
                with instance._operation_lock:
                    if instance._stop_event.is_set() or instance.status in (
                        InstanceStatus.STOPPING,
                        InstanceStatus.STOPPED,
                    ):
                        return instance
                    conflict = self._exited_with_port_conflict(instance)
                    if conflict:
                        self._discard_conflicted_candidate(instance)
                        if auto_port:
                            LOGGER.warning(
                                "auto port %s:%s hit a bind conflict on attempt %s; retrying",
                                host,
                                port,
                                attempts,
                            )
                            continue
                        LOGGER.warning(
                            "explicit port %s:%s hit a bind conflict; failing fast",
                            host,
                            port,
                        )
                        raise ValueError(
                            f"port {host}:{port} is already in use (bind conflict during launch)"
                        )

            if auto_port and attempts > 1:
                self._append_log(
                    instance,
                    "system",
                    f"auto port retry: using {host}:{port} after {attempts - 1} bind conflict(s)",
                )

            # 6. 启动回调（写历史等）；必须在监控线程之前完成，
            #    否则秒退实例的 FAILED 状态会因记录未就绪而丢失同步
            if on_launched is not None:
                try:
                    on_launched(instance)
                except Exception:
                    LOGGER.exception(
                        "post-launch callback failed for instance %s", instance_id
                    )

            # 7. 启动监控线程（就绪探测 + 退出检测）
            instance._monitor_thread = threading.Thread(
                target=self._monitor_instance, args=(instance,), daemon=True
            )
            try:
                instance._monitor_thread.start()
            except Exception:
                # 线程启动失败时实例永远不会被推进到终态；先把活着的子进程停掉，
                # 再把异常交给调用方（API 会返回 500，但不会留下孤儿）。
                LOGGER.exception("failed to start monitor thread for instance %s", instance_id)
                try:
                    self.stop_instance(instance.id, force=True)
                except Exception:
                    LOGGER.exception("cleanup after monitor-thread failure also failed: %s", instance_id)
                raise

            return instance

    def _validate_start(self, params: dict[str, Any], llama_server_path: str) -> str:
        """启动前校验"""
        if len(params) > 200:
            raise ValueError("too many launch parameters (max 200)")

        # 附加参数必须**先**解析：它按声明顺序追加在命令行末尾，能覆盖前面
        # 面板写出的同名 flag，而"非回环必须配 api_key"这条安全边界读的却是
        # params["host"]。校验读 params、事实读 argv，两者一脱节就等于没有
        # 边界 —— extra_args="--host 0.0.0.0" 曾可绕过它。
        #
        # 引号没闭合也要在这里就报出来：否则它会被静默拆成残缺片段，用户拿着
        # 一份"看着正常"的命令去启动，最后从 llama-server 那里收到一个与真实
        # 错因无关的报错。
        extra_tokens: list[str] = []
        extra_args = params.get("extra_args", "")
        if isinstance(extra_args, str) and extra_args.strip():
            try:
                extra_tokens = split_cli_snippet(extra_args)
            except ValueError as exc:
                raise ValueError(str(exc)) from exc
            if len(extra_tokens) > MAX_EXTRA_ARG_TOKENS:
                raise ValueError(
                    f"too many extra arguments ({len(extra_tokens)} > {MAX_EXTRA_ARG_TOKENS})"
                )
            forbidden = find_forbidden_extra_args(extra_tokens)
            if forbidden:
                raise ValueError(
                    "extra_args may not override launcher-managed flags: "
                    + ", ".join(forbidden)
                    + " (set them in the parameter panel instead)"
                )
            # `--api-key-file` stays allowed (upstream supports it) but the
            # referenced file must be readable before we start anything; a
            # missing file would otherwise surface as a confusing 401/502 from
            # the proxy after a "successful" launch. Also validate the last-wins
            # values for the managed flags extra_args is allowed to shape.
            validate_api_key_files(extra_tokens)
            _validate_managed_override_values(extra_tokens)

        # 安全边界按**命令行上最终生效的值**判定，而不是 params 声明的值。
        # 上面那条黑名单给的是清晰的错误信息；这一条才是承重墙 —— 即使将来
        # 黑名单被放宽或漏掉某个拼写，只要 argv 上最后一次 --host 不是回环，
        # 就仍然要求 api_key。
        host, api_key = effective_host_and_key(params, extra_tokens)
        try:
            address = ipaddress.IPv4Address(host or "127.0.0.1")
        except (ipaddress.AddressValueError, TypeError) as exc:
            raise ValueError("host must be a valid IPv4 address") from exc
        if not address.is_loopback and not api_key.strip():
            raise ValueError("an API key is required for non-loopback listen addresses")

        # 实测形态：`effective_host_and_key` 先 strip 再校验，而
        # `start_instance` 读的是 params 里的**原样值** —— `" 127.0.0.1 "` 能过
        # 校验但 getaddrinfo 直接失败；空串过的是"默认回环"分支，原样流向
        # bind 语义不明。把**校验用过的等价形式**写回 params，让预留键、
        # socket.bind、探测 URL 三个消费点从同一份字符串出发（没有 host 键时
        # 不补写，保持既有无 host 时的命令行输出）。
        if "host" in params:
            params["host"] = str(address)

        # 支持绝对路径、启动器目录下的相对路径，以及 PATH 中的命令名。
        # 解析逻辑与能力探测共用一份实现（core.server_probe.resolve_server_path），
        # 否则会出现"界面说探测不到、进程却能启动"这种自相矛盾的状态。
        #
        # 未配置时**明确报错**，而不是让裸文件名进解析流程 —— 那会在应用目录里
        # 隐式找到一个文件并执行它（见 config.DEFAULT_CONFIG 的说明）。
        if not str(llama_server_path or "").strip():
            raise ValueError(
                "llama-server executable is not configured. Open Settings and set "
                '"llama-server path" (the browse button works), see the README '
                "section on getting llama-server for your GPU."
            )
        resolved_server_path = resolve_server_path(llama_server_path)
        if not resolved_server_path:
            raise FileNotFoundError(f"llama-server executable not found: {llama_server_path}")

        # 模型文件存在
        model = params.get("model", "")
        if not model:
            raise ValueError("a model file path is required")
        if not isinstance(model, str):
            raise ValueError("model must be a string path")
        if not os.path.isfile(model):
            raise FileNotFoundError(f"model file not found: {model}")

        # 草稿模型：只有依赖外部草稿文件的实现才强制要求。
        # draft-mtp 不在其中 —— MTP 头可能已内置于主模型，草稿文件是可选的。
        draft = str(params.get("model_draft", "")).strip()
        needing_draft = sorted(
            set(split_multi_value(params.get("spec_type")))
            & SPEC_TYPES_REQUIRING_DRAFT_MODEL
        )
        if needing_draft and not draft:
            raise ValueError(
                "a draft model path is required for: " + ", ".join(needing_draft)
            )
        if draft and not os.path.isfile(draft):
            raise FileNotFoundError(f"draft model file not found: {draft}")

        # mmproj（如指定）
        mmproj = params.get("mmproj", "")
        if mmproj and not os.path.isfile(mmproj):
            raise FileNotFoundError(f"mmproj file not found: {mmproj}")

        # 三个文件路径一律转绝对：_launch_process 会把子进程的 CWD 设成
        # llama-server 所在目录（收紧 DLL 搜索序），相对路径会因此失效。
        # 只改"确实是相对路径"的项，绝对路径原样保留 —— 命令行预览与
        # golden-argv 测试看到的字符串不变。
        for key in ("model", "model_draft", "mmproj"):
            value = params.get(key)
            if isinstance(value, str) and value.strip() and not os.path.isabs(value):
                params[key] = os.path.abspath(value)

        # 端口范围（port=0 表示自动分配，交给 start_instance 处理）。
        # bool 是 int 的子类；float 端口会在 build_argv 里输出 "8080.9"，
        # 与实例记录/健康探测使用的 8080 分叉。这里统一拒绝/归一化并写回。
        raw_port = params.get("port", 0) or 0
        if isinstance(raw_port, bool):
            raise ValueError("port must be an integer")
        if isinstance(raw_port, float) and not raw_port.is_integer():
            raise ValueError(f"port must be an integer: {raw_port}")
        try:
            port = int(raw_port)
        except (ValueError, TypeError) as exc:
            raise ValueError(f"port must be an integer: {raw_port}") from exc
        if port < 0 or port > 65535:
            raise ValueError(f"port out of range: {port}")
        if "port" in params:
            params["port"] = port

        # schema 声明的 min/max/options 必须真正生效，否则约束只存在于前端 HTML
        # 属性上，直连 API 或导入外部预设即可绕过（-c 1e12 / -fa banana 之类）。
        #
        # 这里**主动探测一次**：预检冷缓存时给的是
        # "flag support will be verified at launch"，而启动路径此前只读缓存
        # （``probe_server_cached_only``）、``DefaultGate.supported`` 对未知一律
        # 放行 —— 于是那句承诺是假的：用户看到预检没有错误，点启动却在
        # llama-server 参数解析阶段失败，日志只有一句
        # ``error: invalid argument: --xxx``，跟模型/显存/端口都不沾边。
        # 启动不是高频路径（一次 llama-server 加载本来就是秒级），而
        # ``probe_server_cached`` 有单飞与总等待上界、永不抛异常，探测失败就照旧
        # 降级 —— 代价是首次启动多等几百毫秒，收益是"本机不认的 flag 根本不会
        # 写到命令行上"。
        # 启动前探测用**更短的**超时（``probe_server_cached`` 的默认是 15s，
        # --help + --version 两次最坏 30s 以上）。探测失败只是拿不到能力表，
        # 不该把一次本来能成功的启动拖到用户以为界面死了。
        probe = probe_server_cached(resolved_server_path, timeout=LAUNCH_PROBE_TIMEOUT)
        if not probe.probed:
            LOGGER.warning(
                "capability probe unavailable for %s (%s); launching with the "
                "unfiltered parameter set",
                resolved_server_path,
                probe.error,
            )
        validate_param_values(params, probe=probe)

        return os.path.abspath(resolved_server_path)

    def _port_is_reserved(self, host: str, port: int) -> bool:
        """该端口是否已被预留；通配地址与具体地址视为互相冲突。

        预留键是完整 (host, port)。只看完全相等的键会漏掉
        ``("0.0.0.0", P)`` 与 ``("127.0.0.1", P)`` 这种"同一端口、不同写法"：
        两个并发启动一个绑通配、一个绑回环，会在预留→Popen 的窗口里被分配到
        同一个端口，第二个 bind 失败。
        """
        for reserved_host, reserved_port in self._reserved_ports:
            if reserved_port != port:
                continue
            if reserved_host == host or "0.0.0.0" in (reserved_host, host):
                return True
        return False

    def _is_port_in_use(self, host: str, port: int) -> bool:
        """检查端口是否被占用"""
        if self._port_is_reserved(host, port):
            return True
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(0.5)
                s.bind((host, port))
            return False
        except OSError:
            return True

    def _launch_process(self, instance: Instance) -> None:
        """启动子进程并设置状态"""
        instance._stop_event.clear()
        env = _child_env()
        # OpenVINO 的设备靠环境变量而不是 argv（见 openvino_device_env_value）。
        # build_argv 已经把 --device 从 OpenVINO 的命令行里剔掉了，这里补上环境。
        device_override = getattr(instance, "_openvino_device_env", "")
        if device_override:
            env[OPENVINO_DEVICE_ENV] = device_override

        # 启动子进程
        instance.process = subprocess.Popen(
            instance.argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,  # 合并 stderr 到 stdout
            bufsize=1,
            encoding="utf-8",
            errors="replace",
            text=True,
            # CWD 设成 llama-server 自己的目录，而不是继承后端的 CWD
            # （= <安装目录>\backend，用户可写）。DLL 搜索序里"当前目录"排在
            # PATH 之前，继承过来就等于让 CUDA/ggml 这类不在 exe 旁边的 DLL
            # 有机会从可写目录被加载。argv[0] 由 _validate_start 保证是绝对路径。
            cwd=os.path.dirname(instance.argv[0]) or None,
            # 会话令牌不得下传给第三方构建，见 _child_env。
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
        instance.pid = instance.process.pid
        instance.status = InstanceStatus.STARTING
        instance.started_at = time.time()
        instance.stopped_at = None
        instance.exit_code = None
        instance.error_message = ""
        instance._diagnosis = None

        self._append_log(instance, "system", f"process started (PID={instance.pid})")
        self._append_log(instance, "system", f"command: {instance.command_string}")
        self._notify_status(instance)

        # 启动 stdout 读取线程。句柄先存到实例上：读线程可能还没被调度，
        # 进程就退出了，finalize 会把 instance.process 置空；此时读线程
        # 仍需要这个流来完成 EOF 读取与关闭。
        instance._stdout_stream = instance.process.stdout
        instance._stdout_thread = threading.Thread(
            target=self._read_stdout, args=(instance,), daemon=True
        )
        instance._stdout_thread.start()

    def _read_stdout(self, instance: Instance) -> None:
        """读取子进程 stdout 并写入日志缓冲。

        **管道只能由本线程关闭。** `TextIOWrapper.close()` 要拿同一把
        IO 锁，而本线程在阻塞读时正握着它：任何别的线程（监控线程的
        `_finalize_process_resources`、停止路径）去 close，都会无限期等这把锁，
        而本线程在等一个永远不会到来的 EOF —— 死锁。曾经因此把停止请求和
        监控线程一起挂死，直到子进程被外部杀掉才解冻。EOF（进程退出）或
        停止事件（读到的下一行之后）都会让本线程走到 finally，由它自己收尾。
        """
        # 快照句柄：停止路径可能并发地把 instance.process 置为 None。
        # 此时退回到实例上保存的流，保证读线程仍会关闭它。
        process = instance.process
        stream = getattr(instance, "_stdout_stream", None)
        if stream is None and process is not None:
            stream = process.stdout
        if stream is None:
            return

        try:
            for line in stream:
                if instance._stop_event.is_set():
                    break
                line = line.rstrip("\r\n")
                if len(line) > MAX_LOG_LINE_CHARS:
                    line = (
                        line[:MAX_LOG_LINE_CHARS]
                        + f"…（超长日志行已截断，原长 {len(line)} 字符）"
                    )
                if line:
                    self._append_log(instance, "stdout", line)
        except (OSError, ValueError) as e:
            self._append_log(instance, "system", f"stdout read error: {e}")
        finally:
            # 关闭是尽力而为：管道已被另一端关闭时 close() 也可能抛 OSError。
            try:
                stream.close()
            except (OSError, ValueError):
                pass
            if getattr(instance, "_stdout_stream", None) is stream:
                instance._stdout_stream = None

    def _monitor_instance(self, instance: Instance) -> None:
        """监控线程：就绪探测 + 进程退出检测"""
        cfg = get_config()
        timeout = cfg.get("startup_timeout", 60)
        interval = cfg.get("health_check_interval_ms", 500) / 1000.0

        # 阶段 1：就绪探测
        deadline = time.time() + timeout
        ready = False
        while time.time() < deadline and not instance._stop_event.is_set():
            # 检查进程是否已退出（快照句柄，避免停止路径并发置 None 后的竞态）
            process = instance.process
            if process is None or process.poll() is not None:
                if instance._stop_event.is_set():
                    # 用户 stop 已经赢得竞争：状态/端口/句柄由 stop 路径负责，
                    # 这里不能把 STOPPING/STOPPED 改写成"启动期间退出"的 FAILED。
                    return
                # 进程已退出
                instance.exit_code = process.returncode if process else -1
                instance.status = InstanceStatus.FAILED
                instance.error_message = f"process exited during startup (exit={instance.exit_code})"
                append_crash_detail(instance)
                instance.stopped_at = time.time()
                self._release_port(instance)
                self._append_log(instance, "system", instance.error_message)
                LOGGER.warning(
                    "instance %s exited during startup code=%s",
                    instance.id,
                    instance.exit_code,
                )
                self._notify_status(instance)
                self._finalize_process_resources(instance)
                self._prune_terminal_instances()
                return

            # 探测 /health
            if self._probe_health(instance):
                ready = True
                break

            time.sleep(interval)

        if not ready:
            # A user stop may win the startup race. Do not overwrite STOPPED
            # with FAILED from this monitor thread.
            if instance._stop_event.is_set():
                # 状态由 stop 路径负责写，这里不碰；但必须兜底终止进程树，
                # 保证任何交错顺序下都不会留下活的 llama-server。
                # _terminate_process_tree 对 process 为 None 或已退出的情况
                # 会立即 return，重复调用是安全的。
                self._terminate_process_tree(instance, force=False)
                return
            # 就绪超时
            instance.status = InstanceStatus.FAILED
            instance.error_message = f"startup timed out (not ready within {timeout}s)"
            # 只报"超时"会把三种完全不同的病因压成一个现象，这里把探测过程
            # 的实际观察结果一并写进报错和日志，让下一次不必靠猜。
            instance.error_message += describe_probe_failure(instance)
            self._append_log(instance, "system", instance.error_message)
            LOGGER.warning(
                "instance %s startup timeout after %s: %s",
                instance.id, timeout, instance.error_message,
            )
            # 终止进程树：原先用 _terminate()（只对单进程 terminate()），
            # 杀不掉 llama-server 派生的孙进程；用户停止路径用的是
            # _terminate_process_tree（Windows 下 taskkill /F /T）。两条路径统一。
            self._terminate_process_tree(instance, force=False)
            instance._stop_event.set()
            self._wait_for_process(instance, timeout=5, force_timeout=3)
            process = instance.process
            if process is not None and process.poll() is None:
                # 终止失败：进程仍在占用端口/显存。保留句柄与端口预留，
                # 让用户还能通过 stop 再次尝试（AGENTS §2.14.3）。
                instance.error_message += "；进程终止失败，仍占用端口"
                self._append_log(instance, "system", instance.error_message)
                self._notify_status(instance)
                return
            instance.stopped_at = time.time()
            self._release_port(instance)
            self._notify_status(instance)
            self._finalize_process_resources(instance)
            self._prune_terminal_instances()
            return

        # 就绪 —— 写 RUNNING 前必须在 operation_lock 内复查停止标志与状态。
        # 就绪探测本身在锁外执行（可能耗时数百毫秒），期间用户可能点了停止，
        # 或 stop_instance 已把状态推进到 STOPPING/STOPPED/FAILED；不复查就会把
        # 正在停止的实例改回 RUNNING（审计 BP-06）。
        with instance._operation_lock:
            if instance._stop_event.is_set() or instance.status in (
                InstanceStatus.STOPPING,
                InstanceStatus.STOPPED,
                InstanceStatus.FAILED,
            ):
                LOGGER.info(
                    "instance %s became ready but stop already requested (status=%s); not marking RUNNING",
                    instance.id,
                    instance.status,
                )
                if instance._stop_event.is_set():
                    self._terminate_process_tree(instance, force=False)
                return
            instance.status = InstanceStatus.RUNNING
            instance.ready_at = time.time()
        self._append_log(instance, "system", f"instance ready: http://{instance.host}:{instance.port}")
        # ROCm 构建在没有兼容 AMD 显卡时会**静默退回 CPU**并正常就绪（实测
        # b11929：`--list-devices` 为 (none)、`-ngl 99` 接受、服务正常监听，
        # 生成速度 ~6.8 tok/s 与 Vulkan GPU 相差一个数量级）。不说出来，用户会
        # 以为 ROCm 加速生效了。判据用启动前已缓存的设备枚举，不额外起进程。
        #
        # 写 `warnings` 而不是 `error_message`：后者在 RUNNING 态会被界面渲染成
        # 红色错误横幅，而这台服务是好的、只是没加速。
        try:
            if _is_rocm_build(instance.server_path) and not list_devices(instance.server_path):
                note = (
                    "ROCm 构建没有枚举到任何 ROCm 设备（本机无受支持的 AMD 独显），"
                    "llama.cpp 已退回 CPU 推理；要 GPU 加速请改用 Vulkan 构建，"
                    "或到「运行环境」页确认设备列表"
                )
                instance.warnings.append(note)
                self._append_log(instance, "system", note)
                LOGGER.warning("instance %s: %s", instance.id, note)
        except Exception:  # noqa: BLE001 - 诊断提示不得影响运行中的实例
            LOGGER.debug("rocm fallback check failed for %s", instance.id, exc_info=True)
        LOGGER.info(
            "instance %s ready at http://%s:%s", instance.id, instance.host, instance.port
        )
        self._notify_status(instance)

        # 阶段 2：等待进程退出
        while not instance._stop_event.is_set():
            process = instance.process
            if process is None or process.poll() is not None:
                break
            time.sleep(1)

        # 进程已退出。只有真的拿到退出码才写回：这里可能因为 stop_event
        # 被置位而跳出循环，此时进程虽已被终止但 returncode 尚未固化，
        # 直接写入 None 会把停止路径后续读到的真实退出码覆盖掉。
        process = instance.process
        if process is not None and process.poll() is None:
            # stop_event 已置位但进程还没死透（终止较慢或失败）。状态与端口
            # 由 stop 路径负责：这里伪造 STOPPED 或释放端口会让下一个实例
            # 被分配到同一个仍被占用的端口。
            LOGGER.info(
                "instance %s monitor exiting while process still alive", instance.id
            )
            return
        if process is not None and process.poll() is not None:
            instance.exit_code = process.returncode
        if instance.status != InstanceStatus.FAILED:
            if instance._stop_event.is_set():
                instance.status = InstanceStatus.STOPPED
            else:
                # 异常退出
                instance.status = InstanceStatus.FAILED
                instance.error_message = f"process exited unexpectedly (exit={instance.exit_code})"
                # 这条路径此前只给裸退出码：崩溃翻译只挂在启动分支上，而
                # "加载成功、就绪通过、第一次推理才崩"恰恰是最常见的一种 ——
                # 显存吃紧时最贵的计算缓冲要到那一刻才申请（实测 8GB 卡配
                # -c 32768 全 GPU 即死在这里，界面上只有一串十进制数）。
                append_crash_detail(instance)
        instance.stopped_at = time.time()
        self._release_port(instance)
        self._append_log(instance, "system", f"process exited (code={instance.exit_code})")
        LOGGER.info(
            "instance %s finished code=%s status=%s",
            instance.id,
            instance.exit_code,
            instance.status.value,
        )
        self._notify_status(instance)
        self._finalize_process_resources(instance)
        self._prune_terminal_instances()

    def _probe_health(self, instance: Instance) -> bool:
        """探测 llama-server /health 端点，并把结果留痕到实例上。

        留痕不是为了调试方便，是因为**没有留痕就无法事后判断**：只写一句
        "启动超时"的报错，会把"端口被占 / 探测目标写错 / 服务真的没起来"
        三种完全不同的情况压成同一个现象。
        """
        # 通配监听地址不能作为连接目标，统一探测回环（与 chat 接口的转换一致）。
        #
        # 健康探测问的是"我刚启动的子进程起来了吗"，与任何外部服务无关。
        # `instance.host` 来自用户可编辑的启动参数，所以**它不进入 URL**：
        # 这里用一张常量表映射出固定的探测主机，表里没有的值一律回落到
        # 127.0.0.1。这样探测目标在结构上就只能是本机常量，而不是"经过校验
        # 的用户输入" —— 后者一旦哪天漏掉一次校验就是 SSRF。
        host = _PROBE_HOSTS.get(instance.host, "127.0.0.1")
        port = int(instance.port)
        if not 1 <= port <= 65535:
            instance._probe_attempts += 1
            instance._last_probe = f"端口 {port} 超出 TCP 范围，跳过探测"
            return False
        # IPv6 字面量在 URL 里必须加方括号：`http://::1:8080/health` 会被
        # urlsplit 解析成 hostname=None、端口串变成 ":1:8080"，于是下面的
        # 边界校验报"URL 没有主机名"并拒绝 —— 用 `::1` 监听的实例会永远
        # 探测不通过，用户只看到反复的启动超时（实测已复现）。
        url = f"http://{host}:{port}/health"
        instance._probe_attempts += 1
        # 请求前显式校验：协议必须是 http，且**解析之后**的地址必须是回环。
        # 白名单挡住了参数里的异常值，这一层不依赖调用方 —— 见
        # core/probe_target.py。拒绝时把原因留痕，而不是让它变成一个超时。
        refusal = refuse_non_loopback(url)
        if refusal:
            instance._last_probe = f"{url} -> 拒绝探测：{refusal}"
            return False
        try:
            # 用一个**没有代理、没有重定向**的短生命周期客户端，并且只请求上面
            # 那张常量表 + 已校验端口拼出来的地址。trust_env=False 是必须的：
            # httpx 默认读取 HTTP_PROXY/HTTPS_PROXY（Windows 上还会回退到注册表
            # 里的系统代理），用户开着 Clash/V2Ray 而代理没起来时，发往
            # 127.0.0.1 的请求会被送进死代理，于是 llama-server 明明已就绪、
            # 界面却报 "startup timed out"。follow_redirects=False 让服务端
            # 无法用一个 302 把探测器引到别的地址上去。
            with httpx.Client(timeout=1.0, trust_env=False, follow_redirects=False) as client:
                r = client.get(url)
        except httpx.TimeoutException:
            instance._last_probe = f"{url} -> 连接超时（1.0s）"
            return False
        except Exception as exc:
            instance._last_probe = f"{url} -> {type(exc).__name__}: {str(exc)[:120]}"
            return False
        if r.status_code != 200:
            instance._last_probe = f"{url} -> HTTP {r.status_code}"
            return False
        # A synthetic Instance in unit tests has no child handle; HTTP 200 is
        # all the historical status-only probe contract there. Every real
        # launch has a live Popen handle, and that is where 200 alone was
        # misleading: a foreign service answering /health could mark a child
        # that never bound its port as running/ever_ready.
        if instance.process is None:
            instance._last_probe = f"{url} -> HTTP 200"
            return True
        process = instance.process
        if process.poll() is not None:
            instance._last_probe = f"{url} -> HTTP 200 but the instance process already exited"
            return False
        content_type = ""
        try:
            content_type = str((r.headers or {}).get("content-type", "") or "").lower()
        except Exception:  # noqa: BLE001 - headers are advisory; body below is authoritative
            content_type = ""
        if content_type and "json" not in content_type:
            instance._last_probe = (
                f"{url} -> HTTP 200 with non-JSON Content-Type {content_type!r}"
            )
            return False
        try:
            payload = r.json()
        except Exception:  # noqa: BLE001 - malformed/non-JSON 200 is not readiness
            instance._last_probe = f"{url} -> HTTP 200 but body is not JSON"
            return False
        if not isinstance(payload, dict) or str(payload.get("status", "")).strip().lower() != "ok":
            instance._last_probe = (
                f"{url} -> HTTP 200 but body is not llama-server health (status != ok)"
            )
            return False
        pid = getattr(instance, "pid", None) or getattr(process, "pid", None)
        if not pid:
            instance._last_probe = f"{url} -> HTTP 200 but instance has no pid to verify"
            return False
        owners = self._listening_owner_pids(port)
        # Accept the direct child or a listener inside its process tree. A
        # wrapper (.bat/.cmd → python or an engine that spawns a worker) puts the
        # listening socket in a child, which is still the instance we launched;
        # an unrelated local service is never in that tree and stays rejected.
        instance_tree = self._process_tree_pids(int(pid))
        if owners and not (owners & instance_tree):
            instance._last_probe = (
                f"{url} -> HTTP 200 from listener pid(s) {sorted(owners)}; "
                f"expected instance pid {pid} or a descendant"
            )
            return False
        instance._last_probe = f"{url} -> HTTP 200 (llama-server status ok)"
        return True

    def _listening_owner_pids(self, port: int) -> set[int]:
        """PIDs listening on ``port`` (empty = unknown/unavailable, not 'foreign').

        Read-only identity check used by the readiness probe. If psutil cannot
        enumerate connections on this platform we do not fail readiness on a
        missing answer; the body/schema check above already rejects foreign
        HTML/JSON services.
        """
        try:
            import psutil
        except Exception:  # noqa: BLE001 - optional diagnostic helper
            return set()
        try:
            connections = psutil.net_connections(kind="inet")
        except Exception:  # noqa: BLE001 - access denied etc.: treat as unknown
            LOGGER.debug("could not enumerate listeners for port %s", port, exc_info=True)
            return set()
        owners: set[int] = set()
        for connection in connections:
            try:
                if (
                    connection.status == psutil.CONN_LISTEN
                    and connection.laddr is not None
                    and int(connection.laddr.port) == int(port)
                    and connection.pid
                ):
                    owners.add(int(connection.pid))
            except Exception:  # noqa: BLE001 - partial/protocol row shapes vary
                continue
        return owners

    def _process_tree_pids(self, pid: int) -> set[int]:
        """PID plus all live descendants; just ``{pid}`` when psutil cannot tell."""
        pids = {int(pid)}
        try:
            import psutil

            root = psutil.Process(int(pid))
            for child in root.children(recursive=True):
                try:
                    pids.add(int(child.pid))
                except Exception:  # noqa: BLE001 - disappearing child
                    continue
        except Exception:  # noqa: BLE001 - missing process/access denied
            pass
        return pids

    # ========== 停止流程 ==========

    def stop_instance(self, instance_id: str, force: bool = False) -> Instance:
        """停止实例"""
        instance = self.get_instance(instance_id)
        if instance is None:
            # 后端重启后 UI 可能仍持有旧实例 ID，记录便于诊断
            LOGGER.warning("stop requested for unknown instance %s", instance_id)
            raise ValueError(f"instance not found: {instance_id}")

        with instance._operation_lock:
            return self._stop_instance_locked(instance, force)

    def _stop_instance_locked(self, instance: Instance, force: bool) -> Instance:
        """Stop one instance while its operation lock is held."""

        if instance.status in (InstanceStatus.STOPPED, InstanceStatus.FAILED):
            # 终态通常可以直接返回；但 FAILED 可能意味着"终止失败、进程还活着"
            # （taskkill 被拦、进程受保护）。那种记录必须允许再次 stop，否则
            # 用户再也没有任何 API 能处理这个仍在占端口/显存的孤儿进程。
            live = instance.process
            if live is None or live.poll() is not None:
                return instance

        LOGGER.info("stopping instance %s force=%s", instance.id, force)
        instance.status = InstanceStatus.STOPPING
        self._append_log(instance, "system", "stopping instance...")
        self._notify_status(instance)

        # 必须在终止**之前**快照句柄：监控线程看到停止事件后可能先一步
        # finalize（wait + 把 instance.process 置 None）。旧顺序在终止后才读，
        # 读到 None 就再也拿不到退出码 —— 实测 e2e 偶发 `stopped code=None`。
        snapshot = instance.process
        instance._stop_event.set()
        self._terminate_process_tree(instance, force=force)
        process = snapshot
        if process is not None and process.poll() is None:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                # 终止超时（如驱动阻塞退出），升级为强制 kill
                self._append_log(instance, "system", "stop timed out; force terminating")
                self._terminate_process_tree(instance, force=True)
                try:
                    process.wait(timeout=3)
                except Exception:
                    pass

        process = instance.process
        if process is not None and process.poll() is None:
            instance.status = InstanceStatus.FAILED
            instance.error_message = "process termination failed; still running"
            LOGGER.error("instance %s terminate failed, still running", instance.id)
            # 进程没死：句柄、端口预留和落盘日志都必须保留。旧实现在这里
            # 释放端口并 finalize（把 process 置 None），于是孤儿进程既停不掉、
            # 也无法再被追踪，端口还会被分配给下一个实例。
            self._append_log(instance, "system", instance.error_message)
            self._notify_status(instance)
            return instance
        instance.status = InstanceStatus.STOPPED
        # 退出码优先取当前实例上的值；若监控线程已把句柄置空（竞态），
        # 退回到本次进入时快照的句柄，避免 exit_code 永久停留在 None
        if instance.exit_code is None:
            for handle in (process, snapshot):
                if handle is not None and handle.poll() is not None:
                    instance.exit_code = handle.returncode
                    break
        instance.stopped_at = time.time()
        self._release_port(instance)
        LOGGER.info(
            "instance %s stopped code=%s", instance.id, instance.exit_code
        )
        self._append_log(instance, "system", "instance stopped")
        self._notify_status(instance)
        self._finalize_process_resources(instance)
        self._prune_terminal_instances()
        return instance

    def _terminate_process_tree(self, instance: Instance, force: bool) -> None:
        """Terminate only the process tree owned by this instance.

        On Windows the children are launched with CREATE_NO_WINDOW, so they
        have no top-level window: taskkill without /F (which posts WM_CLOSE)
        is a no-op for them, and Windows offers no cross-console equivalent
        of SIGTERM. Both paths therefore terminate the tree outright; /T
        also covers grandchildren spawned by llama-server. On POSIX, force
        still selects between SIGKILL and SIGTERM.
        """
        process = instance.process
        if process is None or process.poll() is not None:
            return

        if os.name == "nt" and isinstance(process, subprocess.Popen):
            tool = system_tool("taskkill.exe")
            if tool:
                try:
                    result = subprocess.run(
                        [tool, "/F", "/T", "/PID", str(process.pid)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=5,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        check=False,
                        # 系统工具同样不该拿到会话令牌：taskkill 只需要自己的参数。
                        env=sanitized_child_env(),
                    )
                    if result.returncode == 0:
                        return
                    # taskkill 失败必须落到下面的兜底：它可能被安全软件拦下、
                    # 被组策略禁用，或进程受保护。此前这里忽略返回码直接
                    # return，停止流程会误以为树已死 —— 进程继续占着端口和
                    # 显存，收尾线程还会因为管道仍被占用而死锁。
                    LOGGER.warning(
                        "taskkill returned %s for pid %s; falling back to psutil",
                        result.returncode,
                        process.pid,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    LOGGER.warning(
                        "taskkill could not run for pid %s; falling back to psutil",
                        process.pid,
                        exc_info=True,
                    )

            # 兜底：psutil 直接按父进程关系枚举树并 TerminateProcess。
            # 它不依赖 taskkill 的可执行文件/权限模型，安全软件拦 taskkill 时
            # 这条路通常仍可用。失败了再退回只杀直接子进程。
            if self._kill_tree_with_psutil(process):
                return

        if force:
            process.kill()
        else:
            process.terminate()

    @staticmethod
    def _kill_tree_with_psutil(process: subprocess.Popen) -> bool:
        """用 psutil 杀掉 ``process`` 及其全部后代；失败返回 False 而不抛。"""
        try:
            import psutil  # 运行期依赖（requirements.txt），但保持导入局部化

            parent = psutil.Process(process.pid)
            children = parent.children(recursive=True)
            for child in children:
                try:
                    child.kill()
                except psutil.Error:
                    pass
            try:
                parent.kill()
            except psutil.Error:
                pass
            _gone, alive = psutil.wait_procs(children + [parent], timeout=3)
            if alive:
                LOGGER.warning(
                    "psutil tree kill left %d process(es) alive for pid %s",
                    len(alive),
                    process.pid,
                )
                return False
            return process.poll() is not None
        except Exception:  # noqa: BLE001 - 兜底失败要退回调用方的最后一级
            LOGGER.warning("psutil tree kill failed for pid %s", process.pid, exc_info=True)
            return False

    def _finalize_process_resources(self, instance: Instance) -> None:
        """Release OS handles while preserving terminal instance metadata.

        **读线程活着时不得关闭 process.stdout**：它可能正阻塞在读里握着该
        文件的 IO 锁，任何其他线程调 ``close()`` 都会挂死（见 ``_read_stdout``）。
        读线程已退出（或从未启动）时，这里负责关掉管道，避免句柄泄漏。
        """
        process = instance.process
        if process is not None:
            # 句柄置空前先固化退出码：stop 路径可能在监控线程之后才读取
            # instance.process，那时已经是 None，退出码就再也拿不到了
            if instance.exit_code is None:
                code = process.poll()
                if code is None:
                    try:
                        code = process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        code = None
                if code is not None:
                    instance.exit_code = code
            if process.poll() is None:
                # 进程还活着：**绝不**把句柄置空。否则调用方失去唯一的进程
                # 句柄，之后既不能再 kill，也无法判断它是否终于退出；端口
                # 预留同样要保留到确认死亡为止。
                LOGGER.warning(
                    "instance %s still running; keeping its process handle", instance.id
                )
                return
            # stdout 只在**没有活着的读线程**时由这里关闭。读线程可能正阻塞在
            # 读里握着该文件的 IO 锁，任何其他线程调 close() 都会与它互等
            # （见 _read_stdout 的说明）。有读线程时，由它自己在 EOF/停止后关闭。
            reader = instance._stdout_thread
            stream = getattr(process, "stdout", None) or getattr(
                instance, "_stdout_stream", None
            )
            if stream is not None and (reader is None or not reader.is_alive()):
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass
                if getattr(instance, "_stdout_stream", None) is stream:
                    instance._stdout_stream = None
            instance.process = None
        # 关闭该实例的落盘日志文件（若开启），并永久停止后续落盘。
        with instance._log_file_lock:
            instance._log_persist_closed = True
            stream = instance._log_file
            instance._log_file = None
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        # The child is gone: its crash-recovery registry row is no longer needed.
        self._unregister_instance(instance.id)

    def _prune_terminal_instances(self) -> None:
        """Bound retained log buffers and terminal metadata during long sessions.

        Pruning drops only in-memory metadata. On-disk logs are evidence and are
        cleaned solely by the ``log_retention_days`` sweep (core/log_retention),
        so a pruned/unloaded instance no longer erases its own troubleshooting
        trail.
        """
        with self._lock:
            terminal = [
                item
                for item in self._instances.values()
                if item.status in (InstanceStatus.STOPPED, InstanceStatus.FAILED)
                # 终止失败、进程仍活着的记录不得剪枝：剪掉等于丢掉唯一句柄，
                # 也丢掉再次 stop 的机会（端口预留在 _release_port 前必须保留）。
                and not (item.process is not None and item.process.poll() is None)
            ]
            excess = len(terminal) - self._terminal_retention
            if excess <= 0:
                return
            terminal.sort(key=lambda item: item.stopped_at or 0)
            dropped = terminal[:excess]
            for item in dropped:
                self._instances.pop(item.id, None)
        for item in dropped:
            # _release_port 自己取 self._lock；在上面持锁时调用会死锁。
            self._release_port(item)

    def _terminate(self, instance: Instance) -> None:
        """优雅停止（SIGTERM）"""
        if instance.process is not None and instance.process.poll() is None:
            instance.process.terminate()

    def _kill(self, instance: Instance) -> None:
        """强制终止（SIGKILL）"""
        if instance.process is not None and instance.process.poll() is None:
            instance.process.kill()

    def _wait_for_process(
        self, instance: Instance, timeout: float, force_timeout: float
    ) -> None:
        """Wait for a child after termination, escalating if necessary."""
        process = instance.process
        if process is None:
            return
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self._kill(instance)
            try:
                process.wait(timeout=force_timeout)
            except Exception:
                pass

    def _release_port(self, instance: Instance) -> None:
        """释放端口预留，但只在确认没有其他存活实例拥有同一端口时。

        重启会复用 ``(host, port)``：旧一代的监控线程在 stop_event 置位后
        可能晚一步醒来，若无条件 discard，会把**新一代**刚建立的预留删掉，
        随后自动分配把同一端口给第三个实例，两个服务同时 bind。
        进程还活着时同样不得释放（AGENTS §2.14.3）。
        """
        process = instance.process
        if process is not None and process.poll() is None:
            return
        key = (instance.host, instance.port)
        with self._lock:
            for other in self._instances.values():
                if other is instance or (other.host, other.port) != key:
                    continue
                if other.status in (
                    InstanceStatus.STARTING,
                    InstanceStatus.RUNNING,
                    InstanceStatus.STOPPING,
                ) or (other.process is not None and other.process.poll() is None):
                    return
            self._reserved_ports.discard(key)

    def resolve_instance_chain(self, instance_id: str) -> list[Instance]:
        """从被点名的 ID 出发，沿 ``replaced_by`` 走到当前代次，返回途经的每一代。

        ``seen`` 不是多余的防御：链路一旦成环，这里会无限循环，而我们正打算把
        整条链的锁都握在手里。

        Public contract for callers that need to follow a bound old instance ID
        to today's generation (agent runs, scheduled tasks): the returned list is
        ordered oldest→newest and ends at the current tail; unknown IDs give [].
        """
        chain: list[Instance] = []
        seen: set[str] = set()
        current = self.get_instance(instance_id)
        while current is not None and current.id not in seen:
            chain.append(current)
            seen.add(current.id)
            if not current.replaced_by:
                break
            current = self.get_instance(current.replaced_by)
        return chain

    def resolve_current_instance(self, instance_id: str) -> Instance | None:
        """The newest generation reachable from ``instance_id`` (None if unknown)."""
        chain = self.resolve_instance_chain(instance_id)
        return chain[-1] if chain else None

    def _restart_chain(self, instance_id: str) -> list[Instance]:
        return self.resolve_instance_chain(instance_id)

    def restart_instance(
        self,
        instance_id: str,
        *,
        on_launched: Callable[[Instance], None] | None = None,
        params_overrides: dict[str, Any] | None = None,
    ) -> Instance:
        """重启实例：停止后用相同参数重新启动。

        ``on_launched`` 透传给新世代的 start_instance：重启世代同样写启动
        历史。

        **必须按整条链串行，而不是按被点名的那一代串行。** 第一版只锁锚点，
        然后在锚点锁内解析链路 —— 但从下游 ID 进来的另一个线程根本不碰锚点锁，
        于是它可能在解析之后、加锁之前把链路延长。实测后果不是报错而是更糟的
        状态损坏：两条记录同时 running、同时占同一个端口、两个服务进程同时活着。

        现在所有重启都先锁 `chain_root` 那一代：能延长链路的只有 restart_instance，
        而它一定持有这把根锁，所以在根锁内解析出的链路是稳定值。
        再加下游各代的锁用于 stop 纪律；顺序恒为"根 → 下游"，不构成环。
        RLock 可重入，``_stop_instance_locked`` 里再取同一把安全。
        """
        with ExitStack() as stack:
            anchor = self.get_instance(instance_id)
            if anchor is None:
                raise ValueError(f"instance not found: {instance_id}")

            root = anchor
            if anchor.chain_root:
                root = self.get_instance(anchor.chain_root) or anchor
            stack.enter_context(root._operation_lock)

            chain = self._restart_chain(instance_id)
            if not chain:
                raise ValueError(f"instance not found: {instance_id}")
            for inst in chain:
                if inst is not root:
                    stack.enter_context(inst._operation_lock)
            target = chain[-1]

            if target.id != instance_id and target.status in (
                InstanceStatus.STARTING,
                InstanceStatus.RUNNING,
            ):
                # 这个 ID 已经换代，而当前代活得好好的 —— 双击应当是空操作，
                # 而不是去抢同一端口、抛一句让人摸不着头脑的"端口被占用"。
                LOGGER.info(
                    "restart on superseded id %s: current generation %s already live",
                    instance_id, target.id,
                )
                return target

            LOGGER.info("restarting instance %s", target.id)
            params = dict(target.params)
            if params_overrides:
                if not isinstance(params_overrides, dict):
                    raise ValueError("params_overrides must be an object")
                params.update(params_overrides)
                # Validate the replacement before stopping a healthy process. Without
                # this, a typo in a developer override turns into an outage instead
                # of a 400 with the old instance still serving.
                self._validate_start(
                    dict(params),
                    target.server_path or get_config()["llama_server_path"],
                )
            preset_id = target.preset_id
            preset_name = target.preset_name
            name = target.name

            # 停止旧实例。返回即代表进程已退出、端口已释放；Windows 上被终止进程
            # 的监听端口立即可复用，无需固定 sleep 等待
            self._stop_instance_locked(target, force=False)

            still_alive = target.process is not None and target.process.poll() is None
            if target.status == InstanceStatus.FAILED and still_alive:
                # 旧进程没死透就再起一代，等于同一个模型/端口上挂两个服务。
                # 显式端口时 start_instance 的实测会**顺带**拦住它，但那样用户
                # 只会看到一句莫名其妙的"端口被占用"，而且自动分配端口时根本拦不住
                # —— 所以这里明确拒绝，而不是依赖下游的巧合。
                #
                # 注意不能只看 status：启动失败/异常退出后的 FAILED 实例进程早已
                # 不在，restart 应当可以重新拉起。只有“停止失败且句柄仍活着”才拒绝。
                raise RuntimeError(
                    f"instance {target.id} could not be stopped"
                    + (f": {target.error_message}" if target.error_message else "")
                )

            # 启动新实例，并记录重启来源供前端跟随日志/历史
            new = self.start_instance(
                params=params,
                preset_id=preset_id,
                preset_name=preset_name,
                name=name,
                restarted_from=target.id,
                chain_root=root.id,
                server_path=target.server_path,
                runtime_id=target.runtime_id,
                runtime_label=target.runtime_label,
                on_launched=on_launched,
            )
            target.replaced_by = new.id
            # Every generation in a restarted lineage carries the same chain
            # root, including the original root once its first successor exists.
            root.chain_root = root.id
            for item in chain:
                if not item.chain_root:
                    item.chain_root = root.id
            return new

    def remove_instance(self, instance_id: str) -> bool:
        """从内存中移除已停止的实例"""
        instance = self.get_instance(instance_id)
        if instance is None:
            return False
        if instance.status in (InstanceStatus.RUNNING, InstanceStatus.STARTING, InstanceStatus.STOPPING):
            raise RuntimeError(f"instance {instance_id} is still running; stop it before removing")
        process = instance.process
        if process is not None and process.poll() is None:
            # FAILED 但进程句柄仍活着：必须先停掉，否则从列表删除就再也
            # 无法通过 API 处理这个仍占端口/显存的进程。
            raise RuntimeError(f"instance {instance_id} still has a live process; stop it before removing")
        model_path = str((instance.params or {}).get("model") or "").strip()
        if model_path:
            # Removing the recovered visible row is also an explicit recheck:
            # dead/now-verifiable leftovers are cleared so the model is usable
            # again; an alive unverifiable leftover stays fail-closed and its
            # visible row is restored below.
            try:
                self.recheck_orphan_blockers(model_path)
            except Exception:  # noqa: BLE001 - removal itself must still work
                LOGGER.exception(
                    "orphan blocker recheck failed before removing instance %s",
                    instance_id,
                )
        with self._lock:
            removed = self._instances.pop(instance_id, None)
        if removed is None:
            # 状态检查与删除之间被 _prune_terminal_instances 抢先移除。
            return False
        self._release_port(instance)
        still_blocked = False
        if model_path:
            norm_model = os.path.normcase(os.path.abspath(model_path))
            still_blocked = norm_model in self._unresolved_orphan_models
            if still_blocked:
                try:
                    # Re-add the visible FAILED row from the registry (fail-closed
                    # requires the leftover to stay visible).
                    self.recheck_orphan_blockers(model_path)
                except Exception:  # noqa: BLE001
                    LOGGER.exception(
                        "could not restore visible orphan record for %s", instance_id
                    )
                still_blocked = norm_model in self._unresolved_orphan_models
        # Keep the on-disk log: removal only drops the in-memory row. Logs are
        # bounded by rotation + `log_retention_days` (core/log_retention.py),
        # not by whether the user removed the stopped instance from the list.
        # An unresolved orphan's registry row is the identity needed to keep
        # blocking/cleaning it, so do not unregister it while still blocked.
        if not still_blocked:
            self._unregister_instance(instance_id)
        return True

    def _delete_instance_log_files(self, instance: Instance) -> None:
        """Explicitly purge one instance's log files (including .log.1).

        Not called by terminal pruning/removal any more: those paths preserve
        the troubleshooting evidence and let the retention policy bound disk
        usage. Kept as an explicit helper for callers that truly mean to purge.

        先关流再删：正常终态路径里 finalize 已经关过（关已关的流是 no-op），
        但手工构造/异常路径下漏关时，Windows 会拒绝删除仍被占用的文件。
        """
        with instance._log_file_lock:
            instance._log_persist_closed = True
            stream = instance._log_file
            instance._log_file = None
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        log_dir = Path(_config.DATA_DIR) / "logs" / "instances"
        for name in (f"{instance.id}.log", f"{instance.id}.log.1"):
            try:
                (log_dir / name).unlink(missing_ok=True)
            except OSError:
                pass

    # ========== 崩溃后的孤儿进程识别 / 清理 ==========
    #
    # A clean shutdown stops every child. A backend crash or a forced kill of
    # only the backend leaves owned llama-server children alive with no memory
    # of them in the new process. Before spawning anything, the new ProcessManager
    # reads this registry and only touches a process whose PID **and** creation
    # time **and** command line (server + model + port) all match a child this
    # launcher itself started. Anything unverifiable is left alone fail-closed
    # and recorded; a user's manually started llama-server is never in the
    # registry and can therefore never be targeted.

    def _registry_path(self) -> Path:
        return Path(_config.DATA_DIR) / "instance-registry.json"

    def _read_registry_locked(self) -> dict[str, dict[str, Any]]:
        path = self._registry_path()
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError:
            LOGGER.warning("could not read instance registry %s", path, exc_info=True)
            return {}
        try:
            document = json.loads(raw)
        except (TypeError, ValueError):
            LOGGER.warning("instance registry %s is not valid JSON; ignoring it", path)
            return {}
        entries = document.get("instances") if isinstance(document, dict) else None
        if not isinstance(entries, dict):
            return {}
        return {
            str(key): value
            for key, value in entries.items()
            if isinstance(value, dict)
        }

    def _write_registry_locked(self, entries: dict[str, dict[str, Any]]) -> None:
        path = self._registry_path()
        tmp = path.with_name(path.name + ".tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(
                json.dumps({"version": 1, "instances": entries}, ensure_ascii=False),
                encoding="utf-8",
            )
            os.replace(tmp, path)
        except OSError:
            LOGGER.warning("could not write instance registry %s", path, exc_info=True)
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    @staticmethod
    def _process_create_time(pid: int) -> float | None:
        try:
            import psutil

            return float(psutil.Process(int(pid)).create_time())
        except Exception:  # noqa: BLE001 - no identity handle means no registry row
            return None

    def _register_instance(self, instance: Instance) -> None:
        """Persist enough identity to recover this child after a backend crash."""
        pid = getattr(instance, "pid", None)
        if not pid:
            return
        create_time = self._process_create_time(int(pid))
        if create_time is None:
            # Synthetic/scaffolded Popen doubles have no real OS process; there
            # is nothing an orphan scan could ever verify later.
            return
        entry = {
            "instance_id": instance.id,
            "pid": int(pid),
            "create_time": create_time,
            "host": str(instance.host or "127.0.0.1"),
            "port": int(instance.port or 0),
            "server_path": str(
                instance.server_path
                or (instance.argv[0] if instance.argv else "")
                or ""
            ),
            "model_path": str((instance.params or {}).get("model") or ""),
            "name": str(instance.name or ""),
            "started_at": instance.started_at,
            "restarted_from": instance.restarted_from,
            "chain_root": instance.chain_root,
            "preset_id": instance.preset_id,
            "preset_name": instance.preset_name,
            "runtime_id": instance.runtime_id,
            "runtime_label": instance.runtime_label,
            "model_key": instance.model_key,
            "variant_key": instance.variant_key,
        }
        with self._registry_lock:
            entries = self._read_registry_locked()
            entries[instance.id] = entry
            self._write_registry_locked(entries)

    def _unregister_instance(self, instance_id: str) -> None:
        with self._registry_lock:
            entries = self._read_registry_locked()
            if instance_id not in entries:
                return
            entries.pop(instance_id, None)
            self._write_registry_locked(entries)

    def _inspect_process(self, pid: int) -> dict[str, Any] | None:
        """Snapshot one PID for orphan verification; None means it is gone."""
        try:
            import psutil
        except Exception:  # noqa: BLE001 - no psutil: cannot verify anything
            return {"alive": True, "create_time": None, "cmdline": None}
        try:
            process = psutil.Process(int(pid))
        except psutil.NoSuchProcess:
            return None
        except Exception:  # noqa: BLE001 - access denied etc.: alive but unverified
            return {"alive": True, "create_time": None, "cmdline": None}
        try:
            if not process.is_running() or process.status() == psutil.STATUS_ZOMBIE:
                return None
        except psutil.NoSuchProcess:
            return None
        except Exception:  # noqa: BLE001 - keep verifying what we can
            pass
        try:
            create_time: float | None = float(process.create_time())
        except Exception:  # noqa: BLE001
            create_time = None
        try:
            cmdline: list[str] | None = [
                str(part) for part in (process.cmdline() or [])
            ]
        except Exception:  # noqa: BLE001
            cmdline = None
        return {"alive": True, "create_time": create_time, "cmdline": cmdline}

    @staticmethod
    def _orphan_identity_matches(
        entry: Mapping[str, Any], snapshot: Mapping[str, Any] | None
    ) -> bool:
        """Strict identity check: PID reuse or a foreign process must fail closed."""
        if not snapshot or not snapshot.get("alive"):
            return False
        try:
            recorded_ct = float(entry.get("create_time"))
            actual_ct = float(snapshot.get("create_time"))
        except (TypeError, ValueError):
            return False
        if abs(recorded_ct - actual_ct) > 2.0:
            return False
        cmdline = snapshot.get("cmdline")
        if not isinstance(cmdline, list) or not cmdline:
            return False
        server = str(entry.get("server_path") or "").strip()
        model = str(entry.get("model_path") or "").strip()
        if not server or not model:
            return False

        def norm(value: str) -> str:
            return os.path.normcase(os.path.normpath(str(value)))

        if norm(cmdline[0]) != norm(server):
            return False
        if not any(norm(part) == norm(model) for part in cmdline[1:]):
            return False
        try:
            port = int(entry.get("port") or 0)
        except (TypeError, ValueError):
            return False
        if port <= 0:
            return False
        tokens = [str(part) for part in cmdline[1:]]
        found_port = False
        for index, token in enumerate(tokens):
            if token == "--port" and index + 1 < len(tokens):
                found_port = tokens[index + 1] == str(port)
            elif token.startswith("--port="):
                found_port = token.split("=", 1)[1] == str(port)
            if found_port:
                break
        return found_port

    def _terminate_orphan_process(self, pid: int) -> bool:
        """Stop one *verified* launcher child tree; return True only when gone."""
        try:
            import psutil
        except Exception:  # noqa: BLE001 - cannot kill safely without psutil
            LOGGER.warning(
                "psutil unavailable; refusing to stop verified orphan pid %s", pid
            )
            return False
        try:
            process = psutil.Process(int(pid))
        except psutil.NoSuchProcess:
            return True
        except Exception:  # noqa: BLE001
            LOGGER.warning("could not open orphan pid %s", pid, exc_info=True)
            return False
        try:
            children = process.children(recursive=True)
        except Exception:  # noqa: BLE001 - still try the direct process
            children = []
        for child in children:
            try:
                child.terminate()
            except psutil.Error:
                pass
        try:
            process.terminate()
        except psutil.NoSuchProcess:
            return True
        except Exception:  # noqa: BLE001
            LOGGER.warning("could not terminate orphan pid %s", pid, exc_info=True)
            return False
        targets = [process, *children]
        try:
            _gone, alive = psutil.wait_procs(targets, timeout=5)
        except Exception:  # noqa: BLE001
            alive = targets
        if alive:
            for item in alive:
                try:
                    item.kill()
                except psutil.Error:
                    pass
            try:
                _gone, alive = psutil.wait_procs(alive, timeout=3)
            except Exception:  # noqa: BLE001
                pass
        try:
            return not process.is_running()
        except psutil.NoSuchProcess:
            return True
        except Exception:  # noqa: BLE001
            return False

    def _record_orphan_instance(
        self, entry: Mapping[str, Any], *, cleaned: bool, warning: str
    ) -> Instance | None:
        """Expose a recovered/unverified previous child in the instance list."""
        instance_id = str(entry.get("instance_id") or "")
        if not instance_id:
            return None
        model_path = str(entry.get("model_path") or "")
        name = str(entry.get("name") or "")
        if not name:
            name = (
                model_path.split("\\")[-1].split("/")[-1]
                if model_path
                else f"recovered-{instance_id[:8]}"
            )
        try:
            started_at = float(entry.get("started_at")) if entry.get("started_at") is not None else None
        except (TypeError, ValueError):
            started_at = None
        status = InstanceStatus.STOPPED if cleaned else InstanceStatus.FAILED
        instance = Instance(
            id=instance_id,
            name=name,
            preset_id=entry.get("preset_id"),
            preset_name=entry.get("preset_name"),
            params={"model": model_path} if model_path else {},
            argv=[],
            command_string="",
            restarted_from=entry.get("restarted_from"),
            chain_root=entry.get("chain_root"),
            runtime_id=entry.get("runtime_id"),
            runtime_label=entry.get("runtime_label"),
            server_path=str(entry.get("server_path") or "") or None,
            model_key=entry.get("model_key"),
            variant_key=entry.get("variant_key"),
            status=status,
            pid=int(entry.get("pid")) if entry.get("pid") is not None else None,
            port=int(entry.get("port") or 0),
            host=str(entry.get("host") or "127.0.0.1"),
            started_at=started_at,
            stopped_at=time.time() if cleaned else None,
            ready_at=started_at if cleaned else None,
            error_message="" if cleaned else warning,
            warnings=[warning],
        )
        try:
            instance._log_persist_enabled = bool(
                get_config().get("persist_instance_logs", True)
            )
        except Exception:  # noqa: BLE001 - visibility must not depend on config
            instance._log_persist_enabled = True
        with self._lock:
            if instance_id in self._instances:
                return self._instances[instance_id]
            self._instances[instance_id] = instance
        self._append_log(instance, "system", warning)
        return instance

    @staticmethod
    def _orphan_cleaned_warning(pid: int, port: Any) -> str:
        return (
            "recovered an orphan llama-server process left by a previous "
            f"launcher session (pid {pid}, port {port}) and "
            "stopped it safely; the model can now be loaded once"
        )

    @staticmethod
    def _orphan_unverified_warning(pid: int, port: Any) -> str:
        return (
            "found a process registered by a previous launcher session "
            f"(pid {pid}, port {port}) but its identity could not be verified "
            "(PID reuse, unreadable command line, or a different server/model/port); "
            "left it untouched fail-closed"
        )

    @staticmethod
    def _orphan_unterminated_warning(pid: int, port: Any) -> str:
        return (
            "found a verified orphan llama-server process from a previous "
            f"launcher session (pid {pid}, port {port}) but could not stop it; "
            "it was left untouched and is still registered"
        )

    def _mark_recovered_instance_stopped(
        self,
        instance_id: str,
        *,
        warning: str,
        ready: bool = False,
    ) -> Instance | None:
        """Mark a recovered visible row STOPPED after dead/cleaned resolution."""
        with self._lock:
            instance = self._instances.get(instance_id)
            if instance is None or instance.process is not None:
                return instance
            if instance.status not in (InstanceStatus.FAILED, InstanceStatus.STOPPED):
                return instance
            if warning in instance.warnings:
                return instance
            instance.status = InstanceStatus.STOPPED
            instance.error_message = ""
            if instance.stopped_at is None:
                instance.stopped_at = time.time()
            if ready and instance.ready_at is None and instance.started_at:
                instance.ready_at = instance.started_at
            instance.warnings.append(warning)
        self._append_log(instance, "system", warning)
        return instance

    def _ensure_unresolved_visible(
        self,
        entry: Mapping[str, Any],
        instance_id: str,
        warning: str,
    ) -> Instance:
        """Keep a FAILED visible row for an unverified/unterminated leftover."""
        existing = self.get_instance(instance_id)
        if existing is None:
            recorded = self._record_orphan_instance(
                entry, cleaned=False, warning=warning
            )
            if recorded is not None:
                return recorded
        if existing is not None and existing.process is not None:
            return existing
        changed = False
        if existing is not None:
            with self._lock:
                if existing.status != InstanceStatus.FAILED:
                    existing.status = InstanceStatus.FAILED
                    existing.stopped_at = None
                    existing.error_message = warning
                    if warning not in existing.warnings:
                        existing.warnings.append(warning)
                    changed = True
            if changed:
                self._append_log(existing, "system", warning)
            return existing
        # _record_orphan_instance can fail only for an empty/invalid id.
        return self._record_orphan_instance(  # pragma: no cover - defensive
            entry, cleaned=False, warning=warning
        )

    def _record_cleaned_visible(
        self,
        entry: Mapping[str, Any],
        instance_id: str,
        pid: int,
        warning: str,
    ) -> Instance | None:
        existing = self.get_instance(instance_id)
        if existing is None:
            return self._record_orphan_instance(entry, cleaned=True, warning=warning)
        updated = self._mark_recovered_instance_stopped(
            instance_id, warning=warning, ready=True
        )
        if updated is None:
            return self._record_orphan_instance(entry, cleaned=True, warning=warning)
        return updated

    def recheck_orphan_blockers(
        self, model_path: str | None = None
    ) -> list[dict[str, Any]]:
        """Re-inspect unresolved orphan blockers instead of blocking forever.

        A previous session's unverified/unterterminated child used to leave a
        permanent in-memory blocker. Rechecking is now the single recovery path
        (called before starting the same model, from ``remove_instance`` and
        available explicitly):

        - process gone -> drop registry row, clear blocker, allow start;
        - process alive and identity now confirmed -> stop it, clear blocker;
        - still alive and unverifiable / stop failed -> keep fail-closed blocker
          and keep/restore a visible FAILED row.
        """
        reports: list[dict[str, Any]] = []
        with self._registry_lock:
            if model_path is None:
                keys = list(self._unresolved_orphan_models)
            else:
                text = str(model_path or "").strip()
                if not text:
                    return []
                key = os.path.normcase(os.path.abspath(text))
                keys = [key] if key in self._unresolved_orphan_models else []
            if not keys:
                return []
            entries = self._read_registry_locked()
            changed = False
            for key in keys:
                pid = self._unresolved_orphan_models.get(key)
                if pid is None:
                    continue
                matching: list[tuple[str, dict[str, Any]]] = []
                for instance_id, entry in entries.items():
                    try:
                        entry_pid = int(entry.get("pid"))
                    except (TypeError, ValueError):
                        continue
                    if entry_pid != int(pid):
                        continue
                    entry_model = str(entry.get("model_path") or "").strip()
                    entry_key = (
                        os.path.normcase(os.path.abspath(entry_model))
                        if entry_model
                        else ""
                    )
                    if entry_key and entry_key != key:
                        continue
                    matching.append((instance_id, entry))
                if not matching:
                    self._unresolved_orphan_models.pop(key, None)
                    reports.append(
                        {
                            "model": key,
                            "pid": int(pid),
                            "status": "cleared_no_registry",
                        }
                    )
                    continue
                blocking = False
                port = matching[0][1].get("port")
                for instance_id, entry in matching:
                    snapshot = self._inspect_process(int(pid))
                    if snapshot is None:
                        entries.pop(instance_id, None)
                        changed = True
                        note = (
                            "the registered leftover process "
                            f"(pid {pid}) is no longer running; the model lock was released"
                        )
                        self._mark_recovered_instance_stopped(
                            instance_id, warning=note
                        )
                        reports.append(
                            {
                                "instance_id": instance_id,
                                "pid": int(pid),
                                "status": "cleared_dead",
                            }
                        )
                        continue
                    if self._orphan_identity_matches(entry, snapshot):
                        if self._terminate_orphan_process(int(pid)):
                            entries.pop(instance_id, None)
                            changed = True
                            warning = self._orphan_cleaned_warning(int(pid), port)
                            LOGGER.warning(
                                "recheck stopped verified orphan instance=%s pid=%s",
                                instance_id,
                                pid,
                            )
                            self._record_cleaned_visible(
                                entry, instance_id, int(pid), warning
                            )
                            reports.append(
                                {
                                    "instance_id": instance_id,
                                    "pid": int(pid),
                                    "status": "cleaned",
                                }
                            )
                        else:
                            blocking = True
                            warning = self._orphan_unterminated_warning(int(pid), port)
                            self._ensure_unresolved_visible(entry, instance_id, warning)
                            reports.append(
                                {
                                    "instance_id": instance_id,
                                    "pid": int(pid),
                                    "status": "unterminated",
                                }
                            )
                    else:
                        blocking = True
                        warning = self._orphan_unverified_warning(int(pid), port)
                        self._ensure_unresolved_visible(entry, instance_id, warning)
                        reports.append(
                            {
                                "instance_id": instance_id,
                                "pid": int(pid),
                                "status": "unverified",
                            }
                        )
                if not blocking:
                    self._unresolved_orphan_models.pop(key, None)
            if changed:
                self._write_registry_locked(entries)
            self._orphan_reports.extend(reports)
        return reports

    def reconcile_orphans(self) -> list[dict[str, Any]]:
        """Find/clean children left by a crashed backend; safe to call repeatedly.

        Returns a list of report dicts (also kept on ``self._orphan_reports``).
        Only processes proven to be our own (persisted PID + creation time +
        exact server/model/port command line) are terminated. Unverifiable
        entries are left running and recorded fail-closed.
        """
        with self._registry_lock:
            entries = self._read_registry_locked()
            if not entries:
                self._orphans_reconciled = True
                self._unresolved_orphan_models = {}
                return []
            reports: list[dict[str, Any]] = []
            remaining: dict[str, dict[str, Any]] = {}
            unresolved_models: dict[str, int] = {}

            def remember_unresolved(entry: Mapping[str, Any], pid: int) -> None:
                model_path = str(entry.get("model_path") or "").strip()
                if model_path:
                    unresolved_models[
                        os.path.normcase(os.path.abspath(model_path))
                    ] = int(pid)

            for instance_id, entry in entries.items():
                try:
                    pid = int(entry.get("pid"))
                except (TypeError, ValueError):
                    continue
                with self._lock:
                    existing = self._instances.get(instance_id)
                if existing is not None and getattr(existing, "process", None) is not None:
                    remaining[instance_id] = entry
                    continue
                snapshot = self._inspect_process(pid)
                if snapshot is None:
                    note = (
                        "the registered leftover process "
                        f"(pid {pid}) is no longer running; the model lock was released"
                    )
                    self._mark_recovered_instance_stopped(
                        instance_id,
                        warning=note,
                    )
                    reports.append(
                        {"instance_id": instance_id, "pid": pid, "status": "dead"}
                    )
                    continue
                if not self._orphan_identity_matches(entry, snapshot):
                    warning = self._orphan_unverified_warning(pid, entry.get("port"))
                    LOGGER.warning(
                        "unverified orphan candidate instance=%s pid=%s; not touching it",
                        instance_id,
                        pid,
                    )
                    self._ensure_unresolved_visible(entry, instance_id, warning)
                    reports.append(
                        {
                            "instance_id": instance_id,
                            "pid": pid,
                            "status": "unverified",
                        }
                    )
                    # Keep the row so a later session can retry verification
                    # instead of forgetting a possibly launcher-owned child.
                    remaining[instance_id] = entry
                    remember_unresolved(entry, pid)
                    continue
                terminated = self._terminate_orphan_process(pid)
                if terminated:
                    warning = self._orphan_cleaned_warning(pid, entry.get("port"))
                    LOGGER.warning(
                        "stopped verified orphan instance=%s pid=%s",
                        instance_id,
                        pid,
                    )
                    self._record_cleaned_visible(entry, instance_id, pid, warning)
                    reports.append(
                        {
                            "instance_id": instance_id,
                            "pid": pid,
                            "status": "cleaned",
                        }
                    )
                else:
                    warning = self._orphan_unterminated_warning(pid, entry.get("port"))
                    LOGGER.warning(
                        "could not stop verified orphan instance=%s pid=%s",
                        instance_id,
                        pid,
                    )
                    self._ensure_unresolved_visible(entry, instance_id, warning)
                    reports.append(
                        {
                            "instance_id": instance_id,
                            "pid": pid,
                            "status": "unterminated",
                        }
                    )
                    remaining[instance_id] = entry
                    remember_unresolved(entry, pid)
            self._write_registry_locked(remaining)
            self._orphan_reports.extend(reports)
            self._unresolved_orphan_models = unresolved_models
            self._orphans_reconciled = True
            return reports

    def _ensure_orphans_reconciled(self) -> None:
        if self._orphans_reconciled:
            return
        try:
            self.reconcile_orphans()
        except Exception:  # noqa: BLE001 - recovery must never block launching
            LOGGER.exception("orphan reconciliation failed")
            self._orphans_reconciled = True

    # ========== 日志和订阅 ==========

    def _append_log(self, instance: Instance, source: str, line: str) -> None:
        """追加日志并通知订阅者，同时守住行数与字节预算。

        **整段"追加 + 计数 + 裁剪"必须在 ``_log_buffer_lock`` 内完成。**
        至少三个线程会往同一个实例追加日志：stdout 读线程、监控线程，以及
        经 ``asyncio.to_thread`` 执行的 ``stop_instance``。此前这段是无锁的
        读-改-写（``deque.append`` → ``+=`` → 裁剪循环），于是：

        - 计数漂移：实测 8 线程 × 500 行后 ``_log_buffer_bytes`` 与
          ``sum(len(e.line))`` 相差一个数量级（甚至归零）—— 少计一侧让缓冲
          能装到 ``max_lines × 16 KiB``，§2.21 的字节预算形同虚设；多计一侧
          则每追加一行就把缓冲清空，日志页看不到宣称要保留的内容；
        - 裁剪循环里的两个线程可能都看到非空 ``logs``，其中一个 ``popleft()``
          撞上空 deque，``IndexError`` 从 ``_read_stdout`` / ``stop_instance``
          冒出去（读线程是 daemon，异常直接带走日志收集）。

        锁是每实例独立的，不与 ``_log_file_lock`` 合并：后者护的是落盘流，
        两者没有嵌套关系，合并只会让写入路径上的争用面积变大。
        订阅者回调放在锁**外**调用，避免把用户回调里的阻塞带进日志路径。
        """
        entry = LogEntry(timestamp=time.time(), source=source, line=line)
        max_lines = getattr(instance, "_log_buffer_max_lines", 5000) or 5000
        with instance._log_buffer_lock:
            instance.logs.append(entry)
            instance._log_buffer_bytes += len(line.encode("utf-8", "replace"))
            while instance.logs and (
                len(instance.logs) > max_lines
                or instance._log_buffer_bytes > MAX_LOG_BUFFER_BYTES
            ):
                dropped = instance.logs.popleft()
                instance._log_buffer_bytes -= len(
                    dropped.line.encode("utf-8", "replace")
                )
            # 计数以缓冲里的真实内容为准：任何一处漏算/重算都会被下一次追加
            # 纠正，而不是把误差永久累积下去。
            if not instance.logs:
                instance._log_buffer_bytes = 0
            elif instance._log_buffer_bytes < 0:
                instance._log_buffer_bytes = 0
        self._persist_log_line(instance, entry)
        for sub in list(instance._log_subscribers):
            try:
                sub(entry)
            except Exception:
                # 订阅者异常不能让日志写入路径静默失效；至少留下实例与异常。
                LOGGER.warning(
                    "log subscriber failed for instance %s", instance.id, exc_info=True
                )

    def _persist_log_line(self, instance: Instance, entry: LogEntry) -> None:
        """可选地把实例日志追加到 data/logs/instances/<id>.log。

        崩溃/重启后内存环形缓冲即丢失，落盘使得事后排障成为可能；
        单实例写入失败只禁用该实例的落盘，不影响主流程。
        单文件超过 INSTANCE_LOG_MAX_BYTES 时轮转出 .1（单备份足够）。
        """
        if not instance._log_persist_enabled or instance._log_persist_failed:
            return
        try:
            with instance._log_file_lock:
                if instance._log_persist_closed:
                    return
                stream = instance._log_file
                if stream is None:
                    # 经 config 模块动态解析，测试中可被重定向到临时目录
                    log_dir = Path(_config.DATA_DIR) / "logs" / "instances"
                    log_dir.mkdir(parents=True, exist_ok=True)
                    target = log_dir / f"{instance.id}.log"
                    try:
                        if target.stat().st_size >= INSTANCE_LOG_MAX_BYTES:
                            _rotate_instance_log_file(target)
                    except OSError:
                        pass
                    stream = open(  # noqa: SIM115 - 显式按实例生命周期管理关闭
                        target,
                        "a",
                        encoding="utf-8",
                        errors="replace",
                    )
                    instance._log_file = stream
                    instance._log_file_path = target
                    instance._log_file_bytes = 0
                stamp = datetime.fromtimestamp(entry.timestamp).strftime("%Y-%m-%d %H:%M:%S")
                line = f"[{stamp}] [{entry.source}] {entry.line}\n"
                stream.write(line)
                stream.flush()
                instance._log_file_bytes += len(line.encode("utf-8", "replace"))
                if instance._log_file_bytes >= INSTANCE_LOG_MAX_BYTES:
                    stream.close()
                    instance._log_file = None
                    instance._log_file_bytes = 0
                    _rotate_instance_log_file(instance._log_file_path)
        except OSError:
            instance._log_persist_failed = True
            LOGGER.warning(
                "disabling log persistence for instance %s after write failure",
                instance.id,
                exc_info=True,
            )

    def subscribe_logs(self, instance_id: str, callback: Callable[[LogEntry], None]) -> bool:
        """订阅实例日志推送"""
        instance = self.get_instance(instance_id)
        if instance is None:
            return False
        instance._log_subscribers.append(callback)
        return True

    def unsubscribe_logs(self, instance_id: str, callback: Callable[[LogEntry], None]) -> None:
        instance = self.get_instance(instance_id)
        if instance is None:
            return
        try:
            instance._log_subscribers.remove(callback)
        except ValueError:
            pass

    def subscribe_instance_changes(self, callback: Callable[[], None]) -> None:
        """订阅任意实例的状态变化（供 /ws/instances 广播使用）"""
        with self._lock:
            self._instance_change_listeners.append(callback)

    def unsubscribe_instance_changes(self, callback: Callable[[], None]) -> None:
        with self._lock:
            try:
                self._instance_change_listeners.remove(callback)
            except ValueError:
                pass

    def _notify_status(self, instance: Instance) -> None:
        """通知状态变更，并同步启动历史记录状态"""
        # 同步历史记录状态
        self._sync_history(instance)
        # 管理器级广播：任意实例状态变化都通知 /ws/instances 订阅者
        with self._lock:
            listeners = list(self._instance_change_listeners)
        for listener in listeners:
            try:
                listener()
            except Exception:
                pass

    def _sync_history(self, instance: Instance) -> None:
        """将实例当前状态同步到启动历史记录"""
        if not instance.history_record_id:
            return
        try:
            status_map = {
                InstanceStatus.STARTING: "starting",
                InstanceStatus.RUNNING: "running",
                InstanceStatus.STOPPING: "stopping",
                InstanceStatus.STOPPED: "stopped",
                InstanceStatus.FAILED: "failed",
            }
            hist_status = status_map.get(instance.status)
            if hist_status is None:
                return

            kwargs: dict[str, Any] = {"status": hist_status}
            # 终态时补充 stopped_at / duration / exit_code / error
            if instance.status in (InstanceStatus.STOPPED, InstanceStatus.FAILED):
                if instance.stopped_at:
                    kwargs["stopped_at"] = datetime.fromtimestamp(instance.stopped_at).isoformat()
                if instance.started_at and instance.stopped_at:
                    kwargs["duration_seconds"] = int(instance.stopped_at - instance.started_at)
                if instance.exit_code is not None:
                    kwargs["exit_code"] = instance.exit_code
                if instance.error_message:
                    kwargs["error_message"] = instance.error_message
            history_store.update_status(instance.history_record_id, **kwargs)
        except Exception as e:
            # 历史同步失败不影响主流程
            LOGGER.exception("failed to sync history for instance %s: %s", instance.id, e)

    def find_available_port(
        self,
        host: str = "127.0.0.1",
        start: int | None = None,
        end: int | None = None,
        *,
        exclude: set[int] | None = None,
    ) -> int:
        """在指定范围内找到可用端口"""
        cfg = get_config()
        start = start or cfg.get("instance_port_start", 8080)
        end = end or cfg.get("instance_port_end", 8090)
        skipped = exclude or set()
        for port in range(start, end + 1):
            if port in skipped:
                continue
            if not self._is_port_in_use(host, port):
                return port
        raise RuntimeError(f"no available port in range {start}-{end}")


# 全局单例
_process_manager: ProcessManager | None = None
_process_manager_lock = threading.Lock()


def get_process_manager() -> ProcessManager:
    global _process_manager
    if _process_manager is None:
        # 事件循环线程与 to_thread 工作线程可能同时首次调用；无锁会各自
        # 构造一个 manager，后者的实例/端口预留对前者不可见。
        with _process_manager_lock:
            if _process_manager is None:
                manager = ProcessManager()
                # The backend process may have died without running lifespan
                # cleanup and left launcher-owned llama-server children alive.
                # Recover them before any route/model-residency call can spawn
                # a second copy of the same model.
                manager._ensure_orphans_reconciled()
                _process_manager = manager
    return _process_manager
