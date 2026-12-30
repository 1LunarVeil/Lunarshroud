"""On-demand model residency: reuse, LRU eviction, idle unload, VRAM refusal.

The behaviour mirrors llama.cpp's router (`--models-max`, `--sleep-idle-seconds`) with
the launcher's own ProcessManager. These tests pin the *decisions* — what gets started,
what gets stopped, and what is refused — because those are what a user notices when a
second model request evicts the model they were chatting with.
"""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import config
import pytest
from core import model_residency
from core.process_manager import InstanceStatus
from gguf_fixtures import kv_str, kv_u32, tensor, write_gguf


@pytest.fixture(autouse=True)
def clean_state():
    model_residency.reset_for_tests()
    yield
    model_residency.reset_for_tests()


def _instance(instance_id="i1", status=InstanceStatus.RUNNING, name="m", **params):
    # `model_path` is a derived property on the real `Instance` (from `params["model"]`),
    # not a field — a fake that stored it as an attribute would pass while the real
    # object matched nothing.
    inst = SimpleNamespace(
        id=instance_id,
        name=name,
        status=status,
        host="127.0.0.1",
        port=18081,
        params=params,
        error_message="",
        is_serving_model=True,
    )
    inst.model_path = str(params.get("model", "") or "")
    return inst


class _Manager:
    def __init__(self, instances=None):
        self.instances = {inst.id: inst for inst in instances or []}
        self.started: list[dict] = []
        self.stopped: list[str] = []
        self.removed: list[str] = []
        self._next = 1

    def list_instances(self):
        return list(self.instances.values())

    def get_instance(self, instance_id):
        return self.instances.get(instance_id)

    def stop_instance(self, instance_id, force=False):
        inst = self.instances[instance_id]
        inst.status = InstanceStatus.STOPPED
        self.stopped.append(instance_id)
        return inst

    def remove_instance(self, instance_id):
        self.removed.append(instance_id)
        self.instances.pop(instance_id, None)
        return True

    def start_instance(self, params, **kwargs):
        inst = _instance(
            instance_id=f"new-{self._next}",
            name=str(params.get("model", "")).rsplit("/", 1)[-1],
            **params,
        )
        self._next += 1
        self.instances[inst.id] = inst
        self.started.append({"params": dict(params), **kwargs})
        return inst


@pytest.fixture
def manager(monkeypatch):
    instance = _Manager()
    monkeypatch.setattr(model_residency, "_process_manager_for_tests", lambda: instance, raising=False)
    # `_alive` / `_start` import the module lazily; patch the module function it calls.
    from core import process_manager

    monkeypatch.setattr(process_manager, "get_process_manager", lambda: instance)
    monkeypatch.setattr(model_residency, "_runtime_for_load", lambda: (None, None, "C:/llama/llama-server.exe"))
    monkeypatch.setattr(model_residency, "_wait_for_ready", lambda inst, timeout: None)
    monkeypatch.setattr(model_residency, "_estimate_gib", lambda params: None)
    monkeypatch.setattr(model_residency, "_launch_params", lambda path: {"model": path, "ctx_size": 4096})
    return instance


def _settings(monkeypatch, **overrides):
    merged = {**config.DEFAULT_CONFIG, **overrides}
    monkeypatch.setattr(config, "_config", merged, raising=False)
    monkeypatch.setattr(config, "get_config", lambda *a, **k: dict(merged), raising=False)


def test_a_running_model_is_reused_and_never_stopped(monkeypatch, manager):
    running = _instance(model="D:/models/a.gguf")
    manager.instances = {running.id: running}
    monkeypatch.setattr(model_residency, "resolve_model_path", lambda hint: "D:/models/a.gguf")

    handle = model_residency.acquire("a.gguf")

    assert handle.owned is False
    assert manager.started == []
    model_residency._release(handle)
    assert manager.stopped == []


def test_a_model_not_running_is_started_with_defaults(monkeypatch, manager):
    monkeypatch.setattr(model_residency, "resolve_model_path", lambda hint: "D:/models/b.gguf")

    handle = model_residency.acquire("b.gguf")

    assert handle.owned is True
    assert len(manager.started) == 1
    assert manager.started[0]["params"]["model"] == "D:/models/b.gguf"
    assert handle.instance_id in manager.instances


