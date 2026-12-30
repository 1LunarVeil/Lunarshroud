# LunarShroud

**简体中文** | [English](README.en.md)

LunarShroud 是一款面向 Windows 的**本地 AI 工作台兼模型启动器**。它把你自己的 llama.cpp 构建与 GGUF 模型接入一个桌面应用，并在同一处提供原生 Chat、Agent 工具、本地知识库、联网检索与 OpenAI 兼容 API。无账号、无遥测，模型推理与数据默认留在本机。

> 当前版本：`2.3.1`。仅提供免安装便携包，产物未做代码签名；请从 [Releases](https://github.com/1LunarVeil/Lunarshroud/releases) 下载，并使用随附的 `SHA256SUMS.txt` 校验。

## 功能概览

### 模型与推理

- **自带 llama.cpp 构建**：启动器不打包也不自动下载 `llama-server.exe`；在「系统与引擎」登记运行环境或绑定集成包后即可使用。NVIDIA GPU 指标为可选能力。
- **参数编辑与用途配方**：参数面板按本机构建的实际情况显示，支持常用参数、附加命令行参数与按模型记住设置；提供对话、嵌入、重排序、只读工具与 Agent 全能力等用途配方。
- **模型管理**：GGUF 能力探测、显存预估与配套文件识别，可选的 `model.yaml` / `manifest.json` 清单编辑。
- **多实例与可观测性**：多实例启动、停止、重启与端口分配；有界实时日志、CPU/内存/NVIDIA GPU 监控、启动历史与运行诊断。

### 对话与 Agent

- **原生 Chat**：本地会话、流式回复、停止/重新生成、消息编辑与分支、上下文占用、本地文本附件、会话搜索与 Markdown 导出；也可切回内置 WebUI。
- **清晰的回复呈现**：思考与工具调用折叠为运行块；知识库结果显示文件名与页码，命令显示参数与输出，联网结果显示标题与域名。正文支持 Markdown 表格、KaTeX 公式、代码高亮与 Mermaid 图表，每条回复附 tokens、tok/s 与耗时。
- **内置 20 个工具**：覆盖文件读写与检索、无 shell 命令、持久记忆笔记与只读串行子代理；另有可选的 MCP 服务器（stdio / SSE / streamableHttp）与本地工具包（`DATA_DIR/tools`）。
- **权限与审批**：写操作与命令受授权目录和四档权限约束；MCP 调用按最高风险处理；只读的 `web_search` / `web_fetch` 默认静默执行并记录，可在设置中改为逐次批准。失败的 Agent 运行可从已保存记录继续。
- **对话控制面**：输入框上方四个 pill（权限 / 工具 / 联网搜索 / 知识库）控制当前会话；聊天预设（系统提示词与参数）可在侧栏应用和管理，常用对话配置集中在右侧检查器；`Ctrl+K` 打开命令面板。

### 知识库、联网与本地 API

- **本地知识库 / RAG**：文本、HTML、PDF、DOCX 与扫描版 PDF（OCR）在本机建立索引；对话可绑定知识库，并获得带页码的引用。
- **联网检索**：默认使用免密钥的 Bing 网页搜索，也可选维基百科、DuckDuckGo、自建 SearXNG、Tavily 或兼容 JSON 端点；`web_fetch` 可读取指定 URL 的正文，并拒绝链路本地与云元数据地址。
- **本地 API 网关**：在独立端口提供 OpenAI 兼容接口，支持开关、端口、Bearer 密钥、跨域来源限制与请求日志导出。

### 数据与桌面

- **设置页十七个分类**：按「个人 / 连接 / 能力 / 数据与诊断」分组并支持搜索，覆盖外观、快捷键、端口、联网、工具与 MCP、知识库、安全、备份和诊断等。
- **本地备份 / 恢复**：覆盖配置、聊天预设、MCP 配置、工具包、模型默认值、历史与聊天，以及知识库索引快照；使用 SHA-256 校验，恢复失败会自动回滚并保留诊断。
- **数据目录可迁移**：便携包的数据默认放在解压目录旁；可在设置中复制到其他磁盘，重启后端口、关闭到托盘与导出目录随之生效。
- **桌面集成**：系统托盘、可选关闭到托盘、显式退出；打包版导出使用应用内「另存为」，记住上次目录并在覆盖已有文件前再次确认。

## 快速开始

1. 从 [Releases](https://github.com/1LunarVeil/Lunarshroud/releases) 下载 `LunarShroud-<版本>-portable-x64.zip`，解压到固定且可写的目录，运行 `LunarShroud.exe`。
2. 自行准备 `llama-server.exe`（项目不打包）：到 [llama.cpp Releases](https://github.com/ggml-org/llama.cpp/releases) 下载与你的 GPU 匹配的 Windows 包，解压到固定目录。

   | 硬件 | 选择文件名中含 |
   |---|---|
   | NVIDIA | `bin-win-cuda12.x-x64` |
   | AMD 独显（官方 ROCm 支持列表内） | `bin-win-rocm-*-x64` |
   | 其他 AMD（含核显） | `bin-win-vulkan-x64` |
   | Intel 核显 / Arc / NPU | `bin-win-openvino-*-x64` |
   | 仅 CPU | `bin-win-cpu-x64` |

   NVIDIA 还需要 CUDA 运行库：安装 CUDA Toolkit 运行组件，或把发布包附带的 `cudart64_*.dll` / `cublas64_*.dll` 放到 `llama-server.exe` 所在目录。
3. 打开「设置 → 系统与引擎」，登记 `llama-server.exe` 或绑定整个 llama.cpp 构建目录；随后在模型库或参数编辑器中选择 GGUF 模型并启动。

环境要求：Windows 10/11、WebView2 Runtime，以及你自己的 `llama-server.exe` 与 GGUF 模型。完整的新手步骤、GPU 变体说明与常见启动错误见 [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md)。

### 源码运行

从源码构建需要 Python 3.11+、Node.js 22、Rust `1.97.1` MSVC、Tauri CLI `2.11.4` 与 Visual Studio C++ Build Tools；完整步骤见 [docs/BUILDING.md](docs/BUILDING.md)。初始化开发环境：

```powershell
.\setup.ps1
```

仅以源码方式运行后端时，必须显式开启开发模式（只监听回环地址）：

```powershell
$env:LUNARSHROUD_ALLOW_INSECURE_DEV = '1'
.\.venv\Scripts\python.exe backend\main.py
# 浏览器打开 http://127.0.0.1:17520
```

不要在共享机器或生产环境使用该开发开关；打包版由 Tauri 注入私有会话令牌。

## 安全与隐私

- 无账号、无遥测、不自动上传；默认只与本机后端和 `llama-server` 通信。
- 出站通道只有：联网搜索（默认开启，Bing 免密钥）、`web_fetch`、你自行配置的 MCP 服务器，以及可选且默认关闭的模型下载器。只读检索默认静默并完整记录，可在设置中改为逐次批准。
- 管理 API 仅监听 `127.0.0.1`；打包版的 REST 与 WebSocket 均需会话令牌。发布版只执行安装目录中的捆绑后端。
- 本地 API 网关在未设置 `api_server_key` 时拒绝启动；网关与搜索密钥会在配置响应中脱敏，不写入历史或日志。
- 实例端口默认只监听回环但不设 `api_key`；Windows 回环端口不按用户隔离，共享机器请在实例参数中设置 `api_key`。

完整威胁模型见 [docs/SECURITY_MODEL.md](docs/SECURITY_MODEL.md)；漏洞请按 [SECURITY.md](SECURITY.md) 私下报告。

## 文档

| 想了解 | 阅读 |
|---|---|
| 安装、首次启动、常见错误 | [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md) |
| Agent 工具、权限、MCP 与审批 | [docs/AGENT_WORKBENCH.md](docs/AGENT_WORKBENCH.md) |
| 知识库与 RAG | [docs/KNOWLEDGE_BASE.md](docs/KNOWLEDGE_BASE.md)、[docs/RAG.md](docs/RAG.md) |
| llama.cpp 集成包、设备与构建差异 | [docs/LLAMA_CPP_INTEGRATION.md](docs/LLAMA_CPP_INTEGRATION.md) |
| 安全模型与信任边界 | [docs/SECURITY_MODEL.md](docs/SECURITY_MODEL.md) |
| 构建、测试与发布校验 | [docs/BUILDING.md](docs/BUILDING.md)、[docs/RELEASE.md](docs/RELEASE.md) |
| 全部文档导航 | [docs/README.md](docs/README.md) |

## 已知限制

- 仅支持并验证 Windows 10/11；macOS 与 Linux 尚未支持。
- 仅提供免安装便携包，不提供安装程序；产物未做代码签名，Windows SmartScreen 可能提示未知发布者。
- 8 小时真实模型长稳测试与多硬件矩阵尚未完成，因此 `2.3.1` 不宣称“生产级稳定”。
- 本版本不提供语音能力：语音合成、语音克隆、回复朗读、实时语音对话与网关语音接口均不包含。
- 不同 llama.cpp 构建的参数、设备枚举与回退行为可能不同，升级后请检查生成的命令。`--cache-ram` 会占用较多宿主内存，内存受限时请调低或设为 `0`；OpenVINO、ROCm 等构建的已知差异见 [docs/LLAMA_CPP_INTEGRATION.md](docs/LLAMA_CPP_INTEGRATION.md) 与 [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md)。
- 实例端口范围（默认 9931–10031）由模型实例与知识库的嵌入、重排、OCR 服务共用；同时运行多个实例并建立索引时可能耗尽，可在设置中放宽范围。
- 聊天与会话消息达到固定上限时会拒绝新增，而不会自动删除旧内容；备份、恢复与失败回滚的行为见 [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md)。

## 参与和许可

欢迎提交 issue 与 pull request。提交改动前请确认以下命令通过：

```powershell
.\.venv\Scripts\python.exe -m pytest backend/tests -q
.\.venv\Scripts\python.exe -m ruff check backend tools
Push-Location ui
npm run typecheck
npm test
npm run lint
npm run build   # 涉及界面时
Pop-Location
```

Rust 源码位于 `src-tauri/`，可用 `cargo test --manifest-path src-tauri\Cargo.toml --locked` 测试；建议把 `CARGO_TARGET_DIR` 指到仓库外的短路径，详见 [docs/BUILDING.md](docs/BUILDING.md)。

项目使用 [MIT License](LICENSE)；第三方说明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)，社区行为准则见 [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)。

## 致谢

开发过程中使用 **DeepSeek-V4.1-Flash** 作为编码代理辅助，所有结论均经过复现与测试验证。界面规范参考 **polishkit**（v0.1.2，<https://github.com/1LunarVeil/polishkit.git>），该插件提供设计规范而非运行时依赖。感谢 [llama.cpp](https://github.com/ggml-org/llama.cpp)、[Tauri](https://tauri.app/)、[FastAPI](https://fastapi.tiangolo.com/) 与 [React](https://react.dev/) 社区。
