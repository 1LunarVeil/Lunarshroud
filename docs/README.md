# Documentation index

LunarShroud is an **all-in-one AI workbench and local model launcher**
(AI 全能工作台兼本地模型启动器): a local chatbot and agent tool surface inside
Chat (built-in tools, MCP servers, local tool packs) plus a llama.cpp launcher,
sharing one loopback-only, token-authenticated, approval-gated backend.

## Start here

| I want to… | Read |
| --- | --- |
| Try the product / understand its limits | [`README.md`](../README.md) · [`README.en.md`](../README.en.md) |
| Set up and run it for the first time | [`GETTING_STARTED.md`](GETTING_STARTED.md) |
| Build from source or run the browser gate | [`BUILDING.md`](BUILDING.md) |
| Understand components, ports and data flow | [`ARCHITECTURE.md`](ARCHITECTURE.md) |
| Use or extend Agent tools / MCP / packs | [`AGENT_WORKBENCH.md`](AGENT_WORKBENCH.md) |
| Bind a llama.cpp build, read interface or gateway contracts | [`LLAMA_CPP_INTEGRATION.md`](LLAMA_CPP_INTEGRATION.md) |
| Use the knowledge base / retrieval | [`KNOWLEDGE_BASE.md`](KNOWLEDGE_BASE.md) |
| Check trust boundaries and residual risks | [`SECURITY_MODEL.md`](SECURITY_MODEL.md) |
| Check network access and offline promises | [`OFFLINE.md`](OFFLINE.md) |
| Download or verify a release | [`RELEASE.md`](RELEASE.md) |

## Document status

- **CURRENT** — describes the code and product as they exist now. If it disagrees with the code, the document is the bug.
- **HISTORICAL** — retained for traceability only; it may describe removed UI, modules or versions. Never use it as an instruction.

Archive material lives outside the published docs tree and is not an instruction.

## Public documents

### Root

| Path | What it answers | Status |
| --- | --- | --- |
| [`README.md`](../README.md) | 简体中文产品说明、首次启动、已知限制 | CURRENT |
| [`README.en.md`](../README.en.md) | English product overview | CURRENT |
| [`CHANGELOG.md`](../CHANGELOG.md) | 各版本可观察变化；顶部维护当前未发布/当前开发线 | CURRENT |
| [`SECURITY.md`](../SECURITY.md) | 漏洞报告渠道与响应目标 | CURRENT |
| [`CODE_OF_CONDUCT.md`](../CODE_OF_CONDUCT.md) | 社区行为准则 | CURRENT |
| [`ASSETS.md`](../ASSETS.md) | 图标/素材授权与再生成规则 | CURRENT |
| [`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md) | 第三方组件与许可 | CURRENT |
| [`LICENSE`](../LICENSE) | MIT 许可证正文 | CURRENT |

### `docs/`

| Document | What it answers | Status |
| --- | --- | --- |
| [`README.md`](README.md) | 本索引 | CURRENT |
| [`GETTING_STARTED.md`](GETTING_STARTED.md) | 首次使用、备份/恢复与另存为、常见错误、失败排查 | CURRENT |
| [`BUILDING.md`](BUILDING.md) | 源码构建、浏览器门禁、打包顺序 | CURRENT |
| [`ARCHITECTURE.md`](ARCHITECTURE.md) | 组件、进程、数据与网络出口 | CURRENT |
| [`DESIGN_2.0.md`](DESIGN_2.0.md) | 当前设计语言、令牌与布局 | CURRENT |
| [`MANIFEST_AND_RUNTIME_MODEL.md`](MANIFEST_AND_RUNTIME_MODEL.md) | 模型清单、运行环境与启动请求契约 | CURRENT |
| [`LLAMA_CPP_INTEGRATION.md`](LLAMA_CPP_INTEGRATION.md) | 集成包、缺口语义、语音未接入边界、网关协议与按需加载 | CURRENT |
| [`SECURITY_MODEL.md`](SECURITY_MODEL.md) | 信任边界与残余风险 | CURRENT |
| [`OFFLINE.md`](OFFLINE.md) | 离线承诺与可选的联网出口 | CURRENT |
| [`AGENT_WORKBENCH.md`](AGENT_WORKBENCH.md) | Chat 内的工具、MCP、工具包与批准 | CURRENT |
| [`RAG.md`](RAG.md) | 知识库依赖的 llama.cpp 构建块（简要）；功能看 `KNOWLEDGE_BASE.md` | CURRENT |
| [`KNOWLEDGE_BASE.md`](KNOWLEDGE_BASE.md) | 知识库/RAG 功能的权威说明 | CURRENT |
| [`RELEASE.md`](RELEASE.md) | 发布通道、下载校验与产物边界 | CURRENT |
| [`ENGINES.md`](ENGINES.md) | 多引擎为何移除、现在用什么替代 | HISTORICAL |
| [`DESIGN_1.0.md`](DESIGN_1.0.md) | 1.0 设计简报的归档指针 | HISTORICAL |

`setup.ps1`, `setup.sh`, `pytest.ini`, `ruff.toml` and `rust-toolchain.toml` are
executable configuration, described by [`BUILDING.md`](BUILDING.md).

## Baselines: one source, never restated per document

Do not copy test counts, Playwright case counts or mirror file counts into a
document. The single sources are the CI job `test` in `.github/workflows/ci.yml`
and the output of `python tools/check_release_mirror.py`. A document that needs a
number links to that source; a dated measurement must say it is dated.

## Provenance

See the product READMEs' “致谢与来源 / Acknowledgements and provenance” for
AI-assisted development and the [polishkit](https://github.com/1LunarVeil/polishkit)
design-reference credit.
