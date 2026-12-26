"""On-demand model residency: the launcher's own take on llama.cpp's router.

The gateway used to answer 503 "no running instance; start a model first" when the
requested model was not already running. llama-server's router solves that by owning
`POST /models/load` and a multi-model process; the launcher deliberately does **not**
adopt that state machine (1 instance = 1 process = 1 model is threaded through the
gateway, chat history and the UI). What is adopted is the *behaviour*:

* **reuse** a running instance for the same file;
* **load on demand** when a request names a model that is on disk but not running;
* **LRU eviction** past `resident_max` (llama.cpp's `--models-max`);
* **idle unload** after `resident_idle_seconds` (llama.cpp's `--sleep-idle-seconds`;
  we free VRAM by stopping the process, since a parked context cannot be shared);
* **refuse instead of OOM**: a load that cannot fit in free VRAM is answered with a
  readable error *before* spawning, after any idle residents are evicted.

Only instances this module started (`owned=True`) are ever evicted or idled out. A
model the user started by hand is reused but never stopped behind their back.

`vram_estimate.fit_verdict` stays warn-only — that decision belongs to the parameter
editor. The refusal here is a **load-time** decision and is written separately so the
two cannot drift into "the editor blocks a config that used to be allowed".
"""
from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.process_manager import InstanceStatus

LOGGER = logging.getLogger(__name__)
_REAPER_INTERVAL = 30.0
# Waiting for a process to report ready. Large models on CPU routinely take minutes;
# knowledge services allow the same kind of wait, and a load here is no different.
START_TIMEOUT_SECONDS = 300.0
# Launcher-owned keys a stored/default parameter set may still contain. Passing any of
# them through would pin a port (or an api_key) the launcher must own — see
# `ui/src/features/params/dependencies.ts` for the frontend copy of this rule.
_LAUNCHER_OWNED = frozenset(
    {"host", "port", "api_key", "cors_origins", "path", "log_file", "extra_args"}
)


class ResidencyError(RuntimeError):
    """A model could not be brought into memory; the message is user-facing."""


@dataclass
class ResidencyHandle:
    instance_id: str
    model_path: str
    owned: bool
    name: str = ""
    last_used: float = field(default_factory=time.time)


_LOCK = threading.RLock()
# One entry per normalized model path. Kept even for reused (not owned) instances so
# `begin_use`/`end_use` and the reaper have a single key space.
_HANDLES: dict[str, ResidencyHandle] = {}
_ACTIVE: dict[str, int] = {}
# Serialises "decide what to evict, then start": two concurrent requests for two
# different models must not both pass the resident_max check.
_LOAD_LOCK = threading.Lock()
_RETIRED: set[str] = set()
_REAPER: threading.Thread | None = None
_REAPER_STOP = threading.Event()


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(str(path or "")))


def _cfg() -> dict[str, Any]:
    from config import get_config

    return get_config()


def _resident_max() -> int:
    try:
        return max(0, int(_cfg().get("resident_max", 2) or 0))
    except (TypeError, ValueError):
        return 2


def _idle_seconds() -> float:
    try:
        return max(0.0, float(_cfg().get("resident_idle_seconds", 900) or 0))
    except (TypeError, ValueError):
        return 900.0


def _headroom_gib() -> float:
    try:
        return max(0.0, float(_cfg().get("resident_vram_headroom_gib", 1.0) or 0.0))
    except (TypeError, ValueError):
        return 1.0


def _key_for_instance(instance_id: str) -> str | None:
    for key, handle in _HANDLES.items():
        if handle.instance_id == instance_id:
            return key
    return None


# ---------------------------------------------------------------------------
# model lookup
# ---------------------------------------------------------------------------


