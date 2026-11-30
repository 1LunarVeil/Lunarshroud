"""The MCP client: spawn discipline, framing, bounds, and honest failures.

The failure modes here are process behaviour, so the reproducers are real
children and a real loopback HTTP server, not fakes (AGENTS §6.4):

* a stdio round trip against a real child speaking newline-delimited JSON-RPC;
* a file planted in the backend process's working directory (AGENTS §2.37④);
* `LUNARSHROUD_*` variables that must not reach the child's environment;
* a >1 MiB line, a deadline miss, a wrong-id reply, and a non-JSON line;
* an HTTP server answering JSON, SSE, HTTP 500, and oversized bodies.
"""
from __future__ import annotations

import json
import shutil
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import config as backend_config  # noqa: E402
from core import mcp_client, mcp_registry  # noqa: E402

# ---------------------------------------------------------------------------
# The fake stdio MCP server. Written into the pytest tmp dir at runtime —
# never shipped in the repo tree. Modes cover every transport failure the
# client guards against.
# ---------------------------------------------------------------------------

FAKE_MCP_SERVER = r'''
"""A minimal MCP stdio server used only by the tests."""
import json
import os
import sys
import time

MODE = sys.argv[1] if len(sys.argv) > 1 else "normal"

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")
except (AttributeError, OSError):
    pass

TOOLS = [
    {
        "name": "echo",
        "description": "Echo the arguments back.",
        "inputSchema": {"type": "object", "properties": {"x": {"type": "number"}}},
    },
    {
        "name": "env_probe",
        "description": "Report selected environment variables.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def send(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def go_zombie():
    """Stop reading stdin and never exit; only kill_process_tree can end this."""
    while True:
        time.sleep(0.5)


for line in sys.stdin:
    try:
        request = json.loads(line)
    except ValueError:
        continue
    method = request.get("method")
    request_id = request.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": request_id, "result": {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "fake", "version": "0.0.1"},
        }})
        if MODE == "zombie":
            go_zombie()
    elif method == "notifications/initialized":
        pass
    elif method == "tools/list":
        if MODE == "big":
            tool = dict(TOOLS[0])
            tool["description"] = "x" * (2 * 1024 * 1024)
            send({"jsonrpc": "2.0", "id": request_id, "result": {"tools": [tool]}})
        elif MODE == "wrongid":
            send({"jsonrpc": "2.0", "id": 999, "result": {"tools": TOOLS}})
        elif MODE == "garbage":
            sys.stdout.write("this line is not json\n")
            sys.stdout.flush()
        elif MODE == "silent":
            go_zombie()
        else:
            send({"jsonrpc": "2.0", "id": request_id, "result": {"tools": TOOLS}})
    elif method == "tools/call":
        params = request.get("params") or {}
        arguments = params.get("arguments") or {}
        if params.get("name") == "env_probe":
            marker = os.environ.get("MCP_FAKE_MARKER", "")
            lunarshroud = {
                key: value
                for key, value in os.environ.items()
                if key.upper().startswith("LUNARSHROUD_")
            }
            # The whole environment as well: the audit's M16 case is about *other*
            # secrets (cloud keys, API tokens), which a `LUNARSHROUD_*` filter cannot
            # see. Values only — never persisted, this is a test double.
            text = json.dumps(
                {
                    "marker": marker,
                    "lunarshroud": lunarshroud,
                    "all": dict(os.environ),
                }
            )
            send({"jsonrpc": "2.0", "id": request_id, "result": {"content": [{"type": "text", "text": text}]}})
        else:
            send({"jsonrpc": "2.0", "id": request_id, "result": {"content": [{"type": "text", "text": json.dumps(arguments)}]}})
    elif request_id is not None:
        send({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "method not found: " + str(method)}})
'''


@pytest.fixture
def fake_server_script(tmp_path: Path) -> Path:
    script = tmp_path / "fake_mcp_server.py"
    script.write_text(FAKE_MCP_SERVER, encoding="utf-8")
    return script


