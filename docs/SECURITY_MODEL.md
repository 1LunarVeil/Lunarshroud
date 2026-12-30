# Security Model

## Trust boundaries

LunarShroud trusts the installed application files, the current Windows user, the user-selected `llama-server.exe`, and model files. It does not treat web content, imported model manifests, filesystem paths, REST bodies, WebSocket clients, or llama-server output as trusted.

"`llama-server.exe` is user-selected" is literal: the `llama_server_path` setting has **no default**. A non-empty default would let an implicit bare filename be resolved — and the first resolution candidate is the application directory, which is user-writable (the portable runtime lands wherever the user unpacked it). The launcher then probes that executable at every startup with no user action, so an unchosen default would silently become "execute whatever `llama-server.exe` is sitting in `<install>\backend`". With an empty default the launcher executes nothing until the user picks a path. Explicitly configured bare names are still resolved (application directory, then `PATH`), but that is then a real choice.

The launcher management API is always bound to `127.0.0.1`. Packaged sessions require a per-launch 256-bit random token. WebSockets carry the token as a subprotocol and check their Origin. Source-only unauthenticated development is explicit and cannot be enabled in a frozen backend.

llama-server may be bound beyond loopback only when an API key is supplied. That protects its HTTP API from unauthenticated network clients, but the key is necessarily passed to llama-server on its command line and may be visible to local processes running with the same Windows privileges.

The launcher sends `--cors-origins localhost` by default on builds that support it. Upstream's default is `*`, which lets an arbitrary website read responses from the local model API; the restricted value reflects only local Origins. Model defaults cannot override `cors_origins` (it is a managed key); the user can still change it explicitly in the parameter editor. Builds without `--cors-origins` keep the upstream default, which is reported by the capability schema.

Native chat does not talk to llama-server from the webview. It calls `POST /api/instances/{id}/chat/completions` on the authenticated management API; the backend injects the instance API key (params, or the last `--api-key` in the effective argv) and relays SSE. The key therefore never reaches the page, and the webview does not need a CORS exception.

Conversation text and local text attachments are stored locally in `chats.db` in plaintext under the user's data directory; chat presets and new-chat defaults live in `chat-presets.json` there as plaintext too. Attachments are read by the webview from a user-selected file via the File API and are never uploaded to a service; the backend re-validates the name/text (NUL bytes rejected), recomputes the byte size and enforces per-file, per-message and per-conversation character bounds. Editing a message and branching a conversation are local SQLite operations; a branch is an independent copy that keeps the source thread and its attachments. This data is trusted no further than the current Windows user; users should treat exported Markdown and backups as sensitive if they paste secrets into chat or attach secret files.

Model manifests are optional files beside a user-selected GGUF. The in-app editor treats its input as untrusted, validates it with the normal bounded parser, writes atomically, and backs up the old file under `DATA_DIR/manifest-backups/`. It requires the model path to be an existing `.gguf` and refuses to create a second manifest format beside an existing one, so it cannot be used as an arbitrary-path file writer.

In-app backups live under `DATA_DIR/backups/<name>/` and contain `config.json`, `chat-presets.json` (chat presets and new-chat defaults), `mcp_servers.json`, `tools-state.json`, `runtime-preferences.json`, SQLite snapshots of `history.db` / `chats.db` / `knowledge.db`, the per-model launch settings under `model-defaults/`, and the local tool packs under `tools/`; `logs/` is added only when the user asks. Machine-local runtime/package records (`runtimes/`, `packages/`), `manifest-backups/`, `agent-cache/` and the retired prompt library are not carried. They are ordinary local files with no encryption; `config.json` and `mcp_servers.json` can contain credentials, so backups should be treated as sensitive.

