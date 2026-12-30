# Agent tools (Chat surface)

> **The separate Agent workbench page no longer exists.** Agent mode is a property of
> a conversation inside **Chat**, driven by the composer's pills and the approval cards
> in the transcript. This file keeps its old name for link stability;
> `ui/src/lib/agent/client.ts` is the client used by project runs in Chat, and
> `ui/src/lib/agent/runOptions.ts` was deleted with the old page. Do not describe or
> rebuild a dedicated workbench screen.

Agent mode lets a local model read, write and run commands inside **one folder you
authorize** — and, when you opt in, call tools advertised by MCP servers you already
run, and fixed commands from tool packs you placed in the data directory.

It is not a sandbox. It is a set of constraints that bound what a mistaken decision can
reach.

## Consent levels

How often you are asked is a setting with four levels (Settings → Security, config key
`agent_tool_permission`):

| Level | When it asks | Stays inside the authorized folder |
|---|---|---|
| **Ask every time** (default) | every write and every command | yes |
| **Approve for me** | only when the call looks risky — an executable target, an interpreter, a destructive shell or git command, an install/exec step, or a curl/wget request to a non-loopback host | yes |
| **Run automatically** | never | yes |
| **Full access** | never | **no** — the model may name any path your account can reach |

The first three differ in *consent*; only the last also changes *scope*. That separation
is deliberate: "stop asking me about the folder I picked" and "I no longer care which
folder" are different decisions, and the level that grants the first must not silently
grant the second.

At **Approve for me**, routine writes and test commands inside the authorized folder
(for example `write_file` to a plain `.txt`, `pytest`, or `npm test`) run without a
prompt; the risk signal above still covers the cases where silence would be costly.
`agent_tool_permission` is read when a run starts and stored on that run, so changing
the setting or the permission pill affects the next run, not one already in progress.

Whatever the level, the approval card shows the resolved path and the full argv before
you decide. Four things never change: an executable name is resolved to an absolute path
(a same-named file in the current directory cannot hijack it), child processes have
`LUNARSHROUD_*` stripped from their environment, commands run without a shell, and
network-share (UNC) paths are always refused.

At any level, a pending approval **parks the run**: it does not execute, and it is not
silently dropped.

## The tools

The static catalogue holds **20 tools**; `web_search` / `web_fetch` join it when
the egress gate is open, and `mcp_resource_list` / `mcp_resource_read` join it when
`mcp_enabled` is on with at least one bound server. The catalogue API (not this
table) is the authority for what ships in a given build.
`backend/core/agent_declarations.py` is the **single source** of tool schemas for
every chat turn: project runs and plain rootless chats all execute on the server
agent loop (`/api/agent/runs`). The browser keeps no hand-copied schema tables and
declares no tools itself — `test_the_frontend_and_backend_agree_on_the_tool_catalogue`
fails if one comes back. Risk below is the catalogue's per-tool class, while the
per-call preview can raise a risky write target or command to `high`; the approval
column states what the server's consent gate does with that call. The Tools page
and the composer tool list render what `GET /api/tools/catalog` and the server
preview send, never a hard-coded copy:

