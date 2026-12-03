# Changelog

Notable changes follow the [Keep a Changelog](https://keepachangelog.com/) structure.

## [Unreleased]

Fixes reported after the 2.1.1 release. Not yet packaged — the next release will
carry them.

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
- `backend/tests/test_version_consistency.py` keeps the version, the README
  statement and the CHANGELOG entry from drifting apart.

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
