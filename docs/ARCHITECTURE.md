# Architecture

LunarShroud is an **all-in-one AI workbench and local model launcher**
(AI 全能工作台兼本地模型启动器): chat, agent tools, knowledge/RAG and the
llama.cpp launcher live in one process pair (Tauri shell + FastAPI backend) and
share the same loopback-only, token-authenticated, approval-gated surface. The
component map below names where each capability lives.

## Component map

```text
Tauri desktop shell (src-tauri/)
  -> creates a per-generation session ID + token, owns the backend Job Object
  -> starts only the bundled backend in packaged builds
  -> supervises the backend: crash -> close that generation's Job Object
     (reclaiming llama-server children) -> restart with a NEW session ID/token
  -> app tray (Show/Quit) and optional close-to-tray
  -> exposes only the verified session plus file/directory dialogs to the webview

FastAPI management backend (backend/)
  -> authenticates management REST/WebSocket traffic
  -> ProcessManager starts and stops llama-server process trees
  -> integration packages (core/llama_package.py, api/packages.py): a llama.cpp
     build output directory is inventoried as one unit and reported with its
     gaps; binding registers the package's own llama-server.exe through the
     runtime registry, so there is still one launch path
  -> the tool executor (core/llama_tools.py) runs one package tool,
     llama-fit-params.exe, for the parameter editor's memory-fit preview: a
     closed table, list argv, no shell, bounded output and time
  -> probes `llama-server --help` and GGUF headers (both cached per file
     identity) so parameters, defaults, and speculative-decoding options
     adapt to the selected build and model instead of a hardcoded snapshot
  -> writes instance lifecycle transitions to the rotating backend file log
  -> bounded history/log/config/model-scan services persist local state
  -> local Chat SQLite store, SSE proxy, text attachments and search
  -> agent tool execution: built-in tools inside one authorized folder
     (core/agent_declarations.py + core/agent_tools.py), MCP servers
     (core/mcp_registry.py / core/mcp_client.py / core/mcp_tools.py) and local
     tool packs (core/tools_dir.py) merge into the same declarations and the
     same approval machinery — no channel gets its own guards. The static
     catalogue holds **20 tools** (including the read-only `sub_agent`);
     `web_search` / `web_fetch` join it when the
     egress gate is open, and `mcp_resource_list` / `mcp_resource_read` join it
     when `mcp_enabled` is on and at least one server is bound.
  -> computer use: policy in core/computer_use.py, Win32 driver in
     core/computer_use_win32.py via ctypes (GDI capture + SendInput). Off by
     default, allow-list plus a blocked list, and a pointer-corner escape check
     before every injection. It is deliberately not a Rust command.
  -> GET /api/tools/catalog (api/tools.py) serves the unified tool catalogue;
     the GET is cache-only by contract — zero spawns, zero network
  -> the local API server (api/gateway.py) is a **second FastAPI app** on its
     own loopback port with its own Bearer key: OpenAI-compatible
     `/v1/chat/completions`, `/v1/responses`, `/v1/messages`, `/v1/embeddings`
     and three token-count routes (no speech synthesis route). Responses/Messages convert
     into the one chat data plane and stream each protocol's own event
     vocabulary. `core/model_residency.py` loads a named model on demand (LRU
     eviction, idle unload, a VRAM pre-check that refuses instead of OOM-ing),
     and only ever stops instances it started itself
  -> network egress is explicit, not accidental: web_search / web_fetch
     (core/web_search.py, core/web_fetch.py; one shared gate, read-only calls silent and
     recorded by default, per-call approval behind `web_tools_auto_approve`),
     MCP HTTP/SSE/streamableHttp transports (loopback by default, remote opt-in),
     and the optional model downloader (core/model_download.py; off unless the
     user enables it and supplies a source). run_command and tool packs can start
     local programs that use the network themselves — that is a child-process
     capability bounded by approval, not a launcher HTTP client.
     **No inference-engine registry** (removed 2026-12-07): the launcher talks to
     no inference server other than the `llama-server` it starts itself.
  -> local user-data backups and delayed restore under DATA_DIR/backups

React frontend (ui/; build output ui/dist)
  -> authenticated API and WebSocket client
  -> reacquires the session after a supervised backend restart
  -> reconnects WebSockets with exponential backoff; bounded polling/rendering
  -> native streaming Chat with Markdown, attachments, prompts and search
  -> Tools page (features/tools/ToolsPage.tsx) renders the built-in tool grid,
     MCP server management and the tool directory from one catalog reply
  -> composer pills (components/chat/ComposerPills.tsx) expose per-conversation
     capability toggles through the same conversation-params path the inspector
     uses; the live status strip (components/chat/ToolActivityStrip.tsx)
     announces in-flight tool calls via aria-live
  -> safe output display; WebUI only as a sandboxed fallback

llama-server.exe (user selected, or the one of a bound integration package)
  -> model inference service, controlled through validated argv only

Inference
  -> llama.cpp is the **only** inference path (product narrowing, 2026-12-07):
     the launcher spawns `llama-server` and owns its process tree, argv, port,
     logs and health. There is no engine registry, no `launch: "remote"`, and no
     per-conversation `engine_id`; see docs/ENGINES.md.
  -> two other children are started from a package, both short-lived: the
     package's own `llama-server.exe --version` while a directory is detected,
     and `llama-fit-params.exe` for the fit preview. `llama.exe` is never started.
  -> voice is not provided in 2.3.1: no microphone/transcription path, no speech
     synthesis, no voice cloning, no read-aloud and no realtime voice route.
     Both external-engine names and the withdrawn native TTS wiring stay removed.
  -> one Agent runtime per pane. The native loop carries multi-turn tool calls,
     four-tier approval, incremental streaming, reattachment after reload and a
     readable message when the model service dies. Plans are persisted in
     `chats.db` (`agent_runs.plan_json`), so a run can resume them. The second
     runtime was deleted because two transcripts with different runtimes in one
     pane produce two failure modes and no way to tell which one answered.
```

