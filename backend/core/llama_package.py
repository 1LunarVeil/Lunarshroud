"""Inventory and bind a llama.cpp build output directory as one unit.

A *package* is the directory CMake writes executables into (`build/bin`). It is
not one executable: the entry points are thin shells and the real capabilities
live in `*.dll` files beside them, so "which features work" is a question about a
**closure**, not about a path.

Deliberately separate from :mod:`core.runtime_registry`:

* ``runtime_registry`` models **one executable** (``executable_path`` plus its
  sidecar). That is still the right unit for launching.
* a package is **many artifacts**, and its interesting properties (missing
  runtime DLL, CPU-ISA-pinned build, single CUDA arch) belong to the set, not to
  the exe.

Binding therefore stores a package manifest and then registers the package's own
``llama-server.exe`` through the existing registry, so launch, argv building,
port reservation and shutdown keep using one code path.

Everything here is read-only with respect to the package: probes run the package's
own binaries in a child process, never load a third-party DLL into the backend.
A broken package must report a gap, not crash the launcher.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import config as _config

from core import runtime_registry, server_probe
from core.atomic_json import atomic_write_json

LOGGER = logging.getLogger(__name__)

SCHEMA_VERSION = 1
PACKAGE_DIRNAME = "packages"
MAX_PACKAGE_FILES = 2000
PROBE_TIMEOUT = 20.0
VERSION_TIMEOUT = 20.0

#: Exit codes Windows uses when the loader itself fails, mapped to a readable
#: cause as ``(gap category, gap code, detail)``. ``process_manager._WINDOWS_EXCEPTION_NAMES``
#: owns the crash names; these three are the ones that mean "this package cannot
#: run here" rather than "this model crashed", so they are classified here.
_LOADER_FAILURES: dict[int, tuple[str, str, str]] = {
    0xC0000135: (
        "runtime",
        "runtime.loader.dllNotFound",
        "缺少 DLL（0xC0000135 STATUS_DLL_NOT_FOUND）：包内没有该 DLL，系统目录与 PATH 里也没有",
    ),
    0xC000007B: (
        "runtime",
        "runtime.loader.badImage",
        "位数不匹配（0xC000007B STATUS_INVALID_IMAGE_FORMAT）："
        "32/64 位混用，或某个依赖是另一种架构",
    ),
    0xC000001D: (
        "build",
        "build.loader.illegalInstruction",
        "非法指令（0xC000001D STATUS_ILLEGAL_INSTRUCTION）：这份构建要求的 CPU "
        "指令集（常见是 AVX-512）本机不支持，且包内没有可回退的 CPU 变体",
    ),
}

#: Files whose absence from the import closure makes a feature unusable even when
#: the executables are present.
_CORE_RUNTIME = (
    "llama.dll",
    "llama-common.dll",
    "ggml.dll",
    "ggml-base.dll",
    # mtmd is a hard import of llama-server-impl.dll, so it belongs to the runtime
    # closure even though it only matters for multimodal/speech.
    "mtmd.dll",
)

#: The CPU backend exists in two legitimate layouts and a package must satisfy
#: **either**: a single ``ggml-cpu.dll`` (``GGML_CPU_ALL_VARIANTS=OFF``, what a
#: native build produces) or one ``ggml-cpu-<microarch>.dll`` per target (what the
#: official packages ship). Treating the single-file name as mandatory marked every
#: official package as missing its CPU backend — measured against `study/`.
_CPU_BACKEND_SINGLE = "ggml-cpu.dll"
_CPU_BACKEND_GLOB = "ggml-cpu-*.dll"
_SERVER_FILES = ("llama-server.exe", "llama-server-impl.dll")

#: Backend DLLs ggml.dll may be statically linked against (GGML_BACKEND_DL=OFF).
#: `ggml-opencl.dll` is what the Adreno (Snapdragon) builds ship — it is not the
#: same thing as OpenVINO's Intel GPU path.
_BACKEND_LIBS = (
    "ggml-cuda.dll",
    "ggml-vulkan.dll",
    "ggml-hip.dll",
    "ggml-rocm.dll",
    "ggml-openvino.dll",
    "ggml-opencl.dll",
    "ggml-metal.dll",
    "ggml-sycl.dll",
)

#: Human labels for the backend families the report names.
_BACKEND_LABELS = {
    "ggml-cuda.dll": "CUDA",
    "ggml-vulkan.dll": "Vulkan",
    "ggml-hip.dll": "HIP",
    "ggml-rocm.dll": "ROCm",
    "ggml-openvino.dll": "OpenVINO",
    "ggml-opencl.dll": "OpenCL",
    "ggml-metal.dll": "Metal",
    "ggml-sycl.dll": "SYCL",
}

#: Every capability the detector can report, in the order the report lists them.
#: One tuple because three things must agree on the names: the detector, the
#: `wired` table below, and the page's `packages.interface.<name>` translations.
CAPABILITIES: tuple[str, ...] = (
    "chat",
    "openai.chat.completions",
    "openai.completions",
    "embedding",
    "media",
    "speech",
    "quantize",
    "bench",
    "fit-params",
    "gguf-split",
    "imatrix",
)

#: The capabilities this launcher has a working path for, each with the code that
#: owns it: ``(file, a text only that path contains)``.
#:
#: A capability that is not here is reported as ``registered``: the build ships
#: the tool, and no feature of the launcher runs it. Listing it is the point —
#: `llama-quantize.exe` sitting in the directory does not make quantizing a
#: feature. The right-hand side is what keeps ``wired`` true: a test opens the
#: owner and looks for that text, so removing the path turns the label red
#: instead of leaving a promise on the page.
WIRED_INTERFACES: dict[str, tuple[str, str]] = {
    "chat": ("core/process_manager.py", "llama-server"),
    "openai.chat.completions": ("api/gateway.py", "/v1/chat/completions"),
    "openai.completions": ("api/gateway.py", "/v1/completions"),
    "embedding": ("core/knowledge_services.py", '"embedding"'),
    "fit-params": ("core/llama_tools.py", '"fit-params"'),
}

#: PE machine types, from the COFF header's `Machine` field. A package built for
#: another architecture cannot be bound on this machine, and the failure mode
#: without this check is an opaque loader error at launch time.
_PE_MACHINES = {
    0x014C: "x86",
    0x8664: "x64",
    0xAA64: "arm64",
    0x01C4: "arm",
    0x0200: "ia64",
}

#: Runtime libraries a build does NOT bundle but needs at load time. Kept as a
#: table of ``(name pattern, what it is, short name)``: the version suffix moves
#: with the toolkit major version, and the short name is what the page translates
#: (`packages.dep.<short name>`) — the description is Chinese, and the page may be
#: showing English.
#:
#: `libomp.dll` and `vcomp140.dll` are **not** interchangeable: the first comes with
#: an LLVM/OpenMP toolchain, the second with MSVC's `/openmp`. Which one a build
#: needs depends on the compiler, so both are accepted and neither is assumed.
#: Coverage is deliberately this table and nothing more: the runtime dependencies
#: of the ROCm, SYCL, Vulkan, OpenCL and OpenVINO backends are not checked.
_RUNTIME_DEPS: tuple[tuple[str, str, str], ...] = (
    (r"^cublas64_\d+\.dll$", "CUDA cuBLAS 运行库（随 CUDA Toolkit 分发）", "cublas"),
    (r"^cublasLt64_\d+\.dll$", "CUDA cuBLASLt 运行库（随 CUDA Toolkit 分发）", "cublasLt"),
    (
        r"^(?:libomp|vcomp140)\.dll$",
        "OpenMP 运行库（MSVC 构建需要 vcomp140.dll，LLVM 构建需要 libomp.dll）",
        "openmp",
    ),
)

#: Every gap code this module can emit. The page translates a gap by
#: ``packages.gapText.<code>``; a test reconciles this set against both
#: dictionaries, and another against the ``code=`` literals in this file, so a new
#: gap cannot ship without a translation in each language.
GAP_CODES = frozenset({
    "component.core",
    "component.architecture",
    "component.notPe",
    "component.probeTimedOut",
    "component.probeFailed",
    "runtime.dep.missing",
    "runtime.dep.path",
    "runtime.loader.dllNotFound",
    "runtime.loader.badImage",
    "build.loader.illegalInstruction",
    "build.cpuSingleVariant",
    "build.cudaSingleArch",
})

#: Layers, in the order the UI shows them.
LAYERS = ("runtime", "server", "tool-impl", "tool-exe", "media", "test")

_TOOL_IMPL_RE = re.compile(r"^llama-.+-impl\.dll$")
_TEST_RE = re.compile(r"^test-.+\.exe$")
_MEDIA_RE = re.compile(
    r"^(llama-tts|llama-mtmd-cli|llama-mtmd-debug|llama-diffusion-cli|"
    r"llama-(?:qwen2vl|gemma3|llava|minicpmv)-cli)\.exe$"
)
_BUILD_RE = re.compile(r"(?:build\s*|b)(\d{2,})", re.IGNORECASE)


class PackageError(RuntimeError):
    """A package could not be read at all (as opposed to having gaps)."""


@dataclass
class ProbeResult:
    """One subprocess probe of a package binary."""

    name: str
    ok: bool
    exit_code: int | None = None
    text: str = ""
    error: str | None = None


@dataclass
class Gap:
    category: str  # component | runtime | model | build
    key: str
    #: Stable identifier the page translates (``packages.gapText.<code>``) and the
    #: placeholders it interpolates. ``detail`` is Chinese and written for the API
    #: and the log; a page in English must not have to show it.
    code: str
    detail: str
    blocks: list[str] = field(default_factory=list)
    #: Runtime gaps only. ``missing`` = not loadable anywhere on this machine;
    #: ``path`` = loadable here because an installation outside the package is on
    #: PATH, which says nothing about the next machine. Both keep a package from
    #: being distributable, but they need different fixes and must not share a
    #: wording: one is "install it", the other is "it already runs here".
    resolution: str = ""
    params: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "key": self.key,
            "code": self.code,
            "detail": self.detail,
            "blocks": list(self.blocks),
            "resolution": self.resolution,
            "params": dict(self.params),
        }


def _packages_dir() -> Path:
    return Path(_config.DATA_DIR) / PACKAGE_DIRNAME


def _package_id(path: Path) -> str:
    digest = hashlib.sha256(str(path).lower().encode("utf-8")).hexdigest()[:12]
    return f"pk_{digest}"


def _package_path(package_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "", str(package_id))
    if safe != str(package_id) or not safe:
        raise ValueError("invalid package id")
    return _packages_dir() / f"{safe}.json"


def _validate_dir(directory: str | Path) -> Path:
    raw = str(directory or "").strip()
    if not raw:
        raise ValueError("a package directory is required")
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        raise ValueError("the package directory must be an absolute path")
    try:
        resolved = candidate.resolve()
    except OSError as error:
        raise ValueError(f"the package directory is invalid: {error}") from error
    if not resolved.is_dir():
        raise ValueError("the package directory does not exist")
    return resolved


def _probe(exe: Path, args: list[str], *, timeout: float = PROBE_TIMEOUT) -> ProbeResult:
    """Run one package binary and capture its output. **Never raises.**

    Same spawn discipline as :func:`core.server_probe._run` — no inherited
    ``LUNARSHROUD_*`` (a package is a third-party build), CWD pinned to the exe's
    own directory so the DLL search order cannot reach the launcher's writable
    install directory, stdin closed, and a timeout that kills the whole tree.

    Unlike that helper this returns a result object instead of raising: a package
    that cannot start is a **finding**, and the caller enumerates many of them.
    """
    if not exe.is_file():
        return ProbeResult(name=exe.name, ok=False, error="executable is missing")
    try:
        process = subprocess.Popen(  # noqa: S603 - local package binaries, argv not shell
            [str(exe), *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(exe.parent),
            env=server_probe.sanitized_child_env(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
    except OSError as error:
        return ProbeResult(name=exe.name, ok=False, error=f"could not start: {error}")
    timed_out = False
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        server_probe._terminate_probe_tree(process)  # reuse the tree killer
        try:
            stdout, stderr = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                if process.poll() is None:
                    process.kill()
            except OSError:
                pass
            try:
                process.wait(timeout=2)
            except (subprocess.TimeoutExpired, OSError):
                pass
            return ProbeResult(name=exe.name, ok=False, error="timed out")
    text = ""
    for stream in (stdout, stderr):
        if stream:
            decoded = stream.decode("utf-8", errors="replace")
            if decoded.strip():
                text = decoded
                break
    code = process.returncode
    if timed_out:
        # After the tree is killed the exit code is the killer's, not the binary's
        # own answer. Reporting it as an exit code made a hang look like a crash.
        return ProbeResult(name=exe.name, ok=False, exit_code=code, error="timed out")
    return ProbeResult(name=exe.name, ok=code == 0, exit_code=code, text=text)


def _layer_of(name: str) -> str | None:
    """Which layer an artifact belongs to, or ``None`` when it is not ours to list.

    The order matters: the runtime DLLs are **not** prefixed (`llama.dll`,
    `ggml.dll`, `mtmd.dll`), so a prefix test alone drops them and the inventory
    then reports the two most important files as missing.
    """
    lowered = name.lower()
    if _TEST_RE.match(lowered):
        return "test"
    if lowered in _SERVER_FILES:
        return "server"
    if lowered in _CORE_RUNTIME or lowered in _BACKEND_LIBS:
        return "runtime"
    # Per-microarchitecture CPU backends are the official-package CPU closure, and
    # the single `ggml-cpu.dll` is the native-build one. Both belong to `runtime`
    # rather than being dropped as unknown DLLs.
    if lowered == _CPU_BACKEND_SINGLE or re.match(r"^ggml-cpu-.+\.dll$", lowered):
        return "runtime"
    if lowered.endswith(".dll"):
        # Any remaining DLL is an implementation detail of some tool; list it so the
        # report is complete, but it never decides whether the package is complete.
        return "tool-impl" if _TOOL_IMPL_RE.match(lowered) else None
    if _MEDIA_RE.match(lowered):
        return "media"
    if lowered.startswith("llama-") and lowered.endswith(".exe"):
        return "tool-exe"
    return None


def _is_server_file(name: str) -> bool:
    return name.lower() in _SERVER_FILES


def _is_runtime(name: str) -> bool:
    return name.lower() in _CORE_RUNTIME or name.lower() in _BACKEND_LIBS


def pe_machine(path: Path) -> str | None:
    """Read the PE COFF machine type from a Windows binary.

    Read straight from the headers rather than shelling out to `dumpbin`: this
    runs for every executable in a package, and the answer has to exist on a
    machine without Visual Studio.

    Layout: ``MZ`` at 0, ``e_lfanew`` (uint32) at 0x3C points at ``PE\\0\\0``, and
    the COFF ``Machine`` field (uint16) sits 4 bytes after that signature.

    Returns ``None`` when the file is not a PE image (a shell script, a wrapper, a
    text file) — "not a PE" and "unknown architecture" lead to different advice.
    """
    try:
        with path.open("rb") as handle:
            header = handle.read(0x40)
            if len(header) < 0x40 or header[:2] != b"MZ":
                return None
            offset = int.from_bytes(header[0x3C:0x40], "little")
            if offset <= 0 or offset > 0x100000:
                return None
            handle.seek(offset)
            coff = handle.read(6)
    except OSError:
        return None
    if len(coff) < 6 or coff[:4] != b"PE\0\0":
        return None
    return _PE_MACHINES.get(int.from_bytes(coff[4:6], "little"))


def host_machine() -> str:
    """This process's architecture, in the same vocabulary as :func:`pe_machine`."""
    import platform

    machine = platform.machine().lower()
    if machine in {"amd64", "x86_64", "x64"}:
        return "x64"
    if machine in {"arm64", "aarch64"}:
        return "arm64"
    if machine in {"x86", "i386", "i686"}:
        return "x86"
    return machine or "unknown"


