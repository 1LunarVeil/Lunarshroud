"""多后端（CPU / Vulkan / OpenVINO / ROCm）识别与设备枚举。

覆盖 2026-10-27 的实测事实：四个官方 Windows 预编译包是**同一个 llama.cpp
版本**——`--version` 字符串相同、`--help` 里的 GPU 选项逐字相同。因此
"这份构建能用什么加速器"无法从版本或 help 推断，只能靠 `--list-devices`
与目录/DLL 特征识别。

核心识别逻辑用 `tmp_path` 下的合成目录（模拟兄弟 DLL 与目录名）与模拟的
`--list-devices` 输出断言，保证在本地与 CI（无 `study/` 预编译包、无 GPU 驱动）
都真实执行而不是恒 skip。真实硬件枚举属于本机验收，不作为默认单测前提。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from core import runtime_registry, server_probe  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
STUDY = REPO_ROOT / "study"

VULKAN_OUTPUT = """Available devices:
  Vulkan0: AMD Radeon(TM) 610M (16280 MiB, 15466 MiB free)
  Vulkan1: NVIDIA GeForce RTX 5060 Laptop GPU (7899 MiB, 7131 MiB free)
"""

OPENVINO_OUTPUT = """Available devices:
  OPENVINO0: GGML_OPENVINO_DEVICE=CPU (selected) - AMD Ryzen 9 8945HX with Radeon Graphics         (32048 MiB, 13938 MiB free)
  OPENVINO1: GGML_OPENVINO_DEVICE=GPU.0 - NVIDIA GeForce RTX 5060 Laptop GPU (dGPU) (8150 MiB, 8150 MiB free)
  OPENVINO2: GGML_OPENVINO_DEVICE=GPU.1 - gfx1036 (iGPU) (12530 MiB, 12530 MiB free)
"""

EMPTY_OUTPUT = """Available devices:
  (none)