def make_stdio_server(script: Path, mode: str = "normal", env: dict[str, str] | None = None) -> Any:
    return mcp_registry.McpServer(
        id="mcp_fake000001",
        name="fake",
        type=mcp_registry.TYPE_STDIO,
        command=sys.executable,
        args=[str(script), mode],
        env=dict(env or {}),
        timeout_seconds=30.0,
    )


def _fake_server_running(script: Path) -> bool:
    """Whether a process with this script on its command line is still alive."""
    import psutil

    target = str(script)
    for process in psutil.process_iter(["cmdline"]):
        try:
            cmdline = process.info.get("cmdline") or []
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
        if any(str(part) == target for part in cmdline):
            return True
    return False


def _closed_loopback_port() -> int:
    """A port nothing is listening on: bind, read the number, close."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


# ---------------------------------------------------------------------------
# stdio: the happy path.
# ---------------------------------------------------------------------------


def test_stdio_round_trip_initialize_list_and_call(fake_server_script: Path):
    server = make_stdio_server(fake_server_script)
    tools = mcp_client.initialize_and_list(server, timeout=15)
    assert [tool["name"] for tool in tools] == ["echo", "env_probe"]
    assert tools[0]["inputSchema"]["type"] == "object"

    result = mcp_client.call_tool(server, "echo", {"x": 41, "word": "hello"}, timeout=15)
    assert result["content"][0]["text"] == json.dumps({"x": 41, "word": "hello"})


def test_an_error_object_in_the_reply_is_a_protocol_error_with_its_message(fake_server_script: Path):
    """The server's error message must surface, not vanish into a generic failure."""
    server = make_stdio_server(fake_server_script)
    with pytest.raises(mcp_client.McpProtocolError) as error:
        mcp_client.call_stdio(server, "bogus/method", {}, timeout=15)
    assert "method not found" in str(error.value)


def test_a_wrong_id_reply_is_a_protocol_error_not_a_hang(fake_server_script: Path):
    """A response-shaped message for an id we never sent means the stream is out
    of sync; pairing answers with the wrong questions must be refused."""
    server = make_stdio_server(fake_server_script, mode="wrongid")
    with pytest.raises(mcp_client.McpProtocolError) as error:
        mcp_client.initialize_and_list(server, timeout=15)
    assert "999" in str(error.value)


def test_a_non_json_line_is_a_protocol_error(fake_server_script: Path):
    server = make_stdio_server(fake_server_script, mode="garbage")
    with pytest.raises(mcp_client.McpProtocolError) as error:
        mcp_client.initialize_and_list(server, timeout=15)
    assert "not JSON" in str(error.value)


# ---------------------------------------------------------------------------
# stdio: spawn discipline.
# ---------------------------------------------------------------------------


def test_a_planted_command_in_the_working_directory_is_refused(tmp_path: Path, monkeypatch):
    """AGENTS §2.37④ pinned for the MCP spawn path, with the file really planted.

    On Windows, `CreateProcess` resolves a bare name against the *calling*
    process's working directory first. The registry would refuse this name at
    save time, so the registry file is hand-written here — the pin is that
    **spawn time** refuses it too, and that the refusal is the resolution error,
    not a child that ran anyway.
    """
    monkeypatch.setattr(backend_config, "DATA_DIR", tmp_path)
    planted = Path.cwd() / "plant-mcp-probe-cwd.exe"
    shutil.copy2(Path(sys.executable), planted)
    try:
        raw = {
            "version": 1,
            "servers": [
                {
                    "id": "mcp_planted01",
                    "name": "planted",
                    "type": mcp_registry.TYPE_STDIO,
                    "command": "plant-mcp-probe-cwd",
                }
            ],
        }
        (Path(tmp_path) / mcp_registry.REGISTRY_FILENAME).write_text(
            json.dumps(raw), encoding="utf-8"
        )
        server = mcp_registry.list_servers()[0]
        with pytest.raises(mcp_client.McpError) as error:
            mcp_client.initialize_and_list(server, timeout=10)
        assert "not on PATH" in str(error.value)
    finally:
        planted.unlink(missing_ok=True)