| Tool | Risk | Approval | What it can reach |
|---|---|---|---|
| `read_file` | normal | no prompt | one text file inside the authorized folder |
| `file_glob_search` | normal | no prompt | file names matching a glob, inside the folder |
| `grep_search` | normal | no prompt | literal text in files inside the folder |
| `list_directory` | normal | no prompt | direct children of one subfolder |
| `get_file_info` | normal | no prompt | size, modification time and type of one path |
| `sequential_thinking` | normal | no prompt | structured reasoning only — touches nothing |
| `plan_write` | normal | per dial (asks at **Ask every time**) | records a plan for this run; optional `completed_steps` reports progress; touches nothing on disk |
| `sub_agent` | high | every call at **Ask every time** and **Approve for me** | one serial, read-only child investigating a self-contained task; returns only its final conclusion; cannot write, run commands, use the network, or spawn another child |
| `memory_read_notes` | normal | no prompt | reads the persistent memory notes |
| `kb_list` | normal | no prompt | lists local knowledge bases or one base's indexed documents |
| `kb_search` | normal | no prompt | keyword/semantic search over existing knowledge-base indexes |
| `kb_read` | normal | no prompt | reads an indexed document by paged character offsets |
| `write_file` | write | per dial (asks at **Ask every time**; per-call `high` executable targets also at **Approve for me**) | creates or replaces one file inside the folder |
| `edit_file` | write | per dial (asks at **Ask every time**; per-call `high` executable targets also at **Approve for me**) | replaces an exact substring in one file inside the folder |
| `create_directory` | write | per dial (asks at **Ask every time**) | creates a directory (with parents) inside the folder |
| `move_path` | write | per dial (asks at **Ask every time**; per-call `high` executable destinations also at **Approve for me**) | moves or renames; both ends must stay inside the folder |
| `memory_add_note` | write | per dial (asks at **Ask every time**) | appends one note to persistent memory |
| `memory_remove_note` | write | per dial (asks at **Ask every time**) | deletes one note by its index |
| `kb_manage` | write | per dial (asks at **Ask every time**) | creates/imports/deletes/refreshes a knowledge base (requires the authorized folder) |
| `run_command` | command | per dial (asks at **Ask every time**; per-call `high` argv also at **Approve for me**) | one program, no shell, inside the folder |
| `web_search` | command | no prompt by default; **every call at every level** when `web_tools_auto_approve=false`, and only when the gate passes | the search provider you configured |
| `web_fetch` | command | no prompt by default; **every call at every level** in strict mode, gate-gated | one http(s) URL; the full URL is shown on the strict-mode card |

Reads skip the prompt because the worst outcome of a wrong read is reading a file that
was already in a folder you chose. They still pass through the same path sandbox and are
still logged as events, so the transcript shows every file the model opened. The
read-only network pair follows the same default: `web_search` / `web_fetch` run
silently and are recorded as `tool_call` / `tool_result` events. The separate
`web_tools_auto_approve` switch (Settings → Web search, default on) restores
per-call approval at every level and refuses session/conversation shortcuts when
turned off; the URL validator and link-local refusal still apply in both modes.

The declarations are not the grant. For a project run the server resolves the
conversation's `enabled_tools`, MCP binding and web-search switch, plus the active
skill's allow-list, from stored records rather than from request-supplied policy
fields. The same lists narrow both the declarations and dispatch, so a stale or
invented tool name is refused even when the model echoes it. A fixed skill's
`allowed_tools=[]` and a conversation's `enabled_tools=[]` both mean "no tools".
When `enabled_tools` is **unset** (absent or `null`), the server offers **every
currently available built-in tool** that the run's folder and network gates permit —
not a minimal checklist: with an authorized folder that is the whole built-in set
minus the network pair unless the global switch and the conversation's switch are
both on; without a folder, every folder-backed tool (reads, writes and
`run_command`), `kb_manage` and `sub_agent` are excluded and only the rootless
tools (plus any gated network/MCP/pack channel) remain. This is the default for a
new conversation; the user no longer has to tick each built-in tool. An explicit
stored list narrows the set to those names (still subject to the same gates).
Tool packs are **opt-in** (`include_tool_packs` / `enabled_tool_packs`), never
injected merely because pack files exist on disk. Rootless runs are supported
(`root` may be `""`) and cannot spawn `sub_agent`.

Project runs receive the same server-side context as plain chat: bound knowledge
bases, persistent memory when enabled, the active skill's instructions, the global
system prompt, and the conversation's own prompt, merged in the same precedence
order. The three-state `thinking` choice becomes
`chat_template_kwargs.enable_thinking`; it never travels as a bare upstream field.

Two facts the table cannot show:

- **The memory tools and the memory panel are the same store.** `memory_add_note` /
  `memory_remove_note` write the notes the panel displays and every later
  conversation injects, so the approval card shows the exact text that will persist.
- `sequential_thinking`, `plan_write`, the three memory tools and `kb_list` / `kb_search` /
  `kb_read` need **no authorized folder** (`ROOTLESS_TOOLS` in `core/agent_tools.py`):
  they have no filesystem side effect. `kb_manage` is deliberately **not** rootless — it
  imports arbitrary absolute paths, so it stays behind the authorized folder.

Dynamic names — `mcp__<server>__<tool>` and `tool_<pack>` — are deliberately **not**
in this table or in the frontend mirror. They are data-driven: a static list that
pretends to contain them would have the UI chase a moving set. The two sections
below describe what those names point at.

## MCP servers