"""


def test_parse_device_list_reads_names_memory_and_free():
    devices = server_probe.parse_device_list(VULKAN_OUTPUT)
    assert [d["name"] for d in devices] == ["Vulkan0", "Vulkan1"]
    assert devices[0]["description"] == "AMD Radeon(TM) 610M"
    assert devices[0]["total_mib"] == 16280
    assert devices[0]["free_mib"] == 15466


def test_parse_device_list_tolerates_openvino_column_padding():
    """OpenVINO 输出用大量空格对齐，正则必须吃得住（实测原始输出即如此）。"""
    devices = server_probe.parse_device_list(OPENVINO_OUTPUT)
    assert [d["name"] for d in devices] == ["OPENVINO0", "OPENVINO1", "OPENVINO2"]
    # 设备名是 --device 的取值；描述里的后端细节原样保留，不改写不猜测
    assert "GGML_OPENVINO_DEVICE=GPU.1" in devices[2]["description"]
    assert devices[2]["total_mib"] == 12530


def test_parse_device_list_returns_empty_for_none_and_garbage():
    assert server_probe.parse_device_list(EMPTY_OUTPUT) == []
    assert server_probe.parse_device_list("") == []
    assert server_probe.parse_device_list("error: something broke") == []


def test_openvino_is_recognized_as_its_own_family():
    """回归：OpenVINO 包曾被判成 unknown。

    四个官方包 `--version` 完全一致，目录名是唯一能分辨 OpenVINO 的线索；
    兄弟 DLL `ggml-openvino.dll` 是权威信号。
    """
    assert runtime_registry._normalize_backend_family("OpenVINO") == "openvino"
    assert runtime_registry._normalize_backend_family("openvino-2026.4.1") == "openvino"
    # 不能把 OpenVINO 误判成 CPU（它同时带 ggml-cpu-* 与 CPU 设备）
    assert runtime_registry._normalize_backend_family("Intel GPU") == "unknown"


def test_rocm_amd_gfx_description_maps_to_rocm():
    assert runtime_registry._normalize_backend_family("AMD gfx1036") == "rocm"
    assert runtime_registry._normalize_backend_family("HIP") == "rocm"


def test_family_inference_uses_sibling_dlls_before_cpu(tmp_path):
    """每个 GPU 包都带 ggml-cpu-*.dll；加速器 DLL 必须先于 CPU 判定。"""
    tmp = tmp_path
    exe = tmp / "llama-server.exe"
    exe.write_bytes(b"stub")
    (tmp / "ggml-openvino.dll").write_bytes(b"stub")
    (tmp / "ggml-cpu-haswell.dll").write_bytes(b"stub")
    probe = server_probe.ServerProbe(path=str(exe), probed=True)
    info = runtime_registry._infer_backend(exe, probe, None)
    assert info["family"] == "openvino"
    assert info["framework"] == "OpenVINO"


@pytest.mark.parametrize(
    ("case_id", "subdir", "dlls", "family", "framework"),
    [
        ("case0", "official-bin-win-cpu-x64", ("ggml-cpu-haswell.dll",), "cpu", "CPU"),
        ("case1", "pack1", ("ggml-vulkan.dll", "ggml-cpu-haswell.dll"), "vulkan", "Vulkan"),
        ("case2", "pack2", ("ggml-openvino.dll", "ggml-cpu-haswell.dll"), "openvino", "OpenVINO"),
        ("case3", "pack3", ("ggml-hip.dll", "ggml-cpu-haswell.dll"), "rocm", "ROCm"),
    ],
    ids=["c0", "c1", "c2", "c3"],
)
def test_sibling_dlls_and_directory_identify_family_despite_shared_version(
    tmp_path, case_id, subdir, dlls, family, framework
):
    """四个包版本串相同、目录名中性时也必须靠兄弟 DLL 区分（不依赖 study/ 真包）。

    `case_id` 刻意用无后端字样的名字：`_infer_backend` 会把 exe 完整路径放进
    haystack，若临时目录名带 `vulkan`/`cpu` 会掩盖纯 DLL 判定的缺陷。
    """
    assert case_id.isascii() and case_id.startswith("case")
    folder = tmp_path / subdir
    folder.mkdir()
    exe = folder / "llama-server.exe"
    exe.write_bytes(b"fake")
    for name in dlls:
        (folder / name).write_bytes(b"stub")
    probe = server_probe.ServerProbe(
        path=str(exe),
        probed=True,
        version="0.7.0-dev (build 11929, commit 74a1fd3d0)",
    )
    info = runtime_registry._infer_backend(exe, probe, None)
    assert info["family"] == family
    assert info["framework"] == framework


def test_list_devices_parses_list_devices_output_by_backend_prefix(tmp_path, monkeypatch):
    """`list_devices` 调 `--list-devices` 并解析对应后端前缀；空列表原样返回。"""
    outputs = {}
    monkeypatch.setattr(
        server_probe,
        "_run",
        lambda exe, args, timeout: outputs.get(Path(exe).parent.name, "") if args == ["--list-devices"] else "",
    )
    monkeypatch.setattr(server_probe, "_DEVICES_CACHE", {})

    expected = {"p0": [], "p1": VULKAN_OUTPUT, "p2": OPENVINO_OUTPUT}
    results = {}
    for key, text in expected.items():
        folder = tmp_path / key
        folder.mkdir()
        exe = folder / "llama-server.exe"
        exe.write_bytes(b"fake")
        outputs[key] = text
        results[key] = server_probe.list_devices(exe)

    assert results["p0"] == []
    assert [d["name"] for d in results["p1"]] == ["Vulkan0", "Vulkan1"]
    assert all(d["name"].startswith("Vulkan") for d in results["p1"])
    assert [d["name"] for d in results["p2"]] == ["OPENVINO0", "OPENVINO1", "OPENVINO2"]


def test_auto_display_names_distinguish_builds_with_identical_versions(tmp_path, monkeypatch):
    """运行环境列表里三个构建不能都叫同一个版本串。

    2026-10-27 实测：CPU/Vulkan/OpenVINO 三包都注册后，列表显示三行一模一样的
    "0.7.0-dev (build 11929, commit 74a1fd3d0)" —— 用户无从选择，也无法确认
    "设为默认"究竟选中了哪个。自动生成的显示名必须带后端族。
    """
    monkeypatch.setattr(runtime_registry._config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(
        runtime_registry,
        "probe_server",
        lambda path: server_probe.ServerProbe(
            path=str(path),
            probed=True,
            version="0.7.0-dev (build 11929, commit 74a1fd3d0)",
            build="b11929",
            options={},
        ),
    )
    monkeypatch.setattr(runtime_registry.server_probe, "list_devices", lambda path: [])

    names = []
    for family in ("cpu", "vulkan", "openvino"):
        directory = tmp_path / f"llama-b11929-bin-win-{family}-x64"
        directory.mkdir()
        exe = directory / "llama-server.exe"
        exe.write_bytes(b"fake")
        names.append(runtime_registry.register_runtime(str(exe))["display_name"])

    assert len(set(names)) == len(names), f"显示名重复，无法区分构建：{names}"
    assert any("VULKAN" in name for name in names)
    assert any("OPENVINO" in name for name in names)


# ---------------------------------------------------------------------------
# 运行环境可用性与修复（2026-12-04：exe 被移动后整页报错且无法恢复）
# ---------------------------------------------------------------------------

def _probe(path: str) -> server_probe.ServerProbe:
    return server_probe.ServerProbe(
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
    monkeypatch.setattr(runtime_registry.server_probe, "list_devices", lambda path: [])
    return runtime_registry


def _make_exe(tmp_path, name: str) -> Path:
    directory = tmp_path / name
    directory.mkdir()
    exe = directory / "llama-server.exe"
    exe.write_bytes(b"fake")
    return exe


def test_runtime_availability_reports_ok_and_missing(registry, tmp_path):
    """可用性必须按**当前磁盘**判定，而不是注册时的旧状态。"""
    exe = _make_exe(tmp_path, "cuda")
    profile = registry.register_runtime(str(exe))

    ok = registry.runtime_availability(profile)
    assert ok == {"executable_exists": True, "available": True, "availability_reason": None}

    exe.unlink()
    missing = registry.runtime_availability(profile)
    assert missing["executable_exists"] is False
    assert missing["available"] is False
    assert "executable missing" in missing["availability_reason"]
    # 持久化 status 仍是 ok —— 这正是前端不能再只看 status 的原因
    assert profile["status"] == "ok"


def test_runtime_availability_reports_probe_failure(registry, tmp_path):
    exe = _make_exe(tmp_path, "broken")
    profile = registry.register_runtime(str(exe))
    profile["status"] = "probe_failed"
    profile["probe"] = {"probed": False, "error": "exit code 1"}

    result = registry.runtime_availability(profile)
    assert result["executable_exists"] is True
    assert result["available"] is False
    assert "probe failed" in result["availability_reason"]
    assert "exit code 1" in result["availability_reason"]


def test_list_runtimes_route_reports_availability(registry, tmp_path):
    """``GET /api/runtimes`` 直接带可用性，前端无需自行猜测。"""
    import asyncio

    from api import runtimes as runtimes_api

    exe = _make_exe(tmp_path, "route")
    registry.register_runtime(str(exe))
    exe.unlink()

    payload = asyncio.run(runtimes_api.api_list_runtimes())
    assert len(payload["runtimes"]) == 1
    item = payload["runtimes"][0]
    assert item["available"] is False
    assert item["executable_exists"] is False
    assert "executable missing" in item["availability_reason"]


def test_relocate_runtime_keeps_the_profile_id_and_points_at_the_new_exe(registry, tmp_path):
    """重新定位：id 不变、路径更新、默认偏好继续有效。"""
    old_exe = _make_exe(tmp_path, "old")
    new_exe = _make_exe(tmp_path, "new")
    profile = registry.register_runtime(str(old_exe))
    registry.set_runtime_preferences({"defaults": {"gguf": profile["id"]}})
    old_exe.unlink()

    relocated = registry.relocate_runtime(profile["id"], str(new_exe))

    assert relocated["id"] == profile["id"]
    assert relocated["executable_path"] == str(new_exe.resolve())
    assert registry.runtime_availability(relocated)["available"] is True
    stored = registry.get_runtime_profile(profile["id"])
    assert stored is not None
    assert stored["executable_path"] == str(new_exe.resolve())
    # 默认偏好没有被改写到另一个 id
    assert registry.get_runtime_preferences()["defaults"]["gguf"] == profile["id"]


def test_relocate_runtime_merges_into_an_existing_profile(registry, tmp_path):
    """新路径已经注册过时合并到已有 profile，并迁移默认偏好，避免重复记录。"""
    old_exe = _make_exe(tmp_path, "moved")
    existing_exe = _make_exe(tmp_path, "already-registered")
    moved = registry.register_runtime(str(old_exe))
    existing = registry.register_runtime(str(existing_exe))
    registry.set_runtime_preferences({"defaults": {"gguf": moved["id"]}})
    old_exe.unlink()

    merged = registry.relocate_runtime(moved["id"], str(existing_exe))

    assert merged["id"] == existing["id"]
    assert registry.get_runtime_profile(moved["id"]) is None
    assert registry.get_runtime_preferences()["defaults"]["gguf"] == existing["id"]
    assert len(registry.list_runtime_profiles()) == 1
