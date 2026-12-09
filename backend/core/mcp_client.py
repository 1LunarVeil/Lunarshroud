"""Speak MCP: the stdio and HTTP transports behind the registry.

The registry (`core/mcp_registry.py`) stores *what* the user configured; this
module performs *one* JSON-RPC conversation with a server — `initialize`,
`tools/list`, `tools/call` — and nothing more. `core/mcp_tools.py` wires the
results into declarations and execution.

The contract, stated up front (mirroring `core/web_search.py`):

1. **Every failure is an `McpError`.** A dead process, a broken pipe, a
   non-JSON line, a mismatched response id, an HTTP 500, an oversized body, a
   timeout — all surface as `McpError` (or a subclass) with a readable message.
   Nothing raw (`OSError`, `httpx.InvalidURL`, `UnicodeEncodeError`, …) escapes,
   because a route that calls this must be able to render the failure instead of
   500-ing (AGENTS §2.39).
2. **`probe()` never raises.** It is a diagnostic: its whole job is to *report*
   what is wrong, so it catches everything and returns a status dict. Its shape
   matches `mcp_registry.record_probe`'s arguments.
3. **A bare command name is never executed** (AGENTS §2.1 / §2.37④). The
   registry validated the command at save time, but the file is hand-editable and
   PATH can change — so every spawn re-resolves through `which_on_path` (which
   never counts the CWD) and refuses an unresolvable name. A file planted in the
   backend's working directory can therefore never be picked up.
4. **Children get a sanitized environment.** `sanitized_child_env()` strips every
   `LUNARSHROUD_*` variable (case-insensitive) before the server's own env is
   merged **on top** — the user's configured value wins, the launcher's session
   token never flows through (AGENTS §2.4).
5. **No shell, no window.** `Popen(..., shell=False)` with a argv list and
   `CREATE_NO_WINDOW`; the working directory is DATA_DIR, not the backend's CWD
   (which is a user-writable install directory in packaged mode).
6. **Loopback by default for HTTP transports**, re-checked here even though the
   registry validates at save: the file is hand-editable, and defense in depth
   costs one parsed URL. `trust_env=False` and `follow_redirects=False` on every
   HTTP call — a loopback RPC must not detour through a system proxy (§2.10) or
   silently follow a redirect to a different host (§2.48).
7. **Bounded everything.** A hostile or broken server must not fill memory or
   hang the caller: every stdio line is capped at 1 MiB, a stdio session at
   32 MiB, an HTTP body at 1 MiB, stderr at 200 lines, and each conversation at
   a deadline that kills the whole child process tree on expiry.

Sessions are deliberately request-scoped: spawn → initialize → request → kill.
A long-lived daemon per server (with re-use and idle unload) is a later-wave
decision once the execution path knows its call frequency; per-call sessions
cannot leak processes because every exit path kills the tree.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

import config as _config
import httpx

from core import agent_commands, agent_kill
from core.agent_commands import minimal_child_env
from core.server_probe import which_on_path

# --------------------------------------------------------------------------
# Bounds and protocol constants.
# --------------------------------------------------------------------------

# The stdio framing is newline-delimited JSON-RPC (the MCP stdio transport:
# one message per line, no embedded newlines — `json.dumps` never emits raw
# newlines inside strings, so one `write` per message is safe).
PROTOCOL_VERSION = "2024-11-05"
CLIENT_NAME = "LunarShroud"

MAX_LINE_BYTES = 1024 * 1024  # 1 MiB per stdio line
MAX_SESSION_BYTES = 32 * 1024 * 1024  # 32 MiB per stdio session
MAX_STDERR_LINES = 200  # stderr tail kept for error messages
MAX_STDERR_TAIL_CHARS = 2000
MAX_HTTP_BODY_BYTES = 1024 * 1024  # 1 MiB per HTTP response body
MAX_BODY_EXCERPT_CHARS = 200
# A server advertising more tools than this is broken or hostile; refusing the
# list is honest, silently truncating would hide tools the model must not call.
MAX_TOOLS = 200

# Idle-session defaults. The registry clamps `timeout_seconds` into 5..300, but
# the file is hand-editable, so the client clamps too.
DEFAULT_TIMEOUT_SECONDS = 60.0
MIN_SERVER_TIMEOUT_SECONDS = 1.0
MAX_SERVER_TIMEOUT_SECONDS = 300.0

ALLOW_REMOTE_ENV = "LUNARSHROUD_ALLOW_REMOTE_ENGINES"

TYPE_STDIO = "stdio"
TYPE_SSE = "sse"
TYPE_STREAMABLE_HTTP = "streamableHttp"

# Ids within one HTTP conversation. Each HTTP call is a fresh handshake, so two
# fixed ids are enough (and the SSE parser matches on them explicitly).
HTTP_INITIALIZE_ID = 1
HTTP_REQUEST_ID = 2


class McpError(Exception):
    """A readable reason an MCP conversation failed; safe to show the user."""


class McpTimeoutError(McpError):
    """The server missed its deadline; the child process tree was killed."""


class McpProtocolError(McpError):
    """The server spoke, but not valid JSON-RPC we asked for."""


class McpTransportError(McpError):
    """The conversation never got far enough to be a protocol question."""


# --------------------------------------------------------------------------
# Spawn discipline (shared by every stdio conversation).
# --------------------------------------------------------------------------


def _resolve_command(raw: Any) -> str:
    """Resolve `argv[0]` to an absolute path, or refuse.

    Absolute paths are used as-is (existence is checked for a readable error);
    bare names go through `which_on_path`, which refuses relative `PATH` entries
    and **never counts the CWD** — a file planted in the backend's working
    directory cannot be picked up (AGENTS §2.37④, measured defect there).
    Relative paths with separators have no sensible anchor and are refused.
    """
    text = str(raw or "").strip()
    if not text:
        raise McpError("the MCP server has no command configured")
    if os.path.isabs(text):
        if not os.path.isfile(text):
            raise McpError("the MCP server command does not exist: " + text)
        # **A `.bat` / `.cmd` launcher hands argv to `cmd.exe`.** `CreateProcess`
        # routes those images through the shell, so `%1` / `%VAR%` in the arguments
        # this registry configured are expanded — measured 2026-12-08: a batch that
        # only echoes `%1` created a file from a payload carried in its argument.
        # The MCP channel's premise is "arguments are data", so a shell image must
        # be refused exactly as `run_command` refuses it (one shared table).
        agent_commands.assert_executable_image(text, error=McpError)
        return text
    resolved = which_on_path(text)
    if resolved is None:
        raise McpError(
            "cannot run "
            + text
            + " by bare name: it is not on PATH. Pass an absolute path to the program."
        )
    # The bare-name branch resolves to an absolute path above; re-check the image
    # there too, or `mcp-server.cmd` on PATH would bypass the guard.
    agent_commands.assert_executable_image(resolved, error=McpError)
    return resolved


def _workdir() -> Path:
    """DATA_DIR — the child's working directory, chosen deliberately.

    * It exists by the time MCP runs (the registry already wrote there), so the
      spawn cannot fail on a missing directory.
    * It is **not** the backend's CWD: in packaged mode that is the user-writable
      install directory, and spawning children there is the exact resolution
      surface §2.37④ forbids. Not giving a child the launcher's CWD also keeps
      any relative-path accident contained.
    * MCP servers write caches and logs; anchoring them at DATA_DIR keeps those
      writes inside the launcher's own data area instead of scattering them
      wherever the launcher happened to be started from.
    """
    base = Path(_config.DATA_DIR)
    base.mkdir(parents=True, exist_ok=True)
    return base


def _child_env(server: Any) -> dict[str, str]:
    """Allow-listed base first, the server's configured env wins on conflicts.

    **Two things are inherited, and only two** (audit M16, 2026-11-29):

    1. `minimal_child_env()` — the same allow-list `agent_commands` uses for a
       model-chosen program (PATH, PATHEXT, the Windows directory variables, TEMP,
       the user profile). That is what a stdio server needs to *start*: resolve its
       own interpreter, find its runtime, write a temp file.
    2. The server's own `env` block from the registry, merged **after** so a
       user-configured value beats anything inherited — that ordering is what "the
       user configures this server" means.

    Everything else stops at the boundary. The previous version used
    `sanitized_child_env()`, which removes `LUNARSHROUD_*` and passes **everything
    else** — so an `OPENAI_API_KEY` (or a cloud credential, or a GitHub token) sitting
    in the launcher's environment was handed to every third-party MCP server. The
    token was protected; the user's other secrets were not. §2.4's rule was never
    "strip our own token", it was "a third-party program must not read the launcher's
    credentials", and a deny-list cannot enumerate those.

    The trade-off is deliberate and narrow: a server that needs an unusual variable
    declares it in its `env` block. That is a one-line change for the user, and it
    makes the dependency visible instead of ambient.

    `LUNARSHROUD_*` is additionally stripped from the merged result, because a
    registry `env` is hand-editable JSON and someone could paste the token into it.
    """
    merged = minimal_child_env()
    for key, value in (getattr(server, "env", None) or {}).items():
        name = str(key)
        # A user could paste the session token into their own registry entry; the
        # launcher's credentials are not part of "the server's configuration".
        if name.upper().startswith("LUNARSHROUD_"):
            continue
        merged[name] = str(value)
    return merged


def _spawn(server: Any) -> subprocess.Popen:
    command = _resolve_command(getattr(server, "command", ""))
    args = [str(arg) for arg in (getattr(server, "args", None) or [])]
    try:
        return subprocess.Popen(  # noqa: S603 - argv list, shell=False, sanitized env
            [command, *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env=_child_env(server),
            cwd=str(_workdir()),
        )
    except FileNotFoundError as error:
        raise McpError("the MCP server command does not exist: " + command) from error
    except OSError as error:
        raise McpError("the MCP server could not be started: " + str(error)) from error


# --------------------------------------------------------------------------
# stdio transport.
# --------------------------------------------------------------------------


class _LineReader(threading.Thread):
    """Owns the child's stdout pipe and is the only thread that closes it.

    AGENTS §2.14 rule 1: a pipe may only be closed by the thread reading it —
    any other thread's `close()` deadlocks against a blocked `readline()`. This
    thread enforces the line and session byte budgets **while reading**, so a
    hostile server cannot allocate unbounded memory faster than the consumer
    can refuse it. A budget violation, EOF, and `OSError` (pipe killed) all
    become queue messages the consuming thread turns into `McpError`s.
    """

    def __init__(self, stream: Any, out_queue: queue.Queue[tuple[str, Any]]) -> None:
        super().__init__(daemon=True)
        self._stream = stream
        self._queue = out_queue
        self._session_bytes = 0

    def run(self) -> None:
        try:
            while True:
                # `readline(size)` reads at most `size` bytes, so a server that
                # streams a 100 MiB line never allocates more than the cap.
                raw = self._stream.readline(MAX_LINE_BYTES + 2)
                if not raw:
                    break  # EOF: the child exited or the pipe was closed.
                self._session_bytes += len(raw)
                content = raw.rstrip(b"\r\n")
                if len(content) > MAX_LINE_BYTES:
                    self._queue.put(
                        (
                            "error",
                            McpError(
                                "the MCP server sent a single line longer than the "
                                + format(MAX_LINE_BYTES, "d")
                                + "-byte line budget"
                            ),
                        )
                    )
                    break
                if self._session_bytes > MAX_SESSION_BYTES:
                    self._queue.put(
                        (
                            "error",
                            McpError(
                                "the MCP server session exceeded the "
                                + format(MAX_SESSION_BYTES, "d")
                                + "-byte budget"
                            ),
                        )
                    )
                    break
                if not content:
                    continue  # blank lines are framing noise, not messages
                self._queue.put(("line", raw))
        except (OSError, ValueError):
            # The pipe was closed by a kill; expected on the stop path.
            pass
        finally:
            try:
                self._stream.close()
            except OSError:
                pass
            self._queue.put(("eof", None))


class _StderrReader(threading.Thread):
    """Drains stderr into a bounded deque so it can neither block nor balloon.

    A chatty server that fills the stderr pipe without a reader would deadlock
    the child; a hostile one could stream gigabytes. Bounded at 200 lines, kept
    only to explain failures.
    """

    def __init__(self, stream: Any) -> None:
        super().__init__(daemon=True)
        self._stream = stream
        self._lines: deque[str] = deque(maxlen=MAX_STDERR_LINES)
        self._lock = threading.Lock()

    def run(self) -> None:
        try:
            for raw in iter(self._stream.readline, b""):
                with self._lock:
                    self._lines.append(raw.decode("utf-8", "replace").rstrip("\r\n"))
        except (OSError, ValueError):
            pass
        finally:
            try:
                self._stream.close()
            except OSError:
                pass

    def tail(self) -> str:
        with self._lock:
            text = "\n".join(self._lines)
        return text[-MAX_STDERR_TAIL_CHARS:]


class _StdioSession:
    """One request-scoped stdio conversation.

    Every public path runs `spawn → initialize → notifications/initialized →
    request → close`, and `close()` always terminates: it closes **stdin** (the
    one pipe the main thread owns — the reader threads own stdout/stderr), waits
    briefly for an orderly exit, then kills the process tree, so a server that
    spawned grandchildren cannot outlive the call.
    """

    def __init__(self, server: Any, timeout: float) -> None:
        self._deadline = time.monotonic() + max(0.1, float(timeout))
        self._process = _spawn(server)
        self._queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._stdout_reader = _LineReader(self._process.stdout, self._queue)
        self._stderr_reader = _StderrReader(self._process.stderr)
        self._stdout_reader.start()
        self._stderr_reader.start()
        self._next_id = 1

    # -- sending -----------------------------------------------------------

    def _send(self, message: dict[str, Any]) -> None:
        stream = self._process.stdin
        if stream is None:
            raise McpTransportError("the MCP server's stdin is not available")
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise McpTimeoutError("the MCP session ran out of time before the request was sent")
        payload = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
        # A child that stops reading stdin would block a plain `write()` on a
        # full pipe forever — the deadline could never fire. The write runs in a
        # throwaway thread so the wait stays bounded.
        done = threading.Event()
        failures: list[Exception] = []

        def _write() -> None:
            try:
                stream.write(payload)
                stream.flush()
            except (OSError, ValueError) as error:  # pipe closed / already closed
                failures.append(error)
            finally:
                done.set()

        writer = threading.Thread(target=_write, daemon=True)
        writer.start()
        if not done.wait(timeout=max(0.1, remaining)):
            raise McpTimeoutError(
                "the MCP server stopped reading its input; gave up at the session timeout"
            )
        if failures:
            raise McpTransportError("the MCP server stopped accepting input: " + str(failures[0]))

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        request_id = self._next_id
        self._next_id += 1
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        return self._wait_for(request_id, method)

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    # -- receiving ---------------------------------------------------------

    def _wait_for(self, request_id: int, method: str) -> dict[str, Any]:
        while True:
            remaining = self._deadline - time.monotonic()
            if remaining <= 0:
                raise McpTimeoutError(
                    "the MCP server did not answer "
                    + method
                    + " within the session timeout. server stderr:\n"
                    + (self._stderr_reader.tail() or "(nothing)")
                )
            try:
                kind, payload = self._queue.get(timeout=remaining)
            except queue.Empty:
                raise McpTimeoutError(
                    "the MCP server did not answer "
                    + method
                    + " within the session timeout. server stderr:\n"
                    + (self._stderr_reader.tail() or "(nothing)")
                ) from None
            if kind == "error":
                raise payload  # an McpError the reader thread already built
            if kind == "eof":
                raise McpTransportError(
                    "the MCP server closed its output before answering "
                    + method
                    + ". server stderr:\n"
                    + (self._stderr_reader.tail() or "(nothing)")
                )
            message = _decode_line(payload)
            if not isinstance(message, dict):
                raise McpProtocolError("the MCP server sent a JSON value that is not an object")
            if message.get("id") == request_id:
                error = message.get("error")
                if error is not None:
                    raise McpProtocolError(
                        "the MCP server returned an error for "
                        + method
                        + ": "
                        + _error_text(error)
                    )
                return message
            if "method" not in message and ("result" in message or "error" in message):
                # A response-shaped message for an id we did not ask: the stream
                # is out of sync and continuing would pair answers with the
                # wrong questions.
                raise McpProtocolError(
                    "the MCP server answered request id "
                    + repr(message.get("id"))
                    + " while "
                    + str(request_id)
                    + " was in flight"
                )
            # Anything else is server-initiated (notifications or requests we
            # did not ask for); one-shot sessions just ignore them.

    # -- teardown ----------------------------------------------------------

    def close(self) -> None:
        try:
            if self._process.stdin is not None:
                self._process.stdin.close()
        except OSError:
            pass
        try:
            self._process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            # Tree kill, not just the direct child (AGENTS §2.14 rule 2): a
            # grandchild holding the stdout pipe would keep the reader pinned.
            agent_kill.kill_process_tree(self._process.pid)
            try:
                self._process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
        self._stdout_reader.join(timeout=2)
        self._stderr_reader.join(timeout=2)


def _decode_line(raw: bytes) -> Any:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise McpProtocolError("the MCP server sent a line that is not UTF-8") from error
    try:
        return json.loads(text)
    except ValueError as error:
        raise McpProtocolError("the MCP server sent a line that is not JSON") from error


def _error_text(error: Any) -> str:
    if isinstance(error, dict):
        return str(error.get("message") or error)[:MAX_BODY_EXCERPT_CHARS]
    return str(error)[:MAX_BODY_EXCERPT_CHARS]


def _initialize(session: _StdioSession) -> dict[str, Any]:
    reply = session.request(
        "initialize",
        {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": CLIENT_NAME, "version": _client_version()},
        },
    )
    # The reply's protocolVersion/capabilities are the server's business; a
    # one-shot session does not negotiate, it just tells the server we are done.
    session.notify("notifications/initialized", {})
    return reply


def _client_version() -> str:
    # Informational only — the handshake does not depend on the exact string,
    # and importing `main` for APP_VERSION would drag the whole app in.
    return os.environ.get("LUNARSHROUD_APP_VERSION", "").strip() or "unknown"


def _effective_timeout(server: Any, timeout: float | None) -> float:
    """Resolve the per-call timeout.

    An explicit `timeout` argument is the caller's decision and is used as-is
    (tests use sub-second values). Otherwise the registry's `timeout_seconds` is
    clamped — the file is hand-editable, and `999999` there must not mean "wait
    forever".
    """
    if timeout is not None:
        try:
            value = float(timeout)
        except (TypeError, ValueError) as error:
            raise McpError("timeout must be a number") from error
        if not value > 0:
            raise McpError("timeout must be positive")
        return value
    try:
        value = float(getattr(server, "timeout_seconds", None))
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_SECONDS
    if not value > 0:
        return DEFAULT_TIMEOUT_SECONDS
    return min(MAX_SERVER_TIMEOUT_SECONDS, max(MIN_SERVER_TIMEOUT_SECONDS, value))


def call_stdio(server: Any, method: str, params: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
    """Run one JSON-RPC request against a stdio server; returns its response."""
    session = _StdioSession(server, _effective_timeout(server, timeout))
    try:
        _initialize(session)
        return session.request(method, params)
    finally:
        session.close()


def list_stdio_tools(server: Any, timeout: float | None = None) -> list[dict[str, Any]]:
    reply = call_stdio(server, "tools/list", {}, timeout)
    return _tools_from_result(reply.get("result"))


def list_stdio_resources(server: Any, timeout: float | None = None) -> list[dict[str, Any]]:
    reply = call_stdio(server, "resources/list", {}, timeout)
    return _resources_from_result(reply.get("result"))


def read_stdio_resource(
    server: Any, uri: str, timeout: float | None = None
) -> dict[str, Any]:
    reply = call_stdio(server, "resources/read", {"uri": uri}, timeout)
    return _resource_from_result(reply.get("result"))


def _tools_from_result(result: Any) -> list[dict[str, Any]]:
    if not isinstance(result, dict):
        raise McpProtocolError("the tools/list response has no result object")
    tools = result.get("tools")
    if not isinstance(tools, list):
        raise McpProtocolError("the tools/list result does not contain a tools list")
    if len(tools) > MAX_TOOLS:
        raise McpError(
            "the server advertised "
            + str(len(tools))
            + " tools, above the "
            + str(MAX_TOOLS)
            + "-tool budget; refusing to list them"
        )
    parsed: list[dict[str, Any]] = []
    for tool in tools:
        if not isinstance(tool, dict):
            raise McpProtocolError("the tools list contains an entry that is not an object")
        parsed.append(tool)
    return parsed


def _resources_from_result(result: Any) -> list[dict[str, Any]]:
    if not isinstance(result, dict):
        raise McpProtocolError("the resources/list response has no result object")
    resources = result.get("resources")
    if not isinstance(resources, list):
        # A server that does not implement the resources capability may answer
        # with an empty/absent list instead of an error. Reporting "no resources"
        # is honest there; inventing tool-shaped entries would not be.
        if resources is None:
            return []
        raise McpProtocolError("the resources/list result does not contain a resources list")
    if len(resources) > MAX_TOOLS:
        raise McpError(
            "the server advertised "
            + str(len(resources))
            + " resources, above the listing budget; refusing to list them"
        )
    parsed: list[dict[str, Any]] = []
    for resource in resources:
        if not isinstance(resource, dict):
            raise McpProtocolError("the resources list contains an entry that is not an object")
        parsed.append(resource)
    return parsed


def _resource_from_result(result: Any) -> dict[str, Any]:
    """Normalize one `resources/read` result.

    Text contents are concatenated; a binary (`blob`) content is **not** decoded
    into the model's context — the caller receives `binary: true` and a byte
    estimate instead, because base64 of a multi-megabyte file is not something a
    tool result should carry.
    """
    if not isinstance(result, dict):
        raise McpProtocolError("the resources/read response has no result object")
    contents = result.get("contents")
    if not isinstance(contents, list):
        raise McpProtocolError("the resources/read result does not contain a contents list")
    texts: list[str] = []
    mime_type = ""
    uri = ""
    binary = False
    blob_bytes = 0
    for entry in contents:
        if not isinstance(entry, dict):
            continue
        if not uri:
            uri = str(entry.get("uri") or "")
        if not mime_type:
            mime_type = str(entry.get("mimeType") or "")
        text = entry.get("text")
        if isinstance(text, str):
            texts.append(text)
            continue
        if isinstance(entry.get("blob"), str):
            binary = True
            # base64 length ≈ 4/3 of the byte length; report the estimate, never
            # the payload itself.
            blob_bytes += (len(entry["blob"]) // 4) * 3
    return {
        "uri": uri,
        "mime_type": mime_type,
        "text": "\n".join(texts),
        "binary": binary,
        "binary_bytes": blob_bytes,
    }


# --------------------------------------------------------------------------
# HTTP transport (sse / streamableHttp).
# --------------------------------------------------------------------------


def _allow_remote() -> bool:
    return os.environ.get(ALLOW_REMOTE_ENV, "").strip() in ("1", "true", "yes")


def _is_loopback(host: str) -> bool:
    import ipaddress

    if host in {"localhost", "::1"}:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _validated_url(server: Any) -> str:
    """Re-check the URL at call time; the registry's save-time check does not
    cover a hand-edited file, and the loopback policy is cheap to re-assert."""
    text = str(getattr(server, "url", "") or "").strip()
    if not text:
        raise McpError("the MCP server has no URL configured")
    try:
        parsed = httpx.URL(text)
    except Exception as error:  # noqa: BLE001 - httpx.InvalidURL subclasses Exception
        raise McpError("the MCP server URL is not a valid URL: " + str(error)) from error
    if parsed.scheme not in ("http", "https"):
        raise McpError("the MCP server URL must start with http:// or https://")
    host = parsed.host or ""
    if not host:
        raise McpError("the MCP server URL must include a host")
    if not _allow_remote() and not _is_loopback(host):
        raise McpError(
            "only loopback MCP endpoints are allowed ("
            + host
            + "); set "
            + ALLOW_REMOTE_ENV
            + "=1 to allow a remote one"
        )
    return text.rstrip("/")


def _rpc_body(request_id: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}


def _post(url: str, body: dict[str, Any], timeout: float, session_id: str) -> httpx.Response:
    """POST one JSON-RPC request and return a **bounded** response.

    The body is read with a hard byte budget enforced **while streaming** (audit
    follow-up, 2026-11-30). The previous version checked
    `len(response.content) > MAX_HTTP_BODY_BYTES` *after* `httpx` had already
    buffered the whole body, so an endpoint answering with 500 MiB cost 500 MiB of
    memory before the budget was consulted — a post-mortem, not a limit. `httpx.post`
    always buffers, so this uses a client plus `stream()`.

    A `Content-Length` that already exceeds the budget is refused before reading a
    single chunk (the cheap path). A chunked response with no declared length is
    stopped at the first chunk that crosses the line.
    """
    headers = {"Accept": "application/json, text/event-stream"}
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    try:
        with httpx.Client(
            timeout=timeout,
            # Loopback RPC must not detour through a system proxy: dead
            # Clash/V2Ray leftovers would turn "server answered" into a 30 s
            # timeout (AGENTS §2.10).
            trust_env=False,
            # A redirect would move the request to a host the loopback check
            # above never saw (AGENTS §2.48's redirect reasoning).
            follow_redirects=False,
        ) as client:
            with client.stream("POST", url, json=body, headers=headers) as response:
                declared = response.headers.get("content-length") or ""
                if declared.isdigit() and int(declared) > MAX_HTTP_BODY_BYTES:
                    raise McpError(
                        "the MCP endpoint returned an oversized response (budget: "
                        + format(MAX_HTTP_BODY_BYTES, "d")
                        + " bytes)"
                    )
                buffer = bytearray()
                for chunk in response.iter_bytes():
                    buffer.extend(chunk)
                    if len(buffer) > MAX_HTTP_BODY_BYTES:
                        raise McpError(
                            "the MCP endpoint returned an oversized response (budget: "
                            + format(MAX_HTTP_BODY_BYTES, "d")
                            + " bytes)"
                        )
                if not 200 <= response.status_code < 300:
                    raise McpError(
                        "the MCP endpoint returned HTTP "
                        + str(response.status_code)
                        + ": "
                        + bytes(buffer[:MAX_BODY_EXCERPT_CHARS]).decode(
                            "utf-8", errors="replace"
                        )
                    )
                return httpx.Response(
                    status_code=response.status_code,
                    headers=response.headers,
                    content=bytes(buffer),
                    request=response.request,
                )
    except httpx.HTTPError as error:
        raise McpTransportError("the MCP endpoint could not be reached: " + str(error)) from error


def _parse_http_response(response: httpx.Response, request_id: int) -> dict[str, Any]:
    content_type = response.headers.get("content-type", "").lower()
    text = response.text
    if "text/event-stream" in content_type:
        return _response_from_sse(text, request_id)
    try:
        message = json.loads(text)
    except ValueError:
        if not text.strip():
            raise McpProtocolError(
                "the MCP endpoint returned an empty body where a response was expected"
            ) from None
        # Some servers stream SSE without the exact content type; try it before
        # declaring the body unreadable.
        return _response_from_sse(text, request_id)
    if not isinstance(message, dict):
        raise McpProtocolError("the MCP endpoint returned a JSON value that is not an object")
    return _check_response(message, request_id, "the MCP endpoint")


def _check_response(message: dict[str, Any], request_id: int, label: str) -> dict[str, Any]:
    message_id = message.get("id")
    if message_id != request_id:
        raise McpProtocolError(
            label + " answered request id " + repr(message_id) + " while " + str(request_id) + " was in flight"
        )
    error = message.get("error")
    if error is not None:
        raise McpProtocolError(label + " returned an error: " + _error_text(error))
    return message


def _response_from_sse(text: str, request_id: int) -> dict[str, Any]:
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("data:"):
            continue  # event:/id:/comment lines carry no payload we need
        payload = stripped[len("data:"):].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            message = json.loads(payload)
        except ValueError:
            continue  # a non-JSON fragment cannot be the answer
        if isinstance(message, dict) and message.get("id") == request_id:
            error = message.get("error")
            if error is not None:
                raise McpProtocolError("the MCP endpoint returned an error: " + _error_text(error))
            return message
    raise McpProtocolError("the SSE stream did not contain a response for the request")


def _http_initialize(url: str, timeout: float) -> str:
    """Run the initialize handshake; returns the session id the server assigned.

    Servers that do not use sessions simply do not send the header, and an empty
    string means "no session id" everywhere below.
    """
    response = _post(
        url,
        _rpc_body(
            HTTP_INITIALIZE_ID,
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": CLIENT_NAME, "version": _client_version()},
            },
        ),
        timeout,
        session_id="",
    )
    try:
        initialize_reply = response.json()
    except ValueError as error:
        raise McpProtocolError(
            "the MCP endpoint did not answer the initialize handshake with JSON: "
            + response.text[:MAX_BODY_EXCERPT_CHARS]
        ) from error
    _check_response(initialize_reply, HTTP_INITIALIZE_ID, "the MCP endpoint")
    session_id = response.headers.get("Mcp-Session-Id", "")
    # The initialized notification: most servers answer 202 Accepted with no
    # body, which `_post` accepts; a non-2xx is a real refusal and raises.
    _post(url, {"jsonrpc": "2.0", "method": "notifications/initialized"}, timeout, session_id)
    return session_id


def call_http(server: Any, method: str, params: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
    """Run one JSON-RPC request against an HTTP (sse / streamableHttp) server.

    Every call is a fresh handshake: initialize → notification → request. That
    is one round trip more than strictly needed, but it removes the question of
    session lifetime from this module entirely.
    """
    budget = _effective_timeout(server, timeout)
    url = _validated_url(server)
    session_id = _http_initialize(url, budget)
    response = _post(url, _rpc_body(HTTP_REQUEST_ID, method, params), budget, session_id)
    return _parse_http_response(response, HTTP_REQUEST_ID)


def list_http_tools(server: Any, timeout: float | None = None) -> list[dict[str, Any]]:
    reply = call_http(server, "tools/list", {}, timeout)
    return _tools_from_result(reply.get("result"))


def list_http_resources(server: Any, timeout: float | None = None) -> list[dict[str, Any]]:
    reply = call_http(server, "resources/list", {}, timeout)
    return _resources_from_result(reply.get("result"))


def read_http_resource(
    server: Any, uri: str, timeout: float | None = None
) -> dict[str, Any]:
    reply = call_http(server, "resources/read", {"uri": uri}, timeout)
    return _resource_from_result(reply.get("result"))


# --------------------------------------------------------------------------
# Public dispatch surface.
# --------------------------------------------------------------------------


def _report_only(error: Exception, action: str) -> McpError:
    """Wrap anything unexpected into an McpError with the original text.

    A diagnostic boundary must report, not raise (AGENTS §2.39.2): `httpx`
    raises several exception types that are *not* `HTTPError` (InvalidURL), and
    env values with non-ASCII bytes raise `UnicodeEncodeError` from header
    encoding — none of those may become a raw 500 later.
    """
    return McpError(action + ": " + str(error))


def initialize_and_list(server: Any, timeout: float | None = None) -> list[dict[str, Any]]:
    """Connect to the server, initialize, and return its advertised tools."""
    try:
        kind = str(getattr(server, "type", ""))
        if kind == TYPE_STDIO:
            return list_stdio_tools(server, timeout)
        if kind in (TYPE_SSE, TYPE_STREAMABLE_HTTP):
            return list_http_tools(server, timeout)
        raise McpError("unknown MCP server type: " + (kind or "(empty)"))
    except McpError:
        raise
    except Exception as error:  # noqa: BLE001 - see _report_only
        raise _report_only(error, "the MCP server could not be contacted") from error


def list_resources(server: Any, timeout: float | None = None) -> list[dict[str, Any]]:
    """List one server's published resources (the MCP `resources` capability)."""
    try:
        kind = str(getattr(server, "type", ""))
        if kind == TYPE_STDIO:
            return list_stdio_resources(server, timeout)
        if kind in (TYPE_SSE, TYPE_STREAMABLE_HTTP):
            return list_http_resources(server, timeout)
        raise McpError("unknown MCP server type: " + (kind or "(empty)"))
    except McpError:
        raise
    except Exception as error:  # noqa: BLE001 - see _report_only
        raise _report_only(error, "the MCP server's resources could not be listed") from error


