"""打包脚本不得持有第二份版本号。

`test_regressions.py::test_release_version_is_consistent_across_manifests`
已经钉住了"tauri.conf.json / Cargo.toml / Cargo.lock / CHANGELOG / README
五处一致"。这里补的是它没有、而且性质不同的一条：

**版本号只能有机器可读的一处来源，打包脚本必须读它，不能自己写一份。**

为什么这不是重复：`tools/package_portable.py` 曾经硬编码
`VERSION = "0.9.0-beta.2"`。它不参与上面那条 manifest 比对，所以"改了
tauri.conf.json 却忘了改打包脚本"**不会让任何测试变红** —— 只会产出一个
文件名说 1.0.0、里面装 0.9 的 zip。这个缺陷只有在用户解压并看到版本不符时
才暴露，而那时包已经发出去了。

它现在改为从 `tauri.conf.json` 读取，并交叉校验 `Cargo.toml`；一旦再次出现
字面量赋值，这条断言就红。
"""
from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGER = REPO_ROOT / "tools" / "package_portable.py"


def test_packager_reads_the_version_instead_of_hardcoding_it():
    source = PACKAGER.read_text(encoding="utf-8")
    assert "read_version()" in source, (
        "packager must read the version from src-tauri/tauri.conf.json"
    )
    hardcoded = re.search(r'(?m)^\s*VERSION\s*=\s*["\']', source)
    assert hardcoded is None, (
        "packager hardcodes a version literal again; a bumped tauri.conf.json "
        "would then produce a zip whose name contradicts its contents"
    )


def test_packager_cross_checks_cargo_toml():
    """包名来自 tauri.conf.json，而二进制版本来自 Cargo.toml。

    两者不一致时产出的分发包自相矛盾，所以打包必须**在写出 zip 之前**拒绝，
    而不是打出来以后再靠人发现。
    """
    source = PACKAGER.read_text(encoding="utf-8")
    assert "read_cargo_version()" in source
    assert "version mismatch" in source, "packager must refuse a mismatched version"


def test_packager_refuses_a_stale_launcher_binary():
    """清单一致 ≠ 内容一致：还必须比对 exe 自己内嵌的版本。

    真实踩坑：版本升到 1.0.0、后端重建、五个清单全绿，但仓库根的
    `LunarShroud.exe` 仍是上一版构建产物。打出来的包叫 `1.0.0-portable`，
    里面的壳报 `0.9.0.0`；安装完看到的版本与说明不符，而所有自动化检查都是
    绿的。这条检查就是为那次事故钉的。

    它必须 fail-closed：版本读不到时**不**静默放行成功路径，读得到但不一致
    时必须返回非 0 退出码。后半句原来只断言了 `return 4` 存在 —— 而 `return 4`
    在"读得到但不一致"分支里，读不到的那条分支完全绕开了它。分支本身由
    `test_packager_refuses_a_launcher_whose_version_cannot_be_read` 钉住。
    """
    source = PACKAGER.read_text(encoding="utf-8")
    assert "read_launcher_file_version" in source, (
        "packager must read the launcher's embedded FileVersion"
    )
    assert "stale launcher" in source, "packager must refuse a stale launcher binary"
    # 拒绝时必须用非 0 返回，而不是只打印一行警告继续打包。
    assert re.search(r"return\s+4", source), (
        "stale launcher must abort packaging with a non-zero exit"
    )


def test_packager_refuses_a_launcher_whose_version_cannot_be_read():
    """读不到版本必须拒绝，不能"打印一行 note 就继续"。

    2026-12-09 实测：仓库根的 `LunarShroud.exe` 是一个 **0 字节**文件
    （2026-12-08 13:41 的部署残留）。`path.exists()` 为真，
    `GetFileVersionInfoSizeW` 返回 0，而当时的代码打印
    `note: could not read the launcher's embedded version; skipping that check`
    后**继续**打包 —— 一个 0 字节的壳会被原样写进 zip，而版本号、条目数、
    大小、哈希四项检查全部"正常"。

    这正是本文件第一条测试 docstring 里写明的 fail-closed 要求，只是当时没有
    任何断言覆盖那条分支：`assert "stale launcher"` 与 `assert re.search("return 4")`
    在"读不到"路径上都不成立，因为它们属于另一条 if。
    """
    source = PACKAGER.read_text(encoding="utf-8")
    assert "skipping that check" not in source, (
        "the packager must not skip the embedded-version check when it cannot read one"
    )
    # `if not embedded:` 之后必须紧接一个 return 4，而不是 print 完继续往下走。
    assert re.search(r"if not embedded:\s*\n(?:.*\n)*?\s*return\s+4", source), (
        "an unreadable launcher version must abort packaging with a non-zero exit"
    )


