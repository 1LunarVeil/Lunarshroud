# Documentation index

LunarShroud is an **all-in-one AI workbench and local model launcher**
(AI 全能工作台兼本地模型启动器): a local chatbot and agent tool surface inside
Chat (built-in tools, MCP servers, local tool packs) plus a llama.cpp launcher,
sharing one loopback-only, token-authenticated, approval-gated backend.

This page is the map. Read it before opening a document: it says which file is
authoritative, who it is written for, whether it describes the current tree, and
who must update it when.

## How to read the status column

| Status | Meaning |
| --- | --- |
| **CURRENT** | Describes the code and product as it exists now. If it disagrees with the code, the document is the bug. |
| **HISTORICAL** | A retained past-state document. It may describe removed pages, removed modules or an old version. Never use it as an instruction. |
| **ARCHIVED** | Moved into `docs/archive/` (gitignored) or reduced to a pointer stub. Kept for traceability only. |

## Baselines: one source, never restated per document

Do **not** copy test counts, Playwright case counts or mirror file counts into a
document. Each one has exactly one source:

| Baseline | Single source |
| --- | --- |
| Backend / UI unit / Playwright / Rust test results | the CI job `test` in `.github/workflows/ci.yml` (its run output) |
| Mirror file count and cleanliness | `python tools/check_release_mirror.py` (its own output) |
| Product-code coverage | the `--cov-fail-under=75` gate in the same CI job |

A document that needs a number should link to the source above, not freeze a
snapshot that will be wrong next round.

## Documents

### Root

