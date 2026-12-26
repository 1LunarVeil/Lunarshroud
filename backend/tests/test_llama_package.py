"""llama.cpp 集成包识别、缺口分类与绑定。

钉住三类事实：

* 识别是**读目录**得出的，不是猜：runtime/server 分层、版本串、构建特征。
* 缺口分四类且互不混淆；``ready``（本机可用）与 ``distributable``（可分发）是
  两个问题，混成一个会让用户要么看不到真问题、要么被无关告警淹没。
* 绑定走既有运行环境注册表，不新开第二条启动路径。

对 ``study/`` 下真实预编译包直接断言（本机实测）；不存在则跳过——测试不写死
机器路径（AGENTS §6.6）。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from core import llama_package, runtime_registry  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
STUDY = REPO_ROOT / "study"
# Captured before the autouse fixture below replaces it, for the one test that
# exercises the real lookup.
_REAL_LOADER_SEARCH_DIRS = llama_package._loader_search_dirs


def _pe_stub(machine: int = 0x8664) -> bytes:
    """Smallest byte string that :func:`llama_package.pe_machine` reads as a PE image.

    Tests need *shaped* files, not real binaries: the inventory reads the COFF
    machine field, so a file of `b"x"` would be classified as "not a PE" and every
    fixture would fail for a reason the test is not about.
    """
    header = bytearray(0x40)
    header[0:2] = b"MZ"
    header[0x3C:0x40] = (0x40).to_bytes(4, "little")
    return bytes(header) + b"PE\0\0" + machine.to_bytes(2, "little") + b"\0" * 64


def _write(path: Path, data: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


@pytest.fixture(autouse=True)
def host_runtime_dirs(monkeypatch):
    """Control where the **host** keeps runtime libraries (System32 and PATH).

    Without this seam the result depends on the machine running the suite: "a CUDA
    package without bundled cuBLAS reports a runtime gap" would pass only on a
    machine with no CUDA Toolkit installed, and fail on one that has it on PATH.

    Default is "the host has nothing", so a gap can only come from the package.
    Returns a setter: ``host_runtime_dirs(system=[...], path=[...])``.
    """
    state: dict[str, list[Path]] = {"system": [], "path": []}
    monkeypatch.setattr(
        llama_package, "_loader_search_dirs", lambda: (state["system"], state["path"])
    )

    def set_dirs(*, system=(), path=()) -> None:
        state["system"] = [Path(item) for item in system]
        state["path"] = [Path(item) for item in path]

    return set_dirs


def _fake_package(root: Path, *, backend: str | None = "ggml-cuda.dll") -> Path:
    """A directory shaped like a build output, without any real binaries.

    Ships its OpenMP runtime, as the official packages do (measured on the b13171
    packages in ``study/``: every one carries ``libomp.dll``).
    """
    for name in (
        "llama.dll",
        "llama-common.dll",
        "ggml.dll",
        "ggml-base.dll",
        "ggml-cpu.dll",
        "mtmd.dll",
        "llama-server-impl.dll",
        "libomp.dll",
    ):
        _write(root / name)
    # The entry point must *read* as a PE image: the inventory checks the machine
    # type before probing, precisely so a cross-architecture package is rejected
    # with "wrong architecture" instead of a misleading "missing DLL".
    _write(root / "llama-server.exe", _pe_stub())
    if backend:
        _write(root / backend)
    return root


# ========== 分层与完整性 ==========


def test_the_runtime_layer_includes_the_unprefixed_core_dlls(tmp_path, runnable_probe):
    """`llama.dll` / `ggml.dll` / `mtmd.dll` 没有统一前缀。

    曾把它们按"llama- 前缀"归类，于是被整条丢掉，报告随后声称"缺少 llama.dll"，
    而该文件就在目录里 —— 一份完整构建被判成缺组件。
    """
    root = _fake_package(tmp_path / "pkg")
    manifest = llama_package.detect_package(root)

    runtime = set(manifest["layers"]["runtime"])
    assert {"llama.dll", "ggml.dll", "mtmd.dll", "ggml-base.dll"} <= runtime
    assert "llama-server.exe" not in runtime
    assert set(manifest["layers"]["server"]) == {"llama-server.exe", "llama-server-impl.dll"}
    component_gaps = [g for g in manifest["gaps"] if g["category"] == "component"]
    assert component_gaps == [], f"a complete closure must not report component gaps: {component_gaps}"


def test_a_missing_server_impl_is_a_component_gap(tmp_path):
    """薄壳 exe 没有 impl.dll 就加载不了 —— 必须是组件缺口，不能算"就绪"。"""
    root = _fake_package(tmp_path / "pkg")
    (root / "llama-server-impl.dll").unlink()

    manifest = llama_package.detect_package(root)

    keys = [g["key"] for g in manifest["gaps"] if g["category"] == "component"]
    assert keys == ["core"]
    detail = next(g["detail"] for g in manifest["gaps"] if g["key"] == "core")
    assert "llama-server-impl.dll" in detail
    assert manifest["ready"] is False


def test_test_binaries_are_listed_but_never_bound(tmp_path):
    """`test-*.exe` 属于上游回归工具。出现在清单里便于解释"这目录是什么"，
    但它们不能让一个只有测试的目录看起来可用。"""
    root = _fake_package(tmp_path / "pkg")
    _write(root / "test-backend-ops.exe")

    manifest = llama_package.detect_package(root)

    assert "test-backend-ops.exe" in manifest["layers"]["test"]
    assert "test-backend-ops.exe" not in manifest["capabilities"]


# ========== 缺口四分类 ==========


def test_cuda_build_without_bundled_runtime_reports_runtime_gaps(tmp_path, host_runtime_dirs):
    """CUDA 构建不随包分发 cublas、本机也没有时，是 **runtime** 缺口，不是组件缺口：
    用户要装的是运行时，不是换一个包。"""
    host_runtime_dirs(system=[], path=[])
    root = _fake_package(tmp_path / "pkg", backend="ggml-cuda.dll")

    manifest = llama_package.detect_package(root)

    runtime_gaps = {g["key"]: g for g in manifest["gaps"] if g["category"] == "runtime"}
    assert any("cublas" in key for key in runtime_gaps), runtime_gaps
    assert all(g["resolution"] == "missing" for g in runtime_gaps.values())
    assert all("缺少" in g["detail"] for g in runtime_gaps.values())
    assert all(g["blocks"] == ["chat"] for g in runtime_gaps.values())


def test_a_cpu_only_package_does_not_report_cuda_runtime_gaps(tmp_path, host_runtime_dirs):
    """反向：没有 CUDA 后端的包去要求 cublas 是噪声，会把真问题淹掉。"""
    host_runtime_dirs(system=[], path=[])
    root = _fake_package(tmp_path / "pkg", backend=None)

    manifest = llama_package.detect_package(root)

    runtime_gaps = [g for g in manifest["gaps"] if g["category"] == "runtime"]
    assert not any("cublas" in g["key"] for g in runtime_gaps), runtime_gaps


def test_a_runtime_library_found_only_on_path_runs_here_but_is_not_distributable(
    tmp_path, host_runtime_dirs, runnable_probe
):
    """只在本机 PATH 上找得到 ≠ 缺少。

    实测（2026-12-12，装有 CUDA 13.3 的机器）：`cublas64_13.dll` 在 CUDA Toolkit
    自己的 `bin` 目录里、靠 PATH 可达，不在 System32。只查 System32 的报告写着
    "缺少 cuBLAS 运行库"，而同一个包此刻正用 CUDA 后端跑语音合成。
    正确的说法是"本机能跑，换一台没装的机器会缺"：是缺口（不能分发），但不阻塞。
    """
    toolkit = tmp_path / "CUDA" / "v13.3" / "bin"
    _write(toolkit / "cublas64_13.dll")
    _write(toolkit / "cublasLt64_13.dll")
    host_runtime_dirs(path=[toolkit])
    root = _fake_package(tmp_path / "pkg")

    manifest = llama_package.detect_package(root)

    runtime = {g["key"]: g for g in manifest["gaps"] if g["category"] == "runtime"}
    assert runtime and all("cublas" in key for key in runtime), runtime
    assert all(g["resolution"] == "path" for g in runtime.values())
    # 两种缺口要不同的修法，措辞不能混
    assert all("缺少" not in g["detail"] for g in runtime.values())
    assert all(g["blocks"] == [] for g in runtime.values())
    assert manifest["ready"] is True
    assert manifest["distributable"] is False


def test_a_bundled_runtime_library_wins_over_the_host(tmp_path, host_runtime_dirs):
    """随包带着的库不产生任何缺口，哪怕宿主机上哪里都没有（官方包的形态）。"""
    host_runtime_dirs(system=[], path=[])
    root = _fake_package(tmp_path / "pkg")
    _write(root / "cublas64_13.dll")
    _write(root / "cublasLt64_13.dll")

    manifest = llama_package.detect_package(root)

    assert not [g for g in manifest["gaps"] if g["category"] == "runtime"]


def test_a_system_provided_runtime_library_is_satisfied(tmp_path, host_runtime_dirs):
    """System32 里的 MSVC 运行库（`vcomp140.dll`）算满足：它随 VC 可再发行组件来，
    是 Windows 上的标准前提，本机自建的包就是这种形态（不带 libomp.dll）。"""
    system32 = tmp_path / "System32"
    _write(system32 / "VCOMP140.DLL")
    host_runtime_dirs(system=[system32])
    root = _fake_package(tmp_path / "pkg", backend=None)  # 纯 CPU 包：只剩 OpenMP 这一项
    (root / "libomp.dll").unlink()

    manifest = llama_package.detect_package(root)

    assert not [g for g in manifest["gaps"] if g["category"] == "runtime"]


def test_loader_search_skips_empty_relative_and_missing_path_entries(tmp_path, monkeypatch):
    """PATH 里的空项与相对项按当前目录解析，查它们等于在任意目录里找 DLL ——
    与 `server_probe.which_on_path` 同一条规则。

    这个用例测的是查找函数本身，所以要把自动夹具换下的真函数换回来。
    """
    real = tmp_path / "toolkit"
    _write(real / "cublas64_13.dll")
    monkeypatch.setenv("SystemRoot", str(tmp_path / "no-windows"))
    monkeypatch.setenv(
        "PATH", os.pathsep.join([str(real), "", "relative\\bin", str(tmp_path / "absent")])
    )
    monkeypatch.setattr(llama_package, "_loader_search_dirs", _REAL_LOADER_SEARCH_DIRS)

    system, path_dirs = llama_package._loader_search_dirs()

    assert system == []
    assert path_dirs == [real]
    package = tmp_path / "pkg"
    package.mkdir()
    assert llama_package._locate_runtime_dep(package, r"^cublas64_\d+\.dll$") == "path"


def test_single_cpu_variant_is_a_build_gap_not_a_component_gap(tmp_path, runnable_probe):
    """只有一个 `ggml-cpu.dll` = 按构建机指令集编译、无运行时回退。
    这是**构建方式**的问题（要重编），不是缺文件。"""
    root = _fake_package(tmp_path / "pkg")

    manifest = llama_package.detect_package(root)

    build_keys = [g["key"] for g in manifest["gaps"] if g["category"] == "build"]
    assert "cpu-single-variant" in build_keys
    assert manifest["build_flags"]["cpu_multiversion"] is False
    # 仍可以本机启动；只是不能分发
    assert manifest["ready"] is True
    assert manifest["distributable"] is False


def test_per_microarchitecture_cpu_dlls_count_as_multiversion(tmp_path):
    root = _fake_package(tmp_path / "pkg")
    _write(root / "ggml-cpu-haswell.dll")
    _write(root / "ggml-cpu-zen4.dll")

    manifest = llama_package.detect_package(root)

    assert manifest["build_flags"]["cpu_variants"] == 2
    assert manifest["build_flags"]["cpu_multiversion"] is True
    assert "cpu-single-variant" not in [g["key"] for g in manifest["gaps"]]


def test_cuda_without_ptx_reports_the_single_arch_gap(tmp_path):
    """没有 PTX = 只带构建机那一代 GPU 的 SASS。这是**实测信号**，不是猜。"""
    root = _fake_package(tmp_path / "pkg")
    _write(root / "ggml-cuda.dll", b"no ptx markers here")

    manifest = llama_package.detect_package(root)

    assert manifest["build_flags"]["cuda_has_ptx"] is False
    assert "cuda-single-arch" in [g["key"] for g in manifest["gaps"]]


def test_cuda_with_ptx_does_not_report_the_single_arch_gap(tmp_path):
    root = _fake_package(tmp_path / "pkg")
    _write(root / "ggml-cuda.dll", b"....version 8.0 .target sm_120a\n")

    manifest = llama_package.detect_package(root)

    assert manifest["build_flags"]["cuda_has_ptx"] is True
    assert "cuda-single-arch" not in [g["key"] for g in manifest["gaps"]]


def test_unknown_ptx_is_not_reported_as_absent(tmp_path):
    """读不到 ≠ 没有。文件过大或读失败时报 None，不能当成"确认没有 PTX"。"""
    root = _fake_package(tmp_path / "pkg")
    (root / "ggml-cuda.dll").unlink()

    manifest = llama_package.detect_package(root, )

    assert manifest["build_flags"]["cuda_has_ptx"] is None
    assert "cuda-single-arch" not in [g["key"] for g in manifest["gaps"]]


def test_gaps_are_grouped_into_four_stable_buckets(tmp_path):
    """四个桶恒在。页面按固定形状渲染，不需要判断键是否存在。"""
    root = _fake_package(tmp_path / "pkg")
    manifest = llama_package.detect_package(root)

    buckets = llama_package.gaps_by_category(manifest)

    assert set(buckets) == {"component", "runtime", "model", "build"}


# ========== 缺口带稳定的码；模型侧缺口在读取时产生 ==========


def test_every_gap_carries_a_code_the_page_can_translate(tmp_path, host_runtime_dirs):
    """`detail` 是中文、写给接口与日志的；页面可能是英文界面。

    所以每条缺口都带一个稳定的 `code`（页面按 `packages.gapText.<code>` 取译文）
    与插值用的 `params`。没有码的缺口在英文界面里只能原样显示中文。
    """
    host_runtime_dirs(system=[], path=[])
    root = _fake_package(tmp_path / "pkg")
    (root / "llama-server-impl.dll").unlink()
    (root / "ggml-cpu.dll").unlink()

    manifest = llama_package.detect_package(root)

    gaps = manifest["gaps"]
    assert gaps
    assert all(g["code"] in llama_package.GAP_CODES for g in gaps), gaps
    assert all(isinstance(g["params"], dict) for g in gaps)
    assert gaps[0]["code"] == "component.core"
    assert "ggml-cpu.dll" in gaps[0]["params"]["missing"]


def test_the_registered_codes_are_exactly_the_ones_the_module_emits():
    """码表不能靠记忆维护：新增一条码而忘了登记，这里会红。

    登记表是对账门禁的输入（每个码在两份字典里都要有译文，见下一条）。
    """
    source = Path(llama_package.__file__).read_text(encoding="utf-8")
    emitted = set(re.findall(r'"((?:component|runtime|build)\.[A-Za-z][A-Za-z.]*)"', source))

    assert emitted == set(llama_package.GAP_CODES), emitted ^ set(llama_package.GAP_CODES)


def test_each_gap_code_has_a_translation_in_both_dictionaries():
    """对账：后端能发出的每个缺口码，在中英两份字典里都要有译文。

    key 是动态拼出来的（`packages.gapText.${code}`），i18n 的静态扫描抓不到，
    所以这条对账是它唯一的门禁。缺译文的码会在页面上原样显示 key。
    """
    text = (REPO_ROOT / "ui" / "src" / "lib" / "i18n" / "extra.ts").read_text(encoding="utf-8")
    chinese, english = text.split("export const EN_US_EXTRA", 1)
    codes = sorted(llama_package.GAP_CODES)
    missing = [
        f"{code} ({language})"
        for code in codes
        for language, block in (("zh", chinese), ("en", english))
        if f"'packages.gapText.{code}'" not in block
    ]
    assert not missing, missing

    # 运行库名是缺口文案的插值（`packages.dep.<name>`），同样要对账
    for _, _, short_name in llama_package._RUNTIME_DEPS:
        key = f"'packages.dep.{short_name}'"
        assert key in chinese and key in english, short_name


# ========== 接入状态：包里有 ≠ 启动器会用 ==========


def _full_package(root: Path) -> Path:
    """A build output that ships every tool the detector knows."""
    _fake_package(root)
    for tool in (
        "llama-quantize.exe",
        "llama-bench.exe",
        "llama-fit-params.exe",
        "llama-gguf-split.exe",
        "llama-imatrix.exe",
        "llama-tts.exe",
    ):
        _write(root / tool)
    return root


def test_a_tool_the_package_ships_is_not_a_tool_the_launcher_runs(tmp_path, host_runtime_dirs):
    """包里带着 llama-quantize.exe，不等于启动器会去跑它。

    报告必须把两者分开说：对话、向量、显存预演这些有真实路径的是"已接入"；语音
    （已搁置）、量化、性能测试这些只是清点到了的是"已识别，尚未接入"。此前 `capabilities` 只是一个
    不分轻重的列表，页面也不显示，用户无从知道哪些工具自己根本用不上。
    """
    host_runtime_dirs(system=[], path=[])
    manifest = llama_package.detect_package(_full_package(tmp_path / "pkg"))
    status = {row["name"]: row["status"] for row in manifest["interfaces"]}

    assert status == {
        "chat": "wired",
        "openai.chat.completions": "wired",
        "openai.completions": "wired",
        "embedding": "wired",
        "media": "registered",
        "speech": "registered",
        "quantize": "registered",
        "bench": "registered",
        "fit-params": "wired",
        "gguf-split": "registered",
        "imatrix": "registered",
    }
    # One row per capability, in the same order, and nothing outside the name table.
    assert [row["name"] for row in manifest["interfaces"]] == manifest["capabilities"]
    assert set(manifest["capabilities"]) == set(llama_package.CAPABILITIES)


def test_a_tool_the_package_does_not_ship_has_no_row(tmp_path, host_runtime_dirs):
    host_runtime_dirs(system=[], path=[])
    manifest = llama_package.detect_package(_fake_package(tmp_path / "pkg"))

    names = {row["name"] for row in manifest["interfaces"]}
    assert {"quantize", "fit-params", "bench"}.isdisjoint(names)
    assert {"chat", "embedding", "speech"} <= names


def test_the_wired_label_is_recomputed_on_read_not_trusted_from_the_file():
    """存下来的清单可能比读它的代码旧。

    启动器后来接通了某个工具，旧清单不能一直说"未接入"，直到用户重新识别一遍。
    """
    saved = {
        "capabilities": ["chat", "quantize"],
        "interfaces": [
            {"name": "chat", "status": "registered"},
            {"name": "quantize", "status": "wired"},
        ],
    }

    merged = llama_package.with_live_gaps(saved)

    assert merged["interfaces"] == [
        {"name": "chat", "status": "wired"},
        {"name": "quantize", "status": "registered"},
    ]


def test_an_interface_stays_wired_only_while_the_path_that_runs_it_exists():
    """`wired` 是对启动器的断言。路径被删掉后，标签必须跟着变红，而不是留在页面上。"""
    backend = Path(llama_package.__file__).resolve().parents[1]

    for name, (owner, marker) in llama_package.WIRED_INTERFACES.items():
        path = backend / owner
        assert path.is_file(), f"{name}: {owner} is gone; drop the entry"
        assert marker in path.read_text(encoding="utf-8"), (
            f"{name}: {owner} no longer contains {marker!r}; drop the entry"
        )


def test_the_wired_table_names_only_capabilities_the_detector_can_report():
    assert set(llama_package.WIRED_INTERFACES) <= set(llama_package.CAPABILITIES)


def test_every_interface_the_report_can_name_has_a_label_in_both_dictionaries():
    """入口名同样是动态拼的 key（`packages.interface.<name>`），静态扫描抓不到缺译文。"""
    text = (REPO_ROOT / "ui" / "src" / "lib" / "i18n" / "extra.ts").read_text(encoding="utf-8")
    chinese, english = text.split("export const EN_US_EXTRA", 1)

    missing = [
        f"{name} ({language})"
        for name in llama_package.CAPABILITIES
        for language, block in (("zh", chinese), ("en", english))
        if f"'packages.interface.{name}'" not in block
    ]
    assert not missing, missing


def test_the_model_bucket_is_not_filled_by_speech_when_voice_is_shelved(tmp_path, host_runtime_dirs):
    """语音全关后，包报告不得在读取时注入 `model.speech.*` 缺口。

    四桶结构仍保持存在（`model` 桶为空列表），`interfaces` 仍按读取时重算，
    但启动器没有语音路径，不能再向用户索要 TTS 模型或 mmproj。
    """
    host_runtime_dirs(system=[], path=[])
    root = _fake_package(tmp_path / "pkg")
    manifest = llama_package.detect_package(root)

    assert "speech" in manifest["capabilities"]
    merged = llama_package.with_live_gaps(manifest)
    assert [g for g in merged["gaps"] if g["category"] == "model"] == []
    assert merged["gaps_by_category"]["model"] == []
    speech_iface = next(row for row in merged["interfaces"] if row["name"] == "speech")
    assert speech_iface["status"] == "registered"
    assert merged["ready"] == manifest["ready"]
    assert merged["distributable"] == manifest["distributable"]


def test_a_package_without_mtmd_does_not_report_speech_capability(tmp_path, host_runtime_dirs):
    """没有 mtmd 的包不报告 `speech` 构建能力，`model` 桶同样为空。"""
    host_runtime_dirs(system=[], path=[])
    root = _fake_package(tmp_path / "pkg")
    (root / "mtmd.dll").unlink()
    manifest = llama_package.detect_package(root)

    assert "speech" not in manifest["capabilities"]
    merged = llama_package.with_live_gaps(manifest)
    assert merged["gaps_by_category"]["model"] == []


def test_a_cross_architecture_package_is_rejected_before_probing(tmp_path, monkeypatch):
    """arm64 包在 x64 主机上必须报"架构不符"，不是"缺 DLL"。

    跨架构的 exe 在加载器里失败，症状与"缺运行时库"完全一样。先判架构，用户
    才会去下对应的包，而不是去装一堆 redistributable。
    """
    monkeypatch.setattr(llama_package, "host_machine", lambda: "x64")
    root = _fake_package(tmp_path / "pkg")
    _write(root / "llama-server.exe", _pe_stub(0xAA64))  # arm64

    manifest = llama_package.detect_package(root)

    gap = next(g for g in manifest["gaps"] if g["key"] == "architecture")
    assert "arm64" in gap["detail"] and "x64" in gap["detail"]
    assert manifest["ready"] is False
    # 未探测：跑一个跨架构 exe 只会得到误导性的加载器错误
    assert manifest["probes"] == []


def test_a_matching_architecture_is_probed_normally(tmp_path, monkeypatch):
    monkeypatch.setattr(llama_package, "host_machine", lambda: "x64")
    root = _fake_package(tmp_path / "pkg")

    manifest = llama_package.detect_package(root)

    assert not [g for g in manifest["gaps"] if g["key"] == "architecture"]


def test_a_non_pe_entry_point_is_named_as_such(tmp_path, monkeypatch):
    """包装脚本、下载了一半的文件：要说"不是 PE"，不要说"架构未知"。"""
    monkeypatch.setattr(llama_package, "host_machine", lambda: "x64")
    root = _fake_package(tmp_path / "pkg")
    _write(root / "llama-server.exe", b"@echo off\n")

    manifest = llama_package.detect_package(root)

    gap = next(g for g in manifest["gaps"] if g["key"] == "architecture")
    assert "PE" in gap["detail"]
    assert manifest["ready"] is False


def test_opencl_adreno_backend_is_recognised(tmp_path):
    """Adreno 包用 `ggml-opencl.dll`，不是 OpenVINO 的 Intel 路径。"""
    root = _fake_package(tmp_path / "pkg", backend="ggml-opencl.dll")

    manifest = llama_package.detect_package(root)

    assert "ggml-opencl.dll" in manifest["build_flags"]["backends"]
    assert "ggml-opencl.dll" in manifest["layers"]["runtime"]


# ========== 探针的子进程语义（AGENTS §2.76 第 7 条） ==========


class _RecordingProcess:
    """Enough of ``subprocess.Popen`` for ``_probe`` to run against."""

    def __init__(self, *, hang_once: bool = False) -> None:
        self.returncode = 0
        self._hang_once = hang_once

    def communicate(self, timeout=None):
        if self._hang_once:
            self._hang_once = False
            raise subprocess.TimeoutExpired(cmd="llama-server.exe", timeout=timeout or 0)
        return b"version: 1.1.1", b""

    def poll(self):
        return self.returncode

    def kill(self):
        self.returncode = 1

    def wait(self, timeout=None):
        return self.returncode


def test_the_probe_spawns_a_package_binary_like_server_probe_does(tmp_path, monkeypatch):
    """集成包是第三方构建：把它跑起来的规矩与 `server_probe._run` 相同。

    不变量写着"复用同一套 spawn 语义"，此前没有任何测试钉住它 —— 写了规则、
    没有裁判。
    """
    import os

    monkeypatch.setenv("LUNARSHROUD_SESSION_TOKEN", "t" * 64)
    seen: dict = {}

    def fake_popen(argv, **kwargs):
        seen["argv"], seen["kwargs"] = argv, kwargs
        return _RecordingProcess()

    monkeypatch.setattr(llama_package.subprocess, "Popen", fake_popen)
    exe = _write(tmp_path / "pkg" / "llama-server.exe", _pe_stub())

    result = llama_package._probe(exe, ["--version"])

    assert (result.ok, result.text) == (True, "version: 1.1.1")
    assert seen["argv"] == [str(exe), "--version"], "argv is a list; no shell parses it"
    kwargs = seen["kwargs"]
    assert "shell" not in kwargs
    assert kwargs["cwd"] == str(exe.parent), "the DLL search order must not reach another CWD"
    assert kwargs["stdin"] == subprocess.DEVNULL
    env = kwargs["env"]
    assert not [key for key in env if key.upper().startswith("LUNARSHROUD_")], env
    # PATH stays: a CUDA Toolkit keeps cublas on it (see _loader_search_dirs)
    assert env["PATH"] == os.environ["PATH"]
    if os.name == "nt":
        assert kwargs["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)


def test_a_hung_probe_is_killed_with_its_whole_tree(tmp_path, monkeypatch):
    """超时必须回收整棵进程树。只杀直接子进程时，握着继承管道的孙进程会让
    communicate() 无限等（server_probe 那边实测挂起过 585 秒）。"""
    killed: list = []
    process = _RecordingProcess(hang_once=True)
    monkeypatch.setattr(llama_package.subprocess, "Popen", lambda argv, **kwargs: process)
    monkeypatch.setattr(
        llama_package.server_probe, "_terminate_probe_tree", lambda proc: killed.append(proc)
    )
    exe = _write(tmp_path / "pkg" / "llama-server.exe", _pe_stub())

    result = llama_package._probe(exe, ["--version"], timeout=0.01)

    assert (result.ok, result.error) == (False, "timed out")
    assert killed == [process]


@pytest.fixture
def runnable_probe(monkeypatch):
    """Make the stub ``llama-server.exe`` answer ``--version``.

    The fixtures are shaped files, not binaries. Unpatched, the probe cannot start
    them and — correctly — the package is reported as not usable on this machine.
    A test that is about something else and needs a usable package asks for this.
    """
    monkeypatch.setattr(
        llama_package,
        "_probe",
        lambda exe, args, *, timeout=llama_package.PROBE_TIMEOUT: llama_package.ProbeResult(
            name=exe.name,
            ok=True,
            exit_code=0,
            text="version: 1.1.1 (build 13127, commit 9f66f5259)\nbuilt with MSVC 19.51",
        ),
    )


def _failing_probe(**result):
    return lambda exe, args, *, timeout=0: llama_package.ProbeResult(
        name=exe.name, ok=False, **result
    )


def test_a_failed_version_probe_is_a_gap_not_a_pass(tmp_path, host_runtime_dirs, monkeypatch):
    """探针失败不能算通过。

    `--version` 以**未归类**的退出码结束（崩溃、加载器错误表之外的任何原因）时，
    清单此前照常报 ``ready=True``：入口程序在本机根本跑不起来，报告却说"本机可用"。
    读不到不是通过。
    """
    host_runtime_dirs(system=[], path=[])
    monkeypatch.setattr(llama_package, "_probe", _failing_probe(exit_code=-1073741819))
    root = _fake_package(tmp_path / "pkg")

    manifest = llama_package.detect_package(root)

    gap = next(g for g in manifest["gaps"] if g["code"] == "component.probeFailed")
    assert gap["category"] == "component"
    assert gap["blocks"] == ["chat", "speech", "embedding"]
    assert manifest["ready"] is False


def test_a_version_probe_that_cannot_start_is_a_gap(tmp_path, host_runtime_dirs, monkeypatch):
    host_runtime_dirs(system=[], path=[])
    monkeypatch.setattr(
        llama_package, "_probe", _failing_probe(error="could not start: [WinError 5] denied")
    )
    root = _fake_package(tmp_path / "pkg")

    manifest = llama_package.detect_package(root)

    gap = next(g for g in manifest["gaps"] if g["code"] == "component.probeFailed")
    assert "denied" in gap["params"]["reason"]
    assert manifest["ready"] is False


def test_a_hanging_version_probe_is_reported_as_a_timeout(tmp_path, host_runtime_dirs, monkeypatch):
    """卡死与"跑不起来"是两种修法，措辞不能混。"""
    host_runtime_dirs(system=[], path=[])
    monkeypatch.setattr(llama_package, "_probe", _failing_probe(error="timed out"))
    root = _fake_package(tmp_path / "pkg")

    manifest = llama_package.detect_package(root)

    codes = [g["code"] for g in manifest["gaps"] if g["category"] == "component"]
    assert codes == ["component.probeTimedOut"]
    assert manifest["ready"] is False


def test_a_loader_failure_is_classified_before_the_generic_probe_failure(
    tmp_path, host_runtime_dirs, monkeypatch
):
    """加载器退出码有更具体的说法（缺 DLL / 位数不符），不被笼统的"探针失败"盖住。"""
    host_runtime_dirs(system=[], path=[])
    monkeypatch.setattr(llama_package, "_probe", _failing_probe(exit_code=0xC0000135))
    root = _fake_package(tmp_path / "pkg")

    manifest = llama_package.detect_package(root)

    codes = {g["code"] for g in manifest["gaps"]}
    assert "runtime.loader.dllNotFound" in codes
    assert "component.probeFailed" not in codes
    assert manifest["ready"] is False


# ========== 目录校验 ==========


def test_a_directory_that_is_not_a_build_is_rejected_with_a_readable_error(tmp_path):
    """把含上千文件的父目录当成 build/bin 是常见误选。必须给出可读的错误。"""
    root = tmp_path / "huge"
    root.mkdir()
    for index in range(llama_package.MAX_PACKAGE_FILES + 1):
        _write(root / f"file-{index}.bin")

    with pytest.raises(llama_package.PackageError, match="build/bin"):
        llama_package.detect_package(root)


def test_a_relative_path_is_rejected(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match="absolute"):
        llama_package.detect_package("relative/pkg")


def test_a_missing_directory_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="does not exist"):
        llama_package.detect_package(tmp_path / "nope")


# ========== 绑定 ==========


def test_binding_registers_the_packages_own_server_through_the_registry(tmp_path, monkeypatch):
    """绑定不新开启动路径：它把包里的 llama-server.exe 交给既有注册表。

    这样 argv 构造、端口预留、环境清洗、停止逻辑都只有一份实现。
    """
    # Patch the module, not a copied constant: `llama_package` reads
    # `config.DATA_DIR` at call time so this also proves the storage location is
    # not frozen at import (a frozen copy writes into the real data directory).
    monkeypatch.setattr(llama_package._config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(runtime_registry, "_config", type("C", (), {"DATA_DIR": tmp_path / "data"}))
    monkeypatch.setattr(runtime_registry, "probe_server", lambda path: _stub_probe(path))
    root = _fake_package(tmp_path / "pkg")
    manifest = llama_package.detect_package(root)
    llama_package.save_package(manifest)

    result = llama_package.bind_package(manifest["id"])

    assert result["runtime"]["executable_path"] == str(root / "llama-server.exe")
    assert result["runtime"]["engine"] == "llama.cpp"


def test_binding_a_package_without_a_server_names_the_reason(tmp_path, monkeypatch):
    # Patch the module, not a copied constant: `llama_package` reads
    # `config.DATA_DIR` at call time so this also proves the storage location is
    # not frozen at import (a frozen copy writes into the real data directory).
    monkeypatch.setattr(llama_package._config, "DATA_DIR", tmp_path / "data")
    root = _fake_package(tmp_path / "pkg")
    (root / "llama-server.exe").unlink()
    manifest = llama_package.detect_package(root)
    llama_package.save_package(manifest)

    with pytest.raises(llama_package.PackageError, match="llama-server.exe"):
        llama_package.bind_package(manifest["id"])


def test_packages_are_rechecked_against_the_disk_when_listed(tmp_path, monkeypatch, runnable_probe):
    """持久化记录只说明写入当时的事实。目录被删掉后不能继续报 ready。"""
    # Patch the module, not a copied constant: `llama_package` reads
    # `config.DATA_DIR` at call time so this also proves the storage location is
    # not frozen at import (a frozen copy writes into the real data directory).
    monkeypatch.setattr(llama_package._config, "DATA_DIR", tmp_path / "data")
    root = _fake_package(tmp_path / "pkg")
    manifest = llama_package.detect_package(root)
    llama_package.save_package(manifest)

    listed = llama_package.list_packages()
    assert listed and listed[0]["available"] is True

    for item in root.iterdir():
        item.unlink()
    root.rmdir()

    listed = llama_package.list_packages()
    assert listed[0]["available"] is False
    assert "missing" in listed[0]["availability_reason"]


def _stub_probe(path):
    from core.server_probe import ServerProbe

    return ServerProbe(path=str(path), probed=True, version="1.1.1", build="1.1.1-dev")


# ========== 真实构建（study/ 存在才跑） ==========


@pytest.mark.parametrize(
    "directory",
    [
        "llama-b13171-bin-win-cpu-x64",
        "llama-b13171-bin-win-cpu-arm64",
        "llama-b13171-bin-win-vulkan-x64",
        "llama-b13171-bin-win-vulkan-arm64",
        "llama-b13171-bin-win-sycl-x64",
        "llama-b13171-bin-win-rocm-10.0-x64",
        "llama-b13171-bin-win-openvino-2026.5-x64",
        "llama-b13171-bin-win-opencl-adreno-arm64",
    ],
)
def test_real_study_packages_are_recognised(directory):
    """对真实预编译包断言识别结果；不存在则跳过（不写死机器路径）。

    两组断言刻意分开：

    * 结构（有没有 server、CPU 是多变体还是单文件、后端 DLL 是哪一个）对**所有**
      架构都成立，与主机无关。
    * ``ready`` 只在包架构与主机一致时才要求为真 —— arm64 包在 x64 主机上
      **应该**被判为不可用，那是识别正确而不是失败。
    """
    root = STUDY / directory
    if not root.is_dir() or not (root / "llama-server.exe").is_file():
        pytest.skip(f"study 预编译包不存在：{directory}")

    manifest = llama_package.detect_package(root)

    assert set(manifest["layers"]["server"]) == {
        "llama-server.exe",
        "llama-server-impl.dll",
    }
    # Both CPU layouts are legitimate official shapes and both must be recorded:
    # x64 packages ship per-microarchitecture DLLs, the arm64 packages ship a single
    # ggml-cpu.dll (measured on b13171). A missing CPU backend is a component gap.
    flags = manifest["build_flags"]
    assert flags["cpu_variants"] > 0 or (root / "ggml-cpu.dll").is_file(), (
        "every official package must carry a CPU backend in one of the two layouts"
    )
    assert "core" not in [g["key"] for g in manifest["gaps"]], manifest["gaps"]
    # A CPU-only package legitimately ships no accelerator backend DLL; the name
    # therefore encodes it. Both facts are correct identifications, so the assertion
    # is "one of the two is true", not "a backend DLL exists".
    if "cpu-" in directory:
        assert manifest["build_flags"]["backends"] == [], (
            "a CPU-only package must not claim an accelerator backend"
        )
    else:
        assert manifest["build_flags"]["backends"], "an accelerator package must name its backend"
    assert manifest["counts"]["runtime"] >= 6

    machine = llama_package.pe_machine(root / "llama-server.exe")
    if machine == llama_package.host_machine():
        assert manifest["ready"] is True, manifest["gaps"]
    else:
        keys = [g["key"] for g in manifest["gaps"]]
        assert "architecture" in keys, (
            f"{directory} is {machine} on a {llama_package.host_machine()} host; "
            "it must be rejected by architecture, not silently accepted"
        )
        assert manifest["ready"] is False


def test_saved_manifests_survive_a_round_trip(tmp_path, monkeypatch):
    # Patch the module, not a copied constant: `llama_package` reads
    # `config.DATA_DIR` at call time so this also proves the storage location is
    # not frozen at import (a frozen copy writes into the real data directory).
    monkeypatch.setattr(llama_package._config, "DATA_DIR", tmp_path / "data")
    root = _fake_package(tmp_path / "pkg")
    manifest = llama_package.detect_package(root)

    llama_package.save_package(manifest)
    loaded = llama_package.get_package(manifest["id"])

    assert loaded == json.loads(json.dumps(manifest))
