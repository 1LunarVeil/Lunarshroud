"""MCP (Model Context Protocol) servers the user has registered.

**What this is.** One registry entry per MCP server: how to reach it (a stdio
command, or an SSE / streamable-HTTP URL), which tools it advertises, and which
of those the user has disabled. The registry feeds `core/mcp_tools.py` (declarations/execution) and
`api/tools.py` (catalog/CRUD routes); the stdio/HTTP transports live in
`core/mcp_client.py`.

**What this is not.** It is not a way to install or download MCP servers. Like
`engine_registry`, an entry is a *description of something the user already runs*;
bundling downloads would break the offline contract and balloon the portable zip.

Three invariants are deliberately load-bearing here:

1. **A bare command name is never accepted on faith** (AGENTS §2.1 / §2.37④).
   On Windows, `CreateProcess` resolves a bare name against the *calling*
   process's working directory first — which in packaged mode is a user-writable
   install directory. So `validate_server` resolves stdio commands through
   `which_on_path` (which refuses relative `PATH` entries and never counts the
   CWD) and refuses an unresolvable name outright. `mcp_client` re-resolves at
   every spawn, because this file is hand-editable and validation at save time
   cannot vouch for what PATH looks like tomorrow.

2. **Loopback by default for HTTP transports.** An MCP endpoint is
   user-supplied text, and the registry file gets backed up and shared. Remote
   hosts require the same explicit opt-in the engine registry uses
   (`LUNARSHROUD_ALLOW_REMOTE_ENGINES=1`), and the client re-checks on every call
   for the same hand-editable reason.

3. **Environment values are secrets until proven otherwise.** The registry file
   sits in the user's own DATA_DIR, same trust level as `config.json`, so values
   are stored as typed — but everything that flows back toward the page must be
   masked, exactly like `api_server_key` (AGENTS §2.40): one masked copy in
   `to_public()`, no exceptions on any read path.
"""
from __future__ import annotations

import ipaddress
import json
import math
import os
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import config as _config
import httpx

from core.atomic_json import atomic_write_json
from core.server_probe import which_on_path

REGISTRY_FILENAME = "mcp_servers.json"

# Transports. The closed set is deliberate: `stdio` spawns a process, the other
# two speak HTTP, and everything downstream dispatches on this. An unknown type
# is refused rather than defaulted — guessing would decide whether a process gets
# spawned or a network call is made, silently.
TYPE_STDIO = "stdio"
TYPE_SSE = "sse"
TYPE_STREAMABLE_HTTP = "streamableHttp"
SERVER_TYPES = frozenset({TYPE_STDIO, TYPE_SSE, TYPE_STREAMABLE_HTTP})
HTTP_TYPES = frozenset({TYPE_SSE, TYPE_STREAMABLE_HTTP})

# Remote hosts need the same explicit opt-in as the engine registry: the product
# manages local processes, and a URL in a backed-up JSON file is user-supplied text.
ALLOW_REMOTE_ENV = "LUNARSHROUD_ALLOW_REMOTE_ENGINES"

MAX_NAME = 64
MAX_URL = 2048
MAX_COMMAND = 4096
MAX_ARGS = 64
MAX_ARG_CHARS = 4096
MAX_ENV_ENTRIES = 64
MAX_ENV_KEY_CHARS = 256
MAX_ENV_VALUE_CHARS = 16384
MAX_TOOL_LIST_ENTRIES = 128
MAX_TOOL_NAME_CHARS = 256
# 5 s is the fastest useful tool call; 300 s already pins a whole turn. Both
# bounds are clamped, not refused: the value is a preference, and a hand-edited
# `0` should mean "as fast as allowed", not "broken registry".
TIMEOUT_DEFAULT = 60.0
TIMEOUT_MIN = 5.0
TIMEOUT_MAX = 300.0

# The mask `to_public()` puts in place of every non-empty env value. Matched to
# the api_server_key precedent: a placeholder makes "there is a value here"
# visible without ever echoing it back.
MASKED_ENV_VALUE = "••••••"

