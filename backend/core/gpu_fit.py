"""Launcher-side VRAM-aware context fitting for explicit all-layer GPU requests.

Why this module exists
----------------------
``n_gpu_layers=99`` (or ``all`` / a number covering every block) now emits an
explicit ``-ngl`` — the user asked for every layer on the GPU, and swallowing it
made llama.cpp silently fall back to auto-fitting layers to CPU (measured: MiMo
only offloaded 21 of 33 layers while the UI still showed 99). But llama.cpp's
``--fit`` deliberately does not override explicitly set arguments: with an
explicit ``-ngl`` it prints ``n_gpu_layers already set by user ... abort`` and
leaves an explicit ``-c`` alone, so a huge context can OOM on the second turn.

The launcher therefore does the arithmetic the engine can no longer do:
estimate the GPU footprint at the requested context (corrected estimator) and,
when the user asked for all layers with ``fit=on``, lower the actual ``-c`` to
the largest value that fits ``free - fit_target - safety``. The user's stored
``ctx_size`` is never rewritten; only the effective argv gets the adjusted value
and the change is reported as a warning in preview, instance warnings and logs.

``free`` is the driver's real ``memory.free`` (NVML / nvidia-smi), not
``total - used``: on the measured RTX 5060 Laptop (8151 MiB total) those were
7812 vs 8063 MiB — 251 MiB of WDDM-reserved memory that would make the fit
select a context that leaves less than the requested margin.

Safety reserve
--------------
``SAFETY_RESERVE_MIB = 300`` is an extra margin on top of ``fit_target``.
Calibrated against verbose llama.cpp logs on 2026-12-29:

* MiMo-9B, q8_0 KV, all layers, 65536 ctx: fit_target-only selection would keep
  ~76k ctx (leaves ~1.0 GiB); with the reserve it picks ~62k, which left
  ~1.2 GiB free and decoded at full GPU speed.
* Bonsai-27B (fork, 32768 requested, mmproj on CPU): needs 32768→16384; the
  reserve makes the estimator pick exactly 16384, the context measured safe
  after two web-enabled turns (32k OOMs on the second turn).
* Ling-3.0-tiny at 131072 still fits unchanged.

If even ``fit_ctx`` cannot fit all layers, the launcher does **not** silently
run on CPU: it drops the explicit ``-ngl`` (falling back to llama.cpp's own
layer fit, which may use CPU layers) and reports a clear warning explaining the
fallback. Callers show that warning in the preview, instance warnings and log.
"""
from __future__ import annotations

import logging
import os
from collections.abc import Callable
from typing import Any

from core.gguf_probe import probe_gguf_cached
from core.param_schema import PARAM_DEFINITIONS
from core.vram_estimate import estimate_for_model

LOGGER = logging.getLogger(__name__)

FIT_ON_VALUES = frozenset({"on", "true", "1"})
#: Extra headroom on top of ``fit_target``; see module docstring for calibration.
SAFETY_RESERVE_MIB = 300
#: Context granularity when searching for the largest fitting context.
CTX_STEP = 512
DEFAULT_FIT_TARGET_MIB = 1024
DEFAULT_FIT_CTX = 4096

_DEFAULT_BY_KEY = {meta.key: meta.default for meta in PARAM_DEFINITIONS}


def fit_is_on(params: dict[str, Any]) -> bool:
    fit = str(params.get("fit", _DEFAULT_BY_KEY.get("fit", "on")) or "").strip().lower()
    return fit in FIT_ON_VALUES


def _layers_text(params: dict[str, Any]) -> str:
    raw = params.get("n_gpu_layers", _DEFAULT_BY_KEY.get("n_gpu_layers", "-1"))
    if raw is None:
        return ""
    return str(raw).strip().lower()


def layers_are_auto(params: dict[str, Any]) -> bool:
    """True when the launcher leaves the layer count to llama.cpp's ``--fit``."""
    return _layers_text(params) in ("", "-1", "auto")


def requests_all_gpu_layers(params: dict[str, Any], block_count: int | None) -> bool:
    """Whether the params explicitly ask for every layer on the GPU.

    ``99`` / ``all`` / a numeric value >= block_count count as all layers.
    ``-1`` / empty (omitted) and explicit ``auto`` leave the decision to the
    engine and are *not* adapted here (fit will handle them itself).
    """
    text = _layers_text(params)
    if text in ("", "-1", "auto"):
        return False
    if text == "all":
        return True
    try:
        number = float(text)
    except (TypeError, ValueError):
        return False
    if block_count and block_count > 0:
        return number >= block_count
    # Block count unknown: 99 is the conventional "all layers" sentinel.
    return number >= 99


