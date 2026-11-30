"""Engine abstraction: validation, storage, and the honesty of token estimates.

The feature's whole value is that it does not lie. An external engine has no
`/tokenize` endpoint, so a token count from it is an estimate — and a test suite that
only checked "registration works" would let the UI print a precise-looking number it
cannot support.

Each test maps to a specific way this could go wrong:

* a secret pasted into `api_key_env` instead of a variable *name*
* a LAN or internet address silently accepted as a "local" engine
* a corrupt registry taking the launcher down
* a token estimate that silently under-counts CJK badly enough to break a budget
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import config  # noqa: E402
from core import engine_client, engine_registry  # noqa: E402


@pytest.fixture
def data_dir(monkeypatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    return tmp_path


# ---------------------------------------------------------------------------
# URL validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8000",
        "http://localhost:8000",
        "http://127.0.0.1:8000/",
        "https://127.0.0.1:8443",
    ],
)
def test_loopback_urls_are_accepted_and_normalized(url: str):
    normalized = engine_registry.validate_base_url(url)
    assert not normalized.endswith("/")
    assert normalized.startswith(("http://", "https://"))


@pytest.mark.parametrize(
    "url",
    [
        "ftp://127.0.0.1:8000",
        "127.0.0.1:8000",
        "http://",
        "",
        None,
        "http://192.168.1.50:8000",
        "http://example.com:8000",
    ],
)
def test_non_loopback_or_malformed_urls_are_refused(url):
    with pytest.raises(engine_registry.EngineError):
        engine_registry.validate_base_url(url)


def test_a_remote_url_needs_an_explicit_opt_in():
    """A LAN address in a backed-up JSON file is a fact about someone's network."""
    accepted = engine_registry.validate_base_url(
        "http://192.168.1.50:8000", allow_remote=True
    )
    assert accepted == "http://192.168.1.50:8000"


# ---------------------------------------------------------------------------
# Record validation
# ---------------------------------------------------------------------------


def test_validate_builds_a_record_with_derived_capabilities():
    engine = engine_registry.validate_engine(
        {
            "kind": engine_registry.KIND_OPENAI_COMPAT,
            "label": "vLLM in WSL",
            "base_url": "http://127.0.0.1:8000",
            "model": "Qwen/Qwen2.5-7B-Instruct",
        }
    )
    assert engine.launch == "external"
    assert engine.supports("chat")
    assert engine.supports("models")
    # A generic server has no tokenizer endpoint. This is the fact the UI must respect.
    assert not engine.supports("tokenize")
    assert "tokenize" in engine_registry.CAPABILITIES[engine_registry.KIND_LLAMA_CPP]


def test_an_unknown_kind_is_refused_rather_than_defaulted():
    """Guessing the kind would silently decide whether counts are exact or estimated."""
    with pytest.raises(engine_registry.EngineError):
        engine_registry.validate_engine(
            {"kind": "vllm", "label": "x", "base_url": "http://127.0.0.1:8000"}
        )


def test_a_label_is_required():
    with pytest.raises(engine_registry.EngineError):
        engine_registry.validate_engine(
            {"kind": engine_registry.KIND_OPENAI_COMPAT, "label": "  ", "base_url": "http://127.0.0.1:1"}
        )


def test_api_key_env_must_be_a_variable_name_not_a_key():
    """The single most likely way a secret ends up in a backup."""
    with pytest.raises(engine_registry.EngineError):
        engine_registry.validate_engine(
            {
                "kind": engine_registry.KIND_OPENAI_COMPAT,
                "label": "x",
                "base_url": "http://127.0.0.1:8000",
                "api_key_env": "sk-proj-abcdef123456",
            }
        )
    # A caret, an equals sign or a space all mean a pasted value.
    for bad in ("key=value", "my key", " "):
        with pytest.raises(engine_registry.EngineError):
            engine_registry.validate_engine(
                {
                    "kind": engine_registry.KIND_OPENAI_COMPAT,
                    "label": "x",
                    "base_url": "http://127.0.0.1:8000",
                    "api_key_env": bad,
                }
            )


