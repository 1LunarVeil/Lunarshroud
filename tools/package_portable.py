"""Stage and zip the portable runtime.

The zip contains exactly what the repository-root pair contains — the shell
(which embeds the frontend) plus the PyInstaller onedir backend — and nothing
else. It never bundles llama-server or any model: the user supplies those.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TAURI_CONF = REPO / "src-tauri" / "tauri.conf.json"
CARGO_TOML = REPO / "src-tauri" / "Cargo.toml"


def read_version() -> str:
    """版本号**只有一处真相**：`src-tauri/tauri.conf.json`。

    此前版本号在 tauri.conf.json / Cargo.toml / package.json / 本文件里各写
    一份。改漏一处就会产出"文件名说 1.0.0、里面却是 0.9"的包，而每一步构建都
    成功 —— 这类缺陷发布之后才被发现，用户拿到的东西与说明对不上。
    """
    data = json.loads(TAURI_CONF.read_text(encoding="utf-8"))
    version = str(data.get("version") or "").strip()
    if not version:
        raise SystemExit(f"no version in {TAURI_CONF}")
    return version


def read_cargo_version() -> str:
    for line in CARGO_TOML.read_text(encoding="utf-8").splitlines():
        if line.startswith("version"):
            return line.split("=", 1)[1].strip().strip('"')
    raise SystemExit("no version in src-tauri/Cargo.toml")


VERSION = read_version()
NAME = f"LunarShroud-{VERSION}-portable"
STAGE = REPO / "release" / NAME
ZIP_PATH = REPO / "release" / f"{NAME}-x64.zip"

README = """LunarShroud {version} 便携版（Windows x64）
==========================================

免安装：解压后直接运行 LunarShroud.exe。不要只复制其中一个 exe ——
backend\\backend.exe 与它旁边的 backend\\_internal\\ 是一整套运行时，
拆开就会启动失败。

首次使用需要两样东西（本包不包含，也不自动下载）：
  1. 对应显卡的 llama-server.exe（llama.cpp 官方 Releases）
  2. 一个 GGUF 模型文件
打开「设置 → 常规」设置默认模型目录，在「设置 → 系统与引擎」添加这份
llama-server.exe 并设为默认运行环境；也可在左侧「模型库」扫描模型目录后启动。

llama-server 按显卡选包（文件名里含）：
  NVIDIA RTX 30/40/50         bin-win-cuda12.x-x64
  AMD 独显（ROCm 支持列表内）  bin-win-rocm-*-x64
  AMD 其它（含核显）           bin-win-vulkan-x64
  Intel 核显 / Arc / NPU      bin-win-openvino-*-x64
  只有 CPU                    bin-win-cpu-x64
装好后在「设置 → 系统与引擎」的运行环境列表查看这份构建在本机枚举到的设备；
多卡机器可在「加载模型」参数面板的「计算设备」里指定设备名。

数据存放位置：
  包根带有 portable.txt 便携标记，配置、聊天与知识库默认放在包根目录的
  data\\ 文件夹里（与 LunarShroud.exe 同级，不是 %APPDATA%），除非你在
  设置里显式迁移过数据目录。要整包搬走或备份，复制整个解压目录即可。

安全说明：
  - 管理端口只监听 127.0.0.1，并带一次性会话令牌；
  - 不检查更新、不上传遥测；本地模型推理不经过云端；
- 联网搜索工具默认开启（内置 Bing RSS 通用源，无需密钥），但只有模型发起
    搜索且你逐次批准时才会联网；可在「设置 → 联网搜索（可选）」关闭；
  - 不打包、不下载 llama-server，模型与运行时都由你自己提供。

