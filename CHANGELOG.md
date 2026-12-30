# Changelog

Notable changes follow the [Keep a Changelog](https://keepachangelog.com/) structure.

## [2.3.1] - 2026-12-30

### Fixed — real-device round: search reliability, risk-tiered consent, refresh prefix and path picker

* **Web search returns general web results out of the box.** The default keyless
  provider is now Bing's RSS endpoint (`bing`), with Wikipedia/DuckDuckGo/SearXNG/
  Tavily/custom still selectable. The old shipped `wikipedia` default is migrated
  once (marker 4) so existing configs stop returning empty results for news and
  release queries; a later explicit choice of Wikipedia is kept. Zero-result
  searches now include a next-step hint for the model, and the tool description
  encourages multiple focused searches and `web_fetch` follow-ups. A real 2026-12-30
  probe returned 5 results for each of five Chinese/English queries through the
  normal executor.
* **Risk-tiered tool consent.** Read-only `web_search` / `web_fetch` run silently
  and are recorded as normal tool events by default (`web_tools_auto_approve`),
  eliminating approval fatigue on multi-search questions. Writes, commands,
  sub-agents and MCP keep the four-tier approval model and all path,
  environment, shell and link-local guards; MCP `disabled_auto_approve_tools` is
  unchanged. Turning the new Settings switch off restores per-call approval at every
  tier and refuses session/conversation shortcuts. The tool catalogue, settings
  copy, provider list and frontend mirror follow the same switch.
* **Refresh keeps in-flight streamed text.** Run summaries and snapshots carry the
  current unfinished assistant turn's `partial_content` / `partial_reasoning`; a
  reloaded page seeds its buffers from them before resuming at `last_seq`, and the
  final assistant message clears them so a persisted row is never duplicated.
* **No browser `window.prompt` fallback for paths.** Outside Tauri the path picker
  returns `null` and leaves the existing inline field editable; the stale fallback
  and its docstring are gone. The browser `data-location` picker and the packaged
  native dialog are unchanged.

### Fixed — release blockers: public-checkout test guards and pypdf advisory

* **Public CI is green again.** Eight contract tests read internal-only
  collaboration documents that the public mirror deliberately excludes. The
  two that also guard code (pi removal, tool counts) now run their
  code/public-document checks in both trees; the six that only describe the
  internal documents skip when the checkout has neither the top-level agent
  contract nor the internal mirror directory. The private tree still fails on
  a missing or mismatched document instead of skipping.
* **pypdf 7.2.0 (from 6.21.4).** `pip-audit` reported CVE-2026-150312 in
  pypdf 6.21.4, which the knowledge base uses to parse user-supplied PDFs;
  7.2.0 is the lowest fixed release. Both hash locks carry the 7.2.0 wheel
  digest, and the PDF extraction tests pass on it.
* **Browser acceptance gate is green again.** The settings/params browser spec
  (and the two environment-gated specs sharing the same command-palette helper)
  now target the command-palette input through its existing
  `aria-controls="command-list"` attribute instead of the generic `combobox`
  role, which also matches the chat-preset `<select>` in the sidebar. The full
  browser suite passes locally against an isolated real backend.
* **Rust lint gate is green again.** Clippy 1.97 flagged single-element slice
  clones in the save-dialog tests and five lints in the Rust library (two
  test-only helpers now `#[cfg(test)]`, an unneeded return, a manual char
  comparison and `%` → `is_multiple_of`). Behaviour is unchanged;
  `cargo clippy --all-targets -- -D warnings` and `cargo test --lib` pass.
* **Release packaging works on GitHub-hosted runners again.** The builder
  identity scan flagged the hosted runner's own public values: the workspace
  name equals the product name (present in LICENSE, README and the launcher)
  and third-party `.pyd` files embed the `runneradmin` home path. The scan now
  skips only when `RUNNER_ENVIRONMENT=github-hosted`; local and self-hosted
  builds still fail closed. Non-ASCII failure text no longer crashes a cp1252
  console while reporting a hit.
* **The packaged backend starts on non-UTF-8 Windows locales.** The Chinese
  startup print in `api/lifecycle.py` wrote to a redirected cp1252 stdout on an
  English-locale Windows; lifespan raised UnicodeEncodeError and `backend.exe`
  exited with code 3 before readiness. `backend/main.py` now reconfigures
  stdout/stderr to UTF-8 at import, and the launcher passes `PYTHONUTF8=1` /
  `PYTHONIOENCODING=utf-8` to both backend spawn paths.
* **Portable smoke failures now explain themselves.** The launcher's backend
  readiness window is 90s (was 30s), startup failures/timeouts are written to
  `launcher.log` before the error dialog, and `verify_portable_smoke.py` waits
  up to 120s, reports a launcher startup error as soon as it appears, and
  includes all four launcher/backend logs in its failure summary. Its JSON
  output no longer crashes a cp1252 console, and the release smoke step sets
  `PYTHONUTF8=1`. The rebuilt portable zip passes the smoke test locally.

### Documentation

* **Both READMEs are now product introductions.** They lead with positioning,
  grouped capabilities, quick start, security and privacy, a documentation map
  and known limits; release history and decision logs stay in CHANGELOG and the
  detailed guides.

### Fixed — third-party audit round: context fit, gateway tools, defaults, lifecycle, backup and gates

* **Over-window prompts are cut safely.** The fitter now protects the newest user
  message and every atomic group after it (only older non-system turns are
  dropped), counts `tool_calls[].function.arguments`/names/tool ids in token
  measurement, truncates all oversized tool results in balanced passes (including
  list-text content, preserving tool-call pairing), rejects non-positive budgets
  with a readable error, and delays the 500-message / 200k-assistant/tool / 2M
  total hard caps to the fit/open boundary so trimmable history is not rejected
  before fitting. Deterministic upstream 4xx responses (including context
  overflow) are passed through instead of rewritten as 502, and Agent retries no
  longer retry them; `/tokenize` non-JSON and non-finite token limits become
  readable errors; explicit `max_tokens` above 80% of the window is clamped while
  in-window values are untouched.
* **Local gateway tool protocols.** `/v1/responses` now converts flat function
  tools, `function_call`/`function_call_output` history and emits tool-call items
  (non-stream and streamed arguments events); `/v1/messages` forwards
  `tool_use`/`tool_result` and streams `tool_use` blocks with `input_json_delta`
  and the matching stop reason. Fit errors return 400 before the upstream call;
  every held residency lease is released on error/cancel/stream close; token
  counting and embeddings send the instance API key; running-instance lookup
  matches paths case/slash-insensitively. A real tokenizer transport failure
  during the gateway pre-check is best-effort again without swallowing real fit
  400s or unrelated 502s.
* **Defaults, presets and conversation writes.** A missing/`null` `enabled_tools`
  now declares every currently available built-in (20 with an authorized folder,
  the 8 rootless tools without one); explicit `[]` stays "no tools". Presets and
  conversation params share one validation table and a 256 KiB JSON budget
  covering the 20,000-character system limit, so a long prompt preset can
  actually be applied and set as default; `max_tokens` is an integer 1..1,048,576
  (the legacy `-1` is rejected), `seed` is -1..2^53-1, description ≤ 2,000;
  preset defaults `{}` and `params:null` are no-ops and `set_default` writes
  once. Composer pills merge against the latest conversation params (a newly
  inherited preset is no longer washed back to factory defaults), concurrent
  new-chat creation is deduplicated, inspector drafts survive same-chat updates,
  seed is editable/clearable, and import/export share editor limits. The backend
  is the single writer of the user message (`user_message` on agent run start,
  rolled back if start fails); failed runs only offer Resume when a durable
  transcript boundary exists, otherwise Retry; agent reconnect budget resets
  after real events; sidebar invalidation covers search keys and removes a
  deleted active chat; the backup page shows failed restores and can retry.
* **Instance lifecycle and permissions.** Restarted instances expose
  `replaced_by`/`chain_root`; run/resume, task runner and frontend follow the
  chain tail. `effective_ctx_size`/`context_size` report the final argv window.
  Health probes require a live child, JSON `status:"ok"` and the port owner;
  orphan launcher children are recorded in `instance-registry.json` and only
  terminated after PID/create-time/cmdline/model/port all match (unverified
  entries fail closed, stay visible and block duplicate starts until resolved).
  On-demand preflight now respects fit and models `--no-kv-offload`,
  `--cpu-moe`/`--n-cpu-moe` and `mmproj_offload`; hot-model hits and running
  instances do not wait behind an unrelated slow load; readiness honours
  `startup_timeout`. Scheduled tasks retain their model identity and hold a
  residency lease while running; extra-args overrides produce truthful final
  warnings/previews; `--api-key-file` is supported without leaking the key.
  Delegated-risk classification now asks before destructive git commands
  (`-c` config injection, `grep -O`, reset/clean/push --force), package-manager
  install/version/exec commands and non-loopback curl/wget uploads or file
  reads via `-w @file`; full-tier `move_path` matches `write_file`; tool-pack
  execution requires the stored pack policy; SQLite errors keep their code and
  CORS headers; instance logs survive removal/pruning until retention cleanup.
* **Backup, migration and Rust shell.** Restore failure rolls back every
  replaced/deleted domain from a pre-restore byte snapshot (including old
  `model-defaults` files and new leftovers); `rolled_back` is true only after
  verification, failures stay readable through `GET /api/backups`
  (`last_restore`) and the backup page. Backups now include
  `chat-presets.json`, `mcp_servers.json`, `tools-state.json`,
  `runtime-preferences.json` and `tools/`; data-directory migration copies the
  same new state. The in-app Save dialog asks before overwriting an existing
  file (including export-folder fallback), budgets names by UTF-16 units, reads
  `data-location.txt` from both `<install>` and `<install>/backend`, restricts
  in-window navigation to the app port (and the debug dev server) and refuses
  `.pif`/`.application`/`.appref-ms` in `open_path`.
* **Packaging and docs gates.** `backend.spec` and the Vite build stamp content
  digests next to their artifacts; the packager accepts comment-only timestamp
  changes and requires the launcher to embed every asset in the current
  `ui/dist`; tests compare the built runtime, deployed pair and portable zip
  bytes. Simply-mtime staleness is only a fallback for unstamped artifacts.
  README/GETTING_STARTED/SECURITY_MODEL/AGENT_WORKBENCH/OFFLINE and
  ARCHITECTURE were corrected for the actual backup/migration lists, tool
  defaults, inspector, persistence of plans and Save As behaviour.
* Known remaining P3 limits: reloading a page while a run is streaming can miss
  the already-emitted prefix until the run finishes (attachment uses the last
  sequence cursor without a partial buffer); the non-Tauri browser fallback for
  picking a path still uses `window.prompt`; `/v1/responses` non-function
  built-in tools (web_search/file_search) are still rejected rather than
  translated.

### Fixed — in-app Save As, persistent chat defaults/presets and a config-only inspector

* Saving files no longer relies on the Windows Save dialog's own permission
  pre-flight, which rejected the user profile folder and Desktop in the packaged app even
  though the account could write there. Conversation/JSON/Markdown exports, log
  bundles, backups, API logs, CSV and preset exports now use an in-app Save As
  dialog (filename + folder, remembered between saves) and a new Rust
  `write_user_file` command that writes directly. A failed chosen folder falls
  back to the app's writable `exports/` directory and tells the user both the
  actual path and the original error, with an "open folder" action. The old
  system-dialog commands were removed.
* Chat settings now persist across new conversations: the backend stores
  LM Studio-style presets and global chat defaults in `DATA_DIR/chat-presets.json`
  (`/api/chat-presets`), with system prompt plus temperature, top_p, top_k,
  min_p, repeat_penalty, max_tokens and thinking mode. Defaults are temperature
  0.8 / top_p 0.95 / top_k 40 / min_p 0.05 / repeat_penalty 1.1 / **max_tokens
  8192** (was 2048) / thinking auto; a new conversation without explicit params
  inherits the default preset or the saved global defaults, while existing
  conversations keep their stored values. Presets can be created, edited,
  duplicated, deleted, imported/exported and set as default; the sidebar offers
  one-click apply to the current or a new chat, and the inspector can save its
  draft as the new-chat default.
* The right inspector is now a single configuration panel. The "Integrations"
  tab and its tool-root / skill / web-search controls are gone; tool choice
  stays in the composer pills, and the memory switch remains as a capability
  checkbox. The sampling section gained min_p and shows all values with
  validation; min_p is accepted by the chat param allow-list and reaches the
  model request.
* Saving a session, default and preset changes were verified in a real browser
  against a real backend, and the packaged app's Save As is verified with the
  in-app dialog to the user profile folder, Desktop and `D:\` targets.

### Fixed — explicit GPU offload with VRAM-aware context, model switching and sidebar layout

* An explicit GPU layer setting is no longer swallowed by `--fit`: `99`, `all`,
  `auto` and concrete numbers are written to `-ngl` again (only `-1`/empty means
  "let the engine decide"). With `fit=on` and an explicit all-layers request the
  launcher now sizes the real `-c` from the actual free GPU memory: Ling keeps
  131072, MiMo's 131076 becomes 62976, Bonsai's 32768 becomes 16896 — all layers
  stay on the GPU with ~1.2 GiB free and the model keeps running. Saved params
  are untouched; the effective command and a clear "GPU fit" warning appear in
  the parameter preview, instance warnings and the launch log. If even
  `fit_ctx` cannot hold every layer, `-ngl` is dropped back to the engine's
  automatic layer fit with a readable warning instead of silently running slow.
* The VRAM estimator was corrected against llama.cpp's own buffers:
  `attention.head_count_kv` per-layer arrays now drive the KV layer count
  (Ling 3.0: 6 of 24 layers hold KV), MLA counts one K-only latent, offloaded
  MoE weights count the whole file minus the CPU-mapped token embedding, and
  `mmproj` only counts when `mmproj_offload` is on. The estimate now matches
  measured usage (Ling 5.7 vs 5.76 GiB; MoE/GPU and Bonsai projector no longer
  misreported) and the driver's real `memory.free` is used for headroom.
* A conversation can now switch models: a model bar above the transcript (and
  the inspector) lists running chat instances and models loadable on demand,
  PATCHes the conversation binding immediately, and updates the page so the next
  message uses the new model. The stored conversation binding is authoritative
  for agent runs (an explicit `model` is only a fallback for unbound legacy
  chats; a named instance must match the binding), resume uses the current
  binding, and switching never stops the old instance. This fixes conversations
  that stayed pinned to the model they were created with.
* The left sidebar was reorganised after native agent clients: one scroll
  region with sticky section headers, a fixed search/new/import toolbar, project
  rows with a muted single-line working folder, hover-only `+`/`…` actions
  (rename/folder/delete moved into the menu) and the same conversation row
  style inside and outside projects.

### Fixed — load-time VRAM fit, agent context budget, native save, CoT/speed and project workspace

* With `fit=on`, an "all layers" sentinel for `n_gpu_layers` (`99`/`all`/`auto`/`-1`,
  including old saved per-model defaults) is no longer emitted as an explicit
  `-ngl`. An explicit `-ngl 99` made llama.cpp skip its memory fitter
  (`n_gpu_layers already set by user to 99, abort`), so on an 8 GB GPU the
  Ternary-Bonsai PTQ1_0 model loaded with a 32768-token q8_0 KV cache and then
  died with `CUDA error: out of memory` on the first web-search turn. Concrete
  layer counts and `fit=off` are still respected.
* Agent turns budget the prompt against the instance's live `/props` context
  window (falling back to the launch parameter only when it is unavailable),
  include tool declarations in that budget, truncate old tool results instead of
  sending an oversized payload, and fail with a readable message instead of
  "sending as-is". When the model process has exited, the run fails fast with the
  real reason (e.g. lower `ctx_size`/GPU layers after an OOM) instead of retrying
  "model temporarily unavailable".
* Conversation exports, log bundles, data/appearance backups and other downloads
  now open the native Save dialog and let the Rust shell write the file, instead
  of WebView2's blob download (which was rejected with "you don't have permission
  to save in this location" in the packaged app). Browser/dev mode keeps its
  existing download fallback; cancelling no longer shows a success toast.
* Chain-of-thought is rendered as a quiet, collapsed-by-default trace: one muted
  header line with elapsed time and a thin left-ruled, smaller-font body when
  expanded, in light, dark and high-contrast themes — no opaque white card.
  Assistant turns now persist llama-server's native `timings` (prefill and decode
  tokens per second, token counts) and show them in the message stats line.
* The sidebar's conversation and project panes scroll correctly, including with
  many conversations/projects. Project conversations are nested under an
  expandable project row (with the working folder shown); the plain "Conversations"
  list keeps only ungrouped chats. A project-scoped New Chat stays in that project,
  the chat header shows the active project/workspace (plain chats say so too), and
  agent runs/resumes fall back to the conversation's stored `tool_root` when the
  request sends none.

### Fixed — real model loading, chat home readiness and network tools

* A launch now waits for the backend to report the instance `running`
  (`llama-server` answered `/health`) before showing the success toast, handing the
  instance over or leaving the editor. A failed, stopped or timed-out load stays in
  the editor with the backend's error message and diagnosis; the model library and
  the parameter editor share the same wait.
* The chat home polls instances that are still `starting` until they settle (and
  refetches on focus), shows a "loading model" banner instead of the no-instance
  empty state, and enables the composer as soon as the instance is ready — no click
  on a feature pill is needed to refresh the page.
* Per-model remembered settings now also store the `runtime_id` that last launched
  the model. The parameter editor, the model library's "launch now" and on-demand
  (residency) loads all prefer that runtime, so a model that only loads on a fork
  build (e.g. ternary-quantised weights rejected by the main build) keeps working
  from every entry point.
* The chat home shows the RAG embedding / rerank / OCR services that retrieval
  auto-started, with a one-click unload that respects active leases, so their VRAM
  can be released without opening the knowledge page.
* The unified agent loop now dispatches `web_search` and `web_fetch` through a
  shared executor (previously every call failed with `unknown tool`), accepts
  DuckDuckGo's HTTP 202 Instant Answer response, wraps provider transport errors
  into readable messages, and decodes fetched pages from the response/meta charset
  with a GB18030 fallback instead of forcing UTF-8.

### Removed — all voice features withdrawn from 2.3.1 before release

* **Speech is not part of 2.3.1.** Native TTS synthesis and voice cloning, reply
  read-aloud, the sidebar Voice page and Speech settings tab, realtime voice
  conversation and the `/ws/realtime` proxy are all removed from this release. The
  management backend mounts no `/api/voice/*` routes and the local API gateway
  mounts no speech synthesis endpoint. Earlier unreleased notes that described
  those features have been removed together with their implementation.
* Configuration keys `tts_model_path`, `tts_mmproj_path`, `tts_lang`, `tts_speed`
  and `tts_voice`, the `voiceApi` client surface and all speech `voice.*` interface
  strings are gone. External voice engines (third-party STT/TTS processes) remain
  unsupported, as since 2026-12-07.
* A llama.cpp build directory that has speech capability on its own still reports
  `speech` in its package capabilities; because the launcher does not drive it, its
  interface status is reported as `registered` (recognized, not connected) and no
  TTS model gaps are added to the `model` bucket. Model-library badges may still
  show `is_tts_model` from GGUF metadata.

### Fixed — default runtime preference response and merge semantics

* `/api/runtimes/preferences` returns `{schema_version, defaults}` and the UI now
  reads `defaults.gguf` (previously it read a non-existent `preferences` wrapper,
  so "set as default" never reflected and General fell back to the first profile).
  `PUT /api/runtimes/preferences` now merges its `defaults` patch into existing
  preferences instead of replacing the whole map, so setting `gguf` no longer
  wipes `embedding`/`rerank`/`llm`; explicit `null` or `""` removes a key. Removing
  a runtime still clears every preference key pointing at it.

### Fixed — composer keeps its local state across layout changes

* The chat composer used to move between two JSX positions (inside the home
  scroller vs. docked below it) when sending the first message or switching
  loading state. React unmounted and remounted it, losing selected attachments
  and closing open pill panels. It now has a single React mount position and
  only changes CSS classes for home-centering, bottom dock or top dock.

### Fixed — portable instructions, freshness gates and CI/release checks

* The portable archive's `使用说明.txt` now correctly says data lives in the
  package-root `data/` folder (due to `portable.txt`), uses current settings names
  (「设置 → 常规」「设置 → 系统与引擎」「模型库」), warns to back up `data/` before
  deleting the folder on uninstall, and describes web search accurately (default
  on, Wikipedia provider, per-call approval).
* Portable packaging now also verifies that `LunarShroud.exe` is newer than both
  `ui/dist/index.html` and the newest `ui/src` file, and byte-scans all staged
  files for builder identity (home path, workspace path/name) before creating the zip.
* Both CI and Release workflows now run frontend `npm run lint`; Release also runs
  an extracted portable smoke test (`tools/verify_portable_smoke.py`) and states
  accurately that release artifacts are unsigned and that the full browser gate
  runs in pre-tag CI. CI runs packaging freshness contracts after PyInstaller so
  they do not silently skip, and backend runtime-family/device tests run against
  synthetic fixtures instead of skipping when `study/` builds are absent.

### Added — legacy knowledge indexes point to a full rebuild (2.3.1)

* Knowledge base details now report how many unlabelled chunks begin a line with
  an article marker. When that count is non-zero, the Knowledge page shows a
  read-only hint that the index predates article-label inheritance and offers
  **Rebuild all** (with the existing confirmation) to re-extract the old
  documents. Nothing is rewritten or scheduled automatically; normal text and
  inline article citations are not flagged. The page also exposes the existing
  API-backed **Rebuild all** action beside **Update index**.

### Fixed — auto-assigned instance ports retry only bind races (2.3.1)

* When an auto-assigned port is taken after the launcher's free-port probe and
  before llama-server binds, startup now retries the next unreserved port within
  the configured range instead of failing. Explicit ports still fail fast with
  the `host:port` error, non-bind failures are not retried, and a stop request
  or a range exhaustion ends the retry loop cleanly. Only the final instance is
  recorded in launch history.

### Added — Agent runs continue, delegate read-only work and keep full logs (2.3.1)

* **Background notifications without duplicates.** Finished, failed and cancelled
  runs leave one durable notification per run; pending approvals appear while they
  are live and disappear once resolved, timed out or cancelled. The feed carries a
  cursor and read state, survives a backend restart, and the chat sidebar marks
  unread conversations until they are opened. A process-wide cap refuses a third
  simultaneous run with a readable busy response; each conversation still allows
  one run at a time.
* **Resume a failed run and bind the model explicitly.** A failed run can be
  continued from its saved transcript with a fresh budget; the old run stays
  readable and unchanged, and a run can be resumed at most once. Project runs can
  start with a bound model instead of a running instance: the worker asks model
  residency to reuse or load that model and holds it for the run, while a zero
  on-demand limit or a load failure produces a clear failure rather than a ghost
  running record. The inspector saves the chosen model with the conversation, and
  the UI offers "continue" only when the latest run is resumable.
* **Serial, read-only sub-agents.** A new `sub_agent` tool lets the main model hand
  one self-contained investigation to a child. The child can only read files,
  search and read memory/knowledge; it cannot write, run commands, reach the
  network, use MCP/packs or spawn another child. Only one child runs at a time,
  it has its own smaller turn/tool/wall-clock budgets, and only its final answer
  is returned to the parent's log for the parent model to integrate — there is no
  second persisted transcript. The call is high risk and asks at the request and
  delegate levels.
* **Agent cache and full tool output.** A separate agent cache under the data
  directory keeps the full output of long commands and truncated text results as
  opaque artifacts, with an independent 3 GiB quota and a 2.5 GiB warning. Storage
  is bounded and partial when necessary (`truncated` says so); quota pressure
  never deletes existing files. Reaching 2.5 GiB shows a persistent warning with
  an explicit clear-cache action, and tool rows can open the stored output on
  demand. Only explicit deletion removes artifacts; conversation history is never
  pruned automatically.

### Added — project Agent runs keep their context, tools and plans (2.3.1)

Project conversations run on the server-side Agent loop, and that loop now gets
the same context and tool authority as chat instead of assembling its own request:

* **Context and policy parity.** Bound knowledge bases, memory, the active skill,
  the global prompt and the conversation prompt reach the run in the same order as
  plain chat; the three-state thinking control becomes
  `chat_template_kwargs.enable_thinking`. The server resolves the conversation's
  tool selection, MCP bindings, web-search switch and skill allow-list from stored
  records and enforces them on both declarations and dispatch. An empty tool list
  exposes no tools, and web search still asks on every call.
* **Durable tool history.** Assistant rows persist their `tool_calls`, and tool
  results persist their `tool_call_id` and success flag. Reloading reconstructs the
  tool cards, and the next run sends the paired call/result history back to the
  model. Missing or duplicated model call ids are normalised once before either
  half is written; oversized output keeps the configured character cap.
* **Reconnect without silent loss.** The retained event window evicts streaming
  fragments first and keeps plans and pending approvals while a run is alive.
  Reconnecting from a cursor behind the evicted window gets an explicit gap notice
  and still receives the surviving control events; refresh resumes from the
  authoritative last sequence. A stream that exhausts its retries now reports a
  visible transport error.
* **Budgets that actually bound the run.** The 900 s wall clock now reaches
  approval waits and command execution (the effective command timeout is the
  smaller of 300 s and the time left; expiry kills the process tree). Repeated
  identical calls are counted across turns for the whole run, and failures record
  paired refusals for every call the assistant declared.
* **Durable run records and plans.** Runs write an additive `agent_runs` row with
  status, timestamps and the latest schema-versioned plan.
  `GET /api/agent/runs/{id}` falls back to that record after a restart,
  `GET /api/agent/conversations/{id}/plan` returns the latest plan, and deleting a
  conversation cascades to its runs. `plan_write` accepts 1-based
  `completed_steps`, emits plan progress events, and persists each update.

### Added — the gateway speaks Responses and Messages, streaming included (2.3.1)

The local API server is a model provider, so the protocols clients actually use now
exist next to `/v1/chat/completions`:

* `POST /v1/responses` (OpenAI Responses) and `POST /v1/messages` (Anthropic) are
  converted into the same chat completion as every other request, so context fitting,
  the field whitelist and tool-call merging apply identically. `stream: true` emits
  each protocol's **native** event vocabulary — `response.created` /
  `response.output_text.delta` / `response.completed` (`response.incomplete` when the
  budget ran out), and the full `message_start` … `message_stop` lifecycle.
* `POST /v1/embeddings` forwards to an embedding instance.
* Three token-count routes (`/v1/chat/completions/input_tokens`,
  `/v1/responses/input_tokens`, `/v1/messages/count_tokens`) measure against the
  instance's own tokenizer.

Verified against the real gateway with the official SDKs, streaming and not. Two
defects were found that way and are fixed: a reasoning model whose `content` is empty
(its budget went to `reasoning_content`, `finish_reason: length`) returned a blank
answer on both protocols, and streamed replies reported `usage: 0` because the usage
chunk arrives *after* the finish chunk.

### Added — developer mode completes its debug surface (2.3.1)

Developer mode already showed `/props` facts, `/slots` and loaded LoRA scales.
It now also covers the remaining P1 controls, still default-off and gated by
`developer_mode` (only `/api/developer/status` stays readable while off):

* **Prometheus metrics.** Toggle `--metrics` for a running instance from
  Developer tools. The flag is a launch argument, so the switch restarts the
  instance through `ProcessManager` after validation; the scrape URL is shown
  only when the running argv actually contains `--metrics`.
* **LoRA management.** `--lora` and `--lora-scaled` are launch parameters. The
  panel lists loaded adapters and edits scales at runtime (`POST /lora-adapters`);
  adding or removing an adapter file updates the launch list and restarts the
  instance, because upstream's runtime endpoint only changes scales.
* **Safe launch overrides.** `POST /api/developer/instance/{id}/launch` restarts
  an instance with schema-known overrides (`metrics`, LoRA lists, `extra_args`,
  other parameters). The merged parameters go through `param_builder` and
  `_validate_start` **before** the old process is stopped, so a bad override
  leaves it running and launcher-managed flags remain protected. Developer tools
  shows the redacted command and edits the argv tail (`extra_args`).
* **Recent request capture.** While developer mode is on, the gateway and Chat
  (including project Agent runs) keep at most 50 redacted request bodies (32 KB
  per body, larger payloads become a preview) at `GET /api/developer/requests`,
  with a clear action. Credential-looking keys and Bearer/secret-shaped strings
  are replaced; the existing metadata-only `/api/api-server/logs` is unchanged.

### Added — models load on demand, with LRU eviction and idle unload (2.3.1)

A client can now name a model that is on disk but not running: the gateway loads it,
waits for readiness, and answers. llama.cpp's router does this by owning the process;
the launcher does it with its own `ProcessManager`, so 1 instance = 1 model = 1 port
stays true everywhere else.

Three limits replace what the router's flags do: `resident_max` (how many chat models
stay loaded; the least recently used is unloaded past it), `resident_idle_seconds`
(an idle on-demand model is unloaded to free VRAM) and
`resident_vram_headroom_gib` (a load that cannot fit is refused with a readable 503
**before** anything is spawned, instead of OOM-ing after startup). Only instances the
launcher started on demand are ever stopped — a model you started by hand is reused
but never unloaded behind your back.

Measured on a real model: 0 instances → first request answered in 5.2 s;
`resident_max=1` → a third distinct model evicted the others; a 5 s idle window let
the reaper unload it. The picker runs off the event loop, so a long load no longer
freezes the management API.

### Fixed — the wallpaper's rounded corner was a covering mask (2.3.1)

**The rounded corner was painted on top of the wallpaper instead of clipping it.**
The picture was a fixed `body::before` filling the viewport, with the content pane
tinting over it at 34% — so outside the pane's arc the *picture* still showed, and the
curve read as a mask laid on the wallpaper. The reference
(`study/unsloth界面设计/桌面1.png`) has **page ground** outside the arc: measured, its
sidebar is pure white, the content pane starts at a hard vertical boundary, and the
top-left corner curves in about 12 px. The picture is now `.page-wallpaper`, an
absolutely positioned layer *inside* `<main>`, clipped by the pane's own
`overflow-hidden` and `border-radius`; the body and shell stay opaque.

The fade was also a covering gradient (`--wallpaper-gradient-*` held a 58%
`--surface` wash composited over the image), which desaturates the whole picture —
a film, not a fade. It is now carried entirely by `--wallpaper-mask`, which fades the
image's own alpha into the page ground, and those two gradient tokens are `none`.

Both are pinned: `scheduled-and-projects.spec.ts` asserts the layer is inside the
pane and clipped by it, `wallpaper.test.ts` asserts no covering gradient returns.

### Fixed — agent runs now record their token usage (2.3.1)

`chat_collect` already measured it and `usage_stats` already read it from
`messages.stats_json`; the agent loop dropped it on the way, so a run's tokens were
invisible on the usage page while the same request counted for chat. Both the pass-through
and the persisted row are pinned by tests that go red when either line is removed.

### Fixed — a freshly saved build made the parameter editor blank (2.3.1)

Saving `llama_server_path` deliberately registers the build without probing it
(`probe=False`: a settings write must not spawn `--help`), so the profile status is
`unprobed`. The launch resolver treated anything but `ok` as unusable, so
`GET /api/params/schema` answered **400 "runtime probe failed"** for every
freshly-registered build — the editor rendered no parameters at all, and the message
blamed a probe the user never asked for. `probe_failed` still blocks; `unprobed` with
an existing executable is now usable, which is what the moment after picking a build
actually is.

### Changed — one screen manages the llama.cpp build (2.3.1)

"Which llama.cpp do I run" had three representations: a single-file path field in
**General**, a runtime list in **System & engines**, and the integration-package
panel beside it. Saving the path field also registered a runtime, so the same fact
appeared in three places and the user had to work out which one was authoritative.
The path field is gone; General reports the active build and links to System &
engines, which owns both forms (one exe per row, or a whole bound directory).

That move fixed a second defect: because the settings sheet PUTs the whole GET
response back, *every* save carried `llama_server_path`, so saving the appearance
or speech tab answered with "the path is registered in System & engines; the build
has not been probed yet" — a claim about a control the user never touched. The
mirror now runs only when the path actually changed.

### Changed — the instance port range moves off 8080 (2.3.1)

llama.cpp moved `--port`'s default from 8080 to 9931 because 8080 is the most
common *tool* port on a developer machine; a model server that grabs it breaks the
surrounding environment. The launcher always writes `--port` explicitly, so its own
starting value is what users actually collide with. The shipped range is now
9931–10031, and an existing `config.json` is migrated once by marker 3 — only when
it still carries the exact old pair 8080–8090, so a range the user chose is never
rewritten.

### Added — llama.cpp integration packages are detected and bound as a whole (2.3.1)

A directory of llama.cpp build output can now be selected as one unit. The
launcher inventories every artifact, groups it by layer (runtime / server / tool
impl / tool exe / media / test), probes the entry point in a child process — it
never loads a third-party DLL into the backend — and reports what is missing in
four separate buckets: components, runtime libraries, model-side files and
build-flag limits. Every gap carries a stable code, so the report reads the same
in both interface languages.

Three verdicts are kept apart because the user acts differently on each:
**usable here** (the entry point runs on this machine), **distributable** (usable
*and* free of build and runtime gaps, i.e. safe to hand to someone else) and
**unavailable** (the directory is gone). A `llama-server.exe` that cannot start —
wrong architecture, a loader failure (`0xC0000135`, `0xC000007B`, `0xC000001D`),
a `--version` probe that fails or never returns — is a gap, not a pass.

Runtime libraries a CUDA build needs but does not ship (cuBLAS, OpenMP) are looked
up in the loader's own order: the package, then the system directory, then
`PATH`. Found on `PATH` runs here and is reported as a distribution limit; found
nowhere blocks launching. The runtime libraries of the other GPU backends are not
checked.

The report also says which entry points the launcher **drives** and which it
merely **found**. A build output holds a dozen executables and most of them are
not features of the product: chat, the OpenAI-compatible endpoints, embeddings
and the memory-fit preview are connected; `llama-quantize`,
`llama-bench`, `llama-gguf-split` and `llama-imatrix` are listed and never run.

Binding uses the package's own `llama-server.exe` and makes it the default
runtime. `llama.exe` is not used: it is a multi-command dispatcher that links
eight `*-impl.dll` libraries, so it fails to load when any one of them is
missing, and it carries `download` and `update` subcommands. Bound records live in
the data directory and follow it to another machine or a restored backup.

### Added — preview of the engine's own memory fit

The parameter editor can ask llama.cpp's fitter what `--fit` would choose for the
selected model, right now. It runs `llama-fit-params.exe` from the directory of
the runtime that would launch, so the answer describes that engine and includes
the memory free at the moment it ran — which the arithmetic estimate above the
editor cannot know.

A usable answer can be written into the form as explicit context and GPU-layer
values. Two answers come with a reason instead of a button: one measured without
the GPU in sight (the build ships a GPU backend, the fitter saw only system
memory), and one that needed `-ot` or `-ts`. The editor has no control for
either, and writing back only `-c` and `-ngl` from such a fit would produce a
configuration that does not start.

### Changed — parameters and capability probes follow the installed build

Fourteen parameters this build exposes were unreachable from the editor,
including the whole `--fit` family (`--fit`, `--fit-target`, `--fit-ctx`), which is
what makes zero-tuning launches possible on small GPUs. `ctx_size` gained an
optional value — `0` — that leaves `-c` unset so `--fit` can size the context.
**The default stays 8192**: an automatic context grows to fill the VRAM and
leaves nothing for the speech and knowledge services. On a build without `--fit`,
`0` is replaced by the default and the command preview says so.

`--spec-type` gained `draft-dflash2` and `draft-lilicorr`. Options whose help text
says `the argument has been removed` are now reported as unsupported. This build
still prints `--draft`, `--draft-n` and `--draft-max` in its help and rejects them
at launch, and only `DEPRECATED` was recognised before, so they looked usable.

GGUF probing reports `is_tts_model` from the architecture name, and
`has_audio_encoder` — parsed since earlier but never passed on — now reaches the
model list's capability summary and the capabilities payload.

The help parser reads a default that the build prints without parentheses, in
front of its environment-variable note. Such a default used to read as
undeclared, and an undeclared default is always written to the command line.

### Changed — the public tree no longer ships maintainer-only material (2026-12-11)

Seven internal documents left the published mirror: the coding-agent instruction
set and its invariant reference, plus the maintainer manuals for pushing,
releasing, dependency auditing, mirror sanitisation and contributing.

The first two enumerate each safety boundary, the attack chain that broke it, and
the test that turns red when it breaks again — useful to whoever maintains the
code, and a map of where to push for anyone else. The manuals carry internal
release and push procedure plus the history of its failures.

Published documentation that cited them now states its own reasoning inline
rather than pointing at a file a reader cannot open, and the contribution rules a
reader can actually follow moved into `README.md` / `README.en.md`.

Forward-only: published history is not rewritten, so earlier mirror commits still
contain these files. The exclusion gate enforces it from this point on, and a new
gate forbids published files from naming them.

### Fixed — interrupted test runs leaked a temp directory each (2026-12-10)

`backend/conftest.py` deletes its session directory in `pytest_sessionfinish`, which
does not run when the process is killed — Ctrl-C during collection, a backgrounded
run that gets stopped, a cancelled CI job. Every such run leaked one
`lunarshroud-tests-*` directory.

Measured while auditing local leftovers: **397** of them in `%TEMP%`, the oldest
dating to 2026-09-16, alongside 61 `dev_backend` data directories (46 MB in total).
Cleaning them exposed a second cause: eight `dev_backend.py` processes were still
running and holding `backend.log` open, which is why the first delete attempt left
11 directories behind.

Each session now sweeps its own prefix on startup, so an interrupted run's leak is
reclaimed by the next one. Best-effort by design: a locked directory is left for the
next run rather than failing the session. Verified by planting a fake
`lunarshroud-tests-FAKE…` directory and watching it disappear on the next pytest
start, and by confirming `%TEMP%` returns to zero after a full suite run.

**`pytest`'s own `tmp_path` root leaked too, and for a different reason.** Setting
`config.option.basetemp` in `pytest_configure` is *not* the same as passing
`--basetemp`: pytest only clears that directory when the flag came from the command
line. Measured 2026-12-10 after one full suite: **2036 files / 31 MB** of `tmp_path`
fixtures left behind, and every later run added another layer. The configure hook now
clears it before the run starts, and `pytest_sessionfinish` removes it afterwards; a
failed case keeps the two files pytest deliberately preserves, which is the behaviour
worth keeping.


## [2.2.1] - 2026-12-10

Published as `v2.2.1` on 2026-12-10. The round began as a continuing adjustment on
2026-12-05 and grew to cover defect fixes, the transcript rendering rework, the
removal of voice and the multi-engine channel, and the three-blind-audit follow-up.
Version 2.2.1 is the single number every manifest, both READMEs and the version gate
agree on.

### Fixed — the wallpaper disappeared the moment a conversation opened (2026-12-06)

Reported twice as two separate bugs on a deployed build: *"点击聊天框内的联网搜索
功能键后，背景图即刻失效丢失"* and *"一旦加载模型并启动对话，背景图即刻失效"*.

Both actions just open a conversation, and both met the same contradiction. The
shipped `DEFAULT_CONFIG` carried `wallpaper_scope: "all"` **and**
`wallpaper_conversation_visibility: 0`. `App.tsx` multiplies correctly —
`min(page visibility, conversation visibility)` — so the picture was painted at
full alpha on the home screen and at **zero** inside a chat. "Every page" and
"never in a conversation" were both stored, and the smaller number won.

- The default is now `70`, matching the master visibility: a new install sees the
  picture in a conversation exactly as strongly as on the home screen.
- A **second** one-time migration marker fixes existing files. Marker `1` already
  existed, so gating the new correction behind it would have shipped to new installs
  only — every user whose `config.json` already said `[1]` would have kept the broken
  pair. `_default_migrations` is now a set of steps, not one boolean.
- `scope: "new-chat"` is deliberately untouched: hiding the picture in conversations
  is what that scope says, and the label is the only place that choice belongs.
- The settings **preview** was a second implementation with the opposite meaning
  (`scrimOpacity = 1 - conversationVisibility / 100`), so it showed the picture
  appearing as the slider went **down**. It now applies the same `min()` the renderer
  does.

Pinned twice, because either half alone can pass while the pair is broken:
`test_regressions.py::test_the_all_scope_never_silently_hides_the_wallpaper_in_a_conversation`
(backend default + migration reaching an existing `[1]` file) and
`test_frontend_contracts.py::test_the_all_wallpaper_scope_cannot_hide_the_picture_in_a_conversation`
(the renderer keeps scope-before-alpha ordering and the `min()`). Both were verified
red by reverting the default to `0`.

### pi is deprecated, not deleted — and the reason is written down (2026-12-06)

P5d closes the internalisation work, and it changes the plan: **pi is marked
deprecated rather than removed.**

Nine capabilities were compared one by one. The native loop now has all of them:
long-running multi-turn sessions, tool calls, the four-tier approval dial,
incremental streaming (`assistant_delta`), plans (`plan_write`), persistence
(`chats.db`), reattachment after a reload (`GET /api/agent/runs`), runs without a
local instance (`EngineTarget`), and an actionable message when the model service
dies (`_unavailable_hint`).

**Deleting it anyway would have violated the project's own rule.** AGENTS §4 says to
remove backend code that has no product value **and no frontend entry** — and pi has a
frontend entry (`PiTab`, `PiSessionPanel`, behind `pi_enabled`). It also still has
three things the native loop does not:

- a TypeScript extension mechanism (though the launcher only ever allows its own gate
  file, so this is not user-facing),
- exponential-backoff auto-restart after a crash,
- a multi-session management UI with per-session health checks.

The last two are **process management**, not "Agent capability" — outside what
internalising pi was meant to cover. So the honest state is: superseded in capability,
retained in code, marked as such in both languages, with the deletion checklist written
into AGENTS so the next round does not have to re-derive it.

`test_the_pi_integration_is_marked_deprecated_and_its_boundary_is_written_down`
asserts the marker exists in **both** languages, that the note names the replacement
rather than just announcing the deprecation, and that AGENTS still lists the three
pi-only items — a future deletion without that list would silently drop crash-restart
and multi-session management.

### An Agent run can use a registered engine, and says why when the model dies (2026-12-06)

P5b and P5c — the remaining two gaps from the capability audit.

**Runs no longer require a local instance.** `POST /api/agent/runs` demanded a
*running* spawned instance, so an Agent run could not use an engine the user had
registered — a capability plain chat had held since P3b. `chat_proxy.EngineTarget`
adapts an engine record to the four attributes `open_chat_upstream` actually reads
(`host`/`port`/`params`/`argv`), so the entire streaming path — SSE parsing, delta
events, tool accumulation — is reused rather than duplicated.

Three details that are each a bug if wrong:

- **The engine's base URL is used verbatim.** Rebuilding `http://host:port` from a
  parsed URL destroys an `https` scheme or a deployment sub-path.
- **The key resolves through `engine_registry.api_key_for`**, never copied into
  `params` — that dict is logged and echoed in run summaries.
- **A portless URL gets 443/80**, not `None`; `upstream_base` cannot express "the
  scheme default".

**A dead model service now produces an actionable message.** The audit contrasted
pi's crashed-process reporting (`restart_count`, stderr tail) with the native loop,
which surfaced whatever `httpx` said — typically `[Errno 10061] No connection could be
made`. That names a socket error, not "your llama-server exited".

`_unavailable_hint` walks the cause chain and, for a connection failure, says: *the
model service stopped responding mid-run; start the instance again and retry — the
conversation up to this turn is saved*. An HTTP status error keeps its own message: a
400 must not be relabelled "the service stopped responding", or the user goes to check
a process that is running fine. Both directions are asserted.

### A live run can be found again after a reload (2026-12-06)

P5a, and the first of three gaps the P5 capability audit found between the native
loop and the pi integration it is meant to replace.

**The loop runs in a backend worker thread, so reloading the page does not stop it.**
It keeps spending the model's time and the run's 900 s budget — but `activeRunId`
lived only in React state, so a refresh lost every trace of it: the UI showed nothing
running and offered no way to stop it.

`GET /api/agent/runs?conversation_id=…&active_only=true` now lists live runs, and
`loadConversation` re-attaches to one with `followRun` from its `last_seq` — a
**subscribe with a cursor, not a restart**, so the page catches up on missed events
instead of duplicating rendered ones.

Three details that make it usable rather than merely present:

- **Summaries, not snapshots.** `as_snapshot` returns up to 400 events per run;
  listing with that shape would ship megabytes to answer "is anything running?".
  `RunState.summary()` carries identity, progress, `last_seq` and the plan.
- **`active_only` defaults to true.** The retained-but-finished tail is diagnostic
  history; a page must not attach to it.
- **The subscriber is one function, shared by both entry points.** A started run and
  a re-attached run need identical event→state mapping; two copies would drift into
  "the reloaded page renders approvals but not text".

**A deadlock the gate caught.** The first `summary()` called `plan_snapshot()`, which
takes `self.lock` — and `summary()` already holds it. `threading.Lock` is not reentrant,
so any run with a plan would have hung every listing request with no error. Split into
`plan_snapshot_locked()`; the test runs in a thread with a join timeout so a regression
fails instead of hanging the suite, and it was verified red by restoring the double
acquire.

### Transient model failures retry; structural ones do not (2026-12-06)

P4-3. `request_reply_with_retry` wraps the turn with at most three attempts. The
distinction it draws matters more than the retrying:

- **5xx and connection errors retry.** A llama-server that is still loading a model,
  or a single dropped pipe, recovers on the second attempt — that is the case this
  exists for.
- **4xx does not.** Wrong model, malformed payload: retrying burns the run's 900 s
  budget and turns one readable error into three identical ones.

Both directions are asserted, because a classifier that retried everything would pass
a one-sided test while making every bad request three times slower.

> **Correction (2026-12-06, same day).** As first written this did not work: 
> `request_reply` wraps every failure in a `TurnError`, so the classifier never saw an
> `HTTPException` and every failure looked retryable — a 400 really would be sent
> three times. `_is_retryable` now walks the `__cause__` chain. Found by the P5
> capability audit; the original test passed because it built the exception chain
> itself instead of going through the production wrap.

Two details that keep it from becoming a foot-gun:

- **An injected `client` is never retried.** That is the test seam: dozens of tests
  raise deterministically from a stub, and retrying would sleep through the real
  backoff and then fail anyway.
- **Each retry is an event** (`turn_retry`). A silent retry is indistinguishable from
  a hang, and the loop can sit there for seconds.

### Plan mode: the model can now propose before it acts (2026-12-06)

P4-1. The reference workbenches all have a step where the agent shows what it
intends to do and waits. Its absence is why "the agent did seven things I did not ask
for" was possible: the loop acted as it thought, with no artifact a human could look
at first.

New `plan_write` tool (18 → 19 builtins). Distinct from `sequential_thinking`, and
the description says so: thinking is the model's own reasoning draft; a plan is a
**contract the user approves**.

Three design decisions, each because the alternative is worse:

- **The plan lives on the run, not in a transcript row.** `RunState.set_plan` /
  `mark_step_done` / `plan_snapshot` hold it, and the loop emits a `plan_proposed`
  event. Keeping it only inside the tool result would make every consumer parse JSON
  out of a message row to render a plan card, and a reconnecting client would have to
  replay the transcript to find it.
- **Bounded.** At most 40 steps, at most 400 characters each, no empty steps. The run
  has a 24-turn budget; approving a 200-step plan would be approving a promise the
  loop cannot keep. The frontend declaration states the same `minItems`/`maxItems`,
  so the schema the model sees matches the validator — which required adding those
  two fields to `ToolDeclaration`, absent until now.
- **Rootless.** Planning touches nothing on disk, so it is declared without an
  authorized folder. Gating it on a root would remove the one structuring tool
  precisely when the run is least structured.

`mark_step_done` is deliberately idempotent: a retried tool must not halt a run that
was working correctly.

> **Correction (2026-12-06, same day).** The first version of this entry claimed plan
> mode was a real approval gate. It was not: `plan_write` was graded `normal` and left
> out of `WRITE_TOOLS`, so `requires_approval` returned `False` at **every** level —
> the model could publish a plan and start executing in the same turn, which is
> exactly the behaviour the feature was added to prevent. `CONTRACT_TOOLS` now makes
> it stop at `request` (and only there: `delegate`/`auto`/`full` are the user saying
> "don't ask me about the how"). Found by the P5 capability audit, not by a test.

The bidirectional catalogue gate caught the missing frontend mirror immediately —
`test_the_frontend_and_backend_agree_on_the_tool_catalogue` failed with
"tools declared by the backend but absent from chatTools.ts: ['plan_write']", which
is the contract working as intended rather than a test to relax.

### Project conversations now run on the Agent loop (2026-12-06)

The "chatbox vs Agent workbench" split, finally real.

A conversation **inside a project with a working folder** now runs on the
server-side loop (`agent_progress` + `agent_batch`): 24 turns, 900 s, 60 tool calls,
the four-tier permission dial, approval cards, and turns persisted by the loop
itself. An ungrouped conversation keeps the lightweight chat path — one streamed
reply, knowledge retrieval, vision, no run budget.

`runsAsAgent()` in `ui/src/features/chat/projectRun.ts` owns the predicate. A project
**without** a working folder is grouping only and stays on the chat path: it has no
files and no commands, so the workbench loop would add a budget and nothing else.

### The server could not have run a project chat before today

Two gaps, both invisible while the loop had no caller:

1. **No context injection.** `agent_turn.request_body` assembles its own request, so
   it knew nothing about knowledge retrieval, persistent memory, the active skill or
   the global system prompt — all of which the proxy path injects. A project chat on
   the loop would have answered *without the knowledge base the user bound*, which
   reads as "the model got dumber", not as a missing feature.
2. **The run's turns vanished.** P2 fixed this (`RunState.record` + `persist`), but it
   only matters now that something calls the loop.

`_with_project_context` reuses `api/chat.py`'s four injectors rather than copying
them — they encode the documented order (global → skill → memory → knowledge →
the conversation's own prompt) and the "exactly one leading system message" rule
chat templates depend on.

### An event-shape bug caught by a test written against the real payload

`dispatchRunEvent` first read `event.id` for the approval. The backend sends
**`approval_id`** (`agent_approvals.ApprovalRequest.to_dict()`). Every approval would
have looked malformed: no card rendered, and the run waited forever for a decision
nobody could make.

The fix is pinned twice — one test uses the real payload, and a second asserts that
`id` is **not** accepted, so a future "it works with `id`" refactor fails loudly
instead of passing against an invented shape.

**Approval had to be wired end to end, and that was nearly missed.** Rendering the
card is not enough: the run's worker thread is *parked* waiting for the decision, so
a card nobody can answer is a run that hangs until its 900 s budget expires while the
user believes they already approved. `approveToolCall` / `denyToolCall` now recognise
a project-approval card (its content carries the `approvalId`) and answer the run
instead of executing the tool in the page — executing it here would run it twice,
once now and once when the loop resumes.

The `INTENTIONALLY_UNWIRED` freeze list caught this: `agentApi.start` and
`agentApi.cancel` gained callers, and the bidirectional assertion failed because
their entries still carried a "no in-app caller" reason. That is the list working as
designed — it goes red when reality improves, not only when it regresses.

### Deliberate boundaries

- **Attachments are refused in project mode**, with a readable message. The run route
  takes text-only messages, so an image would reach the model without it and the
  model would answer about a picture it never saw.
- **Stop is per-backend.** A chat turn aborts its fetch; a project run is cancelled
  on the server (`agentApi.cancel`), because the loop keeps running in its own worker
  thread — aborting the page's subscription would leave it going.
- **Two live buffers, not one.** The run's streamed text lives beside the chat hook's,
  because sharing one would let the two overwrite each other's partial reply.

10 unit tests (`ui/tests/projectRun.test.ts`), all verified red by reverting the
mapping they cover.

### The agent loop streams, and it can now actually run (2026-12-06)

P3a of the pi-internalisation work.

**The loop could never complete a real turn.** `agent_progress` called
`request_reply(..., include_tool_packs=...)` while the parameter is named
`include_packs`. Python resolves keyword arguments at call time, so every real run
died with `internal error: request_reply() got an unexpected keyword argument
'include_tool_packs'`. It survived because the loop has no UI caller: the only code
that exercises it is the test suite, and those tests inject a stub `client` — but the
keyword is resolved before the client is consulted, so the tests were passing only
because... they were not running that call path with the pack binding. Either way the
product path was dead and nothing noticed.

Fixed, plus a gate that reads `inspect.signature(request_reply)` and compares it to
the keyword arguments at the call site, so a future rename cannot silently kill the
real path again.

**Turns are now published incrementally.** `chat_collect.collect_reply` gained an
optional `on_delta(kind, text)` callback, and the loop wires it to a new
`assistant_delta` event. Without this the loop could only offer "one complete
`assistant_message` per turn", and moving the chat page onto it would have replaced

Nothing yet. Everything below this line shipped as `v2.2.1` on 2026-12-10; the
sections that used to sit here were folded into that release and are kept there in
full.

### Changed — the transcript is a sequence again, not a stack of cards (2026-12-09)

Reported against five screenshots of one conversation: *"前端对话界面回复等设计我不满意"*,
naming tool-call display, thinking display, structured output, code, diagrams, lists and
colour. Each complaint traced to a specific implementation, not to taste.

**One run, one block.** A turn used to render its thinking and its tool calls as two
independent things regardless of what the model did: a reasoning panel, then one
full-width card per call, each printing `JSON.stringify(arguments, null, 2)`. A single
question that produced six `kb_search` attempts therefore emitted six white cards and
~140 lines of JSON between the question and the reply, and the answer was pushed off
screen. Thinking, tool calls and blank text now fold into **one** collapsible run —
`思考了 1s · 6 个工具调用 · kb_search × 3 · …` — and only non-blank answer text ends it.
The rule lives in `ui/src/features/chat/turnSegments.ts` as a pure function with twelve
tests of its own.

**Each tool has a view; JSON is the fallback.** `kb_search` returns passages with
document names and pages, and now draws them as entries — document, page, heading,
snippet — instead of an object literal. `read_file` shows its resolved path as a header,
`web_search` shows title and host per result. `run_command` deliberately has **no**
command-line view: an argv laid out like a shell string invites copying it into a
terminal, where the quoting differs, and the executor never uses a shell (AGENTS §2.37).
Anything unrecognised falls back to JSON.

**A run awaiting a decision cannot be collapsed.** Folding Allow/Deny behind a header
would bury the one interaction the turn is blocked on, so the block forces itself open
and reports how many decisions are pending.

**`role: 'tool'` rows are no longer drawn on their own.** Their content is already inside
the run that owns the call, so drawing both printed every result twice — six bare
`> kb_search call_…` disclosures under the reply. A result whose requesting call is
missing from the transcript keeps its own disclosure, so nothing becomes unreachable.

**Diagrams and tables.** ```` ```mermaid ```` fences render as SVG through a lazily
loaded `mermaid` (≈665 KB, separate chunk; a conversation without a diagram never loads
it). Parsing is bounded at 20,000 characters, `securityLevel: 'strict'` is mandatory
because the source is model output, and a syntax error falls back to a code block rather
than throwing into the transcript boundary. Tables gained a copy-TSV / export-CSV
toolbar and a scroll container — a wide table used to overflow the message column with
no way to reach the last columns.

**Thinking is live while it runs.** The header shimmers during generation and settles to
the elapsed time; a manual toggle still always wins (`ReasoningPanel`'s precedence rule,
unchanged).

### Fixed — a tool result could read as denied and successful at once (2026-12-09)

Seen in the user's screenshots and traced to two independent verdicts: the red
"该调用被拒绝" line keyed off the *preview*'s `plan.ok`, while the green `ok` pill keyed
off `result.ok`. Once a result exists there is no question left, so the approval card is
no longer drawn for it — the tool's own view is, and a refused plan can no longer sit
beside a successful result.

**Reload no longer turns every result green.** `ChatThread` built the persisted half of
`resolvedToolResults` as a hardcoded `{ ok: true }`, because the append route stored only
`content`. A denied call — whose content is the literal "用户拒绝执行此工具。" — therefore
came back with a success pill after a reopen. The outcome is now written to the row's
`stats.ok` by both persistence paths and read back; a row written before this change
carries no flag and renders a neutral "unknown" state instead of asserting success.

### Changed — the preview hook is shared, not copies (2026-12-09)

Moving the approval card inside the run would have duplicated `agent_preview.describe`'s
request loop. It is now `ui/src/features/chat/useToolPreviews.ts`, used by both the card
and the run. That matters beyond tidiness: `risk` has no client-side equivalent, and a
second copy of the request is a second place for the field that must have exactly one
source to drift (AGENTS §2.54).

### Fixed — three-blind-audit follow-up (2026-12-08)

Three independent reviewers audited the tree on 2026-12-08. Eleven findings; five
were fixed here and six are recorded as known windows in `docs/SECURITY_MODEL.md`
rather than quietly patched.

**At `auto`, an absolute program outside the authorized folder ran unconfined.**
`resolve_program` now receives the authorized root for `auto` only: that is the
level whose definition is "nothing asks", so it is the only level where confining
the program *path* is required. `request`/`delegate` still approve an absolute
program on a visible card, which is why the new `program_confined` argument is
separate from the cwd rule. The first attempt defaulted it to "confined" and broke
eleven tests — `sys.executable` is outside the project folder and running it is
normal use, not an attack. Pinned by
`test_agent_commands.py`'s `program_confined` cases.

**MCP approvals could degrade to a session-wide allow, and
`auto_approve_blocked` had no caller.** `agent_batch` now asks
`mcp_tools.auto_approve_blocked` before consulting the session allow-list, so
`disabled_auto_approve_tools` means what it says for `mcp__*` tools. Pinned by
`test_mcp_tools.py`.

**The skill allow-list was dead code on the server.** `POST
/api/chat/tools/execute` read `allowed_tools` from the request body, which the
frontend never sends — `ui/src` contains that word only inside the skill editor.
The list is now resolved on the server from the conversation's pinned skill
(`params.skill_id` → `chat_store.get_skill` → `skills.allowed_tools`), moved to the
route entry so it covers every category branch. Red-green measured: with the
server-side resolution commented out, a tool the skill forbids returns **200 and
actually executes**. Pinned by
`test_chat_tool_loop.py::test_the_skill_allow_list_is_resolved_on_the_server`.

**`kb_manage` was in `ROOTLESS_TOOLS` and accepted arbitrary paths.** An HTTP
proof of concept read `api_server_key` out of `config.json`; the tool now runs
through the same `path_verdict` confinement as every other file tool. `_PATH_TOOLS`
also grew from three to eight entries, so the `full` level's path rebase covers
every single-path tool instead of a third of them.

**The code block's wrap toggle was titled "copy code".** The `title` used the copy
button's key while `aria-label` said Wrap/Unwrap — a screen reader and a hovering
user were told different things about one control. Now both use the new
`chat.wrapCode` / `chat.unwrapCode` keys.

**`_inject_knowledge_context` had twelve unreachable lines** after its `return
headers`. Deleted; the function's only exit is the one that actually runs.

### Fixed — the packager would zip a launcher it could not identify (2026-12-09)

`tools/package_portable.py` read the launcher's embedded `FileVersion` and, when
that failed, printed `note: could not read the launcher's embedded version;
skipping that check` and **continued**. The repository-root `LunarShroud.exe` was
a **0-byte** file dated 2026-12-08 13:41: `path.exists()` was true,
`GetFileVersionInfoSizeW` returned 0, so that empty file would have been copied
into the zip — with the name, entry count, size and SHA-256 all looking normal.

This is the failure mode the file's own test docstring had already named
("版本读不到时**不**静默放行成功路径"); it was never pinned because the existing
assertions (`"stale launcher" in source`, `re.search("return 4")`) both live in the
*other* branch. Unreadable now aborts with `return 4`, and the printed message
names the observed size. Pinned by
`test_packaging_version_source.py::test_packager_refuses_a_launcher_whose_version_cannot_be_read`
(red-green: restoring the old two lines makes it fail on
`'skipping that check' not in source`).

**Not fixed, and written down instead** (`docs/SECURITY_MODEL.md`, "Known windows
and unimplemented guarantees"): at `auto` a *bare* program name still resolves
through `PATH`; chat tool approval is a client-side gate; the scheduled-task loop is
single-threaded with no per-task budget; two restart-path windows around port
reservation; a theoretical MCP stdio close deadlock; and
`X-LunarShroud-Memory` is emitted but nothing renders it.

### Changed — context compression on by default, RAG retrieval hardened (2026-12-07)

**Context compression now ships enabled.** `context_compress_model` defaults to
`"auto"`, which resolves to the model the running instance is already serving
(request `model` → instance record → launch params). It previously defaulted to an
empty string, so the feature was implemented, tested, and **never fired**: a long
conversation silently lost its beginning to truncation with no alternative. Both
Chat and Agent runs share `chat_proxy.fit_payload_to_context`, so this applies to
both paths from one change.

**Chunks are embedded with their document context.** The vector was built from
`chunk.text` alone, so a passage reading "the limit is 4,000 yuan" carried nothing
saying what the limit applies to — which document, which section, which page.
Each chunk is now embedded with a deterministic header (file name · heading ·
page). Anthropic's contextual-retrieval measurement put this before chunk-size
changes: ~50–100 tokens of situating context cut top-20 retrieval failures by 35%.
No extra model call, so it still works offline. The **stored** text is unchanged —
the header places the vector, it does not annotate the document.

**The rerank candidate pool grew from 20 to 50.** It was the same number as
`top_k`, so reranking could only shuffle what fusion had already chosen. Their
measurement rescored 150 and kept 20; 50 is the compromise for an 8 GB GPU, since
rerank cost is linear and the shortlist must actually be larger than the output
for reranking to change anything.

### Fixed — sidebar and pi (2026-12-07)

**Project conversations no longer appear twice.** The Projects section is the entry
point, but the conversation list also rendered a block per project, so every
project chat showed up in both places — and the two sections blurred the product's
own distinction between a plain chat and an Agent session with tools. The list now
shows only conversations with no project; moving one into a project makes it leave
the list, which is also the clearest feedback that the move happened. Pinned
project chats are excluded for the same reason.

**The pi transcript is no longer mounted.** `PiSessionPanel` rendered a second,
external-process conversation above the native one, so the chat pane could show two
transcripts with different runtimes and different failure modes. Project
conversations already have plans, per-call approval, streaming deltas and persisted
history natively. The backend and settings tab are untouched (retiring ~2.7k lines
needs its own verification); the copy now says "retired" instead of "external
process", because "external process" read as a recommendation.

### Removed — voice and the multi-engine channel (2026-12-07)

*"也许是我的追求太多了…我决定了，将语音功能与多引擎剔除，以后只做好 llama.cpp
的支持以及对 llm 的推理打磨。"*

**Scope narrowed to llama.cpp.** Everything below is gone, not hidden:

- **Engine registry** — `core/engine_registry.py`, `core/engine_client.py`,
  `api/engines.py`, the `EngineTarget` adapter, the per-conversation `engine_id`
  binding, and the "System & engines" registry form. `POST /api/agent/runs` takes
  `instance_id` only.
- **Speech** — `core/tts_service.py`, `api/tts.py`, the Voice settings tab, the
  dictation and read-aloud hooks, the composer microphone, the read-aloud action on
  replies, the sidebar voice entry, `speech_*` and `tts_gpt_sovits_*` config keys,
  and the 46 MiB transcription body limit.
- **Docs** — `docs/ENGINES.md` is now a retirement note; `docs/OFFLINE.md` lost the
  "registered engines are an outbound channel" section (that exit no longer exists).

Why: every layer of that channel looked finished — schema validation, a probe
route, a client, a documented protocol, 45 tests — and it still did not let anyone
use a non-llama.cpp model without first solving WSL, drivers and multi-GB
downloads. Three half-features instead of one solid path. `AGENTS.md` §2.38 and §4
record the decision so it is not re-proposed as an incremental feature.

Two gates pin the removal in both directions: the modules/routers/client must be
absent **and** the llama.cpp path must still be wired
(`test_the_multi_engine_channel_is_gone_from_every_layer`,
`test_the_speech_config_keys_are_gone_from_the_config_and_the_client`).

### Fixed — five reports from a real-device session (2026-12-06)

**1. A project conversation's reply disappeared.** The server loop persisted the
turn (`persist=True`), so the data was never lost — `onAssistant` only wrote the
`runLive` buffer, and `onEnd` cleared it. The bubble therefore existed only while
the run was live; navigating away and back re-read the persisted row, which is
exactly the reported "leave and come back and it's there, ask again and it's gone".
The finished turn is now appended to `messages` (with the live buffer cleared so it
does not render twice), and a call-site gate pins it.

**2. Settings → General and System & engines disagreed.** Saving
`llama_server_path` only mirrored into the runtime registry when the path was
already registered, so a first-time entry left the Runtimes screen saying "no
runtimes registered yet" and the user had to type the same path again. Saving now
**registers** the build (with `probe=False`, so the save stays instant: no
`--help`/`--list-devices` child processes) and makes it the default; the frontend
invalidates the runtimes queries and says the build details await a probe. Profiles
gained an `unprobed` status so "not asked yet" is not mislabelled "probe failed".

**3. No first-run guidance.** A fresh install showed "No instance" with two buttons
and no explanation that a model has to exist on disk, that a directory has to point
at it, and that llama-server is a separate download. There is now a four-step guide
under that empty state, dismissible, with the dismissal stored in `config.json`
(`onboarding_dismissed`) so it follows the installation rather than the WebView's
storage.

**4. TTS was one hard-wired implementation, not a protocol.** The engine registry
declared `purposes: {chat, stt, tts}` and the Voice tab filtered by it, but
**nothing consumed `tts`**: read-aloud only ever called the managed GPT-SoVITS
service, so registering audio.cpp / Kokoro / openedai-speech had no effect at all.
`/api/speech/tts` now routes by request: an `engine_id` goes to that engine's
`/v1/audio/speech` (`engine_client.synthesize`), omitting it keeps the
launcher-managed GPT-SoVITS process. `speech_tts_engine_id` persists the choice and
the Voice tab offers a "speech engine" picker filtered by `purposes`.

**5. The model downloader had no guidance.** The empty Model Library said "make
sure .gguf files are in the directory" — accurate, and useless on a fresh install —
while the downloader sat behind an opt-in switch in Settings. The empty state now
gives three concrete paths (choose a folder, copy a file in, or download one) and
the download dialog explains what to look for: GGUF vs PyTorch weights, what the
quantisation suffixes mean, that `https` works for any host while `http` is
loopback-only, and that a supplied SHA-256 upgrades the result from "digest
reported" to "digest compared".

### Fixed — the instance port could not be changed (2026-12-03)

Reported as *"锁定 8080 端口，实际端口修改无法生效"*: `config.json` said
`instance_port_start: 8081`, the parameter editor's command preview still read
`--port 8080`, and there was no field to change it — `port` is `scope: service`,
so the launch editor never renders it.

The chain:

```
GET /api/params/defaults  →  {port: 8080, host: '127.0.0.1', …}   (all 92 defaults)
editor seeds `values` from that dict
launch() submitted `{...values}`                                   ← the bug
start_instance(): `port != 0` means "the caller named a port"
                  → find_available_port() skipped
                  → instance_port_start never read
```

So the configured range was dead on every launch, and the user had no way to pick
a port at all. Measured against a running backend: the same request with no `port`
allocated **8081** (the configured start), while `port: 8080` gave **8080**.

`LAUNCHER_OWNED_KEYS` (model / model_dir / host / port / api_key / cors_origins /
path / log_file / extra_args) now lives once in
`ui/src/features/params/dependencies.ts` and every launch body is built with
`withoutLauncherOwnedKeys(...)`, so `port` is absent and the backend auto-allocates
from `instance_port_start`. Two call sites are covered: the parameter editor and
the model library's "load now" (the latter also scrubs a stored per-model file
written before this fix, which may still contain `port`).

`test_frontend_contracts.py::test_every_launch_call_site_strips_launcher_owned_params`
pins it **at the call site**, not on the helper: a unit test of
`withoutLauncherOwnedKeys` stays green when the call site is reverted — verified by
reverting it and watching the first version of the test pass.

token-by-token streaming with stall-then-dump — a visible regression, which is why
the deltas came before the switchover.

Details that are deliberate:

- Tool-call fragments are **not** forwarded. A partial `arguments` string renders as
  broken JSON and nothing can act on a half-reassembled call.
- A caller that passes no callback gets exactly the previous behaviour; the
  accumulated return value is identical either way (asserted).
- The callback runs on the worker thread and goes through `emit`, which takes the
  state lock, so a delta cannot be published after a terminal event.

Two gates, both verified red by reverting: fragments arrive in order and reassemble
to the final content (and match what a callback-less caller gets), and the call site's
keywords are a subset of the real signature.

### Agent runs now leave a trace, and fit inside the model's window (2026-12-06)

P2 of the pi-internalisation work. Two defects in the server-side agent loop
(`agent_progress` + `agent_batch`), both invisible while the loop had no UI caller
and both fatal the moment it gets one.

**The run's transcript died with the process.** Every `add_turns` went to an
in-memory list; nothing ever reached `chats.db`. The 400-entry event log is not a
substitute — it is trimmed and it is not persisted either. So "an Agent ran here"
left no history: reopen the conversation and the turns are gone.

`RunState.record()` now writes both halves from one call site — the transcript the
model sees next turn, and the row the user sees. One site rather than two because a
turn the model saw but the user cannot (or the reverse) is the defect that two
independent writes invite. Persistence is **opt-in** (`persist=False` by default):
the loop is driven by dozens of tests and e2e scripts with synthetic conversation
ids, and writing from there would either fail on a missing row or append into a real
user's conversation. `POST /api/agent/runs` opts in **after** verifying the
conversation exists (`404` rather than a silent unbound run, `503` when the store is
unavailable). A storage failure mid-run is logged and does not fail the run.

**The loop never trimmed its payload.** `agent_turn.request_reply` called
`chat_collect.collect_reply` directly, so 24 turns of tool output — each up to
`tool_output_max_chars` — grew the request without bound until the model rejected it.
The chat proxy has trimmed and compressed for a long time
(`chat_proxy.fit_payload_to_context`: message cap, token budget with
`context_truncate_percent`, optional summarisation via `context_compress_model`);
the agent path simply never called it. It does now, before the collect, and a failure
inside the fitter is logged and ignored — trimming is an optimisation, and a run
dying because the context estimator hiccuped would be worse than sending as-is.

Three gates, each verified red by reverting the change: a persisting run writes
assistant and tool rows with `tool_call_id` intact; a run without `persist` writes
**nothing** (asserted on the store, not on the flag); and the fit call site sits
before the collect with its own `except`.

### Fixed — a registered engine can now carry a conversation (2026-12-06)

`POST /api/engines/{id}/chat/completions` existed, worked, and was covered by
`manual_engine_e2e.py`. `docs/ENGINES.md` had always claimed "Chat: POST
/v1/chat/completions". And the route had **exactly one caller**: the connectivity
test in Settings.

So the user could register a vLLM or SGLang server, watch it probe as reachable,
and still have no way to talk to it. That is what made the retired "external
engine" framing untrue in practice — the engines were not second-class, they were
unusable. The wording problem and the wiring problem were the same problem seen from
two sides.

Now a conversation stores an `engine_id` binding (`PARAM_KEYS` in `chat_store.py`),
the Chat inspector offers a picker of `chat`-capable engines, and `streamChatCompletion`
takes a `ChatTarget` that routes to either
`/api/instances/{id}/chat/completions` or `/api/engines/{id}/chat/completions`.
Both speak the same SSE contract, so chunk parsing, tool accumulation and usage
stats are untouched — only the destination differs.

Details that matter:

- **The engine wins when both bindings are present.** The user explicitly chose an
  engine; a leftover `instance_id` from an earlier launch must not silently win.
- **Choosing an engine clears the instance binding**, so one target at a time.
- **Sending is no longer gated on `activeInstance`.** That guard was correct while
  only instances existed; with an engine bound it would refuse to send on a valid
  conversation.
- `instanceId` is still passed alongside `target` — the transcript, tool
  declarations and stats all read it, and an empty string there would render as
  "no model".

Pinned by `test_frontend_contracts.py::test_a_registered_engine_can_carry_a_conversation`
(three links: storage, route, picker), verified red by reverting the stream hook to
`request.instanceId`.

### Fixed — the engine kind picker offered an option that could not work (2026-12-06)

The registry form listed `llama_cpp` next to `openai_compat`. It was a lie:
`api/engines.py` says in its own docstring that this registry never spawns anything,
`engine_client` has no `kind` branch, and the real llama-server is managed by the
Runtimes section plus `ProcessManager`. Choosing `llama_cpp` stored an entry that
behaved exactly like `openai_compat` while the UI implied a managed process.

Every server this registry talks to — vLLM, SGLang, LM Studio, llama.cpp's own
server, whisper.cpp, faster-whisper-server — speaks the OpenAI wire format, so the
field now shows the single honest value with a hint naming those brands. The
distinction that actually matters is `launch` (spawned vs remote), and that is
derived, not chosen.

### Voice — pipelined synthesis, and stream mode described honestly (2026-12-06)

Two corrections to the read-aloud path after the user asked what `stream_mode` is
for:

- **Synthesis is pipelined.** The loop used to synthesise part N, play part N, then
  synthesise N+1 — so every gap between parts cost a full synthesis. The next
  request now starts while the current part plays. The transport is unchanged
  (one complete clip per request): real chunked audio would need `MediaSource` and a
  chunked route, and the first part already plays as soon as it is ready.
- **`stream_mode` is labelled as what it is.** It selects the container the
  GPT-SoVITS *server* returns (WAV vs Ogg); it does **not** change when this app
  starts playing, because the backend still returns one complete clip. The hint says
  so, so "I turned on streaming and it did not get faster" is not a mystery. The
  three values are named with their trade-off (close = exact duration and most
  stable; normal / keepalive = Ogg, server support required).

### Voice became a real conversational loop (2026-12-06)

The capability existed; the round-trip did not. Three separate problems, each of which
made voice read as unimplemented rather than unconfigured.

**The read-aloud button was inside the hover-only action row.** `MessageRow` puts
copy / edit / branch / delete in a container that is `opacity-0` until the pointer
enters the row. Listening to an answer is a primary action on a reply, not a utility,
so it now has its own always-visible slot above the stats line.

**Continuous conversation.** New `speech_conversation_mode` (off by default): speech
to send, reply read aloud, microphone reopens. Three details make it work and each is
pinned by a test:

- `useSpeechOutput` gained an `onEnd` callback that fires **only on natural
  completion**. `stop()` bumps the generation before cancelling, so pressing stop does
  not reopen the mic.
- The reopen is delayed 300 ms so the tail of the synthesised audio is not transcribed
  into the next user turn.
- The dictation result is **sent**, not parked in the draft. (Half-auto mode — the
  default — still fills the draft and waits for the user.)

**Long replies were refused, not spoken.** `/api/speech/tts` caps one request at 4000
characters, so a longer answer fell back to the system voice for the whole text — the
configured engine was silently bypassed for exactly the answers most worth listening
to. `splitForSynthesis` now breaks on sentence boundaries (hard-cutting only a single
over-long sentence), plays the parts in order, and fires `onEnd` after the last one.

Four more gaps closed while in here:

- **TTS language was never sent.** `speech_language` existed but `ChatPage` did not
  pass it, so GPT-SoVITS always used the reference clip's language.
- **The 2 MiB transport wall blocked audio.** `engine_client` allows 32 MiB of audio
  while `middleware.py` rejected anything over 2 MiB with a bare "request body too
  large" — two minutes of Opus hits it. `/api/speech/transcribe` now has its own
  limit, with the real admission still in the engine layer.
- **Recording format was whatever the browser picked** while the filename was
  hardcoded `.webm`. The recorder now negotiates `audio/webm;codecs=opus` →
  `audio/ogg;codecs=opus` → `audio/webm` → default, and the extension follows the
  blob's actual type.
- **Engines gained `purposes`** (`chat` / `stt` / `tts`, closed set, derived from
  `kind` when absent). The Voice picker used to list every registered engine, so a
  vLLM chat server appeared as a transcription target and selecting it produced an
  unexplained 404.

### Fixed — "external engine" was the wrong model, and it hid three bugs (2026-12-06)

The user's objection: *"我们不止是做 llama.cpp 的支持，而是要对所有主流引擎做支持，
因此何来外部引擎一说？"* They were right, and the wording had buried real defects.

Two orthogonal properties replace the old binary:

- **`kind` = the protocol** (`llama_cpp` vs `openai_compat`).
- **`launch` = who started the process** (`spawned` vs `remote`).

`managed` / `external` are retired: still accepted when reading an older
`engines.json`, never emitted. The UI copy ("外部引擎" / "External engines"),
`docs/ENGINES.md`, `docs/ARCHITECTURE.md`, both READMEs and AGENTS §2.38 all follow.

Bugs the old framing hid:

1. **A `base_url` ending in `/v1` was accepted** while the client appended
   `/v1/models` — so a user following the form's own label ("Base URL (with /v1)")
   got `/v1/v1/models`: a 404 from a server that was actually running, with nothing
   pointing at the cause. Now a 400 naming the fix, plus corrected labels.
2. **`launch` was declared `boolean` in TypeScript** while the route sends a string,
   so `if (engine.launch)` was truthy for *both* values and every branch on it was
   dead. Now `'spawned' | 'remote'`, which makes a wrong comparison fail typecheck.
3. **`llama_cpp` was an unreachable kind** — described as "the managed, spawned case"
   but never instantiated by any production code, only referenced by one test.

### Fixed — the rounded corner was a veil, not the interface (2026-12-06)

Acceptance, verbatim: *"并非添加有圆弧设计的蒙版，而是直接将原生的界面边角改成圆弧
设计"*. The content pane was `m-1.5` + `border` + `shadow-md`, i.e. an inset floating
card: it had rounded corners, but it also lifted the transcript off the window and
drew a lit rim and a drop shadow around it. That reads as a veil laid over the page,
which is exactly why the first attempt was rejected.

The pane is now flush with the sidebar and the window edges, with the arc on its own
start-side corners (`rounded-s-[var(--radius-pane)]`) and only a `border-s` seam. No
inset, no frame, no shadow — the interface itself has the rounded corner.
`ui/tests/wallpaper.test.ts` asserts all three "veil" utilities are absent and the
arc is present, verified red by restoring the old classes.

### Fixed — three capabilities existed but had no way in (2026-12-06)

Acceptance reported each as missing. None was unimplemented; every unit test passed
while the user could not reach any of them.

- **Sidebar had no knowledge entry.** `KnowledgePage` existed and was routable, but
  the only path was Settings → Knowledge. Added to the sidebar model as `nav.knowledge`.
- **Sidebar had no voice entry.** Added `nav-voice`, opening the Voice settings tab
  directly (speech is a first-class capability: STT engine plus GPT-SoVITS TTS).
- **The composer microphone did not render at all without a speech engine.** The old
  rule was "hide the button unless an engine is configured", so on a fresh install it
  was absent and voice read as unimplemented. It is now always rendered; without an
  engine it explains what is missing and opens the Voice tab.

Pinned by `test_frontend_contracts.py::test_the_capabilities_users_asked_for_are_reachable_from_the_sidebar`,
verified red by restoring the `onToggleDictation ? (` conditional.

### Fixed — stale comments that pointed at code which does not exist

- `ui/src/styles/tokens.css` and `app.css` referenced `test_design_tokens.py`, a 1.0
  file that no longer exists; the real gate is `backend/tests/test_ui_tokens.py`.
  (AGENTS §2.34: a comment pointing at a non-existent path is the same defect class
  as a document doing it — readers follow it and hit a wall.)
- `backend/api/computer_use.py` said the Rust shell registers the driver. It is
  `api/lifecycle.py` wiring the Python `ctypes` driver; the shell has no part in it.

### Fixed — the four reported defects

- **Web search could not be enabled from the composer.** The UI inferred
  availability from "endpoint is non-empty"; the backend gate only requires an
  endpoint or a key for the providers that need one. Availability now comes from
  the backend as the single source of truth, so the default provider (Wikipedia,
  no endpoint or key) can be toggled from the chat box.
- **The instance port was locked to 8080.** Preview and launch bodies now strip
  launcher-owned keys, so the port is auto-allocated from the configured range,
  with an advanced, per-launch explicit override that the preview renders
  faithfully.
- **A missing runtime replaced the whole parameter editor with an error screen.**
  The editor now degrades in place, marks unusable runtime profiles with a reason
  and recovery actions, respects the user's default profile, and can register a
  runtime inline.
- **The model and address were not selected after launch.** The parameter-editor
  → chat handoff now binds the new instance idempotently, without falling back to
  an empty or stale selection when the instance list refreshes late.

### Changed — repository and documentation

- Non-source content (build outputs, run data, the duplicate `github/` tree and
  caches) is being isolated outside the workspace with a manifest and SHA-256
  hashes before any deletion; dead backend routes and orphan frontend code are
  assessed before removal.
- Documentation drift is being corrected: "current version" statements, the
  1.0.0-era risk and sanitization notes, and descriptions of removed surfaces.
  UI and capability restoration (parameter editor, shell texture, wallpaper,
  built-in tools/MCP, agent and voice external services) is still in progress.

## [2.1.1] - 2026-11-30

Version consolidation, the dead-path sweep, the restored 1.0 surfaces, and the
agent tool consent levels. The waves shipped as `[Unreleased] — 2.2 ...` sections,
which never matched the version any manifest declared: `tauri.conf.json`,
`Cargo.toml`, `Cargo.lock` and `ui/package.json` all said `2.1.0` while the
changelog announced 2.2, and the repository root `package.json` said `0.0.0`. One
number now, everywhere, enforced by a gate that covers every manifest instead of
five of them.


The frontend redesign round (2026-11-29): the parameter editor, the shell, the
wallpaper renderer, the project/agent boundary, the consent dial and voice.
Followed by the structure-and-audit round (2026-11-30): three dead surfaces removed
and the remaining audit findings closed.

### Removed — three surfaces that promised what the code did not do (2026-11-30)

All three shared one defect shape, and the fix for each had to keep the *capability*
while deleting the *control*:

- **Agent mode.** The per-conversation checkbox and its `params.agent_mode` key are
  gone. `chatToolDeclarations` had stopped reading the flag when the project model
  landed ("an authorized folder IS the Agent capability"), so checking the box
  changed nothing while its label promised `write_file` / `edit_file` /
  `run_command`. The key is also out of `PARAM_KEYS`, so old conversations drop it on
  the next write. Write and command tools are still gated by the folder plus a
  per-call approval.
- **The prompt library.** Removed at every layer: four routes, the client methods,
  the dialog, the store functions, 20 i18n keys and the entry in the transcript
  footer. The `prompts` table stays in the schema — dropping it would destroy rows
  that help nobody to delete.
- **The tool-folder bar.** A full-width strip under every transcript that repeated
  the authorized-folder sentence ("工具目录提醒更是云里雾里"). The picker moved into
  the composer's **tools pill**, next to the tools it enables; the inspector keeps
  its own folder row. Removing the strip does not remove the capability.

`test_frontend_contracts.py` pins all three in both directions (old marker gone,
capability still reachable), and the code-only scan ignores comments so the
explanation of a removal cannot be mistaken for the control coming back.

### Fixed — the remaining audit findings (2026-11-29 report)

Each was red-greened: the defect was restored, the test observed to fail, then the
fix reinstated.

- **M17 — chunking could collapse to one character per chunk.** `overlap >=
  chunk_chars` made the step `size - 1`, and the newline-alignment branch shrank
  `end` below `start + size`, so the loop advanced by 1. Measured: a 200k-character
  document produced **199,501 chunks** (≈1 MiB → ~1,000,000), each re-scanning the
  whole text for its article label on the single index thread. The advance now has a
  floor of half a window; the same input produces **4,009** chunks in 0.02 s, and a
  test asserts the count.
- **M18 — a failed restore never rolled back.** The `pre-restore` snapshot was
  created and then never read: files replaced before the failure stayed at the
  backup's version while the rest stayed old, and the app started normally on the
  mixture. A failure now restores exactly the paths the attempt had written, verified
  by hash, and reports `rolled_back` in `restore-result.json`.
- **M11 — scheduled tasks could pick a knowledge-base service.** `_pick_instance`
  filtered on RUNNING only, so the "most recently started" pick was likely to be the
  `[KB] …` embedding server a just-finished index had left running — every tick
  answered 400. The filter is now `is_serving_model` (the same property the gateway
  and chat dropdown use); a *pinned* non-chat instance is refused with
  `instance_not_chat_capable` rather than silently swapped.
- **M16 — MCP servers inherited the launcher's whole environment.** Only
  `LUNARSHROUD_*` was stripped, so an `OPENAI_API_KEY` or cloud credential in the
  launcher's environment reached every third-party server (the red-green run printed
  exactly that). The child now gets `minimal_child_env()` — the allow-list
  `agent_commands` already used — plus the server's own `env` block; a pasted
  `LUNARSHROUD_*` in the registry is dropped.
- **M20 — a slow conversation load could land in the wrong chat.** `createRequestGate`
  was **named by AGENTS §2.22 and never implemented** (`grep` found nothing), so
  `loadConversation` had no generation check. The helper now exists
  (`ui/src/lib/requestGate.ts`), `ChatPage` uses it, and a contract test asserts the
  guard sits between the `await` and the first `setMessages` — the weaker "the file
  mentions it" version passed with the guard deleted.
- **M21 — a timed-out download lost its cancel button.** The request has a ~3 hour
  timeout; when it expired `busy` went false, the button disappeared, and the backend
  kept writing. Cancel now tracks `downloading`, which survives a timeout, and closing
  the dialog signals a cancel first. The name sent to `/cancel` also strips the query
  string — `model.gguf?download=true` used to 400, so the cancel never reached the
  backend.
- **M8 — conversations exported but could not be imported.** `/api/chats/import` went
  through the generic 2 MiB body limit while export has no ceiling. It now shares the
  widened limit with the attachment endpoints.
- **M9 — the publish job never recomputed the checksums.** It only checked that
  `SHA256SUMS.txt` was non-empty, so a list that was internally consistent but
  described a different zip would be published as-is. The job now runs
  `sha256sum -c` before `gh release create`.

### Changed — the parameter editor answers only "will this model start"


- **Scope is a schema fact now.** `GROUP_SCOPE` derives `launch` / `runtime` /
  `service` / `conversation` per `ParamMeta` and the API sends it; the editor renders
  `launch` only. The 12 sampling parameters, the listen address/key and the
  tool/MCP switches left the form — sampling moved to the chat inspector, where it is
  tuned per turn, and the other two belong to the API server page and to settings.
- **One control per row, prose behind `?`.** The summary line and the
  "展开说明 / Show description" link are gone; a `?` trigger opens a tooltip with the
  short and the long text. Rows are `--control-h` tall, group separators are gone, and
  the browser gate measures the height with `getBoundingClientRect` rather than
  reading a class name.
- **`depends_on*` is applied.** A parameter whose precondition is unmet is hidden and
  counted at the end of its group, instead of staying editable while the command
  builder silently drops it.
- **"Remember settings for <model>" moved to the backend's per-model defaults**
  (`/api/models/defaults`, `data/model-defaults/*.json`). The checkbox is now read in
  both directions; the localStorage draft (`paramMemory.ts`) is deleted. It survives
  a data-directory move, which is also why the backup PowerShell script copies
  `model-defaults/` instead of `presets/`.
- **Launching closes the editor and lands in chat**, bound to the new instance via the
  handoff slot, with the toast carrying the real name and port. `Ctrl+Enter` launches.
  The model library's "Load now" really launches when the model has remembered
  settings, and opens the editor when it does not.

### Removed — presets, in every layer

`api/presets.py`, `core/preset_store.py`, the page, the API client, nine client
methods, 148 i18n keys, the nav entry, the handoff slot and every test that pinned
them. The nine routes are not merely unrouted: they do not exist.
`test_frontend_contracts.py::test_the_preset_feature_is_gone_from_every_layer`
asserts absence on both sides and the presence of the replacement.

### Changed — the shell reads as one window

- **The toolbar carries the brand and the page title.** The sidebar's own header and
  its first row ("Chat", which only navigated to the page the app opens on) are gone;
  that row is now **New chat**. Group separators removed.
- **The sidebar collapses from inside itself** (`PanelLeftClose` next to Settings) and
  on `Ctrl/Cmd+B`, which the Shortcuts tab had advertised with no handler. Width
  bounds are `min_ratio`/`max_ratio` from `layout-limits` intersected with the pixel
  range, so the same setting is not 43% of a 1024px window and 17% of a 2560px one.
- **The page is a rounded, inset card** (`--radius-pane`, 8px gap) on the shell
  ground — the macOS window language the tokens already described.
- **Three font roles** (`font_ui` / `font_chat` / `font_code`) with px sizes and a
  local font import (`data:font/…`, ≤2 MiB decoded). The single `font_preset` is
  migrated away; a closed family set is validated on the backend and reconciled
  against `tokens.css` per role by `test_ui_tokens.py`.

### Changed — wallpaper: one image layer, one meaning per number

`chat_background_opacity` and `background_whole_window` are replaced by
`wallpaper_visibility` (image alpha), `wallpaper_conversation_visibility`,
`wallpaper_fade` (a **mask**, not a grey overlay), `wallpaper_fit`,
`wallpaper_position` and `wallpaper_scope`. The unconditional 46/16/46 veil, the
fixed panel mixes and the extra transcript scrim are gone; the panels derive their
translucency from the same visibility number. Settings gain two live previews
(new chat / conversation), matching the reference app's layout.

### Fixed — the wallpaper had a second renderer underneath it (2026-11-30)

Reported after real use: *"不透明浮层仍然存在，且无论是对话时还是启动前都无法消除，
仅有在参数选择的时候会漏出原貌"*.

`ChatThread` still mounted its own `BackgroundLayer`: a second copy of the image plus a
`--canvas` scrim at `1 - wallpaper_conversation_visibility`. At the shipped default
(`0`) that scrim resolved to **opacity 1.0** — the whole transcript covered by solid
canvas. The "参数选择时露出原貌" detail was the parameter dialog unmounting the page.

Both layers are gone, not retuned. There is now one picture (`body::before`), and
`wallpaper_conversation_visibility` is a second alpha applied to it while a
conversation is open. `chat-background` / `chat-background-scrim` no longer exist, and
the browser gate asserts their absence plus the computed alpha on entry (80 → 25).
The same pass removed the rounded left edge on the chat surface: the radius belongs to
the composer and message surfaces, not to the seam between two columns, which is what
made the pane read as a floating card.

### Added — web search is usable out of the box (2026-11-30)

Search shipped **on but dead**: it needed a user-supplied endpoint, so the only way to
use it was to stand up SearXNG. It now has a provider catalogue
(`core/web_search_providers.py`) with a keyless default — Wikipedia — plus DuckDuckGo,
SearXNG, Tavily and any compatible endpoint. `web_search_enabled` defaults to `True`;
the in-app switch is the user's own choice. Every call is still approved individually.

Three defects were found by running it rather than testing it:

- **Wikimedia answers `403` without a User-Agent.** Remote providers now send one
  honest identifier with a project URL instead of impersonating a browser.
- **`trust_env=False` was applied to outbound traffic.** §2.10 protects *loopback*
  probes; forcing it on a public provider made search time out on every machine that
  can only reach the internet through a system proxy while `curl` through that proxy
  returned 200. Loopback endpoints keep `trust_env=False`; public providers honour the
  proxy. Red-green verified by restoring the wrong value (`assert False is not False`).
- **`web_fetch` had the same proxy mistake**, and accepted any host (audit M4). It now
  refuses `169.254.0.0/16`, IPv6 link-local and `metadata.google.internal` — the cloud
  credential endpoints — while keeping loopback and private-LAN URLs working.

`open_path` (audit M6) now refuses executable suffixes: `ShellExecuteW` on `.exe`
*starts a process*, and every caller is a "reveal in folder" button, so a click would
have been the only thing between a path and code execution.

### Changed — projects own their section (2026-11-30)

*"项目区虽然独立规划出，但是仍然可以通过对话进行项目新建"*. The creation item is gone
from the conversation `⋯` menu; `project-create-open` in the Projects header is the
only entry point. Moving an existing conversation into a project stays on the row
(`chat.projectAssign`) because that is the conversation's own property.
`test_frontend_contracts.py::test_project_creation_has_exactly_one_entry_point` pins
both directions, and the browser spec — which had kept clicking the removed menu item
without being re-run — now asserts the menu no longer offers it.

### Fixed — projects, consent and voice

- **A project's working folder becomes `tool_root` on assignment too**, not only on
  creation; leaving or deleting a project clears only the *inherited* folder.
  Per-project "new chat" and folder editing exist; the folder is required to create
  a project from the UI.
- **The consent dial reaches chat.** `/api/chat/tools/execute` and `/preview` accept
  `permission_level`; `full` no longer requires an authorized folder; the composer
  has a permission pill. `web_search`/`web_fetch` still ask every time at every level.
- **Rootless tools are declared without a folder**, so search, memory and thinking
  are usable in a plain chat instead of the pill being a no-op.
- **Voice has its own settings section** with a microphone test and a TTS preview;
  dictation errors are rendered in the composer; audio attachments are transcribed to
  text (no audio bytes in the database); read-aloud strips Markdown; `speech_tts_auto`
  reads each completed reply once.

### Changed — the agent capability moved into chat; two pages deleted (2026-11-28)

- **The Agent workbench page is gone.** It was the wrong shape: a separate screen
  with a required folder and a "task" box, as if the capability were a lab bench.
  Chat already ran a multi-turn tool loop with per-call approvals, so the page only
  added a second conversation surface. `/api/agent/*` and its client stay as the
  documented external run API (six methods recorded in `INTENTIONALLY_UNWIRED` with
  that reason).
- **Compare and dashboard pages deleted.** Compare was a read-only experiment that
  persisted nothing and could not call tools; the dashboard duplicated the toolbar
  capsule. Four lifecycle actions that lived *only* on the dashboard — restart,
  remove, instance diagnosis, copy launch command — moved to a new **Instances** tab
  on the observability page, next to the logs that make their effects visible. The
  zero-call gate caught their loss the moment the page was deleted, which is how the
  capability regression would otherwise have shipped.
- **The parameter editor is a group rail + one group at a time.** Eight entries on
  the left (with parameter counts), a single column of `label … control` rows on the
  right, and a search that spans every group instead of filtering the selected one.
  The 92-control scroll was the "又臭又长" complaint.
- **Parameter memory.** The editor remembers the values a model was last launched
  with, keyed by runtime + model path, and offers a one-click restore/clear. Stored
  in `localStorage` only (documented): the config file is application settings and
  per-model launch drafts would grow it without bound.
- **Presets can finally be used.** "Open in parameter editor" applies the whole set
  through a handoff slot; "Launch with this preset" starts an instance through the
  same preflight gate. Until now `presetsApi` had no caller outside the presets page
  — editable, clonable, exportable, unusable.
- **Composer pills are icon-only.** A 28px square with an active-state dot replaces
  the glyph-plus-label button; the name lives in the tooltip and `aria-label`.

### Added — workbench run options and multiple knowledge bases (2026-11-28)

- **The Agent workbench can bind MCP servers and enable tool packs.** Both were
  backend-only; the start form now offers them, and an untouched form sends a
  byte-identical request (`mcp_server_ids` only when non-empty,
  `include_tool_packs` only when true) — pinned at the object level with
  `Object.keys` and on the wire with a captured request body. A server disabled
  on the Tools page after being ticked is dropped from the payload instead of
  being silently ignored by the backend. Adding the workbench to the axe page
  list surfaced a real `scrollable-region-focusable` defect on the event console
  (tall enough to scroll, no keyboard entry point); fixed with a focusable,
  labelled region rather than by removing the page from the gate.
- **A conversation can bind up to 8 knowledge bases.** `knowledge_base_ids`
  lands as a lazily-migrated JSON column and is mirrored both ways with the
  legacy `knowledge_base_id`, so old clients keep working and the two channels
  cannot drift. Retrieval is one `search_many` call: embeddings batched per
  embedding model, passages de-duplicated by `(base_id, chunk_id)`,
  score-ordered, and **capped at the single-base budget** — binding more bases
  must not push the chat history out of the context window, and the UI says so
  in the selector. A broken base no longer kills the turn: the rest are searched
  and the skipped ones are named in a new CORS-exposed
  `X-LunarShroud-Knowledge-Notes` header. Citations and the Markdown export
  attribute each passage to its base.

### Added — agent tools, MCP and the composer pills (2026-11-28)

The "model can act" surface was rebuilt, tripled, and moved into the chat
composer. Three channels now exist, and every one of them reuses the guards the
originals already paid for:

**16 built-in tools.** `backend/core/agent_declarations.py` declares them; the
frontend mirrors the same name set in `ui/src/lib/ported/chatTools.ts`, and a
contract test fails the moment the two drift. The 1.0 module had only three
read-only tools and 2.0 carried exactly that. Added `list_directory`,
`get_file_info`, `create_directory`, `move_path`, `sequential_thinking` and
three persistent-memory tools. Every path tool resolves through the same
`resolve_inside` sandbox as the originals; write-class tools — including memory
writes — ask on **every call**; and the memory tools manage the same
`chat_store` the memory panel shows, so an approved note is exactly the text the
panel will later display.

**MCP.** A client for servers *the user already runs*, never an installer:
`mcp_registry.py` (the registry is `mcp_servers.json` inside the data directory;
stdio / SSE / streamableHttp; loopback-only URLs unless
`LUNARSHROUD_ALLOW_REMOTE_ENGINES=1`; env values masked on every response path),
`mcp_client.py` (newline-delimited JSON-RPC over stdio, httpx for HTTP;
`shell=False`; `which_on_path` re-resolution at **every** spawn — a planted
same-named executable in the backend's working directory is refused, measured;
`sanitized_child_env()` base plus the user's env on top; 1 MiB line and 32 MiB
session budgets; a timeout kills the whole process tree; `trust_env=False`,
`follow_redirects=False`) and `mcp_tools.py` (wire names
`mcp__<server>__<tool>`, at most 63 characters, deterministic dedupe computed
across all enabled servers; a 60-second listing cache; MCP calls always grade
**high**, so `delegate` asks every time; `disabled_tools` is filtered at
declaration and still refused, readably, at execution;
`disabled_auto_approve_tools` never session-approves). The global gate
`mcp_enabled` defaults to **false**, and the session binding is the
conversation's `enabled_mcp_servers` parameter.

**Tool packs.** A second no-code channel: drop
`DATA_DIR/tools/<pack>/tool.json` (name / description / command / args / env)
into the data directory. Enable state lives in `tools-state.json` — the user's
manifest is never rewritten; packs start **disabled**, and a pack whose command
cannot be resolved is refused enable instead of enabled-and-broken. Execution
uses a fixed argv (the model supplies no arguments this round — model-provided
argv is the first source of command injection), the `minimal_child_env()`
allow-list plus the manifest env, no shell, and re-resolves `argv[0]` on every
run. Wire name: `tool_<pack>`.

**One catalogue API.** `GET /api/tools/catalog` serves builtins, MCP servers and
packs in a single reply and is cache-only by contract — zero spawns, zero
network on a GET. Alongside it: MCP CRUD
(`POST/PUT/DELETE /api/tools/mcp-servers`, `/probe`, `/refresh`) and pack
enable/scan. The new **Tools page** (nav: 工具, wrench icon) renders that reply:
a built-in grid, MCP server management (add / edit / delete / probe / refresh,
env masked) and a tool-directory section showing the pack path with an
"open folder" action.

**The composer pills.** The chat input is now the first-class surface for what a
conversation may reach: 工具 (a builtin checklist over the real catalogue plus
MCP binding rows and a manage entry), 联网搜索 (rendered only when the global
gate could actually pass; the tooltip names the endpoint host), 知识库, and
Agent (the tooltip states the global consent level). Every pill writes through
the same conversation-params path the right-hand inspector uses — no parallel
store — and a new `enabled_tools` conversation param means absent = all tools,
`[]` = none, a list = exactly those. A live status strip above the composer
announces in-flight calls (300 ms debounce, `aria-live="polite"`); it informs,
it never decides.

**Approval hardening.** A pending card stays pinned expanded and auto-scrolls
into view once. A third decision — 「本会话总是允许此工具」 — grants in-memory,
per conversation, and is offered **only** for the 16 static built-ins (never for
`mcp__*`, `tool_*`, `web_search` or `web_fetch`, whose consent is per call). The
auto-run loop it unlocks is capped at 8 executions and aborts on Stop.

**`web_fetch`** (landed with the backend wave, recorded here because it
completes the same surface): a second network egress sharing web_search's gate,
any http(s) URL, per-call approval showing the full URL, redirects refused
(pinned against a real loopback 302 server), 256 KiB response cap.

**The Agent workbench start route** accepts optional `mcp_server_ids` /
`include_tool_packs`. The backend wiring is done; the UI picker is not built
yet, and the docs describe the API surface, not an interface that does not
exist.

### Changed — tree hygiene alongside the tools round (2026-11-28)

- The `api.*` i18n namespace is gone: zero `api.*` keys remain in any of the
  three dictionaries.
- Module docstrings under `backend/api/` no longer point at the excluded
  internal roadmap ("ROADMAP §P1") — the §2.34 class of defect, in source
  comments this time.
- `backend/api/__init__.py`'s domain list and `__all__` now match the routed
  modules (`chat_instances` left with the deleted 1.0 iframe; the domains added
  since 2.0 listed, `tools` included).
- `docs/README.md` gained the two indexes it was missing: `ASSETS.md` (asset
  licensing and icon regeneration) and the dated RAG design notes under
  `docs/design/`.

### Fixed — the first full browser run on a real desktop (2026-11-28)

- `POST /api/computer/capture` returned a **500** when the Win32 driver was
  registered but the session could not reach the desktop (a bare
  `RuntimeError("BitBlt failed …")` escaping the policy layer). The policy now
  wraps any driver failure into `ComputerUseError("screen capture failed: …")`
  (cause chained), so every route answers a readable 400 — AGENTS §2.39.
  Pinned by `test_a_driver_failure_is_a_readable_error_never_a_raw_exception`.
- `nav-order.spec.ts`'s exact navigation list did not know about the new Tools
  page; `settings-search.spec.ts` still asserted the pre-consent-levels copy
  block. Both updated to the current reality, and the ten i18n keys orphaned by
  that copy's removal (`settings.securityAlwaysAsk*` / `securityNoBypass`) are
  deleted from both locales.
- `computer-use.spec.ts` assumed "source run ⇒ no screen driver" — false on any
  machine with a desktop session (§6.9). It now branches on the observed
  `driver` state and restores the shipped default in `test.afterEach`, so a
  failing test can no longer leak `computer_use_enabled: true` into later specs
  on the shared backend (measured: it cascaded three failures across runs).

### Added — agent tool consent levels (2026-11-27)

Four tiers, replacing an arrangement where "every write asks" was the only policy
and the Security page stated, as a product fact, that no bypass existed. That was
true of the code and false as a policy: an agent workbench needs a middle setting
and an explicit high-trust setting, and a tool that cannot be trusted by degree
sends people looking for a looser one.

| Level | Asks | Confined to the authorized folder |
|---|---|---|
| `request` (default) | every write and command | yes |
| `delegate` | only when `preview.risk == "high"` | yes |
| `auto` | never | yes |
| `full` | never | **no** |

`auto` and `full` are deliberately different: "stop asking me about the folder I
picked" and "I no longer care which folder" are different decisions, and the level
that grants the first must not silently grant the second.

**No level changes four things**, because they are integrity checks rather than
trust decisions: `argv[0]` is still resolved through `which_on_path` (a bare name
handed to `CreateProcess` lets the *parent's* cwd decide what runs); child
processes still get `sanitized_child_env()`; commands still run without a shell;
and UNC paths are still refused at every level, including `full` — a network share
is an outbound connection, which is a different question from which local files
the model may name. An unknown level is refused rather than coerced.

The level is stored **on the run**, so a change mid-run affects the next tool
rather than retroactively re-gating work already planned.

Two defects found while building it, both by tests written for this change:

- **`full` reported the wrong path.** `read_file` returns a path relative to the
  root it was given, and `full` rebases the root to the target's parent — so the
  tool result said `note.txt` for a file several directories away. The transcript
  and the log would both have named a path that exists nowhere the user can look.
- **The first version of the tier tests could not tell `full` from broken.** Every
  assertion was a refusal. `test_full_accepts_an_absolute_path_outside_the_root`
  and `test_full_reports_the_path_it_actually_read` assert the positive behaviour,
  because a suite that only checks refusals passes when every path is rejected.

### Added — 1.0 surfaces that 2.0 dropped (2026-11-27)

Each of these had complete backend support and complete bilingual copy, and no
renderer. The i18n keys were the map: an orphaned key group is a feature a
translator was paid for and a user cannot reach.

- **First-run setup banner** (`setup.*`, 6 keys) with 1.0's two variants — no
  server, and server-but-no-model-directory — and its two actions (settings,
  guide). It also fixes the detection: a **registered runtime** with a non-empty
  executable path counts as configured, which 1.0 got right and 2.0 reduced to
  "is `llama_server_path` non-empty".
- **Pre-launch gate** (`preflight.*`, 6 keys). Both launch paths used to render the
  checks inline and `return` on a blocking one — pressing Launch did nothing at
  all, with no dialog and no navigation. They now open a dialog the user answers;
  warnings offer "launch anyway", a blocking error does not (it would fail anyway).
  A failed preflight itself still does not block: that is a diagnostic failure, not
  evidence the launch is bad.
- **Diagnosis dialog actions** (`diag.openLogs`, `diag.openGuide`). "Open logs"
  hands the instance id to the log panel, which is why it is a handoff and not a
  link: navigating alone lands on whatever was selected last, and a *failed*
  instance is by definition not in the running list the picker showed.
- **Six built-in prompts** (`chat.prompt*`, 12 keys). Explain / Review / Tests /
  Summarize / Translate / Debug, rendered above the saved list and inserted at the
  caret through the same path a saved prompt uses.
- **Ctrl+L model picker** (`picker.*`, 9 keys) plus the toolbar capsule as its
  second entry point. Arrow keys move the highlight without re-rendering the list;
  selection commits on click.
- **Model detail: copy path and launch now** (`models.copyPath`, `models.launchNow`),
  with companion files explaining why they cannot be launched instead of offering a
  button that fails one step later.
- **Copy with thinking** now emits `<label>\n\n<reasoning>\n\n<content>`, 1.0's
  format, instead of `…\n\n---\n\n…`. The `---` was lost the moment the text was
  pasted somewhere that renders markdown as a rule, and is noise where it does not.
  The label is translated; 1.0 hard-coded English "Reasoning" even in the Chinese UI.

### Added — data the backend already computed

- **GPU process table** in the monitor. `main.py` has passed the launcher's own
  instance PIDs into `gpu_processes` since the monitor was written, and
  `GpuProcess` has been in `types.ts` the whole time; nothing rendered it. Follows
  1.0's rule: show only the launcher's own processes when there are any, otherwise
  show everything. A driver that reports a process without its footprint shows
  `N/A`, not `NaN GB`.
- **Runtime device table** — `devices`, `backend.family`, `probe.option_count` and
  `domains` were all in `RuntimeProfile` and all unrendered, so "which build am I
  running and which devices does it see" required opening `runtimes.json`.
- **The native context ceiling is real.** The parameter page had
  `const nativeContext = 0` with a comment saying the fix was "one backend field".
  That field now exists (`context_length` on the VRAM estimate, read from the GGUF
  the estimate already opens), so the `ctx_size` warning and the field's `max`
  finally engage.

### Fixed — two defects found while wiring the above

- **The VRAM estimate ignored the form.** It sent only `model`, so
  `estimate_for_model` fell back to `ctx_size=8192` / `f16` caches regardless of
  what the user had selected. The KV term is linear in `ctx_size` and halves again
  with a `q8_0` cache, so the panel could report "fits comfortably" for a
  configuration it had never estimated. It now sends the current values.
- **"Native context unavailable" only appeared when the estimate succeeded** — that
  is, never in the case where the model could not be probed and the ceiling was
  genuinely unknown. Moved out of the success branch.

### Fixed — controls that were rendered but did nothing

- **`chat_stats_mode`, `chat_tool_display`, `chatRightView`.** All three were
  written by the settings sheet, validated by the backend and persisted to
  `config.json`, with no reader: the first had no consumer at all, the second's
  receiving component accepted a prop its caller never passed, and the third was a
  persisted store value no component read. All three now work; `chatRightView`
  drives the inspector's 1.0 two-view split (Configuration / Integrations).
- **`window.prompt` in the runtime-rename control.** WebView2 returns `null`
  immediately, so rename was a silent no-op in the packaged build. Replaced with an
  inline row — the pattern `ChatSidebarList` had already proved.
- **Four client type lies** corrected against their routes, and
  `GET /api/skills/{id}` given the client method it never had.

### Changed — the gates that let this happen

- **The version gate read five places.** It now reads eight (both lock files, both
  `package.json` files, both READMEs) and rejects a document that calls a
  superseded version current.
- **New gate: a config key the UI writes must be read outside the settings sheet.**
  It strips comments before matching — the first version matched prose and passed
  on a key that had already been unwired. Keys whose consumer is not the React
  layer are listed with a `backend:` / `shell:` prefix and a reason.
- **The client-method sweep now scans `lib/agent/client.ts`** as well as
  `lib/api/index.ts`. It immediately found three methods that had been invisible to
  both the sweep and its freeze list.
- **Deleted paths that pointed at the 1.0 tree**: five root `package.json` scripts
  running `node --test frontend/tests/*.test.mjs`, both READMEs' `Push-Location
  frontend` blocks, and `ui/scripts/port-locales.mjs` (whose own header said to
  delete it in the change that removed the old frontend).

### Removed — repository cleanup (2026-11-27)

Three independent audits (backend, frontend, docs/directories) were run to answer
one question: what is in this tree that nothing uses? Everything below was
confirmed to have **zero** production callers before deletion; nothing was removed
because it "looked old".

**Two settings that changed nothing.** `web_search_timeout_seconds` and
`model_download_max_bytes` were rendered in Settings, validated, persisted — and
ignored, because `core/web_search.py` used its own 10-second constant and
`core/model_download.py` compared against its own 32 GiB constant. Both now read
the configured value (clamped where it is used, since the config file is
hand-editable). A user who set "3 seconds" or "1 MiB" was silently getting 10 and
32 GiB.

**Backend symbols with no caller:**

- `engine_client.collect_chat` — a second copy of `chat_collect.collect_reply`,
  plus `_merge_calls` (byte-identical to `chat_collect`'s), `estimate_tokens`,
  `estimate_messages`, `probe_sync`, and the ratios they used (~180 lines).
- `schedule_rules.missed_occurrences` and `month_bounds` — neither is called;
  the first claimed to be "used for reporting" and nothing reports.
- `gguf_probe.clear_vocab_cache`, `server_probe.clear_devices_cache` — reachable
  twins of the sibling `clear_*_cache` functions, with zero references anywhere.
- `main._runtime_error` — byte-identical duplicate of `api/runtimes.py`'s.
- `Instance._stderr_thread` (declared, never assigned or read) and the
  per-instance `subscribe_status`/`unsubscribe_status` pair — a second
  notification mechanism with no subscriber; `/ws/instances` uses the
  manager-level broadcast. Its two tests now assert that channel instead.

**Frontend dead weight:**

- `features/chat/queries.ts`: six hooks (`useCreateConversation`,
  `useUpdateConversation`, `useDeleteConversation`, `useBranchConversation`,
  `usePromptLibrary`, `useConversation`) that no component imported — the sidebar
  calls `chatsApi` directly. 119 → ~35 lines.
- Five dead store members (`setInspectorWidth`, `setSettingsTab`,
  `UI_STORAGE_KEYS`, `selectChatInstances`, `useInstance`, plus
  `InstanceState.updatedAt`, which was written and never read).
- Five `export { X };` tails whose `X` nothing imported from that module.

**A documented route that only the deleted 1.0 frontend used:**
`backend/api/chat_instances.py` and its client method are gone. It served the
iframe embed, which 2.0 removed; the gateway has its own model listing.

**Docs deleted as stale and internally contradictory.** Five internal files went:
the evolution index (still at 0.9.0-beta.1 and still describing a dual-channel
product with an installer), a completed chat-parity plan whose own exclusion note
said it only misleads, a finished handover task queue that asserted "this is not a
git repository" about a repository with 28 commits, the fork/publish record, and a
gitignored `CLAUDE.md` describing the 0.9 installer pipeline. Their names are not
repeated here: a changelog entry that points at a deleted file sends the reader to
a 404.

**Three published files pointed at paths that do not exist** — the audit found
these are what a reader actually follows, so they were fixed rather than deleted:
`ASSETS.md` named `frontend/assets/logo.png` (now `ui/public/logo.png`),
`tools/README.md` named `frontend/tests/browser/` (now `ui/tests/browser/`), and
`docs/ARCHITECTURE.md` said "the frontend is static HTML/CSS/JavaScript" in a
document whose own first section says it is React.

**Two documentation statements were made false by this release:** the Security
page said the approval prompt could not be turned off (four levels now exist), and
`docs/AGENT_WORKBENCH.md` opened with "every write and every command asks first".
Both now describe the level table and, separately, the four guards that no level
changes.

**`AGENTS.md` §5 was an entire section about deleted code.** It described
`panel_views.emptyStateHtml`, `renderSidebarList`, `appCtx.refreshList()`,
`.panel-list-item` — every symbol zero-hit in `ui/src` since `frontend/` was
removed. §2.27 had the same problem plus a claim about the browser gate that is no
longer true. Both were rewritten against the React tree; the principles survived,
the 1.0 vocabulary did not.

### Verified

```text
python -m pytest backend/tests -q        → 1701 passed, 1 skipped (2m32s)
python -m ruff check backend tools       → All checks passed
cd ui && npm run build                   → typecheck + vite build clean
cd ui && npx vitest run                  → 160 passed (8 files)
python tools/check_release_mirror.py     → CLEAN (367 files)
```

The two new gates were red-green checked: removing `timeout=` from the search call
makes the enforcement gate fail naming `web_search_timeout_seconds`, and reverting
`ui/package.json` to an old version makes the manifest gate name that file.

### Fixed — the chat background image never displayed (2026-11-28)

Reported from real use with screenshots: a background set in Settings showed
nothing. Both delivery paths were dead, and neither threw an error.

- **Thread background.** The layer is `position: absolute; z-index: -10` inside the
  transcript container, which was `position: relative; z-index: auto` — **not** a
  stacking context. So the layer joined the *root* stacking context and painted
  before the opaque backgrounds of non-positioned ancestors (`--chat-well` on the
  page shell, `--canvas` on the app root): the picture was drawn and then covered.
  Reproduced with a runtime-generated diagnostic stripe image — the layer existed,
  1165×824, `backgroundImage` set, screen uniformly grey. Fixed with
  `isolation: isolate` on the container; verified in a real browser: stripes
  visible, scrim applied.
- **Whole-window wallpaper.** `body::before` painted the picture, but every pane
  (`--panel`, `--chat-well`) painted its full opaque theme colour on top — "铺满整窗"
  was true of the layer and false of what anyone could see. Fixed by deriving
  translucent surface tokens with `color-mix` from the **current** theme value when
  the wallpaper is on (one code path for both themes, recomputed on theme switch);
  `--surface` stays opaque so messages remain readable.
- A connected defect: with the whole-window wallpaper on, the picture painted
  **twice** (fixed layer + thread layer, different `cover` geometry, a seam at the
  pane edges). The thread layer now keeps only its readable scrim when the
  whole-window mode is on.

### Fixed — tool calling: the silent dead state and the copy that pointed nowhere (2026-11-28)

Reported alongside the background issue, with screenshots: Agent 模式 checked, no
tool folder selected, and the model had no tools at all. That is exactly what the
code does — `chatToolDeclarations` returns `[]` without an authorized folder, so a
checked box with no folder declared **nothing**, silently. Three fixes:

- **The state is now named where it happens.** The tool folder bar (and the
  inspector's Agent 模式 checkbox) shows an amber warning when Agent 模式 is on
  without a folder: "不选目录时不会声明任何工具（读文件、写文件、运行命令都不可用）".
  Verified in a real browser: checking the box with no folder shows the warning.
- **The stale copy is gone.** `chat.toolNoRoot` said "点击工具栏的「工具目录」先授权"
  — the toolbar has no such button (the button lives in the bar itself). Replaced
  with copy that describes what a folder enables, in both languages.
- The folder bar now receives the conversation's `agent_mode` so its warning can
  reflect the actual state instead of guessing.

Also verified while here: `web_search` returning "I cannot access the internet" with
no endpoint configured is the designed triply-gated behaviour, not a tool bug.

### Packaged (2026-11-28)

Rebuilt and re-verified end to end — this zip is the first to contain everything
above:

```text
release/LunarShroud-2.1.1-portable-x64.zip   40.7 MiB, 772 entries
  zip      sha256 00ca47586de74d9d2f450892319c6fddb42340deef57ec25e184f0cc895cf583
  launcher sha256 068e3cb6069a01bfc75d194d7b5fa70fbb022c33e1009c82ab89a73cece92611
  backend  sha256 74269ee24141a2b1670a21fc00ff7cda212392f34fd9d127783f20b2d5b6bb84
```

`ui/dist` was confirmed newer than every frontend edit **before** the launcher
build (the previous round nearly shipped a stale embed), and the fixes were
confirmed present in the shipped assets (`不会声明任何工具`, `relative isolate`).
Extracted to a clean directory: window created and visible, backend startup
complete, WebSocket accepted, no-token 401 / forged-session 404, `data/` beside the
extraction, taskkill leaves zero processes, maintainer's `%LOCALAPPDATA%` config
untouched.

Real backend (`tools/dev_backend.py`, isolated data dir) driven with Chromium:
the four consent tiers render and a click saves (`persisted: delegate` read back
from `/api/system/config`); an unknown level answers 400; the GPU process panel
renders; Ctrl+L opens the picker; the inspector renders both views; the built-in
prompts are listed. **Console errors: none.**

### 2.2 waves 5–7 — voice, the browser decision, computer use (2026-11-26)

Voice, the built-in-browser decision, and computer use.

#### Added — voice (wave 5)

- **Speech-to-text through an engine the user runs**, not a bundled model. Whisper
  is a different binary with a different API, and every local option
  (faster-whisper, openai-whisper) pulls in torch and CUDA wheels that would take
  the portable package from 40 MB to gigabytes — `AGENTS.md` §4 rules that out.
  Users who want local speech already run a whisper.cpp or faster-whisper server;
  both expose `/v1/audio/transcriptions`, so the launcher registers one like any
  other engine and asks it.
- **Recording is local.** `MediaRecorder`, not `SpeechRecognition` — the latter is
  backed by Microsoft's cloud in WebView2, which would quietly break "everything
  stays on this machine".
- **Text-to-speech uses the system voices** (`speechSynthesis`): no model download,
  no network. The voice list is read through `voiceschanged` because Chromium
  populates it asynchronously — reading once at mount finds nothing.
- The microphone renders **only** when an engine is configured and the webview
  exposes both `MediaRecorder` and `getUserMedia`.

#### Decided — no built-in browser (wave 6)

Loading an arbitrary site inside the app requires widening `frame-src` on the very
WebView that carries the session token and the management UI, and `iframe` is not
an alternative (most sites send `X-Frame-Options: DENY`). External links keep going
through `open_external_url` (`ShellExecuteW`) to the system browser, with
`on_new_window` registered so `target="_blank"` reaches it. Two gates now fail if
anyone adds a remote origin to `frame-src` / `connect-src`, or removes the
new-window handler.

#### Added — computer use (wave 7)

Screen capture and input injection behind four boundaries, each a separate
mechanism rather than a flag:

1. **Off by default.** Every route is a 403 while `computer_use_enabled` is false,
   and the panel does not mount.
2. **The allow-list is necessary.** The foreground process must match it; an empty
   or unknown process name is refused rather than guessed.
3. **The never-touch list wins over the allow-list.** `cmd`, PowerShell, terminals,
   `regedit`, `diskpart`, password managers and the logon/elevation UI are refused
   *even when allow-listed* — approving Notepad must not become approving "Notepad,
   then whatever it opens".
4. **The escape hatch is checked before every injection.** A pointer in any screen
   corner revokes control for that action; an unreadable pointer counts as revoked.

Coordinates are **refused, not clamped**, when they fall outside the capture they
claim to come from — clamping turns a model's arithmetic error into a click
somewhere it did not intend. An unknown action kind is refused rather than ignored,
because silently doing nothing teaches the model that its call succeeded.

The policy (`backend/core/computer_use.py`) is pure logic over an injected driver,
so all 46 boundary tests run without a display.

**The driver is real, not a stub.** `backend/core/computer_use_win32.py` reaches GDI
and `SendInput` through `ctypes` — the backend is a separate process from the Rust
shell, so a Rust command would have needed a new IPC channel with its own auth. It is
registered at startup by `lifespan`, and a platform without it reports `driver:
false` instead of pretending the switch works.

#### Verified against the real desktop

```text
driver registered at startup            → /api/computer/status {enabled:false, driver:true}
capture, feature off                    → 403
capture, no allow-list                  → 403 "哔哩哔哩.exe is not on the allow-list"
                                          (the refusal names the real foreground process)
capture, allow-listed                   → 200, 1707×1067, 751,943-byte PNG,
                                          every chunk CRC valid
act, approved:false                     → 403 "this action has not been approved"
act, approved:true (move to 300,300)    → 200, pointer really moved, then restored
act while pointer in a screen corner    → 403 "control was taken back", pointer unchanged
```

`type` uses Unicode injection (layout-independent, so CJK is typed as itself); `key`
presses in order and releases in reverse so `ctrl+shift+s` is not seen as three
separate shortcuts. A key name the table does not know is refused rather than
skipped.

#### Two defects found while building the driver

1. **`GetDC` lives in `user32`, not `gdi32`.** Binding it on gdi32 raised
   `function 'GetDC' not found` at construction — caught because `build_driver()` was
   exercised directly instead of only through a mock.
2. **A `GetDIBits` DIB is bottom-up by default.** Without a **negative** `biHeight`
   the capture is vertically mirrored and every click lands at the mirrored y.

Neither is reachable through a fake driver, which is why the driver was run against
the real desktop before this entry was written.

#### Gates

```text
python -m pytest backend/tests -q             → 1658 passed, 1 skipped
python -m ruff check backend tools            → All checks passed
cd ui && npm run build                        → typecheck + build clean
cd ui && npx vitest run                       → 160 passed (8 files)
cd ui && npx playwright test                  → 55 passed, 1 skipped
python tools/check_release_mirror.py          → CLEAN (365 files)
```

New gates: `test_no_remote_origin_is_allowed_to_frame_or_connect` (red-green checked
by adding `https://example.com` to `frame-src`),
`test_the_shell_opens_external_links_in_the_system_browser`,
`test_computer_use.py` (38 policy assertions), `test_computer_use_api.py` (8 route
assertions), `test_computer_use_win32.py` (8 driver/encoder assertions, including
PNG chunk CRCs and a red-green on the colour type), and four browser specs for the
disabled/enabled states.

#### A process failure worth recording, again

The first computer-use browser run failed because the dev backend was still the
process started **nine minutes before** the route file was written: `/api/computer/status`
answered `unknown endpoint`. This is the second time in this session that a stale
process produced a "product defect" that was really a stale process — the first was
a stale `ui/dist`. **Check what is actually running before believing a red test.**

#### Packaged build rebuilt and verified for waves 5–7

```text
backend   PyInstaller onedir, run from backend/ (see below)
launcher  cargo tauri build --no-bundle (CARGO_TARGET_DIR outside the repo)
zip       40.7 MiB, 772 entries
  sha256 (zip)      4db7a01101d2ffce010358c6d389bceb2430c53658796b11b580736cafa267b0
  sha256 (launcher) 47d7aa9663484f80def6269aac7f29697882ad86e9c9ebc0d0714a10308887e5
  sha256 (backend)  46914c993d1aaaeaba0a6c1592d0328054474afb8a420ef867327cfe22d98bd1
```

Extracted to a clean directory and driven through the real UI/API:

```text
launcher-boot.log
  setup: main window created · hwnd=0x1210c0 visible_before=true visible_after=true
backend.log
  computer use: Win32 screen driver registered
  Uvicorn running on http://127.0.0.1:17520
  "WebSocket /ws/instances" [accepted]
GET /api/computer/status without a token  → 401
GET /api/computer/status with the token   → {enabled:false, driver:true}
                                  ← ctypes binds GDI/SendInput inside PyInstaller
capture while disabled                    → 403
capture with an empty allow-list          → 403 "<foreground>.exe is not on the allow-list"
capture, foreground allow-listed          → 200, 1707×1067, 1,735,101-byte PNG,
                                            chunks IHDR/IDAT/IEND, all CRCs valid
act while pointer is held in a corner     → 403 "control was taken back"
```

#### Three defects this packaging round found

1. **`PyInstaller` was run from the repository root**, so it wrote `<repo>/dist/`
   and left the **previous** build in `backend/dist/`. The deployer copied the stale
   one and the shipped exe was missing `computer_use_win32`, `model_download` and
   `computer_use` entirely. Nothing failed: both directories are a valid onedir
   runtime, `build.rs` was satisfied, and every unit test passed. Caught by reading
   the exe's mtime (nine minutes older than the source) and searching the binary for
   the new module names. Pinned by
   `test_a_built_runtime_is_not_older_than_the_source_it_ships`, and
   `docs/BUILDING.md` now says the `Set-Location backend` is load-bearing.
2. **The corner escape hatch was single-sample and therefore unreliable.** Measured
   on a real desktop: an injected move to `(0, 0)` read back `(1, 1)`, then
   `(0, 46)`, then `(0, 7)` — a foreground application with mouse capture was moving
   the pointer. A single read either misses the gesture or fires on a transient.
   The check now takes three samples and requires **all** of them inside the corner
   region; a user holding the pointer there satisfies it, an application nudging it
   does not. Two tests pin it (jitter is not a gesture; one corner sample is not
   enough), both red-green verified.
3. **`docs/BUILDING.md` was ambiguous about where the runtime lands**, which is what
   produced defect 1. It now states the consequence explicitly.

#### Not verified

- **`type` and `key` were not exercised against a live application.** They are
  structurally verified (Unicode event pairs, press/release order, an unknown key
  refused) but nobody has typed into a real window through this path. `move` and
  `click` were verified end to end on the real desktop.
- **Multi-monitor capture is not implemented.** `monitor != 0` is refused rather than
  silently treated as the primary display, so a user asking for monitor 2 is not
  shown monitor 1 and told it worked.
- **Some windows capture black.** `CAPTUREBLT` includes layered windows, but hardware
  overlay surfaces (certain video players) do not composite into a GDI capture. That
  is a documented Windows limitation, not a defect here.
- **No live transcription.** There is no whisper server on this machine, so the
  transcription path is verified against a stand-in HTTP endpoint that records what
  it received; it was not run against real audio.
- **TTS was not heard.** The hook and the settings are wired and typechecked; nobody
  has listened to a reply being read out.
- **The packaged build was not rebuilt** after waves 5–7. The driver is inside the
  Python backend, so it will ship with the next PyInstaller build without further
  change — but that has not been run.

### 2.2 wave 4 — the optional model downloader (2026-11-26)

The optional model downloader, built to the six constraints `docs/OFFLINE.md` had
written down before any code existed.

#### Added

- **`backend/core/model_download.py`** — one model file from a source the user
  types. Bytes stream to `<dest>.part` while a SHA-256 is computed; `os.replace`
  only after the digest and the declared length agree. A truncated body, an LFS
  pointer and a captive-portal HTML page all fail that check. The declared size is
  compared against what arrived, because a resume that transfers nothing is
  otherwise indistinguishable from a completed download.
- **`POST /api/models/download`** and **`/cancel`**. Three conditions are enforced
  in the route, not only in the UI: the feature is enabled, a directory is
  configured, and the request carries a URL. Missing any one means nothing is
  fetched.
- **Settings → General → Model downloads**, off by default: the switch, a target
  directory (empty falls back to the default model directory) and a per-download
  ceiling. The download entry point on the Models page **does not render** while
  the feature is off — a button that always answers 403 reads as a broken app, not
  as an opt-in feature.
- **A download dialog** that shows the finished file's byte count and SHA-256. It
  shows the digest as a fact the user can check; it does not say "verified",
  because the launcher verified that the bytes match *what arrived*, not that they
  are the file the publisher intended.

#### Bound, and tested as bound

- No built-in mirror: the module contains no remote host literal, and a gate reads
  it to keep that true.
- `follow_redirects=False` (a redirect is a different host than the one typed) and
  `trust_env=False` (an inherited proxy is not a host the user named).
- Cancellation is a marker file read fail-closed, and it is **not** a mirror
  failure. Worth recording: the first implementation **cleared the marker at the
  start of `download()`**, so a cancel that arrived while the transfer was running
  was silently erased — the cancel test caught it (`assert 'done' == 'cancelled'`),
  and the clear moved into the `finally` block.
- A 32 GiB ceiling checked against both the declared length and the bytes actually
  read, plus a free-space check before the first chunk.

#### Verified end to end, not only in unit tests

```text
disabled            → 403 "the model downloader is disabled; enable it in Settings"
enabled + download  → 200 {'bytes': 200008, 'sha256': '9fe9363a…', 'state': 'done'}
sha256 matches the source file byte for byte
404 source          → 502 "the source answered HTTP 404"
non-.gguf name      → 400 "the source URL must end in a .gguf file name"
remote cleartext    → 400 "plain http is only allowed for a loopback source…"
credentials in URL  → 400 "credentials in the URL are refused…"
after four failures → no .part files left behind
```

#### Deliberately not done

- **No search, no listing, no quantisation picker.** The user pastes a URL. A
  catalogue would need a remote service to keep current, which is the thing the
  offline contract exists to avoid.
- **No resumable transfer.** `.part` is removed on failure rather than kept: a
  resume needs an ETag/If-Range negotiation, and getting it wrong produces a file
  that looks complete and is not. Refusing to resume is the honest behaviour until
  that negotiation exists.
- **No background queue.** One download at a time, foreground. A background job
  needs persistence for "what was downloading when the app closed", which is a
  design of its own.

### 2.2 wave 3 — settings surface and chat preferences (2026-11-26)

The settings surface was eleven flat entries, ordered by when each feature was
built, with no way to find anything and ten chat preferences that existed on the
wire and nowhere in the UI. This wave groups it, makes it searchable, and wires
the chat side.

#### Added — settings surface

- **Grouped into four sections with a search box**: Personal (Profile / General /
  Appearance / Chat / Shortcuts), Connections (Local API / Server & ports / System
  & engines), Capabilities (Knowledge base / Scheduled tasks / Usage), Data &
  diagnostics (Security / Data / Developer / About). The search matches the
  translated label **and** a keyword list, so "rag" finds the knowledge base and
  "壁纸" finds appearance. A miss says "no matching settings" rather than showing
  an empty column that reads like a crash.
- **Profile** — your name and the assistant's, moved out of the Chat section: they
  are app-wide identity, not a property of one conversation. The config keys did
  not change, so existing values keep working.
- **Security** — one page that states which actions always ask (writes, commands,
  web search), plus the pre-launch guardrail. It deliberately offers **no** way to
  turn that off: a "run everything automatically" switch would demote AGENTS §2.37
  from an invariant to a suggestion.
- **Shortcuts** — what each key does. Only the send key is editable, because it is
  the only binding backed by a config key; the rest are listed, not promised.
- **Knowledge base** — a pointer to the per-base settings page, not a second copy
  of the same nine fields.

#### Added — chat preferences (10 new config keys, all closed sets)

`chat_queue_mode` · `chat_auto_scroll` · `chat_stats_mode` · `chat_show_model_name`
· `chat_show_reply_time` · `chat_tool_display` · `chat_paste_threshold` ·
`chat_share_draft` · `chat_width` · `chat_composer_position`

Every one is validated as a closed set or a bounded integer, matching the existing
`accent_preset` reasoning: a free string would let the UI render a value the
backend then rejects with 400.

- **Sending while a reply streams** now does something. `queue` holds the message
  and sends it when the turn settles (one per pass, so the second message's history
  is not built from a stale transcript); `steer` aborts and sends immediately, and
  the partial answer is still persisted. Before this the button was disabled and
  the follow-up could not be sent at all.
- **`chat_width`** overrides `--thread-max` on the transcript's own subtree, so
  messages and the composer move together and cannot drift out of alignment.
- **`chat_tool_display`** maps onto the reasoning panel's existing vocabulary;
  `chat_reasoning` still wins when set to an explicit expand/collapse, because it
  is the older, more specific choice.
- **Reply time and model name** are derived from real values (`stats.completed_at`,
  else send time + elapsed; the GGUF file name rather than an instance nickname)
  and omitted when unknown instead of printing "unknown".
- **Long pastes become `.txt` attachments** (`chat_paste_threshold`, default 4000,
  `0` disables). The length check applies to the *pasted* text only — a 5 KB paste
  into an existing draft must not move the text the user did not paste.
- **`chat_share_draft`** keeps a draft per conversation when off (previous
  behaviour — one global draft — is what "on" restores). Drafts are memory-only:
  an unsubmitted prompt is not saved content.

#### Fixed

- **Conversation export is no longer JSON-only.** 1.0 shipped Markdown and JSON;
  2.0 kept the JSON writer and left the two `chat.exportJson` / `chat.exportMarkdown`
  keys in the dictionary with nothing behind them. The export button now offers
  both. Markdown keeps reasoning in a collapsed block, citations as a numbered
  list, tool output as a quote, and names images instead of inlining megabytes of
  base64.
- **Five destructive actions asked for no confirmation** while smaller ones did:
  deleting a preset, a knowledge base, the whole launch history, a backup, and an
  instance. Each of their `*.confirmDelete` / `*.confirmClear` / `dash.confirmRemove`
  strings already existed in both dictionaries with no caller — the copy was
  written, the gate was not.
- **History "clear all" swallowed its errors.** It now reports them: a failed clear
  that looks like a success is worse than no button.
- **Four labels named the wrong thing.** The launch dialog's context-size field was
  labelled with the *port* help sentence ("leave empty and a free port is picked")
  and its GPU-layer field with "runtime (optional)"; the instance card repeated the
  port sentence over the context row; the model detail panel showed
  "Quantization" twice, once over a byte count; and the gateway log export said
  "CSV" while writing `.jsonl`. Wrong labels make a user fill in the wrong value,
  so these are defects even though nothing throws.
- **"Copy with thinking" copied only the answer.** `MessageRow` falls back to
  `navigator.clipboard` because `ChatThread` passes no `onCopy`, and that fallback
  ignored `includeReasoning` — the one button whose entire purpose is the reasoning
  text produced identical bytes to plain copy.
- **"Back to bottom" now exists.** `ChatThread`'s own docstring has promised it
  since 2.0 and `chat.scrollBottom` had no consumer; it renders only once the
  reader has scrolled away.
- **`persist_instance_logs` got a control.** The setting was persisted and honoured
  by the backend with copy in both dictionaries, and could only be changed by
  editing `config.json`.

#### Gates

```text
python -m pytest backend/tests -q             → 1558 passed, 1 skipped
python -m ruff check backend tools            → All checks passed
cd ui && npm run build                        → typecheck + build clean
cd ui && npx vitest run                       → 160 passed (8 files)
cd ui && npx playwright test                  → 43 passed, 1 skipped
python tools/check_release_mirror.py          → CLEAN (350 files)
```

New gates: `test_release_mirror_gate.py::test_readme_settings_sections_match_the_code`
was rewritten to count grouped entries (and caught the README still saying "eleven"
once the count became fifteen); `ui/tests/i18n.test.ts` gained
`every settings.* literal referenced by the source exists in the dictionary`,
because ten new labels lived in lookup tables the `translate('…')` scan cannot see.

#### Fixed — documentation that was not true

- **`docs/ENGINES.md` claimed a chat path that did not exist.** Its table listed
  "Chat: `POST /v1/chat/completions`" and `engine_client.chat_stream` was
  implemented and covered by `manual_engine_e2e.py`, but **no route ever called
  it**: a user could register an engine, watch it probe green, and have no way to
  send it a message. Added `POST /api/engines/{id}/chat/completions` (SSE relay),
  `enginesApi.chatStream`, and a **Test a message** button on each engine row —
  a probe only proves the address answers, not that the engine will reply. Pinned
  by `test_the_chat_route_relays_a_real_sse_stream`, which drives the real handler
  against a real HTTP server and asserts the configured model wins over the
  request body (red-green checked by removing that override).
- **`docs/BUILDING.md` omitted a required flag.** It told maintainers to run
  `Publish-PortableRuntime.ps1` after building, but the script's default launcher
  path is `src-tauri/target/release/`, which does not exist when
  `CARGO_TARGET_DIR` is set — and this project requires an out-of-repo target dir
  because an in-repo one fails on `ring`. Following the document literally fails
  with `Launcher source does not exist`. The `-LauncherSource` invocation is now
  in the document.

#### A process failure worth recording

I tried to prune "unreferenced" i18n keys with a script that rewrote the three
dictionary files line by line. It produced broken TypeScript, and recovering with
`git checkout` also discarded every key this round had added. Two lessons: the
"unreferenced" audit was wrong in the first place (it counted keys that are built
at runtime as `translate('badge.' + status)`), and a generated-dictionary file is
not a safe target for bulk edits. The keys were rebuilt by hand and the gates are
green again; the audit was abandoned rather than repeated.

### 2.2 waves 1 + 2 — capability return (2026-11-26)

A capability-return round. Two things drove it: a full-repository audit of
"backend has it, UI cannot reach it", and a re-examination of what the reference
apps (Unsloth Studio, Cherry Studio) actually do. Both are AGPL-3.0, so this round
read their **architecture and failure lists** and wrote its own implementation;
no code was copied.

#### Fixed — four panels that rendered nothing

Each of these was an HTTP 200 with a well-formed body and an empty view, which is
why no unit test and no type check could see them. Every one now has a gate that
fails on the pre-fix code (red-green verified).

- **History tab was always "no records".** `GET /api/history` returns a **bare
  array**; the client was typed `{records: HistoryRecord[]}` and read
  `data.records`. Now a bare array on both sides, pagination reads its length.
- **Logs tab was always empty.** The instance log socket sent
  `{timestamp, source, line}` with **no `type`**, while the consumer gated on
  `payload.type === 'logs'` — every row was dropped. The frame now carries
  `type: "logs"` from a single producer (`log_frame`), the history replay and the
  live path both go through it, `logs_dropped` is surfaced as a visible count, and
  the client's socket union lost its `{type: string; [key: string]: unknown}`
  catch-all member (that member is why the missing field type-checked cleanly).
- **"Connect from your tools" never rendered.** `/api/api-server/recipes` returns
  one **flat dictionary**; the client expected `{recipes: [...]}`. Now typed
  `ApiServerRecipes` and rendered as curl / Python / PowerShell with the base URL
  and the key's environment variable shown.
- **Backup sizes were always `—`.** Rows carry `bytes` / `valid` /
  `include_logs`; the type said `size` / `verified` / `includes_logs`. Fixed
  names, `created_at` is now `number` (epoch seconds), and a failed verification
  is shown as a failure rather than as nothing.

Two more type lies: `chatsApi.updateMessage` claimed `{deleted, title}` while the
route returns `{message, deleted, conversation_title}` — so an edit to the first
user message left a stale title; and `modelsApi.vramEstimate` / `paramsApi.recipes`
were `Record<string, unknown>` / a wrong entry shape.

#### Fixed — vision chat never sent an image

`streamTurn` built its history from `message.content` and hard-coded
`attachments: []`, with a comment claiming the pictures were already in the user
message. They were in the **database**, not in the request: nothing populated
`request.attachments`, so `buildMessagePayloadContent` was never reached with a
non-empty list and the model never saw an image. Attachments are now derived from
the last user turn (kind derived from content, since the backend stores no `kind`
column), and `StreamRequest.attachments` no longer demands the composer's
`PendingAttachment` — whose `id`/`size` do not exist on a stored row, which is what
pushed callers to pass the empty list.

#### Fixed — capabilities that were complete but unreachable

- **Per-model defaults** (`GET/PUT/DELETE /api/models/defaults`): the parameter
  page now shows this model's manifest and user defaults, applies them on request
  only, and can save or clear them.
- **Parameter recipes** (`GET /api/params/recipes`): one-click "chat / embeddings /
  rerank / read-only tools / agent" intent switching. Keys the local build rejects
  are skipped **and named**, never silently dropped.
- **Failure diagnosis** (`GET /api/instances/{id}/diagnosis`): a "why didn't it
  start?" dialog on failed instances, mapping the backend's codes to the 45
  bilingual `diag.<code>.title` / `.fix` pairs that had no consumer.
- **Copy launch command** (`GET /api/instances/{id}/command`): the argv as the
  backend redacted it, so a launch can be reproduced in a terminal.
- **Clear all conversations** now uses `POST /api/chats/clear`. It previously ran
  `purge({keep: 0})`, which never deletes **pinned** conversations — the label
  promised "clear all" and left the pinned ones behind.
- **Data-directory rollback** (`DELETE /api/system/data-dir/location`): the
  migrate help has promised "delete the pointer to roll back" since the feature
  landed, with no button to do it.
- **Prompt editing** (`PATCH /api/prompts/{id}`): prompts could be created,
  inserted and deleted but not edited.
- **Project rename / delete** (`PATCH`/`DELETE /api/projects/{id}`): the confirm
  text says the conversations are kept and only the grouping goes.
- **Scheduled-task editing**: reuses the create form and loads from
  `GET /api/scheduled-tasks/{id}`, so a wrong prompt no longer means deleting the
  task and losing its run history.

#### Fixed — found while doing the above

- **Creating a preset always returned 400.** The sheet posted
  `{name, params: {}}`; `_validate_preset_data` requires a non-empty params object
  and a model. It now seeds from the parameter defaults. (The validator is right —
  a preset with no model cannot launch anything — so the fix is on the caller.)
- **The composer placeholder failed WCAG AA in both themes.** `--text-quaternary`
  measured 3.18:1 on white; axe reported it once the chat page was actually
  exercised. Downgraded to `--text-tertiary` (5.03:1 / 5.90:1), the same move
  AGENTS §2.44 records for the sidebar search placeholder.
- **`apiServer.requestLogHint` rendered its own placeholder** (`Last {count}
  entries`) because no interpolation argument was passed.
- **The VRAM panel read `estimated_bytes`**, which no route sends — it showed `—`
  for every model. It now shows the GPU and total halves from `VramEstimate`. The
  native-context ceiling is **not** faked: that value exists in the GGUF probe as
  `context_length` and is absent from this response, so the panel says so instead
  of enforcing a check that never fires.

#### Removed

- `backend/core/agent_messages.py` — zero importers, including its own tests, and
  a second copy of `agent_transcript.with_system_prompt`. Pinned by
  `test_every_core_module_is_reachable_from_something`.

#### Gates

```text
python -m pytest backend/tests -q             → 1558 passed, 1 skipped
python -m ruff check backend tools            → All checks passed
cd ui && npm run build                        → typecheck + build clean
cd ui && npx vitest run                       → 153 passed (8 files)
cd ui && npx playwright test                  → 41 passed (real backend + a real
                                                 llama-server instance)
python tools/check_release_mirror.py          → CLEAN (350 files)
```

#### Known gaps, stated plainly

- **Wave 3 is not in this entry**: settings-surface reorganisation with search,
  the eleven new chat preference keys, queued sends, turn navigation and the
  context breakdown. They are planned, not delivered.
- **The model downloader, voice, the built-in browser and computer control are
  in scope but not built.** `AGENTS.md` §4 and `docs/OFFLINE.md` now carry the
  constraints each must satisfy; none of them exists yet.
- **`context_length` is still not exposed by the vram-estimate route**, so the
  parameter page cannot warn about a `ctx_size` above the model's native length.
  The old code pretended it could; the panel now says it cannot.
- **`modelsApi.browse` remains unwired** (path fields use the native dialog) and
  is listed in `INTENTIONALLY_UNWIRED` with that reason.
- **No packaged-build re-verification this round.** All of the above was verified
  against the source-run channel (`tools/dev_backend.py`) with a real
  `llama-server` and real GGUFs; the portable zip was not rebuilt.

## [2.1.0] - 2026-11-25

2.0.1 made the app usable; 2.1 makes it a workspace. A hands-on review found that the
shell was right and the features behind it were mostly missing. Eleven reported items,
all confirmed.

### Fixed

- **Saving the default model directory always failed** ("不支持的配置项"). The sheet
  sent `model_directory`; the backend key is `default_model_dir`, and `update_config`
  rejects unknown keys outright. Four readers shared the same invented name, so a
  configured directory also rendered as "not set" everywhere. Fixed in all five
  places, and `AppConfig` lost its `[key: string]: unknown` index signature — that
  line is why `tsc` had no opinion about the typo.
- **The status bar's RAM chip and the monitor's GPU columns were permanently "—".**
  `SystemOverview` declared `memory_used_mb` (the route sends `_gb`); `GpuInfo`
  declared `utilization_percent` / `temperature_c` (the route sends `utilization` /
  `temperature`). Three bidirectional contract gates now pin all of them.
- **The system prompt was silently discarded**: the chat page wrote
  `params.system_prompt` while `chat_store.PARAM_KEYS` allows only `system`.
- **"Disable thinking" did nothing**: `thinkingTemplateArgs` existed and was unit
  tested but had **no caller**, so the inspector's choice never reached the request.
- **`chat_reasoning` never took effect** (`ChatThread` hard-coded `"auto"`).
- **`navigate('settings')` was a no-op** and **`navigate('runtimes')` crashed the
  window** (no such route).

### Added

- **Ten settings sections** (was five), including **System & engines**: live
  CPU/RAM/VRAM, data-directory size and free space, llama-server runtime
  registration and probing, and an external-engine registry with probing.
- **Chat inspector** on the right: instance, knowledge base, system prompt, thinking
  mode, sampling, tool folder, plus per-conversation Agent mode and web-search
  toggles. The store state and CSS tokens had been there since 2.0 with no consumer.
- **Per-message statistics** (`tokens · tok/s · elapsed`), restored from 1.0.
- **Write and command tools in the chat transcript** (7 tools total), each approved
  individually, with a preview endpoint that resolves the target path or the full
  argv + cwd + risk level before the user decides.
- **Optional web search** — the only outbound feature, gated three ways (global
  switch + configured endpoint + per-conversation tick), loopback by default, no
  proxy, no redirects, every call approved.
- **Usage statistics**: `/api/usage/summary` and a Usage section, aggregated from the
  token counts already stored per message.
- **Relocatable data directory**: `portable.txt` keeps a package's data beside the
  extracted folder; a migration route copies to another drive with per-file
  verification and keeps the source (delete the pointer file to roll back).
- **Chat personalisation restored**: nicknames, uploaded image avatars, and a chat
  background with opacity and blur. The backend keys had never been removed.
- **Knowledge-base settings**: all nine retrieval fields editable per base, plus
  resident-service status and a manual unload.
- `open_path` Tauri command for "open the data/logs folder" (absolute, existing,
  non-UNC, non-URL only; `ShellExecuteW`, never a bare `explorer.exe`).

### Changed

- "可观测性" is now "日志", matching what the page actually shows.
- Toolbar re-laid out (the old version had two greedy columns and a wide dead zone).
- `docs/OFFLINE.md` and `docs/AGENT_WORKBENCH.md` now describe the web-search
  exception instead of claiming there is no network tool at all.

### Verified

`pytest` 1386 passed; `ruff` clean; `vitest` 153; Playwright 15 against a real backend
(including every settings section and a real save round trip); `cargo test` 28;
offline/mirror gates CLEAN (321 files); real-model chat e2e 18/18.

### Known gaps

Artifacts are unsigned. No 8-hour soak, no multi-hardware matrix. `open_path` has not
been clicked in a packaged build. No full Mimosa scan conclusion exists for this round
(its SQL-injection false positive on `agent_tools.py`, documented in `AGENTS.md`,
blocked several edits). Voice input, the built-in browser and computer control were
deliberately not attempted — each needs its own safety model.

## [2.0.0] - 2026-11-23

The frontend was rebuilt from scratch as a React 19 + TypeScript + Vite + Tailwind 4
application. This is not a restyle: the 1.0 interface was 43 hand-written ES modules
(27k lines, `chat.js` alone at 4,793) with no component reuse, no type checking and no
code splitting, which is why its polish rounds kept landing on the surface while its
feature rounds kept losing capability.

### Added

- **Agent workbench.** A server-side agent loop with six tools (`read_file`,
  `file_glob_search`, `grep_search`, `write_file`, `edit_file`, `run_command`), driven by
  a per-call approval gate. Reads run without a prompt through the same path sandbox;
  writes and commands always ask, and the card shows the resolved path or the full argv,
  the working directory, a diff for edits and a risk level. Budgets: 24 turns, 900 s,
  60 tool calls, 3 repeats of an identical call — each reported, never a hang.
- **External inference engines.** Register a vLLM or SGLang server you already run
  (loopback by default); the launcher probes it, routes chat through it and reports its
  capabilities. Token counts on such an engine are labelled **estimates**, because a
  generic OpenAI server has no `/tokenize`. See [`docs/ENGINES.md`](docs/ENGINES.md) —
  vLLM does not support Windows natively, so the guide gives the WSL2 recipe rather than
  pretending a one-click install exists.
- A design token layer (`ui/src/styles/tokens.css`) as the single source of colour, with
  measured WCAG AA pairs in both themes and a gate that forbids literals elsewhere.
- A visual acceptance matrix: 10 pages × 5 widths × 2 themes, plus the four states a
  developer machine cannot reach (no GPU, light theme, slow first paint, empty data).
- Per-page code splitting and per-language syntax highlighting. The bundled output is
  5.4 MB; a `shiki` barrel import had produced 14 MB.

### Changed

- **All nine pages rebuilt** on the new design system: chat, agent, dashboard, model
  library (virtualized), parameter editor, presets, knowledge, local API server,
  observability, guide.
- Behaviour was **ported, not re-invented**: the SSE parser, tool path sandbox,
  attachment classification, conversation import/export and the 1,355-key bilingual
  dictionary moved to TypeScript with their tests, so no capability was lost in the
  rewrite.
- `frontendDist` is now `../ui/dist`; the source-run channel serves the same build.
- Icon-only buttons now carry accessible names; disabled buttons no longer dim by
  opacity, which had dropped a label to 3.1:1.

### Removed

- **`frontend/`** — the 1.0 vanilla-JS application, superseded by `ui/`.
- `backend/tests/test_design_tokens.py` — replaced by `test_ui_tokens.py`, which scans
  the new tree. Every check it performed is still performed, plus three new ones.

### Fixed

- A write or command could run without approval if the gate were bypassed; a test now
  fails if the approval branch is ever disabled (verified by injection).
- A test that measured nothing: the first no-shell test asserted an exit code, which is
  identical with `shell=True` on Windows because CPython quotes a list argv correctly.
  The invariant is now pinned at the call site and goes red when a shell is introduced.
- `text-[var(--text-sm)]` compiles to `color:` in Tailwind 4 and silently lost the font
  size; a white-on-white button (1.01:1) shipped until axe caught it. 183 call sites
  corrected, and a gate now forbids the pattern.
- Conversation sorting degenerated to insertion order: the backend sends `updated_at` as
  epoch seconds and the port called `Number()` on what it assumed was an ISO string.
- The log pane's empty state was invisible in the light theme (1.03:1) and
  `--code-gutter` was below AA (3.56:1).
- First run showed a red error triangle for a state that is normal, and its checklist
  steps were mislabelled.

### Known limits at this version

- **8-hour soak and the multi-hardware matrix are still not done.** A 4-hour real-model
  soak passed. This release does not claim production-grade stability.
- Artifacts are **unsigned**, so SmartScreen will warn on first run.
- Only Windows 10/11 is supported and tested.
- vLLM and SGLang cannot run natively on Windows; external engines require WSL2 or
  another machine, and the launcher does not install them.
- `run_command` executes on the host. It never uses a shell and always requires
  approval, but a user who approves a destructive command is trusting that command, not
  relying on a sandbox.
- `playwright`'s keyboard audit reports `NO-FOCUS` on the sidebar rows because it crops
  tight to the element box while the ring is drawn outside it; full-window captures show
  the ring. Recorded as a tool limitation rather than a passed check.

---

Before `1.0.0` this file accumulated five separate `[Unreleased]` sections from
2026-10-21 through 2026-11-03, three of which were dated *before* the `1.0.0`
entry and sorted after it. Nothing was ever collapsed into a released version,
so the file read as an endless stream of iterations rather than as a history of
releases. `1.0.0` is the first version to own the whole body of work.

## [1.0.0] - 2026-11-06

First stable release. The product moved from "launcher for `llama-server`" to a
complete local AI chat application: bring your own llama.cpp build, bring your
own GGUF files, no account, no network, all data on this machine.

**Known limits at this version** — 8-hour soak and the multi-hardware matrix are
not done; artifacts are unsigned. The README's "已知限制" section states both.
This is a feature-complete release, not an unqualified "production-grade stable"
claim.

**How this release was qualified.** An earlier candidate was reported as
passing 903 tests, a clean release mirror and a bootable packaged backend — and
was still unusable. Using it surfaced four defects on real user paths: sending
after a model switch, creating a conversation, the chat inspector covering the
conversation, and quitting the application. None of them could be seen by the
existing gates, because every one of them lived past where the tests stopped:
`TestClient` never crosses the browser's CORS layer, doubles never return 500,
and asserting `querySelector('.chat-inspector') !== null` does not notice a
panel whose right edge sits 152 px outside its container. Those four are fixed
below under "Fixed after real use", and §6 of `AGENTS.md` now says plainly that
green tests do not mean the product works.

### Fixed after real use

- **Sending a message failed with `Failed to fetch` after switching models.**
  The real cause was three layers stacked on top of each other: the data
  directory had become unwritable, so `PATCH /api/chats/{id}` raised
  `sqlite3.OperationalError`; no handler caught it, so Starlette (outside
  `CORSMiddleware`) produced a **500 without `Access-Control-Allow-Origin`**;
  and the WebView could then only report `TypeError: Failed to fetch`. Backend
  logs showed `attempt to write a readonly database` **116 times** while the UI
  said "network request failed" every time. Now: storage errors become a
  `503` with a `code` and CORS headers, every unhandled exception gets CORS
  headers too, and startup probes each database with a **real write
  transaction** (`sqlite_recovery.probe_writable`) and logs an actionable ERROR
  instead of swallowing the failure. New `GET /api/system/storage` exposes the
  result so the UI can warn up front. Separately, a failed binding `PATCH` no
  longer aborts the send: conversation binding is metadata, the target instance
  is already decided, and the cross-model handoff confirmation runs before it.
- **"创建对话失败：知识库设置无效" appeared with no knowledge base in
  existence.** `DEFAULT_PARAMS.seed = null` was submitted verbatim, and
  `_normalize_params` rejected `None` for every numeric key with
  `seed must be a number`; the frontend's broad i18n regex
  `/must be a number|must be a string|.../` then translated *any* such message
  into a knowledge-base error. Fixed on both sides: `None` now means "unset"
  (matching `system`/`thinking`), the new-chat path strips null draft values,
  and the generic type-error pattern moved to `err.invalidValue`, which keeps
  the backend's original wording so the field name survives.
- **The chat inspector overflowed the content column.** Measured with real
  `getBoundingClientRect`: at a 900 px window with the panel dragged to 720 px
  the inspector's right edge reached **1052 px** while the container ended at
  900 px — the overflow was clipped, which reads as "the panel is covering the
  conversation". `.chat-inspector` had `flex: 0 0 auto`, so it could never
  shrink. It is now `flex: 0 1 auto` with `max-width: 100%`, and
  `.chat-column` keeps a 320 px readable minimum so the panel yields instead of
  the text being crushed.
- **The application could not be quit.** With `close_to_tray` enabled the window
  close button only hides the window, and the only real quit entry was inside
  the Ctrl+K command palette. There is now a **visible** `Quit application`
  button in Settings → Backups → Application lifecycle, and the first
  hide-to-tray writes an explicit hint to the boot log and sets the tray
  tooltip.

### Added (verification)

- `frontend/tests/browser/layout.test.mjs` — real geometry at six widths,
  including a panel dragged far beyond the window, asserting the inspector never
  leaves its container and the conversation column is never crushed.
- `frontend/tests/browser/user-paths.test.mjs` — three real user paths against a
  running backend: conversation creation with an unset parameter (through the
  real HTTP contract, not a button that silently no-ops without a model), a
  visible quit control with non-zero size, and no inspector overlap at four
  widths. Console errors and any 4xx/5xx fail the run.
- `AGENTS.md` §6 gained two rules with this incident as the worked example:
  "green tests do not mean the product works — doubles cannot prove usability",
  and "a storage failure must never be disguised as a network failure".



### Security

- **`GET /api/system/config` returned the local API gateway key in plaintext.**
  `api_server_admin.py` already redacted it and `settings.js` renders the field
  as `value=""` with the comment "the backend does not return it either", but
  this endpoint returned `get_config()` verbatim, so the same secret reached
  WebView JS memory. It now returns `""` for the key. No extra key is added to
  the response: the settings page renders from `DEFAULT_CONFIG`'s shape and a
  browser test asserts every config key has an editable field. "Is it set?"
  stays answered by `GET /api/api-server/status`.
- **`grep_search` / `file_glob_search` escaped the authorized tool root through
  a Windows junction.** `os.walk(followlinks=False)` does not stop junctions and
  `is_symlink()` returns `False` for them, so `read_file` (which goes through
  `resolve_inside`) was protected while the two search tools were not: a
  junction pointing outside the root made an outside secret readable. The walk
  now prunes reparse points (`FILE_ATTRIBUTE_REPARSE_POINT`) and re-checks every
  yielded path with `relative_to`.
- **Gateway auth turned non-ASCII credentials into 500s.**
  `hmac.compare_digest` raises `TypeError` for `str` containing non-ASCII
  characters instead of returning `False`, and `api_server_key` accepts
  non-ASCII values — so a non-ASCII key locked the user out of their own gateway
  with a 500 on every request. Comparison now runs on UTF-8 bytes.
- **Bundled binaries carried builder identity.** `RUSTFLAGS` remaps cargo
  registry paths (which embed the build machine's user name) to a neutral
  prefix; launcher, backend sidecar and installer are byte-scanned for user
  names, user-profile paths and workspace names (ASCII and UTF-16LE) before
  anything is published. `release.yml` applies the remap.
- **The runtime packager was shipping source, tests and the developer's real
  user data.** `tools/package_portable.py` called
  `shutil.copytree(backend.parent, ...)`, which copied the entire `backend/`
  source directory into the distributed zip: 102 test sources (including
  hard-coded test tokens), 13 files of the developer's own `chats.db` /
  `history.db` / `config.json` / 7 personal presets, 41 files of internal
  AI-tool state, a second nested copy of the backend build, plus build scratch
  and runtime logs — 136.7 MiB, most of it content that must never leave the
  machine. Packaging is now a whitelist (launcher, `backend.exe`,
  `backend/_internal/**`, `LICENSE`, `README.md`, `使用说明.txt`) and the
  finished archive is read back and inspected; a leak is exit 5 and the zip is
  deleted.
- **A `config.json` that is valid JSON but not valid UTF-8** (saved from Notepad
  as ANSI/GBK with a Chinese model path) no longer bricks the backend.
  `UnicodeDecodeError` is neither `json.JSONDecodeError` nor `OSError`, so it
  escaped the quarantine path entirely.
- Non-loopback management listeners are refused; API keys are scrubbed from
  preset/history/log/export surfaces by content, not by parameter name.

### Added

**Chat**

- Native Chat as the default mode with local `chats.db` conversations, a
  backend SSE proxy (API keys never reach the webview), Markdown/code copy,
  stop/regenerate, token and speed stats, Markdown export, and a sandboxed
  WebUI fallback.
- User-message editing (truncate and regenerate), conversation branching, a
  context-usage meter tied to the instance `ctx_size`, and a prompt library
  (built-ins plus editable local prompts in `chats.db`).
- Local text attachments via paperclip, file picker or drag/drop, read in the
  webview only, with text-extension / NUL / UTF-8 and per-file, per-message,
  per-conversation bounds; attachments persist and copy into branches.
- Local conversation search across titles, messages, attachment names and
  attachment content, with snippets, match-type labels, highlighting, keyboard
  navigation and focus preservation.
- Reasoning trace as a first-class `messages.reasoning` column with its own
  bound, expanding while the model thinks and collapsing when the answer starts
  (`auto` / always expanded / always collapsed). Manual open/close is recorded
  per message and overrides the preference. Copy offers `Copy` and
  `Copy with reasoning`; Markdown export writes the trace under its own heading.
- Image attachments with a vision preflight: the button is disabled unless the
  instance was started with `--mmproj`, because that is the only case where
  `llama-server` reports `modalities.vision`.

**Knowledge base / RAG**

- Local knowledge bases indexing text/code, HTML, PDF, DOCX and scanned PDFs
  into SQLite with chunk vectors plus FTS. GLM-OCR runs through `llama-server`,
  Qwen embeddings index and retrieve, and an optional Qwen reranker rescues the
  fused candidate list.
- Chat knowledge mode: pick a base in the toolbar, retrieve only for the current
  question, inject numbered excerpts server-side, and persist citations in
  assistant message stats so reload and Markdown export keep their sources.
- Knowledge management UI: create and edit bases, add files/folders/paths, live
  indexing progress, document preview, cancellation, retrieval testing, manual
  model unload, and localized failures.
- Indexing is staged: OCR runs and unloads before embedding starts, so an 8 GB
  GPU never holds vision, projector and embedding models at once. Page and
  whole-document extraction results are cached by content hash.
- Per-document cap in fusion (`MAX_PER_DOCUMENT = 2`) so one 161-chunk
  regulation cannot fill both recall arms; this lifted hit@3 66% → 76% and
  hit@5 76% → 80% without reranking, at no hit@1 cost.
- Article labels on chunks: chunk boundaries stay windowed (splitting on 第X条
  measured *worse*: hybrid hit@1 52% → 35%) but now carry the chapter or article
  they mostly contain, so citations read 《个人信息保护法》第3页 · 第十七条.
- OCR provenance is disclosed: documents indexed from scans show an `OCR` badge
  in the base and on every citation, with a tooltip that the wording is
  best-effort.
- Retrieval quality was measured on 21 labelled questions plus 10 deliberately
  unanswerable ones, against a real 377-chunk legal index, ablating dense /
  hybrid / per-document cap / rerank. Shipped path: **hit@1 76%, hit@3 95%,
  MRR 0.841**. The evaluation harness needs a local legal index and embedding and
  rerank models, so it is not part of the published tree; the method and the
  per-configuration numbers are in [docs/KNOWLEDGE_BASE.md](docs/KNOWLEDGE_BASE.md).

**Runtime and models**

- Multi-backend support for the official llama.cpp Windows packages
  (CPU / Vulkan / OpenVINO / ROCm). All four ship the same version string and
  the same `--help` surface, so the backend is identified from the sibling
  accelerator DLL (`ggml-openvino.dll`, `ggml-hip.dll`, `ggml-vulkan.dll`) and —
  the authoritative signal — from the build's own `--list-devices`.
- OpenVINO ignores `--device` (measured: passing it exits), so the device is
  translated into `GGML_OPENVINO_DEVICE` (`OPENVINO1` → `GPU.0`, taken from the
  `GGML_OPENVINO_DEVICE=` prefix in `--list-devices`, `(selected)` stripped).
  An untranslatable or multi-device selection is refused rather than guessed.
- ROCm silently falls back to CPU when no supported AMD discrete GPU is present
  (measured ~6.8 tok/s, an order of magnitude slower than Vulkan); a ready
  instance now carries a `warnings` entry rather than an `error_message`.
- Model library with GGUF capability probing (native context, MTP, mmproj),
  VRAM estimation, companion-file detection, and an optional `model.yaml` /
  `manifest.json` editor with validation preview, atomic save/delete and
  backups under `DATA_DIR/manifest-backups`.
- "Use case" one-click recipes (chat / embeddings / rerank / read-only tools /
  full agent) that write intent, not tuning numbers.
- `model_key` / `variant_key` identity so history and instance grouping survive
  a file move, and chat conversations rebind by model identity rather than only
  by instance id.

**Application**

- Desktop shell rebuilt around a chat-first single-column layout: navigation,
  the current page's list and the footer actions all live in one sidebar
  column; content fills the rest. A header hamburger appears only when the
  column is hidden.
- Current-model capsule in the title bar with a one-click stop button; the
  empty state stays a neutral invitation rather than a colored button implying a
  loaded model.
- Chat inspector as a two-view panel (`Configuration` / `Integrations`).
  Integrations shows agent and tool status, the session's tool-root
  authorization (with revoke), resident embedding/rerank/OCR services, and the
  local API gateway.
- Settings with `Hardware` and `Developer` categories (read-only), backed by
  `GET /api/system/overview`, `GET /api/system/paths` and `GET /api/runtimes`.
- Local API gateway: a **separate** OpenAI-compatible FastAPI app on its own
  port with its own Bearer key, `/v1/models` and `/v1/chat/completions`, per-
  request logging, and origin allow-listing. External clients cannot hold the
  launcher session token, so the gateway must be a second app rather than a
  route on the launcher.
- In-app backup/restore for config, presets, history and chats (including
  attachments and prompts): SQLite snapshots, SHA-256 manifests, a staged
  restore applied before DB init, a `pre-restore-*` backup, and path/hash
  validation.
- Tauri tray icon with Show/Quit, opt-in `close_to_tray` (default off), a
  runtime toggle, explicit quit, and EnumWindows restore for a hidden
  second-instance launch.
- Ctrl+K command palette for pages, new chat, model picker, parameter editor,
  theme and quit.
- First-run dashboard: three working actions (选择模型并启动 / 浏览模型库 /
  打开知识库) plus a live state card, replacing a lone "暂无实例" icon.
- Knowledge services are labelled as such on the dashboard, so a
  system-started embedding server no longer looks like a model the user launched.

**Safety and observability**

- Windows Job Object manages the backend and `llama-server` subtrees, so the
  launcher exiting or crashing reclaims them.
- Bounded logs, history, scans, request bodies and frontend DOM; log buffers
  bounded by both line count and a byte budget.
- CPU, memory and NVIDIA GPU monitoring (NVML first, `nvidia-smi` fallback,
  disabled rather than executed by bare name when unavailable).
- Global backend reconnect/offline banner.
- `GET /api/knowledge/services/status` for resident embedding/rerank/OCR
  services, derived from the `[KB] ` managed instances (no second state store).
- `GET /api/system/paths` for data/log/config paths, app version, Python and
  platform; `app_version` comes from `LUNARSHROUD_APP_VERSION`, injected by the
  shell from `CARGO_PKG_VERSION`.

**Tests and gates**

- Browser suites: a core-path suite (navigation, axe accessibility, first-paint
  budget), a deep suite that clicks every previously unverified path (model
  detail, view toggle, quick-launch preflight, chunk preview, cancellation,
  settings persistence per category, English locale, dark theme, 800px layout)
  and sweeps every non-destructive control on tabbed pages for dead actions,
  and an adversarial suite that forces failures (missing path, absent or broken
  model, embedding service killed mid-index, rerank misconfiguration) and
  requires the UI to admit each.
- `backend/tests/test_web_root_hygiene.py` pins the web-root allowlist.
- `backend/tests/test_regressions.py::test_release_version_is_consistent_across_manifests`
  keeps the version, the README statement and the CHANGELOG entry from drifting apart.
  (This line named `test_version_consistency.py`, a file that no longer exists; the
  check moved into `test_regressions.py`.)

### Changed

- **The layout is one sidebar plus content.** The second list column
  (`#context-panel`) and its resizer are gone; collapsing hides the whole
  column rather than shrinking to an icon rail.
- **Avatars are images only.** The emoji/initial text box is removed; unset
  avatars render a built-in SVG default. Legacy short-text values are still
  accepted by the backend so an old `config.json` does not 400 on the next save.
- **Model library is a detail pane plus the sidebar list.** The card grid and
  table view that duplicated the list are deleted; the runtime page gained the
  list it never had.
- Design token layer rewritten for a macOS-native feel: system color palette,
  Apple-then-Segoe font stack, radius scale collapsed from 9 near-identical
  values to 5, hue-tinted oklch shadows (`docs/DESIGN_1.0.md`).
- Navigation consolidated: model library / runtimes / presets live in a **Model
  workspace**, logs / monitor / history in **Observability**, and knowledge
  bases have their own top-level page.
- Page titles on pages that already have a list column are visually hidden
  (still present for screen readers) instead of duplicated.
- Sidebar and panel widths are editable numerically in Settings; both keys
  previously had no UI at all.
- Sample parameters `top_k`, `repeat_penalty` and `seed` are now actually sent.
  The backend accepted and forwarded them, but the frontend never transmitted
  them.
- Chat now binds conversations by **model identity** (`model_key`); a restart of
  the same model reconnects silently, a cross-model handoff asks first.
- Drag-resizable chat inspector; `chat_panel_width` previously had no runtime
  consumer at all.
- Chat length is admitted against the model's real context window in **tokens**
  (`--tokenize` on the instance), trimming oldest non-system turns until the
  prompt fits, instead of two limits that measured different units. The 2 MiB
  transport guard stays for every other endpoint; only the chat route is widened
  to 8 MiB so the token policy is what decides. Dropped turns are reported in
  `X-LunarShroud-Dropped-Turns` and shown in the UI.
- `config.llama_server_path` and the runtime registry were two independent
  answers to "is a build configured", and three UI sites looked only at the
  first. A user with a registered build could launch normally yet Settings
  refused to save *any* change, the dashboard kept showing a "get llama-server"
  banner and the Getting-started checklist reported an error. Startup now
  adopts a legacy bare path into the registry, a chosen default mirrors back
  into the legacy field, and all three sites consult one shared predicate.
- The JS package (`package.json`, lockfile, `node_modules`) lives at the
  repository root. `frontend/` is Tauri's `frontendDist`, and the test
  dependencies made `cargo tauri build` refuse with *"The configured
  frontendDist includes the `["node_modules"]` folder"* — any scratch output
  under `frontend/tmp/` would also have been embedded into the shipped binary.
- `tools/Publish-PortableRuntime.ps1` signs when a certificate is present and
  warns explicitly when none is; it signs the **source** artifact before staging
  because the script verifies "staged copy == source" by SHA-256, and it
  regenerates the installer directory's `SHA256SUMS.txt` after signing so
  signing cannot recreate a stale-checksum defect.
- Dependencies are hash-locked (`backend/requirements*.lock`); CI and
  `setup.ps1` install with `--require-hashes`.
- `pyyaml` is a declared runtime dependency. It was only in the lock file, so
  `pip install -r requirements.txt` silently disabled `model.yaml` support.

### Removed

- The 68 px icon rail. Icons without labels in a narrow strip were the ugliest
  state in the app; the header hamburger is the only way back.
- The "show/hide list" toggle, deleted along with the column it controlled.
- The card grid and table view that duplicated the model sidebar list.
- The emoji/initial avatar text box.
- The old chat settings modal; its fields live in the inspector's Configuration
  view.
- **The NSIS installer channel.** Until now `docs/RELEASE.md` described the
  installer as "optional per release" while `release.yml` demanded *exactly
  one* installer and threw otherwise — following the documentation and tagging
  a release failed the build. Rather than keep a second channel nobody could
  verify, it is removed outright: `src-tauri/nsis/` is deleted, `bundle.active`
  is `false` with no `targets`, the release workflow builds with
  `tauri build --no-bundle`, and it fails if any `.exe` shows up in the
  artifact set. The portable zip is the only distribution channel. `build.rs`
  also stopped staging a second copy of the backend runtime into
  `src-tauri/backend/`; that copy existed only to feed bundle resources.

### Fixed

**Silent correctness failures**

- **Chat could silently hand a conversation to a different model.** When the
  bound instance disappeared (stop, or restart with a new id) the page fell back
  to the first running instance with no notice, and the next send rewrote the
  conversation's `model` field — model A's history answered by model B.
- **Hybrid retrieval was dense-only.** `search_fts` quoted the whole question as
  one FTS5 phrase, which requires a verbatim substring and matched nothing on
  natural-language questions. Measured on a 377-chunk legal index: the fused
  ranking was identical to dense on 17 of 17 questions. Queries are now split
  into clauses (including CJK 3-grams) so the lexical arm contributes — hit@1
  35% → 52%, MRR 0.432 → 0.634, and 76% / 0.843 with reranking.
- **A knowledge service could become permanently unreapable.** An index run took
  the embedding service with a bare `acquire()` that nobody released, and the
  idle reaper only started inside `lease()`; separately `_reuse_running()`
  returned `owned=False` and `release()` skips non-owned handles forever.
  Measured: an embedding service stayed resident **22+ minutes and ~2 GB of
  VRAM** past the documented 10-minute unload. The OCR path had the same bare
  `acquire()` and would be reaped mid-job on any OCR run longer than 600 s.
- **Most `core.*` module logs never reached `backend.log`.** Handlers were
  attached to `lunarshroud.backend` with `propagate=False`, but `core/*` uses
  `getLogger(__name__)` → `core.chat_store`, which is not a descendant. Index
  failures, chat-db corruption, backup and preset errors were silently dropped.
- **`GET /v1/models` and gateway model routing were broken.** The gateway read
  `inst.model_path`, which `Instance` does not have. Every lookup returned `""`
  — empty model ids, 404 on any name hint, and with several instances it could
  pick the `[KB] Embedding` service as the default chat model.
- **Embedding instances appeared in the chat instance dropdown.** The frontend
  filtered on `item.params?.embeddings`, but `to_dict()` never returns `params`,
  so the test was always false and only the `[KB] ` prefix case was caught.
- **Client-side read-only tools were dead code.** `activeToolDeclarations()`
  filtered the tool list by an array that is empty on that branch, so it always
  returned `[]`; the approval UI, `POST /api/chat/tools/execute` and the backend
  executor were never reachable, and the tool-folder button was hidden so the
  prerequisite could not be created either.
- **`/api/system/capabilities` returned 400 when the default runtime was
  broken.** A registered toolchain whose probe had failed made
  `_runtime_for_launch(None)` raise, turning a read-only capability query into
  an error and making the getting-started page blame the current build.
- **The model-card 快速启动 button never fired.** Its click was swallowed by the
  card's own `[data-open-model]` delegate. The more specific action is matched
  first now.
- **The 卡片/列表 toggle was dead, and "list" would have blanked the library.**
  `workspace.js` hoists a child module's `.page-actions` into the shared
  toolbar, which moves those nodes outside the module's subtree, so the
  module's root-delegated listener never saw the click and
  `root.querySelectorAll` never found the buttons to sync pressed state. List
  view had also never been implemented: selecting it only hid the grid.
- **A knowledge base could not be cancelled from the UI.** `/cancel` was wired
  end to end in the backend and `api.js`, but no control ever called it.
- **`.grid-full` never applied.** The rule was written as a class selector while
  every call site passes `grid-full` as an attribute.
- **A named-but-missing source path was dropped silently.** `collect_paths`
  skipped any path that did not exist, so a typo produced "added" while the
  document never entered the index.
- **Saving any unrelated setting restarted the local API gateway.** The draft is
  the whole config, so `api_server_enabled` was always present in the update
  payload; the restart pushed the "saved" toast out by several seconds.
- **`PATCH /api/chats/{id}` returned the whole transcript.** Parameters save on a
  600 ms debounce, so every keystroke re-sent every message and every base64
  attachment (measured 187–500 KB per call).

**Data loss and budget violations**

- **The tail of any long reasoning trace was destroyed at save time.** It had to
  be truncated to 4000 characters because the whole stats blob is capped at
  16 KiB, so users saw the full trace while streaming and a shortened one after
  reload, with no indication.
- **Tool results could not be persisted and tool parameters blew the stats
  budget.** `chat_tools.MAX_READ_BYTES` (256 KiB) exceeded
  `chat_store.MAX_CONTENT_CHARS` (200,000), and `CHAT_MAX_TOOL_ARGS_CHARS`
  (64 KiB) exceeded `MAX_STATS_BYTES` (16 KiB) — a large `read_file` result or a
  large tool call made the whole assistant message fail to save. A large
  `grep_search` result hit the same wall: 100 × 2000 characters is exactly the
  content cap before the frontend's `path:line:` prefixes (measured 201,089).
- **Image attachments were capped far below what the backend accepts.** Only
  `/chat/completions` was exempted from the 2 MiB transport limit; attachments go
  through `/api/chats/*/messages`, so the effective ceiling was ~1.4 MiB base64
  (~1 MiB of image) versus the 4 MiB the frontend advertises.
- **Both image attachment caps were dead code.** The conversation-level check
  summed text and images against the 2 M **character text** budget, so the first
  4 MiB image was refused with a message about "attachments" and
  `MAX_IMAGE_ATTACHMENT_CHARS` / `MAX_MESSAGE_IMAGE_ATTACHMENT_CHARS` could never
  fire.
- **Tool messages could not survive export, import or branching.**
  `import_conversation` accepted only system/user/assistant although
  `export_conversation` emits `role="tool"`, and `branch_conversation` dropped
  `tool_call_id`. An existing test used `role="tool"` as its invalid-role case,
  pinning the defect as correct behaviour.
- **A non-finite number in `stats` bricked a conversation permanently.**
  `json.dumps` defaults to `allow_nan=True` while `JSONResponse.render` uses
  `allow_nan=False`, so one `{"pps": 1e999}` made every later GET/PATCH/export/
  branch return 500, with no UI route to delete the poisoned message.
- **A source file grown in place bypassed the knowledge size quota.** The budget
  used the stored size for known files and counted only new files, so a 100 MiB
  document replaced by a 900 MiB one was accepted under a 200 MiB cap.
- **Cancelling an index left the in-flight document stuck at `indexing`.**
  `_stage_document` upserts the row before extracting, then raises
  `IndexCancelled`; the row was never in `staged`, so it was skipped, and after a
  restart `mark_interrupted()` relabelled it with a false cause.
- **Multimodal token pre-check sent the entire base64 image to `/tokenize`.**
  A 4 MB image produced a 5.6 MB request taking 2.65 s and returning ~2.8M
  tokens, on every turn.

**Concurrency, resources and lifecycle**

- **The monitor thread could die mid-timeout and leave an orphan model.**
  `server_reported_listening` iterated the live log `deque` while the reader
  thread appended → `RuntimeError: deque mutated during iteration`, which
  escaped `_monitor_instance` and skipped `_terminate_process_tree`,
  `_release_port` and `_finalize_process_resources`: a live `llama-server`, a
  FAILED row exempt from pruning, and a permanently reserved port.
- **The per-instance log byte budget was not atomic.** Three threads append to
  the same instance; the unlocked read-modify-write made the byte counter drift
  by an order of magnitude (measured 357,650 counted vs 150,300 actual).
- **The packaged backend hung at "Waiting for application startup".** The first
  version of the logging fix iterated `logging.Logger.manager.loggerDict` and
  called `addHandler` per child, deadlocking against the logging module's
  internal lock. Only reproduced in the PyInstaller build.
- **The packaged backend died on `import config` when no temp directory was
  usable.** `tempfile.gettempdir()` raises `FileNotFoundError` when every
  candidate is unwritable, and `_frozen_data_dir()` calls it at module import
  time — so the process died before logging existed.

**Startup resilience**

- **One invalid value in `config.json` could brick the startup.** The
  `validate_config(repair=True)` contract is "never raise, replace a damaged
  value with its default", but most of the chat/appearance block raised
  unconditionally — and `main.py` calls `get_config()` at *import* time, so the
  packaged backend exited 3 before uvicorn and before any log line.
  `{"chat_background_opacity": 3.0}`, `{"chat_assistant_name": null}` and
  unhashable values like `{"theme": []}` (plain `value in {...}` → `TypeError`)
  all did it.
- **`chat_sidebar_width` / `chat_panel_width` ranges changed without a migration
  path.** Raising the minimum from 160 to 200 made a `config.json` holding `160`
  fail validation even under `repair=True`. Loading now clamps; runtime updates
  still reject.

**Input validation — well-formed JSON that produced 500 instead of 400**

- Non-string `model` in the manifest body routes (`Path(dict)` → `TypeError`).
- `max_tokens: 1e999` in the chat path and `10**400` in chat params
  (`int(inf)` / `math.isfinite` → `OverflowError`).
- `chunk_chars: Infinity` and `min_score: NaN` in knowledge routes; `NaN` was
  also silently written to SQLite where it poisoned every later retrieval's
  score floor.
- `overwrite: "false"` was string-truthy, so a client that serialises booleans
  as strings — and asked *not* to overwrite — silently replaced the manifest.

**Layout and visual**

- **The header's right-side buttons overlapped by 10 px on wide windows.**
  `.btn-icon` pinned every button to 30 px while `.btn-labelled` added text plus
  8 px padding at ≥1101 px; the 44 px of content overflowed a 14 px box and bled
  both ways. Measured: `#btn-theme` and `#btn-about` glyphs overlapped and the
  About label ran 7 px past the header's right edge.
- **Chat page left a 44 px empty band at the bottom.** The height formula
  subtracted the conversation header's own 44 px a second time.
- **Chat background images never appeared.** Not CSP, not saving:
  `.chat-native` painted an opaque `--color-surface` inside the `z-index: 1`
  shell, covering the `z-index: 0` background layer.
- **Chat overflowed the viewport at 800px.** `.chat-page-v2` used hardcoded
  `-20px -24px` margins, but main padding drops to 14px on narrow layouts, so
  the page measured 820px in an 800px window.
- **Inline `width` does not resize a flex child.** `.chat-inspector` used
  `flex: 0 0 var(--panel-width)`, which pins `flex-basis`; the CSS now uses
  longhand and the resizer writes both properties.
- **The add-paths dialog closed on failure,** losing both the error context and
  the text the user had typed.
- Accessibility: the resizable sidebars were `role="separator"` without
  `aria-valuenow/min/max` and lived outside any landmark; active sidebar text
  now meets 4.5:1 against its background.

**Release and build**

- **`tools/package_portable.py` read the wrong version source** and could emit a
  zip whose name contradicted its contents; version now comes from
  `tauri.conf.json` and is cross-checked against `Cargo.toml`.
- **`release.yml` built only the NSIS installer** while the docs promise the
  portable zip as the main channel — that zip was never produced by CI. The
  workflow now stages the runtime with `Publish-PortableRuntime.ps1`, packages
  it, verifies the zip actually contains `backend/_internal/`, and publishes
  checksums for both artifacts.
- **The portable zip was not byte-reproducible** before fixed entry timestamps,
  and the launcher needed `-C link-arg=/Brepro`: without it the COFF
  TimeDateStamp tracked the wall clock (measured `1793601298` vs `968523806`)
  even with `SOURCE_DATE_EPOCH` set. The earlier claim that
  `SOURCE_DATE_EPOCH` alone made the launcher reproducible was wrong.
- **`cargo tauri build` could no longer build the shell** once Node test
  dependencies lived under `frontend/`.

**States a developer machine never enters** — these surfaced only after the
gates ran on CI, which is the sole environment with no GPU, a light colour
scheme, a clean database and no registry entries of its own:

- **IPv6 loopback instances never became ready.** `host="::1"` is accepted as
  loopback, but every URL builder concatenated it bare (`http://::1:8080`),
  which `urlsplit` reads as `hostname=None` with the port string `":1:8080"`;
  the probe guard refused the URL and startup timed out repeatedly with no
  usable diagnostic. IPv6 literals are now bracketed, and the health probe maps
  the host through a constant table so user input never reaches the request
  target; it also rejects ports outside 1-65535 and no longer follows
  redirects.
- **The source-run UI was blank on clean Windows machines.** `FileResponse` and
  `StaticFiles` derive Content-Type from `mimetypes.guess_type()`, which on
  Windows supplements its table from `HKEY_CLASSES_ROOT`; a machine without a
  `.mjs` mapping served the module scripts as `text/plain`, the browser refused
  all eight of `app.js`'s imports, and `boot()` never ran — every HTTP status a
  200, no error in any log. Static responses now come from an explicit table in
  `api/static_ui.py` (`/assets` included), never falling back to `text/plain`.
  The packaged build was never affected (Tauri serves `frontendDist` through
  the `mime` crate).
- **The backend suite failed on every CI runner** while passing locally: three
  GPU tests stubbed `subprocess.run` but not the `nvidia-smi` resolver, and on
  a host without an NVIDIA driver the resolver returns `None` so the monitor
  disables GPU metrics by design — "a subprocess must have run" could only pass
  where nvidia-smi is installed. The tool path is now injected.
- **`requirements-dev.lock` still pinned pypdf 6.18.1** with its old digest
  even though 6.21.4 was declared, so the hash-locked install that CI and
  `setup.ps1` use kept pulling the vulnerable release. The pin now matches.
- **The accessibility gate raced the page entrance animation** and measured
  mid-fade blend colours (`#6d6d76` at 4.42:1 for a token that is 5.13:1 when
  settled); it now waits for finite animations to finish. The fixed-dark log
  toolbar also never set a foreground colour, so its visually-hidden labels
  measured 1.13:1. And the empty hardware chips were dimmed with
  `opacity: 0.55`, which blended "VRAM" to 2.34:1 and "No GPU data" to 2.81:1 —
  unreadable for users without an NVIDIA GPU; the empty state now uses a muted
  token that passes WCAG AA in both themes, with regression tests pinning the
  ratios.
- **The browser gate depended on the runner's Edge and on `networkidle`.**
  Headless runners are slow enough that "no requests for 500 ms" never happens
  on a page polling every 5 s, so tests timed out waiting for a sidebar that
  was already there. The gate now waits for `domcontentloaded` plus the app's
  own render, launches the bundled Chromium (`npx playwright install` fetches a
  revision the pinned playwright-core does not look for — measured 1248 vs
  1200 — so CI invokes the pinned CLI directly), and a diagnostic probe dumps
  HTTP status, DOM snapshot, console errors and failed requests before the
  assertions run.
- **Documentation and packaging drift.** Six published references pointed at
  files this repository does not ship; documented counts (mirror file count,
  test baseline) were stale; `.gitignore` never ignored `release/`, so one
  local packaging run left ~40 MB of build output in the tree; and
  `release.yml` had no guard against a stray installer returning. A new
  `test_public_docs_consistency.py` reads every published document and source
  comment for `docs/*.md` and `tools/*` references and fails when one does not
  exist, so this class of drift cannot come back silently.

### Verification

Run at this release, on Windows 10/11 x64:

```text
backend    python -m pytest backend/tests -q        903 passed, 1 skipped
coverage   pytest --cov=backend --cov-fail-under=75  TOTAL 84.92%
frontend   node --test frontend/tests/*.test.mjs    117 passed
syntax     node --check on every js/*.js,*.mjs       all pass
lint       python -m ruff check backend tools       All checks passed
browser    core-paths (nav/a11y/FCP)                3 passed
browser    deep-paths (full)                        9 passed / 3 skipped
browser    adversarial                              2 passed / 5 skipped
mirror     tools/check_release_mirror.py            CLEAN, 269 files
rust       cargo test                               23 passed, 0 failed
```

The Rust suite needs `CARGO_TARGET_DIR` pointed at a short path outside the
repository; under `src-tauri/target` the `ring` C compile fails with an empty
stderr. The root cause is not narrowed to a line, so treat that setting as a
workaround rather than an explanation.

Release artifacts (portable channel only):

```text
LunarShroud-1.0.0-portable-x64.zip     40,898,399 bytes   6ce47552…
launcher LunarShroud.exe                                064f6895…
backend  backend.exe                                    7a03e8e4…
```

The zip embeds exactly the launcher/backend pair above (digests verified by
reading the archive back). It was extracted and launched: healthy start, `401`
without a token, gateway key returned empty, `GET /api/system/storage` reporting
all three databases writable, `POST /api/chats` accepting a `seed: null`
parameter, and error responses carrying CORS headers. No residual process or
listener after exit.

`LunarShroud_1.0.0_x64-setup.exe` was built and byte-scanned for builder
identity, but it is **not published**: this version has not been through an
install → start → uninstall round trip, and shipping an unvalidated installer
would be worse than shipping one channel.

### Not verified at this release

- 8-hour soak and the multi-hardware matrix. A 4-hour real-model soak passed
  (7,186/7,186 requests, 0 failures, p99 0.281 s, stable RSS).
- Code signing. SmartScreen will warn on first run.
- Installer install / start / close / uninstall round trip — which is why the
  installer is not published for this version.
- Build-provenance attestation.

## [0.9.0-beta.2] - 2026-10-17

### Added

- llama.cpp v0.7.0 alignment: use-case recipes (`/api/params/recipes` plus the
  recipe row in the parameter editor), nine capability-driven parameters
  (pooling, embedding normalization, prompt caching, router-mode directory and
  limit, thinking mode, reasoning format, chat-template kwargs, RPC),
  argument-position allowed-value parsing (`{a,b,c}` / `[a|b|c]`),
  build-aware select validation, the annotated numeric-default fix
  (`--moe-cache-mib` no longer parses as `0,disabled`), and crash translation for
  `GGML_ASSERT` lines.
- AI tools and MCP parameter group.

### Changed

- Backend is PyInstaller **onedir** rather than onefile. Onefile extracts
  ~20 MB to `%TEMP%` on every start; when the temp directory is redirected,
  read-only or scanned, the bootloader prints only "Could not create temporary
  directory!" and hangs, and a hard kill leaves extraction directories behind
  (measured: 167 directories, 2.2 GB). Onedir never touches temp.

### Fixed

- Probe-hang / thread-starvation (H1), restart launch-history (M1),
  instance-log rotation and cleanup (L1), BOM config (L2).
- Corrupt `history.db` and `config.json` are quarantined and rebuilt instead of
  blocking startup.

### Security

- Readiness probe authenticates with an HMAC challenge-response over a nonce
  rather than echoing `session_id`, which any local process that wins the port
  could replay.
- Each backend generation rotates both `session_id` and token; `get_backend_session`
  returns empty until the new generation passes the HMAC check.
- Single-instance mutex plus `ShowWindow`/`SetForegroundWindow` restore.
- WebView2 data directory is placed beside the executable instead of relying on
  the Tauri default under `%LOCALAPPDATA%`, which fails under a sandboxed or
  restricted token.

## [0.9.0-beta.1] - 2026-08-16

First packaged candidate. Launcher for `llama-server.exe` with parameter
editing, presets, multi-instance start/stop, bounded live logs, CPU/memory/GPU
monitoring, launch history and a tray lifecycle. Unsigned; beta because
real-model and hardware soak coverage was incomplete.

Known limitation carried forward: a `--cache-ram` default of 8192 enables
host-side prompt caching, and a 4B model was measured growing from 5.2 GB to
11.4 GB RSS over 10 minutes before plateauing. This is llama.cpp behaviour, not
a launcher leak.