def test_packager_refuses_a_backend_older_than_its_source():
    """版本号一致、哈希全新，也可能装着一个不含最新修复的后端。

    2026-12-06 实测链条：19:29 出 backend.exe → 19:41 改后端源码 → 19:49 出
    启动器 → 打包"成功"。zip 里那个后端比源码旧 12 分钟，不含那次路由修复，
    而版本号、条目数、大小、哈希全都正常。当时是靠事后补跑
    `test_packaging_contracts.py` 才发现的 —— 而那条测试在打包时被 `--ignore`
    跳过了。

    所以新鲜度必须是**打包脚本自己的**前置条件，不能只依赖"有人记得跑测试"。
    与 `test_packaging_contracts.py` 用同一套 mtime 口径，两处指向同一个事实。
    """
    source = PACKAGER.read_text(encoding="utf-8")
    assert "_newest_backend_source(repo)" in source, (
        "packager must keep the mtime fallback for runtimes built before stamps"
    )
    assert "backend_freshness_problem(backend)" in source, (
        "packager must run the backend freshness gate before writing the zip"
    )
    assert "stale backend runtime" in source, (
        "packager must refuse to ship a backend that predates its own source"
    )
    assert re.search(r"return\s+5", source), (
        "a stale backend must abort packaging with a non-zero exit, not a warning"
    )
    # 口径必须与契约测试一致，否则一个说旧、一个说新。
    assert '{"dist", "build", "__pycache__", "tests", "_internal", "data"}' in source or (
        re.search(r'_BACKEND_SOURCE_SKIP\s*=\s*\{[^}]*"dist"[^}]*\}', source) is not None
    ), "the freshness scan must exclude build outputs and tests"


