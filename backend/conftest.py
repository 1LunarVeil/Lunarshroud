"""Pytest 全局夹具与导入路径。

后端模块以 `backend/` 为导入根（`import config` / `from core import ...`），
而 pytest 默认只把测试目录加入 sys.path。缺少这里的显式插入时，
单个测试文件单独运行会 ModuleNotFoundError，只有整套件运行时才"碰巧"可用。
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# 测试绝不写用户真实的 data/ 目录。
#
# 这不是洁癖：凡是进入 FastAPI lifespan 的测试都会初始化 history.db、执行
# 明文密钥清洗，以及（2026-10-17 起）把上一进程遗留的 running 记录收口成
# interrupted —— 实测一次套件运行改写了工作区 data/history.db 的状态。
# 在导入 config / main 之前把路径改到会话级临时目录，所有模块级的
# `from config import DATA_DIR` 都会拿到同一份隔离路径；需要特定路径的测试
# 仍可在用例内 monkeypatch 覆盖。
import config as _config  # noqa: E402


def _test_temp_root() -> Path:
    """会话级临时根目录，**绝不落进仓库树**。

    为什么需要这一段：`tempfile.mkdtemp()` 在 Windows 上会沿 `%TEMP%`/`%TMP%`
    → 系统临时目录 → `c:\temp` 的候选列表找一个**可写的**目录，全部失败时
    静默退到**当前工作目录**。2026-12-09 实测到了最后一条分支：用户临时目录对
    测试进程不可写（`PermissionError [Errno 13]`），于是 pytest 的 `tmp_path`
    与这里的 `mkdtemp` 全部落进 `<repo>/pytest-of-<user>/pytest-N/` —— 实测
    2040 个文件、31 MB，其中有伪造的 `config.json.corrupt`、`history.db-wal` 和
    本机绝对路径。发布镜像门禁随即报 1177 处"缺失" + 116 处隐私命中。

    所以先显式找仓库外的可写目录；全部不可写时落到**仓库内的固定点**并
    在会话结束时删掉 —— 宁可留一个明确命名的目录，也不要一堆
    `pytest-of-<user>`。`LUNARSHROUD_TEST_TEMP` 可以覆盖，方便 CI 指到别处。

    **候选列表里不得出现本机绝对路径。** 第一版写了一个 `D:\\...` 的字面量，
    发布镜像门禁当场以 `[workdir]` 隐私命中拒绝同步 —— 它是公开源码。这里只
    用环境变量和相对路径推导。
    """
    import os

    override = os.environ.get("LUNARSHROUD_TEST_TEMP")
    candidates = [Path(override)] if override else []

    # 兄弟目录（`<parent-of-repo>`）在开发机上通常可写，且不在仓库树内；
    # 名字固定，方便人工识别与清理。
    candidates.append(BACKEND_DIR.parent.parent / ".pytest-temp")
    # 系统临时目录 —— 本机实测不可写，但在正常机器上应当是首选。
    candidates.append(Path(tempfile.gettempdir()) / "lunarshroud-tests")
    # 最后兜底：仓库内固定点。会在会话结束时删掉，且已在 .gitignore 里。
    candidates.append(BACKEND_DIR.parent / ".pytest-temp")
    for candidate in candidates:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            probe = candidate / ".write-probe"
            probe.write_text("x", encoding="utf-8")
            probe.unlink()
            return candidate
        except OSError:
            continue
    raise RuntimeError(
        "no writable test temp directory; set LUNARSHROUD_TEST_TEMP to one"
    )


_TEST_TEMP_ROOT = _test_temp_root()
# `tempfile` 在第一次调用时把结果缓存在模块级 `tempdir` 里；不覆盖它，
# `tempfile.gettempdir()` 仍会返回上面那个不可写的 `%TEMP%`。
tempfile.tempdir = str(_TEST_TEMP_ROOT)

_SESSION_DATA = Path(
    tempfile.mkdtemp(prefix="lunarshroud-tests-", dir=str(_TEST_TEMP_ROOT))
)
_config.DATA_DIR = _SESSION_DATA
_config.HISTORY_DB = _SESSION_DATA / "history.db"
_config.CHATS_DB = _SESSION_DATA / "chats.db"
_config.KNOWLEDGE_DB = _SESSION_DATA / "knowledge.db"
_config.CONFIG_FILE = _SESSION_DATA / "config.json"


def pytest_configure(config) -> None:
    """把 pytest 自己的 `tmp_path` 根目录也指到仓库外。

    `tmp_path` 用的是 `basetemp`（默认 `tempfile.gettempdir()/pytest-of-<user>`），
    与上面的 `_SESSION_DATA` 是两套。2026-12-09 实测：只改 `_SESSION_DATA`
    时 `pytest-of-<user>/` 仍然落在仓库根。这里在 `basetemp` 尚未被用户显式
    指定时补上默认值；`--basetemp=...` 仍然优先。

    **赋值不等价于传 `--basetemp`。** pytest 只在命令行给了 `--basetemp` 时才
    清空目标目录；在代码里赋值不做这件事。实测 2026-12-10：跑完一轮全量套件后
    `pytest-of-user/` 里堆了 **2036 个文件 / 31 MB**，全部是上一轮的 `tmp_path`
    夹具，且每次运行继续叠加。所以这里手动清一次 —— 目标是本文件自己选定的私有
    子目录，不含用户数据。
    """
    if not getattr(config.option, "basetemp", None):
        target = _TEST_TEMP_ROOT / "pytest-of-user"
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        config.option.basetemp = str(target)


def _sweep_stale_test_dirs(root: Path) -> None:
    """Remove sibling `lunarshroud-tests-*` dirs left by **interrupted** runs.

    `pytest_sessionfinish` deletes this session's directory, but it does not run
    when the process is killed — Ctrl-C during collection, a backgrounded run that
    gets stopped, a CI job cancelled. Measured 2026-12-10: **397** of these had
    accumulated in `%TEMP%` going back to September, alongside 61 `dev_backend`
    data dirs, because every interrupted run leaked exactly one.

    So each session sweeps its own kind on startup: the pattern is ours, the
    parent is a temp root only this file writes to, and everything matching it is
    either dead or older than this process. Best-effort — a locked directory is
    left for the next run rather than failing the session.
    """
    try:
        candidates = list(root.glob("lunarshroud-tests-*"))
    except OSError:
        return
    for candidate in candidates:
        if candidate == _SESSION_DATA or not candidate.is_dir():
            continue
        try:
            shutil.rmtree(candidate, ignore_errors=True)
        except OSError:
            continue
        print(f"[conftest] reclaimed stale test dir: {candidate.name}")


def pytest_sessionfinish(session, exitstatus) -> None:
    shutil.rmtree(_SESSION_DATA, ignore_errors=True)
    # 本轮的 `tmp_path` 夹具也一并删掉。它们只在这一轮有意义（失败时 pytest 自己
    # 会保留并在摘要里打印路径），跑完就没有用途；留下 2036 个文件 / 31 MB 只会让
    # 下一次运行在同一目录里再铺一遍。`pytest_configure` 开头的清扫管"上一轮被杀
    # 时的残留"，这里管"这一轮正常结束"。
    basetemp = getattr(session.config.option, "basetemp", None)
    if basetemp:
        shutil.rmtree(str(basetemp), ignore_errors=True)


# Runs once the sweep function exists; `_SESSION_DATA` was created above and is
# skipped by the sweep, so this only touches dirs from earlier processes.
_sweep_stale_test_dirs(_TEST_TEMP_ROOT)


@pytest.fixture
def stub_launch_probe(monkeypatch):
    """把启动前的能力探测固定成"探测不到"。

    用替身 Popen 模拟 llama-server 的用例都是**全局**替换
    ``subprocess.Popen``（``monkeypatch.setattr(pm.subprocess, "Popen", Fake)``），
    而 ``_validate_start`` 现在会真起一次 ``--help`` 探测（修复背景：
    冷缓存不能让不支持的 flag 直接写进命令行）。那些替身只实现了启动需要的
    ``poll/terminate/kill/wait``，没有 ``communicate`` —— 于是与探测无关的生命周期
    用例会一起崩在这里。

    显式降级比给替身补方法更诚实：这些用例测的是加锁顺序、状态机、历史落盘，
    不是能力探测。要测探测本身请直接用 ``test_server_probe.py``。
    """
    import core.process_manager as _pm
    from core.server_probe import ServerProbe

    def _stub(path, **options):
        return ServerProbe(path=str(path), probed=False, error="stubbed by test")

    monkeypatch.setattr(_pm, "probe_server_cached", _stub)
    return _stub