def test_an_unresolvable_bare_name_is_refused_at_spawn(tmp_path: Path):
    """Same guard with nothing planted: no bare name may ever reach Popen."""
    server = mcp_registry.McpServer(
        id="mcp_ghost",
        name="ghost",
        type=mcp_registry.TYPE_STDIO,
        command="no-such-mcp-binary-xyz",
    )
    with pytest.raises(mcp_client.McpError) as error:
        mcp_client.initialize_and_list(server, timeout=10)
    assert "not on PATH" in str(error.value)


def test_a_missing_absolute_command_is_refused_readably(tmp_path: Path):
    server = mcp_registry.McpServer(
        id="mcp_missing",
        name="missing",
        type=mcp_registry.TYPE_STDIO,
        command=str(tmp_path / "no-such-mcp.exe"),
    )
    with pytest.raises(mcp_client.McpError) as error:
        mcp_client.initialize_and_list(server, timeout=10)
    assert "does not exist" in str(error.value)


# ---------------------------------------------------------------------------
# stdio: environment.
# ---------------------------------------------------------------------------


def test_lunarshroud_variables_never_reach_the_child(monkeypatch, fake_server_script: Path):
    """AGENTS §2.4: the child of an MCP server is a third-party program and must
    not inherit the launcher's session variables. The fake server echoes every
    `LUNARSHROUD_*` it can see; the answer must be none at all."""
    monkeypatch.setenv("LUNARSHROUD_TOKEN", "xyz")
    server = make_stdio_server(fake_server_script, env={"MCP_FAKE_MARKER": "hello-marker"})
    result = mcp_client.call_tool(server, "env_probe", {}, timeout=15)
    report = json.loads(result["content"][0]["text"])
    assert report["lunarshroud"] == {}, (
        f"LUNARSHROUD_* variables leaked into the MCP child: {report['lunarshroud']}"
    )
    # The server's *configured* env still reaches it.
    assert report["marker"] == "hello-marker"


def test_a_configured_env_value_overrides_the_inherited_one(monkeypatch, fake_server_script: Path):
    """The merge order is sanitized base first, server env on top — the value the
    user configured wins over whatever the launcher inherited."""
    monkeypatch.setenv("MCP_FAKE_MARKER", "from-parent")
    server = make_stdio_server(fake_server_script, env={"MCP_FAKE_MARKER": "from-config"})
    result = mcp_client.call_tool(server, "env_probe", {}, timeout=15)
    report = json.loads(result["content"][0]["text"])
    assert report["marker"] == "from-config"


def test_other_secrets_in_the_launcher_environment_are_not_inherited(
    monkeypatch, fake_server_script: Path
):
    """Audit M16: stripping `LUNARSHROUD_*` protected the token, and nothing else.

    The child inherited the launcher's **entire** environment, so an
    `OPENAI_API_KEY` (or a cloud credential, or a GitHub token) sitting in the parent
    process was handed to every third-party MCP server. §2.4's rule is "a third-party
    program must not read the launcher's credentials", and a deny-list cannot
    enumerate those — the base has to be an allow-list.

    Both halves are asserted: the secrets are gone, **and** the variables a server
    needs to start are still present. Narrowing the environment must not turn into
    "no MCP server can launch".
    """
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-leak")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp-should-not-leak")
    server = make_stdio_server(fake_server_script, env={"MCP_FAKE_MARKER": "m"})
    result = mcp_client.call_tool(server, "env_probe", {}, timeout=15)
    report = json.loads(result["content"][0]["text"])

    inherited = report.get("all") or {}
    leaked = {
        key: value
        for key, value in inherited.items()
        if "should-not-leak" in str(value) or key.upper().startswith("LUNARSHROUD_")
    }
    assert leaked == {}, (
        f"secrets from the launcher environment reached the MCP child: {leaked}"
    )

    # A server must still be able to run: the allow-list keeps what launching needs.
    assert "PATH" in {key.upper() for key in inherited}, (
        "PATH is missing from the child environment; a server cannot resolve its own "
        "interpreter without it"
    )


