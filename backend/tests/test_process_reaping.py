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

import os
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
