# Agent tools (Chat surface)

> **The separate Agent workbench page no longer exists.** Agent mode is a property of
> a conversation inside **Chat**, driven by the composer's pills and the approval cards
> in the transcript. This file keeps its old name for link stability;
> `ui/src/lib/agent/client.ts` remains only as the reference client for the external
> run API, and `ui/src/lib/agent/runOptions.ts` was deleted with the page. Do not
> describe or rebuild a dedicated workbench screen.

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
| **Approve for me** | only when the call looks risky — an executable target, an interpreter, a destructive command | yes |
| **Run automatically** | never | yes |
| **Full access** | never | **no** — the model may name any path your account can reach |

The first three differ in *consent*; only the last also changes *scope*. That separation
is deliberate: "stop asking me about the folder I picked" and "I no longer care which
folder" are different decisions, and the level that grants the first must not silently
grant the second.

Whatever the level, the approval card shows the resolved path and the full argv before
you decide. Four things never change: an executable name is resolved to an absolute path
(a same-named file in the current directory cannot hijack it), child processes have
`LUNARSHROUD_*` stripped from their environment, commands run without a shell, and
network-share (UNC) paths are always refused.

At any level, a pending approval **parks the run**: it does not execute, and it is not
silently dropped.

## The tools

The static catalogue holds **19 tools**; `web_search` / `web_fetch` join it when
the egress gate is open, and `mcp_resource_list` / `mcp_resource_read` join it when
`mcp_enabled` is on with at least one bound server. The catalogue API (not this
table) is the authority for what ships in a given build.
The backend declares them in
`backend/core/agent_declarations.py`; the frontend mirrors the same name set in
`ui/src/lib/ported/chatTools.ts`, and a test
(`test_the_frontend_and_backend_agree_on_the_tool_catalogue`) fails the moment the
two drift. Risk and approval below are the catalogue's own values — the Tools page
renders what `GET /api/tools/catalog` sends, never a hard-coded copy:

| Tool | Risk | Approval | What it can reach |
|---|---|---|---|
| `read_file` | normal | no prompt | one text file inside the authorized folder |
| `file_glob_search` | normal | no prompt | file names matching a glob, inside the folder |
| `grep_search` | normal | no prompt | literal text in files inside the folder |
| `list_directory` | normal | no prompt | direct children of one subfolder |
| `get_file_info` | normal | no prompt | size, modification time and type of one path |
| `sequential_thinking` | normal | no prompt | structured reasoning only — touches nothing |
| `memory_read_notes` | normal | no prompt | reads the persistent memory notes |
| `write_file` | write | **every call** | creates or replaces one file inside the folder |
| `edit_file` | write | **every call** | replaces an exact substring in one file inside the folder |
| `create_directory` | write | **every call** | creates a directory (with parents) inside the folder |
| `move_path` | write | **every call** | moves or renames; both ends must stay inside the folder |
| `memory_add_note` | write | **every call** | appends one note to persistent memory |
| `memory_remove_note` | write | **every call** | deletes one note by its index |
| `run_command` | command | **every call** (at the default level; the consent dial decides) | one program, no shell, inside the folder |
| `web_search` | command | **every call** (at the default level), and only when the gate passes | the search endpoint you configured |
| `web_fetch` | command | **every call**, gate-gated | one http(s) URL; the card shows the full URL |

Reads skip the prompt because the worst outcome of a wrong read is reading a file that
was already in a folder you chose. They still pass through the same path sandbox and are still
logged as events, so the transcript shows every file the model opened.

Two facts the table cannot show:

- **The memory tools and the memory panel are the same store.** `memory_add_note` /
  `memory_remove_note` write the notes the panel displays and every later
  conversation injects, so the approval card shows the exact text that will persist.
- `sequential_thinking` and the three memory tools need **no authorized folder at
  all** (`ROOTLESS_TOOLS` in `core/agent_tools.py`): they touch nothing on disk.
  Requiring a tool root for them would be a fiction.

Dynamic names — `mcp__<server>__<tool>` and `tool_<pack>` — are deliberately **not**
in this table or in the frontend mirror. They are data-driven: a static list that
pretends to contain them would have the UI chase a moving set. The two sections
below describe what those names point at.

## MCP servers

An MCP (Model Context Protocol) server is a **separate process or endpoint you
already run** whose tools the model may call. The launcher never installs,
downloads or bundles one — a registry entry is a description, the same rule the
external engine registry follows. Entries live in `mcp_servers.json` inside the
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
- **HTTP transports are loopback-only by default.** A remote host needs the same
  explicit opt-in the engine registry uses (`LUNARSHROUD_ALLOW_REMOTE_ENGINES=1`),
  re-checked on **every** call, not only at save time. `trust_env=False` and
  `follow_redirects=False`: a loopback RPC must not detour through a half-dead
  system proxy or silently follow a redirect to a host the approval card never
  showed.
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

Risk is always **`high`** — third-party behavior is unknowable — so **Approve for
me** (`delegate`) stops for every MCP call. Two per-server switches complete the
picture:

- `disabled_tools` removes a tool from the declarations, and the execute endpoint
  still refuses it with a readable error. Disabling must hold at execution, not
  only in the list the model saw.
- `disabled_auto_approve_tools` means **never session-approve**: the UI never
  offers "always allow this session" for such a tool, and the chat execute
  endpoint is per-call by construction.