def test_launcher_owned_keys_are_stripped_from_stored_defaults(monkeypatch):
    """A remembered `port`/`api_key` must not reach a residency launch.

    Same rule as the parameter editor (`LAUNCHER_OWNED_KEYS`): the launcher owns the
    port allocator and the instance key. A stored default carrying `port: 8080` would
    otherwise pin the port for every on-demand load.
    """
    _settings(monkeypatch)
    monkeypatch.setattr(
        "core.config_resolver.resolve_model_defaults",
        lambda path: {"params": {"ctx_size": 4096, "port": 8080, "api_key": "leak", "host": "0.0.0.0"}},
    )

    params = model_residency._launch_params("D:/models/c.gguf")

    assert params == {"ctx_size": 4096, "model": "D:/models/c.gguf"}


def test_lru_eviction_stops_the_least_recently_used_resident(monkeypatch, manager):
    monkeypatch.setattr(model_residency, "resolve_model_path", lambda hint: f"D:/models/{hint}")
    _settings(monkeypatch, resident_max=1)

    first = model_residency.acquire("a.gguf")
    model_residency.touch(first.instance_id)
    # Make the first resident look old; the second must win the LRU comparison.
    with model_residency._LOCK:
        model_residency._HANDLES[model_residency._norm("D:/models/a.gguf")].last_used -= 3600

    second = model_residency.acquire("b.gguf")

    assert manager.stopped == [first.instance_id]
    assert second.instance_id in manager.instances


def test_a_busy_resident_is_never_evicted(monkeypatch, manager):
    monkeypatch.setattr(model_residency, "resolve_model_path", lambda hint: f"D:/models/{hint}")
    _settings(monkeypatch, resident_max=1)

    first = model_residency.acquire("a.gguf")
    model_residency.begin_use(first.instance_id)

    with pytest.raises(model_residency.ResidencyError, match="in use"):
        model_residency.acquire("b.gguf")

    assert manager.stopped == []
    model_residency.end_use(first.instance_id)


def test_idle_unload_stops_an_unused_owned_resident(monkeypatch, manager):
    monkeypatch.setattr(model_residency, "resolve_model_path", lambda hint: "D:/models/a.gguf")
    _settings(monkeypatch, resident_idle_seconds=60)

    handle = model_residency.acquire("a.gguf")
    with model_residency._LOCK:
        model_residency._HANDLES[model_residency._norm("D:/models/a.gguf")].last_used -= 3600

    released = model_residency.release_idle()

    assert released == 1
    assert manager.stopped == [handle.instance_id]


def test_idle_unload_leaves_a_busy_resident_alone(monkeypatch, manager):
    monkeypatch.setattr(model_residency, "resolve_model_path", lambda hint: "D:/models/a.gguf")
    _settings(monkeypatch, resident_idle_seconds=60)

    handle = model_residency.acquire("a.gguf")
    model_residency.begin_use(handle.instance_id)
    with model_residency._LOCK:
        model_residency._HANDLES[model_residency._norm("D:/models/a.gguf")].last_used -= 3600

    assert model_residency.release_idle() == 0
    assert manager.stopped == []
    model_residency.end_use(handle.instance_id)


def test_idle_unload_is_disabled_by_zero(monkeypatch, manager):
    monkeypatch.setattr(model_residency, "resolve_model_path", lambda hint: "D:/models/a.gguf")
    _settings(monkeypatch, resident_idle_seconds=0)

    model_residency.acquire("a.gguf")
    with model_residency._LOCK:
        model_residency._HANDLES[model_residency._norm("D:/models/a.gguf")].last_used -= 10**6

    assert model_residency.release_idle() == 0


def test_resident_max_zero_disables_on_demand_loading(monkeypatch, manager):
    monkeypatch.setattr(model_residency, "resolve_model_path", lambda hint: "D:/models/a.gguf")
    _settings(monkeypatch, resident_max=0)

    with pytest.raises(model_residency.ResidencyError, match="on-demand model loading is off"):
        model_residency.acquire("a.gguf")
    assert manager.started == []