def _runtime_dep_local(directory: Path, pattern: str) -> bool:
    regex = re.compile(pattern, re.IGNORECASE)
    return any(regex.match(entry.name) for entry in directory.iterdir())


def _loader_search_dirs() -> tuple[list[Path], list[Path]]:
    """Where the Windows loader looks **after** the application directory.

    ``(system directories, PATH directories)``. With SafeDllSearchMode the order is
    application dir → System32 → Windows dir → PATH. The application directory is
    the caller's job (:func:`_runtime_dep_local`) and the Windows directory does not
    hold these libraries in practice, which leaves these two groups.

    PATH is not optional. A CUDA Toolkit keeps ``cublas64_*.dll`` in its own ``bin``
    directory and puts that on PATH; it is not in System32. Looking only in System32
    made the report say "cuBLAS is missing" about a package that was, at the same
    moment, running on the CUDA backend (measured on a machine with CUDA 13.3).

    Empty and relative PATH entries are skipped, for the reason they are skipped in
    :func:`core.server_probe.which_on_path`: both resolve against the current
    directory. A directory that does not exist is skipped too.
    """
    import os

    system: list[Path] = []
    system32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    if system32.is_dir():
        system.append(system32)

    path_dirs: list[Path] = []
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        stripped = entry.strip().strip('"')
        if not stripped:
            continue
        candidate = Path(stripped)
        # Also false for a drive-relative "C:bin", which is the right answer.
        if not candidate.is_absolute() or not candidate.is_dir():
            continue
        path_dirs.append(candidate)
    return system, path_dirs