def resolve_model_path(hint: str) -> str:
    """Turn a client's `model` field into one GGUF path on disk.

    Clients that already talked to us hand back the full path from `/v1/models`;
    clients configured by hand usually give a bare filename. Both are accepted, and a
    bare filename is resolved against `default_model_dir` only when exactly one file
    matches — guessing between two picks the wrong weights.
    """
    text = str(hint or "").strip().strip('"')
    if not text:
        raise ResidencyError("model is required to load it on demand")
    candidate = Path(text).expanduser()
    if candidate.is_absolute():
        if candidate.is_file():
            return str(candidate)
        raise ResidencyError(f"model file was not found: {text}")

    directory = str(_cfg().get("default_model_dir") or "").strip()
    if not directory:
        raise ResidencyError(
            f"{text} is not running and no model directory is configured; "
            "set one in Settings or pass an absolute model path"
        )
    from core.model_scanner import scan_models

    low = text.lower()
    matches = [
        entry["path"]
        for entry in scan_models(directory)
        if str(entry.get("filename", "")).lower() == low
        or str(entry.get("path", "")).lower().endswith(low)
    ]
    if not matches:
        raise ResidencyError(
            f"model was not found under the configured model directory: {text}"
        )
    if len(matches) > 1:
        raise ResidencyError(
            f"model name is ambiguous under the configured model directory: {text}"
        )
    return matches[0]


def _launch_params(model_path: str) -> dict[str, Any]:
    """Defaults for this model, with launcher-owned keys stripped.

    The same resolution the parameter editor uses (global < manifest < per-model
    memory), because a model loaded on demand should behave exactly like one the user
    launched from the editor with "remember settings" on.
    """
    from core.config_resolver import resolve_model_defaults

    params = dict(resolve_model_defaults(model_path).get("params") or {})
    for key in _LAUNCHER_OWNED:
        params.pop(key, None)
    params["model"] = model_path
    return params


# ---------------------------------------------------------------------------
# VRAM budget (deliberately separate from fit_verdict, which only warns)
# ---------------------------------------------------------------------------


def _free_vram_gib() -> float | None:
    """Free VRAM across all GPUs, or None when no GPU data is available."""
    try:
        from core.gpu_monitor import get_monitor

        devices = get_monitor().snapshot_cached(max_age=10.0).gpus
    except Exception:  # noqa: BLE001 - a metric read must not block loading
        return None
    totals = [d.get("memory_total_mb") for d in devices if d.get("memory_total_mb")]
    if not totals:
        return None
    used = [d.get("memory_used_mb") for d in devices if d.get("memory_used_mb") is not None]
    return sum(totals) / 1024.0 - (sum(used) / 1024.0 if used else 0.0)


def _estimate_gib(params: dict[str, Any]) -> float | None:
    """Estimated VRAM for these params, or None when it cannot be estimated."""
    from core.vram_estimate import estimate_for_model

    try:
        n_gpu_layers = params.get("n_gpu_layers", "99")
        # `0`/`-1` mean "no GPU offload" / "let the build decide". Only a positive
        # count is a firm statement that weights go to VRAM.
        if str(n_gpu_layers) not in {"-1", ""} and int(n_gpu_layers) == 0:
            return None
    except (TypeError, ValueError):
        pass
    try:
        estimate = estimate_for_model(
            params["model"],
            ctx_size=int(params.get("ctx_size") or 8192),
            n_gpu_layers=params.get("n_gpu_layers", "99"),
            cache_type_k=params.get("cache_type_k", "f16"),
            cache_type_v=params.get("cache_type_v", "f16"),
            parallel=int(params.get("parallel") or 1),
            mmproj_path=params.get("mmproj") or None,
        )
    except Exception:  # noqa: BLE001 - estimation is advisory, never a precondition
        return None
    if not estimate.get("probed"):
        return None
    try:
        return float(estimate.get("gpu_gib") or 0.0)
    except (TypeError, ValueError):
        return None


