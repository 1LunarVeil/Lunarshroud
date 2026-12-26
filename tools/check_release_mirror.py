#!/usr/bin/env python3
"""发布镜像门禁：比对工作树与 ``github/`` 公开镜像。

为什么需要它
------------
``github/`` 是一份**手工维护**的公开源码镜像。手工 ``cp`` 的下场已经发生过
一次：镜像停在一次重构之前的状态，``backend/core`` 少了 5 个模块、整套 i18n
与测试夹具都没进去，而外界拿到的就是那份旧代码（2026-09 实测发生过）。

本脚本把"镜像该长什么样"变成**可复跑的一条命令**：工作树里所有
"该发布"的文件，镜像里必须逐一存在且内容逐字节一致；镜像里不允许出现
任何"不该发布"的路径。任一条不满足 → 非 0 退出码。

检查项
------
    [1] 镜像缺失    工作树有、镜像里没有（含"新增文件没进镜像"）
    [2] 内容漂移    两边都有，但 SHA-256 不同
    [3] 镜像多余    镜像里有、工作树没有（陈旧文件，应删除）
    [4] 禁用路径    镜像里出现本该忽略的路径（config.json / *.bak* / *.exe / …）
    [5] 隐私面      镜像与工作树待发布侧含本机绝对路径或本机用户名；按
                    UTF-8 / UTF-16LE / UTF-16BE / latin-1 及 gzip、zlib 容器
                    逐一解码后匹配，读不到或超限的文件按未覆盖报出

用法（纯标准库，无第三方依赖）::

    py -X utf8 tools/check_release_mirror.py              # 检查，有问题则退出码 1
    py -X utf8 tools/check_release_mirror.py --json       # 机器可读
    py -X utf8 tools/check_release_mirror.py --apply      # 按同一套规则刷新镜像

``--apply`` 刻意与检查共用同一份规则：如果刷新和检查各写一套，迟早会
互相打架（"脚本说 clean、diff 说有差异"）。
"""
from __future__ import annotations

import argparse
import fnmatch
import gzip
import hashlib
import json
import os
import re
import shutil
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIRROR = ROOT / "github"

# --------------------------------------------------------------------------
# 规则 1：工作树里"不参与镜像"的路径
# --------------------------------------------------------------------------

# 任意层级都不进镜像的目录名
EXCLUDED_DIR_NAMES = frozenset({
    ".git", ".claude", ".mimosa", ".zcode", ".idea", ".vscode", ".eggs",
    "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache",
    "node_modules", ".venv", "venv", "env",
    "htmlcov", "shots", "wheelhouse",
    # 应用运行时目录：便携版从任意工作目录启动都可能在 exe 旁创建它们；
    # 规则按目录名在任意层级排除，而不是只认仓库根。
    "webview2-data", "runtime-temp", "appdata", "logs",
})

# 只在这些位置排除的目录（构建产物 / 运行时数据 / 镜像自身）
EXCLUDED_DIR_PREFIXES = (
    "github/",
    "tmp/",                 # 本地调试脚本与截图
    # PyInstaller 在**仓库根**写出 dist/ 与 build/（backend/backend.spec 的 COLLECT
    # 输出）。这里以前只排除了 backend/ 下的同名目录，于是本地跑一次
    # `python -m PyInstaller backend/backend.spec` 就让门禁把 661 个构建产物当成
    # "应当发布却缺失"，并从 PyInstaller 的 warn/xref 里扫出本机路径与用户名。
    # AGENTS §2.34 第 4 类：排除规则要按"构建会写出哪些目录"来定。
    "dist/",
    "build/",
    "backend/build/",
    "backend/dist/",
    "backend/data/",
    # PyInstaller onedir 的运行时目录：DLL/PYD/PYC 等构建产物，部署时与
    # backend.exe 放在一起，但绝不进源码镜像。
    "backend/_internal/",
    "src-tauri/target/",
    "src-tauri/gen/",
    # 2.0 前端工程（ui/）。构建产物与本地缓存不进镜像；**源码要进**——公开仓库
    # 的价值就是 clone 下来能构建。node_modules/ 已由 EXCLUDED_DIR_NAMES 按
    # 目录名在任意层级排除，这里补上其余只在构建/测试中出现的目录。
    "ui/dist/",
    "ui/coverage/",
    "ui/.vite/",
    "ui/playwright-report/",
    "ui/test-results/",
    "ui/shots/",
    # 便携版打包产物（exe + _internal 的副本与 zip）：与 backend/dist 同类，
    # 属于构建产物而非源码，整目录不参与镜像。
    "release/",
    # build.rs 的 staging 目录：backend.exe + _internal，安装包资源来源。
    "src-tauri/backend/",
    # data/ 整目录排除，不逐个列名：SQLite WAL 会产生 history.db-wal/-shm，
    # 配置损坏时 config.py:284 会写 config.json.corrupt（内含本机模型目录绝对路径）。
    # 这些派生名不可枚举，逐条列名必然漏 —— 实测已证漏网并被 --apply 复制进镜像。
    "data/",
    # 应用在 exe 同目录创建的运行时目录。用户从源码树根直接运行便携版时，
    # 这些目录就落在仓库根：WebView2 缓存含本机路径/站点数据，launcher.log
    # 含环境变量，runtime-temp 可残留 PyInstaller 解压件 —— 都不是源码。
    "webview2-data/",
    "logs/",
    "runtime-temp/",
    "appdata/",
    # 外部 AI 工具导出的本地会话目录（dsh-session-*）：整段对话、附件与
    # 本机绝对路径都在里面，绝不能进公开镜像。
    "dsh-session-",
    # LM Studio 学习资料：安装副本、.lmstudio 用户数据（会话/凭据/模型清单）
    # 与截图。整目录排除，避免误入工作树扫描或公开镜像。
    "study/",
    # Playwright MCP 的页面快照目录：每次 browser_snapshot 都会掉一个
    # page-<时间戳>.yml，内容是本机运行中的页面无障碍树，含临时目录绝对路径。
    # 它不是测试资产，是**工具会话残留**，与 .mimosa/hook-state 同一类。
    # 2026-12-06 一次浏览器验收就往仓库根写了 27 个文件，全部进了门禁的"缺失"清单。
    ".playwright-mcp/",
    # .trae 的 spec 目录：工作区自用规格，正文写有本机绝对路径
    # （工作区根、审计报告目录）。AGENTS §2.34 第 4 类的同型：
    # **工具/工作材料不是产品**。
    # 注意 .gitignore 把 `.trae/` 收窄为只保留 `specs/`（2026-12-08），
    # 但工作规格仍然不进公开镜像，所以这里继续整目录排除。
    ".trae/",
    # AI 编码/审计工具的工作记录目录：内含本机绝对路径和会话内容。
    # 2026-12-08 一次第三方审计在这里写了 `memory/2026-12-08.md`，门禁以
    # [workdir] 隐私命中拒绝同步。与 `.playwright-mcp/` 同一类：工具会话残留，
    # 不是源码也不是资产。
    ".workbuddy/",
)

