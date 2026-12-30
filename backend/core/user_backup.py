"""Local user-data backup and delayed restore.

The PowerShell tools remain the command-line path; this module is the same
idea for the in-app UI and for frozen builds (tools/ is not shipped):

* backups live under ``DATA_DIR/backups/<name>``;
* SQLite databases are snapshotted with sqlite3's backup API so the copy is
  consistent without relying on WAL sidecars;
* ``SHA256SUMS.txt`` uses the same ``<sha256> *<relative path>`` format;
* restore is verified first, staged in ``restore-pending.json`` and applied on
  the next backend start, before history/chat databases are opened. That
  avoids replacing SQLite files under a live process.

All input paths are untrusted: backup names are a restricted character set and
manifest entries must stay inside the backup directory.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import config

from core.atomic_json import atomic_write_json

LOGGER = logging.getLogger(__name__)

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
HASH_RE = re.compile(r"^([0-9a-fA-F]{64}) \*(.+)$")
MANIFEST = "SHA256SUMS.txt"
PENDING = "restore-pending.json"
MAX_FILES = 5000
MAX_BYTES = 2 * 1024 * 1024 * 1024
DATABASES = ("history.db", "chats.db", "knowledge.db")
BACKUP_TOP_FILES = (
    "config.json",
    "chat-presets.json",
    "mcp_servers.json",
    "tools-state.json",
    "runtime-preferences.json",
)
BACKUP_DIRS = ("model-defaults", "tools")
RESTORE_TOP_FILES = set(BACKUP_TOP_FILES) | {
    path for db in DATABASES for path in (db, db + "-wal", db + "-shm")
}
RESTORE_PREFIXES = tuple(name + "/" for name in BACKUP_DIRS)
RESTORE_RESULT = "restore-result.json"

_LOCK = threading.RLock()


def _data_dir(data_dir: Path | str | None = None) -> Path:
    return Path(data_dir) if data_dir is not None else Path(config.DATA_DIR)


def _backups_dir(data_dir: Path | str | None = None) -> Path:
    return _data_dir(data_dir) / "backups"


def _marker_path(data_dir: Path | str | None = None) -> Path:
    return _data_dir(data_dir) / PENDING


def _safe_name(name: str) -> str:
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise ValueError("invalid backup name")
    return name


def _safe_child(root: Path, relative: str) -> Path:
    normalized = relative.replace("/", os.sep).replace("\\", os.sep)
    if normalized.startswith(os.sep) or ".." in Path(normalized).parts:
        raise ValueError("backup manifest path escapes the backup directory")
    full = (root / normalized).resolve()
    root_full = root.resolve()
    if root_full != full and root_full not in full.parents:
        raise ValueError("backup manifest path escapes the backup directory")
    return full


def _normalized(relative: str) -> str:
    return relative.replace("\\", "/")


def _is_restorable(relative: str) -> bool:
    normalized = _normalized(relative)
    if normalized in RESTORE_TOP_FILES:
        return True
    return any(normalized.startswith(prefix) for prefix in RESTORE_PREFIXES)


def _directory_domain(relative: str) -> str | None:
    normalized = _normalized(relative)
    for name in BACKUP_DIRS:
        if normalized.startswith(name + "/"):
            return name
    return None


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _iter_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for current, dirs, names in os.walk(root):
        current_path = Path(current)
        for name in dirs:
            child = current_path / name
            if child.is_symlink():
                raise ValueError(f"backup contains a symlink: {child.relative_to(root)}")
        for name in names:
            child = current_path / name
            if child.is_symlink():
                raise ValueError(f"backup contains a symlink: {child.relative_to(root)}")
            files.append(child)
        if len(files) > MAX_FILES:
            raise ValueError("backup has too many files")
    return files


def _copy_tree(source: Path, target: Path) -> None:
    if not source.is_dir():
        return
    for item in _iter_files(source):
        relative = item.relative_to(source)
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, destination)


def _remove_tree(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
        return
    if not path.exists():
        return

    def _on_error(function, failing: str, exc_info) -> None:
        # Read-only files would otherwise abort a rollback halfway through and
        # leave exactly the mixed state this snapshot is meant to undo.
        try:
            os.chmod(failing, stat.S_IWRITE)
        except OSError:
            pass
        function(failing)

    shutil.rmtree(path, onerror=_on_error)


def _remove_file_and_temp(path: Path) -> None:
    for candidate in (path, path.with_name(path.name + ".restore-tmp")):
        if candidate.is_symlink() or candidate.is_file():
            candidate.unlink()
        elif candidate.exists() and candidate.is_dir():
            _remove_tree(candidate)


def _tree_dirs(root: Path) -> set[str]:
    result: set[str] = set()
    for current, dirs, _names in os.walk(root):
        current_path = Path(current)
        for name in dirs:
            child = current_path / name
            if child.is_symlink():
                raise ValueError(f"rollback snapshot contains a symlink: {child}")
            result.add(_normalized(str(child.relative_to(root))))
    return result


def _snapshot_tree(source: Path, target: Path) -> None:
    # Reject symlinks before copying; the same check `_iter_files` applies to a
    # backup applies to the pre-restore snapshot.
    _iter_files(source)
    shutil.copytree(source, target, copy_function=shutil.copy2)


def _create_rollback_snapshot(
    data: Path,
    top_paths: set[str],
    dirnames: set[str],
    backups_root: Path,
) -> Path:
    """Capture the exact pre-restore bytes of every domain restore will touch.

    The user-visible ``pre-restore-*`` backup is a SQLite-snapshotted copy for
    manual recovery. This snapshot is the rollback source: raw files, WAL/SHM
    sidecars included, so a failed restore can put back the byte-identical
    state (and remove files/directories the backup added).
    """
    root = Path(tempfile.mkdtemp(prefix=".restore-rollback-", dir=str(backups_root)))
    try:
        for relative in sorted(top_paths):
            source = _safe_child(data, relative)
            if source.is_symlink():
                raise ValueError(f"user data contains a symlink: {relative}")
            if source.is_file():
                destination = root / "top" / Path(*relative.split("/"))
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
        for dirname in sorted(dirnames):
            source = data / dirname
            if source.is_symlink():
                raise ValueError(f"user data contains a symlink: {dirname}")
            if source.is_dir():
                _snapshot_tree(source, root / "dirs" / dirname)
    except Exception:
        shutil.rmtree(root, ignore_errors=True)
        raise
    return root


def _restore_snapshot_top(snapshot_root: Path, data: Path, relative: str) -> None:
    source = snapshot_root / "top" / Path(*relative.split("/"))
    target = _safe_child(data, relative)
    _remove_file_and_temp(target)
    if not source.is_file():
        return
    _restore_file(source, target)
    if _hash_file(target) != _hash_file(source):
        raise ValueError(f"rollback checksum mismatch: {relative}")


def _copy_snapshot_tree(source_root: Path, target_root: Path) -> None:
    for current, dirs, names in os.walk(source_root):
        current_path = Path(current)
        relative = current_path.relative_to(source_root)
        destination_dir = target_root / relative
        destination_dir.mkdir(parents=True, exist_ok=True)
        for name in dirs:
            (destination_dir / name).mkdir(parents=True, exist_ok=True)
        for name in names:
            _restore_file(current_path / name, destination_dir / name)


def _restore_snapshot_dir(snapshot_root: Path, data: Path, dirname: str) -> None:
    source_root = snapshot_root / "dirs" / dirname
    target_root = data / dirname
    _remove_tree(target_root)
    if not source_root.is_dir():
        return
    target_root.mkdir(parents=True, exist_ok=True)
    _copy_snapshot_tree(source_root, target_root)


def _verify_snapshot_top(snapshot_root: Path, data: Path, relative: str) -> None:
    source = snapshot_root / "top" / Path(*relative.split("/"))
    target = _safe_child(data, relative)
    temp = target.with_name(target.name + ".restore-tmp")
    if temp.exists():
        raise ValueError(f"rollback left a temporary file: {relative}")
    if source.is_file():
        if target.is_symlink() or not target.is_file():
            raise ValueError(f"rollback lost the original file: {relative}")
        if _hash_file(target) != _hash_file(source):
            raise ValueError(f"rollback checksum mismatch: {relative}")
    elif target.exists() or target.is_symlink():
        raise ValueError(f"rollback left an extra file: {relative}")


def _verify_snapshot_dir(snapshot_root: Path, data: Path, dirname: str) -> None:
    source_root = snapshot_root / "dirs" / dirname
    target_root = data / dirname
    if not source_root.is_dir():
        if target_root.exists() or target_root.is_symlink():
            raise ValueError(f"rollback left an extra directory: {dirname}")
        return
    if target_root.is_symlink() or not target_root.is_dir():
        raise ValueError(f"rollback lost the original directory: {dirname}")
    expected_files = {
        _normalized(str(item.relative_to(source_root))): _hash_file(item)
        for item in _iter_files(source_root)
    }
    actual_files = {
        _normalized(str(item.relative_to(target_root))): _hash_file(item)
        for item in _iter_files(target_root)
    }
    if set(expected_files) != set(actual_files):
        missing = sorted(set(expected_files) - set(actual_files))
        extra = sorted(set(actual_files) - set(expected_files))
        raise ValueError(
            f"rollback file set differs for {dirname}: missing={missing}, extra={extra}"
        )
    for relative, expected in expected_files.items():
        if actual_files[relative] != expected:
            raise ValueError(f"rollback checksum mismatch: {dirname}/{relative}")
    if _tree_dirs(source_root) != _tree_dirs(target_root):
        raise ValueError(f"rollback directory set differs for {dirname}")


def _rollback_to_snapshot(
    snapshot_root: Path,
    data: Path,
    top_paths: set[str],
    dirnames: set[str],
) -> list[str]:
    errors: list[str] = []
    for relative in sorted(top_paths):
        try:
            _restore_snapshot_top(snapshot_root, data, relative)
        except Exception as error:  # noqa: BLE001 - every failure is reported
            errors.append(f"{relative}: {error}")
    for dirname in sorted(dirnames):
        try:
            _restore_snapshot_dir(snapshot_root, data, dirname)
        except Exception as error:  # noqa: BLE001 - every failure is reported
            errors.append(f"{dirname}/: {error}")
    for relative in sorted(top_paths):
        try:
            _verify_snapshot_top(snapshot_root, data, relative)
        except Exception as error:  # noqa: BLE001 - verification failures are reported
            errors.append(f"verify {relative}: {error}")
    for dirname in sorted(dirnames):
        try:
            _verify_snapshot_dir(snapshot_root, data, dirname)
        except Exception as error:  # noqa: BLE001 - verification failures are reported
            errors.append(f"verify {dirname}/: {error}")
    return errors


def _snapshot_db(source: Path, target: Path) -> None:
    if not source.is_file():
        return
    try:
        with closing(sqlite3.connect(f"file:{source}?mode=ro", uri=True, timeout=10.0)) as src:
            with closing(sqlite3.connect(str(target), timeout=10.0)) as dst:
                src.backup(dst)
        return
    except sqlite3.Error as error:
        LOGGER.warning("sqlite snapshot failed for %s (%s); copying raw files", source, error)
    shutil.copy2(source, target)
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(source) + suffix)
        if sidecar.is_file():
            shutil.copy2(sidecar, Path(str(target) + suffix))


def _write_manifest(root: Path) -> tuple[int, int]:
    files = _iter_files(root)
    total = 0
    lines: list[str] = []
    for item in files:
        if item.name == MANIFEST:
            continue
        size = item.stat().st_size
        total += size
        if total > MAX_BYTES:
            raise ValueError("backup exceeds the size limit")
        lines.append(f"{_hash_file(item)} *{item.relative_to(root)}")
    (root / MANIFEST).write_text(
        "\n".join(lines) + ("\n" if lines else ""), encoding="utf-8"
    )
    return len(lines), total


def _unique_name(root: Path, base: str) -> str:
    candidate = base
    counter = 1
    while (root / candidate).exists():
        counter += 1
        candidate = f"{base}-{counter}"
    return candidate


def create_backup(
    name: str | None = None,
    include_logs: bool = False,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    with _LOCK:
        data = _data_dir(data_dir)
        root = _backups_dir(data)
        root.mkdir(parents=True, exist_ok=True)
        if name is None:
            name = _unique_name(root, time.strftime("backup-%Y%m%d-%H%M%S"))
        else:
            name = _safe_name(name)
        target = root / name
        if target.exists():
            raise ValueError("backup already exists")
        target.mkdir(parents=True)
        try:
            # Small top-level JSON documents the user authored or configured:
            # config, chat presets/defaults, MCP servers, tool-pack enable
            # state, and runtime preferences. Machine-local pointers
            # (`runtimes/`, `packages/`, `manifest-backups/`), caches, logs and
            # the retired `engines.json` are deliberately not carried between
            # machines; logs only when explicitly requested.
            for filename in BACKUP_TOP_FILES:
                source = data / filename
                if source.is_file():
                    shutil.copy2(source, target / filename)
            for filename in DATABASES:
                _snapshot_db(data / filename, target / filename)
            # Per-model launch settings (`model-defaults/`) and custom tool
            # packs (`tools/`) are user content, not machine configuration:
            # losing them on a machine move would mean retuning every model and
            # rewriting every tool pack by hand.
            for dirname in BACKUP_DIRS:
                source = data / dirname
                if source.is_dir():
                    _copy_tree(source, target / dirname)
            if include_logs:
                logs = data / "logs"
                if logs.is_dir():
                    _copy_tree(logs, target / "logs")
            files, total = _write_manifest(target)
        except Exception:
            shutil.rmtree(target, ignore_errors=True)
            raise
        return {
            "name": name,
            "path": str(target),
            "files": files,
            "bytes": total,
            "created_at": target.stat().st_mtime,
            "include_logs": bool(include_logs),
        }


def inspect_backup(name: str, data_dir: Path | str | None = None) -> dict[str, Any]:
    with _LOCK:
        name = _safe_name(name)
        root = _backups_dir(data_dir) / name
        if not root.is_dir():
            raise FileNotFoundError(name)
        manifest_path = root / MANIFEST
        if not manifest_path.is_file():
            raise ValueError("backup manifest is missing")
        entries: list[dict[str, Any]] = []
        total = 0
        # utf-8-sig：只剥开头的 BOM，其余字节仍逐行按 HASH_RE 严格校验（fail-closed
        # 不变）。清单里是"哈希 + 相对路径"，路径可以含非 ASCII（预设名是中文就
        # 会），用户用记事本看过一次再加回去，旧实现会在第 1 行报
        # "invalid line" —— 一个跟完整性毫无关系的理由拒绝一次合法恢复。
        with manifest_path.open("r", encoding="utf-8-sig") as handle:
            for line in handle:
                line = line.rstrip("\n")
                if not line:
                    continue
                match = HASH_RE.fullmatch(line)
                if not match:
                    raise ValueError("backup manifest contains an invalid line")
                expected, relative = match.group(1).lower(), match.group(2)
                path = _safe_child(root, relative)
                if not path.is_file() or path.is_symlink():
                    raise ValueError(f"backup file is missing: {relative}")
                size = path.stat().st_size
                total += size
                if total > MAX_BYTES or len(entries) >= MAX_FILES:
                    raise ValueError("backup exceeds the safety limits")
                actual = _hash_file(path)
                if actual != expected:
                    raise ValueError(f"backup checksum mismatch: {relative}")
                entries.append({"path": relative, "bytes": size, "sha256": actual})
        if not entries:
            raise ValueError("backup manifest contains no files")
        return {
            "name": name,
            "path": str(root),
            "files": len(entries),
            "bytes": total,
            "created_at": root.stat().st_mtime,
            "entries": entries,
        }


def list_backups(data_dir: Path | str | None = None) -> list[dict[str, Any]]:
    with _LOCK:
        root = _backups_dir(data_dir)
        if not root.is_dir():
            return []
        result: list[dict[str, Any]] = []
        for item in root.iterdir():
            if not item.is_dir() or not NAME_RE.fullmatch(item.name):
                continue
            if not (item / MANIFEST).is_file():
                continue
            try:
                summary = inspect_backup(item.name, data_dir)
            except (OSError, ValueError):
                summary = {"name": item.name, "valid": False, "files": 0, "bytes": 0}
            else:
                summary["valid"] = True
            summary["created_at"] = item.stat().st_mtime
            result.append(summary)
        return sorted(result, key=lambda item: item.get("created_at", 0), reverse=True)


def delete_backup(name: str, data_dir: Path | str | None = None) -> bool:
    with _LOCK:
        name = _safe_name(name)
        root = _backups_dir(data_dir) / name
        pending = pending_restore(data_dir)
        if pending and pending.get("name") == name:
            raise ValueError("cannot delete a backup that is pending restore")
        if not root.is_dir():
            return False
        shutil.rmtree(root)
        return True


def pending_restore(data_dir: Path | str | None = None) -> dict[str, Any] | None:
    with _LOCK:
        marker = _marker_path(data_dir)
        if not marker.is_file():
            return None
        try:
            value = json.loads(marker.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return None
        if not isinstance(value, dict) or not isinstance(value.get("name"), str):
            return None
        return value


def last_restore_result(data_dir: Path | str | None = None) -> dict[str, Any] | None:
    """Return the last restore outcome, tolerating a missing/corrupt file.

    ``restore-result.json`` is the diagnostic record the startup restore writes;
    reading it must never break the backups API (the same corruption-tolerance
    rule as ``pending_restore``).
    """
    with _LOCK:
        path = _data_dir(data_dir) / RESTORE_RESULT
        if not path.is_file():
            return None
        try:
            value = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            LOGGER.warning("could not read %s; ignoring it", path)
            return None
        return value if isinstance(value, dict) else None


def cancel_pending_restore(data_dir: Path | str | None = None) -> bool:
    with _LOCK:
        marker = _marker_path(data_dir)
        if not marker.is_file():
            return False
        marker.unlink()
        return True


def stage_restore(name: str, data_dir: Path | str | None = None) -> dict[str, Any]:
    with _LOCK:
        name = _safe_name(name)
        summary = inspect_backup(name, data_dir)
        marker = {
            "name": name,
            "requested_at": time.time(),
            "files": summary["files"],
        }
        atomic_write_json(_marker_path(data_dir), marker)
        return marker


def _restore_file(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".restore-tmp")
    shutil.copy2(source, temp)
    os.replace(temp, target)


def apply_pending_restore(data_dir: Path | str | None = None) -> dict[str, Any] | None:
    """Apply a staged restore before SQLite stores are opened.

    A pre-restore backup and a raw rollback snapshot are always created first.
    If anything fails after files have started to be changed, every domain the
    restore would touch (top-level files and whole `model-defaults/` / `tools/`
    directories) is restored to its complete pre-restore state from the raw
    snapshot and verified file-by-file. `rolled_back` is only true when that
    verification passes; a failed rollback keeps the snapshot for manual
    recovery and reports its path. Before 2026-11-30 the pre-restore snapshot was
    created and then never read again (audit M18).
    """
    with _LOCK:
        data = _data_dir(data_dir)
        marker_path = _marker_path(data)
        pending = pending_restore(data)
        if pending is None:
            return None
        name = pending.get("name")
        pre: dict[str, Any] | None = None
        rollback_root: Path | None = None
        affected_top: set[str] = set()
        affected_dirs: set[str] = set()
        try:
            summary = inspect_backup(name, data)
            entries = summary["entries"]
            allowed = [entry for entry in entries if _is_restorable(entry["path"])]
            if not allowed:
                raise ValueError("backup has no restorable user-data files")
            for entry in allowed:
                normalized = _normalized(entry["path"])
                if normalized in RESTORE_TOP_FILES:
                    affected_top.add(normalized)
                else:
                    domain = _directory_domain(normalized)
                    if domain is not None:
                        affected_dirs.add(domain)
            # A restored database replaces its sidecars too, and deleting stale
            # sidecars is part of the mutation; the rollback snapshot must
            # capture all three files even if the backup does not carry them.
            for db in DATABASES:
                if db in affected_top:
                    affected_top.update((db + "-wal", db + "-shm"))

            backups_root = _backups_dir(data)
            pre = create_backup(
                data_dir=data,
                name=_unique_name(
                    backups_root, f"pre-restore-{time.strftime('%Y%m%d-%H%M%S')}"
                ),
            )
            LOGGER.warning("restoring user backup %s; pre-restore=%s", name, pre["name"])
            rollback_root = _create_rollback_snapshot(
                data, affected_top, affected_dirs, backups_root
            )
            backup_root = backups_root / name

            # Drop stale SQLite sidecars before replacing the main database.
            for db in DATABASES:
                if db not in affected_top:
                    continue
                for suffix in ("-wal", "-shm"):
                    sidecar_rel = db + suffix
                    if sidecar_rel not in affected_top:
                        continue
                    if any(
                        _normalized(entry["path"]) == sidecar_rel for entry in allowed
                    ):
                        continue
                    sidecar = data / sidecar_rel
                    try:
                        if sidecar.is_symlink() or sidecar.is_file():
                            sidecar.unlink()
                    except FileNotFoundError:
                        pass
            # Replace whole directories instead of merging old files into
            # restored data: a merge would leave the previous machine's entries
            # the backup does not mention, which is the opposite of "restore
            # this backup".
            for dirname in sorted(affected_dirs):
                target = data / dirname
                _remove_tree(target)
                target.mkdir(parents=True, exist_ok=True)
            for entry in allowed:
                relative = entry["path"]
                source = _safe_child(backup_root, relative)
                target = _safe_child(data, relative)
                _restore_file(source, target)
                if _hash_file(target) != entry["sha256"]:
                    raise ValueError(f"restored file checksum mismatch: {relative}")
            marker_path.unlink(missing_ok=True)
        except Exception as error:
            LOGGER.exception("user backup restore failed")
            rolled_back = True
            rollback_error: str | None = None
            if rollback_root is not None:
                errors = _rollback_to_snapshot(
                    rollback_root, data, affected_top, affected_dirs
                )
                if errors:
                    rolled_back = False
                    summary_errors = errors[:8]
                    rollback_error = "rollback failed: " + "; ".join(summary_errors)
                    if len(errors) > len(summary_errors):
                        rollback_error += f" (+{len(errors) - len(summary_errors)} more)"
                    LOGGER.error(
                        "rollback from snapshot %s failed: %s",
                        rollback_root,
                        rollback_error,
                    )
                else:
                    LOGGER.warning(
                        "restore failed; restored the complete pre-restore state from %s",
                        rollback_root,
                    )
                    shutil.rmtree(rollback_root, ignore_errors=True)
            # When no snapshot exists, the failure happened before restore wrote
            # anything (snapshot creation precedes every mutation), so the data
            # directory is still the pre-restore state.
            failed = marker_path.with_suffix(".failed.json")
            try:
                marker_path.replace(failed)
            except OSError:
                LOGGER.exception("could not rename the failed restore marker")
            result: dict[str, Any] = {
                "status": "failed",
                "name": name,
                "error": str(error),
                "rolled_back": rolled_back,
                "backup_path": str(_backups_dir(data) / name),
            }
            if pre:
                result["pre_restore"] = pre["name"]
                result["pre_restore_path"] = pre["path"]
            if rollback_error:
                result["rollback_error"] = rollback_error
            if rollback_root is not None and not rolled_back:
                result["rollback_snapshot"] = str(rollback_root)
            if failed.exists():
                result["failed_marker"] = str(failed)
            try:
                atomic_write_json(data / RESTORE_RESULT, result)
            except OSError:
                LOGGER.exception("could not write the failed restore result")
            return result
        else:
            if rollback_root is not None:
                shutil.rmtree(rollback_root, ignore_errors=True)
            result = {
                "status": "restored",
                "name": name,
                "pre_restore": pre["name"] if pre else None,
                "pre_restore_path": pre["path"] if pre else None,
            }
            try:
                atomic_write_json(data / RESTORE_RESULT, result)
            except OSError:
                LOGGER.exception("could not write the restore result")
            return result