# A probe error is stored and re-rendered; a multi-megabyte error would not fit
# anywhere it is shown.
MAX_PROBE_ERROR_CHARS = 2000

PROBE_STATUS_OK = "ok"
PROBE_STATUS_ERROR = "error"
PROBE_STATUSES = frozenset({PROBE_STATUS_OK, PROBE_STATUS_ERROR})


class McpRegistryError(ValueError):
    """A registry record is unusable; the message is shown to the user."""


def _registry_path() -> Path:
    return Path(_config.DATA_DIR) / REGISTRY_FILENAME


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _allow_remote() -> bool:
    import os

    return os.environ.get(ALLOW_REMOTE_ENV, "").strip() in ("1", "true", "yes")


def _is_loopback(host: str) -> bool:
    if host in {"localhost", "::1"}:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@dataclass
class McpServer:
    """One registered MCP server."""

    id: str
    name: str
    type: str
    # stdio transport: the command is stored **as the user typed it** — a bare
    # name stays a bare name (MCP ecosystem configs are full of `npx`/`uvx`), and
    # every spawn re-resolves it through `which_on_path`. Rewriting it to the
    # resolved absolute path would freeze today's PATH into a hand-editable file.
    command: str = ""
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    # HTTP transports (sse / streamableHttp).
    url: str = ""
    timeout_seconds: float = TIMEOUT_DEFAULT
    # Default off: a registered server is not an enabled one. Enabling is an
    # explicit action, same reasoning as `web_search_enabled`.
    enabled: bool = False
    disabled_tools: list[str] = field(default_factory=list)
    disabled_auto_approve_tools: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=_utc_now_iso)
    # Filled by the last probe; `None` means "never probed".
    last_probe: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        """The full record, env values included — for the registry file only."""
        return asdict(self)

    def to_public(self) -> dict[str, Any]:
        """The record as it may leave the backend toward the page.

        Every non-empty env value is replaced by the mask. This is content-level
        masking, not key-level: the whole `env` dict is rebuilt, so a value
        cannot survive under any key name. Nothing else is masked — command,
        args and URL are configuration, not credentials (AGENTS §2.5).
        """
        data = asdict(self)
        data["env"] = {
            str(key): (MASKED_ENV_VALUE if str(value) != "" else "")
            for key, value in self.env.items()
        }
        return data


def validate_url(value: Any, *, allow_remote: bool = False) -> str:
    """Normalize and check an MCP endpoint URL.

    Mirrors `engine_registry.validate_base_url` check for check — including the
    `httpx.URL` parse (a `urlparse` pass accepts strings the client cannot send)
    and the no-credentials rule — so a URL this registry accepts behaves the same
    way in both features. Messages are MCP-specific.
    """
    if not isinstance(value, str) or not value.strip():
        raise McpRegistryError("a URL is required for an HTTP MCP server")
    text = value.strip()
    if len(text) > MAX_URL:
        raise McpRegistryError("the URL is too long")
    try:
        parsed = httpx.URL(text)
    except Exception as error:  # noqa: BLE001 - httpx.InvalidURL subclasses Exception
        raise McpRegistryError("the URL is not a valid URL: " + str(error)) from error
    if parsed.scheme not in ("http", "https"):
        raise McpRegistryError("the URL must start with http:// or https://")
    host = parsed.host or ""
    if not host:
        raise McpRegistryError("the URL must include a host")
    # Credentials in the URL become HTTP Basic auth and are stored in
    # mcp_servers.json, which must never hold a secret.
    if parsed.userinfo:
        raise McpRegistryError("the URL must not contain credentials")
    # An out-of-range port survives parsing and only fails at connect time.
    if parsed.port is not None and not (0 < parsed.port < 65536):
        raise McpRegistryError("the URL's port must be between 1 and 65535")
    # A query or fragment would be appended to the request path we build, so the
    # server would receive a different request than the user registered.
    if parsed.query or parsed.fragment:
        raise McpRegistryError("the URL must not contain a query string or a fragment")
    if any(char.isspace() for char in parsed.path):
        raise McpRegistryError("the URL path must not contain spaces")
    if not allow_remote and not _is_loopback(host):
        raise McpRegistryError(
            "only loopback MCP endpoints are allowed by default ("
            + host
            + "); set "
            + ALLOW_REMOTE_ENV
            + "=1 to allow a remote one"
        )
    return text.rstrip("/")