def test_hot_handle_is_reused_when_resident_max_is_zero(monkeypatch, manager):
    """Lowering resident_max to 0 disables new loads, not already-loaded models."""
    path = "D:/models/a.gguf"
    running = _instance(model=path)
    manager.instances = {running.id: running}
    monkeypatch.setattr(model_residency, "resolve_model_path", lambda hint: path)
    _settings(monkeypatch, resident_max=0)
    key = model_residency._norm(path)
    with model_residency._LOCK:
        model_residency._HANDLES[key] = model_residency.ResidencyHandle(
            instance_id=running.id, model_path=path, owned=True, name="a"
        )

    handle = model_residency.acquire("a.gguf")

    assert handle.instance_id == running.id
    assert manager.started == []


def test_running_instance_is_reused_when_resident_max_is_zero(monkeypatch, manager):
    """A manually started model already serving this path stays reusable."""
    path = "D:/models/a.gguf"
    running = _instance(model=path)
    manager.instances = {running.id: running}
    monkeypatch.setattr(model_residency, "resolve_model_path", lambda hint: path)
    _settings(monkeypatch, resident_max=0)

    handle = model_residency.acquire("a.gguf")

    assert handle.instance_id == running.id
    assert handle.owned is False
    assert manager.started == []
    assert model_residency._HANDLES[model_residency._norm(path)].instance_id == running.id


def test_too_little_vram_is_refused_rather_than_started(monkeypatch, manager):
    """The estimate is a ±10% figure, so it must not *silently* block; it must refuse
    with a readable reason before anything is spawned (an OOM later is a dead chat)."""
    monkeypatch.setattr(model_residency, "resolve_model_path", lambda hint: "D:/models/big.gguf")
    monkeypatch.setattr(model_residency, "_estimate_gib", lambda params: 20.0)
    monkeypatch.setattr(model_residency, "_free_vram_gib", lambda: 8.0)
    _settings(monkeypatch, resident_vram_headroom_gib=1.0)

    with pytest.raises(model_residency.ResidencyError, match="not enough GPU memory"):
        model_residency.acquire("big.gguf")
    assert manager.started == []


def test_vram_refusal_evicts_idle_residents_first(monkeypatch, manager):
    monkeypatch.setattr(model_residency, "resolve_model_path", lambda hint: f"D:/models/{hint}")
    _settings(monkeypatch, resident_max=2, resident_vram_headroom_gib=1.0)
    first = model_residency.acquire("small.gguf")

    monkeypatch.setattr(model_residency, "_estimate_gib", lambda params: 20.0)
    # Refuse while the idle resident still holds memory; allow after it is stopped.
    monkeypatch.setattr(
        model_residency,
        "_free_vram_gib",
        lambda: 8.0 if first.instance_id in manager.instances else 32.0,
    )

    handle = model_residency.acquire("big.gguf")

    assert manager.stopped == [first.instance_id]
    assert handle.instance_id in manager.instances


def test_status_reports_owned_and_active(monkeypatch, manager):
    monkeypatch.setattr(model_residency, "resolve_model_path", lambda hint: "D:/models/a.gguf")

    handle = model_residency.acquire("a.gguf")
    model_residency.begin_use(handle.instance_id)

    row = model_residency.status()[0]
    assert row["owned"] is True
    assert row["active"] == 1
    assert row["instance_id"] == handle.instance_id
    model_residency.end_use(handle.instance_id)


def test_a_dead_resident_is_loaded_again(monkeypatch, manager):
    """A crashed/killed instance must not be handed out as if it were alive."""
    monkeypatch.setattr(model_residency, "resolve_model_path", lambda hint: "D:/models/a.gguf")

    first = model_residency.acquire("a.gguf")
    manager.instances[first.instance_id].status = InstanceStatus.STOPPED

    second = model_residency.acquire("a.gguf")

    assert second.instance_id != first.instance_id
    assert len(manager.started) == 2


# ========== VRAM precheck respects fit and the real memory.free ==========


@pytest.fixture
def fit_manager(monkeypatch):
    """Like `manager`, but leaves `_estimate_gib` and the free-memory reader real."""
    instance = _Manager()
    from core import process_manager

    monkeypatch.setattr(process_manager, "get_process_manager", lambda: instance)
    monkeypatch.setattr(model_residency, "_runtime_for_load", lambda: (None, None, "C:/llama/llama-server.exe"))
    monkeypatch.setattr(model_residency, "_wait_for_ready", lambda inst, timeout: None)
    return instance