An MCP (Model Context Protocol) server is a **separate process or endpoint you
already run** whose tools the model may call. The launcher never installs,
downloads or bundles one — a registry entry is a description, nothing more. It
keeps the same "describe, never install" rule the retired external-engine
registry followed. Entries live in `mcp_servers.json` inside the
data directory: a `stdio` command, or an `sse` / `streamableHttp` URL, plus the
tools you disabled on that server.

Everything stays off until you turn it on, twice:

- **Global gate.** `mcp_enabled` in Settings is **false by default**. With it off,
  no MCP tool is ever declared, whatever a conversation binds.
- **Per conversation.** The composer's tools pill binds `enabled_mcp_servers` onto
  the conversation. A server that is not bound to this conversation is refused at
  the execute endpoint even with the global gate on.

The guards are the built-ins' guards, re-applied on the new channel:

- **A bare name is resolved at every spawn.** Saving a server validates the stdio
  command through `which_on_path`, but the registry is a hand-editable file in
  your data directory — PATH changes, files move. Every spawn re-resolves and
  refuses an unresolvable name, so a file planted in the backend's working
  directory is never picked up (this exact hijack was planted and measured, as it
  was for `run_command`).
- **Children get a minimal allow-listed environment.** `minimal_child_env()` — the
  same allow-list `agent_commands` uses — starts the child with only the variables it
  needs; `LUNARSHROUD_*` (the launcher's session token among them) cannot flow
  through, and neither can an inherited `OPENAI_API_KEY`. The server's configured env
  is merged **on top** — your value wins.
- **No shell, no window.** `Popen(..., shell=False)`; the working directory is the
  data directory, not the backend's (user-writable in packaged mode) CWD.
- **HTTP transports are loopback-only by default.** A remote host needs an
  explicit opt-in, `LUNARSHROUD_ALLOW_REMOTE_ENGINES=1` (the variable name is a
  leftover from the retired engine registry; MCP reads it today),
  re-checked on **every** call, not only at save time. `trust_env=False` and
  `follow_redirects=False`: a loopback RPC must not detour through a half-dead
  system proxy or silently follow a redirect to a host the user never chose.
- **Bounded.** 1 MiB per stdio line, 32 MiB per stdio session, 1 MiB per HTTP
  body, a 200-line stderr tail, and every conversation has a deadline that kills
  the whole child process tree on expiry. Sessions are request-scoped
  (spawn → initialize → call → kill), so a call cannot leak a daemon.
- **Every env value is masked on every response.** The page can only ever see
  `••••••` or the key names — the registry stores values, nothing else echoes them.

Wire naming: an advertised tool becomes `mcp__<server>__<tool>`, both segments
cleaned to ASCII slugs (several providers refuse non-ASCII tool names outright —
a Chinese server name would otherwise break **every** tool call on the request),
with deterministic numeric suffixes for collisions computed across all enabled
servers, so a name the model saw at declaration time resolves at execution time.
The tool listing is cached for 60 seconds; Tools → refresh clears it explicitly.

Risk is always **`high`** — third-party behavior is unknowable — so **Ask every
time** (`request`) and **Approve for me** (`delegate`) stop for every MCP call.
Two per-server switches complete the picture:

- `disabled_tools` removes a tool from the declarations, and the execute endpoint
  still refuses it with a readable error. Disabling must hold at execution, not
  only in the list the model saw.
- `disabled_auto_approve_tools` means **never auto-approve**: the UI never offers
  "always allow this session" for such a tool, no session or conversation grant is
  remembered, and every call still asks in **all four tiers**, including `auto`
  and `full`.

One honest boundary: apart from a tool listed in `disabled_auto_approve_tools`,
`auto` / `full` do not ask for MCP calls — that is the dial's definition (see the
consent table above), and the workbench loop's session-allow short-circuit is the
generic `agent_batch` logic. The guarantee MCP adds on top of the dial is "always
the highest risk class", not "asks at every dial"; the per-server list is the
explicit opt-in to per-call approval at every tier.

Rendering the Tools page is cache-only by contract: the catalogue GET never
spawns a server and never sends a request. Probe and refresh are explicit POST
actions, and a probe failure is recorded on the server as a status, not raised.

## Tool packs

`DATA_DIR/tools/<pack>/tool.json` is a second way to add a tool without writing
code: `name`, `description`, `command`, `args`, `env`. After you enable a pack it
appears to the model as **one tool**, `tool_<pack>`, whose argv is fixed by the
manifest — the model can call it, it cannot supply arguments to it.
Model-provided argv is the first source of command injection; parameterized
manifests are a later, explicit decision, not something the model talks its way
into.