# 构建产物/归档后缀（注意：.png/.ico 是源码资源，不能按后缀一刀切）
EXCLUDED_SUFFIXES = frozenset({
    ".pyc", ".pyo", ".pyd", ".dll", ".so", ".exe", ".msi", ".app",
    ".dmg", ".appimage", ".deb", ".log", ".zip", ".pkg", ".pyz",
    ".toc", ".o", ".d", ".rlib", ".rmeta", ".swp", ".swo",
    ".db", ".sqlite", ".sqlite3",
    # 调试/链接产物：PDB 内嵌**绝对构建路径**，而它又是二进制。与 .lnk 事故
    # 同一类 —— 那次靠枚举后缀补上，这次把同族的一起补齐。
    ".pdb", ".lib", ".exp",
})

# 按文件名/相对路径排除（含通配）
EXCLUDED_GLOBS = (
    ".coverage", ".coverage.*", "coverage.xml",
    "stdout.txt", "stderr.txt", "SHA256SUMS.txt",
    "Thumbs.db", ".DS_Store",
    "*.bak*",               # param_builder.py.bak-20260917 / param_schema.py.bak2-20260917
    # .lnk 存的是 shell 二进制结构，目标绝对路径以 UTF-16LE 编码，内容隐私扫描
    # 走 UnicodeDecodeError 分支整体跳过，所以按 ASCII 匹配的正则看不见它。
    # 唯一可靠的控制点是规则表本身 —— 工作区根目录一旦出现快捷方式，
    # 它就把本机路径带进公开镜像。
    "*.lnk",
    # data/ 已由 EXCLUDED_DIR_PREFIXES 整目录排除，此处不再逐条列名
    ".env", ".env.*",
    "*.pem", "*.key", "*.pfx", "*.p12",
    "credentials*.json", "secrets*.json",
    # Claude Code 的项目指令文件（任意层级）：含本机工具约定，公开约定见 AGENTS.md。
    "CLAUDE.md",
    # 外部工具在源码根掉落的 tempfile 风格残留（8 位小写字母/数字，无扩展名）。
    # 实测 2026-10-18 出现 backend/jy4s_b4h（4 字节），不是源码也不是数据；
    # 按 8 字符名精确匹配，避免把正常源码文件一起排掉。
    "backend/????????",
    # 同一种残留出现在**仓库根**（2026-12-06：`9omyql_f`，4 字节）。
    # 这里不能写成 `????????` —— 它同样匹配 `setup.sh`（恰好 8 个字符），
    # 会把一个真正的用户脚本从镜像里悄悄排掉。字符类限定为小写字母/数字/下划线，
    # 实测对根目录全部文件名（LICENSE / setup.ps1 / README.md / 使用说明.txt）
    # 零误伤。
    "[a-z0-9_][a-z0-9_][a-z0-9_][a-z0-9_][a-z0-9_][a-z0-9_][a-z0-9_][a-z0-9_]",
)