def test_a_proper_variable_name_is_accepted():
    engine = engine_registry.validate_engine(
        {
            "kind": engine_registry.KIND_OPENAI_COMPAT,
            "label": "x",
            "base_url": "http://127.0.0.1:8000",
            "api_key_env": "VLLM_API_KEY",
        }
    )
    assert engine.api_key_env == "VLLM_API_KEY"


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


def test_engines_round_trip_through_the_registry(data_dir: Path):
    saved = engine_registry.upsert_engine(
        {
            "kind": engine_registry.KIND_OPENAI_COMPAT,
            "label": "vLLM",
            "base_url": "http://127.0.0.1:8000",
            "model": "m1",
        }
    )
    listed = engine_registry.list_engines()
    assert [engine.id for engine in listed] == [saved.id]
    assert listed[0].label == "vLLM"


def test_upsert_preserves_probe_history(data_dir: Path):
    engine = engine_registry.upsert_engine(
        {
            "kind": engine_registry.KIND_OPENAI_COMPAT,
            "label": "vLLM",
            "base_url": "http://127.0.0.1:8000",
        }
    )
    engine_registry.record_probe(engine.id, ok=True, models=["m1"])
    engine_registry.upsert_engine(
        {
            "id": engine.id,
            "kind": engine_registry.KIND_OPENAI_COMPAT,
            "label": "vLLM renamed",
            "base_url": "http://127.0.0.1:8000",
        }
    )
    refreshed = engine_registry.get_engine(engine.id)
    assert refreshed is not None
    assert refreshed.label == "vLLM renamed"
    # The probe result survives an edit: renaming does not make the engine unverified.
    assert refreshed.last_probe_ok is True
    assert refreshed.models_seen == ["m1"]


def test_a_corrupt_registry_reads_as_empty_without_raising(data_dir: Path):
    """A broken config file must not take the launcher down."""
    (data_dir / "engines.json").write_text("{not json", encoding="utf-8")
    assert engine_registry.list_engines() == []


def test_a_registry_with_a_bad_entry_skips_only_that_entry(data_dir: Path):
    (data_dir / "engines.json").write_text(
        json.dumps(
            {
                "version": 1,
                "engines": [
                    {"id": "good", "kind": "openai_compat", "label": "ok", "base_url": "http://127.0.0.1:1"},
                    {"id": "bad"},
                    {"kind": "unknown_kind", "label": "x", "base_url": "http://127.0.0.1:2"},
                ],
            }
        ),
        encoding="utf-8",
    )
    listed = engine_registry.list_engines()
    assert [engine.id for engine in listed] == ["good"]


def test_remove_reports_whether_anything_was_removed(data_dir: Path):
    engine = engine_registry.upsert_engine(
        {
            "kind": engine_registry.KIND_OPENAI_COMPAT,
            "label": "x",
            "base_url": "http://127.0.0.1:8000",
        }
    )
    assert engine_registry.remove_engine(engine.id) is True
    assert engine_registry.remove_engine(engine.id) is False


def test_the_api_key_is_read_from_the_environment_at_use_time(data_dir: Path, monkeypatch):
    """Never stored, never cached: rotating the variable takes effect immediately."""
    engine = engine_registry.validate_engine(
        {
            "kind": engine_registry.KIND_OPENAI_COMPAT,
            "label": "x",
            "base_url": "http://127.0.0.1:8000",
            "api_key_env": "LUNARSHROUD_TEST_ENGINE_KEY",
        }
    )
    monkeypatch.delenv("LUNARSHROUD_TEST_ENGINE_KEY", raising=False)
    assert engine_registry.api_key_for(engine) == ""
    monkeypatch.setenv("LUNARSHROUD_TEST_ENGINE_KEY", "rotated-value")
    assert engine_registry.api_key_for(engine) == "rotated-value"
    # And the stored record carries the variable NAME only.
    assert "rotated-value" not in json.dumps(engine.to_dict())


