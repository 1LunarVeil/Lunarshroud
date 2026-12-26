"""Auto-assigned port retry behavior for launch-time bind races.

These tests model a real TOCTOU: the launcher probes a free port, then an
external listener owns it before the child binds.  Only an auto-assigned port
may move on to the next unreserved port; an explicit port must fail fast.
"""
from __future__ import annotations

import secrets
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient


def _free_port_window(size: int = 3, base: int = 24000) -> int:
    for start in range(base, 40000):
        held: list[socket.socket] = []
        try:
            for port in range(start, start + size):
                probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                held.append(probe)
                probe.bind(("127.0.0.1", port))
            return start
        except OSError:
            continue
        finally:
            for probe in held:
                probe.close()
    raise RuntimeError("could not find a free port window for the retry tests")


def _install_scripted_popen(monkeypatch, plans):
    """Install a deterministic Popen double and return its observations.

    Behaviors:
    * ``("bind_conflict",)`` binds a real external listener on the requested
      child port, prints llama-server's bind error, and exits non-zero.
    * ``("running",)`` prints a listening line and stays alive.
    * ``("blocking", delay)`` stays silent until stop terminates it (optionally
      sleeping in terminate while the caller still holds the operation lock).
    * ``("exit", lines, code)`` prints arbitrary output and exits.
    """
    import core.process_manager as process_manager

    created: list[object] = []
    external_sockets: list[socket.socket] = []
    remaining = list(plans)

    class Stream:
        def __init__(self, process, lines):
            self._process = process
            self._lines = lines
            self.closed = False

        def __iter__(self):
            if self._lines is None:
                self._process.done.wait(timeout=10)
                return iter(())
            return iter(self._lines)

        def close(self):
            self.closed = True

    class Process:
        def __init__(self, argv, **kwargs):
            self.argv = list(argv)
            self.kwargs = kwargs
            self.port = int(self.argv[self.argv.index("--port") + 1])
            self.pid = 9000 + len(created) + 1
            self.returncode = None
            self.terminate_calls = 0
            self.kill_calls = 0
            self.done = threading.Event()
            self._terminate_delay = 0.0
            behavior = remaining.pop(0)
            kind = behavior[0]
            if kind == "bind_conflict":
                holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                holder.bind(("127.0.0.1", self.port))
                holder.listen(1)
                external_sockets.append(holder)
                self.lines = [
                    "main: couldn't bind HTTP server socket, port "
                    f"{self.port}: address already in use\n"
                ]
                self.returncode = 1
            elif kind == "running":
                self.lines = [
                    f"main: server is listening on http://127.0.0.1:{self.port}\n"
                ]
            elif kind == "blocking":
                self.lines = None
                self._terminate_delay = float(behavior[1]) if len(behavior) > 1 else 0.0
            elif kind == "exit":
                self.lines = list(behavior[1])
                self.returncode = int(behavior[2])
            else:
                raise AssertionError(f"unknown scripted behavior: {behavior!r}")
            self.stdout = Stream(self, self.lines)
            created.append(self)

        def poll(self):
            return self.returncode

        def terminate(self):
            self.terminate_calls += 1
            if self._terminate_delay:
                time.sleep(self._terminate_delay)
            self.returncode = 0
            self.done.set()

        def kill(self):
            self.kill_calls += 1
            self.returncode = -9
            self.done.set()

        def wait(self, timeout=None):
            return self.returncode

    monkeypatch.setattr(process_manager.subprocess, "Popen", Process)
    return created, external_sockets


def _configure(monkeypatch, tmp_path, start: int, end: int):
    import core.process_manager as process_manager

    executable = tmp_path / "llama-server.exe"
    model = tmp_path / "model.gguf"
    executable.write_bytes(b"exe")
    model.write_bytes(b"model")
    monkeypatch.setattr(
        process_manager,
        "get_config",
        lambda: {
            "llama_server_path": str(executable),
            "instance_port_start": start,
            "instance_port_end": end,
            "startup_timeout": 20,
            "health_check_interval_ms": 10,
            "persist_instance_logs": False,
        },
    )
    return str(model)