# 规则 2：**刻意**不进镜像的工作树文件 —— 每一条都要有理由。
# 镜像按 HANDOVER 的口径是 "curated public-source mirror"（只放批准的源码/文档），
# 不是工作树的完整快照；含本机私有信息的文件不能进去。
CURATED_EXCLUDES = {
    # AI 编码工具自动生成的忽略/配置文件。它们不是项目配置，
    # 且会泄露"这个项目用什么工具写的"；.zcodeignore 内部甚至自证
    # "以上为 ZCode 默认排除规则（从 .gitignore 同步）"。
    # 这一类按文件名列全，新增工具时补在这里。
    ".zcodeignore":
        "AI 编码工具（ZCode）自动生成的忽略文件，非项目配置",
    ".cursorignore": "AI 编码工具（Cursor）的项目级忽略文件，非项目配置",
    ".aiexclude": "AI 编码工具通用的排除文件，非项目配置",
    ".aiderignore": "AI 编码工具（Aider）的忽略文件，非项目配置",
    ".codeiumignore": "AI 编码工具（Codeium/Windsurf）的忽略文件，非项目配置",
    # 2026-10-27 起各轮审计/整改/交接材料集中到根下 archive/，按目录整体排除。
    # 下面这条按文件名的规则是**防御性的**：那份文件已移入 archive/，但若它
    # 再度出现在仓库根（或任意未排除层级），仍必须被拦在镜像之外——
    # test_release_mirror_gate.py 的 INTERNAL_DOCS 参数逐条钉住这条契约。
    "独立代码审计报告.md":
        "含本机用户名与工程绝对路径（内部审计件，不对外）",
    "archive/":
        "内部审计/整改/交接材料汇总目录：各轮独立审计报告、整改记录、RAG 实施"
        "验收与旧会话存档均含本机绝对路径与内部测试证据，一律不对外",
    "LunarShroud-演进规划.md":
        "含本机绝对路径（内部演进记录，不对外）",
    "docs/archive/":
        "历史交接/测试材料，含本机绝对路径；docs/ 是 0.9.0-beta.1 权威文档，不改不搬",
    "CLAUDE.md":
        "AI 编码工具（Claude Code）的项目指令，非面向用户的项目文档",
    # --- 2026-12-11：AI 编码代理的指令集与内部工作材料一律不对外 -------------
    #
    # 用户的决定：*"AGENTS.md 这类直接作用于你的文件，务必不能再拉进镜像并
    # 提交到 GitHub 上去了，这无异于把你的全方面都展开给别人看了。"*
    #
    # 这与上面 .zcodeignore / CLAUDE.md 是同一类，只是此前 AGENTS.md 被当成了
    # "面向贡献者的公开规约"（旧注释还写着"公开约定见 AGENTS.md"）。方向反了：
    # 那份文件是写给**编码代理**的操作指令，里面逐条列出安全破口的形状、攻击链、
    # 哪个测试会因此变红、以及哪些做法绝不能重新引入。对公众公开它等于把
    # "怎么绕过这套系统"整理成目录，也让维护者的工作方式成为公开材料。
    #
    # 公开仓库需要的是"用户要做什么"与"贡献者要守什么"，前者在 README，
    # 后者在 CONTRIBUTING（它必须自包含，不能引用 AGENTS.md —— 见
    # backend/tests/test_public_docs_consistency.py 的断链断言）。
    "AGENTS.md":
        "AI 编码代理的项目指令与不变量清单（含安全边界与攻击链），不对公众公开；"
        "贡献规则见 CONTRIBUTING.md",
    "docs/INVARIANTS.md":
        "AGENTS.md §2 的完整正文：逐条安全边界、攻击链与钉住它的测试名，与 AGENTS.md 同一类",
    "GIT_PUSH_GUIDE.md":
        "维护者的提交流程手册：含内部分支纪律、门禁口令与 Mimosa 钩子的绕过说明",
    "RELEASE_GUIDE.md":
        "维护者的发版手册：含本机打包命令、发布 job 的失败史与验收清单",
    "DEPENDENCY_AUDIT.md":
        "维护者的依赖审计基线：含未公开轮的 CVE 处置记录与上游告警清单",
    "SANITIZATION_REPORT.md":
        "维护者的镜像脱敏快照：本就记录哪些东西被排除，公开它等于公开排除清单",
    "CONTRIBUTING.md":
        "面向维护者的贡献流程：过去引用 AGENTS.md 的验证纪律；AGENTS.md 已不公开，"
        "公开贡献规则以 README 的参与贡献段为准",

    # --- 2026-11-03：维护者工作材料与面向用户的文档分离 -------------------
    #
    # 公开仓库是给"下载来用"和"clone 来改"的人的。上面几轮把这些文件也
    # 镜像了出去，结果是：2208 行的逐轮实测记录、542 行的事件时间线、
    # 一份已完成的执行计划、一份内部工程计划——它们记录的是**我们怎么做的**，
    # 不是**用户该知道什么**，而 1.0.0 这个版本已经把该说的都写进 CHANGELOG。
    #
    # 这些文件仍然属于工作树（证据要保留），只是不进公开树。
    "docs/STATUS.md":
        "逐轮实测证据与部署指纹：含 tmp/ 归档路径、本机构建哈希、受限令牌"
        "环境的观测细节。对外结论见 CHANGELOG.md 与 RISK_ASSESSMENT 摘要",
    "docs/HISTORY.md":
        "按日期的事件时间线，正文明确记录 tmp/ 归档路径与内部轮次编号；"
        "用户可见的变更已按版本收口在 CHANGELOG.md",
    "docs/RISK_ASSESSMENT.md":
        "风险登记表：含内部审计编号、受限令牌环境探测过程与未公开轮的证据"
        "引用。对外的版本限制已写进 README 的『已知限制』",
    "docs/AGENT_PRODUCT_PLAN.md":
        "Agent 产品化的内部规划：逐条列出**尚未实现**的能力、依赖与取舍。"
        "公开它等于把未交付的承诺当成路线图公告；对外只写已实现的行为",
    "docs/REALTIME_VOICE_PLAN.md":
        "实时语音的内部规划（本轮只出计划、未实现）：公开它同样是把未交付的"
        "能力当成路线图公告",
    "docs/NEXT_WORK_PLAN.md":
        "下一阶段四项产品工作的内部执行计划：含任务优先级、本机验收步骤、"
        "证据路径与尚未完成的缺口，不面向公开用户",
    # --- 2026-11-03：作者本机的 GUI/CDP 调试脚本 ---------------------------
    #
    # 这些脚本靠 pyautogui、Windows 窗口标题、WebView2 远程调试端口和
    # 本机安装的浏览器工作。在别人的机器上它们既跑不起来也没有意义，
    # 而照着它们去理解"项目怎么验收"只会得到错误印象——真正的自动化门禁
    # 是 backend/tests 与 frontend/tests/browser。
    #
    # 判据：**clone 下来能不能直接用**。留着的都是有明确输入输出、无外部
    # 前提的工具（打包、校验、备份、镜像门禁、开发后端）。
    "tools/app_tester.py":
        "靠 pyautogui + Windows 窗口标题驱动 GUI 的本机调试脚本，"
        "在他人机器上不可运行；自动化验收在 frontend/tests/browser",
    "tools/capture_window.py": "截取本机窗口客户区的一次性脚本（依赖窗口可见且在前台）",
    "tools/cdp_screenshot.py": "本机 WebView2 远程调试端口的截图脚本",
    "tools/cdp_tester.py": "本机 CDP 交互式驱动脚本（截图/点击/eval），无断言",
    "tools/chat_helper.py": "操作本机 chat 页 iframe 的调试辅助脚本",
    "tools/click_iframe.py": "本机 iframe 点击调试脚本",
    "tools/css_cascade_probe.js":
        "配合 tools/ui_preview.py 的本机级联探针；ui_preview 已排除，"
        "前端样式回归改由 backend/tests/test_design_tokens.py 与浏览器套件覆盖",
    "tools/focus_and_click.py": "按本机窗口客户区坐标点击的一次性脚本",
    "tools/inspect_iframe.py": "本机 iframe 检查脚本",
    "tools/inspect_listeners.py": "本机 CDP 事件监听器检查脚本",
    "tools/lifecycle_test.py":
        "手工生命周期诊断：要求本机已有后端与真实 llama-server 在 17520 运行；"
        "等价断言在 backend/tests/test_e2e_smoke.py",
    "tools/screenshot_window.py": "按窗口标题截图的本机脚本",
    "tools/select_file_dialog.py": "靠 pyautogui 操作本机文件对话框的脚本",
    "tools/smoke_test.py":
        "手工 API 冒烟脚本（针对 17520 固定端口）；同一覆盖面由 "
        "backend/tests/test_api_integration.py 与 test_auth_coverage.py 承担",
    "tools/test_file_dialog.py": "本机文件对话框弹出测试脚本",
    "tools/test_tauri_dialog.py": "本机 Tauri 对话框 + CDP 联合调试脚本",
    "tools/ui_preview.py":
        "本机无头浏览器预览器：需要本机 Chrome/Edge 与 CDP 端口，"
        "产物是给人看的截图而非断言",
    "tools/_local_model.py":
        "为上面这些本机脚本解析模型路径的私有辅助模块；无公开调用方",
    "tools/verify_packaged_chat.sh":
        "打包态 CDP 验收脚本：需先构建打包对并在本机开 WebView2 调试端口",
    "tools/verify_packaged_chat.mjs":
        "同上，verify_packaged_chat.sh 的伴生实现",
    # --- 2026-11-04：只有作者本人能运行的两个脚本 ---------------------------
    #
    # 判据仍是"clone 下来能不能直接用"。这两个连输入都没有：一个要求一份
    # 真实的 377 片段法规索引 + 真实模型，另一个是已完成的一次性重构脚本。
    # 它们的参数（索引路径、模型路径）只在本机存在，公开了也无法执行。
    "tools/eval_knowledge_retrieval.py":
        "检索质量评测：需要本机一份真实的法规索引与 embedding/rerank 模型，"
        "clone 者无从运行；评测方法与结论写在 docs/KNOWLEDGE_BASE.md",
    "tools/migrate_params_to_single_source.py":
        "已完成的一次性重构脚本（把英文语言包的值内联进 ParamMeta），"
        "对应的代码状态已经定型，不需要再跑一次",
}