- Enable state lives in `tools-state.json` next to the packs. The launcher never
  rewrites your `tool.json` — overwriting a hand-written manifest to flip a bit
  would destroy the user's diff.
- Packs are **disabled by default**; a pack whose command cannot be resolved is
  refused enable rather than enabled-and-broken.
- Execution re-resolves `argv[0]` through `which_on_path` and re-checks that the
  file exists **every run** — the scan cache is never trusted for spawning, for
  the same hand-editable reason as MCP.
- The child environment is `minimal_child_env()` — an allow-list stricter than
  `sanitized_child_env()`; an inherited `OPENAI_API_KEY` was measured leaking into
  a tool result — plus the manifest's own env.
- Output and duration bounds are the same constants `run_command` uses, so a pack
  cannot reach further than a command can.
- Risk is `high`, like MCP: the manifest is third-party code by definition, so
  `delegate` asks every time.

## The composer: pills, the live strip and session approval

The chat input is the first-class surface for what this conversation may reach.
Four pills above the composer. Tools, web search and knowledge base are views of
**the conversation's own record** (never a parallel store); the permission pill
edits the global default tier. There is **no Agent-mode pill**: agent mode is no
longer a separate toggle, and the old page that hosted it was removed.

Chat presets — a system prompt plus generation parameters, with `max_tokens`
defaulting to 8192 — live in the sidebar's fixed Presets row and manager. The
right-hand inspector edits the conversation's model/instance, knowledge base,
system prompt, thinking, sampling and per-conversation memory; it does not hold
the tool folder, tool selection or web-search switch.

- **权限** — the consent dial (see the table above). It is a pill because the level
  must be visible where a tool call is about to happen; changing it writes the global
  `agent_tool_permission` setting and applies to new runs, while a run in progress
  keeps the tier it started with.
- **工具** — a checklist over the real catalogue for the built-ins, plus one row
  per MCP server. Writes the conversation's `enabled_tools` allow-list (absent =
  every available built-in tool the gates permit, `[]` = none, a list = exactly
  those after the same gates) and the MCP binding through the conversation-params
  API; the right-hand inspector no longer edits tool selection. A "manage" entry
  jumps to the Tools page.
- **联网搜索** — **always rendered**, in every state. It is enabled when the backend
  says search is usable, and `aria-disabled` (not hidden) when it is not, with the
  backend's `web_search_unavailable_reason` as the tooltip; clicking an unavailable
  pill opens the search settings instead of doing nothing. Availability is never
  inferred from "endpoint is non-empty" on the client. The global capability ships
  on, but a new conversation's own switch starts off and must be turned on in this
  pill before `web_search` / `web_fetch` are offered to the model.
- **知识库** — binds the knowledge base for this conversation, the same column
  the inspector writes.

Above the pills, a slim status strip reports a tool call that is genuinely in
flight (300 ms debounce so a fast call never flashes, `aria-live="polite"` for
screen readers). It is purely informative — every decision still lives in the
transcript's approval cards.

Pending approvals are submitted through the batch panel to
`/api/agent/runs/{id}/approve-batch`, and calls in one batch are pre-registered so
several pending calls can be answered in one click.

**Scope of `allow_session`, stated precisely**: a remembered grant is keyed on the
tool **plus the resolved scope** — target path, argv and arguments
(`agent_approvals._scope_key`), so approving `write_file a.txt` does not approve
`write_file b.exe`. Exact scopes are remembered for the current run. In addition,
routine non-high-risk file writes (`write_file`, `edit_file`, `create_directory`)
are remembered per `conversation_id`, so ordinary writes to the same scope in
later runs of that conversation do not ask again. Forced MCP entries
  (`disabled_auto_approve_tools`) never take a session or conversation shortcut; the
  network pair does not either when strict `web_tools_auto_approve=false` is set. When a grant cannot be remembered,
the server honestly falls back to `allow_once` (`scope_remembered=false`).
Tool calls per run stay bounded by the run's tool budget, and four consecutive
tool failures stop the run with an explicit error.

## How a turn is drawn in the transcript