def read_resource(server: Any, uri: Any, timeout: float | None = None) -> dict[str, Any]:
    """Read one resource by uri; returns the normalized `resources/read` content."""
    text = str(uri or "").strip()
    if not text:
        raise McpError("a resource uri is required")
    try:
        kind = str(getattr(server, "type", ""))
        if kind == TYPE_STDIO:
            return read_stdio_resource(server, text, timeout)
        if kind in (TYPE_SSE, TYPE_STREAMABLE_HTTP):
            return read_http_resource(server, text, timeout)
        raise McpError("unknown MCP server type: " + (kind or "(empty)"))
    except McpError:
        raise
    except Exception as error:  # noqa: BLE001 - see _report_only
        raise _report_only(error, "the MCP resource could not be read") from error


def resolve_launch(server: Any) -> dict[str, Any]:
    """Resolve how this server would actually be launched — **without spawning**.

    The reference app makes the launch plan explicit (``mcpStdioLaunch`` /
    ``mcpLaunch``): the stored ``command`` may be a bare name, and the page should
    be able to show the absolute program, the full argv, the working directory
    and the environment **keys** it will receive. Never raises; a resolution
    failure is part of the report, because this feeds a display surface.
    """
    kind = str(getattr(server, "type", ""))
    report: dict[str, Any] = {
        "type": kind,
        "command": str(getattr(server, "command", "") or ""),
        "args": [str(arg) for arg in (getattr(server, "args", None) or [])],
        "cwd": "",
        "env_keys": [str(key) for key in (getattr(server, "env", None) or {})],
        "resolved_command": None,
        "error": None,
    }
    if kind == TYPE_STDIO:
        try:
            report["cwd"] = str(_workdir())
        except OSError as error:
            report["error"] = "the working directory is not available: " + str(error)
            return report
        try:
            report["resolved_command"] = _resolve_command(report["command"])
        except McpError as error:
            report["error"] = str(error)
        return report
    if kind in (TYPE_SSE, TYPE_STREAMABLE_HTTP):
        try:
            report["url"] = _validated_url(server)
        except McpError as error:
            report["url"] = str(getattr(server, "url", "") or "")
            report["error"] = str(error)
        return report
    report["error"] = "unknown MCP server type: " + (kind or "(empty)")
    return report


