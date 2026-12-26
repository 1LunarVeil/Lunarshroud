"""Read-only diagnostics clients for a **running** llama-server instance.

Everything here is asked of the instance itself, over loopback, with the same
discipline as `llama_services`: no proxy from the environment, no redirects, no
launcher token. The caller is the developer surface
(`/api/developer/*`), which is gated by `developer_mode`.

Why these three endpoints:

* `GET /props` — the running server's own view of the loaded model:
  `chat_template_caps.reasoning_effort_levels` / `_rejected` (which effort values
  this model's template actually renders), `is_sleeping`, `total_slots`, `voices`.
  None of this is in `--help`, so it cannot come from the static probe.
* `GET /slots` — per-slot state: `is_processing`, `n_ctx`, `n_past`, timings.
  This is the only place that answers "what is the server doing right now".
* `GET|POST /lora-adapters` — the adapters the process loaded, and their scale.
  `POST` is the only way to change a scale without restarting the process.

A build that disables an endpoint (`--no-slots`, no `--metrics`) answers 4xx;
that is reported as "this build does not expose it", not as a failure.
"""
from __future__ import annotations

import httpx

from core.llama_services import LlamaServiceError, _base_url, _client, _detail


def _get_json(base_url: str, path: str, *, timeout: float = 15.0) -> object:
    url = _base_url(base_url) + path
    try:
        with _client(timeout) as client:
            # `trust_env=False` comes from `_client`: a proxy must never see loopback.
            response = client.get(url)
    except httpx.HTTPError as error:
        raise LlamaServiceError(f"{path} unreachable at {url}: {error}") from error
    if response.status_code != 200:
        raise LlamaServiceError(f"{path} returned HTTP {response.status_code}: {_detail(response)}")
    try:
        return response.json()
    except ValueError as error:
        raise LlamaServiceError(f"{path} returned invalid JSON") from error


def reasoning_efforts(base_url: str, *, timeout: float = 15.0) -> list[str] | None:
    """The `reasoning_effort` values this model's chat template renders distinctly.

    `None` means the build/model does not answer the question — older builds have no
    `chat_template_caps`, and a model without a reasoning template reports nothing.
    Callers fall back to the schema's static list; they must **not** treat `None` as
    "no values are valid".
    """
    try:
        props = _get_json(base_url, "/props", timeout=timeout)
    except LlamaServiceError:
        return None
    if not isinstance(props, dict):
        return None
    caps = props.get("chat_template_caps")
    if not isinstance(caps, dict):
        return None
    levels = caps.get("reasoning_effort_levels")
    if not isinstance(levels, list):
        return None
    values = [str(item) for item in levels if isinstance(item, str) and item.strip()]
    return values or None


def rejected_efforts(base_url: str, *, timeout: float = 15.0) -> set[str]:
    """Effort values this template raises on. Empty when unknown.

    A rejected value answers a 400 rather than being ignored, so the editor must not
    offer it. Kept separate from :func:`reasoning_efforts` because a build can name
    the rejected set without naming the accepted one.
    """
    try:
        props = _get_json(base_url, "/props", timeout=timeout)
    except LlamaServiceError:
        return set()
    caps = props.get("chat_template_caps") if isinstance(props, dict) else None
    if not isinstance(caps, dict):
        return set()
    rejected = caps.get("reasoning_effort_rejected")
    if not isinstance(rejected, list):
        return set()
    return {str(item) for item in rejected if isinstance(item, str) and item.strip()}


def is_sleeping(base_url: str, *, timeout: float = 15.0) -> bool | None:
    """Whether the server parked the model (`--sleep-idle-seconds`).

    `None` = the build does not report it. A sleeping model reloads on the next
    inference request, so this is informational, not an error.
    """
    try:
        props = _get_json(base_url, "/props", timeout=timeout)
    except LlamaServiceError:
        return None
    if not isinstance(props, dict):
        return None
    value = props.get("is_sleeping")
    return value if isinstance(value, bool) else None


def slots(base_url: str, *, timeout: float = 15.0) -> list[dict] | None:
    """Per-slot processing state, or `None` when the build disables `/slots`.

    Only the fields the page renders are kept: the full reply carries every sampling
    parameter of every slot, which is far more than a diagnostics row needs.
    """
    try:
        data = _get_json(base_url, "/slots", timeout=timeout)
    except LlamaServiceError:
        return None
    if not isinstance(data, list):
        return None
    rows: list[dict] = []
    for index, entry in enumerate(data):
        if not isinstance(entry, dict):
            continue
        rows.append(
            {
                "id": entry.get("id", index),
                "is_processing": bool(entry.get("is_processing")),
                "n_ctx": entry.get("n_ctx"),
                "n_past": entry.get("n_past"),
                "id_task": entry.get("id_task"),
                # Present only while a request is running; absent otherwise.
                "timings": entry.get("timings") if isinstance(entry.get("timings"), dict) else None,
            }
        )
    return rows


def lora_adapters(base_url: str, *, timeout: float = 15.0) -> list[dict] | None:
    """Adapters the process loaded (`--lora` / `--lora-scaled`), with their scale."""
    try:
        data = _get_json(base_url, "/lora-adapters", timeout=timeout)
    except LlamaServiceError:
        return None
    if not isinstance(data, list):
        return None
    rows: list[dict] = []
    for entry in data:
        if not isinstance(entry, dict):
            continue
        rows.append(
            {
                "id": entry.get("id"),
                "path": entry.get("path") or entry.get("name") or "",
                "scale": entry.get("scale"),
            }
        )
    return rows


def set_lora_scales(base_url: str, updates: list[dict], *, timeout: float = 30.0) -> list[dict] | None:
    """Change the scale of already-loaded adapters (no restart).

    The body is exactly what upstream documents: a list of `{id, scale}`. A scale of
    `0` disables an adapter without unloading it. Adding a **new** adapter file still
    needs a restart — that is a launch argument, not a runtime setting.
    """
    payload = [
        {"id": int(item["id"]), "scale": float(item["scale"])}
        for item in updates
        if isinstance(item, dict) and item.get("id") is not None and item.get("scale") is not None
    ]
    if not payload:
        raise ValueError("no adapter scale to set")
    url = _base_url(base_url) + "/lora-adapters"
    try:
        with _client(timeout) as client:
            response = client.post(url, json=payload)
    except httpx.HTTPError as error:
        raise LlamaServiceError(f"/lora-adapters unreachable at {url}: {error}") from error
    if response.status_code != 200:
        raise LlamaServiceError(
            f"/lora-adapters returned HTTP {response.status_code}: {_detail(response)}"
        )
    return lora_adapters(base_url, timeout=timeout)