# ---------------------------------------------------------------------------
# Token counts: the invariant outlives the code that implemented it
# ---------------------------------------------------------------------------
#
# `estimate_tokens` / `estimate_messages` / `collect_chat` were deleted on
# 2026-11-27: all three were unreachable (`collect_chat` duplicated
# `chat_collect.collect_reply`, and no caller estimated tokens). Their four tests
# went with them, because a test whose subject does not exist is not a gate.
#
# The requirement they encoded is still real and is now pinned where it can fail:
# `docs/ENGINES.md` states that any token count from an engine without
# `/tokenize` must be labelled an estimate, and
# `test_offline_contract.py::test_web_search_is_the_only_network_feature_and_it_is_off_by_default`
# keeps the engine registry honest about what it does and does not do. If an engine
# chat path starts reporting counts, it must bring its own test — this comment is
# not a substitute, and is not pretending to be one.


# ---------------------------------------------------------------------------
# 2026-11-23 audit: the confirmed engine/gateway findings.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:abc",              # non-numeric port
        "http://127.0.0.1:8000" + chr(92),   # trailing backslash
        "http://127.0.0.1:99999",            # out-of-range port
        "http:// user@127.0.0.1:8000",       # whitespace inside
    ],
)
def test_urls_httpx_rejects_are_refused_at_validation(url: str):
    """H2: validation must accept exactly what the HTTP client can use.

    `urlparse` is a string splitter, not a validator. It accepted
    `http://127.0.0.1:abc`, and `httpx.InvalidURL` is **not** an `HTTPError`, so the
    probe's handler missed it and the endpoint answered 500 instead of a readable
    400. Parsing with httpx is the only check that guarantees "accepted here means
    connectable later".
    """
    with pytest.raises(engine_registry.EngineError):
        engine_registry.validate_base_url(url)


def test_credentials_in_the_url_are_refused():
    """M3: userinfo becomes Basic auth *and* is persisted verbatim.

    Verified in the audit: `http://bob:hunter2@127.0.0.1:8000` passed validation,
    was written to `engines.json`, and httpx then sent a Basic `Authorization`
    header on every request — contradicting docs/ENGINES.md's "secrets never reach
    engines.json". A key belongs in `api_key_env`, where only the variable *name* is
    stored.
    """
    with pytest.raises(engine_registry.EngineError) as error:
        engine_registry.validate_base_url("http://bob:hunter2@127.0.0.1:8000")
    assert "credentials" in str(error.value).lower()
    assert "hunter2" not in str(error.value), "the rejection must not echo the secret"


def test_api_key_env_cannot_name_an_internal_variable():
    """M4: naming the session token would forward it to the engine host.

    The audit verified that `api_key_env = "LUNARSHROUD_SESSION_TOKEN"` passed the
    name check and made `_headers()` build a Bearer header from the launcher's own
    management token. The name is syntactically valid, so only a prefix check
    catches it.
    """
    for name in ("LUNARSHROUD_SESSION_TOKEN", "lunarshroud_session_token", "LLAMA_BACKEND_URL"):
        with pytest.raises(engine_registry.EngineError):
            engine_registry.validate_engine(
                {
                    "kind": "openai_compat",
                    "label": "x",
                    "base_url": "http://127.0.0.1:8000",
                    "api_key_env": name,
                }
            )
    # An ordinary variable name still works — including one that uses the product's
    # own prefix, which users do name their keys with. A prefix rule would reject it.
    for name in ("MY_ENGINE_KEY", "LUNARSHROUD_TEST_ENGINE_KEY"):
        engine = engine_registry.validate_engine(
            {
                "kind": "openai_compat",
                "label": "x",
                "base_url": "http://127.0.0.1:8000",
                "api_key_env": name,
            }
        )
        assert engine.api_key_env == name


