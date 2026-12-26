"""系统接口的路由（health / ready / config / overview / capabilities）。

自 ``main.py`` 原样搬入（函数体未改）。结构照 ``api/history.py`` 的模板。

**本模块刻意不持有 ``SESSION_ID`` / ``readiness_proof`` / ``get_monitor`` /
``_runtime_for_launch`` 的模块级引用**：它们在 ``main`` 里被
``monkeypatch.setattr(main, …)`` 替换（auth 覆盖测试改 SESSION_ID，
overview 测试改 get_monitor）。复制成模块级常量会让 patch 打不到，
测试变成打给一个没人用的副本 —— 假绿。``api/__init__.py`` 的迁移约定第 2 条
说的就是这件事。
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

from config import (
    CHAT_PANEL_WIDTH_DEFAULT,
    CHAT_PANEL_WIDTH_RANGE,
    CHAT_SIDEBAR_WIDTH_DEFAULT,
    CHAT_SIDEBAR_WIDTH_RANGE,
    CHAT_SIDEBAR_WIDTH_RATIO,
    UI_SCALE_DEFAULT,
    UI_SCALE_RANGE,
    UI_SCALE_STEP,
    get_config,
    update_config,
)
from core import runtime_registry
from core.capabilities import build_capabilities
from core.server_probe import resolve_server_path
from fastapi import APIRouter, HTTPException, Query

router = APIRouter()

# `GET /api/system/config` 追加的**派生**字段（2026-12）。
#
# 它们不是配置项：不写入 `config.json`，也不在 `DEFAULT_CONFIG` 里。
# `web_search_available` / `web_search_unavailable_reason` 由后端现场调用
# `core.web_fetch.gate_reason()` 计算；前端据此决定聊天框联网搜索图标的可用性，
# 不再用「端点是否非空」自行推断（默认服务商 wikipedia 免端点）。
# `web_search_key_configured` 是密钥脱敏后的替身：GET/PUT 都不回传
# `web_search_api_key` 本身（AGENTS §2.40），页面只能知道"是否已配置"。
# `shortcuts` 是快捷键目录（动作、配置键、默认值与当前值）：设置页与窗口级
# 处理函数都从这里取，避免在 UI 里再维护第二张绑定表。
# 设置页会把整份 GET 响应播种进草稿再整体 PUT 回来，所以 PUT 必须忽略它们，
# 否则会被 `update_config` 当成未知键 400。
DERIVED_CONFIG_FIELDS = frozenset(
    {
        "web_search_available",
        "web_search_unavailable_reason",
        "web_search_key_configured",
        "shortcuts",
    }
)


@router.get("/api/system/health")
async def api_system_health():
    import main

    return {"status": "ok", "session_id": main.SESSION_ID, "pid": os.getpid()}


@router.get("/api/system/ready")
async def api_system_ready(
    session: str = Query("", max_length=128),
    nonce: str = Query("", max_length=128),
):
    """外壳的就绪探测：以 nonce 的 HMAC 证明"我就是你拉起的那个后端"。

    不带任何令牌，因此外壳无需在确认对端身份之前泄露秘密。答错会话号一律
    404 —— 不给"这个端口上确实有个 LunarShroud"这种确认信息。

    响应里的 ``proof`` 是 ``HMAC-SHA256(token, context+nonce)``。没有 nonce
    （或后端跑在不安全开发模式、根本没有令牌）时不返回 proof：外壳据此拒绝
    把对端认成自己的后端。占端口的进程看得到 nonce，但没有令牌算不出 proof。
    """
    import main

    if not main.SESSION_ID or not main._constant_time_str_eq(main.SESSION_ID, session):
        raise HTTPException(404, "no such session")
    return {
        "status": "ready",
        "session_id": main.SESSION_ID,
        "pid": os.getpid(),
        "proof": main.readiness_proof(nonce),
    }


@router.get("/api/system/config")
async def api_get_config():
    """获取全局配置（凭据字段已脱敏）。

    ``api_server_key`` 与 ``web_search_api_key`` 都是凭据，**不得回传给页面**
    （AGENTS §2.40：密钥字段在每一条响应上都要脱敏）。``api_server_admin.py``
    的状态端点在 2026-10 就确立了这条规则（只回 ``key_configured`` 布尔）；
    ``web_search_api_key`` 曾经漏掉，以明文随本端点返回（2026-12-04 审计
    finding 2，README 的"密钥不出现在 API 响应"承诺因此不成立）。现在两者都
    被清空，联网搜索侧额外给出 ``web_search_key_configured`` 布尔。

    契约保持"键在、值为空串"：前端按 `DEFAULT_CONFIG` 的形状渲染表单，缺键会让
    设置页显示出未定义的输入框。派生字段（见下）是唯一的例外：它们不在
    `DEFAULT_CONFIG` 里、不落盘、不参与 PUT，因此不会让设置页出现"无对应
    `data-field` 的配置键"。空串正好等价于"留空 = 保持不变"，与
    ``frontend/js/settings.js`` 的保存逻辑一致；"是否已设置"由
    ``web_search_key_configured``（联网搜索）与
    ``GET /api/api-server/status`` 的 ``key_configured``（网关）回答。
    """
    raw = dict(get_config())
    # 联网搜索可用性：**后端是唯一真相**（2026-12 缺陷修复）。
    #
    # 前端曾用「`web_search_endpoint` 非空」判断图标能否点击；而后端门禁只在
    # 服务商 `needs_endpoint`（searxng/custom）或 `needs_key`（tavily）时才要求
    # 对应项，默认的 `wikipedia` 免端点免密钥 —— 于是搜索完全可用、图标却永久
    # 禁用。这里把 `gate_reason()` 的判定与可读原因直接下发：判定只有一份，
    # 前端不再复制。
    #
    # 用**未脱敏**的配置判定：脱敏会清空密钥，若拿脱敏后的副本判定，`tavily`
    # 会被误报成"缺 API Key"。
    from core import web_fetch

    reason = web_fetch.gate_reason(raw)

    cfg = dict(raw)
    # 两条凭据一并脱敏。`web_search_key_configured` 先从未脱敏副本取值，
    # 保证它回答的是"库里有没有"，而不是"脱敏后还剩没剩"。
    cfg["web_search_key_configured"] = bool(str(raw.get("web_search_api_key") or ""))
    for secret in ("api_server_key", "web_search_api_key"):
        if str(cfg.get(secret) or ""):
            cfg[secret] = ""
    cfg["web_search_available"] = reason is None
    cfg["web_search_unavailable_reason"] = reason
    # 快捷键目录。设置页渲染它、窗口级处理函数按它匹配按键 —— 只有这一份。
    from core import shortcuts

    cfg["shortcuts"] = shortcuts.describe(raw)
    return cfg


@router.put("/api/system/config")
async def api_update_config(body: dict):
    """更新全局配置。

    ``llama_server_path`` 与运行环境注册表的默认项是同一件事的两个视图：
    设置页写路径时，若该路径已注册为一个 profile，必须同时把注册表的 gguf
    默认项指向它；否则"设置页显示 A、实际启动却按注册表默认 B"——用户改完
    设置、重启后用的还是旧构建，界面上却看不出任何异常。反向镜像（注册表
    默认项 → 配置路径）在 ``api_set_runtime_preferences`` 里，两条方向成对。

    同步失败不回滚配置保存：路径本身是有效设置，而注册表同步只是尽力而为，
    失败时保留"配置路径可用、注册表未跟随"的降级状态（启动仍按配置路径走）。

    **空串凭据表示"保持不变"，不是"清空"。** GET 端点从不回传
    ``api_server_key`` / ``web_search_api_key``（见上），而设置页把整份响应
    播种进草稿再整体 PUT 回来 —— 于是"改个端口后保存"会把用户已配置的密钥
    静默覆盖成空串（2026-11-23 前端审计复现）。要真正清除密钥必须走独立路由：
    网关用 ``DELETE /api/api-server/key``，联网搜索用
    ``DELETE /api/system/web-search/key``。两条路由都有明确名字，不会被任何
    "保存设置"的路径顺带触发（AGENTS §2.40）。

    **响应同样做脱敏。** 这个端点返回的是 `update_config()` 的完整配置，曾经
    把库里的密钥原样回显 —— GET 脱敏了、PUT 又漏出来，等于白做（引擎审计 F4）。
    """
    import main

    updates = dict(body)
    for secret in ("api_server_key", "web_search_api_key"):
        if not str(updates.get(secret) or ""):
            updates.pop(secret, None)
    # 设置页把 GET 的整份响应播种进草稿再整体 PUT 回来；派生字段不是配置项，
    # 必须在这里剔除，否则 `update_config` 会以「不支持的配置项」400 拒绝整次保存。
    for derived in DERIVED_CONFIG_FIELDS:
        updates.pop(derived, None)

    # **Only a changed path is mirrored.** The settings sheet seeds its draft from
    # the whole GET response and PUTs the whole thing back, so *every* save carries
    # `llama_server_path` — including the ones from the appearance and speech tabs.
    # Mirroring on key presence alone made an unrelated save report "registered the
    # path in System & engines; the build has not been probed yet", which is a claim
    # about a control the user never touched.
    previous_path = str(get_config().get("llama_server_path") or "").strip()
    updated = update_config(updates)
    if "llama_server_path" in updates and (
        str(updated.get("llama_server_path") or "").strip() != previous_path
    ):
        try:
            mirrored = await asyncio.to_thread(
                runtime_registry.sync_config_path_to_default_preference,
                updated.get("llama_server_path", ""),
            )
            if mirrored:
                updated = {**updated, "runtime_default_synced": mirrored}
        except Exception:  # noqa: BLE001 - 同步是增强，不得让配置保存失败
            main.LOGGER.exception("could not mirror llama_server_path into runtime default")
    # Same redaction as the GET. The contract "the key never leaves the backend" has to
    # hold on every response, not just the one that was audited in 2026-11-03.
    response = dict(updated)
    for secret in ("api_server_key", "web_search_api_key"):
        if str(response.get(secret) or ""):
            response[secret] = ""
    return response


@router.delete("/api/system/web-search/key")
async def api_web_search_key_delete():
    """清除已保存的联网搜索 API Key。

    与 ``DELETE /api/api-server/key`` 同一条纪律：``PUT /api/system/config`` 把
    空串当作"保持不变"（设置页会把脱敏后的整份配置回写），所以"清除"必须有
    自己的路由，不能依附在任何"保存设置"的动作上（AGENTS §2.40）。
    """
    update_config({"web_search_api_key": ""})
    return {"cleared": True, "web_search_key_configured": False}


@router.get("/api/system/layout-limits")
async def api_layout_limits():
    """布局约束的**唯一真相**：侧栏/面板宽度区间与全局缩放范围。

    这组数字曾经同时写在四处并互相漂移：后端校验是 (200,420)/(260,420)，
    拖拽手柄是 224–440，外观设置页的 `<input max>` 是 420，`tokens.css` 里的
    `--sidebar-w-min/max` 是一份**没人读**的值。可复现的后果：用户把侧栏拖到
    430 → 前端照拖、PUT 被后端 400 拒 → 保存 mutation 没有 onError，错误被
    吞 → 重启后布局静默丢失，界面上没有任何一处提示。

    所以约束由**校验它的那一侧**发出，UI 启动时读一次。值来自 `config.py`
    的常量（本模块不重复字面量）：改区间只改一处，端点与校验自动同步。

    前端滑杆按 `min + step * n` 计算位置，浮点结果可能比 `max` 高一个 ULP
    （0.8 + 0.05×12 = 1.4000000000000001）。`_is_number_in_range` 因此带
    1e-9 容差 —— 否则端点说"1.4 可用"，而前端自己的滑杆顶格产生的值被 400
    拒掉，正是本端点要消灭的那个缺陷换了个形式。

    纯函数、不读 `main`：这里没有任何需要 `monkeypatch.setattr(main, …)` 的
    全局（见模块 docstring 的约定）。
    """
    return {
        "sidebar": {
            "min": CHAT_SIDEBAR_WIDTH_RANGE[0],
            "max": CHAT_SIDEBAR_WIDTH_RANGE[1],
            "default": CHAT_SIDEBAR_WIDTH_DEFAULT,
            # Fraction of the window the column may occupy. The frontend intersects
            # this with the pixel range: a narrow window clamps to the pixel floor,
            # a very wide one to the ratio ceiling.
            "min_ratio": CHAT_SIDEBAR_WIDTH_RATIO[0],
            "max_ratio": CHAT_SIDEBAR_WIDTH_RATIO[1],
        },
        "panel": {
            "min": CHAT_PANEL_WIDTH_RANGE[0],
            "max": CHAT_PANEL_WIDTH_RANGE[1],
            "default": CHAT_PANEL_WIDTH_DEFAULT,
        },
        "scale": {
            "min": UI_SCALE_RANGE[0],
            "max": UI_SCALE_RANGE[1],
            "step": UI_SCALE_STEP,
            "default": UI_SCALE_DEFAULT,
        },
    }


@router.get("/api/system/overview")
async def api_system_overview():
    """获取当前系统资源快照"""
    import main

    return await asyncio.to_thread(main._collect_system_overview)


@router.get("/api/system/capabilities")
async def api_system_capabilities(model: str | None = None, runtime_id: str | None = None):
    """本机构建能力 +（可选）指定模型的能力。

    不带 `model` 时只返回构建级能力（本机 llama-server 支持哪些参数、
    `--spec-type` 的**权威**取值、schema 是否已漂移）。

    带上 `model` 会额外探测该 GGUF 与同目录配套文件 —— 用快速模式，
    单个模型 1~4 ms，所以模型列表里逐个调用也不会卡。

    `model` 是客户端传入的路径，与 `/api/models/scan?directory=` 暴露面相同；
    启动器只监听 127.0.0.1（backend/config.py 强制），与既有设计一致。
    """
    import main

    # 运行环境解析是"增强"，不是这个端点成立的前提。
    #
    # `_runtime_for_launch(None)` 在**注册表默认项探测失败**时会抛 400
    # （"runtime probe failed: rt_xxx"）。旧代码没有接住它，于是"只问本机构建
    # 能力"的请求整体 400 —— 新手指南会显示"构建探测失败"，而真正的原因是一个
    # 失效的注册表默认项。注册表默认项失效不该让只读的能力查询变成错误：
    # 退回到配置里的 llama_server_path（与没有注册表时同一行为）即可。
    runtime_path = None
    try:
        _, _, runtime_path = await asyncio.to_thread(main._runtime_for_launch, runtime_id)
    except HTTPException as error:
        if runtime_id:
            # 调用方**显式点名**了一个不可用的运行环境：那是真实错误，必须报。
            raise
        main.LOGGER.warning(
            "capabilities: default runtime unusable (%s); falling back to configured path",
            error.detail,
        )
    if runtime_path:
        exe = runtime_path
    else:
        configured = get_config().get("llama_server_path", "")
        # probe_server 内部会按应用目录/PATH 解析相对名，解析失败直接返回
        # "路径不存在"而不会相对 CWD 执行（AGENTS §2.1）。这里保留配置原值，
        # 好让失败结果里的 path/error 指向用户实际填写的内容。
        exe = resolve_server_path(configured) or configured
    return await asyncio.to_thread(build_capabilities, model_path=model, exe_path=exe)


@router.get("/api/system/storage")
async def api_system_storage():
    """数据目录与三个 SQLite 库的**真实**可写性。

    存在的理由（2026-11-03 实测缺陷）：三个库同时只读时，启动期的
    ``init_db()`` 失败被 ``except Exception`` 吞掉，后端照常起来、界面完全
    正常，而每一次保存都在 500 —— 用户看到的却是"网络请求失败：Failed to
    fetch"。日志里 ``readonly`` 出现 116 次，界面上一次都没说对。

    这个端点让前端能把"存储不可写"说成一句人话，并且在启动时就挂出常驻
    警告条，而不是等到用户写完一整段对话才失败。

    探测用的是**真实写事务**（见 ``sqlite_recovery.probe_writable``），
    不是 ``os.access`` —— Windows 上后者不看 ACL。
    """
    from pathlib import Path

    import main
    from core import sqlite_recovery

    data_dir = Path(main.DATA_DIR)
    databases = {
        "chats": data_dir / "chats.db",
        "history": data_dir / "history.db",
        "knowledge": data_dir / "knowledge.db",
    }
    report: dict[str, Any] = {
        "data_dir": str(data_dir),
        "data_dir_writable": None,
        "databases": {},
        "writable": True,
        "reasons": [],
    }

    directory_reason = await asyncio.to_thread(
        _probe_directory_writable, data_dir
    )
    report["data_dir_writable"] = not directory_reason
    if directory_reason:
        report["writable"] = False
        report["reasons"].append(directory_reason)

    for label, path in databases.items():
        reason = await asyncio.to_thread(sqlite_recovery.probe_writable, path, label)
        report["databases"][label] = {
            "path": str(path),
            "writable": not reason,
            "reason": reason,
        }
        if reason:
            report["writable"] = False
            report["reasons"].append(reason)

    # Size + free space. The user's question was "a knowledge base on C: will eat
    # the system drive" — answering it needs three numbers, and making the UI ask
    # for them separately means three more probes that can each hang on a slow
    # network drive.
    report["usage"] = await asyncio.to_thread(_disk_usage_report, data_dir)
    return report


def _disk_usage_report(directory: Path) -> dict[str, Any]:
    """数据目录占用与所在卷的剩余空间。

    目录大小是**有预算**的递归求和：遇到权限/竞态错误跳过而不是抛（这个端点
    是给界面看的诊断，不能因为一个被锁住的日志文件 500）。条目数与总耗时有
    上限，避免在一个十几万文件的目录上把请求拖到超时。

    ``Path`` 是模块级导入的（函数签名用到了它），所以这里不再重复 import ——
    之前把它写在路由函数体内，导致这个辅助函数在运行时 `NameError`。
    """
    import shutil
    import time

    budget_entries = 50_000
    budget_seconds = 2.0
    started = time.monotonic()
    total = 0
    files = 0
    truncated = False
    for root, _dirnames, filenames in os.walk(directory, onerror=lambda _error: None):
        for name in filenames:
            files += 1
            if files > budget_entries or time.monotonic() - started > budget_seconds:
                truncated = True
                break
            try:
                total += (Path(root) / name).stat().st_size
            except OSError:
                continue
        if truncated:
            break

    free = None
    capacity = None
    try:
        usage = shutil.disk_usage(str(directory))
        free = usage.free
        capacity = usage.total
    except OSError:
        pass

    databases: dict[str, int] = {}
    for label in ("chats", "history", "knowledge"):
        candidate = directory / f"{label}.db"
        try:
            databases[label] = candidate.stat().st_size if candidate.is_file() else 0
        except OSError:
            databases[label] = 0

    return {
        "data_dir_bytes": total,
        "data_dir_files": files,
        "truncated": truncated,
        "volume_free_bytes": free,
        "volume_total_bytes": capacity,
        "database_bytes": databases,
    }


def _probe_directory_writable(directory) -> str:
    """目录能否新建文件；不能则返回原因。"""
    import uuid

    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / f".write-probe-{uuid.uuid4().hex[:8]}"
        probe.write_bytes(b"probe")
        probe.unlink()
        return ""
    except OSError as error:
        return f"data directory is not writable ({directory}): {error}"


@router.post("/api/system/data-dir/migrate")
async def api_migrate_data_dir(body: dict):
    """Copy the data directory to ``target`` and point the launcher at it.

    The move is a **copy plus a pointer file**; the source stays untouched so the
    user can roll back by deleting the pointer. It is refused while an instance is
    running: the databases are open, and a snapshot taken mid-generation is not a
    state the user would recognise as "my data".

    Response: the copied file manifest plus `restart_required: true`. The new
    location is read on the next start (`config._frozen_data_dir`), never mid-run:
    the SQLite path constants are bound at import time.
    """
    import config as config_module
    import main
    from core import data_migration

    target = str(body.get("target") or "").strip() if isinstance(body, dict) else ""
    if not target:
        raise HTTPException(400, "target is required")

    manager = main.get_process_manager()
    live = [
        instance.id
        for instance in manager.list_instances()
        if instance.status in {
            main.InstanceStatus.STARTING,
            main.InstanceStatus.RUNNING,
            main.InstanceStatus.STOPPING,
        }
    ]
    if live:
        raise HTTPException(
            409,
            "stop every running instance first; a live database cannot be snapshotted "
            f"consistently (running: {len(live)})",
        )

    pointer = Path(config_module.PROJECT_ROOT) / config_module.DATA_LOCATION_FILE
    try:
        return await asyncio.to_thread(
            data_migration.migrate, Path(main.DATA_DIR), Path(target), pointer
        )
    except data_migration.MigrationError as error:
        raise HTTPException(400, str(error)) from error


@router.delete("/api/system/data-dir/location")
async def api_clear_data_dir_location():
    """Roll back a migration by removing the pointer file.

    Kept separate from the migrate route for the same reason `DELETE
    /api/api-server/key` is separate from the config PUT: a destructive action
    must have its own name, so no "save settings" path can trigger it by accident.
    """
    import config as config_module
    from core import data_migration

    removed = await asyncio.to_thread(
        data_migration.remove_pointer,
        Path(config_module.PROJECT_ROOT) / config_module.DATA_LOCATION_FILE,
    )
    return {"removed": removed, "restart_required": removed}


@router.get("/api/system/paths")
async def api_system_paths():
    """运行期路径与版本信息（设置页「开发者」分类用）。

    **只读、不含凭据**。这些路径本来就在用户的机器上、用户自己的进程里，
    列出来是为了让"日志在哪 / 数据在哪 / 配置在哪"能被直接复制，而不是让人
    去翻文档或猜 ``%APPDATA%``。

    刻意**不**读 ``main.APP_VERSION`` 之外的东西：版本号的单一来源是
    ``src-tauri/tauri.conf.json``（打包时由外壳注入环境变量），后端只做转发。
    """
    import platform
    import sys
    from pathlib import Path

    import main

    data_dir = Path(main.DATA_DIR)
    return {
        "data_dir": str(data_dir),
        "logs_dir": str(data_dir / "logs"),
        "backend_log": str(data_dir / "logs" / "backend.log"),
        "instances_log_dir": str(data_dir / "logs" / "instances"),
        "config_file": str(data_dir / "config.json"),
        "model_defaults_dir": str(data_dir / "model-defaults"),
        "chats_db": str(data_dir / "chats.db"),
        "history_db": str(data_dir / "history.db"),
        "knowledge_db": str(data_dir / "knowledge.db"),
        "app_version": getattr(main, "APP_VERSION", ""),
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "frozen": bool(getattr(sys, "frozen", False)),
        # 让前端能显示"后端实际在听哪个端口"，与配置值区分开
        # （用户改端口后要重启，两者会短暂不一致）。
        "listening_port": getattr(main, "LISTENING_PORT", None),
        "configured_port": get_config().get("launcher_port"),
    }


# Log bundle size ceiling. A chatty model produces megabytes per hour; an unbounded
# bundle would be a memory spike on a machine already busy with a model.
MAX_LOG_BUNDLE_BYTES = 50 * 1024 * 1024


@router.post("/api/system/logs/cleanup")
async def api_logs_cleanup(dry_run: bool = Query(False)):
    """删除超过 ``log_retention_days`` 的实例日志（设置页的手动清理）。

    只作用于 ``<data>/logs/instances``，具体边界见
    ``core/log_retention.cleanup_instance_logs``。``dry_run=true`` 只统计不删除，
    两种模式返回同一份计数，用户因此能看到"本应删除多少 / 实际删除多少"。
    """
    import main
    from core import log_retention

    retention_days = get_config().get("log_retention_days", 0)
    try:
        return await asyncio.to_thread(
            log_retention.cleanup_instance_logs,
            Path(main.DATA_DIR) / "logs",
            retention_days,
            dry_run=dry_run,
        )
    except ValueError as error:
        raise HTTPException(400, str(error)) from error


@router.post("/api/system/cache/clear")
async def api_cache_clear():
    """清理**可再生**缓存（探测/能力、GPU 快照、孤儿临时文件）。

    白名单在 ``core/cache_cleanup.clear_regenerable_caches`` 里写死；数据库、
    对话、知识库、模型与配置不在其中，也不存在"按目录清空"的分支。
    """
    import main
    from core import cache_cleanup

    return await asyncio.to_thread(
        cache_cleanup.clear_regenerable_caches,
        Path(main.DATA_DIR),
        monitor=main.get_monitor(),
    )


@router.get("/api/system/logs/bundle")
async def api_log_bundle():
    """Zip everything under `logs/` for a support report.

    Two deliberate bounds:

    - **Only the `logs` directory**, resolved and compared with `is_relative_to` on
      the resolved path: a symlink or a crafted name cannot reach `chats.db` or
      `config.json` from here, and a sibling named `logs-evil` does not share a
      prefix by accident.
    - **A total-bytes ceiling.** Files are added until the ceiling is reached; the
      rest are listed in `_OMITTED.txt` inside the archive rather than being dropped
      silently, because whoever opens the zip has no other way to know it is partial.

    Built in memory: the caller is the same machine, and a temp file would need
    cleanup on every failure path.
    """
    import io
    import time
    import zipfile

    import main
    from fastapi.responses import StreamingResponse

    root = (Path(main.DATA_DIR) / "logs").resolve()
    if not root.is_dir():
        raise HTTPException(404, "no logs directory")

    buffer = io.BytesIO()
    omitted: list[str] = []
    total = 0
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            try:
                resolved = path.resolve()
            except OSError:
                omitted.append(path.name)
                continue
            if not resolved.is_relative_to(root):
                continue
            rel = resolved.relative_to(root).as_posix()
            try:
                size = resolved.stat().st_size
            except OSError:
                omitted.append(rel)
                continue
            if total + size > MAX_LOG_BUNDLE_BYTES:
                omitted.append(rel)
                continue
            try:
                archive.write(resolved, arcname=rel)
            except OSError:
                omitted.append(rel)
                continue
            total += size
        if omitted:
            archive.writestr(
                "_OMITTED.txt",
                "Left out: the bundle reached its "
                f"{MAX_LOG_BUNDLE_BYTES // (1024 * 1024)} MiB limit, or the file could "
                "not be read.\n\n" + "\n".join(omitted) + "\n",
            )

    stamp = time.strftime("%Y%m%d-%H%M%S")
    return StreamingResponse(
        iter([buffer.getvalue()]),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="lunarshroud-logs-{stamp}.zip"'
        },
    )