# 2026-09-18 起：原本还有 3 个 tools/*.py 因硬编码本机模型库绝对路径被排除。
# 它们已改为走 tools/_local_model.py 解析（环境变量 LUNARSHROUD_TEST_MODEL →
# 配置里的 default_model_dir），本机路径消失，因此现在可以正常进镜像。

# 规则 2b：允许**只存在于镜像**的文件（镜像自带内容，工作树里没有）。
# 目前为空。曾放行过 data/presets/builtin_*.json，2026-09-18 删除；预设这一层
# 整体在 2026-11-29 退役（改为按模型记住设置），所以那条先例连同
# `preset_store.list_presets()` 一起不存在了。机制保留，以备将来镜像确需自带
# 文件时使用（须写明理由）。
MIRROR_ONLY_ALLOWED = ()

# 规则 2c：允许**两边内容不同**的文件（两边都该有，但本来就该不一样）。
#
# `.gitignore` 是唯一一条。它服务于两个不同的树：
#   - 工作树版是维护者的：写明本机用了哪些 AI 编码工具、哪几个目录装着它们
#     的会话状态与绝对路径。它从不公开。
#   - 镜像版是给 clone 者的：同样的保护能力，但**不能点名工具链** ——
#     这个文件本身会随仓库公开，点名等于把私有工作流写进用户文档。
#
# 之前两者共用一个文件，结果是公开仓库里的 .gitignore 注释逐条写出
# "Claude Code"、"LM Studio 学习资料"、"Mimosa 安全插件"，以及内部审计文档的
# 文件名。漂移检查对这份文件没有意义：差异是**刻意的**，不是同步遗漏。
# 其余所有文件仍按哈希严格比对。
INTENTIONALLY_DIFFERENT = {".gitignore"}

