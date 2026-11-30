# LunarShroud

[简体中文](README.md) | **English**

LunarShroud is an **all-in-one AI workbench and local model launcher for
Windows** (AI 全能工作台兼本地模型启动器), with full agent and AI chatbot
capabilities: bring your own llama.cpp build and GGUF models. No account, no
network access, all data stays on the machine. Built with Tauri, FastAPI and
React 19 + TypeScript. It ships a native streaming Chat, an agent workbench
with per-call approval (16 built-in tools, MCP servers and local tool packs),
a composer that doubles as the per-conversation capability control surface
(tools / web search / knowledge base pills, plus a tool-permission dial), parameter editing
(including "remember settings for this model"), multi-instance management, live logs, resource monitoring, launch
history, a local knowledge base / RAG, a local OpenAI-compatible API server,
external engines (vLLM / SGLang), local backup and a tray lifecycle.

> Current version: `2.1.1`. The **only release channel is the portable zip**
> (`LunarShroud-2.1.1-portable-x64.zip`, unzip and run); no installer ships, and
> none is built. Artifacts are **not code-signed**; verify the SHA-256 from
> the release page before running. See [docs/RELEASE.md](docs/RELEASE.md).
>
> Positioning: `2.1.1` means **feature-complete and usable daily**, not an
> unqualified "production-grade stable". The **8-hour soak and the
> multi-hardware matrix are not done** (a 4-hour real-model soak passed), and
> the unsigned package still triggers SmartScreen's unknown-publisher prompt.
> Both are disclosed limits — see "Known limitations" below.

## Highlights

- **Visual editing of llama-server parameters.** The panel shows the common set
  and adapts to **your local build** — the `--help` probe is authoritative, not
  a hard-coded list. Long-tail flags go through "additional command-line
  arguments".
- **One-click "use case" recipes:** chat generation / embeddings / rerank /
  read-only tools / full agent. They write intent, not tuning numbers.
- **Local knowledge base / RAG.** Text, HTML, PDF, DOCX and scanned PDFs
  (GLM-OCR) are indexed on this machine. Chat can select a base and answers
  carry page citations. See [docs/RAG.md](docs/RAG.md) and
  [docs/KNOWLEDGE_BASE.md](docs/KNOWLEDGE_BASE.md).
- **RAG building blocks included:** `/v1/embeddings`, `/rerank`, prompt caching,
  built-in tools and MCP.
- **Multi-instance** start, stop, restart, port allocation and status monitoring.
- **Bounded live logs** with search, filtering and download.
- **CPU, memory and NVIDIA GPU monitoring.**
- **Model library:** GGUF capability probing (native context, MTP, mmproj), VRAM
  estimation, companion-file detection, and an optional `model.yaml` /
  `manifest.json` editor.
- **Presets:** import, export, clone, compare, and launch history.
- **Native Chat:** local conversations (`chats.db`), SSE streaming,
  stop/regenerate, message editing and branching, context usage, local text
  attachments, conversation search, Markdown export; the WebUI
  is available as a fallback.
- **One-click stop** next to the model capsule in the title bar — no need to
  switch to the dashboard.
- **Local API gateway:** an OpenAI-compatible server on its own port with an
  on/off switch, port and Bearer key, origin allow-listing, and live request
  logs you can export.
- **17 settings sections**, in four groups with a search box: **Personal**
  (Profile / General / Appearance / Chat / Voice / Shortcuts), **Connections** (Local API
  server / Server & ports / System & engines), **Capabilities** (Knowledge base /
  Scheduled tasks / Usage), **Data & diagnostics** (Security / Data / Developer /
  About). System & engines covers live CPU/memory/VRAM and data-directory size,
  llama-server runtime registration and probing, and the external engine
  registry.
- **Chat inspector** on the right: instance, knowledge base, system prompt,
  thinking mode, sampling, tool folder (also authorizable from the composer's tools
  icon), plus per-conversation web search and memory toggles.
- **Per-message statistics:** tokens · tok/s · elapsed under every reply.
- **Web search, usable out of the box.** A built-in provider catalogue: Wikipedia
  by default (no key, no endpoint — it searches on a fresh install), plus
  DuckDuckGo, your own SearXNG, Tavily (API key) and any compatible JSON endpoint.
  The in-app switch is yours; every call is approved individually and the card
  shows the query. Remote providers honour the system proxy (a browser that works
  means search works), while a user-supplied loopback endpoint bypasses it.
  `web_fetch` reads one URL's text under the same gate and refuses link-local /
  cloud-metadata addresses.