def validate_command(value: Any) -> str:
    """Check a stdio command resolves to a real, absolutely-located program.

    The command is **not** rewritten — the user's text is stored — but an
    unresolvable bare name is refused here at save time *and* re-checked at every
    spawn (`mcp_client`), because the registry file is hand-editable and PATH
    changes between save and spawn are exactly how a planted file gets executed.
    """
    text = str(value or "").strip()
    if not text:
        raise McpRegistryError("a command is required for a stdio MCP server")
    if len(text) > MAX_COMMAND:
        raise McpRegistryError("the command is too long")
    if os.path.isabs(text):
        # An absolute path is accepted as-is; pointing at a missing file is
        # refused here so the error is readable instead of a Popen traceback.
        if not os.path.isfile(text):
            raise McpRegistryError("the command does not exist: " + text)
        return text
    resolved = which_on_path(text)
    if resolved is None:
        raise McpRegistryError(
            "cannot run "
            + text
            + " by bare name: it is not on PATH. Pass an absolute path to the program."
        )
    return text


def _string_list(value: Any, label: str) -> list[str]:
    if value is None or value == "":
        return []
    if not isinstance(value, list):
        raise McpRegistryError(label + " must be a list of tool names")
    result: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if not text:
            raise McpRegistryError(label + " must not contain empty entries")
        if len(text) > MAX_TOOL_NAME_CHARS:
            raise McpRegistryError(label + " entries must be at most " + str(MAX_TOOL_NAME_CHARS) + " characters")
        result.append(text)
    if len(result) > MAX_TOOL_LIST_ENTRIES:
        raise McpRegistryError(label + " must hold at most " + str(MAX_TOOL_LIST_ENTRIES) + " entries")
    return result


def _validate_env(value: Any) -> dict[str, str]:
    if value is None or value == "":
        return {}
    if not isinstance(value, dict):
        raise McpRegistryError("env must be an object mapping variable names to values")
    env: dict[str, str] = {}
    for key, item in value.items():
        key_text = str(key)
        if not key_text.strip():
            raise McpRegistryError("env keys must not be empty")
        if len(key_text) > MAX_ENV_KEY_CHARS:
            raise McpRegistryError("env keys must be at most " + str(MAX_ENV_KEY_CHARS) + " characters")
        # Scalars are coerced (`8080` typed as a number still means "8080");
        # anything structured (list/dict/null) is refused rather than stringified
        # into something the user did not write.
        if isinstance(item, str):
            env[key_text] = item
        elif isinstance(item, bool):
            env[key_text] = "true" if item else "false"
        elif isinstance(item, (int, float)):
            env[key_text] = str(item)
        else:
            raise McpRegistryError("the value of env entry " + key_text + " must be a string")
        if len(env[key_text]) > MAX_ENV_VALUE_CHARS:
            raise McpRegistryError("the value of env entry " + key_text + " is too long")
    if len(env) > MAX_ENV_ENTRIES:
        raise McpRegistryError("env must hold at most " + str(MAX_ENV_ENTRIES) + " entries")
    return env


def _validate_args(value: Any) -> list[str]:
    if value is None or value == "":
        return []
    if not isinstance(value, list):
        raise McpRegistryError("args must be a list of strings")
    args: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise McpRegistryError("every argument must be a string")
        if len(item) > MAX_ARG_CHARS:
            raise McpRegistryError("arguments must be at most " + str(MAX_ARG_CHARS) + " characters")
        args.append(item)
    if len(args) > MAX_ARGS:
        raise McpRegistryError("args must hold at most " + str(MAX_ARGS) + " entries")
    return args


