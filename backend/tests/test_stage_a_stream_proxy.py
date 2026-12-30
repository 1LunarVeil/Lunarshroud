"""Stage A (A1): agent cancel aborts live upstream streams, proxy JSON/pairing safety."""
from __future__ import annotations

import json
import select
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any

import pytest
from core import (
    agent_approvals,
    agent_progress,
    agent_registry,
    agent_state,
    agent_transcript,
    chat_proxy,
    chat_store,
)


def assert_strict_pairing(messages: list[dict[str, Any]]) -> None:
    """Strict OpenAI block pairing + valid JSON arguments invariant."""
    index = 0
    count = len(messages)
    while index < count:
        message = messages[index]
        role = message.get("role")
        if role == "tool":
            pytest.fail(f"orphan tool message at index {index}: {message}")
        if role == "assistant" and message.get("tool_calls"):
            ids = [call["id"] for call in message["tool_calls"]]
            for call in message["tool_calls"]:
                json.loads(call["function"]["arguments"])
            got: list[str] = []
            cursor = index + 1
            while cursor < count and messages[cursor].get("role") == "tool":
                got.append(messages[cursor].get("tool_call_id"))
                cursor += 1
            assert got == ids, f"tool block mismatch: expected {ids}, got {got}"
            index = cursor
            continue
        for call in message.get("tool_calls") or []:
            json.loads(call["function"]["arguments"])
        index += 1


@pytest.fixture
def isolated_chats_db(monkeypatch, tmp_path):
    db = tmp_path / "chats.db"
    monkeypatch.setattr(chat_store, "CHATS_DB", db)
    monkeypatch.setattr(chat_store, "_initialized_paths", set())
    chat_store.init_db()
    return db


@pytest.fixture
def clean_agent_runs():
    yield
    agent_registry.reset_runs()
    agent_registry._RUNS.clear()


# ---------------------------------------------------------------------------
# BP-02: arguments never hard-sliced into invalid JSON; byte wall keeps pairs
# ---------------------------------------------------------------------------


def test_large_write_file_arguments_stay_valid_json_and_keep_path():
    big_content = "print('hello world')\n" * 2400  # ~50 KB source file > 32 KiB budget
    args_str = json.dumps(
        {"path": "src/pkg/module.py", "content": big_content, "encoding": "utf-8"},
        ensure_ascii=False,
    )
    assert len(args_str) > 4096
    messages = [
        {"role": "user", "content": "write module.py"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_big_1",
                    "type": "function",
                    "function": {"name": "write_file", "arguments": args_str},
                }
            ],
        },
        {"role": "tool", "content": "ok", "tool_call_id": "call_big_1"},
        {"role": "user", "content": "now summarize it"},
    ]
    payload = chat_proxy.normalize_chat_payload({"messages": messages})
    forwarded = payload["messages"][1]["tool_calls"][0]["function"]["arguments"]
    parsed = json.loads(forwarded)
    assert isinstance(parsed, dict)
    assert parsed["path"] == "src/pkg/module.py"
    assert parsed["encoding"] == "utf-8"
    assert "omitted" in parsed["content"]
    assert len(forwarded) <= chat_proxy.CHAT_MAX_TOOL_ARGS_CHARS
    assert_strict_pairing(payload["messages"])


def test_oversized_and_non_json_arguments_always_parse_as_json():
    # Many medium keys whose sum exceeds the 32 KiB budget.
    many_keys = {f"k{i:03d}": "v" * 2000 for i in range(40)}
    raw_invalid = '{"path": "a.txt", "content": "unterminated string...'
    huge_raw_invalid = "not json at all " * 5000
    calls = [
        {
            "id": f"c_{i}",
            "type": "function",
            "function": {
                "name": "write_file",
                "arguments": arg,
            },
        }
        for i, arg in enumerate([many_keys, raw_invalid, huge_raw_invalid, 12345])
    ]
    clean = chat_proxy.normalize_tool_calls_history(calls)
    assert len(clean) == 4
    for entry in clean:
        parsed = json.loads(entry["function"]["arguments"])
        assert isinstance(parsed, (dict, str))
    assert json.loads(clean[1]["function"]["arguments"]).startswith('{"path"')
    assert len(clean[2]["function"]["arguments"]) <= chat_proxy.CHAT_MAX_TOOL_ARGS_CHARS