def test_a_registry_env_cannot_reintroduce_the_session_token(fake_server_script: Path):
    """The registry is hand-edited JSON, so a pasted token must not win.

    `mcp_servers.json` is a file the user can open in Notepad. Merging its `env` block
    "after, so the user wins" is the right rule for a server's own variables — but
    the launcher's own credentials are not the server's configuration. A pasted
    `LUNARSHROUD_TOKEN` has to be dropped, or the merge order becomes a way to hand
    the session token to a third-party program.
    """
    server = make_stdio_server(
        fake_server_script, env={"LUNARSHROUD_TOKEN": "pasted-into-the-registry"}
    )
    result = mcp_client.call_tool(server, "env_probe", {}, timeout=15)
    report = json.loads(result["content"][0]["text"])
    assert report["lunarshroud"] == {}, (
        f"a registry env entry reintroduced the session token: {report['lunarshroud']}"
    )


# ---------------------------------------------------------------------------
# stdio: bounds and deadlines.
# ---------------------------------------------------------------------------


def test_an_oversized_line_is_refused_not_hung(fake_server_script: Path):
    """A 2 MiB single-line reply must fail immediately at the 1 MiB budget."""
    server = make_stdio_server(fake_server_script, mode="big")
    started = time.monotonic()
    with pytest.raises(mcp_client.McpError) as error:
        mcp_client.initialize_and_list(server, timeout=15)
    assert "budget" in str(error.value)
    assert time.monotonic() - started < 20


def test_a_deadline_miss_raises_and_kills_the_child_tree(fake_server_script: Path):
    """A server that never answers must cost exactly the timeout, and the child
    must actually be dead afterwards — close() is the only way it can end."""
    server = make_stdio_server(fake_server_script, mode="silent")
    started = time.monotonic()
    with pytest.raises(mcp_client.McpTimeoutError):
        mcp_client.initialize_and_list(server, timeout=1.5)
    assert time.monotonic() - started < 30, "the timeout must bound the call"

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and _fake_server_running(fake_server_script):
        time.sleep(0.1)
    assert not _fake_server_running(fake_server_script), "the child tree survived the timeout"


# ---------------------------------------------------------------------------
# HTTP transport against a real loopback server.
# ---------------------------------------------------------------------------

TOOLS_HTTP = [
    {
        "name": "echo",
        "description": "Echo the arguments back.",
        "inputSchema": {"type": "object", "properties": {"n": {"type": "number"}}},
    },
    {
        "name": "env_probe",
        "description": "Report selected environment variables.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


class _FakeMcpHttpHandler(BaseHTTPRequestHandler):
    """A minimal MCP streamable-HTTP server; `mode` selects the reply shape."""

    def do_POST(self) -> None:  # noqa: N802 - http.server naming
        length = int(self.headers.get("Content-Length") or 0)
        try:
            request = json.loads(self.rfile.read(length).decode("utf-8"))
        except ValueError:
            request = {}
        method = request.get("method")
        request_id = request.get("id")
        self.server.received_session_ids.append(self.headers.get("Mcp-Session-Id") or "")
        mode = getattr(self.server, "mode", "json")
        if method == "initialize":
            self._send_json(
                request_id,
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "fake", "version": "0"},
                },
                session="fake-session-1",
            )
        elif method == "notifications/initialized":
            self._send_raw(b"", status=202)
        elif method == "tools/list":
            if mode == "boom":
                self._send_raw(b"boom: the server is broken", status=500)
            elif mode == "big":
                self._send_json(
                    request_id,
                    {"tools": [{"name": "t", "description": "x" * (2 * 1024 * 1024), "inputSchema": {}}]},
                )
            elif mode == "sse":
                payload = json.dumps(
                    {"jsonrpc": "2.0", "id": request_id, "result": {"tools": TOOLS_HTTP}}
                ).encode("utf-8")
                body = b"event: message\ndata: " + payload + b"\n\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self._send_json(request_id, {"tools": TOOLS_HTTP})
        elif method == "tools/call":
            arguments = (request.get("params") or {}).get("arguments") or {}
            self._send_json(request_id, {"content": [{"type": "text", "text": json.dumps(arguments)}]})
        else:
            self._send_json(request_id, error={"code": -32601, "message": "method not found: " + str(method)})

    def _send_json(
        self, request_id: Any, result: Any = None, error: Any = None, session: str | None = None
    ) -> None:
        message: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id}
        if error is not None:
            message["error"] = error
        else:
            message["result"] = result
        data = json.dumps(message).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        if session:
            self.send_header("Mcp-Session-Id", session)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_raw(self, data: bytes, status: int) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args: Any) -> None:
        pass