def _validate_timeout(value: Any) -> float:
    if value is None or value == "":
        return TIMEOUT_DEFAULT
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise McpRegistryError("timeout_seconds must be a number")
    timeout = float(value)
    if not math.isfinite(timeout):
        raise McpRegistryError("timeout_seconds must be a finite number")
    return min(TIMEOUT_MAX, max(TIMEOUT_MIN, timeout))


def validate_server(payload: dict[str, Any]) -> McpServer:
    """Build a validated `McpServer` from a request body.

    Unknown `type` values are refused rather than defaulted: guessing would
    decide whether a process is spawned or a network call is made, silently.
    """
    if not isinstance(payload, dict):
        raise McpRegistryError("an MCP server record must be an object")

    server_type = payload.get("type")
    if not isinstance(server_type, str) or server_type not in SERVER_TYPES:
        raise McpRegistryError("type must be one of: " + ", ".join(sorted(SERVER_TYPES)))

    name = str(payload.get("name") or "").strip()
    if not name:
        raise McpRegistryError("a name is required")
    if len(name) > MAX_NAME:
        raise McpRegistryError("the name must be at most " + str(MAX_NAME) + " characters")

    server_id = str(payload.get("id") or "").strip()
    if not server_id:
        server_id = "mcp_" + uuid.uuid4().hex[:12]
    elif not server_id.replace("_", "").replace("-", "").isalnum():
        raise McpRegistryError("invalid server id")

    if server_type == TYPE_STDIO:
        command = validate_command(payload.get("command"))
        url = ""
    else:
        command = ""
        url = validate_url(payload.get("url"), allow_remote=_allow_remote())

    enabled = payload.get("enabled", False)
    if enabled is None:
        enabled = False
    if not isinstance(enabled, bool):
        raise McpRegistryError("enabled must be a boolean")

    return McpServer(
        id=server_id,
        name=name,
        type=server_type,
        command=command,
        args=_validate_args(payload.get("args")),
        env=_validate_env(payload.get("env")),
        url=url,
        timeout_seconds=_validate_timeout(payload.get("timeout_seconds")),
        enabled=enabled,
        disabled_tools=_string_list(payload.get("disabled_tools"), "disabled_tools"),
        disabled_auto_approve_tools=_string_list(
            payload.get("disabled_auto_approve_tools"), "disabled_auto_approve_tools"
        ),
    )


def _tolerant_timeout(value: Any) -> float:
    """Clamp a file-provided timeout; junk reads as the default, never as 0."""
    try:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return TIMEOUT_DEFAULT
        timeout = float(value)
        if not math.isfinite(timeout):
            return TIMEOUT_DEFAULT
        return min(TIMEOUT_MAX, max(TIMEOUT_MIN, timeout))
    except (TypeError, ValueError, OverflowError):
        return TIMEOUT_DEFAULT


def _server_from_dict(item: dict[str, Any]) -> McpServer:
    """Build a server from a file entry, tolerating a hand-edited shape.

    Raises on structurally impossible entries (no id, unknown type); `list_servers`
    skips those so one poisoned entry cannot take the whole registry down.
    """
    raw_probe = item.get("last_probe")
    if not isinstance(raw_probe, dict):
        raw_probe = None
    return McpServer(
        id=str(item["id"]),
        name=str(item.get("name") or ""),
        type=str(item["type"]),
        command=str(item.get("command") or ""),
        args=[str(arg) for arg in (item.get("args") or [])],
        env={str(key): str(value) for key, value in (item.get("env") or {}).items()},
        url=str(item.get("url") or ""),
        timeout_seconds=_tolerant_timeout(item.get("timeout_seconds")),
        enabled=bool(item.get("enabled")),
        disabled_tools=[str(tool) for tool in (item.get("disabled_tools") or [])],
        disabled_auto_approve_tools=[
            str(tool) for tool in (item.get("disabled_auto_approve_tools") or [])
        ],
        created_at=str(item.get("created_at") or _utc_now_iso()),
        last_probe=raw_probe,
    )


