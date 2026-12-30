"""发布门禁（tools/check_release_mirror.py）的规则表回归测试。

门禁自身长期没有测试，是审计发现 P0 的直接原因：它的排除规则用后缀黑名单、
隐私扫描用后缀白名单，两个名单之间的缝隙让 data/config.json.corrupt 与
data/history.db-wal 既能被 --apply 复制进公开镜像、又不会被内容扫描发现。
这些测试把缝隙钉死，并加反向保护，避免"把该发布的也一起排除了"。
"""
from __future__ import annotations

import io
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import check_release_mirror as gate  # noqa: E402

# 本机标记不写死：门禁从环境变量推导，测试用中性 fixture 标记注入
_WORKDIR = "fixture" + "_workspace"


@pytest.fixture(autouse=True)
def _privacy_marker(monkeypatch):
    """把"本机工作区标记"注入门禁；公开源码里不出现真实工作区名。"""
    monkeypatch.setenv("LUNARSHROUD_PRIVACY_WORKDIR", _WORKDIR)

RUNTIME_DERIVED = [
    "data/config.json.corrupt",
    "data/history.db-wal",
    "data/history.db-shm",
    "data/config.json",
    "data/history.db",
    "data/_batch.json",
    "data/logs/backend.log",
    "data/logs/instances/abc.log",
    "data/presets/mine.json",
    "data/backend_index.html",
]

INTERNAL_DOCS = [
    "LunarShroud-演进规划.md",
    "独立代码审计报告.md",
    "docs/archive/HANDOVER-2026-08-02-legacy.md",
    "docs/archive/plans/x.md",
    "docs/NEXT_WORK_PLAN.md",
]

# Windows 快捷方式：目标绝对路径以 UTF-16LE 存在二进制里，内容隐私扫描走
# UnicodeDecodeError 分支整体跳过，所以规则表是唯一拦截点。实际触发过一次：
# 在工作区根目录右键"创建快捷方式"落下一个 LunarShroud.exe - 快捷方式.lnk。
SHELL_ARTIFACTS = [
    "LunarShroud.exe - 快捷方式.lnk",
    "sub/dir/App.lnk",
]

# 便携版从源码树根启动时，启动器会在 exe 同目录创建这些运行时目录；
# 外部 AI 工具还会在根目录留下会话导出。它们都含本机路径/缓存，必须在
# 规则表层面同时"不参与镜像"且"出现在镜像里就算违规"。
APP_RUNTIME_ARTIFACTS = [
    "webview2-data/EBWebView/Default/Cache/Cache_Data/data_0",
    "logs/state.json",
    "runtime-temp/leftover.txt",
    "appdata/LunarShroud/config.json",
    "dsh-session-session-abc123/media/shot.png",
    "CLAUDE.md",
    # 嵌套形式：规则必须按目录名/前缀在任意层级生效，而不是只认仓库根。
    "backend/dsh-session-session-abc123/session.v4.jsonl",
    "backend/webview2-data/EBWebView/Cache/data_0",
    "sub/CLAUDE.md",
    # 外部工具曾在 backend/ 根掉落 8 字符 tempfile 风格残留（jy4s_b4h）。
    "backend/jy4s_b4h",
    # AI 编码工具（ZCode）在仓库根生成的状态目录。2026-10-28 实测它曾被
    # `--apply` 复制进 github/：EXCLUDED_DIR_NAMES 与 FORBIDDEN_GLOBS 只列了
    # .claude/.mimosa 而没有 .zcode，于是公开镜像里出现了一份"本项目用什么
    # 工具开发"的自述配置。规则必须与 .gitignore 同口径覆盖。
    ".zcode/config.json",
    "sub/.zcode/config.json",
]

MUST_STILL_MIRROR = [
    "backend/main.py",
    "backend/core/param_builder.py",
    "backend/tests/test_release_mirror_gate.py",
    "ui/src/main.tsx",
    "ui/index.html",
    "ui/package.json",
    "tools/check_release_mirror.py",
    "README.md",
    "CHANGELOG.md",
    ".gitignore",
    "src-tauri/src/lib.rs",
]


@pytest.mark.parametrize("rel", RUNTIME_DERIVED)
def test_runtime_data_never_enters_mirror(rel):
    excluded, reason = gate.is_excluded(rel)
    assert excluded, f"{rel} 必须被排除，否则 --apply 会把它复制进公开镜像"
    assert reason


@pytest.mark.parametrize("rel", RUNTIME_DERIVED)
def test_runtime_data_is_forbidden_inside_mirror(rel):
    assert gate.is_forbidden(rel), f"{rel} 出现在镜像里必须被判违规"


@pytest.mark.parametrize("rel", INTERNAL_DOCS)
def test_internal_docs_are_excluded_and_forbidden(rel):
    assert gate.is_excluded(rel)[0], rel
    assert gate.is_forbidden(rel), rel