One honest boundary: at the `auto` / `full` dial nothing asks — that is the dial's
definition (see the consent table above), and the workbench loop's session-allow
short-circuit is the generic `agent_batch` logic. The guarantee MCP adds on top of
the dial is "always the highest risk class", not "asks at every dial".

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
Four pills above the composer, each a view of **the conversation's own record**
(never a parallel store). There is **no Agent-mode pill**: agent mode is no longer a
separate toggle, and the old page that hosted it was removed.

- **权限** — the consent dial (see the table above). It is a pill because the level
  must be visible where a tool call is about to happen; changing it writes the global
  `agent_tool_permission` setting.
- **工具** — a checklist over the real catalogue for the built-ins, plus one row
  per MCP server. Writes the conversation's `enabled_tools` allow-list (absent =
  every tool, `[]` = none, a list = exactly those) and the MCP binding, through
  the same conversation-params path the right-hand inspector uses, so a pill and
  the inspector cannot disagree about what this conversation may do. A "manage"
  entry jumps to the Tools page.
- **联网搜索** — **always rendered**, in every state. It is enabled when the backend
  says search is usable, and `aria-disabled` (not hidden) when it is not, with the
  backend's `web_search_unavailable_reason` as the tooltip; clicking an unavailable
  pill opens the search settings instead of doing nothing. Availability is never
  inferred from "endpoint is non-empty" on the client.
- **知识库** — binds the knowledge base for this conversation, the same column
  the inspector writes.

Above the pills, a slim status strip reports a tool call that is genuinely in
flight (300 ms debounce so a fast call never flashes, `aria-live="polite"` for
screen readers). It is purely informative — every decision still lives in the
transcript's approval cards.

Those cards offer a third decision: **"本会话总是允许此工具"** — in-memory, per
conversation. It is offered **only for the 19 static built-ins**: MCP and pack
names are never eligible, and neither are `web_search` / `web_fetch`, whose
consent contract is per call. The auto-run loop it unlocks is capped at **8**
executions per send and aborts on Stop — a misbehaving model hits a wall instead
of spinning on a grant you clicked once.

**Scope of that grant, stated precisely** (third-party audit, 2026-12-08): the
*workbench* loop's `allow_session` is keyed on the tool **plus the resolved
scope** — target path, argv, server and arguments (`agent_approvals._scope_key`),
so approving `write_file a.txt` does not approve `write_file b.exe`. The chat page
keeps its own per-tool-name set for the auto-run loop described above, which is
narrower in a different direction (one name, any target) but only ever covers the
19 static built-ins. The two are not the same mechanism, and this document used
to describe only the name-based one.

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
  not silently truncated.
- **Fixed working directory**, resolved through the same sandbox, so a command cannot be
  pointed outside the folder.

Risk classification in the approval card is coarse on purpose: `rm`, `del`, `format`,
`powershell`, `cmd`, `reg`, `diskpart` and friends are marked **high-risk**, so they do
not look identical to `npm test` when you are clicking quickly. It is not an allow-list
and not a safety guarantee — it is a signal.

## Approval semantics

| Decision | Effect |
|---|---|
| Allow once | this call only |
| Allow for this tool | this **tool** for the rest of the run — not this argument set |
| Deny | the call does not run, and a structured refusal goes back to the model so it can choose another path |

Session approval is scoped to the tool name rather than to the arguments, because the
alternative is surprising: approving `npm test` would silently approve every later
command. The UI labels it "this tool" for that reason.

A pending approval **parks the run**. It never proceeds, and it never silently drops the
call either — dropping it would leave the model waiting for a result that never arrives.
A timeout (600 s) counts as **deny**: the absence of an answer is not consent.

## Stop conditions

Each limit produces a reported failure, never a hang:

| Budget | Value | Why |
|---|---|---|
| turns | 24 | a model can loop |
| wall clock | 900 s | catches a model that streams very slowly |
| tool calls | 60 | catches a loop that only calls tools |
| identical calls | 3 | a repeated call is not progress, and each repeat costs a round trip |

Cancellation is checked between turns, after a model reply and inside a tool batch — so
the stop button works even while a run is parked on an approval. A cancelled run reports
`cancelled` and can never also report `done`.

## Events

The UI renders exactly these event types, in order:

```
turn_started · assistant_message · tool_call · approval_requested · tool_started
tool_result · tool_denied · error · done · cancelled
```

`GET /api/agent/runs/{id}/events?after=<seq>` replays from a cursor and then follows the
run. That single path serves both live streaming and reconnect, so a dropped connection
resumes with no gap and no duplicates.

## Limits worth knowing

- **Approving a command is trusting the command.** The constraints above bound what the
  model can *reach* without your consent; they do not make an approved `rm -rf` safe.
- **The model can read anything in the folder you authorize.** Point it at a project
  directory, not at your home directory.
- **Search is on by default, and every call still leaves the machine only with your
  approval.** The product is local-first, not "never touches the network": the shipped
  default is `web_search_enabled=true` with the keyless `wikipedia` provider, so a fresh
  install can search immediately. `web_search` / `web_fetch` share **one** gate and
  every call is approved individually — the search card shows the exact query that will
  leave your machine, the fetch card the full URL. A provider that needs a key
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