def list_servers() -> list[McpServer]:
    path = _registry_path()
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        # A corrupt registry must not break the launcher: the caller sees "no
        # servers" and can re-add. The file is left in place for inspection
        # rather than deleted, and the next upsert rebuilds a valid one.
        # `RecursionError` is **not** a `ValueError`: deeply nested JSON raises it
        # from the decoder (the exact hole engine_registry had to patch).
        return []
    items = raw.get("servers") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return []

    servers: list[McpServer] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            server = _server_from_dict(item)
        except (KeyError, TypeError, ValueError, OverflowError):
            # One poisoned entry (missing id, wrong type) skips alone instead of
            # poisoning the list.
            continue
        if server.type not in SERVER_TYPES:
            continue
        servers.append(server)
    return servers


def save_servers(servers: list[McpServer]) -> None:
    payload = {"version": 1, "servers": [server.to_dict() for server in servers]}
    atomic_write_json(_registry_path(), payload)


def get_server(server_id: str) -> McpServer | None:
    for server in list_servers():
        if server.id == server_id:
            return server
    return None


def upsert(server: McpServer) -> McpServer:
    """Create or replace one server record, preserving probe history on update.

    The save-time gate re-checks the two invariants the file cannot be trusted to
    hold: a stdio command must resolve right now, and an HTTP URL must be
    loopback (or the remote opt-in must be set). Running them again here means
    even a caller that skipped `validate_server` cannot persist an unresolvable
    command or a remote URL — and a hand-edited file being re-saved through this
    path gets the same answer.
    """
    if not isinstance(server, McpServer):
        raise McpRegistryError("upsert expects an McpServer record")
    if server.type == TYPE_STDIO:
        server.command = validate_command(server.command)
        server.url = ""
    elif server.type in HTTP_TYPES:
        server.url = validate_url(server.url, allow_remote=_allow_remote())
    else:
        raise McpRegistryError("type must be one of: " + ", ".join(sorted(SERVER_TYPES)))

    servers = list_servers()
    for index, existing in enumerate(servers):
        if existing.id != server.id:
            continue
        # History is the caller's, not the submitter's: created_at and the last
        # probe outcome survive a re-save (the engine_registry pattern).
        server.created_at = existing.created_at
        server.last_probe = existing.last_probe
        servers[index] = server
        save_servers(servers)
        return server
    servers.append(server)
    save_servers(servers)
    return server


def delete_server(server_id: str) -> bool:
    servers = list_servers()
    remaining = [server for server in servers if server.id != server_id]
    if len(remaining) == len(servers):
        return False
    save_servers(remaining)
    return True


def set_enabled(server_id: str, enabled: bool) -> McpServer | None:
    servers = list_servers()
    for server in servers:
        if server.id != server_id:
            continue
        server.enabled = bool(enabled)
        save_servers(servers)
        return server
    return None


def record_probe(
    server_id: str,
    *,
    status: str,
    tool_count: int = 0,
    error: str | None = None,
) -> None:
    """Persist the outcome of a connectivity check.

    Stored so the servers page can show "last checked / last error" without
    probing again, and so a failed server stays visibly failed after a restart
    instead of silently looking healthy. Callers feed this the dict `probe()`
    returns: `record_probe(id, **mcp_client.probe(server))`.
    """
    if status not in PROBE_STATUSES:
        raise McpRegistryError("probe status must be one of: " + ", ".join(sorted(PROBE_STATUSES)))
    try:
        count = max(0, int(tool_count))
    except (TypeError, ValueError, OverflowError) as arg_error:
        raise McpRegistryError("probe tool_count must be an integer") from arg_error

    servers = list_servers()
    for server in servers:
        if server.id != server_id:
            continue
        text = str(error or "")[:MAX_PROBE_ERROR_CHARS]
        server.last_probe = {
            "status": status,
            "tool_count": count,
            "error": text or None,
            "at": _utc_now_iso(),
        }
        save_servers(servers)
        return