卸载：删除整个文件夹即可。删除前请先备份 data\\ 目录 —— 聊天记录、配置
与知识库都在其中，删掉文件夹后不可恢复。
"""


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


_BACKEND_SOURCE_SKIP = {"dist", "build", "__pycache__", "tests", "_internal", "data"}
_UI_SOURCE_STAMP = ".source-sha256"
_UI_BUILD_STAMP = ".build-source-sha256"


def _source_digest(base: Path, exclude_dirs: set[str], suffix: str | None = None) -> str | None:
    """Content digest of a source tree (relative path + bytes, sorted).

    A bare mtime comparison called a comment-only touch a "stale build" and
    could not prove what bytes a binary actually contains. The build stamps the
    same digest next to the artifact; source edits that do not change content
    keep the digest, while any real change makes the stamp mismatch.
    """
    if not base.is_dir():
        return None
    files: list[str] = []
    for current, dirs, names in os.walk(base):
        dirs[:] = sorted(item for item in dirs if item not in exclude_dirs)
        for name in names:
            if suffix is not None and not name.endswith(suffix):
                continue
            path = Path(current) / name
            files.append(path.relative_to(base).as_posix())
    if not files:
        return None
    digest = hashlib.sha256()
    for rel in sorted(files):
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update((base / rel).read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def backend_source_digest(repo: Path | None = None) -> str | None:
    repo = repo if repo is not None else REPO
    return _source_digest(repo / "backend", _BACKEND_SOURCE_SKIP, ".py")


def ui_source_digest(repo: Path | None = None) -> str | None:
    repo = repo if repo is not None else REPO
    return _source_digest(repo / "ui" / "src", set())


def _stamp_value(stamp: Path) -> str | None:
    try:
        token = stamp.read_text(encoding="utf-8").split(None, 1)[0]
    except (OSError, IndexError):
        return None
    return token or None


def backend_freshness_problem(runtime: Path, repo: Path | None = None) -> str | None:
    """Verify the frozen runtime was built from the current backend sources.

    Prefer the content digest PyInstaller stamps in `.source-sha256`; fall back
    to the old mtime rule only for a runtime built before stamps existed.
    """
    repo = repo if repo is not None else REPO
    stamp = runtime.parent / _UI_SOURCE_STAMP
    current = backend_source_digest(repo)
    if stamp.is_file() and current is not None:
        expected = _stamp_value(stamp)
        if expected != current:
            return (
                f"stale backend runtime: {runtime} was built from different backend "
                "sources (content digest mismatch); rebuild with "
                "`cd backend && python -m PyInstaller backend.spec --clean -y`, "
                "re-deploy the pair, then package again."
            )
        return None
    newest_source = _newest_backend_source(repo)
    if newest_source is not None and runtime.stat().st_mtime < newest_source[0]:
        return (
            f"stale backend runtime: {runtime} is older than "
            f"{newest_source[1]}; the zip would ship a backend that predates its "
            "own source. Rebuild with "
            "`cd backend && python -m PyInstaller backend.spec --clean -y`, "
            "re-deploy the pair, then package again."
        )
    return None


def _newest_backend_source(repo: Path | None = None) -> tuple[float, str] | None:
    """返回后端源码里最新的 mtime 与路径；找不到返回 None。

    与 `test_packaging_contracts.py` 用同一套口径（排除 dist/build/__pycache__/
    tests/_internal），这样"打包脚本拒绝"与"测试变红"指向同一个事实，不会
    一个说旧、一个说新。
    """
    repo = repo if repo is not None else REPO
    base = repo / "backend"
    if not base.is_dir():
        return None
    newest: tuple[float, str] | None = None
    skip = _BACKEND_SOURCE_SKIP
    for current, dirs, files in os.walk(base):
        dirs[:] = [item for item in dirs if item not in skip]
        for name in files:
            if not name.endswith(".py"):
                continue
            path = Path(current) / name
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if newest is None or mtime > newest[0]:
                newest = (mtime, str(path.relative_to(repo)))
    return newest


def _newest_ui_source(repo: Path) -> tuple[float, str] | None:
    base = repo / "ui" / "src"
    if not base.is_dir():
        return None
    newest: tuple[float, str] | None = None
    for current, _dirs, files in os.walk(base):
        for name in files:
            path = Path(current) / name
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if newest is None or mtime > newest[0]:
                newest = (mtime, str(path.relative_to(repo)))
    return newest


def launcher_freshness_problem(launcher: Path, repo: Path | None = None) -> str | None:
    """Check that `LunarShroud.exe` was built after the UI it embeds.

    The embedded `FileVersion` only proves the Cargo package version, not that the
    shell was rebuilt after `ui/src` or `vite build` (`ui/dist/index.html`).
    Returns a readable problem string, or None when fresh.
    """
    repo = repo if repo is not None else REPO
    dist_index = repo / "ui" / "dist" / "index.html"
    if not dist_index.is_file():
        return f"missing {dist_index}; run the UI build before packaging"
    # Build metadata lives beside `dist/`, never inside the shipped web root.
    dist_stamp = dist_index.parent.parent / _UI_BUILD_STAMP
    current_ui = ui_source_digest(repo)
    if dist_stamp.is_file() and current_ui is not None:
        expected = _stamp_value(dist_stamp)
        if expected != current_ui:
            return (
                "stale launcher UI source: ui/src changed since the last "
                "`npm run build` (content digest mismatch); rebuild `ui/dist` "
                "and the shell, then re-deploy"
            )
        # Vite names bundles by content hash. Every asset the built index.html
        # references must be embedded in the launcher; a launcher built before
        # the last `vite build` cannot contain the new names.
        html = dist_index.read_text(encoding="utf-8", errors="ignore")
        asset_names = sorted(
            {
                Path(match).name
                for match in re.findall(r"(?:src|href)=\"\.?/?(assets/[^\"?#]+)", html)
            }
        )
        if asset_names:
            payload = launcher.read_bytes()
            missing = [name for name in asset_names if name.encode("utf-8") not in payload]
            if missing:
                return (
                    f"stale launcher UI bundle: {launcher.name} does not embed the "
                    f"current dist asset(s) {', '.join(missing)}; rebuild the shell "
                    "after `vite build` and re-deploy"
                )
        return None
    # Compatibility fallback for a dist built before `.source-sha256` existed.
    launcher_mtime = launcher.stat().st_mtime
    dist_mtime = dist_index.stat().st_mtime
    if launcher_mtime < dist_mtime:
        return (
            f"stale launcher UI bundle: {launcher.name} is older than "
            "ui/dist/index.html; rebuild the shell after `vite build` and re-deploy"
        )
    newest_src = _newest_ui_source(repo)
    if newest_src is not None and launcher_mtime < newest_src[0]:
        return (
            f"stale launcher UI source: {launcher.name} is older than "
            f"{newest_src[1]}; rebuild `ui/dist` and the shell, then re-deploy"
        )
    return None


def builder_identity_scan_enabled() -> bool:
    """GitHub-hosted runners have no maintainer identity to leak.

    Their home directory (the standard CI runner account) and workspace path
    are ephemeral public values, and the workspace name equals the public
    repository/product name, which legitimately appears in LICENSE, README and
    the launcher. Scanning those values only rejects valid release builds.
    Local and self-hosted builders still fail closed.
    """
    return os.environ.get("RUNNER_ENVIRONMENT", "").strip().lower() != "github-hosted"


def builder_identity_needles(repo: Path) -> dict[str, bytes]:
    """Builder-specific strings that must never appear inside shipped binaries."""
    home = Path.home()
    userprofile = os.environ.get("USERPROFILE", "").strip()
    import getpass

    values: dict[str, str] = {"home": str(home), "workspace": str(repo.resolve())}
    if userprofile:
        values["userprofile"] = userprofile
    other_home = Path(home).parent / getpass.getuser()
    values["user_home"] = str(other_home)
    if len(repo.name) >= 6:
        values["workspace_name"] = repo.name

    needles: dict[str, bytes] = {}
    for label, raw in values.items():
        variants = {raw, raw.replace("\\", "/"), raw.replace("/", "\\")}
        for index, variant in enumerate(sorted(v for v in variants if v)):
            if len(variant) >= 5:
                needles[f"{label}-{index}"] = variant.encode("utf-8", errors="ignore")
    return needles


def scan_builder_identity(root: Path, needles: dict[str, bytes]) -> list[str]:
    """Chunk-scan staged files for builder identity; returns relative paths hit."""
    if not needles:
        return []
    overlap = max(len(v) for v in needles.values()) - 1
    lowered = {key: value.lower() for key, value in needles.items()}
    problems: list[str] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        found: set[str] = set()
        prev = b""
        try:
            with path.open("rb") as handle:
                while True:
                    chunk = handle.read(8 * 1024 * 1024)
                    if not chunk:
                        break
                    data = prev + chunk
                    buf = data.lower()
                    for key, needle in lowered.items():
                        if needle in buf:
                            found.add(key)
                    prev = data[-overlap:] if overlap > 0 else b""
        except OSError:
            problems.append(f"{path.relative_to(root)}: unreadable during identity scan")
            continue
        if found:
            problems.append(f"{path.relative_to(root)}: builder identity ({sorted(found)[0]})")
    return problems


def read_launcher_file_version(path: Path) -> str:
    """读 launcher exe 里内嵌的 FileVersion（Windows VERSIONINFO）。

    为什么需要这道检查：清单一致性只保证"配置文件们互相同意"，它**看不见
    二进制本身**。一次真实踩坑：版本升到 1.0.0、后端重建了、清单全绿，但
    仓库根的 `LunarShroud.exe` 还是上一版的构建产物 —— 打出来的包叫
    1.0.0-portable，里面的壳却报 0.9.0-beta.2。用户装完看到的版本与说明不符，
    而所有自动化检查都是绿的。

    非 Windows 或读不到版本时返回空串；调用方**必须**把它当作拒绝（`return 4`），
    不能"读不到就跳过这道检查"——一个空的/损坏的 exe 会让大小与哈希都看起来正常。
    """
    if sys.platform != "win32":
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        version_dll = ctypes.WinDLL("version")
        size = version_dll.GetFileVersionInfoSizeW(str(path), None)
        if not size:
            return ""
        buffer = ctypes.create_string_buffer(size)
        if not version_dll.GetFileVersionInfoW(str(path), 0, size, buffer):
            return ""
        pointer = ctypes.c_void_p()
        length = wintypes.UINT()
        if not version_dll.VerQueryValueW(
            buffer, "\\", ctypes.byref(pointer), ctypes.byref(length)
        ):
            return ""
        # VS_FIXEDFILEINFO: 13 个 DWORD；第 2/3 个是文件版本 MS/LS
        fixed = ctypes.cast(pointer, ctypes.POINTER(wintypes.DWORD * 13)).contents
        ms, ls = int(fixed[2]), int(fixed[3])
        return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
    except (OSError, AttributeError, ValueError):
        return ""


def versions_equivalent(embedded: str, declared: str) -> bool:
    """比较 Windows VERSIONINFO 的四段版本与语义版本。

    VERSIONINFO 的 FileVersion 结构上是**四段**（VS_FIXEDFILEINFO 里两个
    DWORD），所以 `1.0.0` 一定被写成 `1.0.0.0`。直接用 `!=` 比较，任何
    合法构建都会被判成"过期"—— 那是把工具实现细节当成了版本差异。

    只把 missing 的第四段补 0 再比；**不做**前缀放宽（`1.0` 不等于 `1.0.0.1`），
    否则真·旧版本会被放过去，这道门就白加了。
    """
    def pad(parts: list[str]) -> list[str]:
        padded = list(parts)
        while len(padded) < 4:
            padded.append("0")
        return padded

    left = pad(embedded.split("."))
    right = pad(declared.split("."))
    return left == right


def inspect_zip_contents(zip_path: Path, name: str) -> list[str]:
    """读回 zip 的真实条目清单，返回"不该出现的东西"列表（空 = 通过）。

    校验分两面：
      * **禁止项**：源码、测试、用户数据、工具状态、日志、缓存。这些一旦进包
        就是隐私泄露。`data/` 是最严重的一类——它装的是开发机上真实的
        chats.db / history.db / config.json / instance 日志。
      * **白名单结构**：`backend/` 下只许有 `backend.exe` 与 `_internal/...`。
        白名单比黑名单可靠：将来新增的目录（例如今天才出现的 `.mimosa/`）
        不会因为没人补排除规则而漏出去。

    同时在包名层面拒绝 `__pycache__`、`.pyc`、`.log`、`.db`、`tests`、`build`、
    `dist` 这些在任何位置出现都不属于运行时的东西。
    """
    import zipfile

    forbidden_dir_names = {
        "tests", "test", "build", "dist", ".mimosa", "data",
        "__pycache__", ".git", ".venv", "node_modules", ".pytest_cache",
    }
    forbidden_suffixes = (".pyc", ".pyo", ".log", ".db", ".db-wal", ".db-shm", ".py")
    problems: list[str] = []
    with zipfile.ZipFile(zip_path) as archive:
        for entry in archive.infolist():
            full = entry.filename.replace("\\", "/")
            if not full.startswith(f"{name}/"):
                problems.append(f"entry outside the package root: {full}")
                continue
            rel = full[len(name) + 1:]
            if not rel or rel.endswith("/"):
                continue  # directory marker
            parts = rel.split("/")

            for part in parts[:-1]:
                if part.lower() in forbidden_dir_names:
                    problems.append(f"forbidden directory '{part}' in {rel}")
                    break
            if any(part.lower() in forbidden_dir_names for part in parts[:-1]):
                continue
            if rel.lower().endswith(forbidden_suffixes):
                problems.append(f"forbidden file type in {rel}")
                continue

            # backend/ 下只能是 backend.exe 或 _internal/...（白名单）。
            if len(parts) >= 2 and parts[0] == "backend":
                if parts[1] == "backend.exe":
                    continue
                if parts[1] == "_internal":
                    continue
                problems.append(f"backend/ may only contain backend.exe and _internal/, found {rel}")
            elif len(parts) >= 2:
                # 包根只允许"使用说明.txt"这类顶层文件，不允许额外目录。
                problems.append(f"unexpected top-level directory in package: {rel}")

    # 去重并保持顺序，避免同一目录下每个文件报一条同样的错。
    seen: set[str] = set()
    unique: list[str] = []
    for item in problems:
        if item not in seen:
            seen.add(item)
            unique.append(item)
    return unique


def main() -> int:
    # Non-ASCII staged paths (e.g. the Chinese usage file) must not crash the
    # failure report on Windows consoles whose encoding is cp1252.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    # 版本一致性是打包的**前提**，不是事后检查：包名由 tauri.conf.json 决定，
    # 而 launcher 二进制由 Cargo.toml 决定。两者不一致时产出的是一个自相矛盾的
    # 分发包，所以在这里直接拒绝，而不是打出来再让用户发现。
    cargo_version = read_cargo_version()
    if cargo_version != VERSION:
        print(
            f"version mismatch: tauri.conf.json={VERSION} but Cargo.toml={cargo_version}; "
            "refusing to build a package whose name contradicts its contents"
        )
        return 3

    launcher = REPO / "LunarShroud.exe"
    backend = REPO / "backend" / "backend.exe"
    internal = REPO / "backend" / "_internal"
    for path in (launcher, backend, internal):
        if not path.exists():
            print(f"missing: {path}; deploy the pair first")
            return 2

    # 二进制自己的版本号也必须对得上。清单一致但 exe 是旧构建时，包名会撒谎。
    #
    # **读不到版本同样是拒绝，不是跳过。** 这一条曾经是 fail-open：读不出
    # FileVersion 就打印一行 note 继续打包。2026-12-09 实测踩到——仓库根的
    # `LunarShroud.exe` 是一个 **0 字节**的残留文件（12-08 13:41），
    # `path.exists()` 为真、`GetFileVersionInfoSizeW` 返回 0，于是它会被原样
    # 打进 zip，而包名、条目数、大小、哈希全都"正常"。这正是本文件
    # `test_packaging_version_source.py` 的 docstring 早就写明要避免的形态
    # （"版本读不到时**不**静默放行成功路径"），只是当时没有测试钉住那条分支。
    embedded = read_launcher_file_version(launcher)
    if not embedded:
        print(
            f"cannot read {launcher.name}'s embedded FileVersion (size "
            f"{launcher.stat().st_size} B); refusing to package a launcher whose "
            "version cannot be verified. Rebuild the shell (cargo tauri build) and "
            "re-deploy the pair."
        )
        return 4
    if not versions_equivalent(embedded, VERSION):
        print(
            f"stale launcher: {launcher.name} reports {embedded} but this release is "
            f"{VERSION}; rebuild the shell (cargo tauri build) and re-deploy, "
            "or the package name will contradict its contents"
        )
        return 4

    # 后端的**新鲜度**是打包的前提，与版本号同等重要。
    #
    # 2026-12-06 实测：19:29 出了 backend.exe，19:41 修了后端源码，19:49 出了
    # 启动器，然后打包"成功"——zip 里那个后端比源码旧 12 分钟，不含那次修复。
    # 版本号一致、哈希全新、大小合理，**没有任何外部信号**指出问题；当时是靠
    # 事后补跑 `test_packaging_contracts.py` 才发现的。
    #
    # 那条测试仍然保留（它是 CI 里的探测器），但发布链路不能只依赖"有人记得跑
    # 全量测试"。这里在**打 zip 之前**直接比较，失败就拒绝产出。
    backend_problem = backend_freshness_problem(backend)
    if backend_problem is not None:
        print(backend_problem)
        return 5

    launcher_ui_problem = launcher_freshness_problem(launcher)
    if launcher_ui_problem is not None:
        print(launcher_ui_problem)
        return 7

    if STAGE.exists():
        shutil.rmtree(STAGE)
    STAGE.mkdir(parents=True)
    shutil.copy2(launcher, STAGE / "LunarShroud.exe")
    for extra in ("LICENSE", "README.md"):
        source = REPO / extra
        if source.exists():
            shutil.copy2(source, STAGE / extra)
    (STAGE / "使用说明.txt").write_text(
        README.format(version=VERSION), encoding="utf-8", newline="\r\n"
    )
    # 便携标记：让后端把数据放在**解压目录**，而不是 `%APPDATA%`。
    #
    # 为什么需要一个显式标记：zip 里永远不含 `data/`（那是构建产物，§2.34 的
    # 隐私规则要求排除），所以"解压后旁边有没有 data/"这个判据在全新解压时
    # 恒为假。没有标记时后端仍按历史行为落到 `%APPDATA%\LunarShroud` ——
    # 对便携包来说那意味着"用户把解压目录搬到 D 盘，数据还留在 C 盘"，而
    # 知识库可能很大。标记文件让"便携版 = 数据跟着走"成为一个确定的承诺。
    #
    # 后端读 `<backend>/portable.txt` 或 `<launcher>/portable.txt`，外壳也读
    # 同一对位置（`data_dir_candidates`），两侧对"便携"的判断因此不会分叉。
    (STAGE / "portable.txt").write_text(
        "This portable package keeps its data in the data/ folder next to this file.\r\n",
        encoding="utf-8",
        newline="\r\n",
    )
    # 便携包的 `backend/` 目录**只允许**装运行时必需的两项：
    #   backend.exe + _internal/
    #
    # 这里以前是 `shutil.copytree(backend.parent, ...)`，即把仓库的整个
    # `backend/` 源码目录搬进分发包。实测后果（2026-11-02 对发布包逐条清点）：
    #   tests/   102 个文件，含 test_api_integration.py 等**硬编码测试令牌**
    #   data/    用户真实数据：chats.db、history.db、config.json、instance 日志、
    #            7 个本机预设 —— 等于把开发机的聊天记录随公开包发出去
    #   .mimosa/ 41 个文件，AI 编码工具的内部状态与源码基线快照
    #   dist/    769 个文件（dist/backend 副本的二次嵌套）、build/ 16、
    #            __pycache__/ 4、backend-child.log
    # 这些既不是运行时，也绝不能出现在用户下载的 zip 里。
    #
    # 用白名单而不是黑名单：新增的目录（今天的 .mimosa 就是）不会因为有人忘了
    # 更新排除规则而泄漏。漏掉必需文件会在下面的自检里立刻被发现。
    backend_dest = STAGE / "backend"
    backend_dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(backend, backend_dest / "backend.exe")
    shutil.copytree(internal, backend_dest / "_internal")

    # 构建者身份字节扫描：兑现 docs/BUILDING.md / docs/RELEASE.md 的承诺，
    # 在**写出 zip 之前**对 staging 全量文件做字节扫描，命中即拒绝出包。
    if builder_identity_scan_enabled():
        identity_hits = scan_builder_identity(STAGE, builder_identity_needles(REPO))
    else:
        print("builder identity scan skipped on GitHub-hosted runner (ephemeral public paths)")
        identity_hits = []
    if identity_hits:
        print("refusing to publish: staged files contain builder identity:")
        for item in identity_hits:
            print(f"  - {item}")
        return 8

    ZIP_PATH.parent.mkdir(parents=True, exist_ok=True)
    if ZIP_PATH.exists():
        ZIP_PATH.unlink()
    # Deterministic entries: a release hash is only useful if rebuilding the
    # same inputs produces the same bytes. File mtimes would otherwise leak in.
    stamp = (2026, 10, 24, 0, 0, 0)
    with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(STAGE.rglob("*")):
            if not path.is_file():
                continue
            info = zipfile.ZipInfo(str(Path(NAME) / path.relative_to(STAGE)), date_time=stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, path.read_bytes())

    # ── 发布前自检（fail-closed）──
    #
    # 白名单复制已经排除了源码目录，但这一步要独立地把关：**从 zip 自己**读回
    # 条目清单再判断，而不是相信 staging 目录的构造过程。构造逻辑将来被改动时，
    # 只有"读回真实产物"的检查还能拦住泄漏。
    problems = inspect_zip_contents(ZIP_PATH, NAME)
    if problems:
        print("refusing to publish: the zip contains entries it must never contain:")
        for item in problems:
            print(f"  - {item}")
        try:
            ZIP_PATH.unlink()
        except OSError:
            pass
        return 5

    total = sum(1 for _ in STAGE.rglob("*") if _.is_file())
    print(f"staged files: {total}")
    print(f"zip: {ZIP_PATH}")
    print(f"zip size: {ZIP_PATH.stat().st_size / (1024*1024):.1f} MiB")
    print(f"zip sha256: {sha256(ZIP_PATH)}")
    print(f"launcher sha256: {sha256(launcher)}")
    print(f"backend sha256: {sha256(backend)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
