"""The MCP registry: validation, storage, masking, and corruption tolerance.

Wave 1 of the MCP feature. Every test maps to a way this could go wrong:

* a bare command name that "should" resolve — Windows would execute a file
  planted in the launcher's working directory (AGENTS §2.1 / §2.37④);
* a remote or credential-bearing URL silently accepted as a "local" endpoint;
* an environment value echoed back to the page unmasked (the api_server_key
  failure shape, AGENTS §2.40);
* a corrupt or poisoned registry taking the launcher down.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import config as backend_config  # noqa: E402
from core import mcp_registry  # noqa: E402
from core.server_probe import which_on_path  # noqa: E402


@pytest.fixture
def data_dir(monkeypatch, tmp_path: Path) -> Path:
    monkeypatch.setattr("config.DATA_DIR", tmp_path)
    return tmp_path


def stdio_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "name": "files",
        "type": mcp_registry.TYPE_STDIO,
        "command": str(sys.executable),
    }
    payload.update(overrides)
    return payload


# ---------------------------------------------------------------------------
# Command validation — the §2.1/§2.37④ surface.
# ---------------------------------------------------------------------------


def test_a_bare_name_that_resolves_through_path_is_accepted(data_dir: Path):
    """`python` is on PATH, so the name is accepted — and the sanity assertion
    proves the resolution really went through an absolute PATH hit, not the CWD."""
    resolved = which_on_path("python")
    assert resolved is not None, "the test machine must have python on PATH"
    assert Path(str(resolved)).is_absolute()
    server = mcp_registry.validate_server({"name": "py", "type": "stdio", "command": "python"})
    # The name is stored as typed; re-resolution happens at every spawn.
    assert server.command == "python"


def test_a_bare_nonsense_name_is_refused(data_dir: Path):
    """An unresolvable bare name must be refused at save, never accepted on faith."""
    with pytest.raises(mcp_registry.McpRegistryError) as error:
        mcp_registry.validate_server(
            {"name": "ghost", "type": "stdio", "command": "definitely-not-a-real-mcp-server-xyz"}
        )
    assert "not on PATH" in str(error.value)


def test_an_absolute_path_is_accepted_as_is(data_dir: Path):
    server = mcp_registry.validate_server({"name": "x", "type": "stdio", "command": sys.executable})
    assert server.command == sys.executable


def test_an_absolute_path_to_a_missing_file_is_refused(data_dir: Path):
    missing = str(Path(data_dir) / "no-such-mcp-server.exe")
    with pytest.raises(mcp_registry.McpRegistryError) as error:
        mcp_registry.validate_server({"name": "x", "type": "stdio", "command": missing})
    assert "does not exist" in str(error.value)


def test_an_empty_command_is_refused(data_dir: Path):
    with pytest.raises(mcp_registry.McpRegistryError):
        mcp_registry.validate_server({"name": "x", "type": "stdio", "command": "   "})


def test_http_types_do_not_need_a_command(data_dir: Path):
    server = mcp_registry.validate_server(
        {"name": "web", "type": "sse", "url": "http://127.0.0.1:9/mcp", "command": ""}
    )
    assert server.command == ""
    assert server.url == "http://127.0.0.1:9/mcp"


# ---------------------------------------------------------------------------
# Record validation.
# ---------------------------------------------------------------------------


def test_an_empty_name_is_refused(data_dir: Path):
    with pytest.raises(mcp_registry.McpRegistryError):
        mcp_registry.validate_server(stdio_payload(name="   "))


def test_a_name_over_64_characters_is_refused(data_dir: Path):
    with pytest.raises(mcp_registry.McpRegistryError):
        mcp_registry.validate_server(stdio_payload(name="n" * 65))


def test_an_unknown_type_is_refused_not_defaulted(data_dir: Path):
    """Guessing the type would silently decide between spawning and connecting."""
    with pytest.raises(mcp_registry.McpRegistryError) as error:
        mcp_registry.validate_server(stdio_payload(type="websocket"))
    assert "type must be one of" in str(error.value)


def test_a_non_boolean_enabled_is_refused(data_dir: Path):
    """The config file is hand-editable; the string "false" must not become True."""
    with pytest.raises(mcp_registry.McpRegistryError):
        mcp_registry.validate_server(stdio_payload(enabled="false"))


def test_timeout_is_clamped_into_5_300(data_dir: Path):
    assert mcp_registry.validate_server(stdio_payload(timeout_seconds=0)).timeout_seconds == 5.0
    assert mcp_registry.validate_server(stdio_payload(timeout_seconds=10_000)).timeout_seconds == 300.0
    # Missing/None reads as the default rather than the minimum.
    assert mcp_registry.validate_server(stdio_payload(timeout_seconds=None)).timeout_seconds == 60.0


def test_a_non_numeric_timeout_is_refused(data_dir: Path):
    with pytest.raises(mcp_registry.McpRegistryError):
        mcp_registry.validate_server(stdio_payload(timeout_seconds="later"))


def test_args_must_be_a_list_of_strings(data_dir: Path):
    server = mcp_registry.validate_server(stdio_payload(args=["--verbose", "-y"]))
    assert server.args == ["--verbose", "-y"]
    with pytest.raises(mcp_registry.McpRegistryError):
        mcp_registry.validate_server(stdio_payload(args="--verbose"))
    with pytest.raises(mcp_registry.McpRegistryError):
        mcp_registry.validate_server(stdio_payload(args=[1, 2]))


def test_env_must_map_names_to_scalar_values(data_dir: Path):
    server = mcp_registry.validate_server(stdio_payload(env={"DEBUG": "1", "PORT": 8080, "NICE": True}))
    assert server.env == {"DEBUG": "1", "PORT": "8080", "NICE": "true"}
    with pytest.raises(mcp_registry.McpRegistryError):
        mcp_registry.validate_server(stdio_payload(env={"DEBUG": ["structured"]}))
    with pytest.raises(mcp_registry.McpRegistryError):
        mcp_registry.validate_server(stdio_payload(env={"": "value"}))


def test_disabled_tool_lists_are_validated(data_dir: Path):
    server = mcp_registry.validate_server(stdio_payload(disabled_tools=["rm_rf", "format"]))
    assert server.disabled_tools == ["rm_rf", "format"]
    with pytest.raises(mcp_registry.McpRegistryError):
        mcp_registry.validate_server(stdio_payload(disabled_tools=[""]))


def test_a_new_server_gets_a_generated_id(data_dir: Path):
    server = mcp_registry.validate_server(stdio_payload())
    assert server.id.startswith("mcp_")
    assert server.enabled is False  # registered is not enabled


# ---------------------------------------------------------------------------
# URL validation — the loopback / credentials / parse surface.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:9/mcp",
        "http://localhost:9/mcp",
        "https://[::1]:9/mcp",
        "http://127.0.0.1:9/mcp/",
    ],
)
def test_loopback_urls_are_accepted_and_normalized(data_dir: Path, url: str):
    normalized = mcp_registry.validate_url(url)
    assert normalized.startswith(("http://", "https://"))
    assert not normalized.endswith("/")


@pytest.mark.parametrize(
    "url",
    [
        "ftp://127.0.0.1:9/mcp",
        "http://user:pw@127.0.0.1:9/mcp",
        "http://127.0.0.1:9/mcp?x=1",
        "http://127.0.0.1:9/mcp#f",
        "http://10.1.2.3:9/mcp",
        "http://example.com:9/mcp",
        "http://127.0.0.1:99999/mcp",
        "",
        None,
        "http://127.0.0.1:abc/mcp",
    ],
)
def test_remote_or_malformed_urls_are_refused(data_dir: Path, url):
    with pytest.raises(mcp_registry.McpRegistryError):
        mcp_registry.validate_url(url)


def test_an_unparsable_url_is_refused_with_a_readable_message(data_dir: Path):
    """`httpx.InvalidURL` is not an `HTTPError`; the registry must convert the
    parse failure into a sentence, not let the exception escape (AGENTS §2.39)."""
    with pytest.raises(mcp_registry.McpRegistryError) as error:
        mcp_registry.validate_url("http://127.0.0.1:abc/mcp")
    assert "not a valid URL" in str(error.value)


def test_a_remote_url_needs_the_explicit_opt_in(data_dir: Path, monkeypatch):
    monkeypatch.setenv(mcp_registry.ALLOW_REMOTE_ENV, "1")
    accepted = mcp_registry.validate_url("http://10.1.2.3:9/mcp", allow_remote=True)
    assert accepted == "http://10.1.2.3:9/mcp"
    # ...and validate_server reads the same env var, so the opt-in covers the
    # full record path, not just the bare function.
    server = mcp_registry.validate_server(
        {"name": "lan", "type": "streamableHttp", "url": "http://10.1.2.3:9/mcp"}
    )
    assert server.url == "http://10.1.2.3:9/mcp"


# ---------------------------------------------------------------------------
# Storage: masking, corruption tolerance, atomic writes, history.
# ---------------------------------------------------------------------------


SECRET = "sk-super-secret-env-value-123"


def _saved_stdio_server(data_dir: Path) -> mcp_registry.McpServer:
    server = mcp_registry.McpServer(
        id="mcp_test000001",
        name="files",
        type=mcp_registry.TYPE_STDIO,
        command=str(sys.executable),
        args=["--serve"],
        env={"API_TOKEN": SECRET, "EMPTY": ""},
        url="",
        timeout_seconds=30.0,
        disabled_tools=["format_disk"],
    )
    return mcp_registry.upsert(server)


def test_to_public_masks_every_env_value_but_nothing_else(data_dir: Path):
    server = _saved_stdio_server(data_dir)
    public = server.to_public()
    serialized = json.dumps(public)
    assert SECRET not in serialized, "an env value leaked through to_public()"
    assert public["env"]["API_TOKEN"] == mcp_registry.MASKED_ENV_VALUE
    assert public["env"]["EMPTY"] == ""  # an empty value has nothing to mask
    # Configuration is not credentials — it must stay visible.
    assert public["command"]
    assert public["args"] == ["--serve"]
    assert public["disabled_tools"] == ["format_disk"]


def test_the_file_on_disk_still_holds_the_env_values(data_dir: Path):
    """The registry file is the user's own DATA_DIR (same trust as config.json);
    masking applies to everything that leaves the backend, not to storage."""
    _saved_stdio_server(data_dir)
    raw = (data_dir / mcp_registry.REGISTRY_FILENAME).read_text(encoding="utf-8")
    assert SECRET in raw


def test_list_servers_round_trips_the_record(data_dir: Path):
    saved = _saved_stdio_server(data_dir)
    loaded = mcp_registry.list_servers()
    assert len(loaded) == 1
    assert loaded[0].id == saved.id
    assert loaded[0].env == {"API_TOKEN": SECRET, "EMPTY": ""}
    # The public projection of the *listed* record is masked too.
    assert SECRET not in json.dumps(loaded[0].to_public())


def test_a_corrupt_registry_file_reads_as_empty(data_dir: Path):
    (data_dir / mcp_registry.REGISTRY_FILENAME).write_text("{not json", encoding="utf-8")
    assert mcp_registry.list_servers() == []


def test_a_wrong_shape_registry_file_reads_as_empty(data_dir: Path):
    (data_dir / mcp_registry.REGISTRY_FILENAME).write_text("[]", encoding="utf-8")
    assert mcp_registry.list_servers() == []
    (data_dir / mcp_registry.REGISTRY_FILENAME).write_text('{"servers": "no"}', encoding="utf-8")
    assert mcp_registry.list_servers() == []


def test_a_deeply_nested_registry_file_reads_as_empty(data_dir: Path):
    """`RecursionError` is not a `ValueError` — the exact hole engine_registry
    had to patch; one poisoned entry must not take every listing down."""
    (data_dir / mcp_registry.REGISTRY_FILENAME).write_text("[" * 200_000, encoding="utf-8")
    assert mcp_registry.list_servers() == []


def test_a_poisoned_entry_is_skipped_alone(data_dir: Path):
    good = _saved_stdio_server(data_dir)
    with (data_dir / mcp_registry.REGISTRY_FILENAME).open(encoding="utf-8") as stream:
        raw = json.load(stream)
    raw["servers"].insert(0, {"name": "broken"})  # no id, no type
    raw["servers"].insert(1, {"id": "mcp_x", "name": "badtype", "type": "carrier pigeon"})
    raw["servers"].insert(2, "just a string")
    (data_dir / mcp_registry.REGISTRY_FILENAME).write_text(json.dumps(raw), encoding="utf-8")
    servers = mcp_registry.list_servers()
    assert [server.id for server in servers] == [good.id]


def test_an_upsert_rebuilds_a_valid_file_after_corruption(data_dir: Path):
    (data_dir / mcp_registry.REGISTRY_FILENAME).write_text("garbage", encoding="utf-8")
    server = _saved_stdio_server(data_dir)
    assert mcp_registry.get_server(server.id) is not None
    assert mcp_registry.list_servers()[0].name == "files"


def test_saving_leaves_no_tmp_orphans(data_dir: Path):
    for _ in range(3):
        _saved_stdio_server(data_dir)
    assert list(data_dir.glob("*.tmp")) == []


def test_upsert_preserves_created_at_and_probe_history(data_dir: Path):
    server = _saved_stdio_server(data_dir)
    mcp_registry.record_probe(server.id, status="ok", tool_count=3)
    probed = mcp_registry.get_server(server.id)
    assert probed is not None and probed.last_probe is not None
    assert probed.last_probe["tool_count"] == 3

    replacement = mcp_registry.McpServer(
        id=server.id,
        name="files-renamed",
        type=mcp_registry.TYPE_STDIO,
        command=str(sys.executable),
    )
    mcp_registry.upsert(replacement)
    merged = mcp_registry.get_server(server.id)
    assert merged is not None
    assert merged.name == "files-renamed"
    assert merged.created_at == probed.created_at, "a re-save must not rewrite history"
    assert merged.last_probe == probed.last_probe


def test_record_probe_validates_its_inputs(data_dir: Path):
    server = _saved_stdio_server(data_dir)
    with pytest.raises(mcp_registry.McpRegistryError):
        mcp_registry.record_probe(server.id, status="green", tool_count=1)
    with pytest.raises(mcp_registry.McpRegistryError):
        mcp_registry.record_probe(server.id, status="ok", tool_count="many")


def test_record_probe_truncates_an_absurd_error(data_dir: Path):
    server = _saved_stdio_server(data_dir)
    mcp_registry.record_probe(server.id, status="error", error="e" * 100_000)
    stored = mcp_registry.get_server(server.id)
    assert stored is not None and stored.last_probe is not None
    assert len(stored.last_probe["error"]) == mcp_registry.MAX_PROBE_ERROR_CHARS


def test_record_probe_for_an_unknown_id_is_a_no_op(data_dir: Path):
    mcp_registry.record_probe("mcp_missing", status="ok", tool_count=1)
    assert mcp_registry.list_servers() == []


def test_set_enabled_toggles_and_persists(data_dir: Path):
    server = _saved_stdio_server(data_dir)
    assert server.enabled is False
    updated = mcp_registry.set_enabled(server.id, True)
    assert updated is not None and updated.enabled is True
    assert mcp_registry.get_server(server.id).enabled is True
    assert mcp_registry.set_enabled("mcp_missing", True) is None


def test_delete_server_removes_the_record(data_dir: Path):
    server = _saved_stdio_server(data_dir)
    assert mcp_registry.delete_server(server.id) is True
    assert mcp_registry.get_server(server.id) is None
    assert mcp_registry.delete_server(server.id) is False


# ---------------------------------------------------------------------------
# The config key: off by default, boolean-enforced.
# ---------------------------------------------------------------------------


def test_mcp_is_disabled_on_a_fresh_install():
    assert backend_config.DEFAULT_CONFIG["mcp_enabled"] is False, (
        "MCP must be off on a fresh install; enabling it is an explicit user action"
    )


def test_the_config_validator_rejects_a_lying_type():
    with pytest.raises(ValueError, match="mcp_enabled must be a boolean"):
        backend_config.validate_config({**backend_config.DEFAULT_CONFIG, "mcp_enabled": "yes"})