def _vram_refusal(params: dict[str, Any]) -> str | None:
    """Why this model cannot fit right now, or None when it may be loaded.

    Evicts idle residents first (inside `_LOAD_LOCK`), then re-measures. A busy
    resident is never stopped to make room — the request that would lose its model
    mid-stream is worse than a clear "not enough memory".
    """
    estimate = _estimate_gib(params)
    if estimate is None:
        return None
    headroom = _headroom_gib()
    needed = estimate + headroom
    for _attempt in range(4):
        free = _free_vram_gib()
        if free is None or needed <= free:
            return None
        if not _evict_one_idle():
            return (
                f"not enough GPU memory to load this model: about {estimate:.1f} GiB "
                f"(+{headroom:.1f} GiB headroom) is needed but only {free:.1f} GiB is free, "
                "and no idle resident model can be unloaded. Lower the context size or "
                "GPU layers, or stop another model first"
            )
        # Give the driver a moment to reclaim the stopped process' allocation.
        time.sleep(1.5)
    return (
        "not enough GPU memory to load this model even after unloading idle residents; "
        "lower the context size or GPU layers"
    )


# ---------------------------------------------------------------------------
# lifecycle
# ---------------------------------------------------------------------------


def _alive(instance_id: str) -> bool:
    from core import process_manager

    inst = process_manager.get_process_manager().get_instance(instance_id)
    return inst is not None and inst.status in {InstanceStatus.STARTING, InstanceStatus.RUNNING}


def _runtime_for_load() -> tuple[str | None, str | None, str | None]:
    """Which llama-server hosts this model — one resolution point for the whole app.

    Resolution order: explicit/default runtime profile first, then the configured
    path, because a saved-but-never-probed profile is the normal state right after
    the user picks a build.
    """
    configured_runtime: tuple[str | None, str | None, str | None] = (None, None, None)
    try:
        import main

        configured_runtime = main._runtime_for_launch(None, fallback=True)
    except Exception:  # noqa: BLE001 - resolution failure falls back to config
        configured_runtime = (None, None, None)
    if str(configured_runtime[2] or "").strip():
        return configured_runtime
    configured = str(_cfg().get("llama_server_path") or "").strip()
    if configured:
        return None, None, configured
    return configured_runtime