def _dep_in_dirs(directories: list[Path], pattern: str) -> bool:
    """Is a file matching ``pattern`` directly inside one of ``directories``?"""
    import os

    regex = re.compile(pattern, re.IGNORECASE)
    for directory in directories:
        try:
            with os.scandir(directory) as entries:
                if any(regex.match(entry.name) for entry in entries):
                    return True
        except OSError:
            continue
    return False


def _locate_runtime_dep(directory: Path, pattern: str) -> str:
    """Where a library this build imports can be loaded from, in loader order.

    One of ``package`` / ``system`` / ``path`` / ``""`` (not found). The caller
    treats the first two as satisfied and reports the last two as different gaps.
    """
    if _runtime_dep_local(directory, pattern):
        return "package"
    system, path_dirs = _loader_search_dirs()
    if _dep_in_dirs(system, pattern):
        return "system"
    if _dep_in_dirs(path_dirs, pattern):
        return "path"
    return ""


def _build_flags(directory: Path) -> dict[str, Any]:
    """Facts about how the package was built, read from what it ships.

    Only things a package can *show* are reported. A missing signal is ``None``,
    never a guess: "I could not tell" and "it is off" are different answers and the
    user acts differently on them.
    """
    cpu_variants = len(list(directory.glob("ggml-cpu-*.dll")))
    backends = [name for name in _BACKEND_LIBS if (directory / name).is_file()]
    has_openmp_lib = (directory / "libomp.dll").is_file() or (
        directory / "vcomp140.dll"
    ).is_file()
    return {
        # A build with per-microarchitecture DLLs can fall back at runtime; a single
        # ggml-cpu.dll cannot. This is what GGML_NATIVE=ON produces.
        "cpu_variants": cpu_variants,
        "cpu_multiversion": cpu_variants > 0,
        "backends": backends,
        "has_openmp_lib": has_openmp_lib,
        "has_gguf_quantize": (directory / "llama-quantize.exe").is_file(),
        "cuda_has_ptx": _cuda_has_ptx(directory / "ggml-cuda.dll"),
    }