def test_tool_byte_wall_drops_calls_without_leaving_orphan_tool_rows(monkeypatch):
    calls = [
        {
            "id": f"call_{i}",
            "type": "function",
            "function": {"name": "write_file", "arguments": json.dumps({"data": "x" * 1500})},
        }
        for i in range(8)
    ]
    monkeypatch.setattr(chat_proxy, "CHAT_MAX_TOOLS_BYTES", 4000)
    pure = chat_proxy.normalize_tool_calls_history(calls)
    assert 0 < len(pure) < 8, "byte budget should drop a suffix of calls, not all-or-nothing"
    kept_ids = {entry["id"] for entry in pure}

    messages = [
        {"role": "user", "content": "run tools"},
        {"role": "assistant", "content": "", "tool_calls": calls},
        *[
            {"role": "tool", "content": f"result-{i}", "tool_call_id": f"call_{i}"}
            for i in range(8)
        ],
        {"role": "user", "content": "next"},
    ]
    payload = chat_proxy.normalize_chat_payload({"messages": messages})
    assert_strict_pairing(payload["messages"])
    tool_rows = [m for m in payload["messages"] if m["role"] == "tool"]
    assert {m["tool_call_id"] for m in tool_rows} == kept_ids
    assert payload["messages"][-1]["content"] == "next"


def test_strip_unpaired_tool_messages_pure_function():
    dirty = [
        {"role": "system", "content": "sys"},
        {"role": "tool", "content": "orphan", "tool_call_id": "ghost"},
        {"role": "user", "content": "u1"},
        {
            "role": "assistant",
            "content": "thinking",
            "tool_calls": [
                {"id": "a", "type": "function", "function": {"name": "f", "arguments": "{}"}},
                {"id": "b", "type": "function", "function": {"name": "f", "arguments": "{}"}},
            ],
        },
        {"role": "tool", "content": "only-a", "tool_call_id": "a"},
        {"role": "user", "content": "u2"},
        {
            "role": "assistant",
            "content": "tail",
            "tool_calls": [
                {"id": "c", "type": "function", "function": {"name": "f", "arguments": "{}"}}
            ],
        },
    ]
    cleaned = chat_proxy.strip_unpaired_tool_messages(dirty)
    assert_strict_pairing(cleaned)
    assert [m["content"] for m in cleaned if m["role"] == "system"] == ["sys"]
    assert [m["content"] for m in cleaned if m["role"] == "user"] == ["u1", "u2"]
    # Call b unanswered -> only call a survives with its result; tail call c stripped.
    block_index = next(i for i, m in enumerate(cleaned) if m.get("tool_calls"))
    assert [c["id"] for c in cleaned[block_index]["tool_calls"]] == ["a"]
    assert cleaned[block_index]["content"] == "thinking"
    tail = next(m for m in cleaned if m.get("content") == "tail")
    assert "tool_calls" not in tail


# ---------------------------------------------------------------------------
# BP-03: chat_proxy forwards sanitized messages (even when fitter is skipped/fails)
# ---------------------------------------------------------------------------


class _CaptureSseServer:
    def __init__(self, body_chunks: list[str] | None = None) -> None:
        self.received_bodies: list[dict[str, Any]] = []
        self.body_chunks = body_chunks or ["data: [DONE]\n\n"]
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                outer.received_bodies.append(json.loads(raw.decode("utf-8")))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                for chunk in outer.body_chunks:
                    data = chunk.encode("utf-8")
                    self.wfile.write(f"{len(data):x}\r\n".encode("ascii") + data + b"\r\n")
                    self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)


def test_open_chat_upstream_sends_sanitized_paired_messages():
    server = _CaptureSseServer()
    try:
        inst = SimpleNamespace(host="127.0.0.1", port=server.port, params={}, argv=[])
        payload = {
            "messages": [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "hi"},
                {"role": "tool", "content": "orphan", "tool_call_id": "never-declared"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "ok1",
                            "type": "function",
                            "function": {"name": "f", "arguments": "{}"},
                        }
                    ],
                },
                {"role": "tool", "content": "result1", "tool_call_id": "ok1"},
                {
                    "role": "assistant",
                    "content": "partial with unanswered call",
                    "tool_calls": [
                        {
                            "id": "unanswered",
                            "type": "function",
                            "function": {"name": "f", "arguments": "{}"},
                        }
                    ],
                },
                {"role": "user", "content": "continue"},
            ],
            "model": "fake",
        }
        import asyncio

        async def run_once():
            client, response = await chat_proxy.open_chat_upstream(inst, payload)
            async for _ in response.aiter_lines():
                pass
            await response.aclose()
            await client.aclose()

        asyncio.run(run_once())
        sent = server.received_bodies[0]["messages"]
        assert_strict_pairing(sent)
        assert [m["content"] for m in sent if m["role"] == "user"] == ["hi", "continue"]
    finally:
        server.close()


