"""设置页 llama-server 路径 ↔ 运行环境默认项的**双向**同步。

为什么需要这一组测试
--------------------
"用哪个 llama-server"在代码里有两个视图：``config.llama_server_path``（设置页
的裸路径）与运行环境注册表的 ``defaults.gguf``（``/api/runtimes`` 列表 + 默认项）。
只镜像一个方向会分叉：设置页改了路径、注册表默认项仍是旧构建 → 用户以为换成了
新构建，实际启动用的还是旧的，界面上看不出任何异常。

两个方向：
* 运行环境页选默认 → 镜像到 ``llama_server_path``（``sync_default_to_config_path``）
* 设置页填路径   → 镜像到注册表默认项（``sync_config_path_to_default_preference``）
"""
from __future__ import annotations

import pytest
from core import runtime_registry
from core.server_probe import ServerProbe


def _probe(path: str) -> ServerProbe:
    return ServerProbe(
        path=path,
        probed=True,
        version="0.7.0-dev (build 11929)",
        build="b11929",
        options={},
    )


@pytest.fixture
def registry(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_registry._config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(runtime_registry, "probe_server", lambda path: _probe(str(path)))
    # list_devices 会起子进程探 --list-devices；注册表测试不关心设备
    monkeypatch.setattr(runtime_registry.server_probe, "list_devices", lambda path: [])
    return runtime_registry


def _make_exe(tmp_path, name: str):
    directory = tmp_path / name
    directory.mkdir()
    exe = directory / "llama-server.exe"
    exe.write_bytes(b"fake")
    return exe


def test_setting_the_path_mirrors_into_the_registry_default(registry, tmp_path):
    """设置页写路径 → 注册表默认项跟随（本次新增的反向镜像）。"""
    vulkan = _make_exe(tmp_path, "vulkan")
    cuda = _make_exe(tmp_path, "cuda")
    vulkan_profile = registry.register_runtime(str(vulkan))
    cuda_profile = registry.register_runtime(str(cuda))
    registry.set_runtime_preferences({"defaults": {"gguf": cuda_profile["id"]}})

    synced = registry.sync_config_path_to_default_preference(str(vulkan))

    assert synced == vulkan_profile["id"]
    assert registry.get_runtime_preferences()["defaults"]["gguf"] == vulkan_profile["id"]


def test_syncing_an_already_default_path_keeps_the_same_default(registry, tmp_path):
    """Already the default: the id comes back and nothing is rewritten.

    The return value is "which profile this path **is**", not "did I change
    anything" — callers only use it to report which build the setting now points
    at. What must not happen is a second preference write or a second profile.
    """
    exe = _make_exe(tmp_path, "only")
    profile = registry.register_runtime(str(exe))
    registry.set_runtime_preferences({"defaults": {"gguf": profile["id"]}})

    assert registry.sync_config_path_to_default_preference(str(exe)) == profile["id"]
    assert len(registry.list_runtime_profiles()) == 1, "a duplicate profile appeared"
    assert registry.get_runtime_preferences()["defaults"]["gguf"] == profile["id"]


def test_syncing_an_unregistered_path_registers_it_without_probing(registry, tmp_path):
    """未注册路径必须**被登记**，但不得触发子进程探测。

    2026-12-06 用户报告："设置里常规部分登记了 llama-server 路径后系统与引擎
    不同步，还得重复登记。"

    旧行为的取舍是：同步路径不自动注册，因为注册要跑 ``--help`` 与
    ``--list-devices``（两个子进程），塞进"保存设置"会让改个端口也卡一下。
    那个成本是真的，但代价选错了——同一条事实要用户录两遍，而第二遍还得再把
    路径找一次。

    新行为把两件事拆开：**登记**（写一条 profile，不探测）在保存时立即完成，
    **探测**推迟到用户打开系统与引擎页（``POST /api/runtimes/{id}/probe``），
    那时几百毫秒是预期内的。所以这条测试同时断言两件事：入册，且没有起子进程。
    """
    stray = _make_exe(tmp_path, "stray")

    runtime_id = registry.sync_config_path_to_default_preference(str(stray))

    assert runtime_id is not None, (
        "an unregistered path must be registered by the sync, or the user has to "
        "enter the same path again in the Runtimes screen"
    )
    profiles = registry.list_runtime_profiles()
    assert [profile["id"] for profile in profiles] == [runtime_id]
    assert profiles[0]["executable_path"] == str(stray.resolve())
    assert registry.get_runtime_preferences()["defaults"]["gguf"] == runtime_id, (
        "the registered path must also become the default, or launching still uses "
        "the old build"
    )
    # Unprobed on purpose: `probe=False`. A build number means a child process ran.
    assert profiles[0]["build"] is None, (
        "saving the settings form must not run --version/--help; probing belongs to "
        "the Runtimes page"
    )


def test_syncing_empty_or_missing_path_is_a_no_op(registry, tmp_path):
    exe = _make_exe(tmp_path, "real")
    profile = registry.register_runtime(str(exe))
    registry.set_runtime_preferences({"defaults": {"gguf": profile["id"]}})

    assert registry.sync_config_path_to_default_preference("") is None
    assert registry.sync_config_path_to_default_preference("   ") is None
    assert registry.sync_config_path_to_default_preference(str(tmp_path / "nope.exe")) is None
    assert registry.get_runtime_preferences()["defaults"]["gguf"] == profile["id"]


def test_setting_the_registry_default_mirrors_into_the_path(registry, tmp_path):
    """反向：运行环境页选默认 → 设置页路径（既有行为，本条钉住成对关系）。"""
    exe = _make_exe(tmp_path, "rocm")
    profile = registry.register_runtime(str(exe))

    mirrored = registry.sync_default_to_config_path({"defaults": {"gguf": profile["id"]}})

    assert mirrored == str(exe)


def test_both_directions_converge_on_the_same_build(registry, tmp_path):
    """两个方向交替执行后，两个视图必须指向同一个可执行文件（不漂移）。"""
    first = _make_exe(tmp_path, "cpu")
    second = _make_exe(tmp_path, "openvino")
    first_profile = registry.register_runtime(str(first))
    second_profile = registry.register_runtime(str(second))

    # 用户先在设置页填了 first
    registry.sync_config_path_to_default_preference(str(first))
    assert registry.sync_default_to_config_path(registry.get_runtime_preferences()) == str(first)

    # 再在运行环境页把默认改成 second
    registry.set_runtime_preferences({"defaults": {"gguf": second_profile["id"]}})
    assert registry.sync_default_to_config_path(registry.get_runtime_preferences()) == str(second)

    # 又把设置页改回 first
    registry.sync_config_path_to_default_preference(str(first))
    assert registry.get_runtime_preferences()["defaults"]["gguf"] == first_profile["id"]
    assert registry.sync_default_to_config_path(registry.get_runtime_preferences()) == str(first)