def _fit_model(tmp_path):
    """A tiny valid GGUF whose metadata gives a ~4.63 GiB all-layer estimate at 262144."""
    return write_gguf(
        tmp_path / "fit.gguf",
        kvs=[
            kv_str("general.architecture", "qwen35"),
            kv_u32("qwen35.context_length", 262144),
            kv_u32("qwen35.block_count", 8),
            kv_u32("qwen35.embedding_length", 512),
            kv_u32("qwen35.attention.head_count", 8),
            kv_u32("qwen35.attention.head_count_kv", 8),
            kv_u32("qwen35.attention.key_length", 64),
            kv_u32("qwen35.attention.value_length", 64),
        ],
        tensors=[tensor("blk.0.attn_q.weight")],
    )


def _fit_params(model, **overrides):
    params = {
        "model": str(model),
        "n_gpu_layers": "99",
        "fit": "on",
        "fit_target": "1024",
        "fit_ctx": "4096",
        "ctx_size": 262144,
        "cache_type_k": "f16",
        "cache_type_v": "f16",
        "parallel": 1,
        "mmproj_offload": True,
    }
    params.update(overrides)
    return params


def _devices_with_free(free_mib: int):
    return lambda: [{"memory_total_mb": 8151, "memory_used_mb": 0, "memory_free_mb": free_mib}]


@pytest.mark.parametrize("layers", ["99", "-1"])
def test_fit_on_all_layers_and_auto_layers_are_not_refused_using_pre_fit_estimate(
    monkeypatch, fit_manager, tmp_path, layers
):
    """99 and -1 are both fitted by gpu_fit/the engine; the precheck must not
    refuse them with the un-fitted 100%-layer estimate or the huge stored ctx."""
    model = _fit_model(tmp_path)
    params = _fit_params(model, n_gpu_layers=layers)
    monkeypatch.setattr(model_residency, "_launch_params", lambda path, p=params: dict(p))
    monkeypatch.setattr(model_residency, "resolve_model_path", lambda hint, m=model: str(m))
    monkeypatch.setattr(model_residency, "_gpu_devices", _devices_with_free(1900))

    handle = model_residency.acquire("fit.gguf")

    assert handle.owned is True
    started = fit_manager.started[-1]["params"]
    # The stored params are passed through untouched; start_instance does the
    # authoritative fit and attaches its warnings to the instance.
    assert started["ctx_size"] == 262144
    assert started["n_gpu_layers"] == layers


def test_fit_on_refuses_only_when_even_the_minimum_context_cannot_hold_all_layers(
    monkeypatch, fit_manager, tmp_path
):
    model = _fit_model(tmp_path)
    params = _fit_params(model)
    monkeypatch.setattr(model_residency, "_launch_params", lambda path: dict(params))
    monkeypatch.setattr(model_residency, "resolve_model_path", lambda hint: str(model))
    monkeypatch.setattr(model_residency, "_gpu_devices", _devices_with_free(1330))

    with pytest.raises(model_residency.ResidencyError) as excinfo:
        model_residency.acquire("fit.gguf")

    message = str(excinfo.value)
    assert "not enough GPU memory" in message
    assert "ctx=4096" in message
    assert fit_manager.started == []


def test_fit_off_still_refuses_an_unfitted_all_layer_request(monkeypatch, fit_manager, tmp_path):
    model = _fit_model(tmp_path)
    params = _fit_params(model, fit="off")
    monkeypatch.setattr(model_residency, "_launch_params", lambda path: dict(params))
    monkeypatch.setattr(model_residency, "resolve_model_path", lambda hint: str(model))
    monkeypatch.setattr(model_residency, "_gpu_devices", _devices_with_free(1900))

    with pytest.raises(model_residency.ResidencyError, match="not enough GPU memory"):
        model_residency.acquire("fit.gguf")
    assert fit_manager.started == []


def test_estimate_gib_forwards_offload_and_moe_switches(monkeypatch):
    import core.vram_estimate as vram_estimate

    captured: dict = {}

    def fake_estimate(model, **kwargs):
        captured.update(kwargs)
        return {"probed": True, "gpu_gib": 1.0}

    monkeypatch.setattr(vram_estimate, "estimate_for_model", fake_estimate)
    estimate = model_residency._estimate_gib(
        {
            "model": "D:/models/m.gguf",
            "ctx_size": 8192,
            "n_gpu_layers": "99",
            "kv_offload": False,
            "cpu_moe": True,
            "n_cpu_moe": 5,
            "mmproj": "D:/models/mmproj.gguf",
            "mmproj_offload": False,
        }
    )

    assert estimate == 1.0
    assert captured["kv_offload"] is False
    assert captured["cpu_moe"] is True
    assert captured["n_cpu_moe"] == 5
    assert captured["mmproj_path"] == "D:/models/mmproj.gguf"
    assert captured["mmproj_offload"] is False