def test_file_version_comparison_tolerates_the_four_part_form():
    """VERSIONINFO 的 FileVersion 结构上是四段，所以 `1.0.0` 写成 `1.0.0.0`。

    用 `!=` 直接比会把**每一个合法构建**判成过期（实测就踩了：刚重建出 1.0.0
    的壳，打包器报 "reports 1.0.0.0 but this release is 1.0.0" 并拒绝出包）。
    但也不能放宽成前缀匹配，否则 `1.0` 会放过 `1.0.0.1` 这种真·旧版本。
    """
    import importlib.util

    spec = importlib.util.spec_from_file_location("packager", PACKAGER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    # 等价：只是第四段补零
    assert module.versions_equivalent("1.0.0.0", "1.0.0")
    assert module.versions_equivalent("1.0.0", "1.0.0.0")
    assert module.versions_equivalent("1.2.3.4", "1.2.3.4")
    # 不等价：真实差异必须被拒绝
    assert not module.versions_equivalent("0.9.0.0", "1.0.0")
    assert not module.versions_equivalent("1.0.0.1", "1.0.0")
    assert not module.versions_equivalent("1.0", "1.0.0.1")
    assert not module.versions_equivalent("1.0.0", "1.0.1")


def test_release_build_passes_brepro_so_the_launcher_is_reproducible():
    """MSVC 链接器必须收到 `/Brepro`，否则 launcher 每次构建哈希都不同。

    实测：只设 `SOURCE_DATE_EPOCH` 时，PE 的 COFF TimeDateStamp 仍是墙钟时间
    （两次构建分别 1793601298 / 实测漂移），加上 `-C link-arg=/Brepro` 后固定
    为内容派生值，两次构建得到同一个 SHA-256（7eae1d96…）。

    文档曾声称"两次构建哈希一致"，但那是在没有第二次实测的情况下写下的。
    这条断言把修复钉在**发布工作流**上：改了 RUSTFLAGS 却漏掉 /Brepro，发布
    路径就会重新变成不可重复，而构建本身依然全绿。
    """
    workflow = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(
        encoding="utf-8"
    )
    assert "link-arg=/Brepro" in workflow, (
        "release workflow must pass /Brepro or the launcher is not byte-reproducible"
    )
    # 身份重映射也不能丢（否则用户名会进二进制）。
    assert "remap-path-prefix" in workflow


def test_packager_copies_only_the_runtime_not_the_whole_source_tree():
    """便携包的 `backend/` 只能是 backend.exe + _internal/。

    实际事故（2026-11-02 对发布包逐条清点）：它此前用
    `shutil.copytree(backend.parent, ...)`，把整个源码目录搬进了分发包：

      * `tests/`（102 个文件）—— 含硬编码测试令牌，被安全复查直接报出
      * `data/`  —— **开发机的真实用户数据**：chats.db、history.db、
                    config.json、instance 日志、7 个本机预设
      * `.mimosa/`（41 个文件）—— AI 编码工具的内部状态与源码基线快照
      * `dist/`（769）、`build/`（16）、`__pycache__/`、backend-child.log

    包体积 136.7 MiB，其中绝大部分是这些不该发布的东西；清理后 38.8 MiB。
    把开发机的聊天记录随公开包发出去，是比"多了几个无关文件"严重得多的问题。
    """
    source = PACKAGER.read_text(encoding="utf-8")
    assert "backend_dest" in source, "packager must copy the runtime explicitly"

    # 只在**可执行代码**里找那个调用，不在注释里找：上面的说明文字为了讲清
    # 事故原因必须引用原来的写法，用裸字符串匹配会把注释当成违规（第一版
    # 测试就是这么误报的）。剥掉注释行再判断。
    code_lines = []
    for line in source.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        code_lines.append(line)
    code_only = "\n".join(code_lines)
    assert "copytree(backend.parent" not in code_only, (
        "packager must not copy the whole backend/ source tree into the package"
    )


def test_packager_inspects_the_finished_zip_and_refuses_leaks():
    """必须在**从 zip 读回**的条目上把关，而不是相信 staging 的构造过程。

    构造逻辑将来被改动时，只有"读回真实产物"的检查还能拦住泄漏；而且它
    必须 fail-closed（删掉 zip 并非 0 退出），否则会带着数据出包。
    """
    import importlib.util

    spec = importlib.util.spec_from_file_location("packager_inspect", PACKAGER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert callable(module.inspect_zip_contents)
    source = PACKAGER.read_text(encoding="utf-8")
    assert "refusing to publish" in source
    assert re.search(r"return\s+5", source), "leaking zip must abort with non-zero exit"

    # 用真实 zip 的形状构造两个最小样例，验证判定逻辑本身。
    import tempfile
    import zipfile

    def build(entries: dict[str, bytes]) -> Path:
        handle = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
        handle.close()
        path = Path(handle.name)
        with zipfile.ZipFile(path, "w") as archive:
            for name, payload in entries.items():
                archive.writestr(name, payload)
        return path

    good = build(
        {
            "pkg/LunarShroud.exe": b"x",
            "pkg/backend/backend.exe": b"x",
            "pkg/backend/_internal/python311.dll": b"x",
            "pkg/使用说明.txt": b"x",
        }
    )
    try:
        assert module.inspect_zip_contents(good, "pkg") == []
    finally:
        good.unlink()

    for bad_entry in (
        "pkg/backend/tests/test_auth_coverage.py",
        "pkg/backend/data/chats.db",
        "pkg/backend/.mimosa/hook-state/x.json",
        "pkg/backend/main.py",
        "pkg/backend/build/x.txt",
        "pkg/backend/backend-child.log",
    ):
        dirty = build({bad_entry: b"x"})
        try:
            assert module.inspect_zip_contents(dirty, "pkg"), (
                f"inspector must reject {bad_entry}"
            )
        finally:
            dirty.unlink()



def test_portable_readme_template_matches_real_layout_and_navigation():
    """`使用说明.txt` 不得再写错数据目录、过时导航或“绝不联网”。"""
    import importlib.util

    spec = importlib.util.spec_from_file_location("packager_doc", PACKAGER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    text = module.README.format(version="9.9.9")

    assert "portable.txt" in text and "data\\" in text
    assert "删除前请先备份" in text
    assert "默认在 %APPDATA%" not in text and "backend\\data" not in text
    for label in ("设置 → 常规", "设置 → 系统与引擎", "模型库", "加载模型"):
        assert label in text, f"missing real UI label: {label}"
    for stale in ("设置 → 路径", "模型工作区"):
        assert stale not in text, f"stale UI label still present: {stale}"
    assert "联网搜索" in text and "逐次批准" in text
    assert "不联网、" not in text


def test_launcher_freshness_gate_compares_ui_dist_and_ui_src(tmp_path):
    import importlib.util
    import os

    spec = importlib.util.spec_from_file_location("packager_fresh", PACKAGER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    (tmp_path / "ui" / "src").mkdir(parents=True)
    (tmp_path / "ui" / "dist").mkdir(parents=True)
    src_file = tmp_path / "ui" / "src" / "App.tsx"
    src_file.write_text("export {};", encoding="utf-8")
    dist_file = tmp_path / "ui" / "dist" / "index.html"
    dist_file.write_text("<html></html>", encoding="utf-8")
    launcher = tmp_path / "LunarShroud.exe"
    launcher.write_bytes(b"MZ")

    os.utime(src_file, (1000, 1000))
    os.utime(dist_file, (2000, 2000))
    os.utime(launcher, (3000, 3000))
    assert module.launcher_freshness_problem(launcher, tmp_path) is None

    # Older than built bundle -> rejected even if newer than src.
    os.utime(launcher, (1500, 1500))
    assert module.launcher_freshness_problem(launcher, tmp_path) is not None

    # Newer than dist but older than a src edit -> rejected.
    os.utime(launcher, (2500, 2500))
    os.utime(src_file, (2600, 2600))
    assert module.launcher_freshness_problem(launcher, tmp_path) is not None

    # Missing dist bundle -> fail closed.
    dist_file.unlink()
    assert module.launcher_freshness_problem(launcher, tmp_path) is not None

    source = PACKAGER.read_text(encoding="utf-8")
    assert "launcher_freshness_problem(launcher)" in source
    gate_idx = source.index("if launcher_ui_problem is not None:")
    assert "return 7" in source[gate_idx : gate_idx + 300]


def test_builder_identity_scan_blocks_injected_home_path(tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location("packager_id", PACKAGER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    bs = chr(92)
    needles = {"home-0": f"C:{bs}Users{bs}builder_secret_99".encode()}
    (tmp_path / "backend").mkdir()
    clean = tmp_path / "LunarShroud.exe"
    clean.write_bytes(b"clean binary")
    dirty = tmp_path / "backend" / "_internal" / "leak.pyd"
    dirty.parent.mkdir()
    dirty.write_bytes(b"x" * 100 + b"prefix " + needles["home-0"] + b"\\file.py")

    hits = module.scan_builder_identity(tmp_path, needles)
    assert len(hits) == 1 and "leak.pyd" in hits[0]

    source = PACKAGER.read_text(encoding="utf-8")
    assert "scan_builder_identity(STAGE" in source
    gate_idx = source.index("if identity_hits:")
    assert "return 8" in source[gate_idx : gate_idx + 400]


def test_github_hosted_runner_skips_builder_identity_scan(monkeypatch):
    """Hosted-runner paths are public; scanning them only rejects real releases.

    Regression: the v2.3.1 release CI failed because the workspace name equals
    the product name (LICENSE/README/launcher) and pydantic-core/watchfiles
    embed the runneradmin home. Local and self-hosted builders stay fail-closed.
    """
    import importlib.util

    spec = importlib.util.spec_from_file_location("packager_id_ci", PACKAGER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    monkeypatch.delenv("RUNNER_ENVIRONMENT", raising=False)
    assert module.builder_identity_scan_enabled() is True
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "self-hosted")
    assert module.builder_identity_scan_enabled() is True
    monkeypatch.setenv("RUNNER_ENVIRONMENT", "github-hosted")
    assert module.builder_identity_scan_enabled() is False

    source = PACKAGER.read_text(encoding="utf-8")
    assert "if builder_identity_scan_enabled():" in source
    gate_idx = source.index("if identity_hits:")
    assert "return 8" in source[gate_idx : gate_idx + 500]
    assert 'sys.stdout.reconfigure(errors="backslashreplace")' in source


def test_portable_smoke_surfaces_launcher_startup_errors(tmp_path):
    """A cold-start failure must report *why*, not just "not ready in time"."""
    import importlib.util

    import pytest

    spec = importlib.util.spec_from_file_location(
        "portable_smoke_errors", REPO_ROOT / "tools" / "verify_portable_smoke.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    profile = tmp_path / "profile"
    log = profile / "AppData" / "Roaming" / "LunarShroud" / "logs" / "launcher.log"
    log.parent.mkdir(parents=True)
    log.write_text(
        "[1] starting backend\n[2] error: backend start failed: boom\n", encoding="utf-8"
    )
    package_root = tmp_path / "pkg"
    package_root.mkdir()

    class StillRunning:
        def poll(self):
            return None

    with pytest.raises(RuntimeError, match="backend start failed: boom"):
        module.wait_for_backend_ready(StillRunning(), profile, package_root, 5)
    collected = module.collect_logs(profile, package_root)
    assert any("backend start failed" in line for line in collected["launcher"])

    source = (REPO_ROOT / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
    assert "error: backend start failed:" in source
    assert "error: backend not ready within" in source
    assert "Duration::from_secs(90)" in source


def test_workflows_run_ui_lint_smoke_and_real_packaging_contracts():
    ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    release = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "npm run lint" in ci
    assert "npm run lint" in release
    assert "verify_portable_smoke.py" in release
    assert "发布签名由后续步骤统一处理" not in release
    # CI 必须在 PyInstaller 之后补跑打包契约，消除新鲜度测试的 CI 恒 skip。
    assert ci.index("PyInstaller backend.spec") < ci.index("pytest backend/tests/test_packaging_contracts.py")


def test_freshness_gates_use_content_digests_not_bare_mtime(tmp_path):
    """A comment touch must not look stale; a real edit or missing asset must."""
    import importlib.util
    import os

    spec = importlib.util.spec_from_file_location("packager_digest", PACKAGER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    # --- UI: source digest + embedded asset fingerprint ---
    (tmp_path / "ui" / "src").mkdir(parents=True)
    (tmp_path / "ui" / "dist").mkdir(parents=True)
    src_file = tmp_path / "ui" / "src" / "App.tsx"
    src_file.write_text("export const answer = 42;\n", encoding="utf-8")
    dist_file = tmp_path / "ui" / "dist" / "index.html"
    dist_file.write_text(
        '<script type="module" src="./assets/index-abc123.js"></script>', encoding="utf-8"
    )
    stamp = tmp_path / "ui" / ".build-source-sha256"
    stamp.write_text(f"{module.ui_source_digest(tmp_path)}  ui/src\n", encoding="utf-8")
    launcher = tmp_path / "LunarShroud.exe"
    launcher.write_bytes(b"MZ ... assets/index-abc123.js ...")
    # Source mtime and dist mtime newer than the launcher: mtime would say stale.
    os.utime(launcher, (1000, 1000))
    os.utime(dist_file, (2000, 2000))
    os.utime(src_file, (3000, 3000))
    assert module.launcher_freshness_problem(launcher, tmp_path) is None

    # Real source edit after build -> content digest mismatch.
    src_file.write_text("export const answer = 43;\n", encoding="utf-8")
    problem = module.launcher_freshness_problem(launcher, tmp_path)
    assert problem is not None and "content digest" in problem
    src_file.write_text("export const answer = 42;\n", encoding="utf-8")
    assert module.launcher_freshness_problem(launcher, tmp_path) is None

    # Dist rebuilt (stamp refreshed) but launcher still embeds the old bundle name.
    launcher.write_bytes(b"MZ ... assets/index-old999.js ...")
    problem = module.launcher_freshness_problem(launcher, tmp_path)
    assert problem is not None and "index-abc123.js" in problem

    # --- Backend: stamped content digest ignores comment-only mtime changes ---
    (tmp_path / "backend" / "api").mkdir(parents=True)
    backend_main = tmp_path / "backend" / "main.py"
    backend_main.write_text("print('hello')\n", encoding="utf-8")
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()
    runtime = runtime_dir / "backend.exe"
    runtime.write_bytes(b"MZ")
    backend_stamp = runtime_dir / ".source-sha256"
    backend_stamp.write_text(
        f"{module.backend_source_digest(tmp_path)}  backend\n", encoding="utf-8"
    )
    os.utime(runtime, (1000, 1000))
    os.utime(backend_main, (3000, 3000))
    assert module.backend_freshness_problem(runtime, tmp_path) is None

    backend_main.write_text("print('hello world')\n", encoding="utf-8")
    problem = module.backend_freshness_problem(runtime, tmp_path)
    assert problem is not None and "content digest" in problem