def _cuda_has_ptx(path: Path, *, max_bytes: int = 64 * 1024 * 1024) -> bool | None:
    """Does the CUDA backend carry PTX that can be JIT-compiled for another GPU?

    Read as a signal, not as proof. A build that ships only SASS for one
    architecture has no ``.target sm_NN`` PTX blobs and cannot run on a different
    SM generation; a build with PTX can. ``None`` means "could not tell" (file
    absent, too large to scan, unreadable) and is reported as unknown rather than
    as "no".

    Scanned in chunks: these files are hundreds of megabytes, and reading one
    whole would cost more memory than the information is worth.
    """
    if not path.is_file():
        return None
    needle = b".target sm_"
    try:
        size = path.stat().st_size
        if size > max_bytes:
            # Only the tail is scanned. PTX is not guaranteed to live there, so a
            # miss means unknown, not absent — hence the sentinel below.
            with path.open("rb") as handle:
                handle.seek(max(0, size - 8 * 1024 * 1024))
                return needle in handle.read()
        with path.open("rb") as handle:
            overlap = b""
            while True:
                chunk = handle.read(4 * 1024 * 1024)
                if not chunk:
                    return False
                if needle in overlap + chunk:
                    return True
                overlap = chunk[-len(needle) :]
    except OSError:
        return None


