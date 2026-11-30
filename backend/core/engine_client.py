"""Talking to an external OpenAI-compatible engine.

Three operations, each deliberately smaller than the llama.cpp equivalent:

* `probe(engine)` — reachability and model list, via ``GET /v1/models``. There is no
  ``/health`` on a generic server, and inventing one (a HEAD to the chat endpoint, say)
  would report "healthy" for a server that cannot serve the configured model.
* `chat_stream(engine, payload)` — forward a chat request with the engine's model name
  and optional bearer token, and hand the caller the open stream to relay.
* `transcribe(engine, audio)` — speech to text through the user's own server.

**What is missing on purpose.** llama.cpp's ``/tokenize`` does not exist here, so a
token count from this path can only ever be a character heuristic. Nothing on the
current engine surface reports one: `chat_stream` relays the engine's own bytes, and
the only caller is the Settings "try a message" probe, which shows the first text
fragment and no numbers.

This module used to carry `estimate_tokens` / `estimate_messages` / `collect_chat`
for that purpose. All three were unreachable — `collect_chat` was a second copy of
`chat_collect.collect_reply`, and nothing called the estimators — so they were
deleted on 2026-11-27 rather than kept "for later". **The requirement they encoded
still stands**: if an engine chat path ever displays a token count, it must label it
as an estimate, because a precise-looking number derived from character counts makes
a context meter look authoritative when it is a guess. That constraint lives in
`docs/ENGINES.md`; it does not need dead code to hold it.

The HTTP client uses ``trust_env=False`` for the same reason the loopback probes do —
a dead local proxy must not swallow traffic to a loopback engine.
"""
from __future__ import annotations

from typing import Any

import httpx

from core import engine_registry
from core.engine_registry import Engine

# Local engines can be slow to answer their first request after a model load.
PROBE_TIMEOUT = 8.0

# Probe response budget. The reply comes from a host the user pointed at, and its
# model list is **persisted** to engines.json and served by every `GET /api/engines`.
# Without these caps a hostile `/v1/models` turns one click into a 200 MiB registry
# (audit F1). 2 MiB is orders of magnitude above a real model list; 200 ids of 256
# characters is far above any server's catalogue.
MAX_PROBE_BODY_BYTES = 2 * 1024 * 1024
MAX_MODEL_ID_CHARS = 256
MAX_MODELS_TOTAL_CHARS = 32_000
MAX_MODELS_SEEN = 200
# A generation can run for minutes; the caller owns cancellation.
CHAT_TIMEOUT = httpx.Timeout(connect=10.0, read=None, write=30.0, pool=10.0)

class EngineUnavailable(Exception):
    """The engine could not be reached, or refused the request."""


def _headers(engine: Engine) -> dict[str, str]:
    headers = {"Accept-Encoding": "identity"}
    key = engine_registry.api_key_for(engine)
    if key:
        headers["Authorization"] = "Bearer " + key
    return headers


async def probe(engine: Engine) -> dict[str, Any]:
    """Check reachability and list the models the engine reports.

    Returns ``{ok, models, error}``. The result is written back to the registry by the
    route, so a failed engine stays visibly failed after a restart.

    **Every failure is reported, never raised.** Two escapes were measured in the
    2026-11-23 audit: `httpx.InvalidURL` (a malformed `base_url` written straight into
    `engines.json`, which the load path does not re-validate) and `UnicodeEncodeError`
    (an `api_key_env` holding a non-ASCII value, which cannot become a header). Neither
    is an `HTTPError`, so both turned `POST /api/engines/{id}/probe` into a 500. A
    probe is a diagnostic: its whole job is to say what is wrong.
    """
    url = engine.base_url + "/v1/models"
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=PROBE_TIMEOUT) as client:
            response = await client.get(url, headers=_headers(engine))
    except Exception as error:  # noqa: BLE001 - a probe must never raise
        return {"ok": False, "models": [], "error": _describe(error)}

    if response.status_code == 401 or response.status_code == 403:
        return {
            "ok": False,
            "models": [],
            "error": "the engine rejected the credentials; check the API key variable",
        }
    if response.status_code >= 400:
        return {
            "ok": False,
            "models": [],
            "error": "the engine returned HTTP " + str(response.status_code),
        }
    # The body is untrusted and the result is persisted. Without a byte cap a hostile
    # `/v1/models` (200 ids of 1 MiB each) rewrote `engines.json` at 200 MiB and made
    # every later `GET /api/engines` serve that back (audit F1).
    if len(response.content) > MAX_PROBE_BODY_BYTES:
        return {
            "ok": False,
            "models": [],
            "error": "the engine's model list is unreasonably large; refusing to read it",
        }
    try:
        body = response.json()
    except ValueError:
        return {"ok": False, "models": [], "error": "the engine did not return JSON"}

    items = body.get("data") if isinstance(body, dict) else None
    models: list[str] = []
    spent = 0
    for item in items or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        # Cap the id length and the total: the count limit alone does not bound bytes,
        # and this list is written to disk and returned by every list call.
        name = str(item["id"])[:MAX_MODEL_ID_CHARS]
        if spent + len(name) > MAX_MODELS_TOTAL_CHARS:
            break
        spent += len(name)
        models.append(name)
        if len(models) >= MAX_MODELS_SEEN:
            break
    return {"ok": True, "models": models, "error": None}