def _as_int(value: Any, default: int) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError, OverflowError):
        return default


def param_bool(value: Any, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("false", "0", "off", "no"):
            return False
        if lowered in ("true", "1", "on", "yes"):
            return True
    return default


def device_free_mib(device: dict[str, Any]) -> int | None:
    """Allocatable free memory for one GPU, in MiB."""
    free = device.get("memory_free_mb")
    if free is not None:
        try:
            return max(0, int(free))
        except (TypeError, ValueError):
            pass
    total = device.get("memory_total_mb")
    if total is None:
        return None
    used = device.get("memory_used_mb")
    try:
        used_value = 0 if used is None else int(used)
        return max(0, int(total) - used_value)
    except (TypeError, ValueError):
        return None


def gpu_free_mib(devices: list[dict[str, Any]] | None) -> int | None:
    """Sum of real free memory across devices; None when no GPU is readable."""
    values = [free for device in (devices or []) if (free := device_free_mib(device)) is not None]
    if not values:
        return None
    return int(sum(values))


def _fit_target_values(params: dict[str, Any]) -> list[int]:
    raw = params.get("fit_target", _DEFAULT_BY_KEY.get("fit_target", "1024"))
    text = str(raw if raw is not None else "").strip()
    if not text:
        return [DEFAULT_FIT_TARGET_MIB]
    values: list[int] = []
    for part in text.split(","):
        try:
            value = int(float(part.strip()))
        except (TypeError, ValueError):
            return [DEFAULT_FIT_TARGET_MIB]
        if value < 0:
            return [DEFAULT_FIT_TARGET_MIB]
        values.append(value)
    return values or [DEFAULT_FIT_TARGET_MIB]


def fit_target_mib(params: dict[str, Any], device_count: int = 1) -> int:
    """Total ``--fit-target`` margin to reserve across the usable devices."""
    count = max(1, int(device_count or 1))
    values = _fit_target_values(params)
    if len(values) == 1:
        return values[0] * count
    if len(values) >= count:
        return sum(values[:count])
    return sum(values) + values[-1] * (count - len(values))


def fit_ctx_tokens(params: dict[str, Any]) -> int:
    raw = params.get("fit_ctx", _DEFAULT_BY_KEY.get("fit_ctx", DEFAULT_FIT_CTX))
    value = _as_int(raw, DEFAULT_FIT_CTX)
    if value <= 0:
        # llama.cpp treats --fit-ctx 0 as its default 4096.
        return DEFAULT_FIT_CTX
    return value


def estimate_launch_vram(
    params: dict[str, Any],
    *,
    ctx_size: int,
    model_path: str | None = None,
    estimator: Callable[..., dict[str, Any]] = estimate_for_model,
) -> dict[str, Any]:
    """Call the shared estimator with the same effective params as the launch."""
    model = model_path if model_path is not None else str(params.get("model") or "")
    return estimator(
        model,
        ctx_size=int(ctx_size),
        n_gpu_layers=params.get("n_gpu_layers", _DEFAULT_BY_KEY.get("n_gpu_layers", "-1")),
        cache_type_k=params.get("cache_type_k", _DEFAULT_BY_KEY.get("cache_type_k", "f16")),
        cache_type_v=params.get("cache_type_v", _DEFAULT_BY_KEY.get("cache_type_v", "f16")),
        parallel=_as_int(params.get("parallel"), 1) or 1,
        mmproj_path=params.get("mmproj") or None,
        mmproj_offload=param_bool(params.get("mmproj_offload", True), True),
        # These are read from the launch params so callers (process_manager,
        # build-command preview, residency) do not have to pass them separately.
        kv_offload=param_bool(params.get("kv_offload", True), True),
        cpu_moe=param_bool(
            params.get("cpu_moe", _DEFAULT_BY_KEY.get("cpu_moe", False)),
            False,
        ),
        n_cpu_moe=max(
            0,
            _as_int(
                params.get("n_cpu_moe", _DEFAULT_BY_KEY.get("n_cpu_moe", 0)),
                0,
            ),
        ),
    )


def _estimate_gib(estimate: dict[str, Any]) -> float | None:
    if not estimate.get("probed"):
        return None
    try:
        return float(estimate.get("gpu_gib") or 0.0)
    except (TypeError, ValueError):
        return None


def _format_warning(
    *,
    requested_label: str,
    effective_ctx: int,
    reserved_mib: int,
    fit_target: int,
    safety: int,
    free_mib: int,
    estimated_gib: float | None,
) -> str:
    estimate_text = f", estimated {estimated_gib:.2f} GiB" if estimated_gib is not None else ""
    return (
        f"GPU fit: ctx {requested_label} -> {effective_ctx} to keep all layers on the GPU "
        f"(reserved {reserved_mib} MiB = fit-target {fit_target} + safety {safety}; "
        f"free {free_mib} MiB{estimate_text})"
    )


def _fallback_warning(
    *,
    requested_label: str,
    fit_ctx: int,
    reserved_mib: int,
    free_mib: int,
    estimated_gib: float | None,
) -> str:
    estimate_text = f", estimated {estimated_gib:.2f} GiB" if estimated_gib is not None else ""
    return (
        f"GPU fit: cannot fit all layers on the GPU even at ctx={fit_ctx} "
        f"(requested ctx {requested_label}; reserved {reserved_mib} MiB; free {free_mib} MiB"
        f"{estimate_text}); falling back to llama.cpp's automatic layer fit (-ngl omitted). "
        "Some layers may run on CPU and inference will be slower; lower the context, "
        "GPU layers or free VRAM to avoid that."
    )


def prepare_launch_params(
    params: dict[str, Any],
    *,
    devices: list[dict[str, Any]] | None = None,
    devices_provider: Callable[[], list[dict[str, Any]]] | None = None,
    estimator: Callable[..., dict[str, Any]] = estimate_for_model,
    model_probe: Callable[..., dict[str, Any] | None] = probe_gguf_cached,
) -> dict[str, Any]:
    """Return effective launch params plus context-fit metadata and warnings.

    The input dict is never mutated. The result has:

    * ``params``     – copy to build argv from (user's saved params stay intact);
    * ``ctx_fit``    – None when nothing was adapted, else a JSON-safe dict;
    * ``warnings``   – list of human-readable warnings (empty when unchanged).

    Only ``fit=on`` + explicit all-layer requests + readable model + readable GPU
    free memory are touched. ``fit=off``, partial layer counts, ``-1``/``auto``
    and machines without a GPU are left completely alone.
    """
    original = dict(params or {})
    unchanged: dict[str, Any] = {"params": original, "ctx_fit": None, "warnings": []}
    if not fit_is_on(original):
        return unchanged

    text = _layers_text(original)
    if text in ("", "-1", "auto"):
        return unchanged

    model = str(original.get("model") or "")
    if not model or not os.path.isfile(model):
        return unchanged

    try:
        info = model_probe(model, scan_tensors=True, stop_at_tokenizer=True)
    except Exception:  # noqa: BLE001 - probing is advisory here
        info = None
    if not info:
        return unchanged
    block_count = info.get("block_count")
    if not requests_all_gpu_layers(original, block_count if isinstance(block_count, int) else None):
        return unchanged

    if devices is None and devices_provider is not None:
        try:
            devices = devices_provider()
        except Exception:  # noqa: BLE001 - no GPU data means no adaptation
            devices = None
    usable_devices = [
        device for device in (devices or []) if device_free_mib(device) is not None
    ]
    free_mib = gpu_free_mib(usable_devices)
    if not free_mib or free_mib <= 0:
        return unchanged

    requested_raw = original.get("ctx_size", _DEFAULT_BY_KEY.get("ctx_size", 8192))
    ctx_auto = str(requested_raw if requested_raw is not None else "").strip() in ("", "0")
    requested_ctx = 0 if ctx_auto else _as_int(requested_raw, -1)
    if not ctx_auto and requested_ctx <= 0:
        return unchanged
    native_context = _as_int(info.get("context_length"), 0)
    if ctx_auto:
        if native_context <= 0:
            return unchanged
        ceiling = native_context
    else:
        ceiling = requested_ctx

    fit_ctx = fit_ctx_tokens(original)
    fit_target = fit_target_mib(original, len(usable_devices))
    reserved_mib = fit_target + SAFETY_RESERVE_MIB
    budget_mib = free_mib - reserved_mib

    def estimate_at(ctx: int) -> dict[str, Any]:
        return estimate_launch_vram(
            original, ctx_size=ctx, model_path=model, estimator=estimator
        )

    def fits(ctx: int) -> tuple[bool, float | None]:
        result = estimate_at(ctx)
        estimated_gib = _estimate_gib(result)
        if estimated_gib is None or budget_mib <= 0:
            return False, estimated_gib
        return estimated_gib * 1024.0 <= float(budget_mib) + 0.5, estimated_gib

    requested_label = "auto" if ctx_auto else str(requested_ctx)
    requested_estimate = estimate_at(ceiling)
    requested_gib = _estimate_gib(requested_estimate)
    if requested_gib is None:
        # Cannot estimate (unreadable model / missing KV metadata): don't guess.
        return unchanged

    effective = dict(original)
    ceiling_fits, ceiling_gib = fits(ceiling)
    if ceiling_fits and not ctx_auto:
        # Everything fits at the requested context: leave -c untouched.
        return unchanged
    if ceiling_fits:
        # Auto ctx + explicit all layers: `--fit` cannot size an omitted -c once
        # -ngl is explicit, so pin it to the largest natural context that fits.
        chosen = ceiling
        chosen_gib = ceiling_gib if ceiling_gib is not None else requested_gib
    else:
        if ctx_auto or requested_ctx >= fit_ctx:
            lower = fit_ctx
        else:
            # User asked for less than fit_ctx; never raise their context.
            lower = requested_ctx
        lower_fits, lower_gib = fits(lower)
        if not lower_fits:
            # Even the minimum context cannot hold all layers. Fall back to the
            # engine's own layer fitter and say so loudly; never silently CPU-run.
            effective["n_gpu_layers"] = "-1"
            warning = _fallback_warning(
                requested_label=requested_label,
                fit_ctx=fit_ctx,
                reserved_mib=reserved_mib,
                free_mib=free_mib,
                estimated_gib=lower_gib if lower_gib is not None else requested_gib,
            )
            ctx_fit = {
                "requested_ctx": 0 if ctx_auto else requested_ctx,
                "effective_ctx": 0 if ctx_auto else requested_ctx,
                "adjusted": False,
                "fallback_auto_layers": True,
                "fit_ctx": fit_ctx,
                "fit_target_mib": fit_target,
                "safety_mib": SAFETY_RESERVE_MIB,
                "free_mib": free_mib,
                "budget_mib": budget_mib,
                "estimated_gib": round(lower_gib if lower_gib is not None else requested_gib, 2),
            }
            return {"params": effective, "ctx_fit": ctx_fit, "warnings": [warning]}

        # Largest ctx in [lower, ceiling] with 512-token granularity. `ceiling`
        # itself already failed, so the answer is < ceiling. Candidate 0 is `lower`.
        max_steps = max(0, int((ceiling - lower) // CTX_STEP))
        low, high = 0, max_steps
        best = 0
        chosen_gib = lower_gib
        while low <= high:
            mid = (low + high) // 2
            candidate = lower + mid * CTX_STEP
            ok, gib = fits(candidate)
            if ok:
                best = mid
                chosen_gib = gib
                low = mid + 1
            else:
                high = mid - 1
        chosen = lower + best * CTX_STEP

    effective["ctx_size"] = chosen
    warning = _format_warning(
        requested_label=requested_label,
        effective_ctx=chosen,
        reserved_mib=reserved_mib,
        fit_target=fit_target,
        safety=SAFETY_RESERVE_MIB,
        free_mib=free_mib,
        estimated_gib=chosen_gib,
    )
    ctx_fit = {
        "requested_ctx": 0 if ctx_auto else requested_ctx,
        "effective_ctx": chosen,
        "adjusted": True,
        "fallback_auto_layers": False,
        "fit_ctx": fit_ctx,
        "fit_target_mib": fit_target,
        "safety_mib": SAFETY_RESERVE_MIB,
        "free_mib": free_mib,
        "budget_mib": budget_mib,
        "estimated_gib": round(chosen_gib if chosen_gib is not None else requested_gib, 2),
    }
    return {"params": effective, "ctx_fit": ctx_fit, "warnings": [warning]}