def _classify_loader_failure(probe: ProbeResult) -> Gap | None:
    code = probe.exit_code
    if code is None:
        return None
    masked = code & 0xFFFFFFFF
    entry = _LOADER_FAILURES.get(masked)
    if entry is None:
        return None
    category, gap_code, detail = entry
    return Gap(category=category, key=f"loader:0x{masked:08X}", code=gap_code, detail=detail)


def detect_package(directory: str | Path) -> dict[str, Any]:
    """Inventory a package directory. Raises only when the directory is unusable.

    Returns a manifest that is safe to persist and to send to the page: no absolute
    paths of individual files (only the package root, which the user picked), and
    no environment dumps.
    """
    root = _validate_dir(directory)
    try:
        entries = sorted(entry for entry in root.iterdir() if entry.is_file())
    except OSError as error:
        raise PackageError(f"the package directory could not be read: {error}") from error
    if len(entries) > MAX_PACKAGE_FILES:
        raise PackageError(
            f"the directory holds {len(entries)} files; a llama.cpp build output has "
            f"a few hundred. Pick the directory CMake wrote the executables into "
            f"(usually build/bin), not a parent."
        )

    components: list[dict[str, Any]] = []
    for entry in entries:
        layer = _layer_of(entry.name)
        if layer is None:
            continue
        if _is_server_file(entry.name):
            layer = "server"
        elif _is_runtime(entry.name):
            layer = "runtime"
        try:
            size = entry.stat().st_size
        except OSError:
            size = None
        components.append({"name": entry.name, "layer": layer, "size": size})

    names = {item["name"].lower() for item in components}
    gaps: list[Gap] = []

    # --- components -----------------------------------------------------------
    missing_core = [name for name in _CORE_RUNTIME if name not in names]
    has_cpu_backend = _CPU_BACKEND_SINGLE in names or any(
        name.startswith("ggml-cpu-") for name in names
    )
    if not has_cpu_backend:
        missing_core.append(f"{_CPU_BACKEND_SINGLE} / {_CPU_BACKEND_GLOB}")
    missing_server = [name for name in _SERVER_FILES if name not in names]
    probes: list[ProbeResult] = []

    server_exe = root / "llama-server.exe"
    if missing_core or missing_server:
        absent = ", ".join([*missing_core, *missing_server])
        gaps.append(
            Gap(
                category="component",
                key="core",
                code="component.core",
                detail=f"缺少运行所需的核心组件：{absent}。这不是完整构建产物目录。",
                blocks=["chat", "speech", "embedding"],
                params={"missing": absent},
            )
        )
    else:
        # Architecture is checked **before** probing. A cross-architecture exe fails
        # in the loader, and the resulting message ("a DLL is missing") sends the
        # user to install redistributables for a build that can never run here.
        machine = pe_machine(server_exe)
        host = host_machine()
        if machine is not None and machine != host:
            gaps.append(
                Gap(
                    category="component",
                    key="architecture",
                    code="component.architecture",
                    detail=f"这份构建是 {machine} 的，本机是 {host}。"
                    "跨架构的 exe 无法在本机加载；请下载对应架构的包。",
                    blocks=["chat", "speech", "embedding"],
                    params={"machine": machine, "host": host},
                )
            )
        elif machine is None:
            gaps.append(
                Gap(
                    category="component",
                    key="architecture",
                    code="component.notPe",
                    detail="llama-server.exe 不是可识别的 Windows PE 文件"
                    "（可能是包装脚本或下载不完整）。",
                    blocks=["chat", "speech", "embedding"],
                )
            )
        else:
            probes.append(_probe(server_exe, ["--version"], timeout=VERSION_TIMEOUT))

    # --- runtime libraries ----------------------------------------------------
    # Judged in the loader's own order (package → System32 → PATH) and reported as
    # two different gaps. "Missing" and "found on PATH" both keep a package from
    # being distributable; only the first means it does not run here.
    cuda_build = "ggml-cuda.dll" in names
    for pattern, label, short_name in _RUNTIME_DEPS:
        if pattern.startswith(("^cublas",)) and not cuda_build:
            continue
        where = _locate_runtime_dep(root, pattern)
        if where in ("package", "system"):
            continue
        if where == "path":
            gaps.append(
                Gap(
                    category="runtime",
                    key=pattern,
                    code="runtime.dep.path",
                    detail=f"{label}不在包内：本机由 PATH 上的安装提供，可以运行；"
                    "换一台没有它的机器就会缺。要交给别人，请把 DLL 放进包目录。",
                    resolution="path",
                    params={"name": short_name},
                )
            )
            continue
        gaps.append(
            Gap(
                category="runtime",
                key=pattern,
                code="runtime.dep.missing",
                detail=f"缺少 {label}：包内、系统目录与 PATH 上都没有。"
                "从 CUDA Toolkit / VC 可再发行组件安装，或把 DLL 放到可执行文件旁边。",
                blocks=["chat"] if cuda_build else [],
                resolution="missing",
                params={"name": short_name},
            )
        )

    # --- build flags ----------------------------------------------------------
    flags = _build_flags(root)
    if not flags["cpu_multiversion"] and (root / _CPU_BACKEND_SINGLE).is_file():
        gaps.append(
            Gap(
                category="build",
                key="cpu-single-variant",
                code="build.cpuSingleVariant",
                detail="只有单个 ggml-cpu.dll（没有 ggml-cpu-*.dll 变体）。"
                "这份构建的 CPU 代码只针对构建机的指令集编译，换到较老的 CPU 上会直接"
                "非法指令崩溃，且没有可回退的实现。",
            )
        )
    if cuda_build and flags.get("cuda_has_ptx") is False:
        gaps.append(
            Gap(
                category="build",
                key="cuda-single-arch",
                code="build.cudaSingleArch",
                detail="CUDA 后端只带 SASS、不带 PTX（扫描 ggml-cuda.dll 未发现 PTX 标记），"
                "说明它是按构建机那一代 GPU 编译的。本机可用不等于别的显卡可用；"
                "分发给他人需重新构建并指定多个架构（或加 -virtual 生成 PTX）。",
                blocks=[],
            )
        )

    # --- loader failures beat keyword guessing --------------------------------
    for probe in probes:
        gap = _classify_loader_failure(probe)
        if gap is not None:
            gaps.append(gap)
            break
        # Any other failed probe is still a failed entry point. It used to leave
        # `ready` untouched, so a `llama-server.exe` that could not run here at all
        # was reported as "usable on this machine" with the failure buried in
        # `probes`. Not being able to run it is not a pass.
        if probe.error == "timed out":
            gaps.append(
                Gap(
                    category="component",
                    key="probe",
                    code="component.probeTimedOut",
                    detail=f"llama-server --version 在 {VERSION_TIMEOUT:.0f} 秒内没有返回。"
                    "入口程序在本机跑不起来，这不是一份可用的构建。",
                    blocks=["chat", "speech", "embedding"],
                    params={"seconds": f"{VERSION_TIMEOUT:.0f}"},
                )
            )
            break
        if not probe.ok:
            reason = (
                f"exit code {probe.exit_code}"
                if probe.exit_code is not None
                else (probe.error or "unknown error")
            )
            gaps.append(
                Gap(
                    category="component",
                    key="probe",
                    code="component.probeFailed",
                    detail=f"llama-server --version 没有正常运行（{reason}）。"
                    "入口程序在本机跑不起来，这不是一份可用的构建。",
                    blocks=["chat", "speech", "embedding"],
                    params={"reason": reason},
                )
            )
            break

    # --- version --------------------------------------------------------------
    version_text = ""
    build_number: int | None = None
    for probe in probes:
        if probe.ok and probe.text:
            version_text = probe.text.strip().splitlines()[0][:200]
            match = _BUILD_RE.search(probe.text)
            if match:
                build_number = int(match.group(1))
            break

    # --- capabilities ---------------------------------------------------------
    found: set[str] = set()
    if not missing_server:
        found.update(("chat", "openai.chat.completions", "openai.completions"))
    if "llama-embedding.exe" in names or "llama-server.exe" in names:
        found.add("embedding")
    if (root / "llama-tts.exe").is_file() or "mtmd.dll" in names:
        found.add("media")
    # The build's own TTS capability needs the server closure plus `mtmd.dll`.
    # `media` says the package ships media tools; `speech` says the build itself
    # can serve `/tts`. Voice is shelved in the launcher, so `interfaces` reports
    # this capability as `registered` (present in the build, not wired here).
    if not missing_server and "mtmd.dll" in names:
        found.add("speech")
    for tool, capability in (
        ("llama-quantize.exe", "quantize"),
        ("llama-bench.exe", "bench"),
        ("llama-fit-params.exe", "fit-params"),
        ("llama-gguf-split.exe", "gguf-split"),
        ("llama-imatrix.exe", "imatrix"),
    ):
        if (root / tool).is_file():
            found.add(capability)
    capabilities = [name for name in CAPABILITIES if name in found]

    # Three states, because "usable here" and "safe to hand to someone else" are
    # different questions and the user acts differently on each:
    #   ready        — launchable on this machine
    #   distributable— ready **and** no build-flag/runtime gaps
    # A component gap or a failed loader probe means not even ready: those are the
    # two cases where the executable itself cannot run.
    has_component_gap = any(gap.category == "component" for gap in gaps)
    has_loader_gap = any(gap.key.startswith("loader:") for gap in gaps)
    ready = not has_component_gap and not has_loader_gap
    distributable = ready and not gaps

    return {
        "schema_version": SCHEMA_VERSION,
        "id": _package_id(root),
        "path": str(root),
        "version": version_text or None,
        "build": build_number,
        "components": components,
        "layers": {
            layer: [item["name"] for item in components if item["layer"] == layer]
            for layer in LAYERS
        },
        "counts": {
            layer: sum(1 for item in components if item["layer"] == layer) for layer in LAYERS
        },
        "total_bytes": sum(item["size"] or 0 for item in components),
        "build_flags": flags,
        "capabilities": capabilities,
        "interfaces": interface_status(capabilities),
        "gaps": [gap.to_dict() for gap in gaps],
        "ready": ready,
        "distributable": distributable,
        "server_executable": str(server_exe) if server_exe.is_file() else None,
        "probes": [
            {
                "name": probe.name,
                "ok": probe.ok,
                "exit_code": probe.exit_code,
                "error": probe.error,
            }
            for probe in probes
        ],
    }