**One turn is a sequence of runs and answers, not a stack of cards.** A *run* is a
maximal stretch of a turn that is not answer text — its thinking, its tool calls and
any blank text between them. Only **non-blank answer text** ends a run. So a turn that
searches four times, reads its notes, reads a file and searches the web, then answers,
draws as **one** collapsible block followed by the answer.

Why this rule and not "one card per call": measured 2026-12-09 on a single question
that produced six `kb_search` attempts, the old rendering emitted six full-width cards
of pretty-printed `JSON.stringify(arguments, null, 2)` between the question and the
reply. The transcript read as a log file, and the answer — the thing the user asked for
— was pushed off screen. The rule is implemented once, as a pure function
(`ui/src/features/chat/turnSegments.ts`), and tested on its own
(`ui/tests/turnSegments.test.ts`: twelve cases covering blank-text deltas, a second run
after an answer, a calls-only turn, and key stability).

**The block header is the summary.** `思考了 1s · 6 calls · kb_search × 3 ·
memory_read_notes · read_file · +1`. While the run is live the label shimmers; once it
settles it states the elapsed time. `chat_tool_display` sets the default open state
(`collapse` / `streaming` / `expand`), and a manual toggle always wins — a header that
re-collapsed itself on every chunk would read as a broken control.

**A run that needs an answer is never collapsed.** If any call inside is awaiting
Allow/Deny, the block forces itself open and says how many decisions are pending.
Folding the buttons behind a header would bury the one interaction the turn is blocked
on.

**Each tool has its own view; JSON is the fallback, not the default.**

| Tool | What the row shows |
|---|---|
| `kb_search`, `kb_manage` | one entry per hit: document name, page, heading, snippet |
| `read_file`, `list_directory`, `search_files` | the resolved path as a header, then the content or listing |
| `web_search`, `web_fetch` | one entry per result: title, host, snippet |
| anything else | the arguments as JSON — the honest representation when the shape is unknown |

`run_command` deliberately has **no** command-line view: laying an argv out like a
shell string invites copying it back into a terminal, where the quoting differs, and
the executor never uses a shell anyway. Its arguments stay visibly structured.

These views are presentation only. They do not recompute risk, permission or
confinement — those come from `agent_preview.describe`, the one implementation the
executor also consults (AGENTS §2.54). A view can only choose how to show something the
gate already allowed.

**A result settles the call.** Once a result row exists there is no question left, so
the approval card is not drawn for it — the tool's own view is. Rendering the preview's
verdict *beside* an existing result produced a card that said "该调用被拒绝" while the
result sat underneath it, which is a contradiction the reader cannot resolve. The
outcome is persisted in the result row's `stats.ok`, so a reload cannot turn a denial
green; rows written before that change carry no flag and render a neutral state rather
than inventing a verdict.

**A `role: 'tool'` row is not drawn on its own.** Its content is already inside the run
that owns the call, so drawing the row as well printed every result twice. The one
exception is a result whose requesting call is absent from the transcript (a deleted
assistant message, or a project run whose assistant rows carry `stats: {}`) — those
keep their own disclosure so nothing becomes unreachable.

## The path sandbox

Every path a tool receives is resolved by `chat_tools.resolve_inside`, which calls
`Path.resolve()` **before** comparing against the authorized root. That ordering is what
makes symlinks and Windows junctions ineffective: a link pointing at `C:\Users` resolves to
`C:\Users`, which is not inside the root.

Rejected outright:

- absolute paths **outside the root** (`C:\Windows\...`, `/etc/passwd`) — an
  absolute path *inside* the root is accepted, because the check is on the
  resolved target, not on the spelling. (This line said "absolute paths" flatly
  until 2026-12-08; `chat_tools.path_verdict` compares the resolved path against
  the root, so `root\f.txt` written absolutely is legal. The third-party audit
  flagged the contradiction.)
- UNC paths (`\\server\share`) — they initiate a network request, and this is
  refused at **every** level including `full`
- drive-relative paths (`D:foo`), whose meaning depends on the process working directory
- `..` traversal that climbs out of the root
- a prefix-sharing sibling (`root-evil` is not inside `root`)

The root itself is a legal target only for the search tools, where "search everything"
is the common case. Reading a directory is meaningless, so `read_file` rejects it.

## Command execution

`run_command` takes `argv` as a **list**: the program first, then its arguments.