def test_fit_payload_to_context_unknown_window_still_keeps_pairs(monkeypatch):
    import asyncio

    monkeypatch.setattr(
        "config.get_config",
        lambda: {
            "context_max_messages": 3,
            "context_truncate_percent": 0,
            "context_compress_model": "",
        },
    )
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "u0"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "f", "arguments": "{}"}}
            ],
        },
        {"role": "tool", "content": "r1", "tool_call_id": "c1"},
        {"role": "assistant", "content": "done"},
        {"role": "user", "content": "current"},
    ]
    payload = {"messages": messages}
    inst = SimpleNamespace(params={}, host="127.0.0.1", port=1, argv=[])
    dropped = asyncio.run(chat_proxy.fit_payload_to_context(inst, payload))
    assert dropped >= 1
    assert_strict_pairing(payload["messages"])
    assert payload["messages"][-1]["content"] == "current"


# ---------------------------------------------------------------------------
# BP-01: Agent cancel aborts stalled upstream SSE, preserves partial, frees slots
# ---------------------------------------------------------------------------


class _StallAfterChunksServer:
    """SSE server that emits a few text chunks then stalls until peer disconnects."""

    def __init__(self, initial_chunks: int = 3) -> None:
        self.initial_chunks = initial_chunks
        self.lock = threading.Lock()
        self.requests_started = 0
        self.peer_closed_at: list[float] = []
        self.client_gone = threading.Event()

        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_GET(self):
                # A real llama-server exposes ``/props``; the agent path now reads
                # the live slot window from it before budgeting the prompt (the
                # ``--fit`` path may have reduced what the launch params asked for).
                if self.path.split("?", 1)[0] == "/props":
                    body = json.dumps(
                        {"default_generation_settings": {"n_ctx": 32768}}
                    ).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_error(404)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length)
                if self.path.split("?", 1)[0] == "/tokenize":
                    # Same contract as llama-server: count tokens for the agent's
                    # context fitter instead of falling into the SSE branch below.
                    request = json.loads(raw_body or b"{}")
                    text = str(request.get("content") or "")
                    body = json.dumps(
                        {"tokens": list(range(max(1, len(text))))}
                    ).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                with outer.lock:
                    outer.requests_started += 1
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()

                    def send_text(text: str):
                        payload = json.dumps(
                            {"choices": [{"index": 0, "delta": {"content": text}}]}
                        )
                        data = f"data: {payload}\n\n".encode()
                        raw = f"{len(data):x}\r\n".encode("ascii") + data + b"\r\n"
                        self.wfile.write(raw)
                        self.wfile.flush()

                    for index in range(outer.initial_chunks):
                        send_text(f"chunk{index} ")
                        time.sleep(0.03)

                    # Now simulate a hung model decode: zero bytes, check peer EOF.
                    deadline = time.monotonic() + 20.0
                    while time.monotonic() < deadline:
                        readable, _, _ = select.select([self.connection], [], [], 0.05)
                        if readable:
                            peek = self.connection.recv(1, socket.MSG_PEEK)
                            if not peek:
                                outer.client_gone.set()
                                with outer.lock:
                                    outer.peer_closed_at.append(time.monotonic())
                                return
                except OSError:
                    outer.client_gone.set()
                    with outer.lock:
                        outer.peer_closed_at.append(time.monotonic())

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3)


