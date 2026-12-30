"""Static guards for the PyInstaller product.

Source-mode tests cannot catch modules that the frozen build omits. The
2026-10-21 packaged audit found exactly that: ``backend.spec`` excluded PyYAML
while ``model_manifest._load_yaml`` imports it lazily, so every ``model.yaml``
silently became "not found" in the shipped backend.
"""
from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SPEC = REPO_ROOT / "backend" / "backend.spec"


def test_packaged_backend_includes_lazily_imported_pyyaml():
    source = SPEC.read_text(encoding="utf-8-sig")
    assert "collect_submodules('yaml')" in source
    assert "'yaml', 'PyYAML'" not in source


def test_a_built_runtime_is_not_older_than_the_source_it_ships():
    """A stale onedir runtime must not be deployable as if it were current.

    Measured 2026-11-26: `PyInstaller` was run from the repository root instead of
    from `backend/`, so it wrote `<repo>/dist/backend/` and left the previous build in
    `backend/dist/backend/`. The deployer copied the stale one, and the only symptom
    was that three newly added modules were missing from the shipped exe — `build.rs`
    and every unit test still passed, because both directories are a valid onedir
    runtime.

    The check prefers the content digest PyInstaller writes in `.source-sha256`
    next to `backend.exe`, so a comment-only timestamp change is not stale while
    any real source edit after the build is. Older runtimes without a stamp fall
    back to comparing `backend.exe`'s mtime against the newest source file.

    Skipped when nothing has been built: a clean checkout has no runtime to judge,
    and failing there would block development instead of catching a defect.
    """
    runtime = REPO_ROOT / "backend" / "dist" / "backend" / "backend.exe"
    if not runtime.is_file():
        import pytest

        pytest.skip("no built runtime in this tree")
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "packager_contracts", REPO_ROOT / "tools" / "package_portable.py"
    )
    assert spec and spec.loader
    packager = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(packager)
    problem = packager.backend_freshness_problem(runtime)
    assert problem is None, problem


def test_built_launcher_embeds_the_current_ui_dist_and_source_digest():
    """The shipped launcher must contain the assets of the current `ui/dist`.

    Checking only mtimes let a comment-only touch look stale and never looked
    at what the launcher actually embeds. `launcher_freshness_problem` compares
    the content digest stamped by `vite build` and requires every asset
    referenced by `dist/index.html` to be present inside the launcher binary.
    """
    launcher = REPO_ROOT / "LunarShroud.exe"
    if not launcher.is_file():
        import pytest

        pytest.skip("no deployed launcher in this tree")
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "packager_launcher_contracts", REPO_ROOT / "tools" / "package_portable.py"
    )
    assert spec and spec.loader
    packager = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(packager)
    problem = packager.launcher_freshness_problem(launcher)
    assert problem is None, problem