# --------------------------------------------------------------------------
# 规则 3：镜像里**绝不能出现**的路径（同样覆盖 CURATED_EXCLUDES 的反向保护）
# --------------------------------------------------------------------------
FORBIDDEN_GLOBS = (
    # 同时列根级与任意层级：_matches_any 用 fnmatch 逐个比对完整路径或文件名，
    # `.claude/*` 匹配不到 `sub/.claude/x`，必须再给一条 `*/.claude/*`。
    ".claude/*", "*/.claude/*", ".mimosa/*", "*/.mimosa/*",
    ".zcode/*", "*/.zcode/*", "tmp/*", "github/*",
    # 与 EXCLUDED_DIR_PREFIXES 里同名的两项：目录前缀只作用于工作树侧
    # （expected_tree 剪枝），镜像侧走这里。两边都要有，否则 --apply 复制进去
    # 之后规则 3 会把它报成"禁用路径"——同一个概念写一份清单必然漏一处。
    ".playwright-mcp/*", "*/.playwright-mcp/*",
    ".trae/*", "*/.trae/*",
    ".workbuddy/*", "*/.workbuddy/*",
    "*__pycache__/*", "*.pytest_cache/*", "*.ruff_cache/*", "*.mypy_cache/*",
    "*.exe", "*.msi", "*.dll", "*.pyd", "*.so", "*.pyc", "*.pyo",
    "*.pdb", "*.lib", "*.exp",
    "*.bak*", "*.log", "*.db", "*.sqlite", "*.sqlite3", "*.lnk",
    "*.pem", "*.key", "*.pfx", "*.p12",
    "credentials*.json", "secrets*.json",
    ".env", "*/.env", ".env.*", "*/.env.*",
    # AI 编码工具的配置/状态目录与其忽略文件（与 .claude/.mimosa 同一类）
    ".zcodeignore", ".cursorignore", ".aiexclude", ".aiderignore",
    ".codeiumignore", ".cursor/*", ".aider*/*", ".continue/*",
    # 2026-12-11：代理指令集与维护者工作材料。与 CURATED_EXCLUDES 里的同名条目
    # **必须成对**——排除规则只作用于工作树侧（决定"要不要复制"），禁用规则是
    # 镜像侧的兜底（决定"复制进去之后要不要报错"）。只写一边的后果是上一行
    # 注释记着的那个：--apply 复制进去，规则 3 立刻把它报成"禁用路径"。
    "AGENTS.md", "*/AGENTS.md",
    "docs/INVARIANTS.md", "*/docs/INVARIANTS.md",
    "GIT_PUSH_GUIDE.md", "*/GIT_PUSH_GUIDE.md",
    "RELEASE_GUIDE.md", "*/RELEASE_GUIDE.md",
    "DEPENDENCY_AUDIT.md", "*/DEPENDENCY_AUDIT.md",
    "SANITIZATION_REPORT.md", "*/SANITIZATION_REPORT.md",
    "CONTRIBUTING.md", "*/CONTRIBUTING.md",
    ".coverage", "*/.coverage", ".coverage.*", "*/.coverage.*", "coverage.xml",
    "*node_modules/*", "*htmlcov/*", "*wheelhouse/*", "*shots/*",
    "*src-tauri/target/*", "src-tauri/target/*",
    "src-tauri/backend/*", "*src-tauri/backend/*",
    "*backend/dist/*", "backend/dist/*", "*backend/build/*", "backend/build/*",
    # PyInstaller 在**仓库根**写出 `dist/` 与 `build/`（`backend/backend.spec` 的
    # COLLECT 输出），而这里以前只排除了 `backend/` 下的同名目录。一次本地打包
    # 就让门禁报 665 处问题：661 条"缺失"（dist 里的文件被当成应当发布的条目）
    # 加 3 条隐私命中（PyInstaller 的 warn/xref 含本机绝对路径与用户名）。
    # 这正是 AGENTS §2.34 第 4 类：排除规则要按"构建会写出哪些目录"来定，
    # 不能按扩展名猜。
    "dist/*", "build/*",
    "backend/_internal/*", "*backend/_internal/*",
    "data/*",
    # 应用运行时目录与本地 AI 会话：即使它们在镜像里出现也必须判违规。
    # 前缀 `*` 让规则覆盖任意层级（fnmatch 的 `*` 也匹配 `/`）。
    "webview2-data/*", "*webview2-data/*",
    "logs/*", "*logs/*",
    "runtime-temp/*", "*runtime-temp/*",
    "appdata/*", "*appdata/*",
    "dsh-session-*/*", "*dsh-session-*/*",
    "CLAUDE.md", "*CLAUDE.md",
    "backend/????????",
)

# 规则 4：镜像文本里不能出现本机痕迹。
# 口径与既往隐私扫描一致：工作目录名 / 本机用户名 + 任何 C:\Users 绝对路径。
# 刻意不用泛化的 "X:\\" —— 文档里的示例路径会误报。
#
# **不要把本机用户名/工作区名硬编码在这里。** 这个脚本本身会进公开镜像：
# 写成字面量等于把要藏的东西印在封面上（"拼一下就能读出来"也一样）。
# 标记在运行时从环境/路径推导：
#   - workdir  : LUNARSHROUD_PRIVACY_WORKDIR，否则工作区父目录名
#   - username : USERNAME / USER 环境变量
#   - 额外标记 : LUNARSHROUD_PRIVACY_MARKERS（逗号分隔，例如本机模型库路径片段）
# 门禁的意义是证明"当前这台机器"的痕迹没有外泄，所以推导比写死更准确；
# 公开仓库里跑（没有 github/）不会做比对，也就不需要这些标记。
def _local_markers() -> tuple[tuple[str, str], ...]:
    markers: list[tuple[str, str]] = []
    workdir = os.environ.get("LUNARSHROUD_PRIVACY_WORKDIR") or Path(ROOT).parent.name
    if workdir and len(workdir) >= 3:
        markers.append(("workdir", workdir))
    username = os.environ.get("USERNAME") or os.environ.get("USER")
    if username and len(username) >= 3:
        markers.append(("username", username))
    extras = os.environ.get("LUNARSHROUD_PRIVACY_MARKERS", "")
    for index, marker in enumerate(extras.split(",")):
        marker = marker.strip()
        if len(marker) >= 3:
            markers.append((f"extra{index}", marker))
    return tuple(markers)


