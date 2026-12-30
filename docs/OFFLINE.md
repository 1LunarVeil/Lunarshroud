# Offline contract

LunarShroud is a **local launcher**: once installed, every launcher feature must
work with no internet connection *unless the user opts into an outbound feature
below*. This is a product invariant, not a best-effort goal; "local data" does not
mean "the app never sends a request", and search ships on. The automated guard is
`backend/tests/test_offline_contract.py`.

## What never needs the network

- Frontend assets: HTML, CSS, ES modules, icons and fonts are all shipped under
  `ui/` (built into `ui/dist`). There are no CDN scripts, remote fonts or remote `@import`s.
- Backend startup, config, history, model scanning, GGUF probing,
  runtime registration and capability probing are pure local operations.
- The UI talks to the backend over loopback (`127.0.0.1`); the backend talks to
  `llama-server` over loopback. The Tauri shell probes the backend readiness
  endpoint over loopback with redirects disabled and proxy environment ignored.
- No update checker, telemetry uploader, model downloader, or remote catalog is
  present **in the default build**. A downloader exists in scope as an **opt-in,
  off-by-default** feature (see "The second opted-in exception" below) and never
  runs unless the user turns it on and supplies a source.
- Draft-model compatibility (B3) reads local GGUF metadata only: total
  vocabulary size plus the first 256 token strings, cached by path/mtime/size.
  A missing/unreadable signature is reported as `unknown`, never as a match.
- Native chat stores conversations in local `chats.db` and streams through the
  backend's loopback proxy. Markdown rendering is a shipped ES module; there is
  no remote chat, analytics or sync service.
- Backups are local files under `DATA_DIR/backups/` covering configuration, chat
  presets/defaults, MCP configuration, tool packs and their state, model
  defaults, SQLite snapshots and optional logs; restore is verified, applied at
  the next startup, and rolls back on failure. No cloud backup or remote
  account is involved.
- Integration packages and tools are local. Detecting a build directory reads
  its files and runs the package's own `llama-server.exe --version`; the memory-fit
  preview runs the package's own `llama-fit-params.exe`. The launcher never runs
  `llama.exe`, whose `download` and `update` subcommands reach the network, and
  never passes `-hf` / `--hf-repo`. No speech model or TTS service is launched.

## The one non-opted-in external interaction

The opt-in network features (search, fetch, MCP, the model downloader) are listed
below. Everything else works without a connection. Registered inference engines
used to be a fourth exit and were removed on 2026-12-07 — see the section below;
this sentence still named them until 2026-12-08, contradicting its own later
paragraph. One thing is not a feature switch:

`ui/src/features/help/HelpPage.tsx` contains links to llama.cpp releases and related public
documentation. They are ordinary user-clicked `<a target="_blank">` links that
open in the system browser. The app does not fetch them, and the UI remains
fully usable when they are unavailable.

## Registered engines were an outbound channel (removed 2026-12-07)

This section used to describe a registry of user-supplied OpenAI-compatible
engines (vLLM / SGLang / LM Studio on another host). **That channel is gone** —
see `docs/ENGINES.md` for why. With it goes the corresponding outbound exit: the
launcher no longer talks to any inference server other than the `llama-server` it
starts itself, over loopback.

The remaining outbound exits are unchanged: user-clicked documentation links, the
optional web search, `web_fetch`, the optional model downloader, and MCP servers
the user registers explicitly.


## Local prerequisites (not network dependencies)

The user still needs:

- Windows WebView2 Runtime (usually present on Windows 11);
- a local `llama-server.exe` build matching the GPU — picked as a single file, or
  a whole build output directory bound as an integration package;
- local GGUF model/draft/mmproj files;
- GPU drivers and CUDA/Vulkan runtime DLLs as required by that build.

These are files on the machine. The launcher's job is to detect missing files
and explain the problem locally, not to download them.

## Network policy in the Tauri shell

`src-tauri/tauri.conf.json` restricts runtime connections:

```text
connect-src 'self' ipc: http://ipc.localhost http://127.0.0.1:* ws://127.0.0.1:*
frame-src   'self' asset: https://asset.localhost http://127.0.0.1:*
```

`ipc:` / `http://ipc.localhost` are Tauri's in-process bridge, not a network
endpoint: the webview uses them only to call `get_backend_session`. Without
them WebView2 logs a CSP error on every invoke and Tauri silently falls back to
`postMessage`; the bridge is faster and keeps the console clean.

The only `reqwest` use in the Rust shell is the loopback readiness challenge;
proxy environment variables are ignored and redirects are disabled. The Python
backend health probe uses `httpx` with `trust_env=False` for the same reason.
The CSP and these calls are pinned by the offline contract test.

## If a future feature needs the network

It must be **opt-in, off by default, and never required for launch**. Any new
remote asset or import should fail the offline contract test first; update the
test and this document together only when the product decision is explicit.

## The opted-in exceptions: web search and web fetch

`web_search` 与 `web_fetch` 是仅有的两个联网工具，且**共用同一组开关**——
fetch 不另设开关，因为"搜到的链接再多一次点击就能抓"意味着单独的 fetch
开关控制不了真实边界。