def _use_fake_process_termination(monkeypatch, manager):
    """Keep stop on the fake handle instead of spawning real taskkill."""

    def terminate(instance, force):
        process = instance.process
        if process is None or process.poll() is not None:
            return
        if force:
            process.kill()
        else:
            process.terminate()

    monkeypatch.setattr(manager, "_terminate_process_tree", terminate)


def test_auto_port_retries_after_bind_conflict_and_launches_one_final_instance(
    monkeypatch, tmp_path, stub_launch_probe
):
    from core.process_manager import ProcessManager

    first_port = _free_port_window(3)
    model = _configure(monkeypatch, tmp_path, first_port, first_port + 2)
    created, sockets = _install_scripted_popen(
        monkeypatch, [("bind_conflict",), ("running",)]
    )
    manager = ProcessManager()
    _use_fake_process_termination(monkeypatch, manager)
    order: list[tuple[str, int]] = []
    callbacks: list[object] = []

    def monitor(self, instance):
        order.append(("monitor", instance.port))

    monkeypatch.setattr(ProcessManager, "_monitor_instance", monitor)

    def on_launched(instance):
        callbacks.append(instance)
        order.append(("callback", instance.port))

    try:
        final = manager.start_instance(
            {"model": model, "port": 0}, name="auto-retry", on_launched=on_launched
        )
        expected_port = first_port + 1
        assert len(created) == 2, "自动端口必须在 bind 冲突后尝试下一个端口"
        assert final.port == expected_port
        assert final.params["port"] == expected_port
        assert final.argv[final.argv.index("--port") + 1] == str(expected_port)
        assert str(expected_port) in final.command_string
        assert final.pid == created[1].pid
        assert callbacks == [final]
        assert order == [("callback", expected_port), ("monitor", expected_port)]
        assert manager.list_instances() == [final]
        assert manager._reserved_ports == {("127.0.0.1", expected_port)}
        assert ("127.0.0.1", first_port) not in manager._reserved_ports
        assert created[0].stdout.closed is True, "失败尝试的 stdout 读取线程必须收口"
        manager.stop_instance(final.id)
        assert final.status.value == "stopped"
        assert manager._reserved_ports == set()
    finally:
        for holder in sockets:
            holder.close()


def test_explicit_port_bind_conflict_fails_fast_without_retry(
    monkeypatch, tmp_path, stub_launch_probe
):
    from core.process_manager import ProcessManager

    first_port = _free_port_window(2)
    model = _configure(monkeypatch, tmp_path, first_port, first_port + 1)
    created, sockets = _install_scripted_popen(monkeypatch, [("bind_conflict",)])
    manager = ProcessManager()
    launched: list[object] = []
    try:
        with pytest.raises(ValueError) as exc_info:
            manager.start_instance(
                {"model": model, "port": first_port, "host": "127.0.0.1"},
                name="explicit",
                on_launched=launched.append,
            )
        message = str(exc_info.value)
        assert f"127.0.0.1:{first_port}" in message
        assert "in use" in message
        assert len(created) == 1, "显式端口不得自动换端口"
        assert launched == []
        assert manager.list_instances() == []
        assert manager._reserved_ports == set()
        assert created[0].stdout.closed is True
    finally:
        for holder in sockets:
            holder.close()


def test_auto_port_retry_exhaustion_is_bounded_and_readable(
    monkeypatch, tmp_path, stub_launch_probe
):
    from core.process_manager import ProcessManager

    first_port = _free_port_window(2)
    model = _configure(monkeypatch, tmp_path, first_port, first_port + 1)
    created, sockets = _install_scripted_popen(
        monkeypatch, [("bind_conflict",), ("bind_conflict",)]
    )
    manager = ProcessManager()
    launched: list[object] = []
    monitored: list[str] = []
    monkeypatch.setattr(
        ProcessManager, "_monitor_instance", lambda self, inst: monitored.append(inst.id)
    )
    try:
        with pytest.raises(RuntimeError) as exc_info:
            manager.start_instance(
                {"model": model, "port": 0}, name="exhausted", on_launched=launched.append
            )
        message = str(exc_info.value)
        assert "no available port" in message
        assert f"{first_port}-{first_port + 1}" in message
        assert len(created) == 2, "重试次数不得超过端口范围"
        assert launched == []
        assert monitored == []
        assert manager.list_instances() == []
        assert manager._reserved_ports == set()
        assert all(proc.stdout.closed for proc in created)
    finally:
        for holder in sockets:
            holder.close()