def privacy_patterns() -> tuple[tuple[str, re.Pattern[str]], ...]:
    """按**本次运行**的环境推导隐私匹配表（测试可经环境变量注入标记）。"""
    return tuple(
        (label, re.compile(re.escape(marker), re.I))
        for label, marker in _local_markers()
    ) + (
        # 分隔符允许 1~2 个：JSON 里的绝对路径是转义过的（盘符 + 两个反斜杠 + Users），
        # 只允许单个分隔符的正则会被它绕过（实测已证）。
        ("userprofile", re.compile(r"[A-Za-z]:[\\/]{1,2}User[s][\\/]{1,2}", re.I)),
    )


def _matches_any(rel: str, patterns) -> bool:
    name = rel.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatch(rel, p) or fnmatch.fnmatch(name, p) for p in patterns)


def _curated_reason(rel: str) -> str | None:
    for curated, reason in CURATED_EXCLUDES.items():
        if rel == curated or (curated.endswith("/") and rel.startswith(curated)):
            return reason
    return None


def is_excluded(rel: str) -> tuple[bool, str]:
    """工作树相对路径是否不进镜像；返回 (排除?, 原因)。"""
    for part in rel.split("/"):
        if part in EXCLUDED_DIR_NAMES:
            return True, f"缓存/IDE/运行时目录 {part}/"
        if part.startswith("dsh-session-"):
            return True, "本地 AI 会话目录 dsh-session-*/"
    for prefix in EXCLUDED_DIR_PREFIXES:
        if rel == prefix.rstrip("/") or rel.startswith(prefix):
            return True, f"构建/运行时路径 {prefix}"
    suffix = Path(rel).suffix.lower()
    if suffix in EXCLUDED_SUFFIXES:
        return True, f"构建产物后缀 {suffix}"
    if _matches_any(rel, EXCLUDED_GLOBS):
        return True, "忽略规则"
    reason = _curated_reason(rel)
    if reason:
        return True, f"刻意排除：{reason}"
    return False, ""


def _pruned_dir(rel_dir: str, name: str) -> bool:
    if name in EXCLUDED_DIR_NAMES or name.startswith("dsh-session-"):
        return True
    rel = f"{rel_dir}/{name}" if rel_dir else name
    return any(rel.startswith(prefix) for prefix in EXCLUDED_DIR_PREFIXES)


def is_forbidden(rel: str) -> bool:
    """镜像里出现这个路径就是违规。"""
    if _matches_any(rel, MIRROR_ONLY_ALLOWED):
        return False
    if _matches_any(rel, FORBIDDEN_GLOBS):
        return True
    return _curated_reason(rel) is not None


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def walk(base: Path, prune_excluded: bool) -> dict[str, Path]:
    """列出目录下全部文件（相对 base 的 posix 路径）。

    ``prune_excluded=True`` 用于工作树（跳过 tmp/、target/ 等，避免遍历 8k+ 文件）；
    镜像侧**必须**不剪枝 —— 藏在 tmp/ 里的文件正是要抓的违规项。

    唯一的例外是 ``.git``。镜像一旦 ``git init`` 就会有自己的 ``.git/``，而那是仓库
    自身的元数据、不是要发布的内容（git 永不提交自己的 .git）。不跳过它的话，门禁
    会把上千个 git 对象当成"镜像多出的文件"、还要逐一送进隐私扫描 —— 也就是说
    **"初始化仓库"这个动作会把发布门禁本身弄坏**。这条在工作树侧同样要跳过，
    否则在仓库根 git init 之后门禁也会崩。
    """
    found: dict[str, Path] = {}
    if not base.is_dir():
        return found
    for current, dirs, files in os.walk(base):
        rel_dir = Path(current).relative_to(base).as_posix()
        if rel_dir == ".":
            rel_dir = ""
        # .git 两侧都跳过（见上方 docstring）；其余目录镜像侧照旧不剪枝
        dirs[:] = [d for d in dirs if d != ".git"]
        if prune_excluded:
            dirs[:] = sorted(d for d in dirs if not _pruned_dir(rel_dir, d))
        else:
            dirs[:] = sorted(dirs)
        for name in sorted(files):
            full = Path(current) / name
            found[full.relative_to(base).as_posix()] = full
    return found


def expected_tree(root: Path) -> dict[str, Path]:
    """工作树里应当出现在镜像中的文件。"""
    result: dict[str, Path] = {}
    for rel, full in walk(root, prune_excluded=True).items():
        excluded, _ = is_excluded(rel)
        if not excluded:
            result[rel] = full
    return result


# 本机路径存在文件里的形态不止 UTF-8 一种：
#   - .lnk 把目标存成 UTF-16LE
#   - .pdb / .exe / .dll 里 ASCII 与 UTF-16LE 混排
#   - 一个 latin-1 / GBK 字节就能让整份文件在 UTF-8 解码时失败
# 原实现走 UnicodeDecodeError 分支整体 continue，于是上述全部隐身（实测已证
# UTF-16LE、UTF-16BE、gzip、latin-1、JSON 转义 5 种绕过）。改成读**原始字节**、
# 对每种编码各解一次再匹配。latin-1 永不失败，所以每份文件至少有一个视图，
# 二进制里的 ASCII 路径也能被抓到。
_SCAN_ENCODINGS = ("utf-8", "utf-16-le", "utf-16-be", "latin-1")