def test_free_vram_prefers_driver_memory_free(monkeypatch):
    # Measured on the 8 GB RTX 5060: total-used said 8063 MiB while memory.free was 7812.
    monkeypatch.setattr(
        model_residency,
        "_gpu_devices",
        lambda: [
            {
                "memory_total_mb": 8151,
                "memory_used_mb": 88,
                "memory_free_mb": 7812,
            }
        ],
    )
    assert model_residency._free_vram_gib() == pytest.approx(7812 / 1024.0)

    monkeypatch.setattr(
        model_residency,
        "_gpu_devices",
        lambda: [{"memory_total_mb": 8151, "memory_used_mb": 88}],
    )
    assert model_residency._free_vram_gib() == pytest.approx((8151 - 88) / 1024.0)
    monkeypatch.setattr(model_residency, "_gpu_devices", lambda: None)
    assert model_residency._free_vram_gib() is None


# ========== Lock scope: slow cold loads must not block hot/running models ==========


@pytest.fixture
def threaded_manager(monkeypatch):
    instance = _Manager()
    from core import process_manager

    monkeypatch.setattr(process_manager, "get_process_manager", lambda: instance)
    monkeypatch.setattr(model_residency, "_runtime_for_load", lambda: (None, None, "C:/llama/llama-server.exe"))
    monkeypatch.setattr(
        model_residency,
        "_runtime_for_model",
        lambda model_path=None: (None, None, "C:/llama/llama-server.exe"),
    )
    monkeypatch.setattr(model_residency, "_gpu_devices", lambda: None)
    return instance


def _slow_load_hooks(monkeypatch, manager, hot_instance_id: str | None = None):
    entered = threading.Event()
    release = threading.Event()

    def slow_wait(inst, timeout):
        if hot_instance_id is not None and inst.id == hot_instance_id:
            return
        entered.set()
        assert release.wait(timeout=5), "slow-load test release event was never set"
        inst.status = InstanceStatus.RUNNING

    monkeypatch.setattr(model_residency, "_wait_for_ready", slow_wait)
    monkeypatch.setattr(model_residency, "_launch_params", lambda path: {"model": path, "ctx_size": 4096})
    monkeypatch.setattr(
        model_residency,
        "resolve_model_path",
        lambda hint: {
            "hot.gguf": "D:/models/hot.gguf",
            "manual.gguf": "D:/models/manual.gguf",
            "slow.gguf": "D:/models/slow.gguf",
        }[hint],
    )
    return entered, release


def _start_slow_loader(entered, results):
    def load():
        try:
            results["slow"] = model_residency.acquire("slow.gguf")
        except BaseException as exc:  # noqa: BLE001 - surfaced by the assertion
            results["error"] = exc

    thread = threading.Thread(target=load, daemon=True)
    thread.start()
    assert entered.wait(timeout=2), "slow load never entered its wait"
    return thread


def test_hot_model_hit_is_not_blocked_by_an_unrelated_slow_load(
    monkeypatch, threaded_manager
):
    """A cached warm resident must return immediately while another model loads."""
    hot_path = "D:/models/hot.gguf"
    hot_inst = _instance(instance_id="hot-1", model=hot_path, name="hot")
    threaded_manager.instances[hot_inst.id] = hot_inst
    hot_key = model_residency._norm(hot_path)
    with model_residency._LOCK:
        model_residency._HANDLES[hot_key] = model_residency.ResidencyHandle(
            instance_id=hot_inst.id, model_path=hot_path, owned=False, name="hot"
        )
    entered, release = _slow_load_hooks(monkeypatch, threaded_manager, hot_inst.id)
    results: dict = {}
    slow_thread = _start_slow_loader(entered, results)
    try:
        started_at = time.monotonic()
        handle = model_residency.acquire("hot.gguf")
        elapsed = time.monotonic() - started_at
        assert handle.instance_id == hot_inst.id
        assert elapsed < 1.0, f"hot model hit waited {elapsed:.2f}s for an unrelated load"
        assert slow_thread.is_alive()
    finally:
        release.set()
        slow_thread.join(timeout=5)
    assert not slow_thread.is_alive()
    assert "error" not in results
    assert len(threaded_manager.started) == 1


