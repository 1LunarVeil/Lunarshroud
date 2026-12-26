"""Stage A A2 tests: BP-04 shutdown reaping, BP-05 residency ledger, BP-06 monitor race, native tools isolation."""
from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import config as app_config
import pytest
from core import model_residency, process_manager
from core.param_builder import build_argv
from core.param_schema import get_default_params
from core.process_manager import InstanceStatus, ProcessManager, declared_read_only_tools
from core.server_probe import MIN_COMPLETE_OPTIONS, build_probe_from_text


@pytest.fixture(autouse=True)
def clean_residency():
    model_residency.reset_for_tests()
    yield
    model_residency.reset_for_tests()


class _FakeProc:
    def __init__(self, alive: bool = True):
        self.alive = alive

    def poll(self):
        return None if self.alive else 0


class _FakeResidentManager:
    def __init__(self, inst):
        self.inst = inst
        self.stop_mode = "ok"
        self.removed: list[str] = []

    def get_instance(self, instance_id):
        return self.inst if instance_id == self.inst.id else None

    def stop_instance(self, instance_id, force=False):
        if self.stop_mode == "raise":
            raise RuntimeError("stop blew up")
        if self.stop_mode == "stuck":
            self.inst.status = InstanceStatus.FAILED
            self.inst.process = _FakeProc(alive=True)
            return self.inst
        self.inst.status = InstanceStatus.STOPPED
        if getattr(self.inst, "process", None) is not None:
            self.inst.process.alive = False
        return self.inst

    def remove_instance(self, instance_id):
        self.removed.append(instance_id)
        return True


def _seed_handle(manager: _FakeResidentManager) -> model_residency.ResidencyHandle:

    key = model_residency._norm("D:/models/res.gguf")
    handle = model_residency.ResidencyHandle(
        instance_id=manager.inst.id, model_path="D:/models/res.gguf", owned=True, name="res"
    )
    handle.last_used -= 3600
    with model_residency._LOCK:
        model_residency._HANDLES[key] = handle
    return handle


def test_bp05_failed_stop_keeps_residency_ledger_and_reports_no_release(monkeypatch):
    monkeypatch.setattr(
        model_residency, "_settings", lambda *a, **kw: None, raising=False
    )
    from core import process_manager as pm_mod

    for mode in ("raise", "stuck"):
        model_residency.reset_for_tests()
        inst = SimpleNamespace(id=f"i-{mode}", status=InstanceStatus.RUNNING, process=_FakeProc(alive=True))
        mgr = _FakeResidentManager(inst)
        mgr.stop_mode = mode
        monkeypatch.setattr(pm_mod, "get_process_manager", lambda m=mgr: m)

        _seed_handle(mgr)
        key = model_residency._norm("D:/models/res.gguf")

        assert model_residency._evict_one_idle() is False
        assert key in model_residency._HANDLES, f"ledger dropped after stop failure ({mode})"
        assert model_residency.release_idle(max_idle=1) == 0
        assert key in model_residency._HANDLES
        assert mgr.removed == []

        # Once stop really succeeds, ledger entry is released and counted
        mgr.stop_mode = "ok"
        assert model_residency.release_idle(max_idle=1) == 1
        assert key not in model_residency._HANDLES
        assert mgr.removed == [inst.id]


def _monitor_instance_fixture(status=InstanceStatus.STARTING):
    pm = ProcessManager()
    inst = SimpleNamespace(
        id="inst-mon",
        status=status,
        process=_FakeProc(alive=True),
        host="127.0.0.1",
        port=18991,
        server_path="C:/fake/llama-server.exe",
        ready_at=None,
        warnings=[],
        _stop_event=threading.Event(),
        _operation_lock=threading.RLock(),
    )
    terminated: list[str] = []
    pm._terminate_process_tree = lambda i, force=False: terminated.append(i.id)  # type: ignore[method-assign]
    pm._append_log = lambda *a, **kw: None  # type: ignore[method-assign]
    pm._notify_status = lambda *a, **kw: None  # type: ignore[method-assign]
    return pm, inst, terminated


def test_bp06_monitor_rechecks_stop_event_and_status_after_probe(monkeypatch):
    monkeypatch.setattr(
        process_manager,
        "get_config",
        lambda: {"startup_timeout": 5, "health_check_interval_ms": 10},
    )
    monkeypatch.setattr(process_manager, "describe_probe_failure", lambda inst: "")

    for final_status, set_event in (
        (InstanceStatus.STOPPING, True),
        (InstanceStatus.STOPPED, False),
        (InstanceStatus.FAILED, False),
    ):
        pm, inst, terminated = _monitor_instance_fixture()
        probe_entered = threading.Event()
        release_probe = threading.Event()

        def blocking_probe(_inst, _entered=probe_entered, _release=release_probe):
            _entered.set()
            _release.wait(timeout=3)
            return True

        pm._probe_health = blocking_probe  # type: ignore[method-assign]
        worker = threading.Thread(target=pm._monitor_instance, args=(inst,), daemon=True)
        worker.start()
        assert probe_entered.wait(timeout=2)
        # Concurrent stop lands while health probe is still in flight
        inst.status = final_status
        if set_event:
            inst._stop_event.set()
        release_probe.set()
        worker.join(timeout=3)

        assert not worker.is_alive()
        assert inst.status == final_status, f"status overwritten to {inst.status}"
        assert inst.ready_at is None


