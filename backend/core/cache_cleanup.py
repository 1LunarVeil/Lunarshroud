"""清理**可再生**缓存。

设置页的「清理缓存」只做这件事：丢弃进程内的探测/能力缓存、GPU 快照缓存，
以及数据目录里中断写入留下的临时文件。所有条目都能在下一次使用时重新生成，
因此删掉它们不改变任何用户可见的状态。

**绝不触碰**：``config.json``、``chats.db`` / ``history.db`` / ``knowledge.db``、
知识库文档与向量、模型文件、备份。这里没有"按目录大小清空"的通用逻辑，只有
一份写死的白名单 —— 缓存清理没有扩面空间，正是它不会误删用户数据的理由。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from core.atomic_json import (
    ORPHAN_TMP_MIN_AGE_SECONDS,
    find_orphan_tmp_files,
)


def _clear_memory_caches(monitor: Any | None) -> list[dict[str, Any]]:
    """清进程内的派生缓存，返回逐项说明。"""
    from core import gguf_probe, mcp_tools, model_manifest, server_probe

    cleared: list[dict[str, Any]] = []
    gguf_probe.clear_probe_cache()
    cleared.append({"name": "gguf-probe-cache", "scope": "memory"})
    server_probe.clear_server_cache()
    cleared.append({"name": "server-probe-cache", "scope": "memory"})
    model_manifest.clear_manifest_cache()
    cleared.append({"name": "model-manifest-cache", "scope": "memory"})
    mcp_tools.bust_cache(None)
    cleared.append({"name": "mcp-tools-cache", "scope": "memory"})
    if monitor is not None:
        monitor.clear_cache()
        cleared.append({"name": "gpu-snapshot-cache", "scope": "memory"})
    return cleared


def _clear_orphan_temp_files(data_dir: Path) -> dict[str, Any]:
    """删除数据目录（含 ``model-defaults``）里中断写入的 ``.*.tmp``。

    ``min_age_seconds`` 沿用启动清理的保守阈值：更年轻的临时件可能属于另一个
    正在写入的进程（配置保存、模型默认值保存都走 ``atomic_write_json``）。
    """
    directories = [data_dir, data_dir / "model-defaults"]
    removed_files = 0
    removed_bytes = 0
    for directory in directories:
        for entry in find_orphan_tmp_files(
            directory, min_age_seconds=ORPHAN_TMP_MIN_AGE_SECONDS
        ):
            try:
                size = entry.stat().st_size
                entry.unlink()
            except OSError:
                continue
            removed_files += 1
            removed_bytes += size
    return {
        "name": "orphan-temp-files",
        "scope": "disk",
        "files": removed_files,
        "bytes": removed_bytes,
    }


def clear_regenerable_caches(
    data_dir: Path | str, *, monitor: Any | None = None
) -> dict[str, Any]:
    """清缓存并报告每一项的名称与回收量。

    ``monitor`` 是 ``gpu_monitor.SystemMonitor``，由调用方传入而不是在这里
    import ``main``：``main`` 在导入期就会构造应用，反向依赖会形成环。
    """
    cleared = _clear_memory_caches(monitor)
    temp = _clear_orphan_temp_files(Path(data_dir))
    cleared.append(temp)
    freed_bytes = sum(int(item.get("bytes") or 0) for item in cleared)
    freed_files = sum(
        int(item.get("files") or 0) for item in cleared if item.get("scope") == "disk"
    )
    return {
        "cleared": cleared,
        "freed_bytes": freed_bytes,
        "freed_files": freed_files,
    }