@pytest.mark.parametrize(
    "output,exit_code",
    [
        ("CUDA error: out of memory\n", 1),
        ("error loading model: invalid GGUF magic\n", 1),
        ("the chat template does not fit the realtime turn format\n", 1),
        ("fatal: segmentation fault\n", 3221225477),
    ],
)
def test_auto_port_does_not_retry_non_bind_failures(
    monkeypatch, tmp_path, stub_launch_probe, output, exit_code
):
    from core.process_manager import ProcessManager

    first_port = _free_port_window(3)
    model = _configure(monkeypatch, tmp_path, first_port, first_port + 2)
    created, sockets = _install_scripted_popen(
        monkeypatch, [("exit", [output], exit_code)]
    )
    manager = ProcessManager()
    launched: list[object] = []
    monitored: list[str] = []
    monkeypatch.setattr(
        ProcessManager, "_monitor_instance", lambda self, inst: monitored.append(inst.id)
    )
    try:
        instance = manager.start_instance(
            {"model": model, "port": 0}, name="non-bind", on_launched=launched.append
        )
        assert len(created) == 1
        assert instance.port == first_port
        assert launched == [instance]
        assert monitored == [instance.id]
        manager.stop_instance(instance.id)
    finally:
        for holder in sockets:
            holder.close()


def test_user_stop_during_auto_port_start_wins_over_retry(
    monkeypatch, tmp_path, stub_launch_probe
):
    import core.process_manager as process_manager
    from core.process_manager import ProcessManager

    first_port = _free_port_window(3)
    model = _configure(monkeypatch, tmp_path, first_port, first_port + 2)
    monkeypatch.setattr(process_manager, "_BIND_OUTCOME_TIMEOUT_SECONDS", 5.0)
    created, sockets = _install_scripted_popen(monkeypatch, [("blocking", 0.15)])
    manager = ProcessManager()
    _use_fake_process_termination(monkeypatch, manager)
    stop_finished = threading.Event()
    stopped: list[object] = []

    def stop_first_candidate():
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            instances = manager.list_instances()
            if instances:
                stopped.append(manager.stop_instance(instances[0].id))
                stop_finished.set()
                return
            time.sleep(0.005)
        stop_finished.set()

    stopper = threading.Thread(target=stop_first_candidate, daemon=True)
    stopper.start()
    try:
        started = time.monotonic()
        instance = manager.start_instance(
            {"model": model, "port": 0}, name="stop-race"
        )
        elapsed = time.monotonic() - started
        stopper.join(timeout=5)
        assert elapsed < 2.0, f"stop must not wait out the 5s bind observation window ({elapsed:.2f}s)"
        assert stop_finished.is_set()
        assert stopped and stopped[0].status.value == "stopped"
        assert instance.status.value == "stopped"
        assert instance.exit_code == 0
        assert len(created) == 1, "用户已停止的实例不得被自动重试复活"
        assert manager.list_instances() == [instance]
        assert manager._reserved_ports == set()
    finally:
        stopper.join(timeout=1)
        for holder in sockets:
            holder.close()


def test_auto_port_repeated_steals_walk_through_range_in_order(
    monkeypatch, tmp_path, stub_launch_probe
):
    from core.process_manager import ProcessManager

    first_port = _free_port_window(8)
    model = _configure(monkeypatch, tmp_path, first_port, first_port + 7)
    created, sockets = _install_scripted_popen(
        monkeypatch,
        [("bind_conflict",)] * 5 + [("running",)],
    )
    manager = ProcessManager()
    _use_fake_process_termination(monkeypatch, manager)
    monkeypatch.setattr(ProcessManager, "_monitor_instance", lambda self, inst: None)
    callbacks: list[object] = []
    try:
        final = manager.start_instance(
            {"model": model, "port": 0}, name="walk", on_launched=callbacks.append
        )
        assert [proc.port for proc in created] == list(range(first_port, first_port + 6))
        assert final.port == first_port + 5
        assert callbacks == [final]
        assert manager._reserved_ports == {("127.0.0.1", first_port + 5)}
        assert all(proc.stdout.closed for proc in created)
        manager.stop_instance(final.id)
        assert manager._reserved_ports == set()
    finally:
        for holder in sockets:
            holder.close()