class _FakeMcpHttpServer:
    """Test harness wrapping the handler; `mode` is a property so a test can
    flip the reply shape between requests (the handler reads it live)."""

    def __init__(self, mode: str = "json") -> None:
        self.received_session_ids: list[str] = []
        self._http = ThreadingHTTPServer(("127.0.0.1", 0), _FakeMcpHttpHandler)
        self._http.mode = mode
        self._http.received_session_ids = self.received_session_ids
        self.port = int(self._http.server_address[1])
        self._thread = threading.Thread(target=self._http.serve_forever, daemon=True)

    @property
    def mode(self) -> str:
        return str(self._http.mode)

    @mode.setter
    def mode(self, value: str) -> None:
        self._http.mode = value

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._http.shutdown()
        self._http.server_close()

    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"


@pytest.fixture
def fake_http_server():
    server = _FakeMcpHttpServer()
    server.start()
    try:
        yield server
    finally:
        server.stop()


def _http_server(mode: str = "json"):
    server = _FakeMcpHttpServer(mode=mode)
    server.start()
    return server


def test_http_round_trip_over_a_real_loopback_server(fake_http_server):
    server = mcp_registry.McpServer(
        id="mcp_http01",
        name="http",
        type=mcp_registry.TYPE_STREAMABLE_HTTP,
        url=fake_http_server.url(),
    )
    tools = mcp_client.initialize_and_list(server, timeout=15)
    assert [tool["name"] for tool in tools] == ["echo", "env_probe"]
    result = mcp_client.call_tool(server, "echo", {"n": 7}, timeout=15)
    assert json.loads(result["content"][0]["text"]) == {"n": 7}
    # The session id the server assigned at initialize rides along afterwards.
    assert fake_http_server.received_session_ids[-1] == "fake-session-1"


def test_http_parses_an_sse_stream(fake_http_server):
    fake_http_server.mode = "sse"
    server = mcp_registry.McpServer(
        id="mcp_sse001", name="sse", type=mcp_registry.TYPE_SSE, url=fake_http_server.url()
    )
    tools = mcp_client.initialize_and_list(server, timeout=15)
    assert [tool["name"] for tool in tools] == ["echo", "env_probe"]


def test_a_non_2xx_reply_becomes_a_readable_error_with_a_body_excerpt():
    http = _http_server(mode="boom")
    try:
        server = mcp_registry.McpServer(
            id="mcp_boom01", name="boom", type=mcp_registry.TYPE_STREAMABLE_HTTP, url=http.url()
        )
        with pytest.raises(mcp_client.McpError) as error:
            mcp_client.initialize_and_list(server, timeout=15)
        message = str(error.value)
        assert "HTTP 500" in message
        assert "boom: the server is broken" in message
    finally:
        http.stop()


def test_an_oversized_http_body_is_refused():
    http = _http_server(mode="big")
    try:
        server = mcp_registry.McpServer(
            id="mcp_big001", name="big", type=mcp_registry.TYPE_STREAMABLE_HTTP, url=http.url()
        )
        with pytest.raises(mcp_client.McpError) as error:
            mcp_client.initialize_and_list(server, timeout=15)
        assert "oversized response" in str(error.value)
    finally:
        http.stop()


