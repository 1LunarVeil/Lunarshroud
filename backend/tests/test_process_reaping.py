"""子进程不得比调用它的那次操作活得更久。

四条不变量，每条都对应一种实测过的失败形态：

(a) 超时必须真的**结束调用**，而不是等到子进程自己退出；
(b) 超时/取消必须回收**整棵进程树** —— 孙进程握着继承来的 stdout/stderr 管道，
    读线程就永远等不到 EOF，工作线程被永久钉住（线程池耗尽的根因）；
(c) 管道必须被关闭、读线程必须退出（关闭权只能属于读线程，否则互等挂死）；
(d) 不会自行退出的 .bat/.cmd 包装脚本不得把调用方挂死。

全部用替身子进程（``python -c`` 与临时脚本），不需要真的 llama-server。
"""
from __future__ import annotations

import http.server
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from core import agent_commands, agent_kill, server_probe  # noqa: E402

# 任何一条"调用必须返回"的用例的硬上限（秒）。正常路径是秒级；这里留足
# taskkill(10s) + wait(3s) + join(2s) 的最坏叠加，同时仍能识别"永远不返回"。
HARD_BUDGET_SECONDS = 30.0

# 子进程派生孙进程、把孙进程 pid 写进 argv[1]，然后自己也不退出。
_SPAWN_AND_SLEEP = (
    "import subprocess, sys, time\n"
    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
    "with open(sys.argv[1], 'w', encoding='utf-8') as handle:\n"
    "    handle.write(str(child.pid))\n"
    "time.sleep(120)\n"
)


