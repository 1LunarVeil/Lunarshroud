# LunarShroud

**简体中文** | [English](README.en.md)

LunarShroud 是一个面向 Windows 的 **AI 全能工作台兼本地模型启动器**（具备完善的 Agent 与 AI Chatbot 能力）：接入你自己准备的 llama.cpp 构建与 GGUF 模型，无账号、无遥测，默认数据与推理都留在本机；联网搜索能力全局默认开启（免密钥的 Bing 网页搜索），只读的搜索/抓取默认静默执行并留痕，可在设置里改为逐次批准，但新对话的会话级联网开关默认关闭，需在输入区联网 pill 中开启。使用 Tauri、FastAPI 与 React 19 + TypeScript 构建，内置流式 Chat（**对话即 Agent**：内置工具集 + MCP 服务器 + 本地工具包，写操作与命令在对话里逐次批准，没有独立工作台页面）、聊天输入框即能力控制面（**四个 pill**：权限 / 工具 / 联网搜索 / 知识库）、参数编辑器（分组侧栏 + 单组设置行，按模型记住上次的参数）、多实例与可观测性（实例管理 / 日志 / 资源监控 / 启动历史）、本地知识库/RAG（可绑定多个库）、本地 OpenAI 兼容 API 服务、本地备份与托盘生命周期。

推理后端**只有 llama.cpp / llama-server 一条路径**（2026-12-07 产品收窄）。此前的多引擎注册表已整条移除；**外部**语音引擎（GPT-SoVITS 等第三方 STT/TTS 进程）不再支持，理由是它们把承诺分散在几条都不完整的路径上（见 [docs/ENGINES.md](docs/ENGINES.md)）。**`2.3.1` 不提供语音功能**：曾开发的 llama.cpp 原生语音合成/克隆、聊天朗读与实时语音对话已于发布前全部撤下（本地显存占用与部署链路成本原因），不保留语音配置键或隐藏入口。

> 当前版本：`2.3.1`（`v2.3.1` 于 2026-12-30 发布，取代 `2.2.1`）。本项目不提供安装包（NSIS 通道已移除）；产物**未做代码签名**，下载后请按发布页给出的 SHA-256 校验再运行；详见 [docs/RELEASE.md](docs/RELEASE.md)。
>
> 版本定位：`2.3.1` 表示**功能完整、可日常使用**，不是"生产级稳定"的无保留结论。
> **8 小时长稳与多硬件矩阵尚未完成**（4 小时真实模型 soak 于 2.0.0 通过，2.3.1 未重做），未签名的便携包
> 仍会触发 SmartScreen 未知发布者提示。这两条是已披露的限制，见下方「已知限制」。

## 主要能力