- **Agent tools + MCP + tool packs.** 16 built-in tools (file read/write,
  directory search, shell-free commands, persistent memory notes) all resolve
  inside the authorized folder; MCP servers (stdio / SSE / streamableHttp) and
  the local tool directory (`DATA_DIR/tools`) are off by default and configured
  entirely by you; MCP calls always grade as highest-risk and ask every time.
  See [docs/AGENT_WORKBENCH.md](docs/AGENT_WORKBENCH.md).
- **The composer is the control surface.** Three pills above the chat input
  (tools / web search / knowledge base) plus a tool-permission dial manage what
  this conversation may reach — the same conversation record the inspector
  writes. The tools pill also owns the authorized-folder picker, next to the
  filesystem tools it unlocks. A live status strip reports in-flight tool calls,
  and approval cards offer "always allow this tool for this session" (static
  built-ins only).
- **Local backup / restore** for config, per-model defaults, history and chats
  (attachments included): SHA-256 manifest, restore applied on next startup.
- **Relocatable data directory:** a portable package keeps data beside the
  extracted folder, and the move tool copies to another drive (the old folder is
  kept; deleting the pointer rolls back).
- **Tray icon**, optional close-to-tray, explicit quit, and a Ctrl+K command
  palette.

## Stability and security boundaries

- Blocking process, disk and GPU work runs on a thread pool; logs, history,
  scans, request bodies and frontend DOM all have explicit bounds.
- A Windows Job Object manages the backend and `llama-server` subtrees, so the
  launcher exiting or crashing reclaims them.
- The packaged build generates its session token with the OS secure RNG.
  REST and WebSocket both require authentication; the management API listens on
  `127.0.0.1` only.
- The released build executes only the bundled backend inside its install
  directory — it never falls back to Python or other programs found in the
  working directory or `PATH`.
- Model paths and static file paths are normalized and checked against directory
  boundaries; config and per-model defaults are written atomically.
- API keys are never written to history, logs or API responses. Because
  `llama-server` takes command-line arguments, a runtime key can still be seen
  by other users with the same privileges via the process command line.

Full threat model: [docs/SECURITY_MODEL.md](docs/SECURITY_MODEL.md). Vulnerability
reporting: [SECURITY.md](SECURITY.md).

## Requirements

Running the prebuilt version: Windows 10/11, WebView2 Runtime, and a
`llama-server.exe` plus GGUF models you supply yourself. An NVIDIA GPU is only
needed for GPU metrics.

### First launch: get llama-server

> Full newcomer steps, common mistakes and a launch-failure troubleshooting
> table are in [docs/GETTING_STARTED.md](docs/GETTING_STARTED.md). The in-app
> "Getting started" page reads your current configuration and produces a
> dynamic checklist.

This project **does not bundle** `llama-server.exe` (it is a separate llama.cpp
artifact and comes in per-GPU variants), so one step remains after installing
the launcher:

1. Open the llama.cpp releases page
   <https://github.com/ggml-org/llama.cpp/releases> and download the latest
   Windows package for your GPU:

   | Your GPU | Pick a file containing |
   |---|---|
   | NVIDIA (RTX 30/40/50 etc.) | `bin-win-cuda12.x-x64` (recommended, see step 3) |
   | AMD discrete, on the official ROCm list (RX 6000/7000 etc.) | `bin-win-rocm-*-x64` |
   | Other AMD, including integrated | `bin-win-vulkan-x64` |
   | Intel integrated / Arc / NPU | `bin-win-openvino-*-x64` |
   | CPU only | `bin-win-cpu-x64` |

   The ROCm package only works for GPUs on AMD's official support list
   (gfx9/gfx10). Integrated GPUs and unlisted models show an empty
   `--list-devices`; use the Vulkan package instead. The OpenVINO package uses
   Intel's CPU/GPU plugin and device names start with `OPENVINO` (the CPU device
   is usually listed first). After registering a build, the "Runtimes" page
   shows the devices it **actually enumerates on this machine**; the parameter
   panel's "compute device" (`--device`) takes names from that list.

2. Extract to a **fixed location** (e.g. `D:\llama`); it contains
   `llama-server.exe`.
3. With NVIDIA you need the CUDA runtime: install the CUDA Toolkit runtime
   component from NVIDIA, or copy the `cudart64_*.dll` / `cublas64_*.dll` that
   came with the release next to `llama-server.exe`.
4. Start LunarShroud → Settings → "llama-server path" → select the exe you just
   extracted.

> The launcher **deliberately ships no default** for this path. A default would
> mean executing "whatever file happens to carry that name in some install
> directory" on every start — and that directory is usually user-writable. See
> `docs/SECURITY_MODEL.md`. The cost is the one step above.