def call_tool(server: Any, tool_name: Any, arguments: Any, timeout: float | None = None) -> dict[str, Any]:
    """Call one tool and return the MCP `result` object."""
    name = str(tool_name or "").strip()
    if not name:
        raise McpError("a tool name is required")
    if not isinstance(arguments, dict):
        raise McpError("tool arguments must be an object")
    try:
        kind = str(getattr(server, "type", ""))
        if kind == TYPE_STDIO:
            reply = call_stdio(server, "tools/call", {"name": name, "arguments": arguments}, timeout)
        elif kind in (TYPE_SSE, TYPE_STREAMABLE_HTTP):
            reply = call_http(server, "tools/call", {"name": name, "arguments": arguments}, timeout)
        else:
            raise McpError("unknown MCP server type: " + (kind or "(empty)"))
    except McpError:
        raise
    except Exception as error:  # noqa: BLE001 - see _report_only
        raise _report_only(error, "the MCP tool call could not be completed") from error
    result = reply.get("result")
    if not isinstance(result, dict):
        raise McpProtocolError("the tools/call response has no result object")
    return result


def probe(server: Any, timeout: float | None = None) -> dict[str, Any]:
    """Check a server and report; **never raises**.

    Returns `{"status": "ok"|"error", "tool_count": int, "error": str|None}` —
    the exact argument shape of `mcp_registry.record_probe`, so a caller can
    write `mcp_registry.record_probe(server.id, **probe(server))`.
    """
    try:
        tools = initialize_and_list(server, timeout)
        return {"status": "ok", "tool_count": len(tools), "error": None}
    except McpError as error:
        return {"status": "error", "tool_count": 0, "error": str(error)}
    except Exception as error:  # noqa: BLE001 - the diagnostic must not raise
        return {"status": "error", "tool_count": 0, "error": _report_only(error, "unexpected failure").args[0]}