def test_explicit_and_auto_ports_interleave_without_collision(
    monkeypatch, tmp_path, stub_launch_probe
):
    from core.process_manager import ProcessManager

    first_port = _free_port_window(4)
    model = _configure(monkeypatch, tmp_path, first_port, first_port + 3)
    created, sockets = _install_scripted_popen(
        monkeypatch, [("running",), ("bind_conflict",), ("running",)]
    )
    manager = ProcessManager()
    _use_fake_process_termination(monkeypatch, manager)
    monkeypatch.setattr(ProcessManager, "_monitor_instance", lambda self, inst: None)
    try:
        explicit = manager.start_instance(
            {"model": model, "port": first_port, "host": "127.0.0.1"},
            name="explicit",
        )
        auto = manager.start_instance({"model": model, "port": 0}, name="auto")
        assert [proc.port for proc in created] == [first_port, first_port + 1, first_port + 2]
        assert auto.port == first_port + 2
        assert manager._reserved_ports == {
            ("127.0.0.1", first_port),
            ("127.0.0.1", first_port + 2),
        }
        manager.stop_instance(auto.id)
        manager.stop_instance(explicit.id)
        assert manager._reserved_ports == set()
    finally:
        for holder in sockets:
            holder.close()


def test_ipv6_host_is_rejected_before_reservation(
    monkeypatch, tmp_path, stub_launch_probe
):
    from core.process_manager import ProcessManager

    first_port = _free_port_window(2)
    model = _configure(monkeypatch, tmp_path, first_port, first_port + 1)
    created, sockets = _install_scripted_popen(monkeypatch, [])
    manager = ProcessManager()
    try:
        with pytest.raises(ValueError, match="host must be a valid IPv4 address"):
            manager.start_instance({"model": model, "port": 0, "host": "::1"})
        assert created == []
        assert manager.list_instances() == []
        assert manager._reserved_ports == set()
    finally:
        for holder in sockets:
            holder.close()


def test_single_port_range_exhaustion_and_endpoint_search(
    monkeypatch, tmp_path, stub_launch_probe
):
    from core.process_manager import ProcessManager

    first_port = _free_port_window(3)
    model = _configure(monkeypatch, tmp_path, first_port, first_port)
    created, sockets = _install_scripted_popen(monkeypatch, [("bind_conflict",)])
    manager = ProcessManager()
    _use_fake_process_termination(monkeypatch, manager)
    try:
        with pytest.raises(RuntimeError) as exc_info:
            manager.start_instance({"model": model, "port": 0}, name="single")
        message = str(exc_info.value)
        assert "no available port" in message
        assert f"{first_port}-{first_port}" in message
        assert "after 1 bind conflict" in message
        assert len(created) == 1
        assert manager.list_instances() == []
        assert manager._reserved_ports == set()
        assert created[0].stdout.closed is True
    finally:
        for holder in sockets:
            holder.close()

    boundary = ProcessManager()
    for port in range(first_port, first_port + 2):
        boundary._reserved_ports.add(("127.0.0.1", port))
    assert boundary.find_available_port(
        "127.0.0.1", first_port, first_port + 2
    ) == first_port + 2
    boundary._reserved_ports.add(("127.0.0.1", first_port + 2))
    with pytest.raises(RuntimeError, match=f"no available port in range {first_port}-{first_port + 2}"):
        boundary.find_available_port("127.0.0.1", first_port, first_port + 2)


def test_repeated_auto_allocate_and_stop_does_not_leak_reservations(
    monkeypatch, tmp_path, stub_launch_probe
):
    from core.process_manager import ProcessManager

    first_port = _free_port_window(2)
    model = _configure(monkeypatch, tmp_path, first_port, first_port + 1)
    created, sockets = _install_scripted_popen(
        monkeypatch, [("running",)] * 20
    )
    manager = ProcessManager(terminal_retention=5)
    _use_fake_process_termination(monkeypatch, manager)
    monkeypatch.setattr(ProcessManager, "_monitor_instance", lambda self, inst: None)
    try:
        for _ in range(20):
            instance = manager.start_instance({"model": model, "port": 0}, name="cycle")
            assert instance.port == first_port
            assert manager._reserved_ports == {("127.0.0.1", first_port)}
            manager.stop_instance(instance.id)
            assert manager._reserved_ports == set()
        assert len(created) == 20
        assert all(proc.stdout.closed for proc in created)
        assert len(manager.list_instances()) <= 5
    finally:
        for holder in sockets:
            holder.close()