def test_running_instance_resolution_is_not_blocked_by_an_unrelated_slow_load(
    monkeypatch, threaded_manager
):
    """A manually started model is resolved from the process list without the load lock."""
    manual_path = "D:/models/manual.gguf"
    manual = _instance(instance_id="manual-1", model=manual_path, name="manual")
    threaded_manager.instances[manual.id] = manual
    entered, release = _slow_load_hooks(monkeypatch, threaded_manager, manual.id)
    results: dict = {}
    slow_thread = _start_slow_loader(entered, results)
    try:
        started_at = time.monotonic()
        handle = model_residency.acquire("manual.gguf")
        elapsed = time.monotonic() - started_at
        assert handle.instance_id == manual.id
        assert handle.owned is False
        assert elapsed < 1.0, f"manual instance lookup waited {elapsed:.2f}s for a cold load"
        assert slow_thread.is_alive()
    finally:
        release.set()
        slow_thread.join(timeout=5)
    assert not slow_thread.is_alive()
    assert "error" not in results


def test_concurrent_requests_for_the_same_model_spawn_only_once(
    monkeypatch, threaded_manager
):
    """Shrinking the hot path must not turn one cold model into two processes."""
    entered, release = _slow_load_hooks(monkeypatch, threaded_manager)
    results: list = []
    errors: list = []

    def load():
        try:
            results.append(model_residency.acquire("slow.gguf"))
        except BaseException as exc:  # noqa: BLE001 - surfaced by the assertion
            errors.append(exc)

    threads = [threading.Thread(target=load, daemon=True) for _ in range(2)]
    for thread in threads:
        thread.start()
    assert entered.wait(timeout=2)
    time.sleep(0.1)
    assert len(threaded_manager.started) == 1
    release.set()
    for thread in threads:
        thread.join(timeout=5)
        assert not thread.is_alive()
    assert not errors
    assert len(threaded_manager.started) == 1
    assert len(results) == 2
    assert results[0].instance_id == results[1].instance_id


# ========== Readiness wait follows the configured startup_timeout ==========


def test_start_readiness_wait_uses_configured_startup_timeout(monkeypatch, threaded_manager):
    _settings(monkeypatch, startup_timeout=2)
    captured: dict = {}

    def fake_wait(inst, timeout):
        captured["timeout"] = timeout
        inst.status = InstanceStatus.RUNNING

    monkeypatch.setattr(model_residency, "_wait_for_ready", fake_wait)
    monkeypatch.setattr(model_residency, "_launch_params", lambda path: {"model": path, "ctx_size": 4096})
    monkeypatch.setattr(model_residency, "resolve_model_path", lambda hint: "D:/models/a.gguf")

    model_residency.acquire("a.gguf")

    assert captured["timeout"] == 2.0


def test_startup_timeout_falls_back_to_config_default(monkeypatch):
    _settings(monkeypatch)
    assert model_residency._startup_timeout_seconds() == float(config.DEFAULT_CONFIG["startup_timeout"])


def test_readiness_wait_times_out_at_configured_startup_timeout(monkeypatch, threaded_manager):
    """The wait ends after the configured timeout, not after the old hard-coded 300s."""
    _settings(monkeypatch, startup_timeout=1)
    monkeypatch.setattr(model_residency, "resolve_model_path", lambda hint: "D:/models/slow.gguf")
    monkeypatch.setattr(model_residency, "_launch_params", lambda path: {"model": path, "ctx_size": 4096})
    original_start = threaded_manager.start_instance

    def start_starting(params, **kwargs):
        inst = original_start(params, **kwargs)
        inst.status = InstanceStatus.STARTING
        return inst

    monkeypatch.setattr(threaded_manager, "start_instance", start_starting)
    started_at = time.monotonic()
    with pytest.raises(model_residency.ResidencyError, match="within 1 seconds"):
        model_residency.acquire("slow.gguf")
    elapsed = time.monotonic() - started_at

    assert elapsed < 3.0, f"readiness wait took {elapsed:.2f}s for startup_timeout=1"
    assert len(threaded_manager.started) == 1
    assert len(threaded_manager.stopped) == 1