**联网不等于把数据交出去。** 产品承诺是"数据存在本地、不依赖云端"，不是"这台
机器永远不接触网络"。搜索是用户显式启用的只读出站动作，默认开启、开箱可用；
只读检索默认静默并留痕，设置里的「联网检索免逐次审批」可恢复每次确认——这两件事
并不冲突，把搜索默认关死只是把一个能力做成摆设。

- **One switch, owned by the user.** `web_search_enabled` ships **on**, and the
  in-app toggle is how a user turns it off. There is no second "endpoint required"
  gate for the built-in providers: `bing` (the default) needs neither key nor
  endpoint, so a fresh install can search immediately. A conversation may still tick
  whether search participates, and a provider that *does* need a key (`tavily`) or an
  endpoint (`searxng`, `custom`) reports a readable reason until it is configured.
- **The provider is a visible choice.** The catalogue is built in
  (`core/web_search_providers.py`), and the settings row names the service and states
  where queries go. `custom` and `searxng` stay loopback-only unless
  `LUNARSHROUD_ALLOW_REMOTE_ENGINES=1`; the named public providers are, by
  definition, remote.
- **Read-only retrieval runs silently by default and every call is recorded.**
  `web_tools_auto_approve=true` lets search/fetch run without approval cards; their
  `tool_call` / `tool_result` events stay in the transcript. Setting it to `false`
  restores per-call approval at every tier, with the query (for `web_fetch`: the
  full URL) on the card. A query is user text leaving the machine; it is not a
  background request.
- **Bounded, and proxy-aware in the right direction.** `follow_redirects=False`
  everywhere (a redirect to another host would silently change the destination), with
  caps on response bytes and result count. Proxy use follows the traffic: a
  user-supplied loopback endpoint sets `trust_env=False` (a dead Clash rule must not
  swallow it), while a **public** provider honours the system proxy — forcing
  `trust_env=False` there made every search time out on machines that can only reach
  the internet through a proxy. `web_fetch` accepts only text-ish content types,
  strips HTML down to readable text, and refuses link-local/cloud-metadata addresses
  (`169.254.0.0/16`, `metadata.google.internal`) while still allowing loopback and
  private-LAN URLs.
- **MCP servers are a third, separately-gated surface.** An MCP server registered
  in `mcp_servers.json` speaks HTTP only to an endpoint the user typed there
  (loopback by default, same opt-in for remote), and the whole feature is off
  until `mcp_enabled` is switched on in settings. Its URL literals are scanned by
  the same offline-contract test that pins search and fetch.
- **Tool packs are local by construction.** A pack is a fixed command from a
  `tool.json` manifest the user wrote under the data directory's `tools/` folder —
  there is no remote manifest, no registry to sync and no download path, so a pack
  cannot introduce network egress at all. It is included here because it is one of
  the channels a model call can reach, not because it can reach the network.
- **Nothing else changed.** Startup, configuration, scanning, history, knowledge
  indexing against local models, and the whole UI still work with no network.

`backend/tests/test_offline_contract.py` 与 `backend/tests/test_web_search.py`
pin all of the above. Note what the offline-contract test now asserts: that search
**is** the only network feature and that it is reachable out of the box — the
earlier version asserted "off by default", which locked a headline capability
behind a self-hosted SearXNG and was reversed on 2026-11-30.

## The second opted-in exception: a model downloader

Product decision 2026-11-26: a model downloader is in scope as an **opt-in,
off-by-default** feature. It is built (`backend/core/model_download.py`,
`POST /api/models/download`), and it is unreachable unless the user opens it.

The offline contract above still holds by default: with the feature off — the
shipped state — there is no entry point in the UI and the backend answers 403. When
it is on, all of the following are enforced in code, not just described here:

- **User-supplied source.** No built-in mirror list and no bundled catalogue, for
  the same reason web search has none: "where did these bytes come from" must have
  an answer the user typed. The module contains no remote host literal, and
  `test_the_model_downloader_is_closed_unless_the_user_opens_it` asserts that.
- **Verify, then rename.** Bytes stream to `<dest>.part` while a SHA-256 is
  computed; `os.replace` runs only after the digest and the declared length agree.
  A truncated response, an LFS pointer and a captive-portal HTML page all fail
  this, and unlike a size floor it also catches a corrupted body of exactly the
  right length. The order is pinned by reading the source: the digest line must
  precede the rename line.
- **Declared size is recorded up front.** A resume that transfers nothing and a
  completed download are otherwise indistinguishable — a measured failure mode.
- **Cancellation is its own signal** (a marker file read fail-closed, cleared only
  when the attempt ends), and cancelling is **not** a mirror failure.
- **One attempt, no redirects, no proxy.** `follow_redirects=False` and
  `trust_env=False`: a redirect or an inherited proxy is a different host than the
  one the user typed.
- **Bounded.** A 32 GiB ceiling checked against the declared length *and* against
  the bytes actually read, plus a free-space check before the transfer starts.
- **No silent installs.** A download never modifies `llama_server_path` and never
  starts an instance; both stay separate, explicit actions.

`test_offline_contract.py` and `test_model_download.py` pin all of the above,
including the "no built-in browser" decision and the loopback-only defaults.