def _wait_until(predicate, timeout: float = 10.0, interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def _pid_alive(pid: int) -> bool:
    try:
        process = psutil.Process(int(pid))
    except psutil.Error:
        return False
    try:
        return process.is_running() and process.status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


def _read_pid(path: Path) -> int | None:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return int(text) if text.isdigit() else None


def _pids_matching(marker: str) -> list[int]:
    """命令行里提到 ``marker`` 的进程 pid（用于确认包装脚本真的没了）。"""
    found: list[int] = []
    for process in psutil.process_iter(["pid", "cmdline"]):
        try:
            cmdline = process.info.get("cmdline") or []
        except psutil.Error:
            continue
        if any(marker.lower() in str(part).lower() for part in cmdline):
            found.append(process.info["pid"])
    return found


# ---------------------------------------------------------------------------
# (a) 挂着不退出的子进程：超时后调用必须返回。
# ---------------------------------------------------------------------------


def test_hanging_child_is_killed_and_the_call_returns(tmp_path):
    started = time.monotonic()
    result = agent_commands.run_command(
        str(tmp_path),
        [sys.executable, "-c", "import time; time.sleep(120)"],
        timeout_seconds=1,
        confined=False,
    )
    elapsed = time.monotonic() - started

    assert result["timed_out"] is True
    # 超时不是"成功退出"：退出码必须留空，否则上层会把被杀当成正常结束。
    assert result["exit_code"] is None
    assert elapsed < HARD_BUDGET_SECONDS, f"run_command 超时后仍卡了 {elapsed:.1f}s"


# ---------------------------------------------------------------------------
# (b) 超时必须回收整棵树：孙进程不能活下来。
# ---------------------------------------------------------------------------


def test_timeout_reaps_the_whole_process_tree(tmp_path):
    pid_file = tmp_path / "grandchild.pid"
    grandchild: int | None = None
    try:
        result = agent_commands.run_command(
            str(tmp_path),
            [sys.executable, "-c", _SPAWN_AND_SLEEP, str(pid_file)],
            timeout_seconds=3,
            confined=False,
        )
        assert result["timed_out"] is True
        assert _wait_until(lambda: _read_pid(pid_file) is not None, timeout=10), (
            "子进程没来得及记录孙进程 pid"
        )
        grandchild = _read_pid(pid_file)
        assert grandchild is not None
        assert _wait_until(lambda: not _pid_alive(grandchild), timeout=15), (
            "孙进程在超时后仍然存活：进程树没有按父子关系回收"
        )
    finally:
        if grandchild is not None and _pid_alive(grandchild):
            agent_kill.kill_process_tree(grandchild)


# ---------------------------------------------------------------------------
# (c) 管道关闭权归读线程；正常结束后没有读线程残留。
# ---------------------------------------------------------------------------


def test_bounded_reader_closes_the_pipe_it_owns():
    read_fd, write_fd = os.pipe()
    stream = os.fdopen(read_fd, "rb", buffering=0)
    reader = agent_commands._BoundedReader(stream, 4096)  # noqa: SLF001 - 被测单元
    reader.start()
    try:
        os.write(write_fd, b"hello\n")
    finally:
        os.close(write_fd)

    reader.join(timeout=10)
    assert not reader.is_alive()
    # 由读线程自己关闭：别的线程 close 会与阻塞读互等（见 _BoundedReader 文档）。
    assert stream.closed


def test_run_command_closes_pipes_and_leaves_no_reader_thread(tmp_path, monkeypatch):
    created: list[subprocess.Popen] = []
    real_popen = agent_commands.subprocess.Popen

    def recording_popen(*args, **kwargs):
        process = real_popen(*args, **kwargs)
        created.append(process)
        return process

    monkeypatch.setattr(agent_commands.subprocess, "Popen", recording_popen)

    result = agent_commands.run_command(
        str(tmp_path),
        [sys.executable, "-c", "print('ok')"],
        timeout_seconds=30,
        confined=False,
    )
    assert result["exit_code"] == 0
    assert created
    process = created[0]
    assert process.stdout is not None and process.stdout.closed
    assert process.stderr is not None and process.stderr.closed
    leftovers = [
        thread
        for thread in threading.enumerate()
        if isinstance(thread, agent_commands._BoundedReader)  # noqa: SLF001
        and thread.is_alive()
    ]
    assert leftovers == [], "读线程没有退出"


# ---------------------------------------------------------------------------
# (d) 不会自行退出的包装脚本不得挂死调用方（server_probe._run 的历史缺陷：
#     subprocess.run(timeout=) 只杀 cmd.exe，孙进程握着管道让 communicate 等了 585s）。
# ---------------------------------------------------------------------------


def _make_nonexiting_wrapper(directory: Path) -> Path:
    if os.name == "nt":
        wrapper = directory / "wrap.cmd"
        wrapper.write_text("@echo off\r\n:spin\r\ngoto spin\r\n", encoding="ascii")
        return wrapper
    wrapper = directory / "wrap.sh"
    wrapper.write_text("#!/bin/sh\nwhile :; do sleep 1; done\n", encoding="ascii")
    wrapper.chmod(0o755)
    return wrapper


def test_non_exiting_wrapper_does_not_hang_the_probe(tmp_path):
    wrapper = _make_nonexiting_wrapper(tmp_path)
    started = time.monotonic()
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            server_probe._run(str(wrapper), [], timeout=1.0)  # noqa: SLF001 - 被测单元
        elapsed = time.monotonic() - started
        assert elapsed < HARD_BUDGET_SECONDS, f"包装脚本把探测拖了 {elapsed:.1f}s"
        assert _wait_until(lambda: not _pids_matching(wrapper.name), timeout=15), (
            "包装脚本进程在探测超时后仍然存活：整棵树没有回收"
        )
    finally:
        for pid in _pids_matching(wrapper.name):
            agent_kill.kill_process_tree(pid)


# ---------------------------------------------------------------------------
# 树杀不依赖 taskkill：被安全软件拦下时仍要到达孙进程。
# ---------------------------------------------------------------------------


def test_kill_process_tree_reaches_grandchildren_without_taskkill(tmp_path, monkeypatch):
    pid_file = tmp_path / "grandchild.pid"
    parent = subprocess.Popen(
        [sys.executable, "-c", _SPAWN_AND_SLEEP, str(pid_file)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    grandchild: int | None = None
    try:
        assert _wait_until(lambda: _read_pid(pid_file) is not None, timeout=15), (
            "子进程没来得及记录孙进程 pid"
        )
        grandchild = _read_pid(pid_file)
        assert grandchild is not None

        # 模拟 taskkill 不可用/被组策略拦下：只剩 psutil 树遍历一条路。
        monkeypatch.setattr(server_probe, "system_tool", lambda name: None)
        agent_kill.kill_process_tree(parent.pid)

        assert _wait_until(lambda: parent.poll() is not None, timeout=10)
        assert _wait_until(lambda: not _pid_alive(grandchild), timeout=10), (
            "孙进程存活：kill_process_tree 退化成了只杀直接子进程"
        )
    finally:
        if parent.poll() is None:
            parent.kill()
        if grandchild is not None and _pid_alive(grandchild):
            agent_kill.kill_process_tree(grandchild)
        try:
            parent.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


# ---------------------------------------------------------------------------
# Lifecycle audits: restart chain, final-argv warnings/context, key files,
# health identity, orphan recovery and log preservation.
# ---------------------------------------------------------------------------


class _EmptyStream:
    def __iter__(self):
        return iter(())

    def close(self):
        pass


class _FakeChild:
    next_pid = 43000

    def __init__(self, argv, **kwargs):
        _FakeChild.next_pid += 1
        self.pid = _FakeChild.next_pid
        self.argv = list(argv)
        self.stdout = _EmptyStream()
        self.returncode = None

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = 0

    def kill(self):
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _lifecycle_manager(monkeypatch, tmp_path):
    """A ProcessManager with a fake Popen, no monitor thread and isolated data."""
    from core.process_manager import ProcessManager

    executable = tmp_path / "llama-server.exe"
    executable.write_bytes(b"exe")
    model = tmp_path / "model.gguf"
    model.write_bytes(b"model")
    monkeypatch.setattr("core.process_manager.subprocess.Popen", _FakeChild)
    monkeypatch.setattr(
        "core.process_manager.get_config",
        lambda: {
            "llama_server_path": str(executable),
            "instance_port_start": 19400,
            "instance_port_end": 19450,
            "persist_instance_logs": False,
            "log_buffer_lines": 1000,
        },
    )
    import core.process_manager as process_manager

    monkeypatch.setattr(process_manager._config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(ProcessManager, "_monitor_instance", lambda self, inst: None)
    monkeypatch.setattr(
        ProcessManager, "_process_create_time", staticmethod(lambda pid: None)
    )
    manager = ProcessManager()
    monkeypatch.setattr(
        manager,
        "_terminate_process_tree",
        lambda inst, force: (
            inst.process.terminate() if force else inst.process.terminate()
        ),
    )
    return manager, executable, model


def test_restart_chain_is_exposed_and_multiple_restarts_link_every_generation(
    monkeypatch, tmp_path, stub_launch_probe
):
    manager, _exe, model = _lifecycle_manager(monkeypatch, tmp_path)
    first = manager.start_instance(
        {"model": str(model), "port": _free_port(), "ctx_size": 4096}, name="origin"
    )
    second = manager.restart_instance(first.id)

    assert second.id != first.id
    assert first.replaced_by == second.id
    assert second.replaced_by is None
    assert second.restarted_from == first.id
    assert first.chain_root == first.id
    assert second.chain_root == first.id
    old_dict = first.to_dict()
    new_dict = second.to_dict()
    assert old_dict["replaced_by"] == second.id
    assert old_dict["chain_root"] == first.id
    assert new_dict["replaced_by"] is None
    assert new_dict["chain_root"] == first.id
    assert old_dict["status"] == "stopped"

    third = manager.restart_instance(second.id)
    assert second.replaced_by == third.id
    assert third.restarted_from == second.id
    assert third.chain_root == first.id
    assert third.replaced_by is None
    assert [inst.id for inst in manager.resolve_instance_chain(first.id)] == [
        first.id,
        second.id,
        third.id,
    ]
    assert manager.resolve_current_instance(first.id) is third
    assert [inst.id for inst in manager.list_instances()] == [
        first.id,
        second.id,
        third.id,
    ]
    # Restarting a superseded ID while the tail is live is an idempotent no-op.
    again = manager.restart_instance(first.id)
    assert again.id == third.id
    assert len(manager.list_instances()) == 3


def test_failed_restart_does_not_write_replaced_by(
    monkeypatch, tmp_path, stub_launch_probe
):
    manager, _exe, model = _lifecycle_manager(monkeypatch, tmp_path)
    original = manager.start_instance(
        {"model": str(model), "port": _free_port(), "ctx_size": 4096}, name="origin"
    )

    def explode(**kwargs):
        raise RuntimeError("simulated launch failure")

    monkeypatch.setattr(manager, "start_instance", explode)
    with pytest.raises(RuntimeError, match="simulated launch failure"):
        manager.restart_instance(original.id)

    assert original.replaced_by is None
    assert original.to_dict()["replaced_by"] is None
    assert original.status.value == "stopped"


def test_warnings_and_context_follow_the_final_argv_after_extra_args(
    monkeypatch, tmp_path, stub_launch_probe
):
    """P2-G1/P2-G6: fit lowered ctx to 18944, trailing -c 8192 wins."""
    import core.process_manager as process_manager

    def fake_prepare(params, **kwargs):
        fitted = dict(params)
        fitted["ctx_size"] = 18944
        return {
            "params": fitted,
            "ctx_fit": {"adjusted": True, "effective_ctx": 18944},
            "warnings": [
                "GPU fit: ctx 32768 -> 18944 to keep all layers on the GPU "
                "(reserved 4800 MiB)"
            ],
        }

    monkeypatch.setattr(process_manager, "prepare_launch_params", fake_prepare)
    manager, _exe, model = _lifecycle_manager(monkeypatch, tmp_path)

    overridden = manager.start_instance(
        {
            "model": str(model),
            "port": _free_port(),
            "ctx_size": 32768,
            "n_gpu_layers": "99",
            "fit": "on",
            "extra_args": "-c 8192",
        },
        name="override",
    )
    overridden_dict = overridden.to_dict()
    warnings = overridden_dict["warnings"]
    assert overridden_dict["context_size"] == 8192
    assert overridden_dict["effective_ctx_size"] == 8192
    assert overridden.effective_ctx_size == 8192
    assert overridden.params["ctx_size"] == 32768  # user's saved value untouched
    assert any("8192" in item for item in warnings), warnings
    assert not any("18944" in item or "32768" in item for item in warnings), warnings
    logged = "\n".join(entry.line for entry in overridden.logs)
    assert all(item in logged for item in warnings)
    assert overridden.argv[-2:] == ["-c", "8192"]
    from core import chat_context

    assert chat_context.context_size_of(overridden) == 8192

    fitted_only = manager.start_instance(
        {
            "model": str(model),
            "port": _free_port(),
            "ctx_size": 32768,
            "n_gpu_layers": "99",
            "fit": "on",
        },
        name="fit-only",
    )
    fitted_dict = fitted_only.to_dict()
    assert fitted_dict["context_size"] == 18944
    assert fitted_dict["effective_ctx_size"] == 18944
    assert "GPU fit: ctx 32768 -> 18944" in fitted_dict["warnings"][0]


def test_extra_args_ngl_override_warns_instead_of_claiming_fit_adjusts_layers(
    monkeypatch, tmp_path, stub_launch_probe
):
    import core.process_manager as process_manager

    monkeypatch.setattr(
        process_manager,
        "prepare_launch_params",
        lambda params, **kwargs: {
            "params": dict(params),
            "ctx_fit": None,
            "warnings": [],
        },
    )
    manager, _exe, model = _lifecycle_manager(monkeypatch, tmp_path)
    instance = manager.start_instance(
        {
            "model": str(model),
            "port": _free_port(),
            "ctx_size": 8192,
            "n_gpu_layers": "-1",
            "fit": "on",
            "extra_args": "-ngl 99",
        },
        name="ngl-override",
    )
    warnings = instance.to_dict()["warnings"]
    assert warnings, "trailing -ngl 99 silently disabled --fit layer fitting"
    joined = " ".join(warnings)
    assert "-ngl 99" in joined
    assert "--fit" in joined and "not adjust" in joined
    assert instance.argv[-2:] == ["-ngl", "99"]


def test_invalid_extra_managed_values_are_rejected_before_spawn(
    monkeypatch, tmp_path, stub_launch_probe
):
    from core.process_manager import ProcessManager

    executable = tmp_path / "llama-server.exe"
    executable.write_bytes(b"exe")
    model = tmp_path / "model.gguf"
    model.write_bytes(b"model")
    manager = ProcessManager()
    for snippet, match in (
        ("-c -5", "invalid context size"),
        ("-ngl banana", "invalid GPU layer count"),
        ("--fit maybe", "invalid --fit"),
    ):
        with pytest.raises(ValueError, match=match):
            manager._validate_start(
                {"model": str(model), "extra_args": snippet}, str(executable)
            )


def test_api_key_file_is_read_and_exposed_only_on_the_instance(
    monkeypatch, tmp_path, stub_launch_probe
):
    from core.param_builder import (
        effective_api_key,
        effective_host_and_key,
        read_api_key_file,
        validate_api_key_files,
    )

    keyfile = tmp_path / "server.key"
    secret = "file-secret-" + "a" * 12
    keyfile.write_text(secret + "\nsecond line ignored\n", encoding="utf-8")
    assert read_api_key_file(str(keyfile)) == secret
    assert effective_api_key({}, ["--api-key", "panel", "--api-key-file", str(keyfile)]) == secret
    assert effective_api_key({"api_key": "panel"}, ["--api-key-file=" + str(keyfile)]) == secret
    assert effective_host_and_key(
        {"host": "0.0.0.0", "api_key": ""}, ["--api-key-file", str(keyfile)]
    ) == ("0.0.0.0", secret)
    validate_api_key_files(["--api-key-file", str(keyfile)])

    missing = tmp_path / "missing.key"
    with pytest.raises(ValueError, match="--api-key-file was not found"):
        validate_api_key_files(["--api-key-file", str(missing)])
    empty = tmp_path / "empty.key"
    empty.write_text("\n", encoding="utf-8")
    with pytest.raises(ValueError, match="--api-key-file is empty"):
        validate_api_key_files(["--api-key-file", str(empty)])

    manager, _exe, model = _lifecycle_manager(monkeypatch, tmp_path)
    extra = f'--api-key-file "{keyfile}"'
    # Non-loopback is accepted because the key file supplies the key.
    manager._validate_start(
        {"model": str(model), "host": "0.0.0.0", "extra_args": extra}, str(_exe)
    )
    instance = manager.start_instance(
        {"model": str(model), "port": _free_port(), "extra_args": extra},
        name="keyfile",
    )
    assert instance.effective_api_key == secret
    from core import chat_proxy

    assert chat_proxy.instance_api_key(instance) == secret
    payload = str(instance.to_dict()) + instance.command_string
    assert secret not in payload
    assert secret not in "\n".join(entry.line for entry in instance.logs)
    assert "effective_api_key" not in instance.to_dict()

    with pytest.raises(ValueError, match="--api-key-file was not found"):
        manager.start_instance(
            {
                "model": str(model),
                "port": _free_port(),
                "extra_args": f'--api-key-file "{missing}"',
            },
            name="bad-keyfile",
        )


class _HealthHandler(http.server.BaseHTTPRequestHandler):
    status = 200
    body = b'{"status":"ok"}'
    content_type = "application/json"

    def do_GET(self):  # noqa: N802 - http.server API
        self.send_response(self.status)
        self.send_header("Content-Type", self.content_type)
        self.send_header("Content-Length", str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, *args):
        pass


def _health_server(body: bytes, content_type: str, status: int = 200):
    handler = type(
        "Handler",
        (_HealthHandler,),
        {"body": body, "content_type": content_type, "status": status},
    )
    server = http.server.HTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def test_health_probe_requires_llama_json_pid_and_port_owner(tmp_path, monkeypatch):
    from core.process_manager import Instance, InstanceStatus, ProcessManager

    class Alive:
        def __init__(self, pid, running=True):
            self.pid = pid
            self._running = running

        def poll(self):
            return None if self._running else 1

    manager = ProcessManager()
    base = dict(
        id="probe",
        name="probe",
        preset_id=None,
        preset_name=None,
        params={},
        argv=[],
        command_string="",
        status=InstanceStatus.STARTING,
    )

    html_body = b"<html>FOREIGN SERVICE - NOT LLAMA</html>"
    server, thread = _health_server(html_body, "text/html")
    try:
        port = server.server_address[1]
        instance = Instance(**base, port=port, pid=os.getpid(), process=Alive(os.getpid()))
        assert manager._probe_health(instance) is False
        assert instance.ready_at is None and instance.status == InstanceStatus.STARTING
        assert "non-JSON" in instance._last_probe or "not JSON" in instance._last_probe
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    server, thread = _health_server(b'{"unexpected":"json"}', "application/json")
    try:
        port = server.server_address[1]
        instance = Instance(**base, port=port, pid=os.getpid(), process=Alive(os.getpid()))
        manager._listening_owner_pids = lambda _port: {os.getpid()}
        assert manager._probe_health(instance) is False
        assert "status != ok" in instance._last_probe
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    server, thread = _health_server(b'{"status":"ok"}', "application/json")
    try:
        port = server.server_address[1]
        instance = Instance(**base, port=port, pid=os.getpid(), process=Alive(os.getpid()))
        manager._listening_owner_pids = lambda _port: {os.getpid()}
        assert manager._probe_health(instance) is True
        assert instance.ready_at is None  # _probe_health only probes; monitor sets ready

        instance = Instance(**base, port=port, pid=os.getpid(), process=Alive(os.getpid()))
        manager._listening_owner_pids = lambda _port: {os.getpid() + 999999}
        assert manager._probe_health(instance) is False
        assert "expected instance pid" in instance._last_probe

        instance = Instance(**base, port=port, pid=os.getpid(), process=Alive(os.getpid(), running=False))
        manager._listening_owner_pids = lambda _port: {os.getpid()}
        assert manager._probe_health(instance) is False
        assert "already exited" in instance._last_probe
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _orphan_entry(**overrides):
    entry = {
        "instance_id": "orphan-1",
        "pid": 43210,
        "create_time": 1000.0,
        "host": "127.0.0.1",
        "port": 19170,
        "server_path": r"C:\tools\llama-server.exe",
        "model_path": r"C:\models\a.gguf",
        "name": "a.gguf",
        "started_at": 50.0,
    }
    entry.update(overrides)
    return entry


def _orphan_snapshot(**overrides):
    snap = {
        "alive": True,
        "create_time": 1000.0,
        "cmdline": [
            r"C:\tools\llama-server.exe",
            "-m",
            r"C:\models\a.gguf",
            "--port",
            "19170",
            "--host",
            "127.0.0.1",
        ],
    }
    snap.update(overrides)
    return snap


def _seed_orphan_blocker(
    manager,
    tmp_path,
    *,
    instance_id="orphan-1",
    pid=43210,
    server_path,
    model_path,
    port=19170,
):
    registry = tmp_path / "instance-registry.json"
    entry = _orphan_entry(
        instance_id=instance_id,
        pid=pid,
        create_time=1000.0,
        server_path=str(server_path),
        model_path=str(model_path),
        port=port,
    )
    registry.write_text(
        json.dumps({"version": 1, "instances": {instance_id: entry}}),
        encoding="utf-8",
    )
    model_norm = os.path.normcase(os.path.abspath(str(model_path)))
    manager._unresolved_orphan_models[model_norm] = pid
    manager._orphans_reconciled = True
    return registry


def _snapshot_for(server_path, model_path, port, create_time=1000.0):
    return {
        "alive": True,
        "create_time": create_time,
        "cmdline": [
            str(server_path),
            "-m",
            str(model_path),
            "--port",
            str(port),
            "--host",
            "127.0.0.1",
        ],
    }


def test_reconcile_orphans_cleans_only_verified_launcher_children(
    monkeypatch, tmp_path
):
    import core.process_manager as process_manager
    from core.process_manager import InstanceStatus, ProcessManager

    monkeypatch.setattr(process_manager._config, "DATA_DIR", tmp_path)
    manager = ProcessManager()
    registry = tmp_path / "instance-registry.json"
    registry.write_text(
        json.dumps({"version": 1, "instances": {"orphan-1": _orphan_entry()}}),
        encoding="utf-8",
    )
    killed: list[int] = []
    monkeypatch.setattr(manager, "_inspect_process", lambda pid: _orphan_snapshot())
    monkeypatch.setattr(
        manager,
        "_terminate_orphan_process",
        lambda pid: (killed.append(pid) or True),
    )

    reports = manager.reconcile_orphans()

    assert reports == [{"instance_id": "orphan-1", "pid": 43210, "status": "cleaned"}]
    assert killed == [43210]
    recovered = manager.get_instance("orphan-1")
    assert recovered is not None
    assert recovered.status == InstanceStatus.STOPPED
    assert recovered.to_dict()["replaced_by"] is None
    assert any("orphan" in item and "43210" in item for item in recovered.warnings)
    assert recovered.history_record_id is None
    assert recovered._log_persist_enabled is True
    log_file = tmp_path / "logs" / "instances" / "orphan-1.log"
    assert log_file.exists()
    assert "43210" in log_file.read_text(encoding="utf-8")
    remaining = json.loads(registry.read_text(encoding="utf-8"))["instances"]
    assert remaining == {}


def test_reconcile_orphans_fails_closed_on_pid_reuse_or_foreign_process(
    monkeypatch, tmp_path
):
    import core.process_manager as process_manager
    from core.process_manager import InstanceStatus, ProcessManager

    monkeypatch.setattr(process_manager._config, "DATA_DIR", tmp_path)
    manager = ProcessManager()
    registry = tmp_path / "instance-registry.json"
    registry.write_text(
        json.dumps({"version": 1, "instances": {"orphan-1": _orphan_entry()}}),
        encoding="utf-8",
    )
    killed: list[int] = []
    monkeypatch.setattr(
        manager,
        "_inspect_process",
        lambda pid: _orphan_snapshot(create_time=9999.0),
    )
    monkeypatch.setattr(
        manager,
        "_terminate_orphan_process",
        lambda pid: (killed.append(pid) or True),
    )

    reports = manager.reconcile_orphans()

    assert reports[0]["status"] == "unverified"
    assert killed == [], "identity verification failed yet the process was killed"
    recovered = manager.get_instance("orphan-1")
    assert recovered is not None and recovered.status == InstanceStatus.FAILED
    assert any("not be verified" in item or "untouched" in item for item in recovered.warnings)
    # Kept registered so a later session can retry verification.
    remaining = json.loads(registry.read_text(encoding="utf-8"))["instances"]
    assert "orphan-1" in remaining
    # A duplicate start of the same model is refused while the unverified
    # leftover may still be serving it.
    with pytest.raises(RuntimeError, match="duplicate is refused"):
        manager.start_instance({"model": r"C:\models\a.gguf"})


def test_unresolved_blocker_clears_when_process_exits_and_start_succeeds(
    monkeypatch, tmp_path, stub_launch_probe
):
    manager, exe, model = _lifecycle_manager(monkeypatch, tmp_path)
    registry = _seed_orphan_blocker(
        manager, tmp_path, server_path=exe, model_path=model, port=19170
    )
    monkeypatch.setattr(manager, "_inspect_process", lambda pid: None)

    instance = manager.start_instance(
        {"model": str(model), "port": _free_port(), "ctx_size": 4096}, name="after-exit"
    )

    assert instance.id
    model_norm = os.path.normcase(os.path.abspath(str(model)))
    assert model_norm not in manager._unresolved_orphan_models
    entries = json.loads(registry.read_text(encoding="utf-8"))["instances"]
    assert "orphan-1" not in entries


def test_unresolved_blocker_still_refuses_while_process_alive_and_unverifiable(
    monkeypatch, tmp_path, stub_launch_probe
):
    manager, exe, model = _lifecycle_manager(monkeypatch, tmp_path)
    _seed_orphan_blocker(
        manager, tmp_path, server_path=exe, model_path=model, port=19170
    )
    killed: list[int] = []
    monkeypatch.setattr(
        manager,
        "_inspect_process",
        lambda pid: _snapshot_for(exe, model, 19170, create_time=9999.0),
    )
    monkeypatch.setattr(
        manager,
        "_terminate_orphan_process",
        lambda pid: killed.append(pid) or True,
    )

    with pytest.raises(RuntimeError, match="duplicate is refused"):
        manager.start_instance({"model": str(model), "port": _free_port()})

    assert killed == [], "unverified process must never be targeted"
    model_norm = os.path.normcase(os.path.abspath(str(model)))
    assert model_norm in manager._unresolved_orphan_models
    visible = manager.get_instance("orphan-1")
    assert visible is not None and visible.status.value == "failed"
    assert any("not be verified" in item for item in visible.warnings)
    entries = json.loads(
        (tmp_path / "instance-registry.json").read_text(encoding="utf-8")
    )["instances"]
    assert "orphan-1" in entries


def test_recheck_stops_a_newly_verified_orphan_and_allows_start(
    monkeypatch, tmp_path, stub_launch_probe
):
    manager, exe, model = _lifecycle_manager(monkeypatch, tmp_path)
    _seed_orphan_blocker(
        manager, tmp_path, server_path=exe, model_path=model, port=19170
    )
    killed: list[int] = []
    monkeypatch.setattr(
        manager,
        "_inspect_process",
        lambda pid: _snapshot_for(exe, model, 19170, create_time=1000.0),
    )
    monkeypatch.setattr(
        manager,
        "_terminate_orphan_process",
        lambda pid: killed.append(pid) or True,
    )

    instance = manager.start_instance(
        {"model": str(model), "port": _free_port(), "ctx_size": 4096},
        name="after-clean",
    )

    assert killed == [43210]
    assert instance.id
    model_norm = os.path.normcase(os.path.abspath(str(model)))
    assert model_norm not in manager._unresolved_orphan_models
    recovered = manager.get_instance("orphan-1")
    assert recovered is not None and recovered.status.value == "stopped"
    assert any("stopped it safely" in item for item in recovered.warnings)


def test_remove_instance_rechecks_blocker_and_clears_dead_process(
    monkeypatch, tmp_path, stub_launch_probe
):
    manager, exe, model = _lifecycle_manager(monkeypatch, tmp_path)
    registry = _seed_orphan_blocker(
        manager, tmp_path, server_path=exe, model_path=model, port=19170
    )
    monkeypatch.setattr(
        manager,
        "_inspect_process",
        lambda pid: _snapshot_for(exe, model, 19170, create_time=9999.0),
    )
    # Recheck produces the visible FAILED row for the unresolved left-over.
    manager.recheck_orphan_blockers(str(model))
    visible = manager.get_instance("orphan-1")
    assert visible is not None and visible.status.value == "failed"
    model_norm = os.path.normcase(os.path.abspath(str(model)))
    assert model_norm in manager._unresolved_orphan_models

    # Process exits. Removing the visible row must recheck (not merely clear the
    # in-memory blocker blindly) and release the model.
    monkeypatch.setattr(manager, "_inspect_process", lambda pid: None)
    assert manager.remove_instance("orphan-1") is True
    assert model_norm not in manager._unresolved_orphan_models
    assert manager.get_instance("orphan-1") is None
    entries = json.loads(registry.read_text(encoding="utf-8"))["instances"]
    assert "orphan-1" not in entries
    started = manager.start_instance({"model": str(model), "port": _free_port()})
    assert started.id


def test_remove_instance_keeps_blocking_and_visible_record_while_alive_unknown(
    monkeypatch, tmp_path, stub_launch_probe
):
    manager, exe, model = _lifecycle_manager(monkeypatch, tmp_path)
    _seed_orphan_blocker(
        manager, tmp_path, server_path=exe, model_path=model, port=19170
    )
    monkeypatch.setattr(
        manager,
        "_inspect_process",
        lambda pid: _snapshot_for(exe, model, 19170, create_time=9999.0),
    )
    monkeypatch.setattr(
        manager, "_terminate_orphan_process", lambda pid: pytest.fail("must not kill")
    )
    manager.recheck_orphan_blockers(str(model))

    assert manager.remove_instance("orphan-1") is True
    model_norm = os.path.normcase(os.path.abspath(str(model)))
    assert model_norm in manager._unresolved_orphan_models
    restored = manager.get_instance("orphan-1")
    assert restored is not None and restored.status.value == "failed"
    with pytest.raises(RuntimeError, match="duplicate is refused"):
        manager.start_instance({"model": str(model), "port": _free_port()})


def test_orphan_identity_rejects_a_different_model_or_server():
    from core.process_manager import ProcessManager

    manager = ProcessManager()
    entry = _orphan_entry()
    assert manager._orphan_identity_matches(entry, _orphan_snapshot()) is True
    assert (
        manager._orphan_identity_matches(
            entry, _orphan_snapshot(cmdline=[r"C:\tools\llama-server.exe", "-m", r"C:\models\other.gguf", "--port", "19170"])
        )
        is False
    )
    assert (
        manager._orphan_identity_matches(
            entry, _orphan_snapshot(cmdline=[r"C:\Work\me\llama-server.exe", "-m", r"C:\models\a.gguf", "--port", "19170"])
        )
        is False
    )
    assert (
        manager._orphan_identity_matches(
            entry, _orphan_snapshot(cmdline=[r"C:\tools\llama-server.exe", "-m", r"C:\models\a.gguf", "--port", "19999"])
        )
        is False
    )


def test_manual_llama_server_is_not_in_the_registry_and_never_targeted(
    monkeypatch, tmp_path
):
    import core.process_manager as process_manager
    from core.process_manager import ProcessManager

    monkeypatch.setattr(process_manager._config, "DATA_DIR", tmp_path)
    manager = ProcessManager()
    called: list[int] = []
    monkeypatch.setattr(manager, "_inspect_process", lambda pid: called.append(pid) or None)
    monkeypatch.setattr(manager, "_terminate_orphan_process", lambda pid: called.append(pid) or True)

    assert manager.reconcile_orphans() == []
    assert called == []
    # Registering and then unregistering one launcher child leaves no entry.
    monkeypatch.setattr(ProcessManager, "_process_create_time", staticmethod(lambda pid: 55.0))
    from core.process_manager import Instance

    instance = Instance(
        id="owned-1",
        name="owned",
        preset_id=None,
        preset_name=None,
        params={"model": r"C:\models\a.gguf"},
        argv=[r"C:\tools\llama-server.exe", "-m", r"C:\models\a.gguf", "--port", "19171"],
        command_string="",
        pid=43211,
        port=19171,
        server_path=r"C:\tools\llama-server.exe",
    )
    manager._register_instance(instance)
    entries = json.loads((tmp_path / "instance-registry.json").read_text(encoding="utf-8"))["instances"]
    assert entries["owned-1"]["pid"] == 43211
    assert entries["owned-1"]["model_path"] == r"C:\models\a.gguf"
    assert "argv" not in entries["owned-1"]
    manager._unregister_instance("owned-1")
    entries = json.loads((tmp_path / "instance-registry.json").read_text(encoding="utf-8"))["instances"]
    assert "owned-1" not in entries


def test_removing_or_pruning_an_instance_keeps_its_log_file(monkeypatch, tmp_path):
    import core.process_manager as process_manager
    from core.log_retention import cleanup_instance_logs
    from core.process_manager import Instance, InstanceStatus, ProcessManager

    monkeypatch.setattr(process_manager._config, "DATA_DIR", tmp_path)
    manager = ProcessManager(terminal_retention=1)
    log_dir = tmp_path / "logs" / "instances"
    log_dir.mkdir(parents=True)

    removed = Instance(
        id="removed-one",
        name="removed",
        preset_id=None,
        preset_name=None,
        params={},
        argv=[],
        command_string="",
        status=InstanceStatus.STOPPED,
        stopped_at=1.0,
    )
    (log_dir / "removed-one.log").write_text("old evidence", encoding="utf-8")
    (log_dir / "removed-one.log.1").write_text("rotated evidence", encoding="utf-8")
    manager._instances[removed.id] = removed
    assert manager.remove_instance(removed.id) is True
    assert (log_dir / "removed-one.log").read_text(encoding="utf-8") == "old evidence"
    assert (log_dir / "removed-one.log.1").exists()

    for index in range(2):
        item = Instance(
            id=f"pruned-{index}",
            name="pruned",
            preset_id=None,
            preset_name=None,
            params={},
            argv=[],
            command_string="",
            status=InstanceStatus.STOPPED,
            stopped_at=float(index),
        )
        manager._instances[item.id] = item
        (log_dir / f"pruned-{index}.log").write_text("evidence", encoding="utf-8")
    manager._prune_terminal_instances()
    assert "pruned-0" not in manager._instances
    assert (log_dir / "pruned-0.log").exists()
    assert (log_dir / "pruned-1.log").exists()

    # Retention policy is still the bounded cleanup path.
    old = time.time() - 10 * 86400
    os.utime(log_dir / "removed-one.log", (old, old))
    result = cleanup_instance_logs(tmp_path / "logs", 3)
    assert result["removed_files"] >= 1
    assert not (log_dir / "removed-one.log").exists()
    assert (log_dir / "removed-one.log.1").exists()