def test_a_wrong_id_http_reply_is_a_protocol_error(fake_http_server):
    """The handler echoes `999` instead of the request id; the client must say so."""
    handler = _FakeMcpHttpHandler

    def do_POST_wrong_id(self) -> None:  # noqa: N802 - http.server naming
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        body = json.dumps({"jsonrpc": "2.0", "id": 999, "result": {"tools": TOOLS_HTTP}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    try:
        handler.do_POST = do_POST_wrong_id  # type: ignore[method-assign]
        server = mcp_registry.McpServer(
            id="mcp_wrong1", name="wrong", type=mcp_registry.TYPE_STREAMABLE_HTTP, url=fake_http_server.url()
        )
        with pytest.raises(mcp_client.McpProtocolError) as error:
            mcp_client.initialize_and_list(server, timeout=15)
        assert "999" in str(error.value)
    finally:
        handler.do_POST = _FakeMcpHttpHandler.__dict__["do_POST"]  # type: ignore[method-assign]


# ---------------------------------------------------------------------------
# HTTP: loopback policy and the probe() contract.
# ---------------------------------------------------------------------------


def test_the_client_refuses_a_remote_url_even_when_the_record_was_not_validated():
    """Defense in depth: the registry validates at save, but the record the
    client receives may come from a hand-edited file — so the call re-checks."""
    server = mcp_registry.McpServer(
        id="mcp_lan001", name="lan", type=mcp_registry.TYPE_SSE, url="http://10.9.8.7:8000/mcp"
    )
    with pytest.raises(mcp_client.McpError) as error:
        mcp_client.initialize_and_list(server, timeout=10)
    assert "loopback" in str(error.value)
    # ...and the diagnostic still reports instead of raising.
    report = mcp_client.probe(server, timeout=10)
    assert report["status"] == "error" and "loopback" in report["error"]


def test_probe_never_raises_on_a_port_nobody_listens_on():
    server = mcp_registry.McpServer(
        id="mcp_dead01",
        name="dead",
        type=mcp_registry.TYPE_STREAMABLE_HTTP,
        url=f"http://127.0.0.1:{_closed_loopback_port()}/mcp",
    )
    result = mcp_client.probe(server, timeout=10)
    assert result["status"] == "error"
    assert result["tool_count"] == 0
    assert result["error"]


def test_a_broken_url_is_reported_by_probe_never_raised():
    """`httpx.InvalidURL` is not an `HTTPError`; probe must still report, not
    raise (AGENTS §2.39.1/§2.39.2)."""
    server = mcp_registry.McpServer(
        id="mcp_bad001", name="bad", type=mcp_registry.TYPE_STREAMABLE_HTTP, url="http://127.0.0.1:abc/mcp"
    )
    result = mcp_client.probe(server, timeout=10)
    assert result["status"] == "error"
    assert "not a valid URL" in result["error"]


def test_probe_reports_an_ok_server_with_its_tool_count(fake_server_script: Path):
    server = make_stdio_server(fake_server_script)
    result = mcp_client.probe(server, timeout=15)
    assert result == {"status": "ok", "tool_count": 2, "error": None}


def test_a_probe_failure_feeds_record_probe_unchanged(fake_server_script: Path, tmp_path: Path, monkeypatch):
    """The two modules compose: `record_probe(id, **probe(server))` must type-check
    at runtime, and a failed probe must leave a visibly failed record behind."""
    monkeypatch.setattr(backend_config, "DATA_DIR", tmp_path)
    dead = mcp_registry.McpServer(
        id="mcp_dead02",
        name="dead",
        type=mcp_registry.TYPE_STREAMABLE_HTTP,
        url=f"http://127.0.0.1:{_closed_loopback_port()}/mcp",
    )
    mcp_registry.upsert(dead)
    mcp_registry.record_probe(dead.id, **mcp_client.probe(dead, timeout=10))
    stored = mcp_registry.get_server(dead.id)
    assert stored is not None and stored.last_probe is not None
    assert stored.last_probe["status"] == "error"


# ---------------------------------------------------------------------------
# Source pins: the flags that keep loopback traffic honest.
# ---------------------------------------------------------------------------


def test_the_http_path_never_inherits_a_proxy_or_follows_redirects():
    source = Path(mcp_client.__file__).read_text(encoding="utf-8")
    assert "trust_env=False" in source, (
        "the MCP HTTP client must not inherit a proxy from the environment (AGENTS §2.10)"
    )
    assert "follow_redirects=False" in source, (
        "a redirect would silently move the request to a host the loopback check never saw"
    )


def test_the_spawn_path_stays_shell_free_and_window_free():
    source = Path(mcp_client.__file__).read_text(encoding="utf-8")
    assert "shell=False" in source
    assert "CREATE_NO_WINDOW" in source
    assert "which_on_path" in source, "the spawn path must resolve argv[0] through which_on_path"
    # `minimal_child_env` (allow-list), not `sanitized_child_env` (LUNARSHROUD-only).
    # Checked on the **call**, not the name: the module docstring explains at length
    # why the old filter was wrong, and that prose must not fail this gate.
    assert "minimal_child_env()" in source, (
        "the MCP child is not built on the allow-list environment"
    )
    assert "= sanitized_child_env()" not in source, (
        "the MCP child drifted back to the LUNARSHROUD-only filter, which hands every "
        "other secret in the launcher's environment to a third-party server (audit M16)"
    )


def test_http_responses_are_bounded_while_streaming_not_after(monkeypatch):
    """Audit follow-up: the size check ran **after** the whole body was buffered.

    `len(response.content) > MAX_HTTP_BODY_BYTES` cannot protect memory: by the time
    it runs, `httpx` has already read the body. A 500 MiB reply therefore cost 500 MiB
    and *then* raised — a post-mortem, not a limit.

    Two things are asserted:

    1. A declared `Content-Length` over the budget is refused **before** any chunk is
       consumed (`iter_bytes` is never entered).
    2. A chunked body (no declared length) is stopped as soon as the running total
       crosses the line, not after the stream ends.

    The test drives `_post` with a stub transport so it exercises the real function
    rather than a reimplementation of it.
    """
    import httpx as _httpx
    from core import mcp_client as module

    consumed: list[int] = []

    def make_stream(body_chunks, declared: str | None):
        class _Stream:
            status_code = 200
            headers = {"content-type": "application/json"}
            request = _httpx.Request("POST", "http://127.0.0.1:1/mcp")

            def __init__(self):
                if declared is not None:
                    self.headers["content-length"] = declared

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def iter_bytes(self):
                for index, chunk in enumerate(body_chunks):
                    consumed.append(index)
                    yield chunk

        return _Stream()

    # 1. Declared oversize: refused without reading a byte.
    consumed.clear()
    stream = make_stream([b"x" * 1024], str(module.MAX_HTTP_BODY_BYTES + 1))

    class _Client1:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def stream(self, *a, **k):
            return stream

    monkeypatch.setattr(_httpx, "Client", _Client1)
    with pytest.raises(module.McpError, match="oversized"):
        module._post("http://127.0.0.1:1/mcp", {}, 5, "")
    assert consumed == [], "the declared-oversize path read the body anyway"

    # 2. Chunked oversize: stops mid-stream instead of buffering everything.
    consumed.clear()
    chunk_size = module.MAX_HTTP_BODY_BYTES // 4
    many_chunks = [b"y" * chunk_size for _ in range(20)]  # 5x the budget
    stream = make_stream(many_chunks, None)

    class _Client2(_Client1):
        def stream(self, *a, **k):
            return stream

    monkeypatch.setattr(_httpx, "Client", _Client2)
    with pytest.raises(module.McpError, match="oversized"):
        module._post("http://127.0.0.1:1/mcp", {}, 5, "")
    assert len(consumed) <= 6, (
        f"read {len(consumed)} chunks of {len(many_chunks)} before refusing; the budget "
        "is being enforced after the body is buffered, not while streaming"
    )