- **No shell.** `subprocess.run(..., shell=False)`. A shell would give `;`, `&&`,
  backticks and variable expansion meaning, turning the model's argument string into a
  program.
- **No bare-name resolution.** `argv[0]` must either be an absolute path or resolve
  through `PATH` to one; otherwise the call is refused. Windows' `CreateProcess` searches
  the *launcher's own* working directory first for a bare name, so a file planted there
  would run in place of the intended program. Measured: a planted `agentprobe.exe` in the
  launcher directory executed before this rule existed.
- **Minimal environment.** `minimal_child_env()` starts the command with an allow-list
  (it is built on `sanitized_child_env()`, which strips every `LUNARSHROUD_*`
  variable). Those carry the launcher's session token; a spawned process must not
  inherit it (AGENTS §2.4), and an inherited `OPENAI_API_KEY` must not leak into a
  tool result either.
- **Bounded.** 300 s wall clock, 64 KB of captured output; exceeding either is reported,
  not silently truncated. The model-facing output stays capped; the raw command
  stream is additionally written to the separate agent cache (below) when room is
  available, and the tool row offers to open that retained text.
- **Fixed working directory**, resolved through the same sandbox, so a command cannot be
  pointed outside the folder.

Risk classification in the approval card is coarse on purpose: `rm`, `del`, `format`,
`powershell`, `cmd`, `reg`, `diskpart` and friends are marked **high-risk**, so they do
not look identical to `npm test` when you are clicking quickly. At **Approve for me**
the command classifier also marks:

- **Git:** anything that can mutate refs/worktree or use the network — `reset`,
  `clean`, `checkout`, `restore`, `switch`, `push`, `pull`, `fetch`, `rebase`, `merge`,
  `commit`, `add`, `rm`, `mv`, creating a tag, `stash` other than list/show, unknown
  aliases, and so on. Read-only forms such as `status`, `log`, `diff`, `show`,
  `rev-parse`, `ls-files`, `blame` and listing `branch` / `remote` / `tag` stay normal.
- **Package managers:** install/run/execute steps (`pip install`, `npm install`,
  `npm run`, `npx`, `uv`, and so on) are high; read-only queries such as `pip list` /
  `show` and `npm ls` / `view` / `outdated` stay normal. `pytest`, `python -m pytest`,
  `python -m unittest`, `npm test` and `npm run test*` are routine and stay normal.
- **`curl` / `wget`:** high for any non-loopback host, an upload/body method, output to
  a file, redirect-following, or an option outside the small read-only allow-list. A
  plain read-only request to a loopback host stays normal.

It is not an allow-list and not a safety guarantee — it is a signal.

## Approval semantics

| Decision | Effect |
|---|---|
| Allow once | this call only |
| Allow for this tool | this **tool plus its resolved target** for the rest of the run |
| Deny | the call does not run, and a structured refusal goes back to the model so it can choose another path |

Session approval is keyed by the tool **and its resolved scope** — path, argv, MCP
server/tool or the resolved arguments (`agent_approvals.approval_scope`), never the
tool name alone. Approving `write_file a.txt` therefore does not approve
`write_file autoexec.bat`, and approving `npm test` does not approve `npm publish`.
The UI label is shortened to "this tool", but the target is part of the identity.

A pending approval **parks the run**. It never proceeds, and it never silently drops the
call either — dropping it would leave the model waiting for a result that never arrives.
A timeout (600 s) counts as **deny**: the absence of an answer is not consent. The wait
is also bounded by the run's remaining wall-clock budget; if that expires first, the run
fails with the wall-clock reason and records paired tool refusals rather than hanging.

## Stop conditions

Each limit produces a reported failure, never a hang:

| Budget | Value | Why |
|---|---|---|
| turns | 24 | a model can loop |
| wall clock | 900 s | a live deadline across model turns, tool batches and approval waits |
| tool calls | 60 | catches a loop that only calls tools |
| identical calls | more than 3 per run | counted across turns, not reset by each assistant batch |

The wall-clock deadline reaches approval waits and the command loop: a command's
effective timeout is the smaller of its own 300 s budget and the run time left, and
an expired budget kills the process tree. The identical-call map lives on the run; a
successful **different** call clears the other signatures' counters, while repeating
the successful call itself still hits the limit. Completion and budget failures leave
paired tool result rows for every call the assistant turn declared.

