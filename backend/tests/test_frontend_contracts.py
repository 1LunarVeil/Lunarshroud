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

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_SRC = REPO_ROOT / "ui" / "src"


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
    """Reverse direction: the middleware exposes headers the UI must actually use.

    Without this, removing a read site (say, dropping citation handling) would let
    the expose list drift toward "exposing something nobody reads" while the
    feature silently disappears.
    """
    sources = "\n".join(path.read_text(encoding="utf-8", errors="replace") for path in _ui_sources())
    for header in (
        "x-lunarshroud-sources",
        "x-lunarshroud-knowledge",
        "x-lunarshroud-dropped-turns",
    ):
        assert header in sources.lower(), f"the UI no longer reads {header}"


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
        # `patch({ key: value })` — the shared helper every tab uses.
        for key in re.findall(r"\bpatch\(\{([^{}]*)\}", text, re.S):
            for name in re.findall(r"(\w+)\s*:", key):
                written.setdefault(name, path.name)
        # Multi-line patch({ ... }) calls where the object spans lines.
        for match in re.finditer(r"\bpatch\(\{(.*?)\}\s*\)", text, re.S):
            for name in re.findall(r"(\w+)\s*:", match.group(1)):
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
        for match in re.finditer(r"\bpatch\(\{(.*?)\}\s*\)", text, re.S):
            written.update(re.findall(r"(\w+)\s*:", match.group(1)))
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
    `useChatStream` read `ok` / `result` / `error`. Every field was `undefined`, so
    the transcript marked **successful** calls as `error` with empty content, the
    model received an empty tool result, and a write that had actually run looked
    like it failed — which invites the user to approve the same destructive call
    twice. Found by an independent audit, 2026-11-29.

    Bidirectional, because either side alone is satisfied by the broken state:
    - the route must normalise every success path through one wrapper;
    - the client must read that wrapper's fields.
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
    hook = (UI_SRC / "features" / "chat" / "useChatStream.ts").read_text(encoding="utf-8")
    assert "result.ok" in hook and "result.result" in hook, (
        "useChatStream no longer reads the envelope fields the route sends"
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

    The picture is `body::before`, written by `App.tsx`. The scope used to be read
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
    assert "launchTargetId" in chat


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
    """Both sides declare tools; the name sets must match exactly.

    There are **two** declaration tables by design — `core/agent_declarations.py`
    for the agent loop and the chat proxy's server-side check, and
    `ui/src/lib/ported/chatTools.ts` for the chat page, which builds its request in
    the browser. That duplication was never reconciled, so a tool added or renamed
    on one side would ship as "the model asks for something the card cannot render"
    (or the reverse: a card for a tool that never gets declared).

    The filter test in `test_skill_store.py` covers the allow-list. This one covers
    the catalogue itself, in both directions, which is the cheapest way to keep two
    hand-maintained lists honest.

    **The static set is compared over non-prefixed names only.** MCP tools
    (`mcp__<server>__<tool>`) and tool-dir packs (`tool_<pack>`) are data driven:
    they exist when a server/pack is enabled, so neither side lists them as static
    declarations and a prefix would never appear in either extraction. Everything
    else — including `web_fetch`, which shares the search gate — must match
    name-for-name.
    """
    import sys

    backend_dir = REPO_ROOT / "backend"
    if str(backend_dir) not in sys.path:
        sys.path.insert(0, str(backend_dir))
    from core import agent_declarations  # noqa: E402

    def _is_dynamic(name: str) -> bool:
        return name.startswith(("mcp__", "tool_"))

    backend_names = {
        item["function"]["name"]
        for item in agent_declarations.tool_declarations(web_search_enabled=True)
        if not _is_dynamic(item["function"]["name"])
    }

    ui_source = (UI_SRC / "lib" / "ported" / "chatTools.ts").read_text(encoding="utf-8")

    def _names_in(block_name: str) -> set[str]:
        block = ui_source.split(f"export const {block_name}", 1)[1]
        block = block.split("];", 1)[0] if "];" in block.split("\n", 1)[1][:2000] else block[:4000]
        return set(re.findall(r"name:\s*'([a-z_]+)'", block))

    ui_names = _names_in("TOOL_DECLARATIONS") | _names_in("AGENT_TOOL_DECLARATIONS")
    # The web-search declaration is a single object, not an array.
    web_decl = ui_source.split("export const WEB_SEARCH_DECLARATION", 1)[1][:400]
    if "name: 'web_search'" in web_decl:
        ui_names.add("web_search")
    ui_names = {name for name in ui_names if not _is_dynamic(name)}

    assert backend_names, "the backend declared no tools"
    assert ui_names, "could not extract tool names from the UI"

    missing_in_ui = sorted(backend_names - ui_names)
    missing_in_backend = sorted(ui_names - backend_names)
    assert not missing_in_ui, (
        f"tools declared by the backend but absent from chatTools.ts: {missing_in_ui}. "
        "The chat page builds its own request, so it will never offer them."
    )
    assert not missing_in_backend, (
        f"tools in chatTools.ts that the backend cannot dispatch: {missing_in_backend}. "
        "The model would be offered a name the executor refuses."
    )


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


def test_the_chat_send_path_carries_message_attachments_to_the_model():
    """Vision chat must actually send the images it stored.

    `streamTurn` built its history from `message.content` alone and passed
    `attachments: []`, with a comment claiming "the pictures already live in the
    user message". They lived in the *database*, not in the request: nothing ever
    populated `request.attachments`, so `buildMessagePayloadContent` — the only
    thing that turns an attachment into an `image_url` content block — was never
    reached with a non-empty list in production. The backend has accepted content
    blocks since 1.0 (`chat_proxy`), so an image conversation failed silently:
    the picture showed in the transcript and the model never saw it.

    Four assertions, because each one alone can be true while the feature is dead:

    1. the transcript mapper must read `message.attachments`;
    2. something must call `classifyAttachmentContent` (the backend stores no
       `kind`, so a `kind` taken from the client would be a lie on reload);
    3. `run()` must be called with that derived list, not with `[]`;
    4. `StreamRequest.attachments` must not be typed as the composer's
       `PendingAttachment`, whose `id`/`size` do not exist on a stored row.
    """
    page = (UI_SRC / "features" / "chat" / "ChatPage.tsx").read_text(encoding="utf-8")
    stream_turn = page.split("const streamTurn = useCallback(", 1)[1].split("const send = useCallback(", 1)[0]

    assert "message.attachments" in stream_turn or "lastUser?.attachments" in stream_turn, (
        "streamTurn no longer reads attachments off the transcript; vision chat will "
        "send text only again"
    )
    assert "classifyAttachmentContent" in stream_turn, (
        "the attachment kind must be derived from content — the backend stores no "
        "kind column, so a loaded conversation would otherwise lose it"
    )
    assert "attachments," in stream_turn, (
        "run() must be called with the derived attachments list"
    )
    assert "attachments: []," not in stream_turn, (
        "streamTurn passes a hard-coded empty attachment list; the model will never "
        "receive an image"
    )

    stream = (UI_SRC / "features" / "chat" / "useChatStream.ts").read_text(encoding="utf-8")
    request = stream.split("export interface StreamRequest", 1)[1].split("}", 1)[0]
    assert "PendingAttachment[]" not in request, (
        "StreamRequest.attachments must not require the composer's PendingAttachment: "
        "a stored attachment has no id/size, and demanding them is what pushed callers "
        "to pass an empty list"
    )
    assert "buildMessagePayloadContent" in stream, (
        "the request builder no longer turns attachments into content blocks"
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
    "systemApi.health": (
        "the shell probes /api/system/ready (HMAC challenge), never the UI; a health "
        "call from the page would bypass the generation check"
    ),
    "systemApi.capabilities": (
        "superseded: the params schema endpoint already reports per-flag support, and "
        "the capability chips read it; this route exists for external tooling"
    ),
    "instancesApi.detail": (
        "the dashboard reads the list (which carries the same fields) and the log "
        "socket carries history; a detail call would refetch 500 log lines per row"
    ),
    "instancesApi.watchMetrics": (
        "metrics arrive on /api/system/overview polling. WS /ws/system/metrics is "
        "implemented and tested server-side but unused by this UI; wiring it is a "
        "reactivity decision, not an oversight"
    ),
    "enginesApi.capabilities": (
        "the engine list already embeds capabilities per record"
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
    "agentApi.start": (
        "the workbench page is gone; the run API remains for external callers and is "
        "documented in docs/AGENT_WORKBENCH.md as an API surface, not as a UI"
    ),
    "agentApi.snapshot": (
        "polling fallback for the run event stream, kept for external reconnect "
        "support; no in-app caller after the workbench page was removed"
    ),
    "agentApi.approve": (
        "the run API's approval endpoint; the in-app approval path is now the chat "
        "transcript's inline card (`POST /api/chat/tools/execute`), so this stays for "
        "external callers only"
    ),
    "agentApi.cancel": (
        "the run API's cancel endpoint, external callers only after the workbench page "
        "was removed"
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

    Deliberately simple: it does not understand string literals, so a `//` inside a
    URL would be truncated. That is acceptable here because the caller only asks
    "does this identifier appear in executable code" — truncating a string literal
    can only cause a **false red**, never a false green, and a false red is the
    direction a gate should fail in.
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
    "backend:monitor_interval_seconds": "metric sampling cadence in gpu_monitor",
    "backend:monitor_history_seconds": "metric retention window in gpu_monitor",
    "backend:history_max_records": "launch-history trimming in history_store",
    "backend:instance_port_start": "port allocator input",
    "backend:instance_port_end": "port allocator input",
    "backend:persist_instance_logs": "instance log persistence switch",
    "backend:launcher_port": "the page learns it from the URL it was served on",
    "backend:launcher_host": "pinned to loopback by validate_config; rendered read-only",
    "backend:api_server_log_requests": "gateway request-log switch",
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
    "backend:model_download_max_bytes": "download ceiling in core/model_download.py",
    "backend:model_download_dir": "destination resolved by api/models.py",
    "backend:computer_use_enabled": "every computer-use route 403s while false",
    "backend:computer_use_allowed_apps": "allow-list enforced by core/computer_use.py",
    "backend:computer_use_blocked_apps": "blocked list wins over the allow-list",
    "backend:computer_use_monitor": "monitor index passed to the driver at capture",
    "backend:launch_guardrail": "preflight severity decided by core/diagnostics.py",
    "backend:agent_tool_permission": (
        "consumed when a run starts: agent_registry reads it once and stores it on "
        "the run, and agent_batch gates each call from there. The UI only edits it — "
        "reading it per render would let the panel disagree with the run in flight"
    ),
    "backend:speech_tts_voice": "applied inside the TTS hook from config",
    "backend:speech_tts_rate": "applied inside the TTS hook from config",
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
    assert "chat.toolRoot" in inspector, (
        "the folder authorization input disappeared from the inspector; that is the "
        "capability the deleted checkbox pretended to be"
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