def test_bp04_shutdown_reaps_failed_instance_with_live_process(monkeypatch, tmp_path):
    import main as backend_main

    inst_running = SimpleNamespace(id="i-run", status=InstanceStatus.RUNNING, process=_FakeProc(alive=True))
    inst_failed_live = SimpleNamespace(id="i-fail-live", status=InstanceStatus.FAILED, process=_FakeProc(alive=True))
    inst_failed_dead = SimpleNamespace(id="i-fail-dead", status=InstanceStatus.FAILED, process=_FakeProc(alive=False))
    inst_none_status = SimpleNamespace(id="i-none", status=None, process=None)
    instances = [inst_running, inst_failed_live, inst_failed_dead, inst_none_status]
    stopped: list[str] = []

    class _Manager:
        def list_instances(self):
            return list(instances)

        def stop_instance(self, inst_id, force=False):
            stopped.append(inst_id)
            for item in instances:
                if item.id == inst_id and item.process is not None:
                    item.process.alive = False

        def _terminate_process_tree(self, inst, force=True):
            if inst.process is not None:
                inst.process.alive = False

    monkeypatch.setattr(backend_main, "get_process_manager", lambda: _Manager())
    monkeypatch.setattr(backend_main.task_runner, "start", lambda: None)
    monkeypatch.setattr(backend_main.task_runner, "stop", lambda: None)
    monkeypatch.setattr(backend_main, "_warm_server_probe", lambda: None)
    monkeypatch.setattr(backend_main, "_adopt_legacy_runtime", lambda: None)

    async def exercise():
        async with backend_main.app.router.lifespan_context(backend_main.app):
            pass

    asyncio.run(exercise())
    assert "i-run" in stopped
    assert "i-fail-live" in stopped
    assert "i-fail-dead" not in stopped
    assert "i-none" not in stopped
    assert inst_failed_live.process.poll() == 0


# ---------------------------------------------------------------------------
# Native llama --tools / --agent isolation
# ---------------------------------------------------------------------------


def _probe_with_tools():
    lines = [
        f"--filler-{i} N                          filler (default: 0)"
        for i in range(MIN_COMPLETE_OPTIONS + 5)
    ]
    lines.append("--tools TOOLS                        native tools")
    lines.append("--agent                              agent mode")
    lines.append("-c N                                 ctx")
    return build_probe_from_text("llama-server.exe", "\n".join(lines) + "\n")


def test_native_tools_and_agent_are_isolated_by_default_and_pass_with_flag(monkeypatch):
    current_cfg = dict(app_config.DEFAULT_CONFIG)
    monkeypatch.setattr(app_config, "get_config", lambda *a, **kw: dict(current_cfg))

    assert current_cfg["native_llama_tools_enabled"] is False
    probe = _probe_with_tools()
    params = {
        **get_default_params(),
        "model": "D:/m.gguf",
        "tools": "all",
        "agent": True,
        "extra_args": "--tools read_file --agent --tools=exec_shell_command --no-agent -c 4096",
    }
    argv = build_argv(params, "llama-server.exe", probe=probe)
    for flag in ("--tools", "--agent", "--no-agent"):
        assert flag not in argv
    assert "read_file" not in argv  # separated --tools value removed too
    assert "exec_shell_command" not in argv
    assert argv[-2:] == ["-c", "4096"]  # extra_args non-tool tokens preserved at tail
    assert declared_read_only_tools(argv) == []

    # Default from schema / empty params also clean
    default_argv = build_argv({"model": "D:/m.gguf"}, "llama-server.exe", probe=probe)
    assert "--tools" not in default_argv and "--agent" not in default_argv

    # Opt-in True passes native flags through (with warning log)
    current_cfg["native_llama_tools_enabled"] = True
    open_argv = build_argv(params, "llama-server.exe", probe=probe)
    assert "--agent" in open_argv
    assert open_argv[open_argv.index("--tools") + 1] == "all"
    assert declared_read_only_tools(open_argv)


def test_native_llama_tools_enabled_config_validation():
    assert app_config.DEFAULT_CONFIG["native_llama_tools_enabled"] is False
    ok = app_config.validate_config({**app_config.DEFAULT_CONFIG, "native_llama_tools_enabled": True})
    assert ok["native_llama_tools_enabled"] is True
    for bad in ("false", 1, 0, None):
        with pytest.raises(ValueError):
            app_config.validate_config({**app_config.DEFAULT_CONFIG, "native_llama_tools_enabled": bad})