def test_deployed_pair_and_portable_zip_match_the_built_artifacts():
    """The root pair and the portable zip must be the same bytes as the builds."""
    import hashlib
    import zipfile

    built_backend = REPO_ROOT / "backend" / "dist" / "backend" / "backend.exe"
    deployed_backend = REPO_ROOT / "backend" / "backend.exe"
    deployed_launcher = REPO_ROOT / "LunarShroud.exe"
    if not (built_backend.is_file() and deployed_backend.is_file() and deployed_launcher.is_file()):
        import pytest

        pytest.skip("nothing has been built/deployed in this tree")

    def digest(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    assert digest(deployed_backend.read_bytes()) == digest(built_backend.read_bytes()), (
        "root backend/backend.exe differs from backend/dist/backend/backend.exe; "
        "redeploy the onedir pair before packaging"
    )
    zips = sorted((REPO_ROOT / "release").glob("LunarShroud-*-portable-x64.zip"))
    if not zips:
        import pytest

        pytest.skip("no portable zip in this tree")
    archive = zips[-1]
    with zipfile.ZipFile(archive) as handle:
        names = handle.namelist()
        prefix = names[0].split("/", 1)[0]
        assert digest(handle.read(f"{prefix}/LunarShroud.exe")) == digest(
            deployed_launcher.read_bytes()
        ), f"{archive.name} carries a launcher different from the repo-root one"
        assert digest(handle.read(f"{prefix}/backend/backend.exe")) == digest(
            deployed_backend.read_bytes()
        ), f"{archive.name} carries a backend different from the repo-root one"


def test_every_backend_subpackage_has_an_init_file():
    """A namespace package works from source and can vanish from a frozen build.

    PyInstaller's import analysis walks real modules. A directory without
    `__init__.py` is a namespace package: `import storage.scheduled_tasks_db`
    succeeds in the source tree and can fail in the packaged backend with
    `ModuleNotFoundError` — on the first scheduled-task request, not at startup, so
    nothing looks broken until a user clicks the feature.

    Measured 2026-11-25 while adding `backend/storage/`: it had no `__init__.py`.
    """
    backend = REPO_ROOT / "backend"
    # `tests/` is excluded: pytest imports test modules by file path (rootdir-based
    # `prepend` import mode), so it is not a package the frozen build ever imports.
    missing = [
        path.name
        for path in sorted(backend.iterdir())
        if path.is_dir()
        and path.name not in {"__pycache__", "_internal", "tests"}
        and any(path.glob("*.py"))
        and not (path / "__init__.py").is_file()
    ]
    assert not missing, (
        "backend subpackages without __init__.py are namespace packages and may be "
        f"omitted from the frozen build: {missing}"
    )


def test_release_build_rejects_a_missing_or_empty_onedir_runtime():
    """build.rs must validate _internal, not just backend.exe.

    The deployer already checked this, but the release path also goes through
    build.rs. A static guard keeps the release gate from silently regressing.
    """
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    source = (root / "src-tauri" / "build.rs").read_text(encoding="utf-8")
    assert "packaged_internal" in source
    assert "non-empty" in source
    assert "read_dir" in source


def test_build_rs_does_not_stage_a_bundle_resource_copy():
    """build.rs 只该刷新 target/<profile>/backend，不再往 src-tauri/ 里复制。

    那份 `src-tauri/backend/` staging 副本只服务于 bundle resources（NSIS 安装
    包）。安装包通道移除后没人再读它，留着等于每次构建多复制一份 200 MB 量级的
    运行时，还会让"这个目录为什么存在"失去解释。
    """
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    source = (root / "src-tauri" / "build.rs").read_text(encoding="utf-8")
    assert "staging_dir" not in source, "build.rs 又在给 bundle resource 做 staging 了"
    # 开发态仍需要 target/<profile>/backend/backend.exe（外壳按相对路径找 sidecar）
    assert 'join("backend")' in source


def test_build_rs_derives_the_target_dir_from_cargo_not_a_hardcoded_path():
    """sidecar 的落点必须跟随 CARGO_TARGET_DIR。

    README 与 CHANGELOG 都要求把 CARGO_TARGET_DIR 指到仓库外的短路径（在
    `src-tauri/target` 下 ring 的 C 编译会失败）。而 build.rs 曾把目标目录写成
    `manifest_dir/target/<profile>`：指定 CARGO_TARGET_DIR 之后，launcher 产在
    `<CARGO_TARGET_DIR>/<profile>/`，sidecar 却被塞进 `src-tauri/target/<profile>/`。
    两边对不上，启动器找不到 backend.exe，用户看到"后端启动失败"，而这条错误
    完全指不到 build.rs。

    实测（2026-11-05）：修前指定 CARGO_TARGET_DIR=/d/ct2 后
    `/d/ct2/debug/backend/` 不存在；修后存在。所以这里钉的是"必须读 OUT_DIR"。
    """
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    source = (root / "src-tauri" / "build.rs").read_text(encoding="utf-8")
    assert 'std::env::var("OUT_DIR")' in source, "build.rs 又用硬编码的 target 路径了"
    # 硬编码的退路只允许作为 fallback，不能是主路径
    hardcoded = source.index('manifest_path.join("target")')
    out_dir = source.index('std::env::var("OUT_DIR")')
    assert out_dir < hardcoded, "OUT_DIR 必须是主路径，硬编码只能作为兜底"