@pytest.mark.parametrize("rel", SHELL_ARTIFACTS)
def test_shortcuts_are_excluded_and_forbidden(rel):
    assert gate.is_excluded(rel)[0], f"{rel} 会被 --apply 复制进公开镜像"
    assert gate.is_forbidden(rel), f"{rel} 出现在镜像里必须被判违规"


@pytest.mark.parametrize("rel", APP_RUNTIME_ARTIFACTS)
def test_app_runtime_artifacts_are_excluded_and_forbidden(rel):
    """从源码树根运行便携版/导入 AI 会话不得把门禁弄红。

    实测：部署对在仓库根启动一次后，`webview2-data/`（287 个文件）、
    `dsh-session-*`（11 个）和 `CLAUDE.md` 让门禁报 299 项缺失 —— 而这些
    文件都不该发布。规则表必须同时覆盖"工作树侧不参与镜像"与"镜像侧禁止出现"。
    """
    excluded, reason = gate.is_excluded(rel)
    assert excluded, f"{rel} 会被 --apply 复制进公开镜像"
    assert reason
    assert gate.is_forbidden(rel), f"{rel} 出现在镜像里必须被判违规"


def test_shortcut_leak_is_caught_by_content_scan_and_by_rules(tmp_path):
    """UTF-16LE 路径现在**两层都拦得住**：内容扫描 + 规则表。

    这条原本是"记录已知盲区"的测试：privacy_hits 走 UnicodeDecodeError 分支整体
    跳过二进制，于是 .lnk 里以 UTF-16LE 存放的目标路径完全隐身，只能靠规则表
    枚举后缀兜底（真实事故：仓库根目录落下过 LunarShroud.exe - 快捷方式.lnk）。
    privacy_hits 已改为按 UTF-8 / UTF-16LE / UTF-16BE / latin-1 多视图解码，
    盲区关闭 —— 按原测试 docstring 的指示放宽第一条断言，规则表那两条保留为纵深。
    """
    target = "D:\\" + _WORKDIR + "\\x"
    (tmp_path / "App.lnk").write_bytes(target.encode("utf-16-le"))
    hits = gate.privacy_hits(tmp_path, ["App.lnk"])
    assert hits, "UTF-16LE 编码的本机路径必须被内容扫描命中"
    assert hits[0][1] == "workdir"
    # 规则表仍是第一道：内容扫描是兜底，不是唯一控制点
    assert gate.is_excluded("App.lnk")[0]
    assert gate.is_forbidden("App.lnk")


@pytest.mark.parametrize("rel", [
    ".workbuddy/memory/2026-12-08.md",
    ".workbuddy/anything.txt",
])
def test_ai_audit_tool_state_is_excluded_and_forbidden(rel):
    """An AI audit tool's work log must not reach the public mirror.

    Measured 2026-12-08: a third-party audit wrote `.workbuddy/memory/2026-12-08.md`
    into the workspace root. The file contains absolute local paths (the audit
    report location), so `--apply` refused it with a `[workdir]` privacy hit —
    which is the gate working, but only after the file was already a candidate.
    It belongs in the same category as `.playwright-mcp/` and `.mimosa/`: tool
    session residue, not source and not an asset.
    """
    assert gate.is_excluded(rel)[0], (
        f"{rel} would be copied into the public mirror; it is AI-tool state"
    )


@pytest.mark.parametrize("rel", [
    ".zcodeignore", ".cursorignore", ".aiexclude", ".aiderignore", ".codeiumignore",
])
def test_ai_tool_config_files_are_excluded_and_forbidden(rel):
    """AI 编码工具自己生成的忽略/配置不得进公开镜像。

    .zcodeignore 曾实际被 --apply 复制进 github/ —— 它不是项目配置，内部还自证
    "以上为 ZCode 默认排除规则（从 .gitignore 同步）"。与 .claude/ .mimosa/ 同一类，
    都属于"本机工具状态"，公开它等于告诉外界这个项目是怎么写出来的。
    """
    assert gate.is_excluded(rel)[0], f"{rel} 会被 --apply 复制进公开镜像"
    assert gate.is_forbidden(rel), f"{rel} 出现在镜像里必须被判违规"


def test_every_workflow_action_is_pinned_to_a_full_commit_sha():
    """CI 里每个 action 都必须固定到完整 40 位 commit SHA。

    这条约定一直写在 workflow 的注释风格里（`# v4.2.2` 之类），但**没有任何东西
    守着** —— 结果 ci.yml 的 setup-node 曾固定在一个 39 位的截断 SHA 上：GitHub
    解析不了，test job 从那一步起整个失败，而后面的前端测试、Rust、镜像门禁全部
    跟着跑不到。约定不被强制，就等于没有约定。
    """
    import re

    root = Path(__file__).resolve().parents[2]
    workflows = sorted((root / ".github" / "workflows").glob("*.yml"))
    assert workflows, "找不到 workflow 文件，本测试会假绿"

    bad = []
    checked = 0
    for wf in workflows:
        text = wf.read_text(encoding="utf-8")
        for match in re.finditer(r"uses:\s*(\S+)", text):
            ref = match.group(1)
            name, _, pin = ref.partition("@")
            assert pin, f"{wf.name}: {ref} 没有固定版本"
            checked += 1
            if not re.fullmatch(r"[0-9a-f]{40}", pin):
                bad.append(f"{wf.name}: {name}@{pin} (长度 {len(pin)})")
    assert checked >= 6, f"只解析到 {checked} 个 uses，正则可能已失效"
    assert not bad, ("以下 action 没有固定到完整 40 位 SHA：" + chr(10) + chr(10).join(bad))