Building from source additionally needs Python 3.11+, Node.js 22, Rust `1.97.1`
MSVC, Tauri CLI `2.11.4`, and Visual Studio C++ Build Tools with the "Desktop
development with C++" workload. Details: [docs/BUILDING.md](docs/BUILDING.md).

## Quick start

```powershell
.\setup.ps1
```

To run only the backend as a source-mode development server you must explicitly
enable insecure dev mode; it still listens on loopback only:

```powershell
$env:LUNARSHROUD_ALLOW_INSECURE_DEV = '1'
.\.venv\Scripts\python.exe backend\main.py
# then open http://127.0.0.1:17520
```

Do not use that switch on a shared machine, a remote host or in production. The
desktop package has the Tauri shell inject a private session token and does not
need it.

## Testing

```powershell
.\.venv\Scripts\python.exe -m pytest --cov=backend --cov-config=.coveragerc --cov-report=term-missing --cov-fail-under=75
# Frontend (a React app under ui/ since 2.0; the 1.0 frontend/ tree was deleted in 2.0.0)
Push-Location ui
npm ci
npm test                      # vitest unit tests
npm run build                 # typecheck + vite build
npm run test:browser          # core paths, axe accessibility, first paint (backend must be running)
Pop-Location
cargo test --manifest-path src-tauri\Cargo.toml --locked
```

Baseline at the 2026-11-05 working tree: **929 Python tests (928 passed, 1
skipped)**, 117 frontend unit tests, all JavaScript syntax checks passing, and
**84.75%** product-code coverage (gate ≥ 75%). A clean checkout has no
prebuilt llama.cpp packages under `study/`, so the 6 multi-backend cases that
need them skip (**922 passed, 7 skipped**); that is expected. The Rust suite is
**23 passed,
0 failed**, but `CARGO_TARGET_DIR` must point at a short path outside the
repository: under the default `src-tauri/target/` the `ring` C compile fails on
a path-location issue, unrelated to the MSVC install, the SDK or the source.
Test counts grow with regressions — the gate is always **0 failures + coverage
≥ 75%**, measured by actually running it. Tests do not replace real-model and
long-duration stress runs.

## Building the portable package

There is **one** distribution channel: the portable zip. The NSIS installer
channel was removed on 2026-11-05 (see [docs/RELEASE.md](docs/RELEASE.md) and
[AGENTS.md](AGENTS.md) §4).

```powershell
# Fixed build metadata: otherwise two consecutive PyInstaller builds differ.
$env:SOURCE_DATE_EPOCH = '1790000000'
$env:PYTHONHASHSEED = '0'
Set-Location backend
..\.venv\Scripts\python.exe -m PyInstaller backend.spec --clean -y
Set-Location ..\src-tauri
# Remap the local cargo registry path (it contains the build machine's user
# name) to a neutral prefix so the public artifact carries no builder identity.
# This RUSTFLAGS is required on every release build.
$env:RUSTFLAGS = "--remap-path-prefix=$env:USERPROFILE\.cargo\registry\src=cargo-registry"
# --no-bundle: produce only the launcher binary, no installer of any kind.
cargo tauri build --ci --no-bundle -- --locked
```

The artifact is `src-tauri/target/release/lunarshroud.exe`. Packaging it into a
zip and producing the checksum file is covered in
[docs/RELEASE.md](docs/RELEASE.md).

To run inside the build workspace, do not reuse an old root-launcher EXE. After
building, use the publisher to produce a matching launcher/sidecar pair and
update the desktop shortcut:

```powershell
.\tools\Publish-PortableRuntime.ps1 -Destination . -BackupDirectory .\tmp\portable-backups
```

## Project layout

```text
backend/        FastAPI API, process management, storage and monitoring
ui/             React 19 + TypeScript frontend (build output ui/dist is embedded by Tauri)
src-tauri/      Tauri main process, session handshake and Windows Job Object
backend/tests/  Backend unit and API integration tests
ui/tests/       Frontend unit tests (vitest) and browser acceptance (Playwright)
docs/           Architecture, build, release and security notes
```

Documentation map: [docs/README.md](docs/README.md).

## Known limitations

- Windows 10/11 only; macOS and Linux are not supported.
- The portable package is not code-signed; Windows SmartScreen may warn about an
  unknown publisher.
- **No installer is provided.** The NSIS channel was removed on 2026-11-05, so
  the portable zip is the only distribution form. `cargo tauri build` will not
  produce one either: `bundle.active` is off.
- GPU monitoring prefers NVML (`nvidia-ml-py`) and falls back to `nvidia-smi`
  when the library or driver is unavailable.