Cancellation is checked between turns, after a model reply and inside approval/tool
waits — so the stop button works even while a run is parked on an approval. A cancelled
run reports `cancelled` and can never also report `done`.

## Durable run records, plans and tool history

A real project run writes one additive `agent_runs` row to `chats.db` (run id,
conversation id, status/error, counters, timestamps, `restarted_from`, and the latest
schema-versioned plan). Live events stay in memory; the durable record is what
`GET /api/agent/runs/{id}` falls back to after a restart or registry eviction, and
`GET /api/agent/conversations/{id}/plan` returns the latest plan with its owning run id.
Deleting the conversation cascades to its runs. Plan writes are best-effort like message
persistence: a storage failure is logged and never kills the loop.

`plan_write` records the goal and steps; passing 1-based `completed_steps` marks progress
without replacing the plan. A repeated write with the same steps and no new progress
keeps the statuses already recorded. Each change emits `plan_proposed` (new plan) or
`plan_updated` (progress on the same plan).

Tool history is durable in the transcript itself: each assistant row stores its
`tool_calls` in `stats_json`, and every result is a `role="tool"` row with the matching
`tool_call_id` (and `stats.ok`). Reloading reconstructs the tool cards, and the next run
sends the assistant calls plus paired results back to the model. Ids are normalised
once before either half is persisted, so a missing id in a model reply cannot orphan its
result; the model-visible tool output keeps the configured character cap.

## Agent cache and full tool output

Long tool output is kept separately from conversation history, under
`<DATA_DIR>/agent-cache/` in whatever data directory the backend is using (including
the portable build). Artifacts are opaque `art_<32 hex>` files plus JSON metadata:
run/conversation/call id, tool, sha256, bytes, lines, created time and a `truncated`
flag. They are read by `GET /api/agent/artifacts/{id}` (session token required;
plain text, no-store, integrity headers) and shown on demand from a tool row; the
full text is never added to the model prompt or the message DOM just because it is
stored.

The whole cache directory counts against a **3 GiB quota** and a **2.5 GiB warning
threshold**. At the warning threshold the chat shows a persistent banner with an
explicit clear action; at/above quota new artifacts are refused rather than evicting
existing files. A single artifact is capped at 64 MiB; if only a prefix fits, the
retained bytes and metadata are marked `truncated: true` (the sha256 and byte/line
counts describe the retained prefix, not the original stream). Clearing is always
explicit: `DELETE /api/agent/cache` (optionally scoped by `conversation_id`) or
`DELETE /api/agent/artifacts/{id}`. Deleting a conversation never deletes artifacts,
and conversation history is never pruned automatically. The quota value is a
configurable-by-change default, not a measured recommendation for every disk.

## Notifications, unread state and concurrency

Every persisted run that reaches `done`, `failed` or `cancelled` gets exactly one
row in `agent_notifications` (FK to the conversation). The row keeps its read time;
the feed is also backfilled from terminal `agent_runs` rows so a restart or an
evicted in-memory run cannot lose the badge. `GET /api/agent/notifications` returns
the durable terminal rows plus a separate `pending_approvals` list that exists only
while a live approval is still undecided; resolving, timing out or cancelling removes
the pending entry without inventing a terminal result. `read` is persisted per
notification or per conversation. The chat page polls when open, marks a
conversation read when opened and shows unread/pending counts in the sidebar.

One conversation still has at most one live run. Across the process, at most **two**
live runs are admitted (a third gets a readable 429 busy response); the limit is a
local resource guard, not a measured throughput claim.

## Resuming a failed run

`POST /api/agent/runs/{id}/resume` creates a new run from a terminal **failed** run
and records `restarted_from`. The old row, status and transcript are immutable. A
run is resumable only while it has no successor, its conversation still exists, its
saved transcript boundary (`last_message_id`) yields a complete paired tool history
and its saved config/root/model are still usable. Active, done, cancelled,
already-resumed, truncated/unpaired-history and missing-model cases return a readable
4xx. `config_json` stores the root, params, prompts, policy and model binding; the
resumed run gets a fresh 24-turn/60-tool/900 s budget and the same context policy.
The UI shows a continue action only for the latest run when it is failed and not
superseded, and attaches to the new run through the existing event stream.

## Explicit model binding and no-instance starts

