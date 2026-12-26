"""Developer-mode routes: diagnostics that talk to a **running** instance.

Every route except `GET /api/developer/status` is gated by `developer_mode`
(see `_require_developer`). The status route stays readable while the mode is
off so the settings page can render its own switch; it returns `enabled: false`
and no instance details. Everything else exposes internal state or can restart
an instance with debug overrides:

* `GET /api/developer/status` — mode state plus per-instance scrape targets.
* `GET /api/developer/instance/{id}` — `/props`-derived facts for one instance
  (reasoning effort levels, sleeping, slots, LoRA adapters) plus a redacted view
  of its launch arguments.
* `POST /api/developer/instance/{id}/launch` — restart the instance with
  schema-known launch overrides (metrics, LoRA lists, extra_args, other params).
* `POST /api/developer/instance/{id}/lora` — change loaded adapter scales.
* `POST /api/developer/instance/{id}/lora/adapters` — add/remove an adapter file
  (requires a restart; upstream only changes scales at runtime).
* `GET|DELETE /api/developer/requests` — recent redacted Gateway/Chat requests.

The mode is a setting, not a per-request flag: turning it on is the user saying
"these answers are mine to see". It is checked on every gated route so a stale
page cannot keep calling them after the switch is turned off.
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from config import get_config
from core import developer_log, llama_admin
from core.llama_services import LlamaServiceError
from core.param_builder import build_command_string, redact_argv
from core.param_schema import PARAM_DEFINITIONS, split_multi_value
from fastapi import APIRouter, HTTPException

LOGGER = logging.getLogger("lunarshroud.backend")

router = APIRouter()

#: What `--metrics` would expose. The instance port is the scrape target; the path
#: is upstream's, not ours (we only tell the user where to point Prometheus).
METRICS_PATH = "/metrics"


def _require_developer() -> None:
    """Refuse every gated developer route while the mode is off.

    403 rather than 404: the route exists and is documented, and "turn the mode on"
    is actionable — same reasoning as the gateway answering 503 when disabled.
    """
    if not get_config().get("developer_mode", False):
        raise HTTPException(
            403,
            "developer mode is off; enable it under Settings → Developer tools",
        )


def _instance_or_404(instance_id: str):
    import main

    manager = main.get_process_manager()
    inst = manager.get_instance(instance_id)
    if inst is None:
        raise HTTPException(404, f"instance not found: {instance_id}")
    return inst


def _base_url(inst) -> str:
    # `chat_proxy.upstream_base` owns the wildcard/IPv6 translation; a second copy
    # here would drift (it already has: `::1` needs brackets).
    from core.chat_proxy import upstream_base

    return upstream_base(inst)


def _metrics_enabled(inst) -> bool:
    """Whether the *running* command has `--metrics`, not just the request.

    `params["metrics"]` can be true while the build omitted an unsupported flag.
    The actual argv is what decides whether something is listening at /metrics.
    """
    return "--metrics" in [str(token) for token in (getattr(inst, "argv", None) or [])]


def _metrics_url(inst) -> str | None:
    port = getattr(inst, "port", None)
    if port and _metrics_enabled(inst):
        return f"http://127.0.0.1:{port}{METRICS_PATH}"
    return None


def _launch_fields(inst) -> dict[str, Any]:
    """Redacted launch view the DeveloperPanel needs for overrides."""
    argv = redact_argv([str(token) for token in (getattr(inst, "argv", None) or [])])
    params = getattr(inst, "params", None) or {}
    return {
        "argv": argv,
        "command": build_command_string(argv),
        "extra_args": str(params.get("extra_args") or ""),
        "metrics_enabled": _metrics_enabled(inst),
        "lora_launch": split_multi_value(params.get("lora")),
        "lora_scaled": str(params.get("lora_scaled") or ""),
    }


def _clean_overrides(raw: Any) -> dict[str, Any]:
    """Only schema-known parameter keys may enter a debug relaunch."""
    if not isinstance(raw, dict) or not raw:
        raise HTTPException(400, "overrides must be a non-empty object")
    if len(raw) > 80:
        raise HTTPException(400, "too many launch overrides (max 80)")
    allowed = {meta.key for meta in PARAM_DEFINITIONS}
    unknown = sorted(str(key) for key in raw if key not in allowed)
    if unknown:
        raise HTTPException(400, "unknown launch parameter(s): " + ", ".join(unknown))
    clean = dict(raw)
    if "lora" in clean:
        value = clean["lora"]
        if isinstance(value, str) or isinstance(value, (list, tuple)):
            clean["lora"] = split_multi_value(value)
        else:
            raise HTTPException(400, "lora must be a string or a list of paths")
    if "lora_scaled" in clean and not isinstance(clean["lora_scaled"], str):
        raise HTTPException(400, "lora_scaled must be a string")
    return clean


async def _relaunch_instance(instance_id: str, overrides: dict[str, Any]):
    import main

    manager = main.get_process_manager()
    try:
        return await asyncio.to_thread(
            manager.restart_instance,
            instance_id,
            on_launched=main._record_launch_history,
            params_overrides=overrides,
        )
    except FileNotFoundError as error:
        raise HTTPException(400, str(error)) from error
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    except OSError as error:
        raise HTTPException(400, f"restart failed: {error}") from error
    except RuntimeError as error:
        raise HTTPException(409, str(error)) from error


def _split_csv_items(text: str) -> list[str]:
    """Split a comma list while respecting double-quoted paths."""
    items: list[str] = []
    buffer: list[str] = []
    quoted = False
    index = 0
    while index < len(text):
        char = text[index]
        if char == '"':
            if quoted and index + 1 < len(text) and text[index + 1] == '"':
                buffer.append('"')
                index += 2
                continue
            quoted = not quoted
            buffer.append(char)
            index += 1
            continue
        if char == "," and not quoted:
            item = "".join(buffer).strip()
            if item:
                items.append(item)
            buffer = []
            index += 1
            continue
        buffer.append(char)
        index += 1
    if quoted:
        raise ValueError("unterminated quote in lora_scaled")
    tail = "".join(buffer).strip()
    if tail:
        items.append(tail)
    return items


def _scaled_entry_path(entry: str) -> str:
    head, separator, tail = entry.strip().rpartition(":")
    if not separator:
        raise ValueError("lora_scaled entry must be FNAME:SCALE")
    try:
        float(tail)
    except ValueError as error:
        raise ValueError("lora_scaled entry must be FNAME:SCALE") from error
    path = head.strip()
    if len(path) >= 2 and path[0] == '"' and path[-1] == '"':
        path = path[1:-1].replace('""', '"')
    if not path:
        raise ValueError("lora_scaled entry must name a file")
    return path


def _same_path(left: str, right: str) -> bool:
    def key(value: str) -> str:
        expanded = os.path.expanduser(str(value).strip().strip('"'))
        return os.path.normcase(os.path.abspath(expanded))

    return key(left) == key(right)


def _scaled_paths(raw: str) -> list[str]:
    if not raw.strip():
        return []
    return [_scaled_entry_path(entry) for entry in _split_csv_items(raw)]


@router.get("/api/developer/status")
async def api_developer_status():
    """Whether the mode is on, and the per-instance scrape targets it would show."""
    import main

    enabled = bool(get_config().get("developer_mode", False))
    instances = []
    for inst in main.get_process_manager().list_instances():
        instances.append(
            {
                "id": inst.id,
                "name": inst.name,
                "status": inst.status.value if hasattr(inst.status, "value") else str(inst.status),
                "port": getattr(inst, "port", None),
                "metrics_url": _metrics_url(inst),
                "serves_chat": bool(getattr(inst, "is_serving_model", True)),
            }
        )
    return {"enabled": enabled, "instances": instances}


@router.get("/api/developer/instance/{instance_id}")
async def api_developer_instance(instance_id: str):
    """Everything the running build says about itself, in one round trip.

    `null` fields mean "this build does not answer this question" — they are not
    errors. A build without `--metrics`, or with `--no-slots`, answers 4xx to those
    endpoints and the client turns that into `null`.
    """
    _require_developer()
    inst = _instance_or_404(instance_id)
    base = _base_url(inst)

    async def gather():
        return await asyncio.gather(
            asyncio.to_thread(llama_admin.reasoning_efforts, base),
            asyncio.to_thread(llama_admin.rejected_efforts, base),
            asyncio.to_thread(llama_admin.is_sleeping, base),
            asyncio.to_thread(llama_admin.slots, base),
            asyncio.to_thread(llama_admin.lora_adapters, base),
        )

    try:
        efforts, rejected, sleeping, slots, loras = await gather()
    except LlamaServiceError as error:
        raise HTTPException(503, str(error)) from error
    return {
        "id": inst.id,
        "name": inst.name,
        "model_path": str(getattr(inst, "model_path", "") or ""),
        "reasoning_effort_levels": efforts,
        "reasoning_effort_rejected": sorted(rejected),
        "is_sleeping": sleeping,
        "slots": slots,
        "lora_adapters": loras,
        "metrics_url": _metrics_url(inst),
        **_launch_fields(inst),
    }


@router.post("/api/developer/instance/{instance_id}/launch")
async def api_developer_launch(instance_id: str, body: dict):
    """Restart an instance with schema-known launch overrides (developer debug).

    This is the one way the panel turns on `--metrics`, changes the LoRA launch
    list, or edits the argv tail (`extra_args`). `ProcessManager` validates the
    merged parameters with `param_builder` before stopping the old generation, so
    launcher-managed flags keep their boundary and a typo leaves the old instance up.
    """
    _require_developer()
    _instance_or_404(instance_id)
    overrides = _clean_overrides(body.get("overrides"))
    inst = await _relaunch_instance(instance_id, overrides)
    return inst.to_dict()


@router.post("/api/developer/instance/{instance_id}/lora")
async def api_developer_lora(instance_id: str, body: dict):
    """Change adapter scales on the running process.

    Body: ``{"adapters": [{"id": 0, "scale": 0.8}, ...]}``. Scale 0 disables an
    adapter without unloading it. **Adding a new adapter file is not supported here**
    — `--lora` is a launch argument, so a new adapter needs a restart. Use
    `POST .../lora/adapters` for that; the route says so rather than silently
    ignoring the extra path.
    """
    _require_developer()
    inst = _instance_or_404(instance_id)
    adapters = body.get("adapters")
    if not isinstance(adapters, list) or not adapters:
        raise HTTPException(400, "adapters must be a non-empty list")
    for item in adapters:
        if not isinstance(item, dict):
            raise HTTPException(400, "each adapter must be an object with id and scale")
        if not isinstance(item.get("id"), int) or isinstance(item.get("id"), bool):
            raise HTTPException(400, "adapter id must be an integer")
        scale = item.get("scale")
        if isinstance(scale, bool) or not isinstance(scale, (int, float)):
            raise HTTPException(400, "adapter scale must be a number")
        if not 0 <= float(scale) <= 1:
            raise HTTPException(400, "adapter scale must be between 0 and 1")
    status = inst.status.value if hasattr(inst.status, "value") else str(inst.status)
    if status != "running":
        raise HTTPException(409, "the instance is not running")

    try:
        updated = await asyncio.to_thread(llama_admin.set_lora_scales, _base_url(inst), adapters)
    except LlamaServiceError as error:
        raise HTTPException(503, str(error)) from error
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    return {"adapters": updated or []}


@router.post("/api/developer/instance/{instance_id}/lora/adapters")
async def api_developer_lora_adapter(instance_id: str, body: dict):
    """Add or remove a launch-time LoRA adapter and restart the instance.

    Body: ``{"action": "add" | "remove", "path": "..."}``. Upstream's runtime
    `/lora-adapters` only sets scales of already-loaded adapters; changing the file
    list is a launch-argument change and therefore a restart.
    """
    _require_developer()
    inst = _instance_or_404(instance_id)
    action = body.get("action")
    raw_path = body.get("path")
    if action not in {"add", "remove"}:
        raise HTTPException(400, "action must be add or remove")
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise HTTPException(400, "path must be a non-empty string")
    params = dict(getattr(inst, "params", None) or {})
    lora_paths = split_multi_value(params.get("lora"))
    scaled_text = str(params.get("lora_scaled") or "")
    try:
        scaled_paths = _scaled_paths(scaled_text)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error

    overrides: dict[str, Any] = {}
    if action == "add":
        path = raw_path.strip()
        if "," in path:
            raise HTTPException(400, "adapter path may not contain a comma")
        resolved = os.path.abspath(os.path.expanduser(path))
        if not os.path.isfile(resolved):
            raise HTTPException(400, f"adapter file not found: {path}")
        if any(_same_path(existing, resolved) for existing in [*lora_paths, *scaled_paths]):
            raise HTTPException(400, "that adapter is already configured")
        lora_paths.append(resolved)
        overrides["lora"] = lora_paths
    else:
        kept_paths = [path for path in lora_paths if not _same_path(path, raw_path)]
        if len(kept_paths) != len(lora_paths):
            overrides["lora"] = kept_paths
        if scaled_text.strip():
            entries = _split_csv_items(scaled_text)
            kept_entries = [
                entry
                for entry in entries
                if not _same_path(_scaled_entry_path(entry), raw_path)
            ]
            if len(kept_entries) != len(entries):
                overrides["lora_scaled"] = ",".join(kept_entries)
        if not overrides:
            raise HTTPException(
                400,
                "adapter is not in the launch parameters; it may have been added through another argument",
            )
    new_inst = await _relaunch_instance(instance_id, overrides)
    return new_inst.to_dict()


@router.get("/api/developer/requests")
async def api_developer_requests(limit: int = 30, source: str | None = None):
    """Recent redacted Gateway/Chat requests (newest first). Gated by developer mode."""
    _require_developer()
    if source not in (None, "", "gateway", "chat"):
        raise HTTPException(400, "source must be gateway or chat")
    take = max(1, min(int(limit or 30), developer_log.DEBUG_REQUEST_CAPACITY))
    return {
        "entries": developer_log.DEBUG_REQUEST_LOG.snapshot(source=source or None, limit=take),
        "capacity": developer_log.DEBUG_REQUEST_CAPACITY,
        "body_chars": developer_log.DEBUG_BODY_CHARS,
    }


@router.delete("/api/developer/requests")
async def api_developer_requests_clear(source: str | None = None):
    _require_developer()
    if source not in (None, "", "gateway", "chat"):
        raise HTTPException(400, "source must be gateway or chat")
    developer_log.DEBUG_REQUEST_LOG.clear(source=source or None)
    return {"cleared": True}