The Tauri process creates a random session ID and token, launches the bundled FastAPI backend, waits for a matching readiness response, and owns the backend process through a Windows Job Object. A supervisor thread rotates both the session ID and token when it restarts a crashed backend; `get_backend_session` only publishes the new token after the HMAC readiness check succeeds, and the frontend reacquires it before reconnecting. Launcher-side restart events are appended to `%APPDATA%/LunarShroud/logs/launcher.log`.

FastAPI validates requests and delegates llama-server lifecycle work to `ProcessManager`. Each instance stores bounded metadata and logs, uses argv with `shell=False`, reserves its port during startup, and is terminated as a process tree. SQLite stores redacted launch history and the local Chat transcript and attachments; JSON configuration and backups use atomic replacement or verified snapshots as appropriate.

Command construction never trusts a snapshot: `core/server_probe.py` parses the selected llama-server's own `--help`/`--version` output (cached by path, mtime and size), `core/gguf_probe.py` reads GGUF headers for model capabilities, and `core/capabilities.py` merges both into per-parameter support flags, upstream value lists, and default-omission decisions. Probing results are served read-only from cache on hot paths; a cold cache is warmed in a background thread and degrades gracefully.

This design is what makes non-official llama.cpp builds work without a per-fork compatibility matrix. Measured against a vendor fork shipped to run one specific model family: the fork parsed cleanly (408 options, `complete`, version and commit read correctly), flag support was resolved correctly including a real divergence from upstream (`--mmap` still present but deprecated in the fork, removed outright in the upstream build the same machine had), and the fork's custom-format model header was read with full geometry at `kv_source=declared`. The launcher emitted no flag the fork rejected.

What that does **not** cover is the readiness contract: the launcher decides "started" solely from `GET /health == 200`. Any build that serves a different health semantic, or binds differently than the probe assumes, will look like a startup timeout here. Probe attempts are recorded on the instance and included in the timeout message precisely so that class of mismatch is diagnosable rather than guessed at.

The frontend is a React 19 + TypeScript single-page app (`ui/src`, built by Vite into `ui/dist`). It uses bounded polling and rendering, validates chat URLs, and treats backend-provided text as untrusted. Native Chat calls `/api/chats*` and the backend SSE proxy; its search scans titles/messages/attachments locally, and attachments are read in the webview via the File API, never uploaded. Tauri exposes only dialog and backend-session commands to the main window.

## Ownership boundaries

- `src-tauri/` owns desktop lifecycle, trusted packaged-backend selection, and
  Windows Job Object cleanup.
- `backend/` owns API contracts, lifecycle state, persistence, and command
  construction; it must not expose secrets in stored or displayed values.
- `ui/` owns presentation only; it must not turn backend-provided text
  into HTML or bypass the session-authentication contract.
- `data/` (config, history, chats/attachments, model-defaults, runtime profiles,
  package manifests, backups) belongs to the
  local user/runtime and is not source or a release input. `github/` is a
  separate curated source mirror.

For data-directory placement rules see [SECURITY_MODEL.md](SECURITY_MODEL.md)
and `config._frozen_data_dir()`, which probes each candidate for real
writability instead of trusting `%APPDATA%`.