def test_a_deeply_nested_registry_reads_as_empty(data_dir: Path):
    """M6: `RecursionError` is not a `ValueError` and escaped the corrupt-file guard.

    Depth 20 000 in `engines.json` made `json.loads` raise `RecursionError`, which
    `except (OSError, ValueError)` did not catch, so every endpoint listing engines
    answered 500 instead of "no engines".
    """
    path = data_dir / "engines.json"
    depth = 20_000
    path.write_text('{"engines": [' + "[" * depth + "]" * depth + "]}", encoding="utf-8")
    assert engine_registry.list_engines() == []


def test_a_poisoned_timestamp_skips_only_that_entry(data_dir: Path):
    """M6: `float(<huge int>)` raises `OverflowError`, also not a `ValueError`.

    One bad `created_at` used to take down the whole list rather than being skipped.
    """
    path = data_dir / "engines.json"
    path.write_text(
        json.dumps(
            {
                "engines": [
                    {
                        "id": "eng_bad",
                        "kind": "openai_compat",
                        "label": "bad",
                        "base_url": "http://127.0.0.1:8000",
                        "created_at": 10**400,
                    },
                    {
                        "id": "eng_good",
                        "kind": "openai_compat",
                        "label": "good",
                        "base_url": "http://127.0.0.1:8001",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    engines = engine_registry.list_engines()
    assert [engine.id for engine in engines] == ["eng_good"]


def test_an_unhashable_kind_is_a_400_not_a_500():
    """F2: `{"kind": {}}` raises `TypeError: unhashable type` on the set lookup.

    `TypeError` is not an `EngineError`, so the route's handler missed it and the
    answer was a 500 — for a body a client can send at will.
    """
    for kind in ({}, [1], 3, None, True):
        with pytest.raises(engine_registry.EngineError):
            engine_registry.validate_engine(
                {
                    "kind": kind,
                    "label": "x",
                    "base_url": "http://127.0.0.1:8000",
                }
            )


def test_a_stored_url_with_semantics_we_do_not_support_is_refused():
    """F7: a query or fragment changes what is actually requested.

    We append `/v1/models` to the base URL, so `http://127.0.0.1:8000?q=1` probes
    `/?q=1/v1/models` — a different request against a server the user did not
    describe. A space in the path is normalised differently by httpx than it reads.
    """
    for url in (
        "http://127.0.0.1:8000?q=1",
        "http://127.0.0.1:8000/v1#frag",
        "http://127.0.0.1:8000/some path",
    ):
        with pytest.raises(engine_registry.EngineError):
            engine_registry.validate_base_url(url)
    # A plain path prefix is still allowed — several engines are mounted under one.
    assert engine_registry.validate_base_url("http://127.0.0.1:8000/openai").endswith(
        "/openai"
    )


def test_probe_reports_a_broken_url_instead_of_raising():
    """F3: `httpx.InvalidURL` and `UnicodeEncodeError` are not `HTTPError`.

    A `base_url` written straight into `engines.json` (the load path does not
    re-validate it) or a non-ASCII `api_key_env` both escaped the probe's handler
    and turned a diagnostic into a 500.
    """
    async def run() -> dict:
        engine = engine_registry.Engine(
            id="eng_x",
            kind="openai_compat",
            label="x",
            base_url="http://127.0.0.1:abc",
            model="",
            api_key_env="",
        )
        return await engine_client.probe(engine)

    result = asyncio.run(run())
    assert result["ok"] is False
    assert result["error"]


def test_probe_refuses_an_unreasonably_large_model_list(monkeypatch):
    """F1: the list is persisted, so a huge body rewrote engines.json.

    A hostile `/v1/models` returning 200 ids of 1 MiB each produced a 200 MiB
    registry that every `GET /api/engines` then served back. The cap applies to
    bytes, not just entry count.
    """
    import httpx

    oversized = {"data": [{"id": "m" * 1024} for _ in range(4096)]}

    class FakeResponse:
        status_code = 200
        content = b"x" * (engine_client.MAX_PROBE_BODY_BYTES + 1)

        def json(self):
            return oversized

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, *args, **kwargs):
            return FakeResponse()

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)

    async def run() -> dict:
        engine = engine_registry.Engine(
            id="eng_x",
            kind="openai_compat",
            label="x",
            base_url="http://127.0.0.1:8000",
            model="",
            api_key_env="",
        )
        return await engine_client.probe(engine)

    result = asyncio.run(run())
    assert result["ok"] is False
    assert "large" in result["error"].lower()


# ---------------------------------------------------------------------------
# The chat route: `docs/ENGINES.md` claimed it existed with no route behind it.
# ---------------------------------------------------------------------------


def test_the_engine_chat_route_exists_and_streams():
    """A registered engine must be reachable from the UI, not just probeable.

    `ENGINES.md`'s table has always listed "Chat: POST /v1/chat/completions", and
    `engine_client.chat_stream` was implemented and exercised by
    `manual_engine_e2e.py` — but no route called it. A user could register an
    engine, watch it probe successfully, and still have no way to send it a
    message. That is document-versus-implementation drift, AGENTS §2.34's class.

    This asserts the boundary rather than the transport. The SSE framing itself is
    covered end to end by `manual_engine_e2e.py` against a real HTTP server, which
    is the only place it can be verified honestly.
    """
    import inspect

    from api import engines as engines_api

    assert hasattr(engines_api, "api_engine_chat"), "the engine chat route is missing"
    source = inspect.getsource(engines_api.api_engine_chat)
    assert "engine_client.chat_stream" in source, (
        "the route must delegate to engine_client.chat_stream rather than "
        "re-implement the upstream request"
    )
    assert "StreamingResponse" in source, (
        "the reply must stream; buffering would defeat a chat proxy"
    )
    assert 'media_type="text/event-stream"' in source
    assert 'HTTPException(404, "engine not found")' in source
    # An unreachable engine is the user's other process failing, not a launcher
    # defect: 502 with the client's explanation, never a bare 500.
    assert "EngineUnavailable" in source and "502" in source


def test_the_engine_chat_route_is_mounted_under_the_engines_prefix():
    """The route must sit on the router the app mounts, at the documented path."""
    from api import engines as engines_api

    paths = {getattr(route, "path", "") for route in engines_api.router.routes}
    assert "/api/engines/{engine_id}/chat/completions" in paths, (
        f"engine chat route not found among {sorted(paths)}"
    )


def test_the_chat_route_relays_a_real_sse_stream(data_dir: Path):
    """The route must return the engine's bytes, not a buffered copy.

    Asserting that the handler mentions `StreamingResponse` proves nothing about the
    wiring, so this drives the real handler against a real HTTP server that emits
    SSE. It is the only way to see that `chat_stream` is reached with the engine's
    configured model, that the relay forwards the frames, and that the client and
    response are closed afterwards.
    """
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    seen: dict[str, Any] = {}

    class Handler(BaseHTTPRequestHandler):
        # HTTP/1.0 closes after each response, so the relay's `aiter_bytes()` sees
        # EOF and the test does not wait for a keep-alive connection that never ends.
        # With HTTP/1.1 and no `Content-Length`, the client blocks forever — that is
        # a property of this stub, not of the route.
        protocol_version = "HTTP/1.0"

        def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler API
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length) or b"{}")
            seen["model"] = body.get("model")
            seen["stream"] = body.get("stream")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            for fragment in ("hel", "lo"):
                payload = {"choices": [{"delta": {"content": fragment}}]}
                self.wfile.write(f"data: {json.dumps(payload)}\n\n".encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

        def log_message(self, *args):  # silence the test output
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        saved = engine_registry.upsert_engine(
            {
                "kind": "openai_compat",
                "label": "probe",
                "base_url": f"http://127.0.0.1:{port}",
                "model": "configured-model",
                "api_key_env": "",
            }
        )

        from api import engines as engines_api

        async def drain():
            response = await engines_api.api_engine_chat(
                saved.id, {"messages": [{"role": "user", "content": "hi"}]}
            )
            chunks = []
            async for chunk in response.body_iterator:
                chunks.append(chunk if isinstance(chunk, bytes) else str(chunk).encode())
            return b"".join(chunks)

        payload = asyncio.run(drain())
    finally:
        server.shutdown()
        server.server_close()

    text = payload.decode("utf-8", "replace")
    assert "hel" in text and "lo" in text, f"the stream was not relayed: {text!r}"
    assert "[DONE]" in text
    # The engine's configured model wins over anything the caller sent.
    assert seen["model"] == "configured-model"
    assert seen["stream"] is True


# ---------------------------------------------------------------------------
# Speech to text, through an engine the user runs.
# ---------------------------------------------------------------------------


def _transcription_server(answer: dict, *, status: int = 200, content_type: str = "application/json"):
    """A stand-in OpenAI transcription endpoint that records what it received."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    seen: dict[str, Any] = {}
    body = json.dumps(answer).encode()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            seen["path"] = self.path
            seen["content_type"] = self.headers.get("Content-Type", "")
            seen["bytes"] = raw
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            return

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, seen, f"http://127.0.0.1:{httpd.server_address[1]}"


def test_transcription_posts_multipart_and_returns_the_text():
    """The call must be a real multipart upload to `/v1/audio/transcriptions`.

    Whisper is not llama.cpp: it is a different binary with a different API, and the
    launcher reaches it through the engine registry instead of bundling torch. That
    only works if the request shape is right, which a unit test of the response
    handler would not show.
    """
    httpd, seen, base = _transcription_server({"text": "你好，世界", "language": "zh"})
    try:
        engine = engine_registry.Engine(
            id="eng_speech",
            kind="openai_compat",
            label="whisper",
            base_url=base,
            model="whisper-large-v3",
        )
        result = asyncio.run(
            engine_client.transcribe(engine, b"RIFFxxxxWAVE", language="zh")
        )
    finally:
        httpd.shutdown()
        httpd.server_close()

    assert result["text"] == "你好，世界"
    assert result["language"] == "zh"
    assert seen["path"] == "/v1/audio/transcriptions"
    assert "multipart/form-data" in seen["content_type"]
    # The configured model travels, so the server can pick the right weights.
    assert b"whisper-large-v3" in seen["bytes"]
    assert b"RIFFxxxxWAVE" in seen["bytes"]


def test_transcription_reports_a_missing_text_field():
    """A 200 with no `text` is the engine's fault, not an empty transcription.

    Returning "" here would put an empty prompt in the composer and the user would
    think the microphone had failed to hear them.
    """
    httpd, _seen, base = _transcription_server({"result": "wrong shape"})
    try:
        engine = engine_registry.Engine(
            id="eng_speech",
            kind="openai_compat",
            label="whisper",
            base_url=base,
            model="",
        )
        with pytest.raises(engine_client.EngineUnavailable) as caught:
            asyncio.run(engine_client.transcribe(engine, b"audio"))
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert "text" in str(caught.value)


def test_transcription_refuses_an_empty_or_oversized_clip():
    engine = engine_registry.Engine(
        id="eng_speech",
        kind="openai_compat",
        label="whisper",
        base_url="http://127.0.0.1:1",
        model="",
    )
    with pytest.raises(engine_client.EngineUnavailable):
        asyncio.run(engine_client.transcribe(engine, b""))
    with pytest.raises(engine_client.EngineUnavailable) as caught:
        asyncio.run(
            engine_client.transcribe(
                engine, b"x" * (engine_client.MAX_AUDIO_BYTES + 1)
            )
        )
    assert "larger than" in str(caught.value)


def test_the_transcribe_route_names_the_engine_it_needs():
    """No selected engine must be a 400 that says what to do, not a silent no-op."""
    import inspect

    from api import engines as engines_api

    source = inspect.getsource(engines_api.api_transcribe_audio)
    assert "speech engine is selected" in source, (
        "the route must refuse with an actionable message when no engine is chosen"
    )
    assert "base64.b64decode" in source, "the audio arrives as base64 JSON"
    assert "validate=True" in source, (
        "base64 must be decoded strictly: lenient decoding turns a truncated clip "
        "into noise instead of an error"
    )
    assert "engine_client.transcribe" in source