- llama.cpp parameters change between versions; re-check the generated command
  after an upgrade.
- llama.cpp's default `--cache-ram 8192` enables host-side prompt caching.
  Measured: a 4B model grew llama-server RSS from 5.2 GB to 11.4 GB over 10
  minutes before plateauing. This is not a launcher leak. On smaller machines
  lower `--cache-ram` or set it to 0 (at the cost of prompt reuse).
- Instance ports have no API key by default. Windows loopback ports are not
  isolated per user, so other local processes on a shared machine can call the
  model directly; set `api_key` in the parameters on shared machines.
- The instance port range (default 8080–8090, 11 ports) is **shared** between
  model instances and the knowledge base's embedding/rerank/OCR services:
  running several instances while indexing can exhaust it ("no available port in
  range"); widen the range in Settings.
- OpenVINO builds do not use `--device` but the `GGML_OPENVINO_DEVICE`
  environment variable (the launcher translates automatically; one device at a
  time). Measured: on some GPUs its GPU plugin crashes after loading a model
  (0xC0000409) — switch to `OPENVINO0` (CPU) or use a Vulkan/CUDA build.
- ROCm builds on machines without a supported AMD discrete GPU **silently fall
  back to CPU** and still start (measured an order of magnitude slower); the
  launcher shows a warning on the instance card but does not block the launch.
- On Windows, model/draft/mmproj paths whose total length exceeds 260 characters
  cannot be opened by llama.cpp; the pre-launch check reports `path_too_long` —
  move the files to a shorter directory.
- llama.cpp v0.7.0: an embedding model in **single-slot mode with the embedding
  endpoint disabled** trips an upstream assertion and crashes
  (`GGML_ASSERT(n_outputs_max ...)`). Enable the embedding endpoint or set
  parallel slots to 2 or more; the launcher translates that assertion into an
  actionable hint.
- Chat defaults to native mode. WebUI mode embeds the llama-server Web UI in a
  sandboxed iframe (scripts, forms, same-origin); the sandbox has no download
  permission, so for v0.7.0's model-manager downloads use the toolbar's "open in
  browser".
- Chats and messages per conversation **refuse new writes**
  at their fixed cap (500) rather than deleting old content; export or delete
  manually. Launch history still keeps the most recent records per
  `history_max_records`.
- The command-line backup/restore tools require the app and `backend.exe` to be
  closed; the backup manifest is UTF-8. In-app backup can run while the app is
  open via SQLite snapshots.
- A `pre-restore-*` snapshot is taken before restoring; if the restore itself
  fails, this version requires manual recovery from that snapshot — automatic
  rollback is not implemented.
- Launch history keeps the most recent records per `history_max_records`;
  exceeding it trims the oldest diagnostic records without touching chats.
- A 4-hour real-model soak passed; the **8-hour soak and the multi-hardware
  matrix are not done**, so `2.1.1` does not claim "production-grade stable".
  Both are disclosed before release.

## Contributing and license

Read [CONTRIBUTING.md](CONTRIBUTING.md) and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)
before submitting changes. The project is under the [MIT License](LICENSE);
third-party notices are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

The dependency security baseline is in [DEPENDENCY_AUDIT.md](DEPENDENCY_AUDIT.md).

## Acknowledgements and provenance

### AI-assisted development

Development of this project was assisted end to end by an AI coding agent,
**DeepSeek-V4.1-Flash** (`deepseek-v4.1-flash-10-17`): defect localization,
regression-test authoring, documentation consolidation and release verification
all involved human–agent collaboration. Every conclusion the agent proposed was
reproduced before being accepted — that rule is written down in `AGENTS.md` §6
("verification discipline"), and it is why `CHANGELOG.md` marks entries as
*measured*.

The code itself makes no networked inference calls at runtime: no account, no
telemetry, no network access.

### Frontend aesthetics

The design tokens, spacing scale, hierarchy and contrast rules follow the
**polishkit** plugin (v0.1.2, formerly `frontend-aesthetics`):

<https://github.com/1LunarVeil/polishkit.git>

That plugin supplies **rules and method** (tokens first, contrast thresholds, a
visual-hierarchy checklist), not a runtime dependency, and it is not part of the
shipped artifacts. The concrete implementation is in `ui/src/styles/tokens.css`
and [docs/DESIGN_2.0.md](docs/DESIGN_2.0.md).

### Open source

Thanks to the [llama.cpp](https://github.com/ggml-org/llama.cpp),
[Tauri](https://tauri.app/) and [FastAPI](https://fastapi.tiangolo.com/)
communities.
