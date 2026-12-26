"""On-demand model residency: reuse, LRU eviction, idle unload, VRAM refusal.

The behaviour mirrors llama.cpp's router (`--models-max`, `--sleep-idle-seconds`) with
the launcher's own ProcessManager. These tests pin the *decisions* — what gets started,
what gets stopped, and what is refused — because those are what a user notices when a
second model request evicts the model they were chatting with.
"""
from __future__ import annotations

from types import SimpleNamespace

import config
import pytest
from core import model_residency
from core.process_manager import InstanceStatus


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
