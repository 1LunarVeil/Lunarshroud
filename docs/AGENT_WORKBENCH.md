# Agent workbench

The workbench lets a local model read, write and run commands inside **one folder you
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

The static catalogue is **16 tools**. The backend declares them in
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
- **Children get a sanitized environment.** `sanitized_child_env()` strips every
  `LUNARSHROUD_*` variable (the launcher's session token among them); the
  server's configured env is merged **on top** — your value wins, the token never
  flows through.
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
(never a parallel store):

- **工具** — a checklist over the real catalogue for the built-ins, plus one row
  per MCP server. Writes the conversation's `enabled_tools` allow-list (absent =
  every tool, `[]` = none, a list = exactly those) and the MCP binding, through
  the same conversation-params path the right-hand inspector uses, so a pill and
  the inspector cannot disagree about what this conversation may do. A "manage"
  entry jumps to the Tools page.
- **联网搜索** — rendered only when the global gate could actually pass; a pill
  that can never work is worse than no pill. The tooltip names the endpoint host,
  so "where do my queries go" is visible in place.
- **知识库** — binds the knowledge base for this conversation, the same column
  the inspector writes.
- **Agent** — toggles agent mode; the tooltip states the global consent level, so
  "why did this ask me?" has an answer in place.

Above the pills, a slim status strip reports a tool call that is genuinely in
flight (300 ms debounce so a fast call never flashes, `aria-live="polite"` for
screen readers). It is purely informative — every decision still lives in the
transcript's approval cards.

Those cards offer a third decision: **"本会话总是允许此工具"** — in-memory, per
conversation. It is offered **only for the 16 static built-ins**: MCP and pack
names are never eligible, and neither are `web_search` / `web_fetch`, whose
consent contract is per call. The auto-run loop it unlocks is capped at **8**
executions per send and aborts on Stop — a misbehaving model hits a wall instead
of spinning on a grant you clicked once.

## The path sandbox

Every path a tool receives is resolved by `chat_tools.resolve_inside`, which calls
`Path.resolve()` **before** comparing against the authorized root. That ordering is what
makes symlinks and Windows junctions ineffective: a link pointing at `C:\Users` resolves to
`C:\Users`, which is not inside the root.

Rejected outright:

- absolute paths (`C:\Windows\...`, `/etc/passwd`)
- UNC paths (`\\server\share`) — they initiate a network request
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
- **Sanitized environment.** `sanitized_child_env()` strips every `LUNARSHROUD_*`
  variable. Those carry the launcher's session token; a spawned process must not inherit
  it (AGENTS §2.4).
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
- **There is no network tool by default.** The product is offline by contract, and
  `web_search` / `web_fetch` are the only deliberate exceptions, sharing **one**
  gate: enable it in Settings → 系统与引擎, point it at an endpoint you host, and
  tick "allow web search" for a conversation. Every call is approved individually —
  the search card shows the exact query that will leave your machine, the fetch
  card the full URL. With the gate off — the default — neither tool is offered to
  the model at all, and a stale tool name from an earlier turn is refused at the
  execute endpoint. MCP is a third, separately gated surface (above), and tool
  packs are local by construction: a fixed command from a manifest on this disk.
- **Files are written atomically** (temp file plus `os.replace`). A partial write is worse
  than no write — the next read would see a truncated body and the model would "repair" it
  with invented content.
- **`edit_file` requires an exact, unique match.** No regex, no fuzzy matching; a model
  that guesses at formatting produces a successful edit of the wrong region.
