"""Static guards for frontend contracts that a unit test cannot see.

Each assertion maps to a defect that shipped (or nearly shipped) and would
otherwise only be caught by opening the packaged app. Narrow on purpose.

Migrated from the 1.0 suite for the 2.0 React app. Two of the old assertions are
now covered by vitest instead of source-text matching (`tests/i18n.test.ts` pins
dictionary parity; the draft/baseline settings logic is gone entirely because the
2.0 sheet derives `dirty` from the presence of a draft). What remains here is what
only the *boundary* can check.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_SRC = REPO_ROOT / "ui" / "src"


def _skip_without_private_docs() -> None:
    """Public mirrors omit AGENTS.md / docs/INVARIANTS.md by design.

    The internal tree has AGENTS.md (and the github/ mirror checkout); a public
    checkout has neither. Skip only in that public shape so deleting the docs
    from the internal tree still fails instead of silently skipping.
    """
    if not (REPO_ROOT / "AGENTS.md").is_file() and not (REPO_ROOT / "github").is_dir():
        pytest.skip("public checkout: AGENTS.md and docs/INVARIANTS.md are not published")


def _ui_sources() -> list[Path]:
    return sorted(
        [path for path in UI_SRC.rglob("*") if path.suffix in {".ts", ".tsx"} and path.is_file()]
    )


def test_every_custom_response_header_the_frontend_reads_is_cors_exposed():
    """Every `X-LunarShroud-*` header the UI reads must be in the CORS expose list.

    The packaged page origin is `tauri.localhost`, so a fetch to
    `http://127.0.0.1:<port>` is **cross-origin**: the browser only lets JS read
    the CORS-safelisted headers plus whatever `Access-Control-Expose-Headers`
    names. On 2026-10-25 the list contained only `Dropped-Turns`, so knowledge
    citations (`Sources`) and the miss notice (`Knowledge`) read `null` in the
    installed build forever: no citations rendered, nothing persisted, no export
    section — while the backend really had injected the documents (the answer
    carried `[1][2]` markers).

    Neither the source-run channel (same-origin) nor `TestClient` (no CORS
    filtering) can see this. So this scans the **frontend source** for header read
    sites and reconciles them against the real middleware configuration — reading
    `app.user_middleware` rather than the source text, so a formatting change
    cannot fool the test.
    """
    backend_dir = REPO_ROOT / "backend"
    if str(backend_dir) not in sys.path:
        sys.path.insert(0, str(backend_dir))
    import main as backend_main  # noqa: E402
    from fastapi.middleware.cors import CORSMiddleware  # noqa: E402

    exposed: set[str] = set()
    for middleware in backend_main.app.user_middleware:
        if middleware.cls is CORSMiddleware:
            exposed = {
                str(item).lower() for item in middleware.kwargs.get("expose_headers", [])
            }
            break
    assert exposed, "no CORSMiddleware / expose_headers found in app.user_middleware"

    read_pattern = re.compile(
        r"""headers(?:\?\.)?\s*\.?\s*get(?:\?\.)?\(\s*['"`](x-lunarshroud-[a-z-]+)['"`]""",
        re.IGNORECASE,
    )
    offenders: dict[str, set[str]] = {}
    for source_path in _ui_sources():
        source = source_path.read_text(encoding="utf-8", errors="replace")
        for match in read_pattern.finditer(source):
            header = match.group(1).lower()
            if header not in exposed:
                offenders.setdefault(header, set()).add(source_path.name)

    assert not offenders, (
        "the UI reads custom headers that are not CORS-exposed; in the packaged "
        f"(cross-origin) build these get() calls always return null: "
        f"{ {k: sorted(v) for k, v in offenders.items()} }. "
        "Add the header to the expose_headers list in backend/api/middleware.py"
    )


def test_the_three_chat_contract_headers_are_still_read_by_the_ui():
    """RAG citations, skipped-base notes and dropped turns still reach the UI (§2.25/§2.31).

    The browser no longer calls `/chat/completions` directly for chat turns — every
    chat runs on `/api/agent/runs`. So instead of `useChatStream` reading HTTP
    headers, the server captures `_inject_knowledge_context`'s returned headers in
    `_project_context` and persists them into assistant `stats`:
    `sources` (citations), `knowledge_notes` (skipped bases), `dropped_turns`
    (context trimming from `fit_payload_to_context`). `MessageRow` renders all three
    from `message.stats`. The CORS expose list stays unchanged for external callers
    of the proxy route.
    """
    agent_route = (REPO_ROOT / "backend" / "api" / "agent.py").read_text(encoding="utf-8")
    for header in ("X-LunarShroud-Sources", "X-LunarShroud-Knowledge-Notes"):
        assert header in agent_route, f"agent route no longer extracts {header}"
    assert "context_meta=context_meta" in agent_route, (
        "knowledge metadata is not passed to start_run; citations would never persist"
    )

    progress = (REPO_ROOT / "backend" / "core" / "agent_progress.py").read_text(encoding="utf-8")
    for key in ('stats["sources"]', 'stats["knowledge_notes"]', 'stats["dropped_turns"]'):
        assert key in progress, f"agent_progress no longer writes {key} into message stats"

    row = (UI_SRC / "components" / "chat" / "MessageRow.tsx").read_text(encoding="utf-8")
    for field in ("stats?.sources", "stats?.knowledge_notes", "stats?.dropped_turns"):
        assert field in row, f"MessageRow no longer renders {field}"


def test_frontend_never_falls_back_to_a_hardcoded_backend_port_inside_tauri():
    """AGENTS §2.2: in Tauri the shell vouches for the peer, so there is no safe URL
    until it does. A hardcoded port would hand the token to whatever holds it.

    The check is narrow: inside the Tauri branch of session resolution there must
    be no literal port. The browser/source-run branch legitimately falls back to
    the page origin, and a dev-only override reads an env var.
    """
    client = (UI_SRC / "lib" / "api" / "client.ts").read_text(encoding="utf-8")

    tauri_branch = client.split("if (inTauri())", 1)
    assert len(tauri_branch) == 2, "cannot locate the Tauri branch in client.ts"
    branch = tauri_branch[1].split("const location = window.location", 1)[0]

    assert "17520" not in branch, (
        "the Tauri session branch mentions a hardcoded port; it must throw instead "
        "of connecting to an unverified peer"
    )
    assert "get_backend_session" in branch, "the Tauri branch must obtain the session from the shell"


def test_token_travels_in_a_header_never_in_a_url():
    """The session token must not appear in a query string or WebSocket URL.

    URLs end up in logs, history and crash reports; the token is the only thing
    standing between a local process and `PUT /api/system/config`.
    """
    client = (UI_SRC / "lib" / "api" / "client.ts").read_text(encoding="utf-8")
    # Token assignment must only ever be a header value.
    for match in re.finditer(r"headers\['X-LunarShroud-Token'\]\s*=\s*([^;]+);", client):
        assert "session.token" in match.group(1), (
            f"unexpected token source: {match.group(1).strip()}"
        )
    # No template string may interpolate a token into a URL.
    for match in re.finditer(r"`[^`]*\$\{[^}]*token[^}]*\}[^`]*`", client):
        text = match.group(0)
        assert "X-LunarShroud-Token" in text or "protocol" in text or "subprotocol" in text.lower(), (
            f"token interpolated into a URL: {text[:120]}"
        )


def test_the_conversation_list_call_matches_the_response_envelope():
    """An envelope mismatch must fail here, not as "No conversations yet".

    2026-11-23: `chatsApi.list` was typed `apiGet<Conversation[]>` while
    `GET /api/chats` returns `{"conversations": [...]}`. The reply was a valid 200,
    so nothing errored — the sidebar's `sortConversations` received an **object**,
    threw inside a `useMemo`, and every user saw an empty list no matter how many
    conversations they had. Found by a browser test that needed an existing
    conversation to click; nothing in the unit suite could see it.

    The assertion is bidirectional: if the route ever stops wrapping the list, this
    test fails too, rather than silently leaving a now-useless unwrap in place.
    """
    route = (REPO_ROOT / "backend" / "api" / "chats.py").read_text(encoding="utf-8")
    list_route = route.split('@router.get("/api/chats")', 1)[1].split("@router.", 1)[0]
    backend_wraps = '"conversations"' in list_route

    api = (UI_SRC / "lib" / "api" / "index.ts").read_text(encoding="utf-8")
    ui_line = next(
        (item for item in api.splitlines() if "/api/chats${qs({ limit })}" in item),
        None,
    )
    assert ui_line is not None, "cannot find the conversation list call in the UI"
    # The annotation may be on the same line or the following one.
    call_block = api[api.index(ui_line) : api.index(ui_line) + 400]
    ui_expects_envelope = "conversations: Conversation[]" in call_block
    ui_expects_bare = "apiGet<Conversation[]>" in call_block

    assert backend_wraps == ui_expects_envelope, (
        f"backend wraps the list: {backend_wraps}; UI expects an envelope: "
        f"{ui_expects_envelope}. Line: {ui_line.strip()}"
    )
    assert not ui_expects_bare, "the conversation list is not a bare array"


def test_the_storage_report_matches_the_ui_type():
    """`/api/system/storage` returns an **object map**, not an array.

    This is the same defect class as the conversation envelope above, and it shipped
    in 2.0.0: the route builds `databases` as `{label: {path, writable, reason}}`
    while `StorageReport.databases` was declared `Array<{name, path, writable,
    error?}>`. `apiGet<T>` never validates at runtime (`return payload as T`), so
    the mismatch survived to `SettingsSheet.tsx`'s `.map` and crashed the whole
    window with `TypeError: s.data.databases.map is not a function` when the user
    opened Settings → Developer.

    Two things are asserted, because either half alone is not enough: the backend
    must key the map by label and expose `path`/`writable`/`reason`, and the UI type
    must not claim an array with a `name` field the route never sends.
    """
    route = (REPO_ROOT / "backend" / "api" / "system.py").read_text(encoding="utf-8")
    storage_route = route.split('@router.get("/api/system/storage")', 1)[1].split("@router.", 1)[0]

    # The route initialises `databases` as a dict literal and fills it by label.
    assert '"databases": {}' in storage_route, (
        "the storage route no longer starts `databases` as a dict; update the UI type "
        "and this assertion together"
    )
    assert 'report["databases"][label]' in storage_route, (
        "the storage route should key its entries by database label"
    )
    for field in ('"path"', '"writable"', '"reason"'):
        assert field in storage_route, f"the storage entry is missing {field}"

    types = (UI_SRC / "lib" / "api" / "types.ts").read_text(encoding="utf-8")
    # The interface body contains nested braces (`Record<string, {…}>`), so a naive
    # `split("}")` cuts it short. Slice from the declaration to the next top-level
    # `export` instead.
    report_block = types.split("export interface StorageReport", 1)[1]
    report_block = report_block.split("\nexport ", 1)[0]
    # Whitespace-insensitive: the declaration wraps across lines, so
    # `Record<` and `string,` end up separated by a newline plus indentation.
    compact = re.sub(r"\s+", " ", report_block)
    assert "Array<" not in compact, (
        "StorageReport.databases is typed as an array but the route returns an object "
        "map; `.map` on it crashes the Developer tab"
    )
    assert re.search(r"databases: Record<\s*string,", compact), (
        "StorageReport.databases must be a Record keyed by database label"
    )


def test_the_system_paths_type_names_the_fields_the_route_returns():
    """`SystemPaths` invented three field names the route never sends.

    The route returns `logs_dir` / `python_version` / `listening_port`; the UI type
    declared `log_dir` / `python` / `launcher_port`. Because every read goes through
    `String(value ?? '')`, nothing failed loudly — `PendingPage` rendered
    `(listening )` and the Developer tab showed blank rows.

    The check is a set comparison in both directions, so a field added to the route
    without updating the type fails just as loudly as the reverse.
    """
    route = (REPO_ROOT / "backend" / "api" / "system.py").read_text(encoding="utf-8")
    paths_route = route.split('@router.get("/api/system/paths")', 1)[1].split("@router.", 1)[0]
    returned = set(re.findall(r'^\s{8}"(\w+)":', paths_route, re.M))
    assert returned, "cannot extract the field names from api_system_paths"

    types = (UI_SRC / "lib" / "api" / "types.ts").read_text(encoding="utf-8")
    block = types.split("export interface SystemPaths", 1)[1].split("\n}", 1)[0]
    declared = set(re.findall(r"^\s{2}(\w+)\??:", block, re.M))
    assert declared, "cannot extract the field names from SystemPaths"

    missing = sorted(returned - declared)
    invented = sorted(declared - returned)
    assert not missing, f"SystemPaths is missing route fields: {missing}"
    assert not invented, f"SystemPaths declares fields the route never sends: {invented}"


# ---------------------------------------------------------------------------
# Config contract
#
# `PUT /api/system/config` rejects unknown keys outright
# (`config.update_config`: "unsupported config key(s)"). So a frontend field
# whose name is not a `DEFAULT_CONFIG` key does not degrade gracefully — the
# whole settings form becomes unsaveable. That is precisely what 2.0.0 shipped:
# the model directory was sent as `model_directory` while the backend key is
# `default_model_dir`, so Save always failed with 不支持的配置项 (2026-11-24,
# reported by the user), and because every reader used the same invented name
# the field also always rendered empty.
# ---------------------------------------------------------------------------


def _default_config_keys() -> set[str]:
    backend_dir = REPO_ROOT / "backend"
    if str(backend_dir) not in sys.path:
        sys.path.insert(0, str(backend_dir))
    import config as backend_config  # noqa: E402

    return set(backend_config.DEFAULT_CONFIG)


def _app_config_fields() -> set[str]:
    types = (UI_SRC / "lib" / "api" / "types.ts").read_text(encoding="utf-8")
    block = types.split("export interface AppConfig", 1)[1].split("\n}", 1)[0]
    return set(re.findall(r"^\s{2}(\w+)\??:", block, re.M))


# Backend keys that are intentionally ahead of the settings surface: a feature
# wave lands the backend contract first and the settings field arrives in a
# later wave. Same discipline as INTENTIONALLY_UNWIRED — every entry rots in
# both directions, so the list stays a record instead of becoming a dumping
# ground.
STAGED_CONFIG_KEYS: dict[str, str] = {
    # `backend:mcp_enabled` was staged by wave 1 (registry/client only) and
    # resolved by the declaration/execution wave: `AppConfig` now types the key
    # and the settings sheet writes it, so it moved out of this list.
    # `enabled_tools` / `enabled_mcp_servers` are conversation *params*
    # (`chat_store.PARAM_KEYS`), not config keys — they never belonged here.
    "backend:_default_migrations": (
        "bookkeeping, not a setting: the list of one-time default corrections already "
        "applied to this config file (see config._apply_one_time_default_updates). The "
        "UI must never render or write it — it exists so an old file with a wrong past "
        "default gets fixed exactly once, and a user's later choice is not overwritten"
    ),
}


def test_the_app_config_type_matches_the_backend_config_keys():
    """Bidirectional: a key on either side without the other is a red test.

    One direction is the 400 the user hit ("frontend invents a key"). The other
    is subtler: a backend key with no typed field means the settings sheet cannot
    render it, so the setting exists and is unreachable. `AppConfig` therefore
    carries **no index signature** — `[key: string]: unknown` would let a typo
    typecheck, which is how this class of defect survives `tsc --noEmit`.

    The one sanctioned exception is `STAGED_CONFIG_KEYS` above, and the freeze
    list itself is audited: an entry whose key left `DEFAULT_CONFIG` must go, and
    an entry whose key AppConfig now types must go too — a staged key that
    reached the UI is no longer staged.
    """
    backend_keys = _default_config_keys()
    ui_fields = _app_config_fields()
    assert backend_keys, "DEFAULT_CONFIG is empty"

    staged = {key.split(":", 1)[1] for key in STAGED_CONFIG_KEYS}
    unknown = sorted(staged - backend_keys)
    assert not unknown, (
        f"STAGED_CONFIG_KEYS names keys that are not in DEFAULT_CONFIG anymore: {unknown}"
    )
    resolved = sorted(staged & ui_fields)
    assert not resolved, (
        "STAGED_CONFIG_KEYS entries the AppConfig now types — remove them from "
        f"the freeze list: {resolved}"
    )

    missing = sorted((backend_keys - ui_fields) - staged)
    invented = sorted(ui_fields - backend_keys)

    assert not invented, (
        "AppConfig declares fields that are not config keys; PUT /api/system/config "
        f"will reject them with 400 unsupported config key(s): {invented}"
    )
    assert not missing, (
        f"AppConfig is missing backend config keys, so the UI cannot edit them: {missing}. "
        "If a key is deliberately ahead of the UI, move it into STAGED_CONFIG_KEYS "
        "with a reason."
    )


def test_every_key_the_settings_sheet_writes_exists_in_the_backend():
    """The sheet's own field names, scanned from its source.

    The type test above only sees `types.ts`. This one sees what the settings
    components actually put into the PUT body, so a page that bypasses the type —
    or a later tab copied from a stale example — is still caught.

    Both write shapes are scanned: the tabs use `patch({ key: value })` (the shared
    helper from `useConfigForm`), and a direct `setDraft({ ...draft, key })` is
    still legal. Requiring at least one hit is deliberate: a gate that matches
    nothing must fail rather than pass vacuously, which it did when the tabs were
    refactored and this scan was fresh.
    """
    settings_dir = UI_SRC / "features" / "settings"
    sources = [
        path
        for path in settings_dir.rglob("*.tsx")
        if path.is_file() and "tabs" in path.parts or path.name == "SettingsSheet.tsx"
    ]
    assert sources, "no settings sources found"

    written: dict[str, str] = {}
    for path in sources:
        text = path.read_text(encoding="utf-8")
        # `patch({ key: value })` — the shared helper every tab uses. The class
        # excludes braces but **not** newlines, so a flat object spanning lines is
        # already covered. Do not add a `.*?` / re.S variant: an unbalanced
        # `patch({` earlier in the file then matches across unrelated calls and
        # reports their option fields (`timeoutMs`, `noRetry`, `probes`) as config
        # keys — exactly the false positive this gate used to emit.
        for key in re.findall(r"\bpatch\(\{([^{}]*)\}", text):
            for name in re.findall(r"(\w+)\s*:", key):
                written.setdefault(name, path.name)
        # Direct draft writes: setDraft({ ...draft, key: value }).
        for key in re.findall(r"setDraft\(\{[^}]*?\b(\w+):", text, re.S):
            written.setdefault(key, path.name)
        for key in re.findall(r"\.\.\.draft,\s*\n\s*(\w+):", text):
            written.setdefault(key, path.name)
        # `onChange={(changes) => patch(changes)}` style: the key lives in the
        # caller's object literal, which the first pattern already covers.

    assert written, (
        "could not find any settings-field writes; if the write shape changed, "
        "update this gate rather than deleting it"
    )
    backend_keys = _default_config_keys()
    offenders = sorted(key for key in written if key not in backend_keys)
    assert not offenders, (
        "the settings sheet writes keys the backend rejects with 400 "
        f"unsupported config key(s): "
        f"{[(key, written[key]) for key in offenders]}"
    )


def test_every_config_key_the_ui_writes_also_has_a_non_settings_reader():
    """A setting the UI writes must be read by something other than the settings sheet.

    This is the gate for the defect class that survived every existing test:
    `chat_stats_mode` was rendered in Settings, validated by the backend, written
    to `config.json` — and read by **nobody**. `chat_tool_display` was worse: the
    receiving component accepted the prop and the caller never passed it, so the
    switch moved and the behaviour did not. Neither throws, neither logs, and the
    config contract test above passes for both, because from its point of view the
    key is perfectly well declared.

    The rule: for each config key the settings surface writes, some file **outside
    `features/settings/`** must reference it. That is a weak but honest proxy —
    it cannot prove the reader does something useful, and it does not try. What it
    can prove is that a key is not purely decorative.

    A key that legitimately has no runtime reader (a value the backend consumes on
    its own, never the UI) belongs in `RUNTIME_ONLY_CONFIG` with that reason, so
    the list stays a record rather than a dumping ground.
    """
    settings_dir = UI_SRC / "features" / "settings"
    written: set[str] = set()
    for path in settings_dir.rglob("*.tsx"):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        # Same flat-object scan as the write-key gate: `[^{}]*` spans lines, and
        # excluding braces keeps an unrelated call's option fields from counting
        # as config keys.
        for match in re.findall(r"\bpatch\(\{([^{}]*)\}", text):
            written.update(re.findall(r"(\w+)\s*:", match))
        for key in re.findall(r"\.\.\.draft,\s*\n\s*(\w+):", text):
            written.add(key)

    assert written, (
        "no settings writes were found; if the write shape changed, update this "
        "gate rather than deleting it"
    )

    # Every other UI source, excluding the settings surface itself and the
    # generated config type (which of course mentions every key).
    #
    # Comments are stripped before matching. Without that, a key mentioned only in
    # a doc comment counts as "read" — and the first version of this gate passed
    # on exactly that: `chat_stats_mode` had been unwired from `ChatPage` but four
    # comments elsewhere still spelled it out. A gate that a comment can satisfy
    # measures prose, not behaviour.
    readers = [
        path
        for path in UI_SRC.rglob("*")
        if path.is_file()
        and path.suffix in {".ts", ".tsx"}
        and "features/settings" not in path.as_posix()
        and not path.name == "types.ts"
    ]
    sources = [_strip_comments(path.read_text(encoding="utf-8", errors="ignore")) for path in readers]

    decorative = []
    declared = {key.split(":", 1)[1] for key in RUNTIME_ONLY_CONFIG}
    for key in sorted(written):
        if key in declared:
            continue
        pattern = re.compile(rf"\b{key}\b")
        if not any(pattern.search(source) for source in sources):
            decorative.append(key)

    assert not decorative, (
        "these config keys are written by the settings UI and read by nothing "
        f"outside it, i.e. the switch does not change behaviour: {decorative}. "
        "Wire the reader, or add a RUNTIME_ONLY_CONFIG entry stating why the "
        "backend is the only consumer."
    )


def test_every_enforced_config_key_is_actually_read_by_the_backend():
    """A key the UI presents as a *limit* must be enforced by backend code.

    The mirror image of the gate below. That one catches "the UI writes it and the
    UI never reads it"; this one catches "the UI says it caps something and the
    backend never reads it either, because it uses a module constant instead".

    Two real instances, both found on 2026-11-27 by scanning for config keys with
    no reader outside `config.py`:

    * ``web_search_timeout_seconds`` — rendered in Settings → System, validated,
      persisted, and ignored: the route passed ``limit`` but not a timeout, so the
      module's 10-second constant always won.
    * ``model_download_max_bytes`` — rendered in Settings → General in MiB, and
      ignored: the downloader compared against ``MAX_DOWNLOAD_BYTES``, so a 1 MiB
      setting still allowed 32 GiB.

    Both looked like working settings. The list below is **not** "keys with no
    backend reader" — most of those are UI preferences (themes, widths, chat
    display), which the backend correctly does not care about. It is specifically
    the keys whose own documentation in `DEFAULT_CONFIG` promises enforcement.
    """
    import re
    from pathlib import Path

    backend_dir = Path(__file__).resolve().parents[1]
    sources = [
        _strip_python_comments(path.read_text(encoding="utf-8", errors="ignore"))
        for path in backend_dir.rglob("*.py")
        if path.name != "config.py" and "tests" not in path.parts
    ]
    blob = "\n".join(sources)

    # Keys that state a runtime constraint in their own comment/config entry, so a
    # reader of `DEFAULT_CONFIG` would reasonably expect them to bind.
    must_be_enforced = {
        "startup_timeout": "the spawn timeout",
        "health_check_interval_ms": "the health-probe cadence",
        "log_buffer_lines": "the log ring-buffer size",
        "monitor_interval_seconds": "the metric sampling cadence",
        "monitor_history_seconds": "the metric retention window",
        "history_max_records": "launch-history trimming",
        "web_search_max_results": "the per-search result ceiling",
        "web_search_timeout_seconds": "the per-search timeout",
        "model_download_max_bytes": "the per-download byte ceiling",
        "agent_tool_permission": "the tool consent level",
    }

    dead = []
    for key, what in must_be_enforced.items():
        if not re.search(rf"\b{key}\b", blob):
            dead.append(f"{key} ({what})")

    assert not dead, (
        "these config keys are documented as runtime limits but no backend module "
        "reads them — the setting is a lie the user cannot detect: "
        + ", ".join(dead)
    )


def test_nav_order_has_a_single_consumer_path():
    """The sidebar and the command palette must agree about order.

    `config.nav_order` is user data (validated by `config.validate_config`), and two
    surfaces display navigation: `Sidebar.tsx` (grouped) and `CommandPalette.tsx`
    (flat, Ctrl+K). If either mapped over `NAV_GROUPS` / `ALL_NAV_ITEMS` directly,
    the user would reorder the sidebar, see it move, and then find Ctrl+K listing a
    completely different order. Nothing throws, nothing logs — the defect is only
    visible if you use both surfaces in the same session after reordering.

    The gate is written as three separate assertions on purpose:

    1. both consumers import the ordered hook,
    2. neither one imports the raw constants **at all** (stronger than "does not
       iterate them": an unused-but-present import is how a revert starts),
    3. the hook itself is the only place that reads `NAV_GROUPS` for rendering.

    Reverting one side to `NAV_GROUPS.map(...)` therefore fails assertion 2 on that
    file, and reverting the other fails it there — neither can pass alone.
    """
    sidebar = (UI_SRC / "app" / "Sidebar.tsx").read_text(encoding="utf-8")
    palette = (UI_SRC / "app" / "CommandPalette.tsx").read_text(encoding="utf-8")
    hook = (UI_SRC / "app" / "useOrderedNav.ts").read_text(encoding="utf-8")
    navigation = (UI_SRC / "app" / "navigation.ts").read_text(encoding="utf-8")

    for name, source in (("Sidebar.tsx", sidebar), ("CommandPalette.tsx", palette)):
        assert "useOrderedNav" in source, (
            f"{name} does not go through `useOrderedNav`; the sidebar and Ctrl+K "
            "would show different orders after a reorder"
        )
        for raw in ("NAV_GROUPS", "ALL_NAV_ITEMS"):
            assert raw not in source, (
                f"{name} references `{raw}` directly. Both navigation consumers must "
                "render from `useOrderedNavGroups()` / `useOrderedNavItems()` so "
                "neither can drift from the other."
            )

    # The hook is the single derivation; it must actually apply the order rather
    # than forwarding the constants untouched (which would satisfy the imports
    # above while ignoring the user's setting).
    assert "applyNavOrder(" in hook, "useOrderedNav does not call applyNavOrder"
    assert "useUiStore" in hook, "useOrderedNav does not read navOrder from the store"
    assert "navOrder" in hook, "useOrderedNav never reads navOrder"
    # `applyNavOrder` must stay a pure function — it returns new objects, so a render
    # cannot mutate the module constant the other consumer is reading.
    apply_block = navigation.split("export function applyNavOrder", 1)
    assert len(apply_block) == 2, "applyNavOrder is gone from navigation.ts"
    body = apply_block[1].split("\n}", 1)[0]
    assert "groups.map(" in body or "groups.map (" in body, (
        "applyNavOrder must return new group objects (`groups.map`), not mutate input"
    )


def test_the_preset_feature_is_gone_from_every_layer():
    """Presets were retired (2026-11-29); nothing may half-remain.

    The feature was replaced by "remember settings for <model>", which persists in
    the backend's per-model defaults (`/api/models/defaults`). A leftover route, a
    leftover page, or a client method pointing at a deleted module is exactly the
    §2.34 "docs/config say A, code does B" shape: the UI would offer a destination
    that 404s, or a client call that throws on import.

    Bidirectional where it can be: the *deleted* things must stay absent, and the
    replacement must actually exist and be wired.
    """
    # Backend: no route module, no store, no mount.
    assert not (REPO_ROOT / "backend" / "api" / "presets.py").exists()
    assert not (REPO_ROOT / "backend" / "core" / "preset_store.py").exists()
    main_source = (REPO_ROOT / "backend" / "main.py").read_text(encoding="utf-8")
    assert "presets_api" not in main_source
    assert "include_router(presets" not in main_source

    # Frontend: no page, no API client, no nav entry, no route.
    assert not (UI_SRC / "features" / "presets").exists()
    for name in ("app/PageHost.tsx", "app/navigation.ts", "lib/api/index.ts"):
        source = (UI_SRC / name).read_text(encoding="utf-8")
        for token in ("presetsApi", "PresetsPage", "api/presets"):
            assert token not in source, f"{name} still references {token}"

    # The replacement is real: one route the editor writes through, and the page
    # calls it in both directions (restore + remember).
    models_route = (REPO_ROOT / "backend" / "api" / "models.py").read_text(encoding="utf-8")
    assert '@router.put("/api/models/defaults")' in models_route
    assert '@router.delete("/api/models/defaults")' in models_route
    editor = (UI_SRC / "features" / "params" / "ParamsPage.tsx").read_text(encoding="utf-8")
    assert "modelsApi.saveDefaults" in editor
    assert "modelsApi.defaults" in editor
    assert "modelsApi.clearDefaults" in editor


def test_the_agent_workbench_run_options_module_is_gone():
    """The workbench page was removed; its run-options module died with it.

    `ui/src/lib/agent/runOptions.ts` only existed to shape `POST /api/agent/runs`
    for the deleted workbench form (`buildStartPayload` / `summarizeStartPayload`
    / the server-selection filters). After the page went away it had zero
    importers and zero tests — a second, unverified copy of the request-shaping
    rule. The external run API itself stays: `lib/agent/client.ts` is the
    reference client and the backend routes are the documented surface.

    Both directions are asserted so this cannot be satisfied by deleting the
    capability: the module must be absent, and the external API must still exist.
    """
    assert not (UI_SRC / "lib" / "agent" / "runOptions.ts").exists(), (
        "runOptions.ts is back although the workbench page that used it is gone"
    )
    code_only = "".join(
        _strip_comments(path.read_text(encoding="utf-8", errors="ignore"))
        for path in _ui_sources()
    )
    for token in (
        "runOptions",
        "buildStartPayload",
        "summarizeStartPayload",
        "bindableServerIds",
        "toggledServerSelection",
    ):
        assert token not in code_only, (
            f"{token!r} survived the workbench removal; the module it belonged to is gone"
        )

    # The external protocol is not the casualty: the reference client and the
    # backend routes must both remain.
    client = (UI_SRC / "lib" / "agent" / "client.ts").read_text(encoding="utf-8")
    assert "agentApi" in client and "/api/agent/runs" in client, (
        "the external Agent run API client was deleted along with the dead form module"
    )
    routes = (REPO_ROOT / "backend" / "api" / "agent.py").read_text(encoding="utf-8")
    assert '@router.post("/api/agent/runs")' in routes, (
        "the external Agent run API route disappeared"
    )


def test_wallpaper_scaling_and_fade_are_single_sourced():
    """The real wallpaper and its settings preview must agree by construction.

    The preview used to re-derive the `wallpaper_fit` → `background-size` mapping
    and re-type the fade gradient. That is the repository's recurring "same
    concept twice, only one path correct" defect: `center` is not a
    `background-size` keyword, so the second copy was already drifting. Both call
    the helper in `lib/utils.ts` now; this gate keeps a third copy from appearing.
    """
    utils = (UI_SRC / "lib" / "utils.ts").read_text(encoding="utf-8")
    assert "export function wallpaperBackgroundSize" in utils
    assert "export const WALLPAPER_FADE_MASK" in utils

    for name in ("app/App.tsx", "features/settings/WallpaperField.tsx"):
        source = (UI_SRC / name).read_text(encoding="utf-8")
        assert "wallpaperBackgroundSize(" in source, f"{name} re-derives the fit mapping"
        assert "WALLPAPER_FADE_MASK" in source, f"{name} re-types the fade gradient"
        assert (
            "linear-gradient(to bottom, transparent 0%, black 16%, black 84%, transparent 100%)"
            not in source
        ), f"{name} carries a second copy of the fade gradient"


def test_the_queue_drain_passes_its_text_instead_of_relying_on_unrendered_state():
    """A queued message must not be sent with the *previous* draft.

    `send` is a `useCallback` closing over `draft`. The drain did
    `setDraft(next.text); await send(...)` — and `send` read `draft` from the render
    that created it, which the last turn had already cleared to `''`. The queued
    text was dropped, an empty `role: "user"` row was persisted, and no error was
    shown. Found by an independent audit, 2026-11-29.

    The fix is a parameter, so the assertion is on the call site: the drain must
    pass the text it holds. Asserting "send has a second argument" alone would pass
    on a call site that forgot to use it.
    """
    page = (UI_SRC / "features" / "chat" / "ChatPage.tsx").read_text(encoding="utf-8")
    assert "explicitText" in page, "send() has no explicit-text parameter"
    assert "await send(next.attachments, next.text)" in page, (
        "the queue drain still relies on setDraft having rendered; the queued text "
        "would be lost"
    )
    # And the stale setDraft call must be gone: leaving it would ALSO set a draft
    # that the send then cleared, leaving the composer empty for no reason.
    assert "if (next.text) setDraft(next.text);" not in page


def test_the_chat_tool_execute_route_returns_the_envelope_the_client_reads():
    """`{ok, result}` / `{ok: false, error}` — asserted on both sides.

    The route used to return each handler's raw payload (`{tool, path, content}` for
    a read, `{results: […]}` for a search, `{tool, server, result}` for MCP), while
    the chat client read `ok` / `result` / `error`. Every field was `undefined`, so
    the transcript marked **successful** calls as `error` with empty content, the
    model received an empty tool result, and a write that had actually run looked
    like it failed — which invites the user to approve the same destructive call
    twice. Found by an independent audit, 2026-11-29.

    Bidirectional, because either side alone is satisfied by the broken state:
    - the route must normalise every success path through one wrapper;
    - the client's `executeTool` type declares that wrapper's fields.
    """
    route = (REPO_ROOT / "backend" / "api" / "chat.py").read_text(encoding="utf-8")
    assert "_tool_execution_envelope" in route, (
        "the chat tool execute route no longer normalises its reply"
    )
    # Every `return` inside the execute handler must go through the wrapper (or be
    # the error path, which raises). Count the bare handler returns that don't.
    execute_block = route.split('@router.post("/api/chat/tools/execute")', 1)[1]
    execute_block = execute_block.split("@router.post(", 1)[0]
    bare_returns = [
        line.strip()
        for line in execute_block.splitlines()
        if line.strip().startswith("return ") and "_tool_execution_envelope" not in line
    ]
    assert not bare_returns, (
        "a success path returns a raw handler payload; the client reads `ok`/`result` "
        f"and would see undefined: {bare_returns}"
    )

    client = (UI_SRC / "lib" / "api" / "index.ts").read_text(encoding="utf-8")
    assert "apiPost<{ ok: boolean; result?: unknown; error?: string }>('/api/chat/tools/execute'" in client, (
        "the client type for the execute route no longer declares the envelope"
    )


def test_no_copy_points_at_a_page_that_no_longer_exists():
    """Dead destinations in user-facing copy are defects, not stale prose.

    `compare`, `dashboard` and `agent` were removed as *pages* on 2026-11-28; the
    chat empty state kept saying "start an instance on the Dashboard first" and its
    button still offered "Go to dashboard". A user reading that looks for a
    destination that is not in the sidebar, and there is no error to explain it —
    the same "docs/config say A, code does B" shape AGENTS §2.34 describes, only in
    the interface itself.

    This scans the **translated copy** (both languages) for the removed
    destinations. The API surface may still be called `/api/agent/*`; what must not
    appear is a promise that the user can navigate somewhere that is gone.
    """
    dictionaries = [
        UI_SRC / "lib" / "i18n" / "zh-CN.ts",
        UI_SRC / "lib" / "i18n" / "en-US.ts",
        UI_SRC / "lib" / "i18n" / "extra.ts",
    ]
    offenders: list[str] = []
    for path in dictionaries:
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            # Only comment-free value lines; a comment may legitimately explain the
            # history ("the dashboard was removed...").
            if stripped.startswith("//") or stripped.startswith("*"):
                continue
            if "仪表盘" in stripped or "Dashboard" in stripped:
                offenders.append(f"{path.name}: {stripped[:90]}")

    assert not offenders, (
        "user-facing copy still points at the Dashboard page, which no longer "
        f"exists: {offenders}"
    )


def test_wallpaper_scope_is_enforced_where_the_picture_is_painted():
    """`wallpaper_scope` must be read by the layer that paints the wallpaper.

    The picture is painted by `.page-wallpaper` inside the content pane, with the
    custom properties written by `App.tsx`. (It used to be a window-wide
    `body::before`; the pane's rounded corner had nothing to clip there, which is the
    "rounded mask over a wallpaper" look the user rejected.) The scope used to be read
    only inside `ChatPage`, where it could do nothing but fade the transcript's own
    scrim — so "every page / new chat only / conversations only" produced three
    identical screens, which is exactly what the user reported.

    Two halves are asserted, because either alone is decorative:
    - the painter consults the scope (and the on-screen chat state);
    - the chat page publishes that state, since the route cannot distinguish the
      new-chat home from an open conversation.
    """
    app = (UI_SRC / "app" / "App.tsx").read_text(encoding="utf-8")
    assert "wallpaper_scope" in app, "the wallpaper painter ignores wallpaper_scope"
    assert "chatInConversation" in app, (
        "the wallpaper painter cannot tell the new-chat home from a conversation"
    )
    assert "bodyStyle.setProperty('--wallpaper-image'" in app

    chat = (UI_SRC / "features" / "chat" / "ChatPage.tsx").read_text(encoding="utf-8")
    assert "setChatInConversation" in chat, (
        "the chat page never publishes whether a conversation is open"
    )

    store = (UI_SRC / "lib" / "stores" / "ui.ts").read_text(encoding="utf-8")
    assert "chatInConversation" in store


def test_the_parameter_editor_rows_are_one_control_high_and_help_is_a_tooltip():
    """The parameter editor's density is a product requirement, not a style choice.

    The user's report that drove the rewrite: 92 rows, each with a summary line and
    an "展开说明 / Show description" link, took many full scrolls to cross — "even
    scrolling hard, it takes ages to reach the bottom". The reference app fits the
    same field set in a couple of swipes because every row is one control high and
    the prose lives behind a `?`.

    A browser spec measures the real height; this gate catches the two shapes that
    would silently undo it while every test still passes:

    1. a disclosure link re-appearing under each row (`params.showDetail` render),
    2. the summary paragraph being printed inline again instead of inside the hint.

    It also pins the **scope filter**: sampling/service/conversation parameters must
    not be rendered by this page, because that is the other half of "too long".
    """
    page = (UI_SRC / "features" / "params" / "ParamsPage.tsx").read_text(encoding="utf-8")

    # The disclosure is gone; the `?` trigger is the only help affordance.
    assert "params.showDetail" not in page, (
        "the parameter editor renders the old '展开说明' disclosure again; help must "
        "live behind the `?` trigger (Hint)"
    )
    assert "params.hideDetail" not in page
    assert "Hint" in page, "the `?` help trigger is gone"

    # Rows are compact: the row layout is the compact Field orientation, and no
    # per-row card padding survives.
    assert 'orientation="compact"' in page, "parameter rows are not the compact layout"
    assert "px-2.5 py-2" not in page, (
        "a per-row card padding came back; that alone adds ~20px to every row"
    )

    # Scope filtering goes through the shared helper, not a hand-written group list.
    assert "paramsInScope(" in page, "the editor no longer filters by scope"
    for forbidden in ("'sampling'", '"sampling"', "'server'", '"server"'):
        assert forbidden not in page, (
            f"the editor hard-codes the {forbidden} group; filter on `scope` instead"
        )

    # Dependency filtering is applied (not shipped-but-unused).
    assert "isParamActive(" in page


def test_launch_lands_in_chat_and_the_model_source_is_the_backend():
    """Two paths a launch has to take, both invisible to an API test.

    1. **Leaving the editor.** A successful launch must close the dialog and land in
       the conversation, bound to the new instance — the old behaviour left the modal
       open with a corner toast, so the user closed a dialog and switched pages by
       hand to use the model that had just started.
    2. **Where the remembered settings live.** They are the backend's per-model
       defaults, not a browser draft: a localStorage copy dies with the profile and
       cannot survive a data-directory move, which is the whole point of "remember".
    """
    editor = (UI_SRC / "features" / "params" / "ParamsPage.tsx").read_text(encoding="utf-8")
    assert "requestChatInstance(" in editor, (
        "the launch path no longer hands the new instance to the chat page"
    )
    assert "navigate('chat')" in editor, "the launch path no longer leaves the editor"
    # The toast must carry the real values; called with no arguments it prints the
    # literal `{name}` / `{port}` placeholders.
    assert "dash.launched" in editor
    assert "port: String(instance.port" in editor, (
        "the launch toast is not given the instance's port"
    )
    assert "saveParamMemory" not in editor, "the localStorage draft is back"
    assert "modelsApi.saveDefaults" in editor and "modelsApi.defaults" in editor

    # The chat page consumes the handoff before falling back to "first running".
    chat = (UI_SRC / "features" / "chat" / "ChatPage.tsx").read_text(encoding="utf-8")
    assert "takeChatInstance()" in chat
    assert "launchTarget" in chat


def test_layout_limits_are_single_sourced():
    """No component may hardcode a sidebar/panel width bound or a UI-scale bound.

    `GET /api/system/layout-limits` exists because the same constraint was once
    written in four places that disagreed: the backend validator said 200–420,
    the drag handle said 224–440, the Appearance tab's `<input max>` said 420,
    and `tokens.css` held a third pair nothing read. Dragging the sidebar to 430
    produced a `PUT /api/system/config` that the backend answered with `400`; the
    save mutation had no `onError`, so the error was swallowed and the layout was
    silently lost on restart.

    The gate is deliberately about *literals used as bounds*, not about the
    numbers appearing anywhere: `224` in an unrelated calculation is harmless,
    while `max={420}` is the defect. Both shapes the app has used are matched —
    JSX props (`min={…}`, `max={…}`, `aria-valuemin={…}`, `aria-valuemax={…}`)
    and `Math.min`/`Math.max` clamp arguments.

    A component that needs a bound must read it from `systemApi.layoutLimits()`.
    When that migration lands this test goes green without being touched.
    """
    import config as backend_config

    # The current bounds **and the stale ones the UI still carries**. The stale
    # values are the point: `max={420}` in the Appearance tab is the literal that
    # produced the rejected save, and it is not any of the four current bounds, so
    # a set built only from `config.py` would let it through.
    bounds = {
        backend_config.CHAT_SIDEBAR_WIDTH_RANGE[0],
        backend_config.CHAT_SIDEBAR_WIDTH_RANGE[1],
        backend_config.CHAT_PANEL_WIDTH_RANGE[0],
        backend_config.CHAT_PANEL_WIDTH_RANGE[1],
        # Pre-2.0 / drifted values still found in the tree or in old copies:
        # 200/260 were the backend ranges, 420 the Appearance-tab max.
        200,
        260,
        420,
    }
    bounds |= {float(low) for low in backend_config.UI_SCALE_RANGE}
    assert len(bounds) >= 7, (
        "the bound set shrank unexpectedly; this gate would stop catching the "
        "literals it exists for"
    )

    # `min={0}` / `max={0}` are the config's "unset" sentinel, not a layout bound,
    # so zero is skipped. Everything else must come from the endpoint.
    number = r"(-?\d+(?:\.\d+)?)"
    bound_patterns = [
        # The lookbehind stops the bare `min` alternative from re-matching the
        # tail of `aria-valuemin` (and reporting the same literal twice).
        re.compile(
            r"(?<![\w-])(?:aria-valuemin|aria-valuemax|min|max)\s*=\s*\{" + number + r"\}"
        ),
        re.compile(r"\bMath\.(?:min|max)\(\s*" + number + r"\s*,"),
        # A `?? 224` / `|| 440` fallback for the fetched limit is still a fifth
        # copy of the bound, and a worse one: it only differs from the server the
        # day the server changes, which is exactly when nobody looks. The right
        # shape is a sentinel (no clamp before the query resolves) or an explicit
        # failure, not a number.
        re.compile(r"(?:\?\?|\|\|)\s*" + number + r"\b"),
    ]

    targets = [
        UI_SRC / "app" / "AppShell.tsx",
        UI_SRC / "features" / "settings" / "tabs" / "AppearanceTab.tsx",
    ]
    offenders: list[str] = []
    for path in targets:
        assert path.is_file(), f"{path} is missing; update this gate's target list"
        source = path.read_text(encoding="utf-8")
        # Drop comments before matching: prose is allowed to name a bound ("an
        # out-of-range 520 snaps back") and flagging it would push future authors
        # to delete the explanation instead of the literal.
        code = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
        code = re.sub(r"^\s*//.*$", "", code, flags=re.M)
        for pattern in bound_patterns:
            for match in pattern.finditer(code):
                literal = float(match.group(1))
                if literal == 0 or literal not in bounds:
                    continue
                line = code[: match.start()].count("\n") + 1
                offenders.append(f"{path.name}:{line} {match.group(0).strip()}")

    assert not offenders, (
        "layout bounds are hardcoded instead of read from "
        "GET /api/system/layout-limits; these literals disagree with "
        f"validate_config and make out-of-range saves fail with 400: {offenders}"
    )

    # The bounds were also declared as CSS tokens that **nothing read**:
    # `--sidebar-w-min/max` and `--inspector-w-min/max`. They happened to agree with
    # the backend on the day they were deleted, which is exactly why they had to go —
    # a fourth copy with no consumer looks authoritative while drifting the next time
    # the range moves. `--inspector-w` and `--sidebar-rail-w` stay (both are read).
    tokens = (UI_SRC / "styles" / "tokens.css").read_text(encoding="utf-8")
    resurrected = [
        name
        for name in (
            "--sidebar-w",
            "--sidebar-w-min",
            "--sidebar-w-max",
            "--inspector-w-min",
            "--inspector-w-max",
        )
        if re.search(r"(?m)^\s*" + re.escape(name) + r"\s*:", tokens)
    ]
    assert not resurrected, (
        "these width tokens are read by nothing and duplicate the backend range; the "
        f"authority is GET /api/system/layout-limits: {resurrected}"
    )


def test_the_system_overview_type_matches_the_route_it_reads():
    """`/api/system/overview` sends **GB** memory, and GPU `utilization`/`temperature`.

    The UI type said `memory_used_mb` / `memory_total_mb` / `gpu_available` and
    `utilization_percent` / `temperature_c`. Nothing threw — the status bar's RAM
    chip and the monitor's two GPU columns simply rendered `—` on every machine,
    forever. This is the quiet form of the same §2.41 defect as the conversation
    envelope, so it gets the same kind of boundary check.
    """
    main_source = (REPO_ROOT / "backend" / "main.py").read_text(encoding="utf-8")
    overview = main_source.split("def _collect_system_overview", 1)[1].split("\ndef ", 1)[0]
    returned = set(re.findall(r'^\s{8}"(\w+)":', overview, re.M))
    assert returned, "cannot extract the field names from _collect_system_overview"

    types = (UI_SRC / "lib" / "api" / "types.ts").read_text(encoding="utf-8")
    block = types.split("export interface SystemOverview", 1)[1].split("\n}", 1)[0]
    declared = set(re.findall(r"^\s{2}(\w+)\??:", block, re.M))

    missing = sorted(returned - declared)
    assert not missing, (
        f"SystemOverview is missing fields the route sends: {missing}. "
        "Reading them yields undefined, which renders as an em dash with no error."
    )

    # GPU rows: the same bidirectional check for the nested shape.
    gpu_source = (REPO_ROOT / "backend" / "core" / "gpu_monitor.py").read_text(encoding="utf-8")
    gpu_block = types.split("export interface GpuInfo", 1)[1].split("\n}", 1)[0]
    gpu_declared = set(re.findall(r"^\s{2}(\w+)\??:", gpu_block, re.M))
    for field in ("memory_used_mb", "memory_total_mb", "utilization", "temperature"):
        assert f'"{field}":' in gpu_source, (
            f"gpu_monitor no longer emits {field}; update GpuInfo and this test together"
        )
        assert field in gpu_declared, (
            f"GpuInfo is missing {field}, which gpu_monitor emits; the UI reads it as undefined"
        )
    for stale in ("utilization_percent", "temperature_c"):
        assert stale not in gpu_declared, (
            f"GpuInfo still declares {stale}; the backend has never sent that name"
        )


def test_numeric_route_ids_are_typed_as_numbers_in_the_client():
    """A route that declares `record_id: int` must not be typed `string` in the UI.

    This is the §2.41 "type is a lie" class in its quietest form: `enc(id)` accepts
    a string, the URL interpolates identically for `"7"` and `7`, and the request
    works — so nothing fails. It only breaks when a call site starts doing string
    work on the id (comparison, `parseInt`, a `Set<string>`), or when the type
    silently permits passing a slug where the server expects a row number.

    Measured while wiring the History actions: `historyApi.detail/remove/relaunch`
    were all typed `(id: string)` against `record_id: int`, and the first call site
    written against them had to be papered over with `String(record.id)`.
    """
    history_route = (REPO_ROOT / "backend" / "api" / "history.py").read_text(encoding="utf-8")
    assert "record_id: int" in history_route, (
        "the history routes no longer take an int id; update this test and the client"
    )

    api = (UI_SRC / "lib" / "api" / "index.ts").read_text(encoding="utf-8")
    block = api.split("export const historyApi", 1)[1].split("};", 1)[0]
    for method in ("detail", "remove", "relaunch"):
        match = re.search(rf"{method}:\s*\(id:\s*(\w+)\)", block)
        assert match, f"cannot find historyApi.{method} in the UI client"
        assert match.group(1) == "number", (
            f"historyApi.{method} is typed (id: {match.group(1)}) but the route takes "
            "an int; a string id typechecks and works until a call site does string "
            "work on it"
        )


def test_the_usage_summary_type_matches_the_route_it_reads():
    """§2.41 for the usage page: the type is an assertion, so reconcile it.

    `UsageSummary` drives a table now (per-model rows), where a renamed field does
    not throw — it renders an empty column, which is the quietest failure mode this
    project has shipped twice (`memory_used_mb`, `utilization_percent`).

    Both directions: a field the route emits but the type omits is invisible to the
    UI; a field the type invents reads `undefined` forever.
    """
    import sys

    backend_dir = REPO_ROOT / "backend"
    if str(backend_dir) not in sys.path:
        sys.path.insert(0, str(backend_dir))
    from core import usage_stats  # noqa: E402

    # The empty report is the shape every branch returns, so its keys are the
    # contract without needing a database.
    sample = usage_stats.summarize(7, now=0.0)
    backend_fields = set(sample)
    assert backend_fields, "summarize() returned nothing"

    api_types = (UI_SRC / "lib" / "api" / "types.ts").read_text(encoding="utf-8")
    block = api_types.split("export interface UsageSummary {", 1)
    assert len(block) == 2, "cannot find UsageSummary in types.ts"
    ui_fields = set(re.findall(r"^\s{2}(\w+)\??:", block[1].split("\n}", 1)[0], re.M))

    assert not sorted(backend_fields - ui_fields), (
        "usage fields the route returns but UsageSummary omits: "
        f"{sorted(backend_fields - ui_fields)}"
    )
    assert not sorted(ui_fields - backend_fields), (
        "usage fields UsageSummary declares that nothing sends: "
        f"{sorted(ui_fields - backend_fields)}"
    )

    expected_model_keys = {
        "model",
        "requests",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "avg_tokens_per_second",
    }
    row_block = api_types.split("export interface UsageModelRow {", 1)
    assert len(row_block) == 2, "cannot find UsageModelRow in types.ts"
    ui_model_fields = set(
        re.findall(r"^\s{2}(\w+)\??:", row_block[1].split("\n}", 1)[0], re.M)
    )
    assert ui_model_fields == expected_model_keys, (
        "UsageModelRow drifted from the row _model_rows builds: "
        f"{sorted(ui_model_fields ^ expected_model_keys)}"
    )


def test_the_appearance_profile_exports_only_real_config_keys():
    """Every key an exported appearance profile carries must be a config key.

    The export writes `APPEARANCE_KEYS`, and the import feeds those keys straight into
    the settings form, which PUTs them. A typo there would produce a profile that the
    user cannot import — `update_config` rejects unknown keys with 400, and the message
    ("unsupported config key(s)") tells someone holding a theme file nothing.

    Also checks the reverse intent: the list must stay narrow. `llama_server_path` or
    the gateway key appearing in a file called "-appearance-.json" would be a
    credential export wearing a theme file's name.
    """
    import sys

    backend_dir = REPO_ROOT / "backend"
    if str(backend_dir) not in sys.path:
        sys.path.insert(0, str(backend_dir))
    import config as backend_config  # noqa: E402

    source = (
        UI_SRC / "features" / "settings" / "tabs" / "AppearanceTab.tsx"
    ).read_text(encoding="utf-8")
    block = source.split("const APPEARANCE_KEYS = [", 1)
    assert len(block) == 2, "cannot find APPEARANCE_KEYS in AppearanceTab.tsx"
    keys = re.findall(r"'([a-z_]+)'", block[1].split("] as const", 1)[0])
    assert keys, "APPEARANCE_KEYS is empty"

    config_keys = set(backend_config.DEFAULT_CONFIG)
    unknown = sorted(set(keys) - config_keys)
    assert not unknown, f"appearance profile exports keys the backend rejects: {unknown}"

    # Nothing secret may travel in a theme file.
    forbidden = {
        "api_server_key",
        "llama_server_path",
        "default_model_dir",
        "launcher_port",
        "web_search_endpoint",
        "model_directory",
    }
    leaked = sorted(set(keys) & forbidden)
    assert not leaked, (
        f"appearance profile carries non-appearance settings: {leaked}. A file the "
        "user shares as a theme must not contain machine paths or credentials."
    )
    """§2.41 for the usage page: the type is an assertion, so reconcile it.

    `UsageSummary` drives a table now (per-model rows), where a renamed field does
    not throw — it renders an empty column, which is the quietest failure mode this
    project has shipped twice (`memory_used_mb`, `utilization_percent`).

    Both directions: a field the route emits but the type omits is invisible to the
    UI; a field the type invents reads `undefined` forever.
    """
    import sys

    backend_dir = REPO_ROOT / "backend"
    if str(backend_dir) not in sys.path:
        sys.path.insert(0, str(backend_dir))
    from core import usage_stats  # noqa: E402

    # The empty report is the shape every branch returns, so its keys are the
    # contract without needing a database.
    sample = usage_stats.summarize(7, now=0.0)
    backend_fields = set(sample)
    assert backend_fields, "summarize() returned nothing"

    api_types = (UI_SRC / "lib" / "api" / "types.ts").read_text(encoding="utf-8")
    block = api_types.split("export interface UsageSummary {", 1)
    assert len(block) == 2, "cannot find UsageSummary in types.ts"
    ui_fields = set(re.findall(r"^\s{2}(\w+)\??:", block[1].split("\n}", 1)[0], re.M))

    assert not sorted(backend_fields - ui_fields), (
        "usage fields the route returns but UsageSummary omits: "
        f"{sorted(backend_fields - ui_fields)}"
    )
    assert not sorted(ui_fields - backend_fields), (
        "usage fields UsageSummary declares that nothing sends: "
        f"{sorted(ui_fields - backend_fields)}"
    )

    # The per-model table reads exactly these four columns.
    model_sample = sample["models"][0] if sample["models"] else None
    expected_model_keys = {
        "model",
        "requests",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "avg_tokens_per_second",
    }
    row_block = api_types.split("export interface UsageModelRow {", 1)
    assert len(row_block) == 2, "cannot find UsageModelRow in types.ts"
    ui_model_fields = set(
        re.findall(r"^\s{2}(\w+)\??:", row_block[1].split("\n}", 1)[0], re.M)
    )
    assert ui_model_fields == expected_model_keys, (
        "UsageModelRow drifted from the row _model_rows builds: "
        f"{sorted(ui_model_fields ^ expected_model_keys)}"
    )
    if model_sample is not None:
        assert set(model_sample) == expected_model_keys


def test_the_frontend_and_backend_agree_on_the_tool_catalogue():
    """Tool schemas have ONE source of truth: `agent_declarations.py` (§2.50).

    Until Stage B the browser maintained three hand-copied schema tables in
    `chatTools.ts` (`TOOL_DECLARATIONS`, `AGENT_TOOL_DECLARATIONS`,
    `WEB_SEARCH_DECLARATION`) and built its own `tools` array for a local loop.
    Unified runs send tool policy to `/api/agent/runs` and the server declares
    tools; the UI reads `/api/tools/catalog` for display and keeps only the
    `TOOL_RISK` display mirror (pinned by `test_tool_surface_v2.py`).

    This gate fails if a hand-copied schema table comes back, or if `ChatPage`
    goes back to declaring/executing tools locally instead of starting a run.
    """
    import sys

    backend_dir = REPO_ROOT / "backend"
    if str(backend_dir) not in sys.path:
        sys.path.insert(0, str(backend_dir))
    from core import agent_declarations  # noqa: E402

    backend_names = {
        item["function"]["name"]
        for item in agent_declarations.tool_declarations(web_search_enabled=True)
        if not item["function"]["name"].startswith(("mcp__", "tool_"))
    }
    assert len(backend_names) >= 20, "the backend declared fewer tools than the static set"

    ui_source = (UI_SRC / "lib" / "ported" / "chatTools.ts").read_text(encoding="utf-8")
    for dead in (
        "TOOL_DECLARATIONS",
        "AGENT_TOOL_DECLARATIONS",
        "WEB_SEARCH_DECLARATION",
        "chatToolDeclarations",
        "selectToolDeclarations",
    ):
        assert dead not in ui_source, (
            f"{dead} is back in chatTools.ts; tool schemas must come from the backend"
        )

    page = (UI_SRC / "features" / "chat" / "ChatPage.tsx").read_text(encoding="utf-8")
    assert "agentApi.start(" in page
    assert "chatToolDeclarations(" not in page and "selectToolDeclarations(" not in page
    assert "chatApi.executeTool" not in page

    pills = (UI_SRC / "components" / "chat" / "ComposerPills.tsx").read_text(encoding="utf-8")
    assert "toolsApi.catalog" in pills, "the composer tool list must read /api/tools/catalog"


def test_the_scheduled_task_type_names_the_fields_the_routes_return():
    """§2.41 applied to the scheduled-task surface.

    `ScheduledTask` / `ScheduledTaskRun` are hand-written mirrors of dicts built in
    `core/task_runner.py` and `storage/scheduled_tasks_db.py`. `apiGet<T>` only casts,
    so a renamed or missing field would render as a blank row with no error — the
    same silent shape as `SystemOverview.memory_used_mb`.

    Both directions are checked, and an empty extraction fails rather than passing
    vacuously.
    """
    backend_dir = REPO_ROOT / "backend"

    api = (UI_SRC / "lib" / "api" / "index.ts").read_text(encoding="utf-8")

    def _fields(interface: str) -> set[str]:
        block = api.split(f"export interface {interface} {{", 1)
        assert len(block) == 2, f"cannot find interface {interface} in the UI client"
        body = block[1].split("\n}", 1)[0]
        return set(re.findall(r"^\s{2}(\w+)\??:", body, re.M))

    # The task row's keys come from `_row_to_task`, which is the single place the
    # shape is built. `schedule_label` is added by `task_runner.list_tasks`.
    source = (backend_dir / "storage" / "scheduled_tasks_db.py").read_text(encoding="utf-8")
    row_block = source.split("def _row_to_task", 1)[1].split("\ndef ", 1)[0]
    backend_fields = set(re.findall(r'^\s{8}"(\w+)":', row_block, re.M))
    backend_fields.add("schedule_label")
    ui_fields = _fields("ScheduledTask")

    assert backend_fields, "could not extract the task row fields from _row_to_task"
    assert not sorted(backend_fields - ui_fields), (
        "fields the route returns but ScheduledTask does not declare: "
        f"{sorted(backend_fields - ui_fields)}"
    )
    assert not sorted(ui_fields - backend_fields), (
        "fields ScheduledTask declares that the route never sends: "
        f"{sorted(ui_fields - backend_fields)}"
    )

    run_block = source.split("def _row_to_run", 1)[1].split("\ndef ", 1)[0]
    backend_run = set(re.findall(r'^\s{8}"(\w+)":', run_block, re.M))
    ui_run = _fields("ScheduledTaskRun")
    assert backend_run, "could not extract the run row fields from _row_to_run"
    assert not sorted(backend_run - ui_run), (
        f"run fields the route returns but ScheduledTaskRun omits: {sorted(backend_run - ui_run)}"
    )
    assert not sorted(ui_run - backend_run), (
        f"run fields ScheduledTaskRun declares but nothing sends: {sorted(ui_run - backend_run)}"
    )

    # The status vocabulary is a closed set on both sides.
    assert "_RUNNING = \"running\"" in source and "_OK = \"ok\"" in source
    assert "_FAILED = \"failed\"" in source
    assert "'running' | 'ok' | 'failed'" in api, (
        "the UI's run status union no longer matches the storage constants"
    )


# ---------------------------------------------------------------------------
# 2.1.1 — four panels that rendered nothing because the contract drifted
# ---------------------------------------------------------------------------
#
# All four shipped as dead panels: HTTP 200, valid JSON, no error, no console
# message, and an empty view. That is the same class as the conversation-envelope
# defect above, reached from four different directions (bare array vs envelope,
# flat frame vs nested frame, dictionary vs list, wrong field names). Each test
# below pins the *pair* — the route's real shape and the UI's declaration — so
# neither side can move alone.


def _route_block(module: str, marker: str) -> str:
    """Source of one route handler, from its decorator to the next decorator."""
    source = (REPO_ROOT / "backend" / "api" / module).read_text(encoding="utf-8")
    assert marker in source, f"{module} has no route matching {marker!r}"
    return source.split(marker, 1)[1].split("@router.", 1)[0]


def _ui_call_block(call_marker: str, span: int = 700) -> str:
    """The client method's source slice, starting around the URL literal."""
    api = (UI_SRC / "lib" / "api" / "index.ts").read_text(encoding="utf-8")
    index = api.find(call_marker)
    assert index >= 0, f"cannot find {call_marker!r} in lib/api/index.ts"
    return api[max(0, index - 400) : index + span]


def test_the_history_list_call_matches_the_bare_array_route():
    """`GET /api/history` is a **bare array**; the UI typed it as `{records}`.

    `history_store.list_history` returns `list[dict]` and the route forwards that
    list untouched, so `history.data?.records` was `undefined` for every user.
    The History tab therefore reported "no records" no matter how many launches
    were stored — a valid 200 with a perfectly good body.

    Bidirectional on purpose: if the route ever starts wrapping its reply, this
    test fails and names the new shape instead of leaving a stranded unwrap.
    """
    route = _route_block("history.py", '@router.get("/api/history")')
    assert "list_history(" in route, "the history list route no longer calls list_history"
    assert '"records"' not in route, (
        "the history list route now wraps its reply; update historyApi.list and this "
        "test together"
    )

    call = _ui_call_block("`/api/history${qs({ limit, offset })}`")
    assert "apiGet<HistoryRecord[]>" in call, (
        "historyApi.list must be typed as a bare HistoryRecord[]; the route returns "
        f"an array. Block: {call[-500:]}"
    )
    assert "records:" not in call, "historyApi.list must not claim an envelope"


def test_every_instance_log_frame_carries_its_type():
    """All three log-socket frame types must carry a discriminating `type`.

    The log frame used to be `{timestamp, source, line}` with no `type`, while the
    consumer gated on `payload.type === 'logs'`. Every real log row was dropped:
    the Logs panel stayed empty while the socket was healthy and the backend was
    sending data. The frame shape now has a single producer (`log_frame`), and
    that function is the thing this test reads.
    """
    source = (REPO_ROOT / "backend" / "api" / "instances.py").read_text(encoding="utf-8")
    assert "def log_frame(" in source, (
        "the instance log socket must build rows through one helper; two inline "
        "dict literals is how one of them lost its `type`"
    )
    frame = source.split("def log_frame(", 1)[1].split("\n\n", 1)[0]
    assert '"type": "logs"' in frame, f"the log frame lost its discriminator: {frame}"

    # Both push paths (history replay and live) must go through it — an inline
    # dict on either path re-introduces exactly the defect.
    body = source.split('@router.websocket("/ws/instances/{instance_id}/logs")', 1)[1]
    assert "await ws.send_json(log_frame(entry))" in body, (
        "the history replay must use log_frame() rather than an inline dict"
    )
    assert "bridge.publish(log_frame(entry))" in body, (
        "the live path must use log_frame() rather than an inline dict"
    )

    # The other two frames are the same family and must stay discriminated.
    for frame_type in ('"logs_dropped"', '"ping"'):
        assert frame_type in body, f"the log socket no longer sends {frame_type}"

    # The UI's union must not have a catch-all member: that member is what made a
    # missing field type-check cleanly in the first place.
    types = (UI_SRC / "lib" / "api" / "types.ts").read_text(encoding="utf-8")
    union = types.split("export type InstanceSocketMessage", 1)[1].split(";", 1)[0]
    assert "[key: string]: unknown" not in union, (
        "InstanceSocketMessage must not have a catch-all member; it defeats every "
        f"field check on socket frames. Union: {union}"
    )
    # Members are named types, and each one's own `type` literal is checked below.
    for member in ("InstancesMessage", "PingMessage", "LogsMessage", "LogsDroppedMessage"):
        assert member in union, f"InstanceSocketMessage dropped the {member} member"

    # The row fields are flat on the frame, and `line` is the text itself.
    logs_iface = types.split("export interface LogsMessage", 1)[1].split("}", 1)[0]
    for field in ("timestamp", "source", "line"):
        assert field in logs_iface, f"LogsMessage is missing the flat field {field!r}"
    assert "line: LogLine" not in logs_iface, (
        "LogsMessage must not nest a LogLine under `line`; the wire format is flat"
    )


def test_the_api_server_recipes_call_matches_the_route():
    """`/api/api-server/recipes` returns a **flat dictionary**, not `{recipes: []}`.

    The UI typed it `{recipes: ApiServerRecipe[]}`, so `recipes.data?.recipes`
    was `undefined` and the whole "connect from your tools" block never rendered —
    including the curl/Python/PowerShell snippets and the note about the key.

    The key-safety half is already pinned by
    `test_api_server_gateway.py::test_recipes_never_embed_a_key_literal`; this test
    pins the shape so a correct-but-unreachable payload cannot recur.
    """
    route = _route_block("api_server_admin.py", '@router.get("/api/api-server/recipes")')
    for field in (
        '"base_url"',
        '"key_env_var"',
        '"curl"',
        '"python"',
        '"powershell"',
        '"note"',
    ):
        assert field in route, f"the recipes route no longer returns {field}"
    assert '"recipes":' not in route, (
        "the recipes route now wraps its reply in a list; update the UI type and "
        "this test together"
    )

    call = _ui_call_block("'/api/api-server/recipes'")
    assert "apiGet<ApiServerRecipes>" in call, (
        "apiServerApi.recipes must be typed as the flat ApiServerRecipes object. "
        f"Block: {call[-400:]}"
    )

    types = (UI_SRC / "lib" / "api" / "types.ts").read_text(encoding="utf-8")
    assert "export interface ApiServerRecipes" in types, "ApiServerRecipes is not declared"
    recipes_iface = types.split("export interface ApiServerRecipes", 1)[1].split("}", 1)[0]
    for field in ("base_url", "key_env_var", "curl", "python", "powershell", "note"):
        assert field in recipes_iface, f"ApiServerRecipes is missing {field!r}"
    assert "export interface ApiServerRecipe {" not in types, (
        "the invented {label, language, code} record type is gone from the route; "
        "keep the type file honest by removing it"
    )


def test_the_backup_entry_type_matches_user_backup_rows():
    """Backup rows use `bytes` / `valid` / `include_logs`, not size/verified/includes.

    `DataTab` rendered `formatBytes(entry.size)`, and `size` is never sent, so
    every backup showed a literal `-`. `entry.verified` was likewise absent, so
    the "verified" badge could not appear even for a backup that had just passed
    its manifest check. `created_at` is a float mtime in epoch seconds.
    """
    store = (REPO_ROOT / "backend" / "core" / "user_backup.py").read_text(encoding="utf-8")
    create_block = store.split("def create_backup(", 1)[1].split("\ndef ", 1)[0]
    assert '"bytes"' in create_block, "create_backup no longer reports `bytes`"
    assert '"size"' not in create_block, (
        "create_backup now sends `size`; update BackupEntry and this test together"
    )

    list_block = store.split("def list_backups(", 1)[1].split("\ndef ", 1)[0]
    assert 'summary["valid"]' in list_block, (
        "list_backups must mark each row with `valid`; that is what the badge reads"
    )
    assert "created_at" in list_block

    types = (UI_SRC / "lib" / "api" / "types.ts").read_text(encoding="utf-8")
    entry = types.split("export interface BackupEntry", 1)[1].split("}", 1)[0]
    assert "bytes: number" in entry, "BackupEntry must declare `bytes`"
    assert "created_at: number" in entry, (
        "BackupEntry.created_at is an epoch-seconds number, not an ISO string"
    )
    assert "valid?: boolean" in entry, "BackupEntry must declare `valid`"
    for invented in ("size:", "verified:", "includes_logs"):
        assert invented not in entry, (
            f"BackupEntry still declares {invented!r}, which no route sends"
        )

    tab = (UI_SRC / "features" / "settings" / "tabs" / "DataTab.tsx").read_text(encoding="utf-8")
    assert "formatBytes(entry.bytes)" in tab, "the backup row must render `entry.bytes`"
    assert "entry.size" not in tab, "the backup row still reads the never-sent `size`"


# ---------------------------------------------------------------------------
# Integration packages, speech and the command preview (2.3.1)
#
# `apiGet<T>` does not validate (AGENTS §2.41 / §2.46), so a handwritten response
# type is only as good as its reconciliation. These compare the fields the code
# **actually returns** with the fields the type declares, in both directions, so a
# field added on one side without the other fails loudly.
# ---------------------------------------------------------------------------


def _interface_fields(source: str, name: str) -> set[str]:
    """Top-level fields of one `export interface` in a TypeScript source."""
    block = source.split(f"export interface {name} ", 1)[1].split("\n}", 1)[0]
    fields = set(re.findall(r"^\s{2}(\w+)\??:", block, re.M))
    assert fields, f"cannot extract the field names from {name}"
    return fields


def _same_fields(returned: set[str], declared: set[str], what: str) -> None:
    missing = sorted(returned - declared)
    invented = sorted(declared - returned)
    assert not missing, f"{what} is missing fields the backend sends: {missing}"
    assert not invented, f"{what} declares fields the backend never sends: {invented}"


def _api_index() -> str:
    return (UI_SRC / "lib" / "api" / "index.ts").read_text(encoding="utf-8")


def test_runtime_preferences_contract_matches_routes_and_ui_consumers(monkeypatch, tmp_path):
    """`/api/runtimes/preferences` returns `{schema_version, defaults}` (D1)."""
    import asyncio

    from api import runtimes as runtimes_api
    from core import runtime_registry

    monkeypatch.setattr(runtime_registry._config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(runtimes_api, "update_config", lambda _body: {})

    expected_shape = {"schema_version", "defaults"}
    types_source = (UI_SRC / "lib" / "api" / "types.ts").read_text(encoding="utf-8")
    _same_fields(
        expected_shape,
        _interface_fields(types_source, "RuntimePreferences"),
        "RuntimePreferences",
    )

    fetched = asyncio.run(runtimes_api.api_get_runtime_preferences())
    assert set(fetched) == expected_shape
    stored = asyncio.run(runtimes_api.api_set_runtime_preferences({"defaults": {}}))
    assert set(stored) == expected_shape

    index_source = _api_index()
    assert "apiGet<RuntimePreferences>('/api/runtimes/preferences')" in index_source
    assert "'/api/runtimes/preferences', { defaults: body }" in index_source
    for consumer in (
        "features/settings/tabs/SystemTab.tsx",
        "features/settings/SettingsSheet.tsx",
    ):
        text = (UI_SRC / consumer).read_text(encoding="utf-8")
        assert "preferences?.gguf" not in text, f"{consumer} still reads .preferences.gguf"
        assert "defaults?.gguf" in text, f"{consumer} does not read defaults.gguf"


def test_the_knowledge_detail_type_matches_the_route_and_legacy_diagnostic(
    monkeypatch, tmp_path
):
    import asyncio

    from api import knowledge as knowledge_api
    from core import knowledge_store

    monkeypatch.setattr(knowledge_store, "KNOWLEDGE_DB", tmp_path / "knowledge.db")
    monkeypatch.setattr(knowledge_store, "_initialized_paths", set())
    base = knowledge_store.create_base("contract-base")
    result = asyncio.run(knowledge_api.api_get_knowledge(base["id"]))
    types = (UI_SRC / "lib" / "api" / "types.ts").read_text(encoding="utf-8")
    _same_fields(
        set(result),
        _interface_fields(types, "KnowledgeDetail"),
        "KnowledgeDetail",
    )
    assert result["legacy_article_chunks"] == 0
    assert isinstance(result["legacy_article_chunks"], int)


def test_the_package_manifest_type_names_the_fields_the_detector_returns(tmp_path):
    from core import llama_package

    # A complete closure, so the entry point is probed and every list has one row.
    # The files are shaped stubs: the probe cannot start them, which is a finding
    # and not what this test is about.
    root = tmp_path / "pkg"
    for name in (
        "llama.dll", "llama-common.dll", "ggml.dll", "ggml-base.dll", "ggml-cpu.dll",
        "mtmd.dll", "llama-server-impl.dll", "llama-fit-params.exe",
    ):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(b"x")
    (root / "llama-server.exe").write_bytes(
        b"MZ" + b"\0" * 58 + (0x40).to_bytes(4, "little") + b"PE\0\0" + (0x8664).to_bytes(2, "little")
    )
    detected = llama_package.with_live_gaps(llama_package.detect_package(root))

    source = _api_index()
    # `list_packages` adds the last three; they are not in the stored manifest.
    returned = set(detected) | {"directory_exists", "available", "availability_reason"}
    _same_fields(returned, _interface_fields(source, "PackageManifest"), "PackageManifest")

    assert detected["gaps"], "the fixture is meant to produce gaps"
    _same_fields(set(detected["gaps"][0]), _interface_fields(source, "PackageGap"), "PackageGap")

    flags_block = source.split("  build_flags: {", 1)[1].split("};", 1)[0]
    _same_fields(
        set(detected["build_flags"]),
        set(re.findall(r"^\s{4}(\w+)\??:", flags_block, re.M)),
        "PackageManifest.build_flags",
    )
    assert detected["components"] and detected["probes"] and detected["interfaces"]
    for field, row in (
        ("components", detected["components"][0]),
        ("probes", detected["probes"][0]),
        ("interfaces", detected["interfaces"][0]),
    ):
        inline = re.search(rf"{field}: Array<\{{([^}}]*)\}}>", source)
        assert inline, f"PackageManifest.{field} is no longer an inline object type"
        _same_fields(set(row), set(re.findall(r"(\w+):", inline.group(1))), f"PackageManifest.{field}")


def test_the_command_preview_type_names_the_fields_the_route_returns():
    import asyncio

    from api import params as params_api

    returned = asyncio.run(
        params_api.api_build_command({"params": {"model": "m.gguf", "ctx_size": 4096}})
    )
    types = (UI_SRC / "lib" / "api" / "types.ts").read_text(encoding="utf-8")

    _same_fields(set(returned), _interface_fields(types, "BuildCommandResult"), "BuildCommandResult")
    # Both lists must always be present: the page reads `.length` on them.
    assert isinstance(returned["suppressed"], list) and isinstance(returned["adjusted"], list)


def test_the_fit_preview_type_names_the_fields_the_fitter_returns(tmp_path, monkeypatch):
    """`FitPreview` against the route's real reply, the device rows included.

    The route tests replace `preview_fit` with a hand-written dict, so they
    cannot notice when the fitter starts returning a field of its own. Here the
    process is replaced one level lower, by the tool's recorded output, and the
    real code builds the reply.
    """
    import asyncio

    from api import params as params_api
    from core import llama_tools

    build = tmp_path / "bin"
    build.mkdir()
    for name in ("llama-server.exe", "llama-fit-params.exe"):
        (build / name).write_bytes(b"x")
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    # Recorded from `llama-fit-params.exe` (build 13127) on one CUDA device.
    replies = iter(
        [
            llama_tools.ToolResult(exit_code=0, stdout="-c 32768 -ngl -1\n", stderr=""),
            llama_tools.ToolResult(
                exit_code=0, stdout="CUDA0 811 3584 647 \nHost 170 0 48 \n", stderr=""
            ),
        ]
    )
    monkeypatch.setattr(llama_tools, "_run", lambda exe, argv, *, timeout: next(replies))
    monkeypatch.setattr(
        params_api, "_resolve_launch", lambda runtime_id: (None, "test", str(build / "llama-server.exe"))
    )

    returned = asyncio.run(
        params_api.api_fit_preview({"model": str(model), "runtime_id": "rt_x"})
    )

    types = (UI_SRC / "lib" / "api" / "types.ts").read_text(encoding="utf-8")
    _same_fields(set(returned), _interface_fields(types, "FitPreview"), "FitPreview")
    # Scoped to this interface: other types in the file also have a `devices` row.
    block = types.split("export interface FitPreview ", 1)[1].split("\n}", 1)[0]
    inline = re.search(r"devices: Array<\{([^}]*)\}>", block)
    assert inline, "FitPreview.devices is no longer an inline object type"
    _same_fields(
        set(returned["devices"][0]), set(re.findall(r"(\w+):", inline.group(1))), "FitPreview.devices"
    )


def test_the_edit_message_call_matches_the_route_reply():
    """Editing a message returns `{message, deleted, conversation_title}`.

    It was typed `{deleted, title}`. `title` is never sent, so the caller that
    needed the re-derived title after editing the first user message had nothing
    to read; `conversation_title` was silently ignored.
    """
    route = _route_block(
        "chats.py", '@router.patch("/api/chats/{conversation_id}/messages/{message_id}")'
    )
    assert "chat_store.update_message" in route, (
        "the edit route no longer delegates to chat_store"
    )

    store = (REPO_ROOT / "backend" / "core" / "chat_store.py").read_text(encoding="utf-8")
    returned = store.split("def update_message(", 1)[1].split("\ndef ", 1)[0]
    for field in ('"message"', '"deleted"', '"conversation_title"'):
        assert field in returned, f"update_message no longer returns {field}"

    call = _ui_call_block("`/api/chats/${enc(id)}/messages/${enc(String(messageId))}`")
    assert "conversation_title" in call, (
        f"chatsApi.updateMessage must declare conversation_title. Block: {call[-400:]}"
    )

    # Compare the declared field set against the returned one, rather than looking
    # for a suspicious substring: `conversation_title` legitimately contains
    # `title`, so a naive `"title:" not in` would either miss the defect or fire
    # on correct code.
    generic = call.split("apiPatch<{", 1)[1].split("}>", 1)[0]
    declared = set(re.findall(r"(\w+)\??:", generic))
    # Only the return dict's **top-level** keys: `"attachments"` lives inside
    # `message`, and counting it as a top-level field would make the comparison
    # wrong in the other direction.
    expected = set(re.findall(r'^ {8}"(\w+)":', returned, re.M))
    assert expected, "could not extract the returned field names"
    assert not sorted(declared - expected), (
        f"chatsApi.updateMessage declares fields the route never sends: "
        f"{sorted(declared - expected)}"
    )
    assert not sorted(expected - declared), (
        f"the route returns fields chatsApi.updateMessage omits: "
        f"{sorted(expected - declared)}"
    )


def test_chat_preset_types_match_the_store_routes_and_client(monkeypatch, tmp_path):
    """The preset UI types must mirror what the store/routes actually send (§2.41).

    A preset save either succeeds with a shape the UI understands or fails; a
    field-name drift (e.g. `system_prompt` vs `system`, or a params set missing
    `min_p`) would render blank controls with HTTP 200, exactly the failure mode
    the chat params allow-list already shipped once.
    """
    import config
    from core import chat_presets

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    preset = chat_presets.create_preset("Contract", params={"temperature": 0.5})
    seeded = chat_presets.create_preset("Seeded", params={"seed": 7})
    state = chat_presets.get_state()

    types_source = (UI_SRC / "lib" / "api" / "types.ts").read_text(encoding="utf-8")
    _same_fields(set(preset), _interface_fields(types_source, "Preset"), "Preset")
    _same_fields(
        set(state),
        _interface_fields(types_source, "ChatPresetState"),
        "ChatPresetState",
    )
    _same_fields(
        set(state["defaults"]),
        _interface_fields(types_source, "ChatPresetDefaults"),
        "ChatPresetDefaults",
    )
    _same_fields(
        set(chat_presets.DEFAULT_CHAT_PARAMS) | {"seed"},
        _interface_fields(types_source, "PresetParams"),
        "PresetParams",
    )
    assert set(preset["params"]) == set(chat_presets.DEFAULT_CHAT_PARAMS)
    assert set(seeded["params"]) == set(chat_presets.DEFAULT_CHAT_PARAMS) | {"seed"}

    routes = (REPO_ROOT / "backend" / "api" / "chat_presets.py").read_text(
        encoding="utf-8"
    )
    for decorator in (
        '@router.get("/api/chat-presets")',
        '@router.post("/api/chat-presets")',
        '@router.put("/api/chat-presets/defaults")',
        '@router.put("/api/chat-presets/default")',
        '@router.put("/api/chat-presets/{preset_id}")',
        '@router.delete("/api/chat-presets/{preset_id}")',
    ):
        assert decorator in routes, f"{decorator} is missing from api/chat_presets.py"

    client_source = _api_index()
    block = client_source.split("export const chatPresetsApi = {", 1)[1].split(
        "\n};", 1
    )[0]
    for endpoint in (
        "'/api/chat-presets'",
        "'/api/chat-presets/defaults'",
        "'/api/chat-presets/default'",
        "`/api/chat-presets/${enc(id)}`",
    ):
        assert endpoint in block, f"chatPresetsApi does not call {endpoint}"


def test_the_chat_send_path_carries_message_attachments_to_the_model():
    """Stored attachments must reach the model, never stop at the transcript (§2.49).

    Unified runs send messages to `/api/agent/runs` and the server builds the
    OpenAI content blocks. Four links must all exist:

    1. `ChatPage` passes `userMessage` (content + attachments) into
       `agentApi.start`; the backend persists the user row itself (single
       writer, no pre-append) and returns the stored row.
    2. `toRunMessages` in `projectRun.ts` maps `message.attachments` onto the
       outbound user `RunMessage` so reload/regenerate/resume keep them too.
    3. `lib/agent/client.ts` forwards the user message as `user_message` with
       content and attachments in the run request body.
    4. `api/agent.py` converts attachments into delimited text and `image_url`
       parts via `_user_payload_content` (validated by `chat_proxy._normalize_content`)
       and attaches them to `Turn.content` **after** `_project_context` ran on strings.
    5. Resume rebuilds user `Turn`s with `_user_payload_content` as well.
    """
    page = (UI_SRC / "features" / "chat" / "ChatPage.tsx").read_text(encoding="utf-8")
    assert "agentRunAttachmentsUnsupported" not in page, (
        "ChatPage still refuses attachments instead of sending them"
    )
    assert "chatsApi.appendMessage(conversationId" not in page, (
        "ChatPage still pre-persists the user message; a failed run start leaves "
        "an orphan user row (the backend must be the single writer)"
    )
    assert "storedUserMessage = started.user_message" in page, (
        "ChatPage must take the stored user row returned by POST /api/agent/runs"
    )
    start_block = page.split("const startProjectRun = useCallback(", 1)[1][:4500]
    assert "agentApi.start({" in start_block
    assert "userMessage:" in start_block, (
        "startProjectRun must send the user message through agentApi.start"
    )
    run_user_block = page.split("const runUserMessage =", 1)[1][:300]
    assert "content: text" in run_user_block and "attachments: attached" in run_user_block, (
        "the composer's user_message must carry both content and attachments"
    )

    mapper = (UI_SRC / "features" / "chat" / "projectRun.ts").read_text(encoding="utf-8")
    mapper_block = mapper.split("export function toRunMessages(", 1)[1]
    assert "message.attachments" in mapper_block, (
        "toRunMessages ignores message.attachments; reloaded or sent images never reach the run"
    )

    client = (UI_SRC / "lib" / "agent" / "client.ts").read_text(encoding="utf-8")
    client_block = client.split("if (input.userMessage)", 1)[1][:600]
    assert "body.user_message" in client_block, (
        "agentApi.start must forward userMessage as user_message in the run body"
    )
    assert "content:" in client_block and "attachments" in client_block, (
        "the user_message body dropped its content or attachments"
    )

    route = (REPO_ROOT / "backend" / "api" / "agent.py").read_text(encoding="utf-8")
    assert "def _parse_user_message(" in route and '"user_message"' in route, (
        "the run route must accept and validate the single-writer user_message field"
    )
    assert "def _user_payload_content(" in route and '"image_url"' in route
    assert "chat_proxy._normalize_content" in route, (
        "user attachment blocks must be validated with chat_proxy's budget rules"
    )
    assert route.index("await _project_context(") < route.index("turns[index] = replace("), (
        "multimodal content must be attached after _project_context (string injectors)"
    )
    resume_block = route.split("def _resume_transcript(", 1)[1]
    assert "_user_payload_content(" in resume_block, (
        "resume transcript rebuild drops persisted attachments"
    )


def test_every_core_module_is_reachable_from_something():
    """No `backend/core/*.py` may be dead code.

    `agent_messages.py` sat in the tree with zero importers — not even its own
    tests — while duplicating `agent_transcript.with_system_prompt`. A module
    nothing imports is not a spare part; it is a second, unverified copy of a rule
    that will drift from the live one.

    Imports are matched in source text (not by importing, which would execute
    module-level work), across backend, ui, tools and src-tauri.
    """
    core = REPO_ROOT / "backend" / "core"
    search_roots = [
        REPO_ROOT / "backend",
        REPO_ROOT / "tools",
        REPO_ROOT / "ui" / "src",
        REPO_ROOT / "src-tauri" / "src",
    ]
    haystack = "\n".join(
        path.read_text(encoding="utf-8", errors="ignore")
        for root in search_roots
        if root.exists()
        for path in root.rglob("*")
        if path.is_file()
        and path.suffix in {".py", ".ts", ".tsx", ".rs"}
        and "__pycache__" not in path.parts
    )

    orphans = []
    for module in sorted(core.glob("*.py")):
        name = module.stem
        if name.startswith("_"):
            continue
        # A module is reachable when its name appears as an identifier anywhere.
        if re.search(rf"\b{re.escape(name)}\b", haystack) is None:
            orphans.append(name)
    assert not orphans, (
        "these backend/core modules are referenced nowhere (dead code, or a second "
        f"copy of a rule that lives elsewhere): {orphans}"
    )


# ---------------------------------------------------------------------------
# The sweep that keeps "backend has it, UI cannot reach it" from piling up
# ---------------------------------------------------------------------------

#: Client methods with **no** call site, each with the reason it is allowed to
#: stay. Anything not listed here must have a caller; anything listed here must
#: still be unreachable (so the list cannot rot into a lie either).
#:
#: Removing an entry is how a future round says "this got wired". Adding one is a
#: product decision that has to be written down — the point is not zero entries,
#: it is zero *unexplained* entries.
INTENTIONALLY_UNWIRED: dict[str, str] = {
    "chatApi.executeTool": (
        "in-app chat runs execute tools inside the server agent loop; the gated "
        "POST /api/chat/tools/execute route stays for external/manual callers and "
        "its envelope and §2.69 gates are pinned by backend tests"
    ),
    "systemApi.health": (
        "the shell probes /api/system/ready (HMAC challenge), never the UI; a health "
        "call from the page would bypass the generation check"
    ),
    "systemApi.capabilities": (
        "superseded: the params schema endpoint already reports per-flag support, and "
        "the capability chips read it; this route exists for external tooling"
    ),
    "instancesApi.watchMetrics": (
        "metrics arrive on /api/system/overview polling. WS /ws/system/metrics is "
        "implemented and tested server-side but unused by this UI; wiring it is a "
        "reactivity decision, not an oversight"
    ),
    "modelsApi.browse": (
        "path fields use the native dialog (PathInput -> pickPath), not a server-side "
        "directory listing. The route itself stays: it is documented external "
        "management surface in docs/MANIFEST_AND_RUNTIME_MODEL.md, not 1.0 debris"
    ),
    "modelsApi.manifest": (
        "the editor always needs the raw text, so it calls manifestRaw; the parsed "
        "summary is documented external API (docs/MANIFEST_AND_RUNTIME_MODEL.md) with "
        "no in-app consumer"
    ),
    "projectsApi.detail": (
        "rename/delete work from the list row, which already carries every field the "
        "sheet edits; the detail route exists for external callers"
    ),
    "paramsApi.recipes": (
        "the editor's use-case row was removed on 2026-11-29: tools and knowledge are "
        "chosen per conversation (composer pills), so declaring an 'intent' on the "
        "launch form told the user to configure the same thing twice. The route stays "
        "because `core/param_recipes.py` is the one place that records which flags "
        "each intent needs — external callers and a future UI can use it, and its "
        "tests pin the flag sets"
    ),
    "skillsApi.detail": (
        "skills are listed whole (`GET /api/skills` carries instructions and "
        "allowed_tools), so the editor never needs a second fetch. The route exists "
        "for external callers and for the 1.0 edit sheet"
    ),
    "agentApi.tools": (
        "the Agent workbench PAGE was removed (2026-11-28): the capability lives in "
        "chat, not behind a task box. /api/agent/* stays as the documented external "
        "run API (SSE events, approvals, run options), and `GET /api/agent/tools` is "
        "its catalogue route — the in-app surface for the same data is "
        "`GET /api/tools/catalog`, which the Tools page and the composer pills read"
    ),
    "agentApi.snapshot": (
        "polling fallback for the run event stream, kept for external reconnect "
        "support; the page uses `followRun` (the streaming route) instead of polling"
    ),
    # `agentApi.start` and `agentApi.cancel` **left this list** on 2026-12-06: a
    # conversation inside a project now starts a server-side run and cancels it on
    # stop (`ui/src/features/chat/projectRun.ts` + the `onStop` handler in
    # `ChatPage.tsx`). Removing them is the direction that keeps this list honest —
    # the bidirectional assertion below fails if an entry keeps a reason after it
    # gained a caller, which is how a freeze list rots into a list of excuses.
    #
    # pi and the speech surface no longer appear here at all: pi was removed on
    # 2026-12-08 and voice on 2026-12-07, so neither has a client method left to
    # freeze. A future re-introduction must start from AGENTS §2.38/§4.
    "chatsApi.appendMessage": (
        "user messages are persisted by POST /api/agent/runs (user_message) as the "
        "single writer; the append route stays for external/manual callers and its "
        "behaviour is pinned by backend tests"
    ),
}


def _strip_python_comments(text: str) -> str:
    """Remove `#` comments and docstrings from Python source.

    Same reason as `_strip_comments` for TS: the caller asks "does this identifier
    appear in *executable* code", and a docstring that explains a setting must not
    count as the code that enforces it. The first version of the enforcement gate
    passed on a key whose only surviving mention was the comment documenting why it
    had been removed.

    Deliberately approximate — it uses `tokenize` when the source is valid and
    falls back to a line filter when it is not, so a syntactically odd file cannot
    crash the gate. A false red is acceptable here; a false green is not.
    """
    import io
    import tokenize

    try:
        out: list[str] = []
        tokens = tokenize.generate_tokens(io.StringIO(text).readline)
        for token in tokens:
            if token.type in (tokenize.COMMENT, getattr(tokenize, "NL", -1)):
                continue
            if token.type == tokenize.STRING and token.string.lstrip().startswith(
                ('"""', "'''")
            ):
                # A module/class/function docstring occupies a statement on its own;
                # dropping it is what keeps prose out of the match.
                continue
            out.append(token.string)
        return " ".join(out)
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return re.sub(r"(?m)#.*$", " ", text)


def _strip_comments(text: str) -> str:
    """Remove `//` and `/* */` comments from TS/TSX source.

    Deliberately simple: it does not program a real lexer, so a `//` inside a
    *template literal* or a regex literal is still treated as a comment start.

    **The earlier claim that this "can only cause a false red, never a false
    green" is wrong**, and the correction matters because a gate is trusted on it:
    a truncated line can hide code that follows the comment marker on the same
    line. Measured 2026-12-08 — `const u = 'http://x' + '/api/engines/'` became
    `const u = 'http:` and the forbidden token disappeared. Two mitigations are in
    place: the scheme is protected by the `(?<![:"'])` lookbehind below (which is
    what keeps ordinary URL literals intact), and any gate that must not miss a
    reintroduction also scans for the token in its short form (`api/engines/`)
    where that is meaningful.
    """
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    text = re.sub(r"(?m)^\s*//.*$", " ", text)
    text = re.sub(r"(?<![:\"'])//.*$", " ", text, flags=re.M)
    return text


#: Config keys whose only consumer is **not** the React UI, with the reason.
#:
#: Two honest categories, kept apart because they fail differently when someone
#: later touches them:
#:
#: * ``backend``   — enforced inside `backend/` (a spawn timeout, a probe cadence,
#:                   a ceiling in a core module). The UI renders the value and
#:                   deliberately does nothing else with it.
#: * ``shell``     — read by the Rust shell from `config.json` directly, because it
#:                   governs window/tray behaviour that exists before the WebView
#:                   does (`close_to_tray` is the only current member).
#:
#: A key that is in neither this map nor read by a non-settings UI file is
#: decorative, and `test_every_config_key_the_ui_writes_also_has_a_non_settings_reader`
#: fails.
RUNTIME_ONLY_CONFIG: dict[str, str] = {
    "backend:startup_timeout": "spawn timeout enforced by process_manager",
    "backend:health_check_interval_ms": "health-probe cadence in process_manager",
    "backend:log_buffer_lines": "instance log ring-buffer size",
    "backend:log_retention_days": (
        "read by core/log_retention.py at startup and by /api/system/logs/cleanup; "
        "the page edits the number and renders the cleanup result, but the deletion "
        "decision is entirely backend-side"
    ),
    "backend:embedding_model": (
        "fallback resolved by core/knowledge_store.effective_embedding_model when a "
        "knowledge base leaves its own field empty; the page only edits the default"
    ),
    "backend:rerank_model": (
        "fallback resolved by core/knowledge_store.effective_rerank_model when a "
        "knowledge base leaves its own field empty; the page only edits the default"
    ),
    "backend:monitor_interval_seconds": "metric sampling cadence in gpu_monitor",
    "backend:monitor_history_seconds": "metric retention window in gpu_monitor",
    "backend:history_max_records": "launch-history trimming in history_store",
    "backend:instance_port_start": "port allocator input",
    "backend:instance_port_end": "port allocator input",
    "backend:resident_max": (
        "the on-demand loader's LRU cap, enforced by core/model_residency.acquire. "
        "The page edits the number; the eviction decision never leaves the backend"
    ),
    "backend:resident_idle_seconds": (
        "idle-unload window checked by core/model_residency.release_idle; the page only "
        "edits the number because whether a model is idle is residency bookkeeping"
    ),
    "backend:resident_vram_headroom_gib": (
        "load-time refusal threshold in core/model_residency._vram_refusal. Deliberately "
        "not rendered as a live verdict: `fit_verdict` (warn-only) feeds the editor, and "
        "two previews of the same number would disagree"
    ),
    "backend:persist_instance_logs": "instance log persistence switch",
    "backend:launcher_port": "the page learns it from the URL it was served on",
    "backend:launcher_host": "pinned to loopback by validate_config; rendered read-only",
    "backend:api_server_log_requests": "gateway request-log switch",
    "backend:web_tools_auto_approve": (
        "enforced by core/agent_batch._needs_consent and reflected in the tool "
        "catalogue; the settings page only edits the switch"
    ),
    "backend:developer_mode": (
        "enforced by api/developer.py (`_require_developer` → 403) — the switch only "
        "decides whether those routes answer, so the backend is the only consumer"
    ),
    "backend:web_search_max_results": "per-call ceiling in core/web_search.py",
    "backend:web_search_timeout_seconds": "per-call timeout in core/web_search.py",
    "backend:web_search_provider": (
        "the provider catalogue is dispatched in core/web_search_providers.py and the "
        "prerequisites are decided by web_fetch.gate_reason; the page only renders the "
        "picker, and the tool's availability is reported by /api/tools/catalog"
    ),
    "backend:web_search_api_key": (
        "read at call time by api/chat.py and passed to the selected provider. It is "
        "never returned to the page: the settings form treats an empty value as "
        "'keep the stored key', so the UI cannot read it back by design"
    ),
    "backend:web_search_enabled": (
        "consumed by backend web_fetch.gate_reason() and api/agent.py::_resolved_tool_policy "
        "(ANDed with the conversation's params.web_search); the UI reads the derived "
        "web_search_available flag instead of the raw switch"
    ),
    "backend:web_search_endpoint": (
        "consumed by web_fetch.gate_reason and the provider implementations. The page "
        "must **not** read it: availability is delivered as `web_search_available`, "
        "and inferring it from a non-empty endpoint was exactly the 2026-12 defect "
        "(the default wikipedia provider needs no endpoint but is fully usable)"
    ),
    "backend:model_download_max_bytes": "download ceiling in core/model_download.py",
    "backend:model_download_dir": "destination resolved by api/models.py",
    "backend:computer_use_enabled": "every computer-use route 403s while false",
    "backend:computer_use_allowed_apps": "allow-list enforced by core/computer_use.py",
    "backend:computer_use_blocked_apps": "blocked list wins over the allow-list",
    "backend:computer_use_monitor": (
        "the Security tab now edits it, but the backend is still the only consumer: "
        "api/computer_use.py reads it for both capture and act (the request body can "
        "no longer override it), and no non-settings UI file reads the value"
    ),
    "backend:launch_guardrail": "preflight severity decided by core/diagnostics.py",
    "backend:agent_tool_permission": (
        "consumed when a run starts: agent_registry reads it once and stores it on "
        "the run, and agent_batch gates each call from there. The UI only edits it — "
        "reading it per render would let the panel disagree with the run in flight"
    ),
    # The `backend:pi_*` entries were removed on 2026-12-08 with the integration.
    # Leaving them here would have been worse than a stale doc: this table is the
    # allowlist for "a config key no UI reads", so a dead key in it silently
    # exempts a *future* real key from the gate.
    # 2.2.1 chat-side settings. The page edits them but must not act on them: the
    # probe loop lives in the backend, and a second UI-side copy is exactly the
    # "two truths" this wave removed.
    "backend:global_system_prompt": (
        "merged by api/chat.py before the request leaves the backend; the page never "
        "sends it, so there is exactly one assembly point"
    ),
    "backend:context_max_messages": "message-count cap applied in core/chat_proxy.py",
    "backend:context_truncate_percent": "budget scaling applied in core/chat_proxy.py",
    "backend:context_compress_model": (
        "summarisation model name used by core/chat_proxy.py against the local "
        "instance; the page only edits it"
    ),
    "backend:context_compress_threshold": (
        "compression trigger point read in core/chat_proxy.py"
    ),
    "backend:first_token_timeout_ms": (
        "first-chunk deadline enforced in core/chat_proxy.py (route wiring in api/chat.py)"
    ),
    "backend:tool_output_max_chars": (
        "caps model-facing tool text in core/tool_output.py; the workbench and the "
        "chat envelope both read it there"
    ),
    "shell:close_to_tray": "the Rust shell reads it from config.json before the WebView exists",
}


def _client_methods() -> list[tuple[str, str]]:
    """Every `XxxApi.method` declared in **any** client module, as (namespace, method).

    The scan originally read only `lib/api/index.ts`. `lib/agent/client.ts`
    declares its own `agentApi` (`tools`, `start`, `snapshot`, `approve`,
    `cancel`, `followRun`) and was therefore invisible: `agentApi.tools` and
    `agentApi.snapshot` had zero call sites and were caught by neither this gate
    nor its freeze list. A sweep that only knows one file's shape silently stops
    covering the module someone adds next to it.

    Both modules are enumerated explicitly rather than globbed, so adding a third
    client file is a deliberate edit here rather than a silent gap.
    """
    methods: list[tuple[str, str]] = []
    for relative in ("lib/api/index.ts", "lib/agent/client.ts"):
        source = (UI_SRC / relative).read_text(encoding="utf-8")
        namespaces = re.findall(r"export const (\w+Api) = \{(.*?)\n\};", source, re.S)
        assert namespaces, f"{relative}: no `XxxApi` namespace was found"
        for namespace, body in namespaces:
            for match in re.finditer(r"^ {2}(\w+):", body, re.M):
                methods.append((namespace, match.group(1)))
    return methods


def test_every_client_method_has_a_caller_or_a_written_reason():
    """No client method may be **silently** unreachable.

    Twenty-one methods had zero call sites while the backend route, its tests and
    its translations were all complete: model defaults, parameter recipes, failure
    diagnosis, copy-launch-command, clear-all-chats, data-dir rollback, prompt
    edit, project rename/delete, scheduled-task edit, skill field edit… Each was
    invisible to every test that stopped at the API boundary, and the code was
    still being maintained. That is how a repository fills with features nobody
    can use.

    Two directions, both required:

    * an unlisted method with no caller fails (new dead surface)
    * a listed method that **does** have a caller fails (the freeze list rotted)

    The second half is what keeps this file from becoming a list of excuses.
    """
    api_path = UI_SRC / "lib" / "api" / "index.ts"
    files = [
        path
        for path in UI_SRC.rglob("*")
        if path.is_file() and path.suffix in {".ts", ".tsx"} and path != api_path
    ]
    sources = [path.read_text(encoding="utf-8", errors="ignore") for path in files]

    methods = _client_methods()
    assert len(methods) >= 100, (
        f"only {len(methods)} client methods were found; the scan is not seeing the "
        "client file and would pass vacuously"
    )

    dead: list[str] = []
    for namespace, method in methods:
        pattern = re.compile(rf"\b{namespace}\s*\.\s*{method}\b")
        if not any(pattern.search(source) for source in sources):
            dead.append(f"{namespace}.{method}")

    unexplained = sorted(set(dead) - set(INTENTIONALLY_UNWIRED))
    assert not unexplained, (
        "these client methods have no caller and no written reason. Wire them, or "
        f"add an INTENTIONALLY_UNWIRED entry explaining why not: {unexplained}"
    )

    rotted = sorted(set(INTENTIONALLY_UNWIRED) & (set(dead) ^ set(INTENTIONALLY_UNWIRED)))
    # A frozen entry that is now reachable means the list is stale.
    reachable = sorted(set(INTENTIONALLY_UNWIRED) - set(dead))
    assert not reachable, (
        "these methods are in INTENTIONALLY_UNWIRED but now have a caller; remove "
        f"them from the freeze list so it keeps describing reality: {reachable}"
    )
    assert not rotted, f"freeze-list bookkeeping is inconsistent: {rotted}"


def test_every_launch_call_site_strips_launcher_owned_params():
    """The launch body must not name a port, or `instance_port_start` is dead.

    Bug report 2026-12-03: *"锁定 8080 端口，实际端口修改无法生效"* — the user set
    `instance_port_start: 8081` in `config.json`, and the editor's command preview
    still showed `--port 8080`. There was also no field to change it: `port` is
    `scope: service`, so the launch editor never renders it.

    Mechanism:

        GET /api/params/defaults → {port: 8080, host: '127.0.0.1', …}
        editor seeds `values` from that dict
        launch() sent `{...values}` as the body
        start_instance: `port != 0` means "caller named a port"
                        → `find_available_port()` skipped → `instance_port_start` unused

    **This is a source-level assertion on purpose.** A unit test on
    `withoutLauncherOwnedKeys` passes whether or not any call site uses it — the
    first version of this fix had exactly that hole (the helper was tested, the
    call site was reverted, and the suite stayed green). The property under test is
    "the call site applies the filter", so it has to read the call site.
    """
    page = (UI_SRC / "features" / "params" / "ParamsPage.tsx").read_text(encoding="utf-8")
    models = (UI_SRC / "features" / "models" / "ModelsPage.tsx").read_text(encoding="utf-8")

    # Every launch call site feeds a `body` that must have been filtered.
    # The call is `instancesApi.create({ params: body })`, so checking the
    # expression there would only ever see the variable name; the property lives
    # one line up, in the `const body = …` that produces it.
    for name, source in (("ParamsPage", page), ("ModelsPage", models)):
        assert "instancesApi.create(" in source, f"{name} no longer launches instances"
        definitions = re.findall(
            r"const body\s*=\s*(\{[^;]*?\});", source, re.S
        )
        assert definitions, (
            f"{name}: could not find a `const body = {{…}}` launch payload; if the "
            "shape changed, update this gate rather than deleting it"
        )
        for definition in definitions:
            assert "withoutLauncherOwnedKeys" in definition, (
                f"{name} builds its launch body without `withoutLauncherOwnedKeys`, so "
                "it carries `port: 8080` from the schema defaults and "
                f"`instance_port_start` is never consulted:\n{definition.strip()[:200]}"
            )

    # And the helper has to exist with the keys that matter.
    deps = (UI_SRC / "features" / "params" / "dependencies.ts").read_text(encoding="utf-8")
    for key in ("'port'", "'host'", "'api_key'", "'cors_origins'", "'log_file'"):
        assert key in deps, f"LAUNCHER_OWNED_KEYS is missing {key}"

    # ------------------------------------------------------------------
    # The **preview** call site is a second launch-shaped body.
    #
    # It used to post `{...values}`, so the preview showed `--port 8080` while
    # the launch body stripped it — the exact "preview is not what runs" bug.
    # The assertion is on the call site, next to `paramsApi.buildCommand`, not on
    # the helper, for the same reason as above.
    # ------------------------------------------------------------------
    preview_calls = list(re.finditer(r"paramsApi\.buildCommand\(", page))
    assert preview_calls, (
        "ParamsPage no longer previews the command; update this gate rather than "
        "deleting it"
    )
    for match in preview_calls:
        window = page[max(0, match.start() - 1200) : match.start() + 200]
        assert "withoutLauncherOwnedKeys" in window, (
            "the command preview builds its body without `withoutLauncherOwnedKeys`, "
            "so it can show a `--port`/`--host` the launch request will not send:\n"
            f"{window.strip()[-600:]}"
        )

    # An explicit port override is only reachable through the helper's `keep`
    # option, and only `port` may be kept. This is what keeps "advanced override"
    # from becoming a back door for `host` or `api_key`.
    keeps = re.findall(r"keep:\s*\[([^\]]*)\]", page)
    assert keeps, (
        "the advanced port override must go through "
        "`withoutLauncherOwnedKeys(values, { keep: ['port'] })`"
    )
    for value in keeps:
        assert value.replace('"', "'").strip() == "'port'", (
            "only `port` may be kept as a single-launch override; keeping anything "
            f"else widens the listener identity: keep: [{value}]"
        )
    assert re.search(r"const remembered\s*=\s*withoutLauncherOwnedKeys\(\s*values\s*\)", page), (
        "the per-model remembered payload must not keep any launcher-owned key "
        "(`PUT /api/models/defaults` refuses them)"
    )
    assert "options?: { keep?: readonly string[] }" in deps, (
        "the `keep` option must be an explicit allow-list on the helper"
    )


def test_the_launch_handoff_carries_the_created_instance_and_seeds_the_list():
    """The chat page must bind to the instance a launch just returned.

    Bug report: *"启动后不自动选中模型与地址"* — the user launched a model and the
    chat page selected a different instance (or none), so the model and endpoint
    looked "lost". Three mechanisms combined:

    * the launch sites handed over only an id, which cannot supply a model path
      while the chat page's instance list is still the pre-launch cache;
    * `ParamsPage` invalidated `['chats']` but not `['chat', 'instances']`, and the
      instances query has a ~1.5 s `staleTime`, so mounting the chat page could
      serve the old list without refetching;
    * `ModelsPage` did not touch the instance list at all;
    * `ChatPage` only preferred the handoff id when the list already contained it,
      so a stale conversation binding (or `instanceList[0]`) won the race.

    Like the launcher-owned-keys gate above, this asserts **the call sites**, not the
    pure selector: `ui/tests/instanceSelection.test.ts` covers the precedence rules,
    and these lines are what make the data those rules need actually available.
    """
    params_page = (UI_SRC / "features" / "params" / "ParamsPage.tsx").read_text(
        encoding="utf-8"
    )
    models_page = (UI_SRC / "features" / "models" / "ModelsPage.tsx").read_text(
        encoding="utf-8"
    )
    chat_page = (UI_SRC / "features" / "chat" / "ChatPage.tsx").read_text(
        encoding="utf-8"
    )

    for name, source in (("ParamsPage", params_page), ("ModelsPage", models_page)):
        assert "requestChatInstance(instance)" in source, (
            f"{name} passes only an instance id to the chat handoff; the whole "
            "create response is needed so the chat page can show the model/address "
            "before the instance list refreshes"
        )
        assert "rememberLaunchedInstance(client, instance)" in source, (
            f"{name} does not seed the chat-instance query with the launch "
            "response; a pre-launch cached list can then win the race and the new "
            "instance is never selected"
        )

    assert "selectChatInstance(" in chat_page, (
        "ChatPage must resolve its instance through `selectChatInstance`, which "
        "lets a launch target outrank a stale conversation binding while the list "
        "catches up"
    )
    assert "chatInstanceId" not in chat_page, (
        "ChatPage still reads the removed id-only handoff slot; the slot now "
        "carries the launch response"
    )
    assert "state.takeChatInstance()" not in chat_page, (
        "the chat handoff must be consumed in an effect, never during render: "
        "StrictMode renders twice and the first pass would clear the slot the "
        "second pass needs"
    )
    assert "takeChatInstance()" in chat_page, (
        "ChatPage never consumes the chat handoff, so a launch would be applied "
        "again on every mount"
    )


def test_browser_specs_do_not_pick_the_last_match_of_an_accessible_name():
    """`.last()` on an accessible-name locator guesses which control you meant.

    2026-11-30, CI-only failure: `scheduled-and-projects.spec.ts` created its fixture
    conversation with

        getByRole('button', { name: /新建对话|New chat/i }).last()

    In the **empty** state that name matches four buttons (measured with real
    geometry): the sidebar destination, its row menu, the conversation list's "+",
    and the empty-state call-to-action. `.last()` picked the CTA because of where it
    sat vertically, and on CI the click landed before layout settled — 24 polls, zero
    rows. The fix was a `data-testid` on the list's "+" (`conversation-new`).

    **Scope: `.last()` only.** `.first()` is deliberately allowed — it is how the
    suite already handles genuinely-unique names (`notes.txt`, a timestamped sample,
    the single resize separator), and banning it would mean rewriting nine call sites
    that work. `.last()` is the dangerous one here: it selects by *position among
    matches*, so adding an unrelated control with the same name silently changes what
    the test clicks, and nothing about the line looks wrong.

    Comments are stripped first: the explanation above quotes the banned pattern.
    """
    spec_dir = REPO_ROOT / "ui" / "tests" / "browser"
    offenders: list[str] = []
    for path in sorted(spec_dir.glob("*.spec.ts")):
        text = path.read_text(encoding="utf-8")
        code = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
        code = re.sub(r"^\s*//.*$", "", code, flags=re.M)
        # Flatten so a call split across lines is still seen as one expression.
        flat = re.sub(r"\s+", " ", code)
        for match in re.finditer(r"getByRole\(([^()]*)\)\s*\.\s*last\(", flat):
            if "name:" in match.group(1):
                offenders.append(path.name)
    assert not offenders, (
        "these specs select by accessible name plus `.last()`, which clicks whatever "
        "happens to be last among the matches; give the control a data-testid instead: "
        f"{sorted(set(offenders))}"
    )


def test_project_creation_has_exactly_one_entry_point():
    """Projects are their own section; conversations are not where you make them.

    Reported 2026-11-30: *"项目区虽然独立规划出，但是仍然可以通过对话进行项目新建等，
    等于不完全独立规划出"*. The `⋯` conversation menu had a "新建项目" item between
    "import" and two purge actions — three levels down, next to destructive commands —
    which made the Projects section read as a display rather than as the place
    projects are managed.

    This pins the structure so it cannot quietly come back: the creation control is
    `project-create-open` in the Projects header, and the conversation menu does not
    offer creation at all. Moving an *existing* conversation into a project stays on
    the row — that is where the conversation lives.
    """
    chat_list = (UI_SRC / "features" / "chat" / "ChatSidebarList.tsx").read_text(
        encoding="utf-8"
    )

    assert 'data-testid="project-create-open"' in chat_list, (
        "the Projects section lost its always-visible create control"
    )

    marker = 'data-testid="conversation-menu"'
    assert marker in chat_list, "the conversation menu marker moved; update this scan"
    # The menu's items are rendered inside the popup that the trigger opens. Slice
    # from the trigger to the closing tag of that popup: `role="menu"` opens it and
    # the popup is the only `role="menu"` in this file, so the next occurrence of the
    # list's closing sequence is its end. A fixed heading name is not a usable
    # boundary — the section headings wrap *around* this block, not just after it
    # (the first version of this scan assumed otherwise and failed loudly, which is
    # the behaviour a vacuous scan would not have had).
    tail = chat_list.split(marker, 1)[1]
    popup_start = tail.find('role="menu"')
    assert popup_start != -1, "the conversation menu popup marker moved"
    popup_end = tail.find("</div>", popup_start)
    assert popup_end != -1, "could not find the end of the conversation menu popup"
    menu_block = tail[popup_start:popup_end]
    assert "role=\"menuitem\"" in menu_block, (
        "the sliced block contains no menu items; the scan is not seeing the real "
        "menu and would pass vacuously"
    )
    assert "chat.projectCreate" not in menu_block, (
        "the conversation ⋯ menu offers project creation again; that control belongs "
        "to the Projects section only (one action, one entry point)"
    )

    assert "chat.projectAssign" in chat_list, (
        "the per-conversation project selector disappeared; existing conversations "
        "can no longer be moved into a project"
    )


def test_agent_mode_prompt_library_and_tool_folder_bar_are_gone():
    """Three dead surfaces removed on 2026-11-30, asserted in both directions.

    Each had the same defect shape — a control that promised something the code did
    not do — so each is pinned by "the old marker is gone" **and** "the capability it
    claimed to own still exists somewhere real". A one-directional gate cannot tell
    "cleaned up" from "deleted the feature".

    1. **Agent mode.** `chatToolDeclarations` stopped reading `params.agent_mode`
       when the project model landed, so the checkbox did nothing while its label
       promised write/command access. The capability is the authorized folder.
    2. **Prompt library.** A reusable-text store nobody asked for, occupying a
       permanent strip under every transcript. Removed at every layer.
    3. **The tool-folder bar.** A full-width strip repeating the same sentence in
       every conversation ("云里雾里"). The folder picker moved into the tools pill,
       next to the tools it enables.

    The inspector's integrations half (including its own tool-root input) was
    removed on 2026-12-29 as well: tool selection lives only in the composer
    pills, so the folder authorization exists in exactly one control.
    """
    def read(relative: str) -> str:
        return (UI_SRC / relative).read_text(encoding="utf-8")

    # Comments are stripped before the token scans: prose that *explains why a
    # control was removed* must not be mistaken for the control being back. The
    # first version of this gate matched raw text and failed on its own explanation,
    # which is the same trap §2.49's config-key gate already records.
    code_only = "".join(
        _strip_comments(path.read_text(encoding="utf-8", errors="ignore"))
        for path in _ui_sources()
    )

    # 1. agent_mode: no control anywhere, and the capability lives in the folder.
    for token in ("params.agent_mode", "agentModeEnabled", "params.agentMode"):
        assert token not in code_only, (
            f"{token!r} still appears in UI code; that switch was removed because no "
            "code path consumes it"
        )
    assert "agent_mode" not in _read_chat_param_writes(), (
        "a control still writes the agent_mode conversation param"
    )
    inspector = read("features/chat/ChatInspector.tsx")
    assert "chat.toolRoot" not in inspector, (
        "the inspector tool-root input was removed together with the integrations "
        "view; the capability lives in the composer tools pill"
    )

    # 2. prompt library: no client, no dialog, no i18n entry.
    assert "promptsApi" not in code_only, "promptsApi still exists after the removal"
    assert "PromptLibraryDialog" not in code_only, "the prompt dialog is still referenced"
    assert "chat.prompts" not in code_only, (
        "a chat.prompts translate() call survived; the library was deleted"
    )

    # 3. tool-folder bar: gone as a surface, present as a pill control.
    assert "ToolFolderBar" not in code_only, "the tool-folder bar is back"
    assert "tool-folder-bar" not in code_only, "the tool-folder bar test id is back"
    pills = read("components/chat/ComposerPills.tsx")
    assert 'data-testid="pill-tool-root"' in pills, (
        "the authorized-folder control vanished from the tools pill; the bar was "
        "removed, but the capability must still be reachable"
    )
    assert "onChooseToolRoot" in pills and "onClearToolRoot" in pills, (
        "the pill cannot authorize or revoke a folder any more"
    )


def _read_chat_param_writes() -> str:
    """The object keys `patchParams`/`patch(...)` are called with, as one string.

    A narrower scan than "does the file mention agent_mode": writing the param is
    the thing that would resurrect the dead switch, and a comment saying it is gone
    is not.
    """
    import re as _re

    found: list[str] = []
    for path in _ui_sources():
        source = _strip_comments(path.read_text(encoding="utf-8", errors="ignore"))
        for match in _re.finditer(r"patchParams\(\{([^}]*)\}", source):
            found.append(match.group(1))
    return " ".join(found)


def test_removed_channels_have_no_backend_route():
    """The other half of a removal: the store and the router must be gone too.

    Leaving `chat_store.create_prompt` alive next to a deleted route is exactly how
    a repository becomes "a feature museum" (§2.49) — the tests keep passing, the
    code keeps being maintained, and nobody can reach it.
    """
    import sys
    from pathlib import Path as _Path

    backend_dir = _Path(__file__).resolve().parents[1]
    if str(backend_dir) not in sys.path:
        sys.path.insert(0, str(backend_dir))
    from core import chat_store

    for name in ("list_prompts", "create_prompt", "update_prompt", "delete_prompt"):
        assert not hasattr(chat_store, name), f"chat_store.{name} survived the removal"

    assert "agent_mode" not in chat_store.PARAM_KEYS, (
        "agent_mode is back in the params allow-list although nothing reads it"
    )

    routes = (backend_dir / "api" / "__init__.py").read_text(encoding="utf-8")
    assert '"prompts"' not in routes, "the prompts router is registered again"
    assert not (backend_dir / "api" / "prompts.py").exists(), "backend/api/prompts.py is back"


def test_the_conversation_detail_load_checks_its_request_generation():
    """AGENTS §2.22 requires a generation check on "last response wins" loads.

    The rule named `createRequestGate` for two releases while **the function did not
    exist**, so `ChatPage.loadConversation` had no guard at all: clicking conversation
    A then B could display A's transcript under B's title (audit M20). A race like
    that only shows up on a slow backend, which is why the browser suite never saw it.

    This asserts the **call**, not the import. Importing a helper and never invoking
    it is the exact shape of a dead-code "fix": the file mentions the mechanism, the
    behaviour is unchanged, and a naive source scan goes green.
    """
    page = (UI_SRC / "features" / "chat" / "ChatPage.tsx").read_text(encoding="utf-8")
    code = _strip_comments(page)

    assert "createRequestGate()" in code, (
        "ChatPage no longer creates a request gate; the detail load can be overwritten "
        "by a slow response for a previously selected conversation"
    )
    assert "isCurrent(" in code, (
        "ChatPage creates a gate but never checks a ticket; a gate nobody consults "
        "protects nothing"
    )

    # The check must sit after the await, inside the detail load. Finding `isCurrent`
    # somewhere else in the file (another caller) must not satisfy this.
    load_start = code.index("const loadConversation")
    load_end = code.index("useEffect(", load_start)
    load_body = code[load_start:load_end]
    assert "await chatsApi.detail" in load_body, (
        "the detail load moved; update this scan rather than deleting the assertion"
    )
    await_at = load_body.index("await chatsApi.detail")
    after_await = load_body[await_at:]
    # **Between the await and the first successful state write.** Checking only "some
    # isCurrent appears after the await" is too weak: the catch/finally branches also
    # contain one, so deleting the guard from the success path (the one that matters —
    # it is what would write A's messages under B's title) left the test green. This
    # asserts the guard sits immediately before `setMessages`, which is the first
    # write of the loaded transcript.
    set_messages_at = after_await.index("setMessages(")
    guard_region = after_await[:set_messages_at]
    assert "isCurrent(" in guard_region, (
        "the success path writes the transcript without checking its ticket; that is "
        "exactly how a slow load lands in the wrong conversation"
    )

    # The gate itself has to exist and be unit-tested: this is the file the rule has
    # been pointing at since it was written.
    assert (UI_SRC / "lib" / "requestGate.ts").is_file(), "createRequestGate is missing"
    assert (REPO_ROOT / "ui" / "tests" / "requestGate.test.ts").is_file(), (
        "the request gate has no unit test"
    )


def test_the_pi_integration_is_gone_from_every_layer():
    """pi was removed as a whole on 2026-12-08 — no surface, no backend, no config.

    History, because each stage had a different reason and the next reader will ask:

    1. 2026-12-06: pi was *marked* deprecated but kept, and this test asserted the
       marking plus a checklist of the three behaviours the native loop lacked.
    2. 2026-12-07: the panel stopped being mounted (two Agent runtimes in one pane),
       so only the frontend surface was asserted absent while the backend stayed.
    3. 2026-12-08: the backend went too. `pi_enabled` had become a switch that wrote
       to `config.json` and changed nothing, ten `/api/agent/pi/*` routes had zero
       callers in `ui/src`, and the shutdown hook was the only remaining consumer.

    The direction of this test is now the opposite of what it asserted at stage 2:
    it used to require AGENTS.md to *name* the checklist; it now requires the whole
    integration to be absent, because the checklist's precondition (a deliverable
    capability) no longer applies once the code is gone.
    """
    page = (UI_SRC / "features" / "chat" / "ChatPage.tsx").read_text(encoding="utf-8")
    # Match the *code*, not the word: ChatPage's comment explains what was removed
    # (and must, or the next reader re-adds it), so a bare substring check would fail
    # on a correct file — the same trap this repo hit twice already.
    assert "import { PiSessionPanel }" not in page, (
        "the pi panel is imported again; that puts a second transcript with a "
        "different runtime into the same pane"
    )
    assert "<PiSessionPanel" not in page, "the pi panel is rendered again"
    assert "config.data?.pi_enabled" not in page, (
        "ChatPage branches on pi_enabled; nothing should read a removed integration"
    )

    sheet = (UI_SRC / "features" / "settings" / "SettingsSheet.tsx").read_text(
        encoding="utf-8"
    )
    assert "PiTab" not in sheet, "the pi settings tab is back"
    assert "'pi'" not in sheet, "the pi tab id is still in the settings tab union"

    # Backend: the modules, the routes, the shutdown hook and the config keys.
    backend = REPO_ROOT / "backend"
    for gone in ("core/agent_pi_service.py", "core/agent_pi_protocol.py"):
        assert not (backend / gone).exists(), (
            f"{gone} still exists; the pi integration was removed as a whole"
        )

    agent_source = (backend / "api" / "agent.py").read_text(encoding="utf-8")
    assert "/api/agent/pi/" not in agent_source, (
        "a /api/agent/pi route is registered again; nothing in ui/src calls it"
    )

    lifecycle = (backend / "api" / "lifecycle.py").read_text(encoding="utf-8")
    assert "agent_pi_service" not in lifecycle, (
        "the shutdown hook still imports the removed pi service"
    )

    config_source = (backend / "config.py").read_text(encoding="utf-8")
    assert '"pi_enabled"' not in config_source, (
        "pi_enabled is back in DEFAULT_CONFIG; it was a switch with no reader"
    )
    for key in ("pi_executable_path", "pi_agent_dir", "pi_tools",
                "pi_max_sessions", "pi_restart_limit"):
        assert f'"{key}"' not in config_source, f"{key} is back in the config"

    # AGENTS.md must still record *why* the second runtime is gone, or the next
    # agent re-proposes it. But the assertion has to name the **shape of the
    # decision**, not a phrasing: the previous version required the literal string
    # "pi 集成已整条移除", which asserted that pi's *capability* had been removed —
    # the opposite of what happened. Nine capabilities were internalised into the
    # native loop on 2026-12-06 (see CHANGELOG); what was deleted is the duplicate
    # runtime, because two Agent runtimes in one pane produce two failure modes and
    # no way to tell which one answered.
    #
    # So: assert the rule (one runtime per pane) and assert that AGENTS points a
    # reader at the capability comparison, which is where the real detail lives.
    # AGENTS.md is internal and absent from the public mirror; the code
    # assertions before and after this block still run there.
    agents_path = REPO_ROOT / "AGENTS.md"
    if agents_path.is_file():
        agents = agents_path.read_text(encoding="utf-8")
        assert "同一窗格只能有一个 Agent 运行时" in agents, (
            "AGENTS.md no longer states the one-runtime-per-pane rule; the next agent "
            "will read a removed integration as a removed capability and rebuild it"
        )
        assert "CHANGELOG.md" in agents, (
            "AGENTS.md stopped pointing at the changelog entry that carries the "
            "nine-capability comparison; without it the deletion has no rationale"
        )

    # **The client surface too.** The first version of this test checked
    # ChatPage/SettingsSheet and the backend but not `lib/agent/client.ts`, where
    # `followPiSession` (a builder for a route that no longer exists) and seven
    # `Pi*` types survived with zero callers. `test_every_client_method_has_a_caller`
    # could not see them: it only walks `export const XxxApi = {…}` namespaces and a
    # bare `export function` is outside its scope.
    client = (UI_SRC / "lib" / "agent" / "client.ts").read_text(encoding="utf-8")
    for gone in ("followPiSession", "PiEnvironment", "PiSessionSnapshot",
                 "PiProvisionResult", "StartPiSessionInput", "PiPromptInput"):
        assert gone not in client, (
            f"{gone} is back in lib/agent/client.ts; the pi integration was removed "
            "end to end, so this is a client for a 404"
        )
    api_barrel = (UI_SRC / "lib" / "api" / "index.ts").read_text(encoding="utf-8")
    assert "from '@/lib/agent/client'" not in api_barrel, (
        "the API barrel still re-exports pi types from the agent client"
    )


def test_a_project_conversation_takes_the_agent_path_and_an_ungrouped_one_does_not():
    """Every conversation uses ONE engine: a server-side run (§2.75 / Stage B).

    The old split (`runsAsAgent` choosing between `startProjectRun` and a browser
    `streamTurn` loop) meant plain chats had different tool policy, different
    approvals and no server loop. Now all chats call `startProjectRun`, which
    reaches `agentApi.start` (`/api/agent/runs`), with `root` defaulting to `""`
    when no folder is authorized. The browser must not retain a parallel loop.

    Asserted in both directions:
    - the browser hands the user message to the backend as `userMessage` so the
      server is the single writer (a failed start never leaves an orphan row);
    - no `runsAsAgent` / `streamTurn` / `useChatStream` branch survives.
    """
    project_run = (UI_SRC / "features" / "chat" / "projectRun.ts").read_text(encoding="utf-8")
    assert "runsAsAgent" not in _strip_comments(project_run), (
        "the old project-vs-chat mode predicate is back in code"
    )

    page = (UI_SRC / "features" / "chat" / "ChatPage.tsx").read_text(encoding="utf-8")
    code_only = _strip_comments(page)
    for dead in ("runsAsAgent", "streamTurn", "useChatStream"):
        assert dead not in code_only, f"{dead} still appears in ChatPage; two engines again"

    start_at = code_only.index("const startProjectRun = useCallback(")
    assert "agentApi.start(" in code_only[start_at:start_at + 3000], (
        "startProjectRun must call agentApi.start (/api/agent/runs)"
    )
    send_at = code_only.index("const send = useCallback(")
    send_block = code_only[send_at:]
    run_at = send_block.index("startProjectRun(conversationId")
    assert "userMessage" in send_block, (
        "send must pass the user message through to startProjectRun"
    )
    assert run_at > 0
    assert "chatsApi.appendMessage(conversationId" not in send_block, (
        "the user turn is persisted by the backend inside POST /api/agent/runs; "
        "pre-persisting it here leaves an orphan row when the run cannot start"
    )


def test_the_capabilities_users_asked_for_are_reachable_from_the_sidebar():
    """Three things existed but had no way in; acceptance reported each as missing.

    Measured 2026-12-05 on a deployed build, quoted from the acceptance notes:

    - "左侧侧栏的知识库功能键丢失，只能通过设置页面才能回到知识库管理界面"
    - "左侧侧栏应补充语音模型对话的进入窗口"
    - "聊天框应添加如 Unsloth Studio 的语音输入功能键"

    None of these was a missing implementation. `KnowledgePage.tsx` existed and was
    routable; the Voice settings tab existed; the microphone existed but **rendered
    only when a speech engine was configured**, so on a fresh install it was absent
    and the user concluded the feature did not exist. A capability nobody can find is
    a capability that does not exist — and every unit test passed while it was
    unreachable, because none of them asked "can the user get here?".

    This asserts the three entry points, in the direction that can rot.
    """
    navigation = (UI_SRC / "app" / "navigation.ts").read_text(encoding="utf-8")
    assert "'knowledge'" in navigation, (
        "the sidebar model no longer lists knowledge; the page exists but is "
        "reachable only through Settings, which is how it was reported as missing"
    )

    sidebar = (UI_SRC / "app" / "Sidebar.tsx").read_text(encoding="utf-8")
    # 2026-12-07：语音整条移除，所以侧栏的语音入口与麦克风也必须消失。
    # 反向断言在这里同样重要：留着入口等于给用户一个点开就空的分区。
    assert 'data-testid="nav-voice"' not in sidebar, (
        "the sidebar still has a voice entry, but the Voice tab was removed"
    )
    assert "openSettings('voice')" not in sidebar

    composer = (UI_SRC / "components" / "chat" / "Composer.tsx").read_text(encoding="utf-8")
    assert 'data-testid="composer-mic"' not in composer, (
        "the composer still renders a microphone; speech input no longer exists"
    )
    # 注：Composer 里保留了一句说明"麦克风与 onRequestSpeechSetup 引导一起消失"，
    # 所以断言要落在**代码形态**上（属性/测试 id），不能匹配那个词本身。
    assert "onRequestSpeechSetup={" not in composer
    assert "onToggleDictation={" not in composer


def test_the_multi_engine_channel_is_gone_from_every_layer():
    """2026-12-07 产品收窄：只做 llama.cpp，多引擎通道整体移除。

    这条是**反向**断言，且刻意逐层检查。"删掉一个能力"最容易发生的形态是只删
    界面：设置页的引擎区不见了，但 `POST /api/engines/*` 还在、`engines.json`
    还在被读、会话里还留着一个永远不会被使用的 `engine_id` 列。那时用户看不到
    入口，却会在日志与备份里看到这套正在腐烂的东西。

    正反两侧都断言，是因为只测"删掉了"分不清"入口消失了"和"整个能力没了"：
    llama.cpp 的路径（`runtimes` + `ProcessManager`）必须仍然存在。
    """
    backend = REPO_ROOT / "backend"
    for gone in (
        "core/engine_registry.py",
        "core/engine_client.py",
        "core/tts_service.py",
        "api/engines.py",
        "api/tts.py",
    ):
        assert not (backend / gone).exists(), (
            f"{gone} still exists; the multi-engine / voice channel was supposed to be "
            "removed as a whole, not just hidden from the UI"
        )
    for gone in (
        "features/settings/tabs/VoiceTab.tsx",
        "features/settings/tabs/SystemTabEngines.tsx",
        "features/chat/useSpeechInput.ts",
        "features/chat/useSpeechOutput.ts",
    ):
        assert not (UI_SRC / gone).exists(), f"{gone} still exists"

    # The routes themselves must be unregistered, not merely unreferenced.
    main_source = (backend / "main.py").read_text(encoding="utf-8")
    for router in ("engines_api", "tts_api"):
        assert router not in main_source, (
            f"{router} is still mounted; a live /api/engines or /api/speech route "
            "behind no UI is dead surface that will rot"
        )

    # And the capability that stayed must still be wired: llama.cpp instances.
    assert "instances_api.router" in main_source
    assert (backend / "core" / "runtime_registry.py").exists()
    assert (backend / "core" / "process_manager.py").exists()

    # **Residue, not just deleted files.** The checks above catch a module or a
    # router that came back. They said nothing about the places where the removed
    # channel survived as *data*: a per-conversation `engine_id`, a request body
    # field, or a URL builder that would 404. Measured 2026-12-08: all three were
    # still present after the "removal", and each was a different kind of damage —
    # `engine_id` could be written into `params_json` and would survive exports and
    # backups as a binding no code reads; the `ChatTarget` engine branch built a
    # URL for a route that no longer exists, so the failure would read as "the model
    # is down".
    #
    # **Scan stripped code, not raw text.** The docstrings in this repo explain what
    # was removed (and must, or the next reader re-adds it), so a substring check on
    # the raw file fails on a correct implementation — the same trap this project hit
    # twice already (§2.37, §2.50).
    def _code(source: str) -> str:
        # **Reuse `_strip_comments`, which is the string-aware-ish version.**
        #
        # The local first version here was `re.sub(r"//[^\n]*", "", source)`, and
        # it deleted the rest of *any* line containing `//` — including inside a
        # string literal. Measured 2026-12-08:
        #
        #     const base = "http://127.0.0.1:8080"; body.engine_id = 1;
        #     -> 'const base = "http:\n'      (engine_id invisible)
        #
        # Since the removed code WAS a URL builder for a loopback backend, the most
        # natural re-introduction (`'http://127.0.0.1:' + port + '/api/engines/'`)
        # was exactly the shape the stripper ate. `_strip_comments` guards the
        # scheme with `(?<![:"'])` so `://` survives.
        return _strip_comments(source)

    store_source = (backend / "core" / "chat_store.py").read_text(encoding="utf-8")
    assert '"engine_id",' not in store_source, (
        "engine_id is back in chat_store's PARAM_KEYS; a client can persist a "
        "binding no code reads, and it will ride along in exports"
    )

    api_code = _code((UI_SRC / "lib" / "api" / "index.ts").read_text(encoding="utf-8"))
    # Both spellings: the absolute form and the bare path. A builder split across
    # a base URL and a path (`base + '/api/engines/'`) is exactly how the removed
    # code looked, and checking only the absolute one leaves the short form as a
    # way back in.
    assert "/api/engines/" not in api_code, (
        "the frontend builds an /api/engines URL again; that route is gone, so the "
        "call fails in a way that looks like the model died"
    )
    assert "api/engines/" not in api_code.replace("/api/engines/", ""), (
        "the frontend references the removed engines path in another spelling"
    )
    assert "kind: 'engine'" not in api_code, "the engine variant of ChatTarget is back"

    agent_code = _code((UI_SRC / "lib" / "agent" / "client.ts").read_text(encoding="utf-8"))
    assert "engine_id" not in agent_code, (
        "the agent client still sends engine_id; /api/agent/runs accepts instance_id only"
    )
    assert "engineId" not in agent_code, (
        "StartRunInput still offers an engineId the route cannot honour"
    )


def test_the_all_wallpaper_scope_cannot_hide_the_picture_in_a_conversation():
    """`wallpaper_scope: "all"` + conversation visibility 0 is a contradiction.

    This is where the two halves meet: the backend default/migration and the
    renderer's multiplication. A test on either side alone can pass while the pair is
    still broken — the default was `0` while `App.tsx` correctly applied `min(...)`,
    and the result was "the wallpaper disappears when I open a chat".

    Both directions are asserted so neither half can drift back.
    """
    import config as backend_config

    default = backend_config.DEFAULT_CONFIG
    assert default["wallpaper_conversation_visibility"] > 0, (
        "the shipped default is 0 again; paired with scope=all that paints nothing "
        "on the chat page, which is where every conversation happens"
    )
    assert default["wallpaper_scope"] == "all"

    app = (UI_SRC / "app" / "App.tsx").read_text(encoding="utf-8")
    # The scope decision must come before the conversation alpha, or a scope filter
    # could be defeated by the multiplication (or vice versa).
    assert app.index("scopeShowsPicture") < app.index("const effective"), (
        "the scope filter and the conversation alpha are in the wrong order"
    )
    assert "Math.min(visibility, Number.isFinite(conversationVisibility)" in app, (
        "the conversation alpha must stay a min() of the two, not a replacement"
    )


def test_an_agent_reply_reaches_the_transcript_not_just_the_live_buffer():
    """A finished run turn must be appended to `messages`, not only to `runLive`.

    2026-12-06 user report: "in a project conversation the reply disappears; leave
    and come back and it is there, ask again and it disappears again."

    The mechanism was exactly that shape. `onAssistant` wrote the text into the
    `runLive` buffer, and `onEnd` then cleared that buffer — so the bubble existed
    only while the run was live. `loadConversation` re-read the row the loop had
    persisted, which is why navigating away and back "restored" it: the data was
    never lost, the render path dropped it.

    The assertion is on the **call site**: `onAssistant` must call `setMessages`
    with an `assistant` role. Merely mentioning `setMessages` elsewhere in the file
    is not enough (AGENTS §2.22/§2.59 — a gate that greps for a symbol can pass on
    dead code).
    """
    page = (UI_SRC / "features" / "chat" / "ChatPage.tsx").read_text(encoding="utf-8")
    start = page.index("onAssistant: (content, reasoning, toolCalls) => {")
    end = page.index("onApprovalRequested:", start)
    body = page[start:end]
    assert "setMessages" in body, (
        "onAssistant does not append the finished turn to `messages`; the reply will "
        "vanish when onEnd clears runLive"
    )
    assert "role: 'assistant'" in body, (
        "onAssistant must append an assistant row to the transcript"
    )
    # And the buffer must be cleared so the streamed copy is not rendered twice.
    assert "setRunLive({ content: '', reasoning: '' })" in body, (
        "the live buffer must be cleared after the row is appended, or the reply "
        "renders twice"
    )


def test_the_speech_config_keys_are_gone_from_the_config_and_the_client():
    """语音全关（2026-12-26）：配置层与 API 客户端都不得残留任何语音契约。

    `speech_*`（外部引擎）、`tts_*`（2.3.1 原生 `/tts`）、`voiceApi` 均不得再出现在
    默认配置与前端客户端里；否则 `GET /api/system/config` 回传这些键、TS 类型声明
    它们，用户看到的却是没有实现的开关——正是 §2.41 禁的"有开关、无实现"。
    """
    config_source = (REPO_ROOT / "backend" / "config.py").read_text(encoding="utf-8")
    for stale in (
        '"speech_engine_id"', '"speech_tts_enabled"', '"speech_language"',
        '"tts_gpt_sovits_root"', '"tts_model_path"', '"tts_mmproj_path"',
        '"tts_lang"', '"tts_speed"', '"tts_voice"',
    ):
        assert stale not in config_source, (
            f"{stale} is still a config key; all voice features are shelved"
        )

    types_source = (UI_SRC / "lib" / "api" / "types.ts").read_text(encoding="utf-8")
    for stale in ("tts_model_path", "tts_mmproj_path", "tts_lang", "tts_speed", "tts_voice"):
        assert stale not in types_source, f"{stale} still declared in TS AppConfig"

    client = (UI_SRC / "lib" / "api" / "index.ts").read_text(encoding="utf-8")
    for stale in ("speechApi", "ttsApi", "enginesApi", "voiceApi", "'/api/voice", "`/api/voice"):
        assert stale not in client, (
            f"{stale} is still exported or called by the API client; voice is shelved"
        )


def test_voice_synthesis_and_realtime_are_shelved_across_every_layer():
    """2026-12-26 用户决定「语音全关」：语音文件、路由挂载、入口与按钮链全部撤净。

    不是把入口藏起来留下能打的 API：无前端入口的语音后端会腐烂，且继续保留
    TTS 模型参数会诱导后续维护者以为语音仍受支持。
    """
    for gone in (
        "api/voice.py",
        "api/realtime.py",
        "core/llama_tts.py",
        "core/realtime_proxy.py",
        "core/realtime_probe.py",
    ):
        assert not (REPO_ROOT / "backend" / gone).exists(), f"{gone} must be removed"

    for gone in (
        "features/voice",
        "features/settings/tabs/SpeechTab.tsx",
        "features/chat/useReadAloud.ts",
    ):
        assert not (UI_SRC / gone).exists(), f"{gone} must be removed"

    import main

    route_paths = {getattr(r, "path", "") for r in main.app.routes}
    for path in list(route_paths):
        assert not path.startswith("/api/voice"), f"voice route still mounted: {path}"
        assert path != "/ws/realtime", "/ws/realtime still mounted"

    from api import gateway as gateway_api

    def _all_paths(routes):
        for route in routes:
            path = getattr(route, "path", "")
            if path:
                yield path
            yield from _all_paths(getattr(route, "routes", []) or [])

    gw_paths = set(_all_paths(gateway_api.create_gateway_app().routes))
    assert "/v1/audio/speech" not in gw_paths

    admin_source = (REPO_ROOT / "backend" / "api" / "api_server_admin.py").read_text(encoding="utf-8")
    assert "audio_speech" not in admin_source

    import config as backend_config

    stale_voice_keys = [
        key for key in backend_config.DEFAULT_CONFIG
        if key.startswith(("tts_", "speech_")) or key in {"voice_enabled", "realtime_enabled"}
    ]
    assert stale_voice_keys == [], f"voice config keys still present: {stale_voice_keys}"

    nav_source = (UI_SRC / "app" / "navigation.ts").read_text(encoding="utf-8")
    assert "id: 'voice'" not in nav_source and "id: \"voice\"" not in nav_source
    assert "'voice'" not in (UI_SRC / "lib" / "stores" / "ui.ts").read_text(encoding="utf-8").split("navOrder:", 1)[0]

    settings_source = (UI_SRC / "features" / "settings" / "SettingsSheet.tsx").read_text(encoding="utf-8")
    assert "SpeechTab" not in settings_source
    for source_path in (
        "features/chat/ChatPage.tsx",
        "features/chat/ChatThread.tsx",
        "components/chat/MessageRow.tsx",
    ):
        text = (UI_SRC / source_path).read_text(encoding="utf-8")
        assert "readAloud" not in text and "onSpeak" not in text and "message-speak" not in text


def test_saving_the_settings_form_registers_the_server_path_and_refreshes_the_list():
    """A saved `llama_server_path` must reach the Runtimes screen without a re-entry.

    2026-12-06 user report: "after entering the llama-server path in Settings →
    General, System & engines is out of sync and I have to register it again."

    The backend half is pinned in `test_api_integration` / `test_runtime_path_sync`
    (save registers the profile, `probe=False`). This is the frontend half: the
    save must invalidate the runtimes queries, or the Runtimes screen keeps its
    cached "no runtimes registered yet" and the user concludes they must register.
    """
    form = (UI_SRC / "features" / "settings" / "useConfigForm.tsx").read_text(
        encoding="utf-8"
    )
    assert "queryKey: ['runtimes']" in form, (
        "saving the config does not refresh the runtimes list; the Runtimes screen "
        "will still show the pre-save value"
    )
    assert "queryKey: ['runtimes', 'preferences']" in form, (
        "the default-runtime preference is not refreshed either"
    )
    assert "systemRuntimeRegistered" in form, (
        "nothing tells the user the path was registered (and that its build details "
        "await a probe), so 'Not probed' reads like a bug"
    )


def _ts_set_members(source: str, name: str) -> set[str] | None:
    """Members of `const NAME = new Set(['a', 'b'])`, or None if absent.

    Parsed rather than substring-matched: the earlier version asserted the literal
    line `const CONTRACT_TOOLS = new Set([`, which any reformat defeats, and it
    compared a hardcoded tuple instead of the two files' actual contents. Adding a
    member to the backend set only left the gate green (measured 2026-12-08).
    """
    match = re.search(
        rf"const\s+{re.escape(name)}\s*=\s*new\s+Set\(\s*\[(.*?)\]\s*\)", source, re.S
    )
    if match is None:
        return None
    return set(re.findall(r"['\"]([^'\"]+)['\"]", match.group(1)))


def _py_frozenset_members(source: str, name: str) -> set[str] | None:
    """Members of `NAME = frozenset({"a", "b"})`, or None if absent.

    Only the *assignment* is read, never the docstring: the previous version's
    `assert f'"{member}"' in backend` was satisfied by prose that mentions the
    tool name, which is not the same claim as "the set contains it".
    """
    match = re.search(
        rf"^{re.escape(name)}\s*(?::[^=\n]+)?=\s*frozenset\(\s*\{{(.*?)\}}\s*\)",
        source,
        re.M | re.S,
    )
    if match is None:
        return None
    return set(re.findall(r"['\"]([^'\"]+)['\"]", match.group(1)))


def test_the_approval_decision_is_the_same_on_both_sides():
    """The consent dial exists twice; the *sets* must match exactly, both ways.

    `backend/core/tool_permissions.py` is the authority and
    `ui/src/features/chat/permissions.ts` mirrors it so the chat page can decide
    whether to render an approval card. The catalogue test above keeps the tool
    *names* in sync; this keeps the *policy sets* in sync.

    Measured 2026-12-08: the backend's `CONTRACT_TOOLS` (`plan_write` must stop at
    `request`) had no counterpart in the mirror, so chat rendered no card while the
    server-side loop would have stopped.

    **Members are parsed, not matched as a literal line.** The first version
    asserted the exact line `if (CONTRACT_TOOLS.has(options.tool)) return level ===
    'request';` and a hardcoded `("plan_write",)`. Adding a second member to the
    backend set alone therefore stayed green — the same defect, one word away.
    Comparing the two *sets* closes that, and survives reformatting.
    """
    backend = (REPO_ROOT / "backend" / "core" / "tool_permissions.py").read_text(
        encoding="utf-8"
    )
    frontend = (UI_SRC / "features" / "chat" / "permissions.ts").read_text(
        encoding="utf-8"
    )

    for name in ("NETWORK_TOOLS", "CONTRACT_TOOLS"):
        backend_members = _py_frozenset_members(backend, name)
        frontend_members = _ts_set_members(frontend, name)
        assert backend_members is not None, f"{name} disappeared from tool_permissions.py"
        assert frontend_members is not None, (
            f"{name} has no mirror in features/chat/permissions.ts; the chat page "
            "will render the wrong approval cards"
        )
        assert backend_members == frontend_members, (
            f"{name} drifted: backend-only={sorted(backend_members - frontend_members)}, "
            f"frontend-only={sorted(frontend_members - backend_members)}"
        )

    # The contract branch must precede the read branch, or a tool that touches
    # nothing returns `false` before anyone consults it. Positional, not textual:
    # reformatting must not be able to satisfy this while behaviour changes.
    contract_at = frontend.find("CONTRACT_TOOLS.has(")
    read_at = frontend.find("if (!options.isWrite) return false;")
    assert contract_at != -1, "the frontend no longer consults CONTRACT_TOOLS"
    assert read_at != -1, "the read short-circuit is gone; this gate is stale"
    assert contract_at < read_at, (
        "the contract-tool check must run BEFORE `if (!options.isWrite) return "
        "false`, or plan_write never asks at `request`"
    )


def test_no_call_site_guesses_the_risk_level():
    """`requiresApproval` must receive the backend's risk, never a literal.

    This is the gate the previous version of this file lacked, and its absence is
    why a real defect survived a green suite: both chat call sites passed
    `risk: 'write'` unconditionally. Measured 2026-12-08 — the backend grades
    `run_command(["python","x.py"])` as **high** and `delegate` asks for it, while
    the page computed "no approval needed" and executed it, then showed the card as
    "auto-executed". A `delegate` user was promised "ask me about the risky ones"
    and got silence on exactly those.

    `risk: 'high'` is allowed as the **fail-closed** default for the auto-run loop,
    which runs before any server preview exists: an unclassified call must behave
    like a risky one. `'write'`, `'normal'` and `'command'` are refusals — they
    assert a classification the caller cannot know.

    Source-level because the defect lives at the call site, not in the pure
    function: `permissions.test.ts` already proves `requiresApproval` is correct,
    and it was correct the whole time.
    """
    allowed_literals = {"high"}
    offenders: list[str] = []
    for path in UI_SRC.rglob("*.tsx"):
        source = path.read_text(encoding="utf-8")
        for match in re.finditer(r"requiresApproval\(", source):
            depth, index = 1, match.end()
            while index < len(source) and depth > 0:
                if source[index] == "(":
                    depth += 1
                elif source[index] == ")":
                    depth -= 1
                index += 1
            call = source[match.end() : index]
            line = source[: match.start()].count("\n") + 1
            for literal in re.findall(r"risk:\s*['\"]([^'\"]+)['\"]", call):
                if literal not in allowed_literals:
                    offenders.append(f"{path.relative_to(REPO_ROOT)}:{line} risk: '{literal}'")
    assert not offenders, (
        "these call sites hardcode a risk level instead of using the backend's "
        f"classification: {offenders}. Pass `plan.risk` (server preview) or the "
        "fail-closed 'high' — never a guess."
    )


def test_the_documented_tool_count_matches_the_code():
    """A number in prose drifts silently; a name set does not.

    The catalogue test above reconciles the two *name tables*, so adding or
    renaming a tool turns it red. It says nothing about the **counts written in
    documentation**, and those rotted unnoticed: on 2026-12-08
    `AGENTS.md`, `docs/ARCHITECTURE.md` and `docs/AGENT_WORKBENCH.md` all said
    "16 tools" while `agent_declarations.tool_declarations()` returned **19**.

    This is §2.34's blind spot in its purest form: every path, module and command
    in those documents was real, so the prose passed every existing check, and the
    only wrong token was the number a reader would use to size the surface.

    Pins the static count only. The conditional extras (`web_search`/`web_fetch`
    behind the egress gate, `mcp_resource_*` behind `mcp_enabled`) are declared
    separately per request and are described in prose rather than counted, so they
    cannot be asserted as a single number here.
    """
    import sys

    backend_dir = REPO_ROOT / "backend"
    if str(backend_dir) not in sys.path:
        sys.path.insert(0, str(backend_dir))
    from core import agent_declarations  # noqa: E402

    static = len(agent_declarations.tool_declarations())
    assert static == 20, (
        f"the static catalogue is now {static} tools; update the count everywhere "
        "this gate names — it exists because those documents drifted from 16 to 19 "
        "unnoticed, and because a previous version of this assertion accepted "
        "'219 tools' as a match for '19 tools'"
    )

    # **Every count claim must agree, not just one of them.** The first version
    # asserted `"19 tools" in text or "19 个内置" in text`, which is satisfied by:
    #   - a superstring in the same file ("219 tools", "2019 个内置"), and
    #   - one correct sentence plus one wrong one, which is exactly what happened:
    #     `AGENTS.md` carried both "19 个内置" and "内置 16 个工具" while the gate
    #     stayed green, and `README.md` / `README.en.md` were not read at all.
    #
    # So every `\d+ tools` / `\d+ 个…内置` / `\d+ in the current static catalogue`
    # occurrence in the files that describe the surface is collected and required
    # to equal `static`. A hit that is not about the static catalogue belongs in a
    # different sentence, not in a different number.
    claim_patterns = (
        re.compile(r"(?<![\d.])(\d+)\s+(?:builtin\s+)?tools\b"),
        # Chinese puts the number either side of the classifier: `19 个内置` and
        # `静态目录 19 个`. The first version only matched the former, so
        # `README.md`'s `静态目录 16 个` was invisible to the gate — measured by
        # re-introducing the 16 and watching the test stay green.
        re.compile(r"(?<![\d.])(\d+)\s*个(?:静态)?内置"),
        re.compile(r"(?:静态目录|内置工具)\D{0,6}?(\d+)\s*个"),
        re.compile(r"(?<![\d.])(\d+)\s+in the current static catalogue"),
        re.compile(r"(?<![\d.])(\d+)\s*个工具"),
    )
    checked: list[str] = []
    mismatches: list[str] = []
    docs = [
        REPO_ROOT / "README.md",
        REPO_ROOT / "README.en.md",
        REPO_ROOT / "docs" / "ARCHITECTURE.md",
        REPO_ROOT / "docs" / "AGENT_WORKBENCH.md",
    ]
    # AGENTS.md is internal and absent from the public mirror; the four public
    # documents stay mandatory in both trees.
    agents = REPO_ROOT / "AGENTS.md"
    if agents.is_file():
        docs.insert(0, agents)
    for path in docs:
        text = path.read_text(encoding="utf-8")
        for pattern in claim_patterns:
            for number in pattern.findall(text):
                checked.append(f"{path.relative_to(REPO_ROOT)}: {number}")
                if int(number) != static:
                    mismatches.append(f"{path.relative_to(REPO_ROOT)} says {number}")

    assert checked, (
        "no tool-count claim was found in any document; the scan is broken, not the docs"
    )
    assert not mismatches, (
        f"the static catalogue has {static} tools but: {sorted(set(mismatches))}. "
        "Every count in these documents must agree — a reader who sees two "
        "different numbers cannot tell which is current."
    )


def test_the_readiness_probe_uses_a_fresh_nonce_per_attempt():
    """The challenge must be single-use, i.e. generated inside the polling loop.

    Third-party audit F8 (2026-12-08): `wait_backend_ready`'s own docstring says
    "外壳每次探测生成一个新的 256 位 nonce", but the generator sat *outside* the
    `while` loop — every 500 ms attempt reused one nonce, so a recorded
    `(nonce, proof)` pair could answer a later poll in the same startup window.

    Asserted structurally because the function needs a real child process to run,
    and this repo has no Rust-side source-scanning precedent to copy. The property
    is positional: the generator call must appear between the `while` and its end.
    """
    source = (REPO_ROOT / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
    start = source.index("fn wait_backend_ready(")
    end = source.index("\n}", start)
    body = source[start:end]

    loop_at = body.index("while start.elapsed() < timeout")
    nonce_at = body.index("random_session_secret()", loop_at) if "random_session_secret()" in body[loop_at:] else -1
    assert nonce_at > loop_at, (
        "the readiness nonce is generated before the polling loop; every attempt "
        "would share one challenge, which is a replay surface the docstring denies"
    )
    # And the digest must be derived from that per-attempt nonce, not a stale one.
    proof_at = body.index("readiness_proof(", nonce_at)
    assert proof_at > nonce_at, (
        "readiness_proof is computed from a nonce generated elsewhere"
    )


def test_the_agents_md_section_numbers_are_frozen_and_resolvable():
    """Every `AGENTS §2.x` cited from source must resolve to a real heading.

    Why this exists: §2's numbers are **frozen, append-only** (AGENTS §0.1). They
    are cited from ~200 places in `backend/`, `ui/`, `src-tauri/` and `tools/`, so
    renumbering for tidiness silently dangles every one of them — the reader lands
    on a heading about something else and cannot tell whether the rule moved or
    disappeared. That is §2.34's "document says A, code does B" in its
    hardest-to-see form, because nothing about the code changes.

    Since 2026-12-11 the bodies live in `docs/INVARIANTS.md` and `AGENTS.md` keeps
    an index (the file had reached 2170 lines, 79% of it invariant prose). The
    headings therefore moved, so this gate reads **the body**, not AGENTS.md —
    an earlier version scanned AGENTS.md and would have reported "no headings"
    after the split, i.e. a green-looking file with zero rules.

    Three directions, all required:
    * every cited number still exists (a deletion or renumber turns this red);
    * the headings are strictly increasing with no duplicates (copy-pasting
      `### 2.5` where `### 2.35` was meant turns this red);
    * `docs/INVARIANTS.md` is actually where the bodies are, so a future move
      cannot leave both files looking plausible.

    Sub-item citations like `§2.14.3` and `§2.39.1` resolve to their parent
    section: those are ordinals inside a numbered list, so they have no heading
    of their own.
    """
    _skip_without_private_docs()
    root = Path(__file__).resolve().parents[2]
    body_path = root / "docs" / "INVARIANTS.md"
    assert body_path.is_file(), (
        "docs/INVARIANTS.md is missing; AGENTS.md §2 is an index into it, so the "
        "rules would have no body at all"
    )
    body = body_path.read_text(encoding="utf-8")

    headings = re.findall(r"^### (2\.\d+) ", body, re.MULTILINE)
    assert headings, (
        "no `### 2.x` headings in docs/INVARIANTS.md; the scan is broken or the "
        "bodies were moved again without updating this gate"
    )

    duplicates = sorted({h for h in headings if headings.count(h) > 1})
    assert not duplicates, f"duplicate AGENTS §2.x numbers: {duplicates}"

    keys = [tuple(int(part) for part in heading.split(".")) for heading in headings]
    assert keys == sorted(keys), (
        "AGENTS §2.x headings are out of order; the numbers are append-only, so a "
        f"reordering means a rule was moved rather than appended: {headings}"
    )

    cited: set[str] = set()
    for pattern in (
        "backend/**/*.py",
        "ui/src/**/*.ts",
        "ui/src/**/*.tsx",
        "ui/tests/**/*.ts",
        "src-tauri/src/**/*.rs",
        "tools/**/*.py",
        "tools/**/*.mjs",
    ):
        for path in root.glob(pattern):
            if not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):  # pragma: no cover - binary/locked
                continue
            cited.update(re.findall(r"AGENTS(?:\.md)? §(2\.\d+)", text))

    assert cited, "no `AGENTS §2.x` citations found; the scan is broken"

    dangling = sorted(number for number in cited if number not in set(headings))
    assert not dangling, (
        "source code cites AGENTS sections that no longer exist: "
        f"{dangling}. Do not renumber to fix this — restore the heading (mark it "
        "`（已废弃）` if the rule is retired) so the citations keep resolving."
    )


def test_agents_md_index_matches_the_invariant_body():
    """AGENTS.md §2 is an index; every row must point at a real body entry.

    This is the gate that makes "read the full text via AGENTS.md" *true* rather
    than aspirational. Without it, the two files drift in the two directions that
    are both invisible to a reader:

    * a rule whose body exists but is missing from the index — nobody following
      AGENTS.md will ever reach it, which is the same as deleting it;
    * an index row with no body — the summary is all that exists, so the reader
      believes they have the rule and does not know the boundaries are missing.

    Titles must match too. If they diverge, the index advertises one rule and the
    body enforces another, which is §2.34 in its purest form.

    Bidirectional by construction: both sets are compared, and both counts.
    """
    _skip_without_private_docs()
    root = Path(__file__).resolve().parents[2]
    index_text = (root / "AGENTS.md").read_text(encoding="utf-8")
    body_text = (root / "docs" / "INVARIANTS.md").read_text(encoding="utf-8")

    # `| §2.1 | 绝不用裸名解析可执行文件 |`
    index = dict(re.findall(r"^\| §(2\.\d+) \| (.+?) \|$", index_text, re.MULTILINE))
    # `### 2.1 绝不用裸名解析可执行文件`
    body = dict(re.findall(r"^### (2\.\d+) (.+)$", body_text, re.MULTILINE))

    assert index, "no index rows found in AGENTS.md §2; the scan is broken"
    assert body, "no `### 2.x` headings found in docs/INVARIANTS.md; the scan is broken"

    # De-duplicate while still reporting repeats, so a copy-paste is named rather
    # than silently collapsed by the dict above.
    index_rows = re.findall(r"^\| §(2\.\d+) \|", index_text, re.MULTILINE)
    assert len(index_rows) == len(index), (
        "AGENTS.md §2 lists the same invariant twice: "
        f"{sorted({n for n in index_rows if index_rows.count(n) > 1})}"
    )

    def _norm(title: str) -> str:
        return re.sub(r"\s+", "", title.replace("**", "").replace("`", ""))

    missing_from_index = sorted(
        (n for n in body if n not in index),
        key=lambda x: tuple(int(p) for p in x.split(".")),
    )
    missing_body = sorted(
        (n for n in index if n not in body),
        key=lambda x: tuple(int(p) for p in x.split(".")),
    )
    assert not missing_from_index, (
        "these rules have a body in docs/INVARIANTS.md but no row in the AGENTS.md "
        f"index, so a reader following AGENTS.md never reaches them: {missing_from_index}"
    )
    assert not missing_body, (
        "these index rows have no body in docs/INVARIANTS.md — only the one-line "
        f"summary exists, so the boundaries and the pinning test are gone: {missing_body}"
    )

    mismatched = {
        number: (index[number], body[number])
        for number in index
        if _norm(index[number]) != _norm(body[number])
    }
    assert not mismatched, (
        "index and body disagree on what rule §2.x is; the index advertises one "
        "thing and the body enforces another:\n"
        + "\n".join(
            f"  §{n}: index={i!r} body={b!r}" for n, (i, b) in sorted(mismatched.items())
        )
    )


def test_agents_md_stays_within_its_size_budget():
    """AGENTS.md is an instruction file, not an archive — keep it readable.

    Measured 2026-12-11: the file had grown to 2170 lines / 148 KB, of which 79%
    was invariant prose. Each invariant had accreted a dated incident narrative
    ("I chased this red CI dot for six rounds"), but the *fact* a future reader
    needs is one sentence; the investigation story belongs in `CHANGELOG.md`.
    `docs/README.md` already forbids freezing numbers per document for the same
    reason.

    The bodies moved to `docs/INVARIANTS.md` on 2026-12-11, which is why the
    budget for AGENTS.md is now tight (450 lines). The body file has its own,
    looser budget: it is the long-form reference and is expected to grow by one
    entry per rule, not to be skimmed in one sitting.
    """
    _skip_without_private_docs()
    root = Path(__file__).resolve().parents[2]
    text = (root / "AGENTS.md").read_text(encoding="utf-8")
    lines = text.count("\n") + (0 if text.endswith("\n") else 1)

    assert lines <= 450, (
        f"AGENTS.md is {lines} lines; the budget is 450. This file is the map, not "
        "the manual: put rule bodies in `docs/INVARIANTS.md` and keep a one-line row "
        "here. Compress narrative rather than deleting rules."
    )

    body = (root / "docs" / "INVARIANTS.md").read_text(encoding="utf-8")
    body_lines = body.count("\n") + (0 if body.endswith("\n") else 1)
    assert body_lines <= 1800, (
        f"docs/INVARIANTS.md is {body_lines} lines; the budget is 1800. It grows by "
        "one entry per rule, so hitting this means old entries accumulated incident "
        "narrative — compress the 'why' to the measured fact, not the investigation."
    )