Restore manifests and names are treated as untrusted. Backup names are restricted to `[A-Za-z0-9][A-Za-z0-9._-]{0,80}`; manifest entries must be files under the backup directory, and absolute paths, `..`, escaping paths, symlinks and entries beyond the safety limits of 5000 files / 2 GiB are refused. Every file hash is verified before staging. Only the known top-level user files and the `model-defaults/` and `tools/` domains are eligible to be restored; restoring one of those whole directories replaces it (files absent from the backup are removed), while machine-local records and caches it does not cover are left untouched. Restore uses the ordinary session-authenticated management API, is refused (409) while any llama-server instance is starting, running or stopping, and is staged in `restore-pending.json` to apply only at the next backend start before SQLite opens. A staged restore can be cancelled, and the pending backup cannot be deleted.

Before a restore changes anything, a `pre-restore-*` backup and a raw rollback snapshot are created. Any failure after files start changing restores every touched top-level file and whole `model-defaults/` / `tools/` directory to the pre-restore state, then verifies the result file-by-file; when a rollback is attempted, `rolled_back` is true only when that verification passes. A failure before any mutation (for example a checksum mismatch during inspection) leaves the data untouched and performs no rollback. The failed marker (`restore-pending.failed.json`) and `restore-result.json` are kept, `GET /api/backups` exposes the outcome as `last_restore` (`status`, `error`, `rolled_back`, `pre_restore_path`, plus `rollback_error` and `rollback_snapshot` when a rollback itself fails), and the original backup remains valid for a retry or manual recovery. In that failure case `pending` is empty, and a rollback that cannot be verified keeps its raw snapshot for manual recovery rather than reporting success.

An **integration package** is a directory of llama.cpp build output the user picks as one unit. Detecting it starts the package's own `llama-server.exe` with `--version` in a child process — list argv, no shell, stdin closed, the environment the server itself is launched with minus `LUNARSHROUD_*`, and a timeout that kills the process tree — and never loads a package DLL into the backend. The directory is only read; the manifest is written under `DATA_DIR/packages/`. Binding is not a new trust decision but a later one: it registers that same `llama-server.exe` through the runtime registry, as if the user had picked the file by hand.

**Package tools are a separate, closed channel.** `core/llama_tools.py` can start exactly one program: `llama-fit-params.exe`, taken from the directory of the runtime that would launch. Its arguments are built in code — a caller supplies a model path and two numbers, never an executable or a free-form argument list — and it runs with `shell=False`, the same sanitized environment, output capped in memory and a timeout that kills the tree. No other tool in a package is reachable through it, and `llama.exe` is never started: it carries `download` and `update` subcommands.

Voice features are withdrawn in `2.3.1`: the management backend exposes no `/api/voice/*` routes and no `/ws/realtime` WebSocket, and the gateway exposes no speech synthesis endpoint. `speech` remains a package capability label only (`interfaces` reports it as `registered`).

## Boundaries the model can reach

Four high-impact capabilities were missing from this document until the 2026-12-08
third-party audit flagged it. Each is stated as what the code enforces, and what it
deliberately does **not**.

**Computer use (input injection).** Off by default (`computer_use_enabled: False`).
When enabled, an allow-list is necessary but not sufficient: a built-in blocked list
of shells, terminal hosts, WSL launchers, system-admin tools and credential managers
is consulted **first** and the allow-list cannot override it. Coordinates outside the
captured screen are refused, not clamped. Before every injection the pointer is
sampled three times and must not be in a screen corner; if it is, control is revoked
for the rest of the turn. The Win32 driver runs in the backend process via ctypes,
so a compromised backend can call it directly — this bounds a *model* that has gone
wrong, not an attacker with code execution in the backend.

**MCP servers and local tool packs.** Both are user-supplied executables. Neither may
be spawned by bare name at call time: `argv[0]` is re-resolved through `which_on_path`
on **every** invocation (a registry entry validated at save time is not trusted
later), a `.bat`/`.cmd` image is refused because `CreateProcess` routes those through
`cmd.exe` and would expand `%VAR%` in the configured arguments, and the child
environment is the minimal allow-list with `LUNARSHROUD_*` stripped. HTTP transports
use `trust_env=False` + `follow_redirects=False` and re-check loopback per call. MCP
calls are graded `high` regardless of the dial, so `request` and `delegate` ask every
time; `auto`/`full` follow the dial and do not ask, except tools listed in a server's
`disabled_auto_approve_tools`, which still require per-call approval in every tier and
cannot be session-approved. That last exception is the user's explicit override; for
the rest, `auto`/`full` not asking is the dial's definition rather than a claim that
third-party tools are safe.