def _wait_for_ready(inst: Any, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if inst.status == InstanceStatus.RUNNING:
            return
        if inst.status in {InstanceStatus.FAILED, InstanceStatus.STOPPED}:
            detail = getattr(inst, "error_message", "") or "the model process exited"
            raise ResidencyError(f"the model failed to load: {detail}")
        time.sleep(0.25)
    raise ResidencyError(
        f"the model did not become ready within {int(timeout)} seconds"
    )


def _start(model_path: str, params: dict[str, Any]) -> ResidencyHandle:
    from core import process_manager

    manager = process_manager.get_process_manager()
    runtime_id, runtime_label, server_path = _runtime_for_load()
    try:
        inst = manager.start_instance(
            params,
            name=None,
            server_path=server_path,
            runtime_id=runtime_id,
            runtime_label=runtime_label,
        )
    except (ValueError, FileNotFoundError, OSError, RuntimeError) as error:
        raise ResidencyError(f"the model could not be started: {error}") from error
    try:
        _wait_for_ready(inst, START_TIMEOUT_SECONDS)
    except Exception:
        try:
            manager.stop_instance(inst.id, force=True)
        except Exception:  # noqa: BLE001 - the load error is the useful one
            LOGGER.debug("failed to stop an unready resident model", exc_info=True)
        raise
    LOGGER.info(
        "loaded %s on demand (instance %s, port %s)",
        model_path,
        inst.id,
        getattr(inst, "port", "?"),
    )
    return ResidencyHandle(
        instance_id=inst.id,
        model_path=model_path,
        owned=True,
        name=str(getattr(inst, "name", "") or ""),
    )


def _running_for_path(model_path: str) -> Any | None:
    """A running chat instance already serving this exact file, if any."""
    from core import process_manager

    target = _norm(model_path)
    for inst in process_manager.get_process_manager().list_instances():
        if inst.status != InstanceStatus.RUNNING:
            continue
        if not getattr(inst, "is_serving_model", True):
            continue
        if _norm(str(getattr(inst, "model_path", "") or "")) == target:
            return inst
    return None


def _owned_handles() -> list[tuple[str, ResidencyHandle]]:
    return [(key, handle) for key, handle in _HANDLES.items() if handle.owned]


def _evict_one_idle() -> bool:
    """Stop the least recently used idle owned resident. False when eviction failed."""
    with _LOCK:
        candidates = [
            (key, handle)
            for key, handle in _owned_handles()
            if not _ACTIVE.get(key)
        ]
    if not candidates:
        return False
    key, handle = min(candidates, key=lambda item: item[1].last_used)
    return _release(handle)


def _enforce_resident_max() -> None:
    """Keep room for one more model by dropping idle residents past the cap."""
    limit = _resident_max()
    if limit <= 0:
        return
    with _LOCK:
        resident = len(_owned_handles())
    while resident >= limit:
        if not _evict_one_idle():
            raise ResidencyError(
                f"{resident} models are already loaded and in use "
                f"(resident_max is {limit}); wait for a request to finish or raise the limit"
            )
        resident -= 1


def _process_still_alive(inst: Any) -> bool:
    if inst is None:
        return False
    proc = getattr(inst, "process", None)
    if proc is not None and proc.poll() is None:
        return True
    return getattr(inst, "status", None) in (
        InstanceStatus.STARTING,
        InstanceStatus.RUNNING,
        InstanceStatus.STOPPING,
    )


def _release(handle: ResidencyHandle) -> bool:
    """Stop an owned resident and return True only when it is actually gone.

    The `owned` guard is the most important line in this module: everything else
    (LRU, idle unload) can only ever stop a process this module started. A model the
    user launched by hand must keep running even when it is idle, evicted from our
    bookkeeping, or the least recently used one.

    Bookkeeping (`_HANDLES`) is dropped **only after** the process is confirmed to
    have exited (audit BP-05). If stop fails, raises, or leaves a live process
    behind (e.g. status `FAILED` with `poll() is None`), the handle stays in the
    ledger so VRAM is never forgotten and the next load does not stack on top of
    it.
    """
    if handle is None or not handle.owned:
        return False
    key = _norm(handle.model_path)
    from core import process_manager

    manager = process_manager.get_process_manager()
    with _LOCK:
        if _ACTIVE.get(key):
            return False
        if _HANDLES.get(key) is not handle:
            # Already released by a concurrent call, or replaced by a newer handle.
            return _HANDLES.get(key) is None
        _RETIRED.add(handle.instance_id)
    inst = manager.get_instance(handle.instance_id)
    released = False
    try:
        if inst is None:
            released = True
        else:
            stopped = manager.stop_instance(inst.id, force=True)
            check = stopped if stopped is not None else manager.get_instance(handle.instance_id)
            if check is None:
                released = True
            elif not _process_still_alive(check):
                released = True
            else:
                LOGGER.warning(
                    "resident model %s did not stop (status=%s); keeping residency handle",
                    handle.model_path,
                    getattr(check, "status", None),
                )
        if released and inst is not None:
            try:
                manager.remove_instance(inst.id)
            except Exception:  # noqa: BLE001 - a stopped process is already gone
                LOGGER.debug("could not remove stopped resident model", exc_info=True)
            LOGGER.info("unloaded resident model %s", handle.model_path)
    except Exception:  # noqa: BLE001 - the reaper must keep running
        released = False
        LOGGER.exception("failed to unload resident model %s", handle.instance_id)
    finally:
        with _LOCK:
            _RETIRED.discard(handle.instance_id)
            if released and _HANDLES.get(key) is handle:
                _HANDLES.pop(key, None)
    return released


def acquire(hint: str) -> ResidencyHandle:
    """Return a resident instance for `hint`, loading it on demand if allowed."""
    if _resident_max() <= 0:
        raise ResidencyError(
            "on-demand model loading is off (resident_max is 0); start the model first"
        )
    model_path = resolve_model_path(hint)
    key = _norm(model_path)

    with _LOAD_LOCK:
        with _LOCK:
            handle = _HANDLES.get(key)
            if handle is not None and _alive(handle.instance_id):
                handle.last_used = time.time()
                return handle
            if handle is not None:
                _HANDLES.pop(key, None)

        running = _running_for_path(model_path)
        if running is not None:
            handle = ResidencyHandle(
                instance_id=running.id,
                model_path=model_path,
                owned=False,
                name=str(getattr(running, "name", "") or ""),
            )
            with _LOCK:
                _HANDLES[key] = handle
                _ensure_reaper_locked()
            return handle

        _enforce_resident_max()
        params = _launch_params(model_path)
        refusal = _vram_refusal(params)
        if refusal:
            raise ResidencyError(refusal)
        handle = _start(model_path, params)
        with _LOCK:
            _HANDLES[key] = handle
            _ensure_reaper_locked()
        return handle


def begin_use(instance_id: str) -> None:
    """Mark a resident busy so the idle reaper cannot unload it mid-request."""
    with _LOCK:
        key = _key_for_instance(instance_id)
        if key is None:
            return
        _ACTIVE[key] = _ACTIVE.get(key, 0) + 1


def touch(instance_id: str) -> None:
    """Refresh the last-used stamp without taking a hold.

    The gateway calls this for every match, including instances it did not load, so an
    LRU decision reflects real traffic rather than only on-demand loads. Unknown ids
    are ignored: most instances are not residency-managed at all.
    """
    with _LOCK:
        key = _key_for_instance(instance_id)
        if key is None:
            return
        handle = _HANDLES.get(key)
        if handle is not None:
            handle.last_used = time.time()


def end_use(instance_id: str) -> None:
    with _LOCK:
        key = _key_for_instance(instance_id)
        if key is None:
            return
        _ACTIVE[key] = max(0, _ACTIVE.get(key, 1) - 1)
        handle = _HANDLES.get(key)
        if handle is not None:
            handle.last_used = time.time()


def release_idle(max_idle: float | None = None) -> int:
    """Unload owned residents idle for longer than the configured window."""
    window = _idle_seconds() if max_idle is None else max_idle
    if window <= 0:
        return 0
    now = time.time()
    with _LOCK:
        candidates = [
            handle
            for key, handle in _owned_handles()
            if not _ACTIVE.get(key) and now - handle.last_used >= window
        ]
    released = 0
    for handle in candidates:
        if _release(handle):
            released += 1
    return released


def status() -> list[dict[str, Any]]:
    """Residency view for diagnostics: what is loaded, by whom, how long idle."""
    now = time.time()
    with _LOCK:
        return [
            {
                "instance_id": handle.instance_id,
                "model_path": handle.model_path,
                "owned": handle.owned,
                "active": _ACTIVE.get(key, 0),
                "idle_seconds": int(now - handle.last_used),
            }
            for key, handle in _HANDLES.items()
        ]


def _reaper_loop() -> None:
    while not _REAPER_STOP.wait(_REAPER_INTERVAL):
        try:
            release_idle()
        except Exception:  # noqa: BLE001 - reaper failures must not kill the app
            LOGGER.exception("resident idle unload failed")


def _ensure_reaper_locked() -> None:
    global _REAPER
    if _REAPER is not None and _REAPER.is_alive():
        return
    _REAPER_STOP.clear()
    _REAPER = threading.Thread(
        target=_reaper_loop, name="resident-model-reaper", daemon=True
    )
    _REAPER.start()


def reset_for_tests() -> None:
    """Drop all bookkeeping without touching processes (test isolation only)."""
    with _LOCK:
        _HANDLES.clear()
        _ACTIVE.clear()
        _RETIRED.clear()