| Path | Purpose (one line) | Audience | Status | Maintenance rule |
| --- | --- | --- | --- | --- |
| [`README.md`](../README.md) | 简体中文产品说明：能力、版本、安装、已知限制 | 用户、评估者 | CURRENT | 维护者；能力/版本/分发变化时同步 |
| [`README.en.md`](../README.en.md) | English product overview (same content as `README.md`) | users, evaluators | CURRENT | maintainer; update together with `README.md` |
| [`AGENTS.md`](../AGENTS.md) | 工程规则与不变量清单：动手前必读 | 贡献者、维护者 | CURRENT | 维护者；新增/推翻一条不变量或产品边界时同步 |
| [`CHANGELOG.md`](../CHANGELOG.md) | 每个版本/轮次的可观察变更记录 | 用户、维护者 | CURRENT | 维护者；每轮改完即写入（当前 `2.2.1` 小节已就绪，不再改写） |
| [`CONTRIBUTING.md`](../CONTRIBUTING.md) | 贡献流程与检查入口 | 贡献者 | CURRENT | 维护者；流程或门禁变化时同步 |
| [`CODE_OF_CONDUCT.md`](../CODE_OF_CONDUCT.md) | 社区行为准则 | 所有参与者 | CURRENT | 维护者；政策变化时同步 |
| [`SECURITY.md`](../SECURITY.md) | 漏洞报告渠道与响应目标 | 安全报告者 | CURRENT | 维护者；渠道变化时同步 |
| [`ASSETS.md`](../ASSETS.md) | 图标/素材授权与再生成规则 | 贡献者、维护者 | CURRENT | 维护者；素材来源或生成器变化时同步 |
| [`DEPENDENCY_AUDIT.md`](../DEPENDENCY_AUDIT.md) | 依赖安全审计基线 | 维护者 | CURRENT | 维护者；依赖或审计结果变化时同步 |
| [`SANITIZATION_REPORT.md`](../SANITIZATION_REPORT.md) | 公开镜像脱敏快照（1.0.0 时期） | 维护者、审计者 | HISTORICAL | 仅追加新报告；不得把旧快照当现状 |
| [`RELEASE_GUIDE.md`](../RELEASE_GUIDE.md) | 便携包构建、打包与发布操作手册 | 维护者 | CURRENT | 维护者；发布流程或产物规则变化时同步 |
| [`GIT_PUSH_GUIDE.md`](../GIT_PUSH_GUIDE.md) | 推送到 GitHub 的操作说明 | 维护者 | CURRENT | 维护者；远端或流程变化时同步 |
| [`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md) | 第三方组件与许可声明 | 用户、法务 | CURRENT | 维护者；依赖或许可证变化时同步 |
| [`LICENSE`](../LICENSE) | MIT 许可证正文 | 所有人 | CURRENT | 仅版权方变更时更新 |

`setup.ps1` / `setup.sh` / `pytest.ini` / `ruff.toml` / `rust-toolchain.toml`
are executable configuration, not documentation; they are described by
[`BUILDING.md`](BUILDING.md).

### `docs/`

| Path | Purpose (one line) | Audience | Status | Maintenance rule |
| --- | --- | --- | --- | --- |
| [`docs/README.md`](README.md) | 本索引 | 所有人 | CURRENT | 维护者；新增、移动或废弃文档时同步 |
| [`GETTING_STARTED.md`](GETTING_STARTED.md) | 第一次使用：准备、首次启动、常见错误、失败排查 | 新用户 | CURRENT | 维护者；安装步骤、界面入口或日志路径变化时同步 |
| [`BUILDING.md`](BUILDING.md) | 从源码构建后端与外壳 | 贡献者 | CURRENT | 维护者；构建命令、工具链或产物结构变化时同步 |
| [`RELEASE.md`](RELEASE.md) | 发布门禁与逐项检查清单 | 维护者 | CURRENT | 维护者；门禁或发布流程变化时同步 |
| [`ARCHITECTURE.md`](ARCHITECTURE.md) | 组件边界、数据流与网络出口 | 贡献者 | CURRENT | 维护者；新增进程、模块或网络通道时同步 |
| [`DESIGN_2.0.md`](DESIGN_2.0.md) | 当前（2.x）设计语言、令牌与层级 | 前端贡献者 | CURRENT | 维护者；令牌或布局规则变化时同步 |
| [`DESIGN_1.0.md`](DESIGN_1.0.md) | 1.0 外壳的设计理由（已被取代） | 设计追溯者 | HISTORICAL | 不再更新；只保留为何演变成 2.0 的理由 |
| [`MANIFEST_AND_RUNTIME_MODEL.md`](MANIFEST_AND_RUNTIME_MODEL.md) | 模型清单、运行环境与启动请求契约 | 集成者、维护者 | CURRENT | 维护者；API 契约或解析规则变化时同步 |
| [`SECURITY_MODEL.md`](SECURITY_MODEL.md) | 信任边界与残余风险 | 安全审计者、贡献者 | CURRENT | 维护者；边界、密钥处理或风险变化时同步 |
| [`OFFLINE.md`](OFFLINE.md) | 离线契约与"可选联网"例外（搜索、抓取、MCP、下载器） | 用户、审计者 | CURRENT | 维护者；默认值或网络出口变化时同步 |
| [`AGENT_WORKBENCH.md`](AGENT_WORKBENCH.md) | Chat 内的 Agent 工具面：内置工具、MCP、工具包、胶囊与批准 | 贡献者、进阶用户 | CURRENT | 维护者；工具目录、胶囊或批准语义变化时同步（文件名沿用旧称，已无独立工作台页） |
| [`ENGINES.md`](ENGINES.md) | **退役说明**：多引擎注册表与语音为何在 2026-12-07 被整条移除，以及现在该用什么代替 | 进阶用户、评估者 | HISTORICAL（描述已不存在的通道，不得当作操作指引） | 不再更新；产品边界见 `AGENTS.md` §2.38 / §4 |
| [`RAG.md`](RAG.md) | llama.cpp 侧 RAG 构建块、用途配方与服务端 flag；**不是**知识库功能说明（那在 `KNOWLEDGE_BASE.md`） | 集成者 | CURRENT（构建块部分）；开头的"没有索引/检索 UI"已于 2026-12-08 更正 | 维护者；上游 flag 或配方变化时同步，功能现状以 `KNOWLEDGE_BASE.md` 为准 |
| [`KNOWLEDGE_BASE.md`](KNOWLEDGE_BASE.md) | **知识库功能的权威说明**：索引流程、分层资源、配额、多库绑定、引用契约、检索质量实测与故障恢复 | 用户、集成者 | CURRENT | 维护者；索引、配额、检索策略或已知缺口变化时同步 |
| [`design/2026-10-23-rag-knowledge-base-design.md`](design/2026-10-23-rag-knowledge-base-design.md) | 最初的 RAG / 知识库设计笔记 | 追溯者 | HISTORICAL | 不再更新；实现现状以 `KNOWLEDGE_BASE.md` 为准 |

> 本索引只列**会随包发布**的文档。维护者自用的状态与历史材料不在此表，也不进
> 公开镜像——对外结论请看 `CHANGELOG.md` 与 `SECURITY.md`。

### `docs/archive/` (gitignored, never published)

| Path | Purpose (one line) | Audience | Status | Maintenance rule |
| --- | --- | --- | --- | --- |
| `archive/HISTORY-2026-12-05.md` | 完整日期时间线（含 1.0.0 发布记录与旧状态轮次） | 追溯者 | ARCHIVED | 只读；不再更新 |
| `archive/STATUS-2026-12-05.md` | 2.1.1 各轮与 2026-11-29 前端轮的实测记录 | 追溯者 | ARCHIVED | 只读；不再更新 |
| `archive/HANDOVER-2026-08-02-legacy.md` | 旧的交接文档 | 追溯者 | ARCHIVED | 只读；不再更新 |
| `archive/HANDOVER-2026-11-03-superseded.md` | 已被取代的交接文档 | 追溯者 | ARCHIVED | 只读；不再更新 |
| `archive/ROADMAP-2026-10-28-superseded.md` | 已被取代的路线图 | 追溯者 | ARCHIVED | 只读；不再更新 |
| `archive/plans/2026-08-02-lunarshroud-release-verification.md` | 旧的发布验证计划 | 追溯者 | ARCHIVED | 只读；不再更新 |
| `archive/plans/LunarShroud-演进规划.md` | 旧的演进规划（含已不存在的产品形态） | 追溯者 | ARCHIVED | 只读；不再更新 |
| `archive/testing/stability-hardening-2026-08-17.md` | 旧的稳定性加固测试记录 | 追溯者 | ARCHIVED | 只读；不再更新 |

## Documented provenance

Two sources are recorded in the project READMEs under "致谢与来源" /
"Acknowledgements and provenance":

- AI-assisted development by **DeepSeek-V4.1-Flash**
  (`deepseek-v4.1-flash-10-17`).
- Frontend design rules from the **polishkit** plugin (v0.1.2, formerly
  `frontend-aesthetics`), <https://github.com/1LunarVeil/polishkit.git> — a method
  and token specification, not a runtime dependency, and not part of the shipped
  artifacts.

## Standing rules for this round (2.2.1)

- **`2.2.1` is released** (tag `v2.2.1`, 2026-12-10). The version is frozen for this
  cycle; new work starts from 2.2.2. This line has tracked three stages, each
  triggered by an explicit instruction: no commit at all (continuing adjustment),
  then commit-and-push without a tag (2026-12-09), then the tagged release
  (2026-12-10).
- Non-source content is **quarantined first, deleted only after user
  confirmation**. The workspace root is a `git` tree with no remote, so rollback
  depends on the quarantine copies outside the tree.
- Documents must match the code. If a statement cannot be made true without a
  code change, the document states the gap instead of claiming the feature.