def _wait_until(predicate, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition not met before timeout")


def _fake_instance(port: int) -> SimpleNamespace:
    return SimpleNamespace(
        id=f"inst-{port}",
        host="127.0.0.1",
        port=port,
        params={},
        argv=[],
        model_path="fake.gguf",
        name="fake",
    )


def test_agent_cancel_closes_stalled_stream_keeps_partial_and_frees_slots(
    isolated_chats_db, clean_agent_runs, tmp_path
):
    server = _StallAfterChunksServer(initial_chunks=3)
    try:
        inst = _fake_instance(server.port)
        conv_a = chat_store.create_conversation("cancel-a")["id"]
        conv_b = chat_store.create_conversation("cancel-b")["id"]
        chat_store.append_message(conv_a, "user", "tell a story")

        run_a = agent_registry.start_run(
            conversation_id=conv_a,
            instance_id=inst.id,
            instance=inst,
            root=str(tmp_path),
            transcript=[agent_transcript.user_turn("tell a story")],
            params={},
            permission_level="request",
            persist=True,
        )
        run_b = agent_registry.start_run(
            conversation_id=conv_b,
            instance_id=inst.id,
            instance=inst,
            root=str(tmp_path),
            transcript=[agent_transcript.user_turn("second story")],
            params={},
            permission_level="request",
            persist=False,
        )
        try:
            # Both global concurrency slots (MAX_CONCURRENT_RUNS == 2) are occupied.
            assert agent_registry.MAX_CONCURRENT_RUNS == 2
            with pytest.raises(agent_registry.AgentBusyError):
                agent_registry.start_run(
                    conversation_id=conv_a + "-third",
                    instance_id=inst.id,
                    instance=inst,
                    root=str(tmp_path),
                    transcript=[agent_transcript.user_turn("third")],
                    params={},
                    permission_level="request",
                    persist=False,
                )

            # Wait until run_a's worker actually received streamed text into events.
            def run_a_has_chunk2() -> bool:
                events = [e.data.get("text", "") for e in run_a.state.events_after(0) if e.type == "assistant_delta"]
                return "chunk2" in "".join(events)

            # The agent path now budgets the prompt against the live /props window
            # and measures it with /tokenize before streaming; the in-process fake
            # server adds two local round trips, so allow it a little longer to
            # reach the third chunk. The cancellation bounds below are unchanged.
            _wait_until(run_a_has_chunk2, timeout=8.0)
            cancel_t0 = time.monotonic()
            run_a.cancel()

            # Upstream socket must close and run must enter cancelled terminal
            # state well inside 1.5 s (not wait on read=None or 600 s timeouts).
            _wait_until(run_a.finished, timeout=1.5)
            _wait_until(
                lambda: any(e.type == "cancelled" for e in run_a.state.events_after(0)),
                timeout=1.5,
            )
            assert server.client_gone.wait(timeout=1.5), "upstream never saw client disconnect"
            close_latency = server.peer_closed_at[0] - cancel_t0
            assert close_latency < 1.5, f"upstream closed too late: {close_latency:.3f}s"
            assert run_a.state.status == "cancelled"
            assert run_a.finished() is True
            cancelled_events = [e for e in run_a.state.events_after(0) if e.type == "cancelled"]
            assert len(cancelled_events) == 1

            # Partial assistant content persisted with stats.stopped, no orphan tool_calls.
            detail = chat_store.get_conversation(conv_a)
            assistants = [m for m in detail["messages"] if m["role"] == "assistant"]
            assert assistants, "partial assistant reply was not persisted"
            partial = assistants[-1]
            assert "chunk0" in partial["content"] and "chunk2" in partial["content"]
            assert partial["stats"].get("stopped") is True
            assert "tool_calls" not in partial["stats"]
            assert run_a.state.last_message_id == partial["id"]

            # Slot and conversation lock are released immediately: can start a new
            # run on the SAME conversation right away without 400/409.
            run_a2 = agent_registry.start_run(
                conversation_id=conv_a,
                instance_id=inst.id,
                instance=inst,
                root=str(tmp_path),
                transcript=[agent_transcript.user_turn("retry after stop")],
                params={},
                permission_level="request",
                persist=False,
            )
            run_a2.cancel()
            _wait_until(run_a2.finished, timeout=1.5)
            assert run_a2.state.status == "cancelled"
        finally:
            run_a.cancel()
            run_b.cancel()
            _wait_until(lambda: run_a.finished() and run_b.finished(), timeout=2.0)
    finally:
        server.close()


def test_agent_cancel_during_silent_headers_only_stream_finishes_in_time(
    clean_agent_runs, tmp_path
):
    # Server accepts and sends headers only (0 tokens ever).
    class HeadersOnlyHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self.wfile.flush()
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                readable, _, _ = select.select([self.connection], [], [], 0.05)
                if readable:
                    if not self.connection.recv(1, socket.MSG_PEEK):
                        return

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), HeadersOnlyHandler)
    httpd.daemon_threads = True
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        inst = _fake_instance(port)
        run = agent_registry.start_run(
            conversation_id="conv-silent-cancel",
            instance_id=inst.id,
            instance=inst,
            root=str(tmp_path),
            transcript=[agent_transcript.user_turn("hello?")],
            params={},
            permission_level="request",
            persist=False,
        )
        try:
            time.sleep(0.3)
            t0 = time.monotonic()
            run.cancel()
            _wait_until(run.finished, timeout=1.5)
            assert time.monotonic() - t0 < 1.5
            assert run.state.status == "cancelled"
        finally:
            run.cancel()
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=3)