def save_package(manifest: dict[str, Any]) -> dict[str, Any]:
    """Persist one manifest. The id is derived from the path, so re-detecting a
    moved or rebuilt package updates the same record instead of piling up rows."""
    package_id = str(manifest.get("id") or "")
    if not package_id:
        raise ValueError("the manifest is missing an id")
    _packages_dir().mkdir(parents=True, exist_ok=True)
    atomic_write_json(_package_path(package_id), manifest)
    return manifest


def list_packages() -> list[dict[str, Any]]:
    """Saved manifests, each re-checked against the disk.

    Same rule as :func:`core.runtime_registry.runtime_availability`: the persisted
    record says what was true when it was written. A package directory that has
    since been deleted must not keep reporting ``ready``.
    """
    directory = _packages_dir()
    if not directory.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for path in sorted(directory.glob("pk_*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            LOGGER.warning("skipping unreadable package manifest: %s", path.name)
            continue
        if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
            continue
        root = Path(str(data.get("path") or ""))
        exists = root.is_dir()
        data["directory_exists"] = exists
        data["available"] = bool(exists and data.get("ready"))
        if not exists:
            data["availability_reason"] = "package directory is missing"
        out.append(with_live_gaps(data))
    return out


def get_package(package_id: str) -> dict[str, Any] | None:
    path = _package_path(package_id)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def remove_package(package_id: str) -> None:
    path = _package_path(package_id)
    if not path.is_file():
        raise KeyError(package_id)
    path.unlink()


def bind_package(package_id: str) -> dict[str, Any]:
    """Register the package's own ``llama-server.exe`` as a runtime.

    Binding is deliberately thin: the package manifest answers "what can this
    build do", and the existing runtime registry answers "how do I launch it". The
    exe goes through the same validation and probing as a hand-picked one, so
    there is still exactly one launch path.

    It also becomes the default for the ``gguf`` format. Selecting a directory and
    pressing bind is a statement of intent ("use this build"); leaving the default
    on an older profile means chat keeps running on the previous build while the
    page shows the new one. Measured: without this, a freshly bound package was
    bypassed because the launch path still resolved the previous default.
    """
    manifest = get_package(package_id)
    if manifest is None:
        raise KeyError(package_id)
    executable = manifest.get("server_executable")
    if not isinstance(executable, str) or not executable:
        raise PackageError(
            "the package has no llama-server.exe; bind a complete build output directory"
        )
    if not Path(executable).is_file():
        raise PackageError("the package's llama-server.exe is missing from disk")
    profile = runtime_registry.register_runtime(executable)
    try:
        runtime_registry.set_runtime_preferences({"defaults": {"gguf": profile["id"]}})
    except Exception:  # noqa: BLE001 - a preference failure must not undo the binding
        LOGGER.warning("could not make package %s the default runtime", package_id, exc_info=True)
    return {"package": manifest, "runtime": profile}


def interface_status(capabilities: list[str]) -> list[dict[str, str]]:
    """Each capability the package has, and whether this launcher runs it.

    ``wired`` is a statement about the launcher as much as about the package, so
    it is derived from :data:`WIRED_INTERFACES` on every call and never trusted
    from a stored manifest: a launcher that gains a path for a tool must not
    keep reporting ``registered`` until the package is detected again.
    """
    return [
        {"name": name, "status": "wired" if name in WIRED_INTERFACES else "registered"}
        for name in capabilities
    ]


def gaps_by_category(manifest: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Group gaps for display. Four buckets, always all present, so the page can
    render a stable shape instead of checking keys."""
    buckets: dict[str, list[dict[str, Any]]] = {
        "component": [],
        "runtime": [],
        "model": [],
        "build": [],
    }
    for gap in manifest.get("gaps") or []:
        if not isinstance(gap, dict):
            continue
        category = str(gap.get("category") or "")
        if category in buckets:
            buckets[category].append(gap)
    return buckets


def with_live_gaps(manifest: dict[str, Any]) -> dict[str, Any]:
    """A copy of ``manifest`` with ``interfaces`` and ``gaps_by_category`` recomputed.

    ``interfaces`` is rebuilt on read because which tools the launcher can run
    describes the launcher, not the build: a saved manifest may be older than the
    code reading it. ``gaps`` stays the detection-time findings; voice is shelved,
    so no speech model gaps are injected on read and the ``model`` bucket stays
    empty unless detection produced one.
    """
    merged = dict(manifest)
    merged["interfaces"] = interface_status([str(name) for name in manifest.get("capabilities") or []])
    merged["gaps"] = list(manifest.get("gaps") or [])
    merged["gaps_by_category"] = gaps_by_category(merged)
    return merged
