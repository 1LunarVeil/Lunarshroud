# LunarShroud

[简体中文](README.md) | **English**

LunarShroud is a **local AI workbench and model launcher for Windows**. It connects your own llama.cpp build and GGUF models to one desktop app, bringing native Chat, agent tools, a local knowledge base, web retrieval and an OpenAI-compatible API together in the same place. No account, no telemetry — model inference and data stay on your machine by default.

> Current version: `2.3.1`. Only the portable package is provided, and the artifacts are not code-signed. Download from [Releases](https://github.com/1LunarVeil/Lunarshroud/releases) and verify against the bundled `SHA256SUMS.txt`.

## What it does

### Models and inference

- **Bring your own llama.cpp build.** The launcher does not bundle or automatically download `llama-server.exe`; register a runtime or bind an integration package under Settings → System & engines. NVIDIA GPU metrics are optional.
- **Parameter editing and use-case recipes.** The parameter panel adapts to the actual local build and supports common flags, extra command-line arguments and per-model remembered settings. Recipes cover chat generation, embeddings, rerank, read-only tools and full agent use.
- **Model library.** GGUF capability probing, VRAM estimation and companion-file detection, plus optional `model.yaml` / `manifest.json` editing.
- **Multiple instances and observability.** Start, stop, restart and allocate ports for several instances; bounded live logs, CPU/memory/NVIDIA GPU monitoring, launch history and runtime diagnostics.

### Chat and agents

- **Native Chat.** Local conversations, streaming replies, stop/regenerate, message editing and branching, context usage, local text attachments, conversation search and Markdown export; the built-in WebUI remains available as a fallback.
- **Readable replies.** Thinking and tool calls fold into one run block; knowledge-base hits show document name and page, commands show arguments and output, and web results show title and host. Prose supports Markdown tables, KaTeX formulas, syntax highlighting and Mermaid diagrams, and every reply shows tokens, tok/s and elapsed time.
- **20 built-in tools** covering file reading/writing and search, shell-free commands, persistent memory notes and a read-only serial sub-agent. Optional MCP servers (stdio / SSE / streamableHttp) and local tool packs (`DATA_DIR/tools`) are configured by you.
- **Permissions and approval.** Writes and commands are bound by the authorized folder and four permission tiers; MCP calls are treated as highest-risk; read-only `web_search` / `web_fetch` run silently and are recorded by default, with per-call approval available in Settings. A failed agent run can continue from its saved record.
- **The composer is the control surface.** Four pills above the input (permission / tools / web search / knowledge base) control the current conversation. Chat presets (system prompt plus parameters) are applied and managed from the sidebar, common conversation settings live in the right inspector, and `Ctrl+K` opens the command palette.

### Knowledge, web and local API

- **Local knowledge base / RAG.** Text, HTML, PDF, DOCX and scanned PDFs (OCR) are indexed on this machine; a conversation can bind a knowledge base and receive page-level citations.
- **Web retrieval.** Keyless Bing web search by default, with Wikipedia, DuckDuckGo, self-hosted SearXNG, Tavily or a compatible JSON endpoint as alternatives. `web_fetch` reads the body of a given URL and refuses link-local and cloud-metadata addresses.
- **Local API gateway.** An OpenAI-compatible interface on its own port, with an on/off switch, port, Bearer key, origin allow-listing and exportable request logs.

### Data and desktop

- **17 settings sections** in four groups (Personal / Connections / Capabilities / Data & diagnostics) with a search box, covering appearance, shortcuts, ports, web search, tools and MCP, knowledge base, security, backup and diagnostics.
- **Local backup / restore** for config, chat presets, MCP configuration, tool packs, per-model defaults, history and chats, and knowledge-base index snapshots; SHA-256 verification, with automatic rollback and diagnostics when a restore fails.
- **Relocatable data directory.** A portable package keeps its data beside the extracted folder; Settings can copy it to another drive, and the port, close-to-tray setting and export folder follow the new location after restart.
- **Desktop integration.** System tray, optional close-to-tray, explicit quit, and an in-app Save as dialog for packaged exports that remembers the last folder and asks again before overwriting an existing file.

## Quick start

1. Download `LunarShroud-<version>-portable-x64.zip` from [Releases](https://github.com/1LunarVeil/Lunarshroud/releases), extract it to a fixed, writable folder, and run `LunarShroud.exe`.
2. Prepare `llama-server.exe` yourself (it is not bundled). Download a Windows package for your GPU from [llama.cpp Releases](https://github.com/ggml-org/llama.cpp/releases) and extract it to a fixed folder.

   | Hardware | Pick a file containing |
   |---|---|
   | NVIDIA | `bin-win-cuda12.x-x64` |
   | AMD discrete GPU (official ROCm list) | `bin-win-rocm-*-x64` |
   | Other AMD, including integrated | `bin-win-vulkan-x64` |
   | Intel integrated / Arc / NPU | `bin-win-openvino-*-x64` |
   | CPU only | `bin-win-cpu-x64` |

   NVIDIA also needs the CUDA runtime: install the CUDA Toolkit runtime component, or copy the release's `cudart64_*.dll` / `cublas64_*.dll` next to `llama-server.exe`.
3. Open Settings → System & engines and register `llama-server.exe` or bind the whole llama.cpp build directory. Then choose a GGUF model in the model library or parameter editor and launch it.

Requirements: Windows 10/11, WebView2 Runtime, plus your own `llama-server.exe` and GGUF models. Detailed first-run steps, GPU variants and common launch errors are in [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md).

### Running from source

Building from source needs Python 3.11+, Node.js 22, Rust `1.97.1` MSVC, Tauri CLI `2.11.4` and Visual Studio C++ Build Tools. See [docs/BUILDING.md](docs/BUILDING.md) for the full procedure. Initialize the development environment:

```powershell
.\setup.ps1
```

To run only the backend from source, explicitly enable development mode (loopback only):

```powershell
$env:LUNARSHROUD_ALLOW_INSECURE_DEV = '1'
.\.venv\Scripts\python.exe backend\main.py
# then open http://127.0.0.1:17520
```

Do not use that development switch on a shared machine or in production. The packaged build receives a private session token from the Tauri shell.

## Security and privacy

- No account, no telemetry and no automatic upload; by default the app talks only to the local backend and `llama-server`.
- The only outbound channels are web search (on by default, keyless Bing), `web_fetch`, MCP servers you configure, and the optional model downloader (off by default). Read-only retrieval runs silently and is fully recorded by default; Settings can require per-call approval.
- The management API listens on `127.0.0.1` only; packaged REST and WebSocket calls require a session token. The release build executes only the bundled backend inside its install directory.
- The local API gateway refuses to start without `api_server_key`; gateway and search keys are redacted from configuration responses and are not written to history or logs.
- Instance ports listen on loopback but have no `api_key` by default. Windows loopback ports are not isolated per user, so set `api_key` in the instance parameters on shared machines.

See [docs/SECURITY_MODEL.md](docs/SECURITY_MODEL.md) for the full threat model, and [SECURITY.md](SECURITY.md) for private vulnerability reporting.

## Documentation

| Topic | Read |
|---|---|
| Installation, first run and common errors | [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md) |
| Agent tools, permissions, MCP and approval | [docs/AGENT_WORKBENCH.md](docs/AGENT_WORKBENCH.md) |
| Knowledge base and RAG | [docs/KNOWLEDGE_BASE.md](docs/KNOWLEDGE_BASE.md), [docs/RAG.md](docs/RAG.md) |
| llama.cpp integration packages and build differences | [docs/LLAMA_CPP_INTEGRATION.md](docs/LLAMA_CPP_INTEGRATION.md) |
| Security model and trust boundaries | [docs/SECURITY_MODEL.md](docs/SECURITY_MODEL.md) |
| Building, testing and release verification | [docs/BUILDING.md](docs/BUILDING.md), [docs/RELEASE.md](docs/RELEASE.md) |
| Full documentation map | [docs/README.md](docs/README.md) |

## Known limitations

- Windows 10/11 only; macOS and Linux are not supported.
- The portable zip is the only distribution form — there is no installer. The artifacts are not code-signed, so Windows SmartScreen may warn about an unknown publisher.
- The 8-hour real-model soak and the multi-hardware matrix are not done, so `2.3.1` does not claim "production-grade stable".
- Voice features are not included in this version: speech synthesis, voice cloning, reply read-aloud, realtime voice conversation and gateway speech endpoints are all absent.
- Parameters, device enumeration and fallback behaviour vary between llama.cpp builds; re-check the generated command after upgrading. `--cache-ram` can use substantial host memory — lower it or set it to `0` on memory-constrained machines. Known OpenVINO and ROCm build differences are documented in [docs/LLAMA_CPP_INTEGRATION.md](docs/LLAMA_CPP_INTEGRATION.md) and [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md).
- The instance port range (default 9931–10031) is shared by model instances and the knowledge base's embedding, rerank and OCR services; running several instances while indexing can exhaust it — widen the range in Settings.
- Chats and conversation messages refuse new entries at their fixed caps instead of deleting old content. See [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md) for backup, restore and rollback behaviour.

## Contributing and license

Issues and pull requests are welcome. Before submitting a change, confirm these pass:

```powershell
.\.venv\Scripts\python.exe -m pytest backend/tests -q
.\.venv\Scripts\python.exe -m ruff check backend tools
Push-Location ui
npm run typecheck
npm test
npm run lint
npm run build   # for UI changes
Pop-Location
```

The Rust source lives in `src-tauri/` and can be tested with `cargo test --manifest-path src-tauri\Cargo.toml --locked`; pointing `CARGO_TARGET_DIR` at a short path outside the repository is recommended — see [docs/BUILDING.md](docs/BUILDING.md).

The project is under the [MIT License](LICENSE); third-party notices are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and the community code of conduct is [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

## Acknowledgements

Development used **DeepSeek-V4.1-Flash** as an AI coding agent; every conclusion was reproduced and tested before acceptance. Interface conventions follow **polishkit** (v0.1.2, <https://github.com/1LunarVeil/polishkit.git>), which provides design rules rather than a runtime dependency. Thanks to the [llama.cpp](https://github.com/ggml-org/llama.cpp), [Tauri](https://tauri.app/), [FastAPI](https://fastapi.tiangolo.com/) and [React](https://react.dev/) communities.
