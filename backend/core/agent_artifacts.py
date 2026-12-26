"""Agent artifact cache: bounded, partial-retention storage for full tool output.

The agent workbench keeps model-visible tool output small (``run_command`` caps
stdout/stderr at 64,000 bytes each).  Full command output and truncated text-tool
results may be kept in a separate on-disk artifact cache so a user can inspect
them explicitly.  The model never receives this store's contents implicitly.

Decisions (user, 2026-12-16)
---------------------------
* **Location** — ``<DATA_DIR>/agent-cache`` (see :func:`cache_root`).  The value
  of ``config.DATA_DIR`` is read at call time, so source runs and the packaged
  backend both use the user-data location and never write into the repository.
* **Layout** — ``art_<32 lowercase hex>.bin`` (raw bytes) and the matching
  ``art_<32 lowercase hex>.json`` sidecar live directly inside the cache root.
  Ids are opaque and validated by :data:`ARTIFACT_ID_PATTERN`; before a read or
  delete both paths are resolved and anything that escapes the root (including
  symlinks) is refused.
* **Quota** — :data:`QUOTA_BYTES` = 3 GiB counts every actual regular-file byte
  under the cache root (including sidecars and in-progress spool files).  At or
  above the quota new artifacts are refused (``create_writer`` returns ``None``);
  nothing is evicted to make room.  Existing artifacts stay readable.
* **Per-file cap** — :data:`MAX_ARTIFACT_BYTES` = 64 MiB of retained content.
* **Partial retention** — when the per-file cap or the remaining quota is too
  small, the writer keeps the largest prefix that fits together with its sidecar
  and marks ``truncated: true``.  ``sha256`` / ``bytes`` / ``lines`` describe
  the retained prefix, never the full stream.  If not even a non-empty prefix
  plus metadata fits, no artifact is created.  A caller that knows the upstream
  output ended early (timeout/cancel) may pass ``finish(truncated=True)``.
* **Warning** — at or above :data:`WARN_BYTES` = 2.5 GiB (2684354560 bytes)
  ``cache_status()["warning"]`` is ``True``.  A warning never deletes anything.
* **Manual deletion only** — artifacts are removed only by explicit
  :func:`delete_artifact` / :func:`clear_artifacts` calls (and the HTTP DELETE
  routes).  Deleting a conversation never touches artifacts, and conversation
  history is never pruned automatically by this module.
* **Failure containment** — I/O failures in ``ArtifactWriter.write`` /
  ``finish`` / :func:`write_text_artifact` never reach the tool loop: the writer
  disables itself and logs, ``finish`` removes its temporary files and returns
  ``None``.

Calling convention for command output
-------------------------------------
``run_command(..., artifact=writer)`` feeds every raw stdout/stderr chunk
(before the in-memory 64,000-byte cap) to ``writer.write(channel, chunk)``.  The
caller owns finalisation: call ``writer.finish()`` once after the command
returns.  ``finish`` is idempotent and returns the same metadata on later calls.
``writer.discard()`` removes spool files without creating an artifact.

Content shape: if only one channel received data, the stored content is that
channel's raw bytes.  If stdout and stderr both received data, content is
``===== stdout =====\\n<stdout>`` followed by ``===== stderr =====\\n<stderr>``
in that order (a newline is inserted before a header when the previous channel
does not already end with one).  Extra channels, if ever used, follow in
first-seen order.  Partial retention keeps a byte prefix of that composed text.

The on-disk spool is bounded by ``min(remaining quota, 2 * MAX_ARTIFACT_BYTES)``
while a call is in progress; final commits happen under a process-wide lock so
the accounted size never exceeds ``QUOTA_BYTES``.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import stat
import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import config

LOGGER = logging.getLogger(__name__)

#: Whole-cache disk quota (actual bytes of every regular file under the root).
QUOTA_BYTES = 3 * 1024 ** 3
#: Proactive user warning threshold: 2.5 GiB.  Never triggers automatic deletion.
WARN_BYTES = 2684354560
#: Maximum retained content bytes for one artifact (64 MiB).
MAX_ARTIFACT_BYTES = 64 * 1024 * 1024

#: Opaque artifact ids: ``art_`` + 32 lowercase hex characters.
ARTIFACT_ID_PATTERN = re.compile(r"art_[0-9a-f]{32}")
#: Channel names accepted by the writer.  Kept narrow because they become headers.
_CHANNEL_PATTERN = re.compile(r"[a-z][a-z0-9_-]{0,31}")
#: Artifact files that cleanup may remove (nothing else in the cache root).
_ARTIFACT_FILE_PATTERN = re.compile(r"art_[0-9a-f]{32}\.(?:bin|json)")
#: Prefix of our own temporary/spool files.  Foreign files are never deleted.
_TEMP_PREFIX = ".tmp-art_"
#: Long free-form identifiers are capped so one sidecar stays small.
_FIELD_LIMIT = 512
#: Stream chunk size used when copying spooled content.
_COPY_CHUNK = 64 * 1024

#: Serialises quota checks and final commits.  Re-entrant so helpers can nest.
_LOCK = threading.RLock()


def cache_root() -> Path:
    """Return ``<DATA_DIR>/agent-cache`` without creating it.

    ``config.DATA_DIR`` is resolved on every call so tests (and a relocated data
    directory) take effect immediately; packaged runs use the same data location.
    """
    return Path(config.DATA_DIR) / "agent-cache"


def _existing_root() -> Path | None:
    """Resolved cache root when it already exists as a directory, else None."""
    try:
        root = cache_root()
        if not root.is_dir():
            return None
        return root.resolve()
    except (OSError, RuntimeError):
        return None


def _ensure_root() -> Path | None:
    """Create the cache root when needed; None if it cannot be used."""
    try:
        root = cache_root()
        root.mkdir(parents=True, exist_ok=True)
        resolved = root.resolve()
        if not resolved.is_dir():
            return None
        return resolved
    except (OSError, RuntimeError):
        LOGGER.warning("agent artifact cache root is unusable", exc_info=True)
        return None


def _used_bytes(root: Path | None) -> int:
    """Actual bytes of regular files under ``root``, recursively.

    Symlinks are skipped (``lstat``), so a link inside the cache cannot inflate
    the quota by pointing at a large file elsewhere.
    """
    if root is None:
        return 0
    total = 0
    try:
        walker = os.walk(root, followlinks=False)
        for dirpath, _dirnames, filenames in walker:
            for name in filenames:
                try:
                    info = os.lstat(os.path.join(dirpath, name))
                except OSError:
                    continue
                if stat.S_ISREG(info.st_mode):
                    total += info.st_size
    except OSError:
        return total
    return total


def _artifact_paths(root: Path, artifact_id: Any) -> tuple[Path, Path] | None:
    """Validated ``(content, metadata)`` paths inside ``root`` or None.

    The id must match :data:`ARTIFACT_ID_PATTERN`; both candidate paths are
    resolved and rejected unless their parent is the resolved cache root.
    Symlinks are refused explicitly.
    """
    if not isinstance(artifact_id, str) or ARTIFACT_ID_PATTERN.fullmatch(artifact_id) is None:
        return None
    try:
        root_resolved = root.resolve()
        resolved: list[Path] = []
        for suffix in (".bin", ".json"):
            raw = root / (artifact_id + suffix)
            if raw.is_symlink():
                return None
            candidate = raw.resolve(strict=False)
            if candidate.parent != root_resolved:
                return None
            resolved.append(candidate)
    except (OSError, RuntimeError):
        return None
    return resolved[0], resolved[1]


_REQUIRED_METADATA = (
    "id",
    "run_id",
    "conversation_id",
    "call_id",
    "tool",
    "sha256",
    "bytes",
    "lines",
    "truncated",
    "created_at",
)


def _load_metadata(
    root: Path | None, artifact_id: Any
) -> tuple[dict[str, Any], Path, Path] | None:
    """Read and structurally validate one sidecar plus its content path."""
    if root is None:
        return None
    paths = _artifact_paths(root, artifact_id)
    if paths is None:
        return None
    content_path, meta_path = paths
    try:
        if not content_path.is_file() or not meta_path.is_file():
            return None
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(meta, dict) or meta.get("id") != artifact_id:
        return None
    if any(key not in meta for key in _REQUIRED_METADATA):
        return None
    if not isinstance(meta.get("sha256"), str):
        return None
    for key in ("bytes", "lines"):
        value = meta.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return None
    if not isinstance(meta.get("truncated"), bool):
        return None
    return meta, content_path, meta_path


def _scan_metadata(root: Path | None) -> list[dict[str, Any]]:
    """All valid artifact metadata dicts under ``root`` (no file bodies)."""
    if root is None:
        return []
    try:
        entries = list(root.iterdir())
    except OSError:
        return []
    found: list[dict[str, Any]] = []
    for entry in entries:
        name = entry.name
        if not name.endswith(".json"):
            continue
        loaded = _load_metadata(root, name[:-5])
        if loaded is not None:
            found.append(loaded[0])
    return found


def cache_status() -> dict[str, Any]:
    """Current quota state.  Read-only: never creates or deletes files."""
    root = _existing_root()
    used = _used_bytes(root)
    quota = int(QUOTA_BYTES)
    warn = int(WARN_BYTES)
    artifacts = _scan_metadata(root) if root is not None else []
    return {
        "root": str(cache_root()),
        "used_bytes": used,
        "quota_bytes": quota,
        "warn_bytes": warn,
        "warning": used >= warn,
        "artifact_count": len(artifacts),
        "remaining_bytes": max(0, quota - used),
        "max_artifact_bytes": int(MAX_ARTIFACT_BYTES),
    }


def list_artifacts(conversation_id: str | None = None) -> list[dict[str, Any]]:
    """Metadata of all readable artifacts, newest first.  Never includes content."""
    root = _existing_root()
    metas = _scan_metadata(root)
    if conversation_id is not None:
        metas = [meta for meta in metas if meta.get("conversation_id") == conversation_id]
    metas.sort(
        key=lambda meta: (str(meta.get("created_at") or ""), str(meta.get("id") or "")),
        reverse=True,
    )
    return [dict(meta) for meta in metas]


def read_artifact(artifact_id: Any) -> dict[str, Any] | None:
    """Return ``{"metadata": <dict>, "content": <bytes>}`` or ``None``.

    Unknown, malformed or out-of-root ids return ``None``.  The stored bytes are
    verified against the sidecar's ``bytes`` and ``sha256``; a mismatch is
    treated as missing (and logged) instead of returning corrupt content with
    stale integrity headers.
    """
    root = _existing_root()
    loaded = _load_metadata(root, artifact_id)
    if loaded is None:
        return None
    meta, content_path, _meta_path = loaded
    try:
        content = content_path.read_bytes()
    except OSError:
        return None
    if len(content) != meta["bytes"]:
        LOGGER.warning("agent artifact %s failed byte-count verification", artifact_id)
        return None
    if hashlib.sha256(content).hexdigest() != meta["sha256"]:
        LOGGER.warning("agent artifact %s failed sha256 verification", artifact_id)
        return None
    return {"metadata": dict(meta), "content": content}


def delete_artifact(artifact_id: Any) -> bool:
    """Explicitly delete one artifact.  Unknown or unsafe ids return ``False``."""
    with _LOCK:
        root = _existing_root()
        if root is None:
            return False
        paths = _artifact_paths(root, artifact_id)
        if paths is None:
            return False
        removed = False
        for path in paths:
            try:
                if path.is_file() and not path.is_symlink():
                    path.unlink()
                    removed = True
            except OSError:
                LOGGER.warning("could not delete artifact file %s", path.name, exc_info=True)
        return removed


def clear_artifacts(conversation_id: str | None = None) -> dict[str, int]:
    """Explicitly delete artifacts (all, or only one conversation's).

    Returns ``{"deleted": <artifact ids>, "freed_bytes": <bytes actually freed>}``.
    Foreign files in the cache root are left untouched.  A full clear also
    removes stale ``.tmp-art_*`` spool files left by crashed writers; those are
    counted in ``freed_bytes`` but not in ``deleted`` (they were never artifacts).
    """
    with _LOCK:
        root = _existing_root()
        if root is None:
            return {"deleted": 0, "freed_bytes": 0}
        try:
            entries = list(root.iterdir())
        except OSError:
            return {"deleted": 0, "freed_bytes": 0}

        matching_ids: set[str] | None = None
        if conversation_id is not None:
            matching_ids = set()
            for entry in entries:
                name = entry.name
                if not name.endswith(".json") or _ARTIFACT_FILE_PATTERN.fullmatch(name) is None:
                    continue
                loaded = _load_metadata(root, entry.stem)
                if loaded is not None and loaded[0].get("conversation_id") == conversation_id:
                    matching_ids.add(entry.stem)

        deleted_ids: set[str] = set()
        freed = 0
        for entry in entries:
            try:
                if entry.is_symlink() or not entry.is_file():
                    continue
            except OSError:
                continue
            name = entry.name
            if _ARTIFACT_FILE_PATTERN.fullmatch(name):
                artifact_id = entry.stem
                if matching_ids is not None and artifact_id not in matching_ids:
                    continue
                try:
                    size = entry.stat().st_size
                    entry.unlink()
                except OSError:
                    continue
                freed += size
                deleted_ids.add(artifact_id)
            elif conversation_id is None and name.startswith(_TEMP_PREFIX):
                try:
                    size = entry.stat().st_size
                    entry.unlink()
                except OSError:
                    continue
                freed += size
        return {"deleted": len(deleted_ids), "freed_bytes": freed}


def _field(value: Any) -> str:
    """Bounded string form of one metadata field."""
    text = "" if value is None else str(value)
    return text[:_FIELD_LIMIT]


def _encode_metadata(meta: dict[str, Any]) -> bytes:
    return json.dumps(
        meta, ensure_ascii=True, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


class ArtifactWriter:
    """Streaming writer for one artifact.

    Obtain instances from :func:`create_writer`; do not construct directly.
    ``write`` is thread-safe (stdout and stderr readers call it concurrently) and
    never raises.  ``finish`` may be called more than once: only the first call
    finalises, later calls return the same metadata (or ``None``).
    """

    def __init__(
        self,
        *,
        root: Path,
        artifact_id: str,
        run_id: Any,
        conversation_id: Any,
        call_id: Any,
        tool: Any,
        spool_budget: int,
    ) -> None:
        self.id = artifact_id
        self._root = root
        self._run_id = _field(run_id)
        self._conversation_id = _field(conversation_id)
        self._call_id = _field(call_id)
        self._tool = _field(tool)
        self._created_at = (
            datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
        )
        self._spool_budget = max(0, int(spool_budget))
        self._lock = threading.RLock()
        self._handles: dict[str, Any] = {}
        self._spool_channels: set[str] = set()
        self._sizes: dict[str, int] = {}
        self._channel_order: list[str] = []
        self._last_byte: dict[str, int] = {}
        self._spooled_total = 0
        self._overflowed = False
        self._disabled = False
        self._finished = False
        self._metadata: dict[str, Any] | None = None

    def _spool_path(self, channel: str) -> Path:
        return self._root / f".tmp-{self.id}.{channel}.part"

    def _close_handles(self) -> None:
        for channel, handle in list(self._handles.items()):
            try:
                handle.close()
            except (OSError, ValueError):
                LOGGER.warning(
                    "artifact spool close failed on channel %s", channel, exc_info=True
                )
                self._disabled = True
        self._handles.clear()

    def _cleanup_spools(self) -> None:
        for channel in list(self._spool_channels):
            path = self._spool_path(channel)
            try:
                if path.is_file() and not path.is_symlink():
                    path.unlink()
            except OSError:
                LOGGER.warning("could not remove artifact spool %s", path.name, exc_info=True)

    def write(self, channel: str, data: bytes) -> None:
        """Append raw bytes for ``channel``; never raises to the caller."""
        try:
            if not isinstance(channel, str) or _CHANNEL_PATTERN.fullmatch(channel) is None:
                LOGGER.warning("artifact writer ignored invalid channel %r", channel)
                return
            if not isinstance(data, (bytes, bytearray, memoryview)):
                LOGGER.warning(
                    "artifact writer ignored non-bytes payload on channel %s", channel
                )
                return
            if not data:
                return
            with self._lock:
                if self._finished or self._disabled:
                    return
                channel_room = int(MAX_ARTIFACT_BYTES) - self._sizes.get(channel, 0)
                total_room = self._spool_budget - self._spooled_total
                room = min(channel_room, total_room)
                if room <= 0:
                    self._overflowed = True
                    return
                chunk = bytes(data[:room])
                if not chunk:
                    self._overflowed = True
                    return
                if len(chunk) < len(data):
                    self._overflowed = True
                self._spool_channels.add(channel)
                try:
                    handle = self._handles.get(channel)
                    if handle is None:
                        handle = self._spool_path(channel).open("wb")
                        self._handles[channel] = handle
                    written = handle.write(chunk)
                    if isinstance(written, int) and written != len(chunk):
                        raise OSError("short write to artifact spool")
                except (OSError, ValueError):
                    LOGGER.warning(
                        "artifact writer disabled after I/O failure on channel %s",
                        channel,
                        exc_info=True,
                    )
                    self._disabled = True
                    self._close_handles()
                    return
                if channel not in self._channel_order:
                    self._channel_order.append(channel)
                self._sizes[channel] = self._sizes.get(channel, 0) + len(chunk)
                self._spooled_total += len(chunk)
                self._last_byte[channel] = chunk[-1]
        except Exception:
            LOGGER.exception("artifact writer failed unexpectedly; disabling")
            self._disabled = True

    def discard(self) -> None:
        """Drop this writer's temp files without creating an artifact."""
        try:
            with self._lock:
                if self._finished:
                    return
                self._finished = True
                self._close_handles()
                self._cleanup_spools()
        except Exception:
            LOGGER.exception("artifact discard failed")

    def _composition_plan(self) -> tuple[list[tuple[str, Any]], int]:
        positive = [name for name in self._channel_order if self._sizes.get(name, 0) > 0]
        ordered = [name for name in ("stdout", "stderr") if name in positive]
        ordered.extend(name for name in positive if name not in ("stdout", "stderr"))
        if not ordered:
            return [], 0
        if len(ordered) == 1:
            size = self._sizes[ordered[0]]
            return [("raw", ordered[0])], size
        plan: list[tuple[str, Any]] = []
        total = 0
        for index, channel in enumerate(ordered):
            header = f"===== {channel} =====\n".encode("ascii")
            plan.append(("const", header))
            total += len(header)
            plan.append(("raw", channel))
            total += self._sizes[channel]
            if index < len(ordered) - 1 and self._last_byte.get(channel) != 10:
                plan.append(("const", b"\n"))
                total += 1
        return plan, total

    def _iter_plan(
        self, plan: list[tuple[str, Any]], limit: int | None = None
    ) -> Iterator[bytes]:
        remaining = limit
        for kind, value in plan:
            if remaining is not None and remaining <= 0:
                return
            if kind == "const":
                chunk = value if remaining is None else value[:remaining]
                if chunk:
                    yield chunk
                    if remaining is not None:
                        remaining -= len(chunk)
                continue
            path = self._spool_path(value)
            with path.open("rb") as handle:
                while remaining is None or remaining > 0:
                    want = _COPY_CHUNK if remaining is None else min(_COPY_CHUNK, remaining)
                    chunk = handle.read(want)
                    if not chunk:
                        break
                    yield chunk
                    if remaining is not None:
                        remaining -= len(chunk)

    def _fingerprint(self, plan: list[tuple[str, Any]], length: int) -> tuple[str, int, int]:
        digest = hashlib.sha256()
        lines = 0
        last = b""
        count = 0
        for chunk in self._iter_plan(plan, length):
            digest.update(chunk)
            count += len(chunk)
            lines += chunk.count(b"\n")
            last = chunk[-1:]
        if count > 0 and last != b"\n":
            lines += 1
        return digest.hexdigest(), count, lines

    def _commit(self, *, truncated: bool) -> dict[str, Any] | None:
        plan, total_len = self._composition_plan()
        if total_len <= 0 or not plan:
            return None
        root = self._root
        if not root.is_dir():
            return None
        cap = int(MAX_ARTIFACT_BYTES)
        if cap <= 0:
            return None

        spool_bytes = 0
        for channel in self._spool_channels:
            try:
                info = os.lstat(self._spool_path(channel))
            except OSError:
                if self._sizes.get(channel, 0) > 0:
                    return None
                continue
            if stat.S_ISREG(info.st_mode):
                spool_bytes += info.st_size
        used = _used_bytes(root)
        other_bytes = max(0, used - spool_bytes)
        budget = int(QUOTA_BYTES) - other_bytes
        if budget <= 0:
            return None

        candidate = min(total_len, cap)
        meta: dict[str, Any] | None = None
        encoded = b""
        fits = False
        attempts = 0
        while candidate > 0 and attempts < 64:
            attempts += 1
            sha, count, lines = self._fingerprint(plan, candidate)
            if count != candidate:
                return None
            meta_candidate = {
                "id": self.id,
                "run_id": self._run_id,
                "conversation_id": self._conversation_id,
                "call_id": self._call_id,
                "tool": self._tool,
                "sha256": sha,
                "bytes": count,
                "lines": lines,
                "truncated": bool(truncated or self._overflowed or candidate < total_len),
                "created_at": self._created_at,
            }
            encoded_candidate = _encode_metadata(meta_candidate)
            overflow = candidate + len(encoded_candidate) - budget
            if overflow <= 0:
                meta = meta_candidate
                encoded = encoded_candidate
                fits = True
                break
            candidate -= overflow
        if not fits or meta is None or candidate <= 0:
            return None

        content_tmp = root / f".tmp-{self.id}.final.bin"
        meta_tmp = root / f".tmp-{self.id}.final.json"
        content_dest = root / f"{self.id}.bin"
        meta_dest = root / f"{self.id}.json"
        try:
            with content_tmp.open("wb") as handle:
                copied = 0
                for chunk in self._iter_plan(plan, candidate):
                    handle.write(chunk)
                    copied += len(chunk)
            if copied != candidate:
                raise OSError("artifact content length changed while committing")
            meta_tmp.write_bytes(encoded)
            os.replace(content_tmp, content_dest)
            try:
                os.replace(meta_tmp, meta_dest)
            except OSError:
                try:
                    content_dest.unlink()
                except OSError:
                    pass
                raise
        except OSError:
            LOGGER.warning("could not commit agent artifact %s", self.id, exc_info=True)
            for leftover in (content_tmp, meta_tmp, content_dest, meta_dest):
                try:
                    if leftover.is_file() and not leftover.is_symlink():
                        leftover.unlink()
                except OSError:
                    pass
            return None
        return meta

    def finish(self, truncated: bool = False) -> dict[str, Any] | None:
        """Atomically commit the artifact and return its metadata (or None).

        Idempotent: subsequent calls return the same metadata (or None) without
        writing another artifact.  Never raises.  An empty writer produces no
        artifact and returns None.
        """
        try:
            with self._lock:
                if self._finished:
                    return dict(self._metadata) if self._metadata is not None else None
                self._finished = True
                self._close_handles()
                if self._disabled or self._spooled_total <= 0:
                    self._cleanup_spools()
                    return None
                with _LOCK:
                    meta = self._commit(truncated=bool(truncated))
                self._cleanup_spools()
                self._metadata = meta
                return dict(meta) if meta is not None else None
        except Exception:
            LOGGER.exception("artifact finish failed")
            try:
                self._cleanup_spools()
            except Exception:
                pass
            return None


def create_writer(
    *, run_id: str, conversation_id: str, call_id: str, tool: str
) -> ArtifactWriter | None:
    """Create a streaming writer, or ``None`` when the cache cannot accept data.

    Returns ``None`` (never raises) when the root cannot be created, the quota
    is already reached, or the per-file cap is zero.  Refusal does not evict or
    modify existing artifacts.
    """
    try:
        with _LOCK:
            root = _ensure_root()
            if root is None:
                return None
            used = _used_bytes(root)
            quota = int(QUOTA_BYTES)
            if used >= quota:
                LOGGER.info(
                    "agent artifact cache quota reached (%s >= %s); refusing new artifact",
                    used,
                    quota,
                )
                return None
            max_file = int(MAX_ARTIFACT_BYTES)
            remaining = quota - used
            if max_file <= 0 or remaining <= 0:
                return None
            # Even the smallest possible artifact needs one content byte plus its
            # sidecar.  Refuse up-front when the quota cannot hold that much, so
            # the caller gets None instead of a writer that can never commit.
            probe_meta = {
                "id": f"art_{'0' * 32}",
                "run_id": _field(run_id),
                "conversation_id": _field(conversation_id),
                "call_id": _field(call_id),
                "tool": _field(tool),
                "sha256": "0" * 64,
                "bytes": 1,
                "lines": 1,
                "truncated": True,
                "created_at": "0000-00-00T00:00:00Z",
            }
            if remaining < 1 + len(_encode_metadata(probe_meta)):
                LOGGER.info(
                    "agent artifact cache has no room for a new artifact (%s bytes left)",
                    remaining,
                )
                return None
            spool_budget = min(remaining, 2 * max_file)
            return ArtifactWriter(
                root=root,
                artifact_id=f"art_{uuid.uuid4().hex}",
                run_id=run_id,
                conversation_id=conversation_id,
                call_id=call_id,
                tool=tool,
                spool_budget=spool_budget,
            )
    except Exception:
        LOGGER.exception("could not create agent artifact writer")
        return None


def write_text_artifact(
    *,
    run_id: str,
    conversation_id: str,
    call_id: str,
    tool: str,
    text: str,
) -> dict[str, Any] | None:
    """Store a text-tool result as an artifact under the same quota/caps.

    Never raises to the caller; returns metadata or ``None`` (quota refusal,
    empty text, I/O failure).  Text is UTF-8 encoded; partial retention keeps a
    prefix and sets ``truncated: true``.
    """
    writer: ArtifactWriter | None = None
    try:
        if not isinstance(text, str):
            LOGGER.warning(
                "write_text_artifact expects str, got %s", type(text).__name__
            )
            return None
        writer = create_writer(
            run_id=run_id,
            conversation_id=conversation_id,
            call_id=call_id,
            tool=tool,
        )
        if writer is None:
            return None
        data = text.encode("utf-8", "replace")
        step = _COPY_CHUNK
        for start in range(0, len(data), step):
            writer.write("text", data[start : start + step])
        return writer.finish()
    except Exception:
        LOGGER.exception("write_text_artifact failed")
        if writer is not None:
            try:
                writer.discard()
            except Exception:
                pass
        return None