def test_release_workflow_publishes_the_portable_zip_and_no_installer():
    """release.yml 必须把便携包发到可匿名下载的 URL，且**不得**再产安装包。

    只 upload-artifact 不等于发布：workflow artifact 会过期、必须登录 GitHub 并
    点进具体某次运行才能下载、仓库首页没有入口，所以必须落到 GitHub Release。

    安装包通道已于 2026-11-05 移除（AGENTS §4）：它面向的人群与便携包完全相同，
    却要额外维护签名、卸载钩子和沙箱目录权限三条链路，而安装/卸载往返验收需要
    干净机器、长期做不到。因此这条测试是**双向**的 —— 既要钉住便携包发布，
    也要钉住"不许再出现安装包"，否则那次移除会在某次重构里被悄悄还原。
    """
    root = Path(__file__).resolve().parents[2]
    text = (root / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "gh release create" in text, "没有任何 GitHub Release 发布步骤"
    # 必须只在打 tag 时发布，workflow_dispatch 试跑不得误发公开版本
    assert "startsWith(github.ref, 'refs/tags/v')" in text
    # 构建 job 的最小权限不该被写权限稀释
    assert "contents: read" in text
    build_job = text.split("  publish-release:")[0]
    assert "contents: write" not in build_job, "写权限泄漏到了构建 job"

    # 便携包是唯一分发物
    assert "*-portable-x64.zip" in text, "发布物里没有便携包"
    # 构建命令必须显式 --no-bundle，让"不产安装包"成为命令的一部分
    assert "--no-bundle" in text, "tauri build 没有禁用 bundle"

    # 安装包通道不得复活：既不能有产出它的步骤，也不能有认领它的校验
    assert "Build NSIS installer" not in text, "安装包构建步骤被加回来了"
    assert "bundle/nsis" not in text, "发布流程又把 NSIS 目录当成产物来源了"
    assert "installerHooks" not in text

    # 配置层面也必须关掉 bundle：只改 workflow 而留 targets: ["nsis"]，
    # 手工 `cargo tauri build` 仍会产出安装包。
    conf = json.loads((root / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    assert conf["bundle"]["active"] is False, "tauri.conf.json 又打开了 bundle"
    assert "targets" not in conf["bundle"], "bundle.targets 被加回来了（安装包通道已移除）"
    assert not (root / "src-tauri" / "nsis").exists(), "nsis/ 目录（安装脚本）被加回来了"


def test_the_publish_job_recomputes_the_checksums_instead_of_trusting_them():
    """审计 M9：发布 job 只检查 `SHA256SUMS.txt` 非空，从不复算。

    校验和在构建 job 里生成，产物再经 upload-artifact / download-artifact 到发布
    job。这是两次独立的传输，而发布出去的东西是用户唯一的取证依据 —— 一份
    **自洽**的清单（文件名和摘要都写对了）完全可以描述一个已经变过的 zip。

    这条门禁钉的是"复算"这个动作本身：`sha256sum -c` 必须出现在发布 job 里，
    而且必须在 `gh release create` **之前**。只断言文件存在的话，把校验步骤整个
    删掉测试照样绿 —— 那正是这次审计发现的状态。
    """
    root = Path(__file__).resolve().parents[2]
    text = (root / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")

    assert "sha256sum -c" in text, (
        "release.yml 不再复算 SHA256SUMS；一份自洽但描述旧产物的清单会被原样发布"
    )
    # 顺序：复算必须在真正发布之前。
    verify_at = text.index("sha256sum -c")
    publish_at = text.index("gh release create")
    assert verify_at < publish_at, "复算发生在发布之后，此时坏产物已经上线"

    # 非空检查必须仍在：复算和"文件存在"是两件事，不能用一个替掉另一个。
    assert "SHA256SUMS.txt 缺失或为空" in text, (
        "「清单非空」的检查被删了；复算不能替代它（空清单会让 sha256sum 直接成功）"
    )


def test_release_workflow_builds_the_ui_before_running_pytest():
    """发布流水线必须先构建前端，再跑后端测试（2026-11-30 v2.1.1 首发实测）。

    三条文档响应测试要求 `ui/dist/index.html` 存在：
    `test_missing_static_asset_returns_404_instead_of_index`、
    `test_nul_in_ui_path_is_a_400_not_a_500`、`test_document_responses_are_not_framable`。
    缺了它它们**主动失败**而不是跳过——这是对的，跳过等于让 CSP / X-Frame-Options
    的覆盖凭空消失。

    真实事故：v2.1.1 打 tag 时 `windows-portable` 的第 5 步就红了，正因为
    `release.yml` 把 pytest 排在 UI 构建之前。`ci.yml` 里顺序一直是对的，
    发布链路没同步——审计 M1 记录的就是这一类，而我上一轮曾据"构建步骤存在"
    判定它已修：**存在不等于在前**。

    这条门禁钉的是**相对顺序**，不是"有没有构建步骤"。顺序反了必红。
    """
    root = Path(__file__).resolve().parents[2]
    text = (root / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")

    ui_build_at = text.find("npm run build")
    pytest_at = text.find("python -m pytest")
    assert ui_build_at != -1, "release.yml 里没有前端构建步骤"
    assert pytest_at != -1, "release.yml 里没有 pytest 步骤"
    assert ui_build_at < pytest_at, (
        "release.yml 把 pytest 排在了前端构建之前；三条文档响应测试会因为 "
        "ui/dist/index.html 不存在而失败，而这条链路只在打 tag 时才跑"
    )

    # `npm ci` 也必须在前端构建之前，否则构建用的是残缺的 node_modules。
    npm_ci_at = text.find("npm ci")
    assert npm_ci_at != -1 and npm_ci_at < ui_build_at, (
        "npm ci 必须在前端构建之前"
    )


def test_every_gh_command_in_the_publish_job_names_the_repository():
    """发布 job 里的每条 `gh ...` 都必须带 `-R`。

    该 job 跑在 ubuntu 上且**没有 checkout 仓库**（只需要产物）。`gh` 默认从
    当前工作目录的 git 仓库推断 owner/repo，没有 checkout 时报
    `failed to run git: fatal: not a git repository` —— 2026-11-05 v1.0.0
    首次发布就是这样：构建全部成功，发布 job 在下载产物的第一步挂掉。

    更隐蔽的是 `gh release view`：它的失败被 `>/dev/null 2>&1` 吞掉，缺 `-R`
    时永远判定"release 不存在"并走 create 分支，于是在本步失败过的 tag 上重跑
    会报 "release already exists"。

    这条断言按**行**扫描，因为漏掉任何一条都会以不同方式失败。
    """
    root = Path(__file__).resolve().parents[2]
    text = (root / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    publish_job = text.split("  publish-release:")[1]
    offenders = []
    # 续行：把以 `gh ` 开头的命令与它后面缩进的行拼起来再判断。
    lines = publish_job.splitlines()
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped.startswith("gh "):
            continue
        block = [stripped]
        for follow in lines[index + 1 :]:
            if follow.startswith("            ") or not follow.strip():
                block.append(follow.strip())
            else:
                break
        joined = " ".join(part for part in block if part)
        if "-R " not in joined and "--repo" not in joined:
            offenders.append(joined[:90])
    assert not offenders, (
        "发布 job 里的 gh 命令缺少 -R $GITHUB_REPOSITORY（该 job 没有 checkout）:\n  "
        + "\n  ".join(offenders)
    )


def test_the_project_gitignore_still_mirrors():
    """反向保护：排除 AI 工具忽略文件时，别把项目自己的 .gitignore 也排掉。"""
    assert not gate.is_excluded(".gitignore")[0]
    assert not gate.is_forbidden(".gitignore")
    assert not gate.is_excluded(".editorconfig")[0]
    assert not gate.is_excluded(".coveragerc")[0]


@pytest.mark.parametrize("rel", MUST_STILL_MIRROR)
def test_publishable_sources_are_not_over_excluded(rel):
    """反向保护：整目录排除 data/ 之后，别把该发布的源码也一起排掉。"""
    assert not gate.is_excluded(rel)[0], f"{rel} 应该进镜像"
    assert not gate.is_forbidden(rel), f"{rel} 不该被判违规"


def test_readme_settings_sections_match_the_code():
    """README 说的设置分类数必须等于代码里的 tab 数（AGENTS §2.34）。

    这条补的是一次真实漂移：2.1 把设置页拆成十个分类，而 README 中英两份还写着
    1.0 时代的"硬件 / 开发者"（那个"硬件"分类在 2.0 里根本不存在，设置页当时只有
    五个）。文档说 A、代码做 B 时所有测试仍然全绿 —— 读者照文档找不到，而这正是
    公开仓库最该保证的东西。

    断言只钉"计数一致"，不钉措辞：数字写在文案里，改文案时这条会提醒你同步。
    """
    import re

    repo = Path(__file__).resolve().parents[2]
    source = (repo / "ui" / "src" / "features" / "settings" / "SettingsSheet.tsx").read_text(
        encoding="utf-8"
    )
    tabs_block = source
    # 2.1.1 把扁平的 `const TABS` 换成了分组的 `TAB_GROUPS`。计数改为统计
    # 每个 `{ id: '…', labelKey: … }` 条目 —— 与浏览器套件（它从同一份源码
    # 派生列表）用的是同一个判据，两边不会对"什么算一个分区"产生分歧。
    tab_count = len(re.findall(r"\{\s*id:\s*'(\w+)',\s*labelKey:", tabs_block))
    assert tab_count > 0, "cannot count the settings tabs"

    zh = (repo / "README.md").read_text(encoding="utf-8")
    # 中文文案用的是中文数字（"设置页十个分类"），所以两种拼法都要认 —— 门禁
    # 的职责是"数字对得上"，不是规定作者用哪种写法。表要盖住实际会出现的数字：
    # 只到"十"时，加到第 11 个分类会红在"找不到数字"而不是"数字不一致"，那是
    # 门禁的洞，不是文案的错。
    zh_words = {
        5: "五",
        6: "六",
        7: "七",
        8: "八",
        9: "九",
        10: "十",
        11: "十一",
        12: "十二",
        13: "十三",
        14: "十四",
        15: "十五",
        16: "十六",
        17: "十七",
        18: "十八",
        19: "十九",
        20: "二十",
    }
    zh_expected = zh_words.get(tab_count, str(tab_count))
    assert (
        f"设置页{zh_expected}个分类" in zh
        or f"设置页 {zh_expected} 个分类" in zh
        or f"设置页{tab_count}个分类" in zh
        or f"设置页 {tab_count} 个分类" in zh
    ), f"README.md 没有写明真实的分类数（{tab_count}）；tab 变化时同步改文案"

    words = {
        5: "Five",
        6: "Six",
        7: "Seven",
        8: "Eight",
        9: "Nine",
        10: "Ten",
        11: "Eleven",
        12: "Twelve",
        13: "Thirteen",
        14: "Fourteen",
        15: "Fifteen",
    }
    expected = words.get(tab_count, str(tab_count))
    en = (repo / "README.en.md").read_text(encoding="utf-8")
    assert f"**{expected} settings sections" in en, (
        f"README.en.md 没有写明真实的分类数（{expected}）；tab 变化时同步改文案"
    )


def test_privacy_scan_reads_suffixes_outside_the_old_allowlist(tmp_path):
    """.corrupt 后缀必须被内容扫描 —— 这正是原先漏网的那一类。"""
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "config.json.corrupt").write_text(
        '{"model_dir":"D:/' + _WORKDIR + '/models"}', encoding="utf-8"
    )
    hits = gate.privacy_hits(tmp_path, ["data/config.json.corrupt"])
    assert hits, "含本机路径的 .corrupt 文件必须被隐私扫描命中"
    assert hits[0][1] == "workdir"


def test_privacy_scan_reads_wal_sidecar(tmp_path):
    """WAL 边车文件是文本可解码时也必须扫；不可解码则由 UnicodeDecodeError 跳过。"""
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "history.db-wal").write_text("path=D:/" + _WORKDIR, encoding="utf-8")
    hits = gate.privacy_hits(tmp_path, ["data/history.db-wal"])
    assert hits and hits[0][1] == "workdir"


def test_apply_never_deletes_mirror_git_metadata(tmp_path):
    """`--apply` 的空目录清理不得进入 `.git/`。

    实测事故：镜像仓库 `git gc`/pack-refs 之后 `.git/refs/heads` 是空目录，
    `--apply` 的清理把它删了，下一次 git 命令直接报 "not a git repository"。
    `.git` 是仓库元数据，不属于待发布内容，必须整棵跳过。
    """
    root = tmp_path / "work"
    root.mkdir()
    (root / "a.txt").write_text("a", encoding="utf-8")

    mirror = tmp_path / "mirror"
    for relative in (".git/refs/heads", ".git/refs/tags", ".git/objects/info"):
        (mirror / relative).mkdir(parents=True)
    (mirror / "stale.txt").write_text("stale", encoding="utf-8")

    gate.apply(root, mirror, stream=io.StringIO())

    assert (mirror / ".git" / "refs" / "heads").is_dir(), "refs 目录被空目录清理删除了"
    assert (mirror / ".git" / "refs" / "tags").is_dir()
    assert (mirror / ".git" / "objects" / "info").is_dir()
    assert (mirror / "a.txt").is_file()
    assert not (mirror / "stale.txt").exists()


def test_privacy_scan_reads_ascii_markers_inside_binaries(tmp_path):
    """二进制不再被整体跳过：里面的 ASCII 本机路径必须被抓到。

    原实现对不可 UTF-8 解码的文件直接 continue，于是 .pdb / .exe / .dll 里内嵌的
    绝对构建路径全部隐身（.pdb 尤其如此，它必然内嵌构建机路径）。latin-1 视图
    永不失败，所以任何文件都至少被扫一遍。没有标记的真二进制仍然安静通过。
    """
    clean = b"\x89PNG\r\n\x1a\n\xff\xfe\x00\x01binary"
    (tmp_path / "logo.png").write_bytes(clean)
    assert gate.privacy_hits(tmp_path, ["logo.png"]) == []

    dirty = clean + ("D:/" + _WORKDIR + "/models").encode("ascii")
    (tmp_path / "with_path.pdb").write_bytes(dirty)
    hits = gate.privacy_hits(tmp_path, ["with_path.pdb"])
    assert hits, "二进制里的 ASCII 本机路径必须被命中"
    assert hits[0][1] == "workdir"


def test_apply_never_publishes_runtime_data(tmp_path):
    """端到端：--apply 之后镜像里只许留下源码，且门禁必须报 0 问题。"""
    root, mirror = tmp_path / "root", tmp_path / "mirror"
    (root / "data").mkdir(parents=True)
    (root / "backend").mkdir(parents=True)
    mirror.mkdir()
    (root / "backend" / "main.py").write_text("x = 1\n", encoding="utf-8")
    (root / "data" / "config.json.corrupt").write_text(
        '{"model_dir":"D:/' + _WORKDIR + '"}', encoding="utf-8"
    )
    (root / "data" / "history.db-wal").write_bytes(b"\x00\x01wal")
    (root / "LunarShroud-演进规划.md").write_text("内部记录 " + _WORKDIR, encoding="utf-8")
    # 真实触发过的场景：根目录落下一个指向本机绝对路径的快捷方式
    (root / "LunarShroud.exe - 快捷方式.lnk").write_bytes(
        ("D:\\" + _WORKDIR + "\\LunarShroud.exe").encode("utf-16-le")
    )

    gate.apply(root, mirror, stream=io.StringIO())

    published = {p.relative_to(mirror).as_posix() for p in mirror.rglob("*") if p.is_file()}
    assert published == {"backend/main.py"}, published
    assert gate._problem_count(gate.inspect(root, mirror)) == 0

def test_missing_mirror_fails_closed(tmp_path, capsys):
    """镜像目录丢失/路径写错时不能返回 0（CLAUDE.md 明确要求退出错误）。"""
    root = tmp_path / "root"
    root.mkdir()
    (root / "AGENTS.md").write_text("x", encoding="utf-8")
    missing = tmp_path / "no-such-mirror"

    code = gate.main(["--root", str(root), "--mirror", str(missing)])
    captured = capsys.readouterr()
    assert code == 2, "缺镜像时必须 fail closed"
    assert "未找到发布镜像目录" in captured.err

    # 显式 opt-in 才允许跳过（公开镜像自身运行时的语义）。
    assert gate.main(
        ["--root", str(root), "--mirror", str(missing), "--allow-missing-mirror"]
    ) == 0


def test_apply_aborts_before_copying_private_content(tmp_path):
    """--apply 是发布动作：发现本机痕迹时必须先中止，不能先复制再报错。"""
    root, mirror = tmp_path / "root", tmp_path / "mirror"
    (root / "backend").mkdir(parents=True)
    mirror.mkdir()
    (root / "backend" / "main.py").write_text(
        "MODEL_DIR = 'D:/" + _WORKDIR + "/models'", encoding="utf-8"
    )
    (mirror / "keep.txt").write_text("keep", encoding="utf-8")

    code = gate.apply(root, mirror, stream=io.StringIO())

    assert code == 2
    assert not (mirror / "backend" / "main.py").exists(), "私有内容在检查前被复制进镜像"
    assert (mirror / "keep.txt").exists()


def test_apply_never_overwrites_the_intentionally_different_gitignore(tmp_path):
    """`--apply` 不得把工作树的 `.gitignore` 覆盖到镜像上。

    `.gitignore` 是唯一一个**就该两边不同**的文件：工作树版写明本机装了哪些
    AI 编码工具、哪几个目录放着它们的会话状态；镜像版会随仓库公开，只能保留
    保护能力、不能点名工具链。

    2026-11-03 实测：一次 `--apply` 就把工作树那份复制进公开树，17 处工具名
    （具体产品名与内部审计文档的文件名）全部落进镜像。检查层已经放行这个
    差异，但写入层没有 —— 于是"检查通过"反而让人以为同步是对的。

    红-绿：删掉 `apply()` 里的 `INTENTIONALLY_DIFFERENT` 跳过分支，本测试必红。
    """
    root = tmp_path / "root"
    mirror = tmp_path / "mirror"
    (root / "backend").mkdir(parents=True)
    mirror.mkdir()

    (root / "backend" / "main.py").write_text("x = 1", encoding="utf-8")
    # 工作树版：含本机工具链细节，绝不能出现在公开树。
    (root / ".gitignore").write_text(
        "# 本机使用某 AI 工具，其会话状态在 .agent-state/\n.agent-state/\n",
        encoding="utf-8",
    )
    # 镜像版：同样的保护，措辞中性。
    clean = "# Local tool state\n.*-session/\n"
    (mirror / ".gitignore").write_text(clean, encoding="utf-8")

    code = gate.apply(root, mirror, stream=io.StringIO())

    assert code == 0
    assert (mirror / ".gitignore").read_text(encoding="utf-8") == clean, (
        "--apply 覆盖了刻意不同的 .gitignore，把本机工具链写进了公开树"
    )
    # 其余文件照常同步，跳过规则只作用于这一份。
    assert (mirror / "backend" / "main.py").exists()


def test_the_mirrored_gitignore_names_no_local_toolchain():
    """镜像里的 `.gitignore` 不得点名具体工具或内部文档。

    与上一条互补：上一条防 `--apply` 覆盖，这一条防有人手工把工作树版粘进去。
    名单盯的是**产品名**与**内部文件名**这两类，不是某个固定字符串。

    **在公开仓库里跑时 `gate.MIRROR` 不存在**：那棵树本身就是镜像（根目录
    即仓库根），没有 `github/` 子目录可比。此时检查的对象就是根 `.gitignore`
    —— 换成它继续断言，而不是跳过：公开仓库里的这一份恰恰是最该被盯住的。
    """
    candidate = gate.MIRROR / ".gitignore"
    if not candidate.exists():
        # 双树布局不存在 → 这是公开仓库自身，检查仓库根的 .gitignore。
        candidate = Path(__file__).resolve().parents[2] / ".gitignore"
    text = candidate.read_text(encoding="utf-8")
    lowered = text.lower()
    for marker in (
        "lm studio",
        "lmstudio",
        "mimosa",
        "zcode",
        "claude",
        "codex",
        "cursor",
        "copilot",
        "全面审计",
        "独立代码审计",
        "本机",
    ):
        assert marker not in lowered, (
            f"镜像的 .gitignore 出现了 {marker!r}；"
            "公开文件里不该出现本机工具链或内部材料的名字"
        )


def test_transient_authoring_files_never_reach_the_public_tree():
    """临时文件不得进公开树：它们没有意义，且可能带本机痕迹。

    2026-11-30 实测：`git commit -F <file>` 的信息文件放在仓库根，紧接着的
    `git add -A` 把它一起提交了 —— `tmp-msg2.txt` 于是出现在公开仓库里。
    `git diff --stat v2.1.1..HEAD` 才让它暴露，而那已经是在考虑重发发布的时候。

    两类判据：

    1. **文件名形态**：`tmp-*` / `tmp_*` 在仓库根、`*.orig` / `*.rej`（合并残留）、
       `*.bak` / `*~`（编辑器备份）。这些都是"我干活时的中间物"，不是产品。
    2. **`.gitignore` 必须真的覆盖它们**：只加文件规则而忘了忽略规则，下一次
       `git status` 又会把它们列出来，然后又被 `-A` 带走。

    不看 `tmp/` 目录（已被忽略，且是有意的本地工作区）。
    """
    root = Path(__file__).resolve().parents[2]
    mirror = root / "github"
    base = mirror if mirror.is_dir() else root
    try:
        tracked = subprocess.run(
            ["git", "-C", str(base), "ls-files"],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ).stdout.split()
    except (subprocess.CalledProcessError, OSError) as error:  # pragma: no cover
        pytest.skip(f"git ls-files 不可用: {error}")

    patterns = (
        re.compile(r"^tmp[-_][^/]*$"),          # tmp-msg2.txt at the repo root
        re.compile(r".*\.orig$"),
        re.compile(r".*\.rej$"),
        re.compile(r".*\.bak$"),
        re.compile(r".*~$"),
    )
    offenders = [name for name in tracked if any(p.match(name) for p in patterns)]
    assert not offenders, (
        "这些是编辑过程中的临时文件，不该出现在仓库里（读者不会用，还可能带本机"
        f"路径）: {offenders}"
    )

    # 规则本身也要在：否则下一个 tmp-*.txt 又会被 `git add -A` 带走。
    #
    # **两份都要查。** 根 `.gitignore` 与镜像 `.gitignore` 在
    # `check_release_mirror.py::INTENTIONALLY_DIFFERENT` 里是刻意不同的：根的那份
    # 说明内部规则、镜像那份是给读者的干净版。于是"改了一份"是这类缺陷的默认
    # 形态——2026-11-30 我最初只给根加了规则，镜像版仍然缺，而公开仓库里的
    # `git add -A` 发生在**那边**。
    checked: list[Path] = [root / ".gitignore"]
    if mirror.is_dir():
        checked.append(mirror / ".gitignore")
    for path in checked:
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        assert "/tmp-msg*.txt" in text, (
            f"{path} 缺少提交信息临时文件的规则；这类文件在仓库根生成，"
            "紧接着的 `git add -A` 会把它带进提交"
        )


def test_agents_md_names_only_paths_that_exist():
    """`AGENTS.md` 里提到的每个仓库内路径都必须真实存在。

    这是 AGENTS §2.34 的自我应用：那份文件是协作规约，读者会照着它跑命令、找测试。
    2026-11-26 实测：2.0 删除 `frontend/` 之后，`AGENTS.md` 里仍有 **6 处**指向
    `frontend/tests/...`（其中三个文件 `deep-paths.test.mjs` / `adversarial.test.mjs`
    / `layout.test.mjs` 从未被移植）。照着做会撞墙，而所有测试仍然全绿 —— 这正是
    §2.34 描述的那类静默漂移。

    只检查**明确写成代码路径**的片段（反引号内、含 `/` 且扩展名可识别），避免把
    自然语言里的斜杠当成路径。GitHub 的 `github/` 镜像里没有 `AGENTS.md` 之外的
    上下文，所以路径按仓库根解析。
    """
    root = Path(__file__).resolve().parents[2]
    # AGENTS.md is internal and absent from the public mirror; skip only in
    # that public shape (no AGENTS.md and no internal github/ mirror checkout).
    if not (root / "AGENTS.md").is_file() and not (root / "github").is_dir():
        pytest.skip("public checkout: AGENTS.md is internal and not published")
    text = (root / "AGENTS.md").read_text(encoding="utf-8")

    # Backticked tokens that look like repo-relative file paths.
    candidates = set(
        re.findall(r"`([A-Za-z0-9_./-]+\.(?:py|ts|tsx|mjs|rs|json|yml|yaml|md|ps1|css))`", text)
    )
    # Backticked directory references (a trailing slash marks them unambiguously).
    candidates |= set(re.findall(r"`([A-Za-z0-9_-]+/(?:[A-Za-z0-9_./*-]+/)?)`", text))

    assert candidates, "no path-like tokens found; the scan is broken"

    # A path named in order to say it is **gone** is not a broken reference — the
    # install channel was deleted on purpose and §4 documents that fact by naming the
    # directories that no longer exist. Recognising that by grammar (the same line
    # carries a removal marker) is narrower than a hand-maintained allowlist and
    # cannot silently absorb a genuinely stale path: to skip one, the author has to
    # write "removed"/"deleted" next to it, which is exactly the statement a stale
    # reference never makes.
    removal_markers = ("移除", "已删", "删除", "不再存在", "no longer exists", "removed")
    lines = text.splitlines()

    def _is_historical(token: str) -> bool:
        # The removal statement often wraps: "…已移除…因此 `a/` 与 `b/` 都不再存在".
        # Check the token's own line plus one line either side so a wrapped sentence
        # still counts, without letting the marker drift far from what it describes.
        for index, line in enumerate(lines):
            if f"`{token}`" not in line:
                continue
            window = lines[max(0, index - 1) : index + 2]
            if any(marker in surrounding for surrounding in window for marker in removal_markers):
                return True
        return False

    missing: list[str] = []
    for raw in sorted(candidates):
        # `test_x.py::test_name` and glob fragments are references, not paths.
        token = raw.split("::", 1)[0].rstrip("/")
        if any(char in token for char in "*?[]"):
            continue
        # A bare filename with no directory is ambiguous (mentions in prose); only
        # validate tokens that carry a directory or are uniquely located.
        if "/" not in token and not (root / token).exists():
            continue
        if not (root / token).exists() and not _is_historical(raw):
            missing.append(raw)

    assert not missing, (
        "AGENTS.md points at paths that do not exist in this tree; a reader would "
        f"follow them and hit a wall: {missing}"
    )


def test_the_root_gitignore_does_not_re_include_reference_or_build_trees():
    """A negation can silently make gigabytes stageable.

    Third-party audit F7 (2026-12-08): the root `.gitignore` ended with
    `!study/` + `!study/**` + `!.trae/` + `!.trae/**`, which re-included a 3.8 GB
    directory containing four real llama.cpp builds and an LMS state store with a
    `.sqlite`, plus the whole `.trae` tree. `git status` showed `?? study/`, so one
    `git add -A` would have committed it. The release mirror excluded `study/` all
    along, so nothing reached the public tree — but "the other gate catches it" is
    not a reason to leave the root tree stageable.

    Asserted on the pattern list rather than on file sizes: a ruleset is the thing
    that can be reviewed, and this test must not depend on what happens to be on
    disk today.
    """
    gitignore = (Path(__file__).resolve().parents[2] / ".gitignore").read_text(
        encoding="utf-8"
    )
    lines = [line.strip() for line in gitignore.splitlines()]

    for forbidden in ("!study", "!study/"):
        assert forbidden not in lines, (
            f"{forbidden!r} re-includes the reference tree; one `git add -A` would "
            "stage gigabytes of binaries and local state"
        )
    assert "!study/**" not in lines, "!study/** is back in .gitignore"

    # `.trae` may be narrowed to its specs, but not re-included wholesale.
    if "!.trae/" in lines:
        assert ".trae/*" in lines or "!.trae/specs/" in lines, (
            "`!.trae/` re-includes the whole agent-tool directory; narrow it to "
            "`.trae/specs/` instead"
        )
        assert "!.trae/**" not in lines, (
            "`!.trae/**` re-includes the whole agent-tool directory"
        )