A project run may start with a `model` path / `model_key` (from the request or the
conversation) instead of a running `instance_id`. If the bound model is already
served, the run uses that running instance; otherwise the worker asks
`model_residency.acquire` to reuse or load it, holds `begin_use` for the run and
balances `end_use` in `finally`. `model_loading`/`model_loaded` events expose the
wait. `resident_max=0` and missing bindings are refused before a run starts; an
acquire failure (missing file, VRAM refusal, load timeout) ends the run as `failed`
with the residency message instead of leaving a ghost `running` row. An explicit
model sent together with `instance_id` must match that instance, otherwise the route
returns 409 rather than silently using a different loaded model. The inspector saves
`model`/`model_key` when the user chooses an instance; a bound model that is not
currently running can still start through residency when the page has no matching
active instance. Resume prefers the conversation's current binding.

## Sub-agents

`sub_agent` is offered only to a main run. It takes a single `task` string (up to
2000 characters) and is risk `high`: it asks at `request` and `delegate`, and a
session grant cannot widen it. The child runs synchronously on the parent worker
thread with its own in-memory `RunState`, `persist=False`, no registry entry and no
second persisted transcript. It can use only the read-only subset (file reads,
listing/info/glob/grep, `sequential_thinking`, memory read and knowledge reads)
intersected with the parent's server-resolved allow/enabled lists. It never sees
writes, commands, network, MCP, tool packs, planning or `sub_agent`; a direct or
echoed call is refused at dispatch as well. A single process-wide turnstile permits
one child at a time, and its budgets are the smaller of 8 turns / 16 tool calls /
300 s and the parent's remaining deadline. Only its final text is returned as
`{"summary": ..., "note": ...}` in the parent's next tool result; the parent model
then integrates it into its reply. Grandchildren are impossible by declaration,
`parent_run_id` and dispatch policy.

## Events

The UI renders these event types:

```
turn_started · assistant_delta · assistant_message · turn_retry · plan_proposed
plan_updated · model_loading · model_loaded · tool_call · approval_requested · tool_started · tool_result
tool_denied · error · done · cancelled
```

`model_loading` / `model_loaded` bracket an explicit model binding acquired through
residency; a normal `tool_result` may carry `artifact` metadata when full output
was retained.

`GET /api/agent/runs/{id}/events?after=<seq>` replays from a cursor and then follows the
run. That single path serves both live streaming and reconnect, so a dropped connection
resumes with no duplicates. On overflow the retained window (target 400 events) evicts
per-fragment `assistant_delta` entries first, then the oldest unpinned control event;
`plan_proposed`, `plan_updated` and `approval_requested` stay pinned while the run is
alive. Snapshots and summaries expose
`earliest_seq`, `trimmed_before` and `last_seq`; when a cursor is behind
`trimmed_before`, the stream sends an explicit `gap` frame (a transport notice without
a `seq`, not a run event) before the surviving events, and the UI shows a gap notice
while continuing to surface approvals. A completed stream ends with an `end` frame; a
stream whose retries are exhausted surfaces a visible transport error instead of
silently stopping.

## Limits worth knowing

- **Approving a command is trusting the command.** The constraints above bound what the
  model can *reach* without your consent; they do not make an approved `rm -rf` safe.
- **The model can read anything in the folder you authorize.** Point it at a project
  directory, not at your home directory.
- **Search is on by default; read-only retrieval runs silently and is recorded.** The
  product is local-first, not "never touches the network": the shipped default is
  `web_search_enabled=true` with the keyless `bing` provider, so a fresh install can
  search immediately. `web_search` / `web_fetch` share **one** gate and default to
  silent execution (`web_tools_auto_approve=true`), with every call recorded in the
  conversation. Turn the switch off to restore per-call approval; the strict-mode
  search card shows the exact query that will leave your machine and the fetch card
  the full URL. A provider that needs a key
  (`tavily`) or an endpoint (`searxng`, `custom`) reports a readable reason until it is
  configured. If the user turns the global switch off, neither tool is offered to the
  model and a stale tool name from an earlier turn is refused at the execute endpoint.
  MCP is a third, separately gated surface (above), and tool packs are local by
  construction: a fixed command from a manifest on this disk.
- **Files are written atomically** (temp file plus `os.replace`). A partial write is worse
  than no write — the next read would see a truncated body and the model would "repair" it
  with invented content.
- **`edit_file` requires an exact, unique match.** No regex, no fuzzy matching; a model
  that guesses at formatting produces a successful edit of the wrong region.