# 单文件扫描上限。镜像里最大的是文档（百余 KB），余量给足；设上限是为了有人
# 塞进一个几百 MB 的二进制时门禁不被拖死 —— 超限按"未能覆盖"报出而非静默跳过。
_MAX_SCAN_BYTES = 32 * 1024 * 1024


def _decoded_views(data: bytes) -> list[str]:
    """把原始字节按多种编码各解一次；另试 gzip / 裸 zlib 容器。"""
    views: list[str] = []

    def add(blob: bytes) -> None:
        for encoding in _SCAN_ENCODINGS:
            try:
                views.append(blob.decode(encoding))
            except UnicodeDecodeError:
                continue

    add(data)
    # 压缩容器同样要看得见：规则表漏一个归档后缀时，内容扫描是最后一道。
    for decompress in (gzip.decompress, zlib.decompress):
        try:
            add(decompress(data))
            break
        except Exception:
            continue
    return views


def privacy_hits(base: Path, files) -> list[list[str]]:
    """扫描每个文件的本机痕迹。**读不到 / 超限 也算命中**（fail closed）。

    刻意不按后缀白名单筛选：白名单会让 data/config.json.corrupt、history.db-wal
    这类后缀不在名单里的文本整份逃过扫描（实测已证）。

    同样刻意**不静默跳过**任何文件：扫描不到就等于不能证明干净，而门禁的意义
    正是证明干净。原实现把 UnicodeDecodeError 与 OSError 一起 continue 掉，
    于是所有二进制都成了盲区。
    """
    hits: list[list[str]] = []
    for rel in files:
        try:
            data = (base / rel).read_bytes()
        except OSError as exc:
            hits.append([rel, "unreadable", f"无法读取，隐私扫描未覆盖：{exc}"])
            continue
        if len(data) > _MAX_SCAN_BYTES:
            hits.append([
                rel, "oversize",
                f"{len(data)} 字节超过上限 {_MAX_SCAN_BYTES}，隐私扫描未覆盖",
            ])
            continue
        for label, pattern in privacy_patterns():
            snippet = None
            for view in _decoded_views(data):
                match = pattern.search(view)
                if match:
                    snippet = view[max(0, match.start() - 30): match.start() + 40]
                    break
            if snippet is not None:
                clean = " ".join(snippet.replace(chr(0), " ").split())
                hits.append([rel, label, clean])
                break
    return hits



def inspect(root: Path = ROOT, mirror: Path = MIRROR) -> dict:
    expected = expected_tree(root)
    actual = walk(mirror, prune_excluded=False)

    missing = sorted(rel for rel in expected if rel not in actual)
    drift = sorted(
        rel for rel in expected
        if rel in actual
        and rel not in INTENTIONALLY_DIFFERENT
        and sha256(expected[rel]) != sha256(actual[rel])
    )
    extra = sorted(
        rel for rel in actual
        if rel not in expected and not _matches_any(rel, MIRROR_ONLY_ALLOWED)
    )
    forbidden = sorted(rel for rel in actual if is_forbidden(rel))
    # 两侧都扫：只扫镜像的话，工作树里已经有本机路径、但还没 --apply 过去
    # 这种状态要等到刷新之后才被发现 —— 而 --apply 正是把它公开的那一步。
    # 工作树侧只扫**将要发布**的那批文件（expected），否则 data/、tmp/ 里
    # 合法的本地数据会淹没结果。
    privacy = privacy_hits(mirror, sorted(actual))
    privacy += [
        ["worktree:" + hit[0], hit[1], hit[2]]
        for hit in privacy_hits(root, sorted(expected))
        if hit[0] not in actual
    ]

    return {
        "expectedCount": len(expected),
        "mirrorCount": len(actual),
        "missing": missing,
        "drift": drift,
        "extra": extra,
        "forbidden": forbidden,
        "privacy": privacy,
        "mirrorCarried": sorted(
            rel for rel in actual
            if rel not in expected and _matches_any(rel, MIRROR_ONLY_ALLOWED)
        ),
    }


def _problem_count(result: dict) -> int:
    return (
        len(result["missing"]) + len(result["drift"]) + len(result["extra"])
        + len(result["forbidden"]) + len(result["privacy"])
    )


def report(result: dict, stream) -> int:
    print("== LunarShroud 发布镜像门禁 (github/) ==", file=stream)
    print(f"工作树待镜像文件: {result['expectedCount']}    镜像文件: {result['mirrorCount']}",
          file=stream)
    print(file=stream)

    sections = (
        ("[1] 镜像缺失（工作树有、镜像没有）", result["missing"], "  - "),
        ("[2] 内容漂移（两边都有、SHA-256 不同）", result["drift"], "  ~ "),
        ("[3] 镜像多余（镜像有、工作树没有 → 陈旧，应删）", result["extra"], "  + "),
        ("[4] 禁用路径（镜像里出现本该忽略的路径）", result["forbidden"], "  ! "),
    )
    for title, items, bullet in sections:
        print(f"{title}：{len(items)} 项", file=stream)
        for rel in items:
            print(f"{bullet}{rel}", file=stream)
        print(file=stream)

    print(f"[5] 隐私面（镜像文本含本机绝对路径/用户名）：{len(result['privacy'])} 项",
          file=stream)
    for rel, label, snippet in result["privacy"]:
        print(f"  ! {rel}  [{label}]  …{snippet}…", file=stream)
    print(file=stream)

    carried = result.get("mirrorCarried") or []
    print(f"[i] 镜像自带（工作树没有、按规则允许保留）：{len(carried)} 项", file=stream)
    for rel in carried:
        print(f"  * {rel}", file=stream)
    print(file=stream)

    problems = _problem_count(result)
    if problems:
        print(f"FAIL：共 {problems} 处问题（缺失 {len(result['missing'])} / 漂移 "
              f"{len(result['drift'])} / 多余 {len(result['extra'])} / 禁用 "
              f"{len(result['forbidden'])} / 隐私 {len(result['privacy'])}）", file=stream)
        return 1
    print(f"CLEAN：镜像与工作树一致（{result['expectedCount']} 个文件，0 处问题）",
          file=stream)
    return 0