**Chat tool approval is a *client-side* gate.** `POST /api/chat/tools/execute`
states that it assumes the call was already approved — it enforces path confinement,
tool-name validity, the skill allow-list and the configured risk level, but it cannot
verify a human clicked anything. Anyone holding the session token can execute the
same tools directly; that token is already full management authority, so this is not a
separate escalation path, but "the user approved it" is a UX property, not a
server-side guarantee. A server-side one-shot approval token bound to the call would
close the gap; it is not implemented.

**`web_fetch` allows loopback and private addresses.** The URL comes from the
**model**. Read-only `web_search` / `web_fetch` run silently by default
(`web_tools_auto_approve=true`) and are recorded as tool events; `web_fetch`'s
structural controls are URL normalisation, the link-local/cloud-metadata refusal below
and no redirects. Setting `web_tools_auto_approve=false` restores a per-call approval
card showing the full URL. Loopback and private ranges are deliberately allowed because fetching from a local
documentation server is normal use. Link-local `169.254.0.0/16` (including the
cloud-metadata address) and known metadata hostnames are refused, after normalising
trailing dots and unwrapping IPv4-mapped IPv6. Hostnames are **not** resolved by the
validator — a DNS name pointing into link-local space is accepted by construction,
which is a documented boundary rather than an oversight. Redirects are never followed.

## Known windows and unimplemented guarantees

Stated here rather than fixed, so no reader is told a guarantee the code does not
provide. Each came from the 2026-12-08 merged audit (three independent reviewers).

**At `auto`, a bare program name still reaches anything on `PATH`.** The audit's 2.2
finding was that an *absolute* program outside the authorized folder ran unconfined
at `auto`; that is fixed — `resolve_program` is given the root for `auto` only, and
`program_confined` is separate from the cwd rule so `request`/`delegate` can still
approve `python -c …` on a visible card. What remains: a **bare name** resolves
through `PATH`, which is how `git`, `python` and every system tool work, so at `auto`
the model can run `cmd.exe`. The program *path* is confined; the program *name* is
not. Closing it would require a positive allow-list of runnable names, which is a
different feature rather than a bug fix.

**Chat tool approval is a client-side gate** — see "Boundaries the model can reach"
above. The merged audit's 2.3 half is fixed (the skill allow-list is now resolved on
the server from the conversation's pinned skill, not from a request field the client
never sent), but the approval click itself remains a WebView responsibility.

**The scheduled-task loop is single-threaded with no per-task budget.** One hung
model call delays every later task, and `stop()` gives up after a 5 s join, leaving
the run row `running` until the next startup reconciles it. Native chat deliberately
has no read timeout; whether the scheduler should have one is a product question,
not an oversight to patch quietly.

**Two restart-path windows are acknowledged, not closed.** `ProcessManager.start_instance`
reserves the port and registers the instance in two separate `_lock` sections — argv
building and OpenVINO device enumeration can spawn a child, so the lock cannot be held
across them. In that gap a stopping generation's monitor thread can `discard` the new
reservation (`_release_port` only scans `_instances`, where the newcomer is not yet
visible). The outcome is a later bind failure the user can retry, not a process
running unmanaged. A generation-tagged reservation would close it; that is a
structural change with its own verification, so it is recorded rather than rushed.
Likewise, if termination times out on the launch-failure path the instance is marked
`FAILED` while `wait(5)` is still outstanding — a very low-probability branch.

**The MCP stdio close path has a theoretical deadlock.** A child that stops reading
stdin can block the background writer while holding the IO lock, and `close()` then
calls `stdin.close()` on the main thread before the kill-tree timeouts run. Static
reasoning only — reproducing it needs a specific CPython lock interleaving, which the
audit itself did not achieve.