def _describe(error: Exception) -> str:
    """Turn a transport error into an actionable sentence.

    The three cases users actually hit are: nothing listening, a wrong port behind
    something that is listening, and WSL not forwarding. They read very differently
    once named instead of surfaced as ``ConnectError``.
    """
    text = str(error)
    name = type(error).__name__
    if "Connection refused" in text or "ConnectError" in name:
        return (
            "nothing is listening at that address; start the engine, and if it runs in "
            "WSL forward the port to Windows"
        )
    if isinstance(error, httpx.ConnectTimeout) or "timed out" in text.lower():
        return "the engine did not answer in time; it may still be loading the model"
    if isinstance(error, httpx.RemoteProtocolError):
        return "the address answered but not with HTTP; check the port and scheme"
    return text or name


async def chat_stream(engine: Engine, payload: dict[str, Any]) -> tuple[httpx.AsyncClient, httpx.Response]:
    """Open a streamed chat request against the engine.

    The caller owns both returned objects and must close them. The model name is taken
    from the engine record, not from the request body: the configured model is what the
    engine was probed with, and letting the body override it would produce a 404 the user
    cannot explain.
    """
    body = dict(payload)
    body["model"] = engine.model or body.get("model") or "default"
    body["stream"] = True

    client = httpx.AsyncClient(trust_env=False, timeout=CHAT_TIMEOUT)
    try:
        request = client.build_request(
            "POST",
            engine.base_url + "/v1/chat/completions",
            json=body,
            headers={"Content-Type": "application/json", **_headers(engine)},
        )
        response = await client.send(request, stream=True)
    except httpx.HTTPError as error:
        await client.aclose()
        raise EngineUnavailable(_describe(error)) from error
    return client, response


# ---------------------------------------------------------------------------
# Speech to text, through an engine the user already runs.
# ---------------------------------------------------------------------------

MAX_AUDIO_BYTES = 32 * 1024 * 1024
AUDIO_TIMEOUT = httpx.Timeout(connect=10.0, read=300.0, write=60.0, pool=10.0)


async def transcribe(
    engine: Engine,
    audio: bytes,
    *,
    filename: str = "audio.wav",
    language: str = "",
    model: str = "",
) -> dict[str, Any]:
    """Transcribe one audio clip with an OpenAI-compatible ``/v1/audio/transcriptions``.

    **Why an external engine and not a bundled model.** Whisper is not llama.cpp:
    it is a different binary with a different API, and every local option
    (faster-whisper, openai-whisper) drags in torch and CUDA wheels that would take
    the portable package from 40 MB to several gigabytes — which `AGENTS.md` §4
    rules out. Users who want local speech already run one of the small servers
    that expose this exact endpoint, so the launcher registers it like any other
    engine and asks it. That keeps the dependency budget unchanged and the audio
    on the user's own machine.

    The response is deliberately **not** normalised into a chat-shaped object: an
    endpoint that answers `{"text": ...}` is the contract, and a missing `text`
    key is reported as the engine's fault rather than silently becoming "".
    """
    if not audio:
        raise EngineUnavailable("the recording was empty")
    if len(audio) > MAX_AUDIO_BYTES:
        raise EngineUnavailable(
            f"the recording is larger than {MAX_AUDIO_BYTES // (1024 * 1024)} MiB"
        )

    form: dict[str, str] = {"response_format": "json"}
    if language:
        form["language"] = language
    if model:
        form["model"] = model
    else:
        configured = (engine.model or "").strip()
        if configured:
            form["model"] = configured

    client = httpx.AsyncClient(trust_env=False, timeout=AUDIO_TIMEOUT)
    try:
        response = await client.post(
            engine.base_url + "/v1/audio/transcriptions",
            files={"file": (filename, audio, "application/octet-stream")},
            data=form,
            headers=_headers(engine),
        )
    except httpx.HTTPError as error:
        await client.aclose()
        raise EngineUnavailable(_describe(error)) from error
    try:
        if response.status_code >= 400:
            detail = response.text[:500]
            raise EngineUnavailable(
                f"the speech engine returned HTTP {response.status_code}: {detail}"
            )
        try:
            payload = response.json()
        except ValueError as error:
            raise EngineUnavailable(
                "the speech engine did not return JSON; check that it implements "
                "/v1/audio/transcriptions"
            ) from error
    finally:
        await client.aclose()

    if not isinstance(payload, dict) or "text" not in payload:
        raise EngineUnavailable(
            "the speech engine returned no `text` field; it may not be a "
            "transcription endpoint"
        )
    text = payload.get("text")
    if not isinstance(text, str):
        raise EngineUnavailable("the speech engine returned a non-text transcript")
    return {"text": text, "language": str(payload.get("language") or language or "")}