# ---------------------------------------------------------------------------
# RunState.record persistence integrity + contract 1.1 pending_approvals
# ---------------------------------------------------------------------------


def test_run_state_record_persist_failure_raises_and_fails_run(
    isolated_chats_db, monkeypatch, tmp_path
):
    conversation = chat_store.create_conversation("persist-fail")
    chat_store.append_message(conversation["id"], "user", "hi")
    state = agent_state.RunState(
        id="run_persist_fail",
        conversation_id=conversation["id"],
        root=str(tmp_path),
        params={},
        instance_id="inst",
        transcript=[agent_transcript.user_turn("hi")],
        persist=True,
    )
    real_append = chat_store.append_message
    calls = {"n": 0}

    def flaky_append(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return real_append(*args, **kwargs)
        raise ValueError("database disk image is malformed")

    monkeypatch.setattr(chat_store, "append_message", flaky_append)

    state.record(agent_transcript.assistant_turn("first", "", []), role="assistant", content="first")
    assert len(state.transcript) == 2

    # Second write fails: must raise RunPersistError and NOT pollute memory transcript.
    with pytest.raises(agent_state.RunPersistError, match="could not persist"):
        state.record(
            agent_transcript.assistant_turn("second", "", []), role="assistant", content="second"
        )
    assert len(state.transcript) == 2
    assert len(state.persist_errors) == 1

    # Driving through RunProgress turns the storage failure into a failed run
    # with a readable error (not a fake completed run with divergent memory).
    class _OkModel:
        def complete(self, history, params):
            return {"content": "third reply", "reasoning": "", "tool_calls": []}

    progress = agent_progress.RunProgress(state, client=_OkModel())
    assert progress.take_turn() is False
    assert state.status == "failed"
    assert state.error and "persist" in state.error.lower()
    assert len(state.persist_errors) >= 1
    assert state.summary()["persist_errors"] == state.persist_errors
    assert state.as_snapshot()["persist_errors"] == state.persist_errors
    progress.settle()
    assert agent_progress.AgentRun(state).finished() is True
    # DB still only has the turns that really persisted (user + first assistant).
    roles = [m["role"] for m in chat_store.get_conversation(conversation["id"])["messages"]]
    assert roles == ["user", "assistant"]


def test_pending_approvals_in_summary_and_snapshot_contract():
    registry = agent_approvals.ApprovalRegistry()
    previous = agent_approvals.get_registry()
    agent_approvals.set_registry(registry)
    try:
        state = agent_state.RunState(
            id="run_pending_contract",
            conversation_id="conv-x",
            root="D:/work",
            params={},
            instance_id="inst",
        )
        assert state.summary()["pending_approvals"] == []
        preview = {
            "ok": True,
            "risk": "write",
            "summary": "Write notes.txt (120 bytes)",
            "path": "D:/work/notes.txt",
        }
        req = registry.register(
            state.id,
            "write_file",
            {"path": "notes.txt", "content": "hello body"},
            preview,
        )
        other = registry.register("run_other", "read_file", {"path": "x"}, {})

        for payload in (state.summary(), state.as_snapshot()):
            pending = payload["pending_approvals"]
            assert len(pending) == 1
            item = pending[0]
            assert item["approval_id"] == req.id
            assert item["run_id"] == state.id
            assert item["tool"] == "write_file"
            assert item["summary"] == "Write notes.txt (120 bytes)"
            # arguments must be the REAL request.arguments, not preview.arguments.
            assert item["arguments"] == {"path": "notes.txt", "content": "hello body"}
            assert item["risk"] == "write"
            assert item["preview"] == preview
            assert isinstance(item["created_at"], float)
            json.dumps(payload)

        # Non-dict / non-serializable preview still yields JSON-safe summary.
        from dataclasses import replace

        broken = replace(req, id="appr_broken", preview="not-a-dict")  # type: ignore[arg-type]
        registry._pending[broken.id] = broken
        broken_item = next(
            i for i in state.summary()["pending_approvals"] if i["approval_id"] == "appr_broken"
        )
        assert broken_item["preview"] == {}
        assert broken_item["summary"] == "write_file"
        assert broken_item["risk"] is None
        json.dumps(state.as_snapshot())

        registry.resolve(req.id, "deny")
        assert req.id not in [i["approval_id"] for i in state.summary()["pending_approvals"]]
        assert other.id not in [i["approval_id"] for i in state.summary()["pending_approvals"]]
    finally:
        agent_approvals.set_registry(previous)