**`X-LunarShroud-Memory: used` is emitted but nothing renders it.** The header is
tested and correct; the WebView does not read it, so a turn that injected memory looks
identical to one that did not. Wiring a notice is a UI decision, not a defect fix.

**Child-process output is bounded by time, not by size.** The `--help` and
`--version` probes read the child's entire output into memory before the timeout
applies; for a real build that is tens of kilobytes. The fit-preview tool is capped
(256 KiB), the probes are not. Closing that means replacing `communicate()` on a
path every launch depends on, so it is recorded here rather than changed in passing.

**Integration-package records carry absolute paths.** They are machine-local:
they are not carried in the cross-machine backup, but a data-directory migration
on the same machine copies `packages/` along. If the data directory is copied to
another machine, a record can point at a directory that does not exist; the
launcher re-checks the disk every time it lists packages and reports such a
package as unavailable instead of trying to launch it. Runtime-library detection
covers only a CUDA build's cuBLAS and OpenMP; the libraries other GPU backends
need are not checked.

## Residual risks

- Unsigned builds can be replaced or trigger SmartScreen warnings; use code signing for a trusted public release.
- A malicious or compromised user-selected llama-server executable has the user's privileges.
- Local administrators and same-user malware can inspect processes and application data.
- Dependency audits identify known advisories only; they cannot prove absence of vulnerabilities.
- Real model workloads may reveal resource-exhaustion behavior not covered by unit tests.
- The webview CSP allows `connect-src`/`frame-src` to any `127.0.0.1` port because instance ports are user-configurable; a compromised webview could therefore probe other loopback services.
- The management server does not cap concurrent connections or WebSocket count; a token-holding local client can attempt resource exhaustion.
- Request bodies are capped by declared `Content-Length` and, when absent, by a bounded stream read of the same limit; response sizes from llama-server itself are not capped by the launcher.
- Chat transcripts and exported Markdown are not encrypted; same-user malware and backups can read them.
- **`GET`/`PUT /api/system/config` redact every credential field.** Both `api_server_key` and `web_search_api_key` are blanked before replying; the web-search side reports `web_search_key_configured` as a boolean instead of the value. Because an empty value in a PUT means "keep the stored key", clearing is a separate, explicitly named route for each credential: `DELETE /api/api-server/key` and `DELETE /api/system/web-search/key`. The endpoint remains loopback-only and session-authenticated, but a same-user process that can read the response learns only whether a key exists, not what it is.
- **The local OpenAI-compatible gateway requires a non-empty key.** `api_server_key` still defaults to an empty string, but an empty key no longer means "no authentication": the gateway refuses to start (`GatewayManager.apply`/`start`) and every data-plane request answers 503 until a key is generated or set. When a key is present, callers must send `Authorization: Bearer` (or `x-api-key`) and requests are compared in constant time. The port stays loopback-only; Windows does not isolate loopback ports per user, so the key is what keeps a same-machine process out. `DELETE /api/api-server/key` stops the running gateway rather than returning it to an unauthenticated mode.
- **`open_path` is a Tauri IPC command, not just a UI helper.** It accepts an absolute, existing path and passes it to `ShellExecuteW`; it refuses URLs, UNC paths and 20 executable/shortcut/container suffixes (`exe/com/bat/cmd/ps1/psm1/vbs/vbe/js/jse/wsf/wsh/msi/scr/lnk/url/msc/cpl/jar/hta`). `.lnk`/`.url`/`.msc`/`.cpl`/`.jar`/`.hta` are refused because the shell would execute or load their target rather than open a document. The suffix list is still a denylist, not a sandbox: other document types (`.html`, `.pdf`, …) open with their registered handler, which can itself run code. Every current caller is a "reveal in folder"/"open data directory" button, and a compromised webview already shares the user's privileges, so this bounds an accidental path injection rather than an attacker who can already invoke IPC.
