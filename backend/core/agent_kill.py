"""Kill a process and its descendants.

Split from `agent_commands` so the tree-kill path has its own review surface. The
launcher already depends on this behaviour for llama-server (AGENTS §2.14 rule 2): a
timeout must terminate the **tree**, not just stop waiting, because a grandchild holding
the stdout pipe keeps the worker thread pinned and can outlive the run.

Order matters and is the same as the launcher's own stop path:

1. `taskkill /F /T` — reaches grandchildren by parentage, which `Popen.kill()` cannot.
   A non-zero return code means it was refused (policy / security software) and the
   walk continues; it is not treated as success.
2. `psutil` tree walk — when `taskkill` is absent or blocked. Same reach as `/T`, and it
   does not depend on an external tool or its permission model.
3. `os.kill` — the last resort, which only reaches the direct child.

All take a numeric pid; there is no string interpolation of caller-supplied text.
"""
from __future__ import annotations

import os
import subprocess


def kill_process_tree(pid: int) -> None:
    """Terminate `pid` and its descendants. Best effort: never raises."""
    if not isinstance(pid, int) or pid <= 0:
        return

    from core.server_probe import sanitized_child_env, system_tool

    taskkill = system_tool("taskkill.exe")
    if taskkill:
        argv = [taskkill, "/F", "/T", "/PID", format(pid, "d")]
        try:
            result = subprocess.run(  # noqa: S603 - absolute path, argv list, shell=False
                argv,
                capture_output=True,
                timeout=10,
                shell=False,
                check=False,
                # AGENTS §2.4: **every** child spawn is sanitized. This was the only
                # site that inherited the full environment, including
                # LUNARSHROUD_SESSION_TOKEN. `taskkill.exe` is in System32 and does
                # not read the variable, so the impact was invariant-level rather
                # than exploitable — but an invariant with one exception is not one.
                env=sanitized_child_env(),
            )
            # **返回码必须检查。** taskkill 会被安全软件/组策略拦下（实测受限
            # 环境返回 rc=1 + "Access denied"）；旧实现无条件 return，于是树没
            # 死、孙进程继续握着继承来的 stdout/stderr，读线程永远等不到 EOF。
            if result.returncode == 0:
                return
        except (OSError, subprocess.SubprocessError):
            # Fall through to the tree walk below.
            pass

    # taskkill 不存在/被拦：按父子关系杀整棵树。直接 `os.kill(pid)` 只到得了
    # 直接子进程；孙进程（包装脚本真正干活的那一层）会活下来并占着管道
    # —— AGENTS §2.14 规则 2。psutil 路径与 process_manager/server_probe 同一份
    # 纪律，不依赖 taskkill 的可执行文件与权限模型。
    if _kill_tree_with_psutil(pid):
        return

    try:
        os.kill(pid, 9)
    except OSError:
        pass


def _kill_tree_with_psutil(pid: int) -> bool:
    """杀掉 ``pid`` 及其全部后代；成功返回 True，失败返回 False（不抛）。"""
    try:
        import psutil  # 运行期依赖（requirements.txt），保持导入局部化
    except ImportError:
        return False
    try:
        parent = psutil.Process(pid)
        children = parent.children(recursive=True)
    except psutil.Error:
        return False
    for child in children:
        try:
            child.kill()
        except psutil.Error:
            pass
    try:
        parent.kill()
    except psutil.Error:
        pass
    try:
        _gone, alive = psutil.wait_procs(children + [parent], timeout=3)
    except Exception:  # noqa: BLE001 - 兜底失败要退回调用方的最后一级
        return False
    return not alive