def _http_headers(monkeypatch, manager):
    import main as backend_main

    token = "port-retry-test-" + secrets.token_hex(8)
    monkeypatch.setattr(backend_main, "SESSION_TOKEN", token)
    monkeypatch.setattr(backend_main, "INSECURE_DEV_MODE", False)
    monkeypatch.setattr(backend_main, "get_process_manager", lambda: manager)
    monkeypatch.setattr(
        backend_main, "_runtime_for_launch", lambda *args, **kwargs: (None, None, None)
    )
    return {"X-LunarShroud-Token": token}


def _clear_history():
    from core import history_store

    history_store.clear_history()


def test_http_auto_port_retry_success_reports_final_port_and_single_history(
    monkeypatch, tmp_path, stub_launch_probe
):
    import main as backend_main
    from core.process_manager import ProcessManager

    first_port = _free_port_window(3)
    model = _configure(monkeypatch, tmp_path, first_port, first_port + 2)
    created, sockets = _install_scripted_popen(
        monkeypatch, [("bind_conflict",), ("running",)]
    )
    manager = ProcessManager()
    _use_fake_process_termination(monkeypatch, manager)
    monkeypatch.setattr(ProcessManager, "_monitor_instance", lambda self, inst: None)
    headers = _http_headers(monkeypatch, manager)
    try:
        with TestClient(backend_main.app, headers=headers) as client:
            _clear_history()
            response = client.post(
                "/api/instances",
                json={"params": {"model": model, "port": 0}, "name": "api-auto"},
            )
            assert response.status_code == 200, response.text
            payload = response.json()
            expected_port = first_port + 1
            assert payload["port"] == expected_port
            assert str(expected_port) in payload["command"]
            assert len(created) == 2
            instance = manager.get_instance(payload["id"])
            assert instance is not None and instance.history_record_id is not None
            history = client.get(f"/api/history/{instance.history_record_id}")
            assert history.status_code == 200
            row = history.json()
            assert row["port"] == expected_port
            assert row["instance_id"] == instance.id
            assert len(client.get("/api/history").json()) == 1
            manager.stop_instance(instance.id)
    finally:
        for holder in sockets:
            holder.close()


def test_http_explicit_port_conflict_is_400_with_host_port_and_no_retry(
    monkeypatch, tmp_path, stub_launch_probe
):
    import main as backend_main
    from core.process_manager import ProcessManager

    first_port = _free_port_window(2)
    model = _configure(monkeypatch, tmp_path, first_port, first_port + 1)
    manager = ProcessManager()
    _use_fake_process_termination(monkeypatch, manager)
    monkeypatch.setattr(ProcessManager, "_monitor_instance", lambda self, inst: None)
    headers = _http_headers(monkeypatch, manager)
    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.bind(("127.0.0.1", first_port))
    holder.listen(1)
    created, sockets = _install_scripted_popen(monkeypatch, [("bind_conflict",)])
    try:
        with TestClient(backend_main.app, headers=headers) as client:
            _clear_history()
            occupied = client.post(
                "/api/instances",
                json={
                    "params": {
                        "model": model,
                        "port": first_port,
                        "host": "127.0.0.1",
                    }
                },
            )
            assert occupied.status_code == 400
            assert f"127.0.0.1:{first_port}" in occupied.json()["detail"]
            assert "in use" in occupied.json()["detail"]
            assert len(created) == 0

            holder.close()
            raced = client.post(
                "/api/instances",
                json={
                    "params": {
                        "model": model,
                        "port": first_port,
                        "host": "127.0.0.1",
                    }
                },
            )
            assert raced.status_code == 400, raced.text
            assert f"127.0.0.1:{first_port}" in raced.json()["detail"]
            assert "bind conflict" in raced.json()["detail"]
            assert len(created) == 1, "显式端口冲突不得重试"
            assert client.get("/api/history").json() == []
    finally:
        try:
            holder.close()
        except OSError:
            pass
        for sock in sockets:
            sock.close()