- llama-server 参数可视化编辑：面板收录常用项，按**本机构建**自适应显隐（`--help` 探测是权威，不是硬编码清单），长尾参数走「附加命令行参数」
- 「用途」一键配方：对话生成 / 嵌入服务 / 重排序 / 只读工具 / Agent 全功能（只写意图，不写调优数字）
- 本地知识库/RAG：文本、HTML、PDF、DOCX 与扫描版 PDF（GLM-OCR）在本机建索引；Chat 可选择知识库，回答带页码引用
- RAG 服务组件齐备：`/v1/embeddings`、`/rerank`、提示词缓存、内置工具与 MCP，详见 [docs/RAG.md](docs/RAG.md) 与 [docs/KNOWLEDGE_BASE.md](docs/KNOWLEDGE_BASE.md)
- 多实例启动、停止、重启、端口分配和状态监控
- 有界实时日志、搜索、过滤和下载
- CPU、内存和 NVIDIA GPU 监控
- 模型库：GGUF 能力探测（原生上下文/MTP/mmproj）、显存预估、配套文件识别，以及可选的 `model.yaml` / `manifest.json` 清单编辑
- 启动历史与运行诊断
- 原生 Chat：本地会话（`chats.db`）、SSE 流式、停止/重新生成、消息编辑与分支、上下文占用、本地文本附件、会话搜索、Markdown 导出；WebUI 作为回退
- **回复渲染**：思考与工具调用折进一个可折叠的运行块（不再每次调用一张全宽卡片）；知识库检索显示为「文件名 + 页码 + 条文」，命令行显示参数与输出，联网结果显示标题与域名；正文支持 Markdown 表格（可复制 / 导出 CSV）、KaTeX 公式、Shiki 代码高亮，以及 ` ```mermaid ` 流程图与时序图（按需加载，没有图表就不下载）
- **一键停止当前模型**：顶栏模型胶囊右侧的停止按钮，无需切到可观测性页
- **本地 API 服务**：独立端口上的 OpenAI 兼容网关，可开关、设端口与 Bearer 密钥、限制跨域来源，并实时查看 / 导出接口请求日志
- **设置页十七个分类**：按四组归类并带搜索框。**个人**（个人资料 / 常规 / 外观 / 聊天 / 快捷键）、**连接**（本地 API 服务 / 服务与端口 / 系统与引擎）、**能力**（知识库 / 联网搜索 / 工具与 MCP / 定时任务 / 用量统计）、**数据与诊断**（安全 / 数据 / 开发者 / 关于）。系统与引擎含实时 CPU/内存/显存/数据目录占用，**llama.cpp 集成包的目录识别/缺口反馈/绑定**，以及 llama-server 运行环境的登记、探测与设备枚举
- **Chat 右侧检查器**：预设（系统提示词 + 参数，可保存为预设/设为新对话默认）、模型与实例、知识库、系统提示词、思考模式、采样参数（含 `min_p` 与最大输出 token）以及随会话保存的“使用记忆”开关；工具授权目录、工具选择与联网搜索只在输入区的胶囊里管理。预设位于侧栏固定工具行的“预设”选择器与“管理”入口
- **逐条消息统计**：每条回复下方显示 tokens · tok/s · 耗时
- **联网搜索（默认可用）**：内置服务商目录，默认 Bing 网页搜索（免密钥、免端点，装好即可搜），也可选维基百科、DuckDuckGo、自建 SearXNG、Tavily（需 Key）或任意兼容 JSON 端点；在应用内开关由你决定，只读的搜索与抓取默认静默执行并完整记录在对话中，可在「设置 → 联网搜索」改为逐次批准。远端服务商走系统代理（浏览器能上网就能搜），用户自填的回环端点则不走代理。`web_fetch` 在同一门禁下抓取单个 URL 正文，并拒绝云元数据等链路本地地址
- **Agent 工具 + MCP + 工具包**：内置工具集（当前静态目录 20 个，扩容中）涵盖文件读写、目录检索、无 shell 命令、持久记忆笔记与只读串行子代理等，默认全部可用，写入/命令仍经授权目录与逐次批准约束；MCP 服务器（stdio / SSE / streamableHttp）与本地工具目录（`DATA_DIR/tools`）默认关闭、由你自行配置。MCP 工具固定按最高风险分级——`request` 与 `delegate` 档每次都问，`auto`/`full` 档按四档授权不再询问；列入 `disabled_auto_approve_tools` 的工具任何档位都仍逐次批准（见 [docs/AGENT_WORKBENCH.md](docs/AGENT_WORKBENCH.md)）。联网搜索与网页抓取默认静默只读并留痕；关闭「联网检索免逐次审批」后恢复逐次批准。
- **可恢复的 Agent 运行与只读子代理**：失败的运行可从已保存的对话与工具记录继续（新预算、旧记录不变）；完结、失败和待审批会在会话侧栏提醒。主模型可把一次只读调查交给串行子代理，只取回最终结论；子代理不能写文件、执行命令、联网或再派生子代理。会话可以显式绑定模型，未运行时可经按需加载取得；超长工具输出进入独立的 Agent 缓存（3 GiB 上限、2.5 GiB 提醒、部分留存并标明截断），由你手动清理，不会自动删除会话历史（见 [docs/AGENT_WORKBENCH.md](docs/AGENT_WORKBENCH.md)）。
- **聊天输入框即控制面**：输入框上方的四个 pill 控制本次对话能力——工具、联网搜索、知识库是会话级参数（写入当前会话记录），权限 pill 修改的是全局默认档位（新运行生效，进行中的运行保持开始时的档位）；联网搜索 pill 始终显示，不可用时以 `aria-disabled` 呈现后端给出的原因并可点击跳到设置。工具运行中在输入框上方显示实时状态条，审批卡支持"本会话总是允许此工具"（仅限静态内置工具）
- 本机数据备份/恢复：配置、聊天预设与默认值、MCP 服务器配置、工具包及启用状态、模型默认参数、历史与聊天（含附件）和知识库索引快照；SHA-256 校验，恢复在下次启动应用，失败时已改动的文件会自动回滚到恢复前状态并保留诊断，设置页会显示上次失败结果并可重试
- 打包版导出统一走应用内「另存为」（文件夹留空即数据目录下的 `exports`，记住上次目录；所选目录写失败时回退到导出目录并提示原因；同名文件需再次确认才覆盖）
- **数据目录可迁移**：便携包把数据放在解压目录；也可以在设置里把数据目录复制到别的盘（数据库、配置、聊天预设、MCP 配置、工具包及启用状态、模型默认值与运行环境/集成包记录；`logs\`、`backups\`、`exports\`、`agent-cache\` 不随迁移，详见 [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md)；保留原目录，删指针即回滚）；重启后端口、关闭到托盘与导出目录跟随新数据目录
- 托盘图标、可选关闭到托盘、显式退出；Ctrl+K 命令面板

## 稳定性与安全边界

- 阻塞式进程、磁盘和 GPU 操作在线程池执行；日志、历史、扫描、请求体和前端 DOM 都有明确上限。
- Windows Job Object 托管 backend 和 llama-server 子树，启动器退出或崩溃时由系统回收。
- 打包版使用操作系统安全随机数生成会话令牌，REST/WebSocket 均需认证；管理 API 仅监听 `127.0.0.1`。
- 发布版只允许执行安装目录中的捆绑后端，不从工作目录或 PATH 回退执行 Python/可疑程序。
- 模型路径与静态文件路径做规范化与目录边界校验；配置与模型默认值采用原子写入。
- **API 密钥与凭据**：不会写入历史或日志；`GET`/`PUT /api/system/config` 在返回前会把网关的 `api_server_key` 与联网搜索的 `web_search_api_key` 一并清空，联网搜索侧只返回 `web_search_key_configured` 布尔表示是否已配置。本地 API 网关在 `api_server_key` 为空时**拒绝启动**（不再提供无鉴权模式），需在「本地 API 服务」页生成或填写密钥；清除两类密钥分别走 `DELETE /api/api-server/key` 与 `DELETE /api/system/web-search/key`。由于 llama-server 接收命令行参数，实例的运行时密钥仍可能被本机同权限用户从进程命令行看到。

完整威胁模型见 [docs/SECURITY_MODEL.md](docs/SECURITY_MODEL.md)，漏洞报告流程见 [SECURITY.md](SECURITY.md)。

## 环境要求

运行预编译版本：Windows 10/11、WebView2 Runtime、用户自行准备的 `llama-server.exe` 和 GGUF 模型。NVIDIA GPU 仅在需要 GPU 指标时使用。


### 第一次启动：获取 llama-server

> 完整的新手步骤、常见错误操作和启动失败排查表见
> [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md)；应用内「新手指南」页会读取
> 当前配置并给出动态检查清单。

本项目**不打包** `llama-server.exe`（它是独立的 llama.cpp 产物，且要按显卡分变体），
所以装好启动器后还需要一步：

1. 打开 llama.cpp 的发布页 <https://github.com/ggml-org/llama.cpp/releases>，下载最新的
   Windows 包，按你的显卡选：

   | 你的显卡 | 选文件名里含 |
   |---|---|
   | NVIDIA（RTX 30/40/50 等） | `bin-win-cuda12.x-x64`（推荐，另见第 3 步） |
   | AMD 独显（RX 6000/7000 等，官方 ROCm 支持列表内） | `bin-win-rocm-*-x64` |
   | AMD 其它（含核显） | `bin-win-vulkan-x64` |
   | Intel 核显 / Arc / NPU | `bin-win-openvino-*-x64` |
   | 只有 CPU | `bin-win-cpu-x64` |

   ROCm 包只对 AMD 官方支持列表内的独显生效（gfx9/gfx10 系列）；核显与未列入
   列表的型号在 `--list-devices` 里为空，请改用 Vulkan 包。OpenVINO 包走 Intel
   的 CPU/GPU 插件，设备名以 `OPENVINO` 开头（其中 CPU 设备通常排第一）。
   在「系统与引擎」里可以看到这份构建在**本机实际枚举到的设备**，参数面板的
   「计算设备」（`--device`）就填那里列出的名字。

2. 解压到一个**固定位置**（例如 `D:\llama`），解压后里面就有 `llama-server.exe`。
3. 用 NVIDIA 时需要 CUDA 运行库：装 NVIDIA 官网的 CUDA Toolkit 运行组件，或把发布包
   附带的 `cudart64_*.dll` / `cublas64_*.dll` 一并放进 `llama-server.exe` 所在目录。
4. 启动 LunarShroud → 设置 → 「系统与引擎」：把刚解压的 `llama-server.exe` 登记为运行环境，
   或直接绑定整个 llama.cpp 构建目录（集成包）。「常规」页只显示当前构建，并给出管理入口。

> 启动器**故意不给 llama-server 设默认路径**：设了默认值，就等于每次启动都自动执行
> "某个安装目录里恰好叫这个名字的文件" —— 而那个目录通常用户可写，见
> [docs/SECURITY_MODEL.md](docs/SECURITY_MODEL.md)。这一步需要你亲手选定一次。

源码构建还需要：Python 3.11+、Node.js 22、Rust `1.97.1` MSVC、Tauri CLI `2.11.4`，以及 Visual Studio C++ Build Tools 的“Desktop development with C++”工作负载。详细步骤见 [docs/BUILDING.md](docs/BUILDING.md)。

## 快速开始

```powershell
.\setup.ps1
```

仅以源码开发方式运行后端时，必须显式打开不安全开发模式；它仍只监听回环地址：

```powershell
$env:LUNARSHROUD_ALLOW_INSECURE_DEV = '1'
.\.venv\Scripts\python.exe backend\main.py
# 浏览器打开 http://127.0.0.1:17520
```

不要在共享机器、远程主机或生产环境使用该开发开关。桌面打包版由 Tauri 自动注入私有会话令牌，不需要这个变量。

## 测试

```powershell
.\.venv\Scripts\python.exe -m pytest --cov=backend --cov-config=.coveragerc --cov-report=term-missing --cov-fail-under=75
# 前端（2.0 起是 React 应用，位于 ui/；1.0 的 frontend/ 已在 2.0.0 删除）
Push-Location ui
npm ci
npm test                      # vitest 单元测试
npm run build                 # typecheck + vite build
npm run test:browser          # 核心路径、axe 可访问性与首屏性能（需先启动后端）
Pop-Location
cargo test --manifest-path src-tauri\Cargo.toml --locked
```

测试结果不在这里写死数字：唯一来源是 CI 的 `test` 作业（`.github/workflows/ci.yml`）
的运行输出，覆盖后端、前端单元、浏览器验收与 Rust；门禁始终是 **0 失败 +
覆盖率 ≥75%**。镜像文件数同理，只以 `python tools/check_release_mirror.py`
自己的输出为准。干净检出里没有 `study/` 下那几份预编译 llama.cpp 包，相关的
多后端用例会跳过，这是预期行为。

Rust 测试**必须把 `CARGO_TARGET_DIR` 指到仓库之外的短路径**（例如盘符根下的短目录）：
默认的 `src-tauri/target/` 下 `ring` 的 C 编译会因路径定位问题失败，与 MSVC 安装、
SDK 和源码均无关。CI 里同一条门禁通过 `--locked` 安装的工具链执行。

测试数量随回归测试增长，门禁始终是 **0 失败 + 覆盖率 ≥75%**，以实际运行为准。
测试不替代真实模型和长时间压力测试。

## 构建与部署

本项目**只有便携包一个发布通道**（NSIS 安装包通道已移除）。源码构建、PyInstaller、
前端内嵌、`CARGO_TARGET_DIR` 与 `/Brepro` 的完整顺序和要求见 [docs/BUILDING.md](docs/BUILDING.md)；
发布通道、下载校验与产物边界见 [docs/RELEASE.md](docs/RELEASE.md)。

不要在源码工作区复用旧的根目录 EXE。构建完成后用发布器生成匹配的启动器与侧车后端：

```powershell
.\tools\Publish-PortableRuntime.ps1 -Destination . -BackupDirectory .\tmp\portable-backups
```

## 项目结构

```text
backend/        FastAPI API、进程管理、存储和监控
ui/              React 19 + TypeScript 前端（构建产物 ui/dist 由 Tauri 嵌入）
src-tauri/      Tauri 主进程、会话握手和 Windows Job Object
backend/tests/  后端单元与 API 集成测试
ui/tests/       前端单元测试（vitest）与浏览器验收（Playwright）
docs/           架构、构建、发布与安全说明
```

文档导航见 [docs/README.md](docs/README.md)。

## 已知限制

- 仅支持并验证 Windows 10/11；macOS 和 Linux 尚未支持。
- 便携包未代码签名，Windows SmartScreen 可能提示未知发布者。
- 本项目**不提供安装包**（NSIS 通道已于 2026-11-05 移除）：只有便携包一种分发形式。自行 `cargo tauri build` 也不会产出安装包——`bundle.active` 已关闭。
- GPU 监控优先使用 NVML（`nvidia-ml-py`），库或驱动不可用时回退 `nvidia-smi`。
- 不同 llama.cpp 版本的参数可能变化，升级后应检查生成命令。
- llama.cpp 默认 `--cache-ram 8192` 会启用宿主侧提示词缓存。实测 4B 模型运行 10 分钟后 llama-server 内存从 5.2 GB 升至 11.4 GB 并平台化；这不是启动器泄漏。内存较小的机器请把 `--cache-ram` 调低或设为 0（代价是重复提示词不再复用）。
- 实例端口默认不设 API 密钥。Windows 回环端口不按用户隔离，共享机器上的其他本地进程可以直接调用模型；共享环境请在参数中设置 `api_key`。
- 实例端口范围（默认 9931–10031）由模型实例与知识库的嵌入/重排/OCR 服务**共用**：同时运行多个实例并建知识库索引时可能耗尽，表现为"端口范围内没有可用端口"；在设置里放宽范围即可。
- OpenVINO 构建的设备不走 `--device`，而是 `GGML_OPENVINO_DEVICE` 环境变量（启动器会自动翻译，一次只能选一个设备）；实测部分显卡上其 GPU 插件加载模型后会崩溃（0xC0000409），遇到就换 `OPENVINO0`（CPU）或改用 Vulkan/CUDA 构建。
- ROCm 构建在没有受支持 AMD 独显的机器上会**静默退回 CPU 推理**并照常启动（实测生成速度慢一个数量级）；启动器会在实例卡片上给出提示，但不会阻止启动。
- Windows 上总路径超过 260 个字符的模型/草稿/mmproj 无法被 llama.cpp 打开；启动前检查会报 `path_too_long`，请把文件移到更短的目录。
- llama.cpp v0.7.0：嵌入模型在**单槽位且未开启嵌入端点**时会触发上游断言而崩溃（`GGML_ASSERT(n_outputs_max ...)`）。勾选「启用嵌入端点」或把并行槽位设为 2 以上即可规避；启动器会把这条断言翻译成可行动的提示。
- Chat 默认使用原生模式；切到 WebUI 模式后会把 llama-server Web UI 嵌在沙箱 iframe 里（脚本、表单、同源），沙箱不含下载权限，因此 v0.7.0 模型管理器的下载功能请点工具栏的「在浏览器中打开」。
- 聊天与会话消息达到固定上限（500）时会**明确拒绝新建**，不会自动删除旧内容；请先导出或手动删除。启动历史仍按配置的 `history_max_records` 保留最近记录。
- 命令行备份/恢复工具要求应用与 `backend.exe` 均已关闭；备份清单统一为 UTF-8。应用内备份可在运行中通过 SQLite 快照完成。
- 恢复前会创建 `pre-restore-*` 快照；恢复中途失败时会自动把已替换的文件回滚到恢复前状态，并保留失败诊断，不会带着混合数据继续。
- 启动历史按 `history_max_records` 保留最近记录；超过上限会裁剪最旧诊断记录，不影响聊天记录。
- 4 小时真实模型 soak 在 `2.0.0`（2026-11-23）通过，`2.3.1` 未重做该测试；**8 小时长稳与多硬件矩阵仍未完成**，因此 `2.3.1` 不宣称"生产级稳定"。这两项是发布前明确披露的未验证项。
- **语音功能在 `2.3.1` 中不提供**：语音合成、声音克隆、聊天回复朗读、实时语音对话以及网关的语音合成接口均已撤下。若 llama.cpp 构建目录本身具备语音能力，集成包界面会将其如实标为「已识别、未接入」（`registered`）。

## 参与和许可

欢迎提交 issue 与 pull request。项目使用 [MIT License](LICENSE)，第三方说明见
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)，社区行为准则见
[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)。

**提交改动前请自行确认**：`python -m pytest backend/tests -q`、
`python -m ruff check backend tools`、`cd ui && npm run typecheck && npm test && npm run lint`
全部通过。涉及界面的改动还要跑 `cd ui && npm run build`。

安全漏洞请**不要**开公开 issue，按 [SECURITY.md](SECURITY.md) 的渠道私下报告。

## 致谢与来源

### AI 辅助开发

本项目的开发过程由 **DeepSeek-V4.1-Flash**（`deepseek-v4.1-flash-10-17`）作为编码代理全程辅助：缺陷定位、回归测试编写、文档整理与发布验证均有人机协作的环节。所有由辅助工具提出的结论都经过实际复现才被采纳——`CHANGELOG.md` 中标注"实测/measured"的条目，就是这条约定的产物。

代码本身不包含云端推理调用：运行时无账号、无遥测、不自动上报；默认只与回环后端和 `llama-server` 通信。联网搜索（默认开启、开箱可用）、`web_fetch`、用户配置的 MCP 服务器与可选的模型下载器是仅有的出站通道；只读的搜索/抓取默认静默并留痕，可在设置里改为逐次批准。

### 前端审美规范

界面的设计令牌、间距刻度、层级与配色规则参考了 **polishkit** 插件（v0.1.2，原仓库名为 frontend-aesthetics）：

<https://github.com/1LunarVeil/polishkit.git>

该插件提供的是**规范与方法**（令牌层先行、对比度门槛、视觉层级检查清单），不是运行时依赖，也不进入发布产物。具体实现见 `ui/src/styles/tokens.css` 与 [docs/DESIGN_2.0.md](docs/DESIGN_2.0.md)。

### 开源项目

感谢 [llama.cpp](https://github.com/ggml-org/llama.cpp)、[Tauri](https://tauri.app/) 和 [FastAPI](https://fastapi.tiangolo.com/) 社区。