def apply(root: Path = ROOT, mirror: Path = MIRROR, stream=sys.stdout) -> int:
    """把镜像刷成工作树的样子（与检查共用同一套规则）。返回检查退出码。

    **先检查、后写入**：`--apply` 是发布动作，不能先把含本机路径的文件复制
    进镜像、再在报告里说它有问题 —— 那时私有内容已经落在公开树里了。
    """
    expected = expected_tree(root)
    forbidden = sorted(rel for rel in expected if is_forbidden(rel))
    if forbidden:
        print("--apply 中止：以下待发布路径命中禁用规则，未写入任何文件：", file=stream)
        for rel in forbidden:
            print(f"  ! {rel}", file=stream)
        return 2
    privacy = privacy_hits(root, sorted(expected))
    if privacy:
        print("--apply 中止：工作树待发布文件含本机痕迹，未写入任何文件：", file=stream)
        for rel, label, snippet in privacy:
            print(f"  ! {rel}  [{label}]  …{snippet}…", file=stream)
        return 2
    actual = walk(mirror, prune_excluded=False)

    added, changed, removed = [], [], []
    for rel, full in sorted(expected.items()):
        # 刻意不同的文件绝不覆盖：`.gitignore` 的镜像版是**干净版**，
        # 而工作树版写明本机工具链。一次 `--apply` 就会把 17 处工具名
        # （Claude/LM Studio/Mimosa/内部审计文档名）复制回公开树 ——
        # 实测发生过一次。已经存在时保持原样；不存在才写入（首次同步）。
        if rel in INTENTIONALLY_DIFFERENT and rel in actual:
            continue
        target = mirror / rel
        if rel not in actual:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(full, target)
            added.append(rel)
        elif sha256(full) != sha256(actual[rel]):
            shutil.copy2(full, target)
            changed.append(rel)
    for rel in sorted(actual):
        if rel not in expected and not _matches_any(rel, MIRROR_ONLY_ALLOWED):
            (mirror / rel).unlink()
            removed.append(rel)
    # 清掉因删除而空掉的目录（只处理镜像顶层之下的空目录）。
    # **必须跳过 .git**：镜像本身是 Git 仓库时，`git gc`/pack-refs 之后
    # `.git/refs/heads`、`.git/objects/info` 等目录可能是空的；把它们删掉
    # 会让 `git` 直接报 "not a git repository"（实测：一次 --apply 就把
    # 仓库的 refs 目录清空了）。`.git` 是仓库元数据，不是待发布内容。
    for current, _dirs, _files in os.walk(mirror, topdown=False):
        path = Path(current)
        if path != mirror and ".git" not in path.relative_to(mirror).parts:
            if not any(path.iterdir()):
                path.rmdir()

    print(f"--apply 完成：新增 {len(added)} / 修改 {len(changed)} / 删除 {len(removed)}",
          file=stream)
    for rel in added:
        print(f"  A {rel}", file=stream)
    for rel in changed:
        print(f"  M {rel}", file=stream)
    for rel in removed:
        print(f"  D {rel}", file=stream)
    print(file=stream)
    return report(inspect(root, mirror), stream)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="LunarShroud 发布镜像门禁：工作树 vs github/",
    )
    parser.add_argument("--apply", action="store_true",
                        help="按同一套规则刷新镜像（默认只检查、不写盘）")
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    parser.add_argument(
        "--allow-missing-mirror",
        action="store_true",
        help="镜像目录不存在时跳过（默认 fail closed）",
    )
    parser.add_argument("--root", default=str(ROOT), help=argparse.SUPPRESS)
    parser.add_argument("--mirror", default=str(MIRROR), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    root, mirror = Path(args.root).resolve(), Path(args.mirror).resolve()
    if not mirror.is_dir():
        if args.apply:
            print(f"错误：镜像目录不存在，拒绝 --apply：{mirror}", file=sys.stderr)
            return 2
        if args.allow_missing_mirror:
            # 显式 opt-in（例如在公开镜像自身里运行）：这里没有可比的镜像。
            print(
                "== LunarShroud 发布镜像门禁 =="
                f"未找到镜像目录 {mirror}；已按 --allow-missing-mirror 跳过。",
                file=sys.stdout,
            )
            return 0
        # Fail closed：镜像丢失/路径写错时绝不能返回 0，否则发布流程会
        # 在"一个文件都没比"的情况下拿到假绿。公开仓库的 CI 用
        # `if: hashFiles('github/**') != ''` 跳过本步骤，不需要放行分支。
        print(
            f"错误：未找到发布镜像目录 {mirror}。"
            "工作树里该目录必须存在；若你就在公开镜像内运行，请显式加 "
            "--allow-missing-mirror。",
            file=sys.stderr,
        )
        return 2

    if args.apply:
        return apply(root, mirror)

    result = inspect(root, mirror)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if _problem_count(result) else 0
    return report(result, sys.stdout)


if __name__ == "__main__":
    sys.exit(main())