def test_http_auto_port_retry_exhaustion_is_readable_409(
    monkeypatch, tmp_path, stub_launch_probe
):
    import main as backend_main
    from core.process_manager import ProcessManager

    first_port = _free_port_window(2)
    model = _configure(monkeypatch, tmp_path, first_port, first_port + 1)
    created, sockets = _install_scripted_popen(
        monkeypatch, [("bind_conflict",), ("bind_conflict",)]
    )
    manager = ProcessManager()
    _use_fake_process_termination(monkeypatch, manager)
    monkeypatch.setattr(ProcessManager, "_monitor_instance", lambda self, inst: None)
    headers = _http_headers(monkeypatch, manager)
    try:
        with TestClient(backend_main.app, headers=headers) as client:
            _clear_history()
            response = client.post(
                "/api/instances",
                json={"params": {"model": model, "port": 0}, "name": "api-exhausted"},
            )
            assert response.status_code == 409, response.text
            detail = response.json()["detail"]
            assert "no available port in range" in detail
            assert f"{first_port}-{first_port + 1}" in detail
            assert "bind conflict" in detail
            assert len(created) == 2
            assert manager.list_instances() == []
            assert manager._reserved_ports == set()
            assert client.get("/api/history").json() == []
    finally:
        for holder in sockets:
            holder.close()


def test_http_two_concurrent_auto_starts_get_distinct_ports_and_histories(
    monkeypatch, tmp_path, stub_launch_probe
):
    import main as backend_main
    from core.process_manager import ProcessManager

    first_port = _free_port_window(3)
    model = _configure(monkeypatch, tmp_path, first_port, first_port + 2)
    created, sockets = _install_scripted_popen(
        monkeypatch, [("running",), ("running",)]
    )
    manager = ProcessManager()
    _use_fake_process_termination(monkeypatch, manager)
    monkeypatch.setattr(ProcessManager, "_monitor_instance", lambda self, inst: None)
    headers = _http_headers(monkeypatch, manager)
    try:
        with TestClient(backend_main.app, headers=headers) as client:
            _clear_history()

            def start(index: int):
                return client.post(
                    "/api/instances",
                    json={
                        "params": {"model": model, "port": 0},
                        "name": f"api-concurrent-{index}",
                    },
                )

            with ThreadPoolExecutor(max_workers=2) as pool:
                responses = list(pool.map(start, range(2)))
            assert [response.status_code for response in responses] == [200, 200]
            payloads = [response.json() for response in responses]
            ports = {payload["port"] for payload in payloads}
            assert len(ports) == 2, f"并发 auto 启动撞端口: {ports}"
            assert ports <= set(range(first_port, first_port + 3))
            assert len(created) == 2
            rows = client.get("/api/history").json()
            assert len(rows) == 2
            assert {row["port"] for row in rows} == ports
            for payload in payloads:
                manager.stop_instance(payload["id"])
            assert manager._reserved_ports == set()
    finally:
        for holder in sockets:
            holder.close()


def test_concurrent_first_init_and_record_launch_do_not_race_on_wal(monkeypatch, tmp_path):
    """Pin the process-level init lock that concurrent auto starts depend on.

    `sqlite_recovery.init_database` requires its caller to hold a lock around the
    "already initialized" check and schema creation; without it two threads
    switching a fresh history.db into WAL mode at once can make SQLite return
    `attempt to write a readonly database` on the post-launch history write.
    """
    from core import history_store

    fresh_db = str(tmp_path / "history.db")
    saved_paths = set(history_store._initialized_paths)
    monkeypatch.setattr(history_store, "HISTORY_DB", fresh_db)
    history_store._initialized_paths.clear()
    barrier = threading.Barrier(4)

    def launch(index: int):
        barrier.wait()
        return history_store.record_launch(
            instance_id=f"concurrent-init-{index}",
            preset_id=None,
            preset_name=None,
            model_path="model.gguf",
            port=24000 + index,
            params={},
            command_text="llama-server",
        )

    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = list(pool.map(launch, range(4)))
        assert len(set(ids)) == 4
        assert len(history_store.list_history()) == 4
    finally:
        history_store._initialized_paths.clear()
        history_store._initialized_paths.update(saved_paths)
