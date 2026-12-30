"""Launcher-side VRAM-aware context fit for explicit all-layer GPU requests.

The fit is pure arithmetic with injected probes/estimators, so these tests need
no GPU and no real GGUF. The measured calibration points live in
``core/gpu_fit.py``: MiMo 131076 -> ~62k (all 33 layers on GPU), Bonsai 32768 ->
~16.5k (fork, 16 KV layers, mmproj on CPU), Ling 131072 unchanged.
"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from core.gpu_fit import (  # noqa: E402
    SAFETY_RESERVE_MIB,
    estimate_launch_vram,
    fit_target_mib,
    gpu_free_mib,
    prepare_launch_params,
    requests_all_gpu_layers,
)
from gguf_fixtures import kv_str, kv_u32, tensor, write_gguf  # noqa: E402


def _params(tmp_path: Path, **overrides):
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    params = {
        "model": str(model),
        "n_gpu_layers": "99",
        "fit": "on",
        "fit_target": "1024",
        "fit_ctx": "4096",
        "ctx_size": 32768,
        "cache_type_k": "q8_0",
        "cache_type_v": "q8_0",
        "parallel": 1,
        "mmproj_offload": True,
    }
    params.update(overrides)
    return params


def _probe(*_args, **_kwargs):
    return {"block_count": 64, "context_length": 262144}


def _linear_estimator(base_gib: float, per_token_gib: float):
    def estimator(*_args, **_kwargs):
        ctx = int(_kwargs.get("ctx_size") or 0)
        return {"probed": True, "gpu_gib": base_gib + per_token_gib * ctx}

    return estimator


def test_only_explicit_all_layer_requests_are_adapted():
    assert requests_all_gpu_layers({"n_gpu_layers": "99"}, 33) is True
    assert requests_all_gpu_layers({"n_gpu_layers": "all"}, 33) is True
    assert requests_all_gpu_layers({"n_gpu_layers": "33"}, 33) is True
    assert requests_all_gpu_layers({"n_gpu_layers": "40"}, 33) is True
    # Auto leaves the layer count to the engine; partial counts are explicit.
    assert requests_all_gpu_layers({"n_gpu_layers": "-1"}, 33) is False
    assert requests_all_gpu_layers({"n_gpu_layers": "auto"}, 33) is False
    assert requests_all_gpu_layers({"n_gpu_layers": "20"}, 33) is False
    # Unknown block count: 99 is the conventional all-layers value.
    assert requests_all_gpu_layers({"n_gpu_layers": "99"}, None) is True


def test_real_free_memory_is_preferred_over_total_minus_used():
    # Measured on the 8 GB RTX 5060: total-used said 8063 while memory.free was 7812.
    devices = [{"memory_total_mb": 8151, "memory_used_mb": 88, "memory_free_mb": 7812}]
    assert gpu_free_mib(devices) == 7812
    assert gpu_free_mib([{"memory_total_mb": 8151, "memory_used_mb": 88}]) == 8063
    assert gpu_free_mib([]) is None


def test_fit_target_list_is_parsed_and_bad_values_fall_back():
    assert fit_target_mib({"fit_target": "1024"}, 1) == 1024
    assert fit_target_mib({"fit_target": "512,512"}, 2) == 1024
    assert fit_target_mib({"fit_target": "bad"}, 1) == 1024
    assert fit_target_mib({}, 1) == 1024


def test_explicit_context_is_lowered_to_the_largest_value_that_fits(tmp_path):
    params = _params(tmp_path, ctx_size=32768)
    original = dict(params)
    devices = [{"memory_free_mb": 7816}]
    # budget = 7816 - 1024 (fit_target) - 300 (safety) = 6492 MiB = 6.3398 GiB
    # gpu_gib(ctx) = 5.2 + 0.00004 * ctx -> at 32768 it is 6.51 GiB (too big).
    result = prepare_launch_params(
        params,
        devices=devices,
        estimator=_linear_estimator(5.2, 0.00004),
        model_probe=_probe,
    )
    effective = result["params"]
    ctx_fit = result["ctx_fit"]
    assert ctx_fit is not None and ctx_fit["adjusted"] is True
    assert ctx_fit["fallback_auto_layers"] is False
    assert result["warnings"] and "GPU fit" in result["warnings"][0]
    assert effective["ctx_size"] == ctx_fit["effective_ctx"]
    # User's stored params were not mutated.
    assert params == original
    assert original["ctx_size"] == 32768

    chosen = effective["ctx_size"]
    assert 4096 <= chosen < 32768
    assert chosen % 512 == 0
    budget_gib = (7816 - 1024 - SAFETY_RESERVE_MIB) / 1024.0
    assert 5.2 + 0.00004 * chosen <= budget_gib + 0.001
    # It is the *largest* fitting step: the next 512-token step would overflow.
    assert 5.2 + 0.00004 * (chosen + 512) > budget_gib
    assert ctx_fit["requested_ctx"] == 32768
    assert ctx_fit["fit_target_mib"] == 1024
    assert ctx_fit["safety_mib"] == SAFETY_RESERVE_MIB
    assert ctx_fit["free_mib"] == 7816
    # Same warning that the instance/param preview surfaces.
    assert "32768" in result["warnings"][0] and str(chosen) in result["warnings"][0]


def test_context_that_already_fits_is_left_alone(tmp_path):
    params = _params(tmp_path, ctx_size=8192)
    result = prepare_launch_params(
        params,
        devices=[{"memory_free_mb": 7816}],
        estimator=_linear_estimator(5.2, 0.00001),
        model_probe=_probe,
    )
    assert result["params"]["ctx_size"] == 8192
    assert result["params"] is not params
    assert result["ctx_fit"] is None
    assert result["warnings"] == []


def test_fit_off_auto_and_partial_layers_are_never_rewritten(tmp_path):
    for override in ({"fit": "off"}, {"n_gpu_layers": "-1"}, {"n_gpu_layers": "auto"}, {"n_gpu_layers": "20"}):
        params = _params(tmp_path, ctx_size=32768, **override)
        result = prepare_launch_params(
            params,
            devices=[{"memory_free_mb": 7816}],
            estimator=_linear_estimator(99.0, 1.0),
            model_probe=_probe,
        )
        assert result["ctx_fit"] is None, override
        assert result["warnings"] == [], override
        assert result["params"]["ctx_size"] == 32768, override
        assert result["params"]["n_gpu_layers"] == override.get("n_gpu_layers", "99")


def test_unreadable_gpu_or_model_means_no_guess(tmp_path):
    params = _params(tmp_path)
    estimator = _linear_estimator(99.0, 1.0)
    no_gpu = prepare_launch_params(
        params, devices=[], estimator=estimator, model_probe=_probe
    )
    assert no_gpu["ctx_fit"] is None
    no_probe = prepare_launch_params(
        params, devices=[{"memory_free_mb": 7816}], estimator=estimator, model_probe=lambda *a, **k: None
    )
    assert no_probe["ctx_fit"] is None
    no_estimate = prepare_launch_params(
        params,
        devices=[{"memory_free_mb": 7816}],
        estimator=lambda *a, **k: {"probed": False},
        model_probe=_probe,
    )
    assert no_estimate["ctx_fit"] is None
    params.pop("model")
    missing = prepare_launch_params(
        params, devices=[{"memory_free_mb": 7816}], estimator=estimator, model_probe=_probe
    )
    assert missing["ctx_fit"] is None


def test_when_even_fit_ctx_cannot_fit_all_layers_it_falls_back_with_a_clear_warning(tmp_path):
    params = _params(tmp_path, ctx_size=32768)
    result = prepare_launch_params(
        params,
        devices=[{"memory_free_mb": 7816}],
        estimator=_linear_estimator(7.0, 0.0001),
        model_probe=_probe,
    )
    effective = result["params"]
    ctx_fit = result["ctx_fit"]
    # Never silently run a too-small context on CPU: drop the explicit -ngl so
    # llama.cpp's own layer fitter can take over, and say so.
    assert ctx_fit is not None
    assert ctx_fit["fallback_auto_layers"] is True
    assert ctx_fit["adjusted"] is False
    assert effective["n_gpu_layers"] == "-1"
    assert effective["ctx_size"] == 32768
    assert "falling back" in result["warnings"][0].lower()
    assert "-ngl omitted" in result["warnings"][0]


def test_auto_context_with_explicit_all_layers_is_pinned_to_the_fitting_ceiling(tmp_path):
    params = _params(tmp_path, ctx_size=0)
    result = prepare_launch_params(
        params,
        devices=[{"memory_free_mb": 7816}],
        estimator=_linear_estimator(5.2, 0.00004),
        model_probe=_probe,
    )
    ctx_fit = result["ctx_fit"]
    assert ctx_fit is not None and ctx_fit["adjusted"] is True
    assert ctx_fit["requested_ctx"] == 0
    chosen = result["params"]["ctx_size"]
    assert chosen == ctx_fit["effective_ctx"]
    assert 4096 <= chosen < 262144
    budget_gib = (7816 - 1024 - SAFETY_RESERVE_MIB) / 1024.0
    assert 5.2 + 0.00004 * chosen <= budget_gib + 0.001
    assert 5.2 + 0.00004 * (chosen + 512) > budget_gib
    assert "auto" in result["warnings"][0]


def test_estimate_launch_vram_forwards_offload_and_moe_switches(tmp_path):
    captured: dict = {}

    def estimator(model, **kwargs):
        captured.update(kwargs)
        return {"probed": True, "gpu_gib": 1.0}

    params = _params(
        tmp_path,
        kv_offload=False,
        mmproj_offload=False,
        cpu_moe=True,
        n_cpu_moe="4",
    )
    estimate_launch_vram(params, ctx_size=8192, estimator=estimator)
    assert captured["kv_offload"] is False
    assert captured["mmproj_offload"] is False
    assert captured["cpu_moe"] is True
    assert captured["n_cpu_moe"] == 4

    captured.clear()
    estimate_launch_vram(_params(tmp_path), ctx_size=8192, estimator=estimator)
    assert captured["kv_offload"] is True
    assert captured["mmproj_offload"] is True
    assert captured["cpu_moe"] is False
    assert captured["n_cpu_moe"] == 0


def test_kv_offload_false_keeps_the_requested_context_that_kv_on_gpu_would_shrink(tmp_path):
    """The audit's 32768-ctx case: --no-kv-offload must not be cut to a tiny ctx."""
    params = _params(tmp_path, ctx_size=32768, cache_type_k="f16", cache_type_v="f16")
    # 32 blocks × 4 KV heads × 256 dims × f16 K/V -> 4 GiB KV at ctx=32768.
    model = write_gguf(
        Path(params["model"]),
        kvs=[
            kv_str("general.architecture", "qwen35"),
            kv_u32("qwen35.context_length", 262144),
            kv_u32("qwen35.block_count", 32),
            kv_u32("qwen35.embedding_length", 2048),
            kv_u32("qwen35.attention.head_count", 32),
            kv_u32("qwen35.attention.head_count_kv", 4),
            kv_u32("qwen35.attention.key_length", 256),
            kv_u32("qwen35.attention.value_length", 256),
        ],
        tensors=[tensor("blk.0.attn_q.weight")],
    )
    assert model.is_file()
    devices = [{"memory_free_mb": 3888}]

    with_kv_on_gpu = prepare_launch_params(params, devices=devices)
    assert with_kv_on_gpu["ctx_fit"] is not None
    assert with_kv_on_gpu["ctx_fit"]["adjusted"] is True
    assert with_kv_on_gpu["params"]["ctx_size"] < 32768

    kv_on_cpu = prepare_launch_params({**params, "kv_offload": False}, devices=devices)
    assert kv_on_cpu["ctx_fit"] is None
    assert kv_on_cpu["warnings"] == []
    assert kv_on_cpu["params"]["ctx_size"] == 32768

    explicit_true = prepare_launch_params({**params, "kv_offload": True}, devices=devices)
    assert explicit_true["params"]["ctx_size"] == with_kv_on_gpu["params"]["ctx_size"]
