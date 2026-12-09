"""实例日志保留清理。

实例日志由 ``process_manager`` 写到 ``<data>/logs/instances/<id>.log``，超限时
轮转出 ``<id>.log.1``（见 ``process_manager._rotate_instance_log_file``）。本模块
只处理这些文件：按 ``log_retention_days`` 删除 mtime 早于阈值的条目。

四条边界，任何一条都不因参数而放宽：

* **只在** ``<logs>/instances`` 内工作。每个候选文件都先 ``resolve`` 再与已
  ``resolve`` 的目录做 ``is_relative_to``，符号链接或 ``..`` 拼接都出不去。
* **只认实例日志的命名**（``*.log`` 与轮转的 ``*.log.1``）。``backend.log`` 与
  其他文件不在此列 —— 它们不是"实例日志"，删了会让排查失去上下文。
* **新于阈值的文件永不删除**。阈值来自 mtime，比较用 ``<`` 而不是 ``<=``。
* 目录不存在、不可读、单个文件删不掉都只是返回里的计数，不抛异常：这是设置页
  的一个诊断动作，不该因为一个被占用的日志让整次请求 500。
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from config import LOG_RETENTION_DAYS_RANGE


def _is_instance_log_name(name: str) -> bool:
    """实例日志与它轮转出的单份备份（``<id>.log`` / ``<id>.log.1``）。"""
    return name.endswith(".log") or name.endswith(".log.1")


def cleanup_instance_logs(
    logs_dir: Path | str,
    retention_days: int,
    *,
    dry_run: bool = False,
    now: float | None = None,
) -> dict[str, Any]:
    """删除（或仅统计，``dry_run=True``）超过保留天数的实例日志。

    返回里的 ``matched_*`` 是"按阈值本应删除"的数量与字节；``removed_*`` 是真正
    删掉的数量与字节。手工清理把它们一起报出来，用户才能看到"本来有多少、
    实际清了多少"；``dry_run`` 则用同一份计算只做预览。
    """
    low, high = LOG_RETENTION_DAYS_RANGE
    if isinstance(retention_days, bool) or not isinstance(retention_days, int):
        raise ValueError(f"retention_days must be an integer between {low} and {high}")
    days = retention_days
    if not (low <= days <= high):
        raise ValueError(f"retention_days must be an integer between {low} and {high}")

    logs_path = Path(logs_dir)
    instances_dir = logs_path / "instances"
    result: dict[str, Any] = {
        "logs_dir": str(logs_path),
        "instances_dir": str(instances_dir),
        "retention_days": days,
        "dry_run": bool(dry_run),
        "retention_disabled": days == 0,
        "directory_missing": False,
        "matched_files": 0,
        "matched_bytes": 0,
        "removed_files": 0,
        "removed_bytes": 0,
        "files": [],
    }
    if days == 0:
        # 0 = 永久保留。返回而不是 early-raise：设置页要能显示"已关闭保留策略"。
        return result

    try:
        root = instances_dir.resolve()
    except OSError:
        result["directory_missing"] = True
        return result
    if not root.is_dir():
        result["directory_missing"] = True
        return result

    cutoff = (now if now is not None else time.time()) - days * 86_400.0
    try:
        entries = sorted(instances_dir.iterdir())
    except OSError:
        result["directory_missing"] = True
        return result

    for entry in entries:
        if not _is_instance_log_name(entry.name):
            continue
        try:
            resolved = entry.resolve()
        except OSError:
            continue
        # 符号链接 / 目录逃逸：解析后必须仍在这个目录里。
        if not resolved.is_relative_to(root):
            continue
        try:
            if not resolved.is_file():
                continue
            stat = resolved.stat()
        except OSError:
            continue
        # 新于阈值的文件绝不删除（``<`` 而不是 ``<=``）。
        if stat.st_mtime >= cutoff:
            continue
        result["matched_files"] += 1
        result["matched_bytes"] += stat.st_size
        result["files"].append(entry.name)
        if dry_run:
            continue
        try:
            resolved.unlink()
        except OSError:
            continue
        result["removed_files"] += 1
        result["removed_bytes"] += stat.st_size
    return result
