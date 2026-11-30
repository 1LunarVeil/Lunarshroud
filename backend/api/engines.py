"""External engine routes: register, probe, list and remove.

These are configuration routes on the launcher app (session token required). They never
start, stop or install anything: an external engine is a server the user already runs,
and the launcher's only claim about it is "I can reach this address".

The probe is the one operation that opens a connection, and its result is written back
to the registry so a failed engine stays visibly failed after a restart.
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

router = APIRouter()

# Loopback is the default and the product's premise. Set this to allow a LAN address,
# and say so in the response so the UI can show a warning next to the engine.
ALLOW_REMOTE_ENV = "LUNARSHROUD_ALLOW_REMOTE_ENGINES"


def _allow_remote() -> bool:
    import os

    return os.environ.get(ALLOW_REMOTE_ENV, "").strip() in ("1", "true", "yes")


@router.get("/api/engines")
async def api_list_engines():
    """Registered external engines, with their last probe outcome."""
    from core import engine_registry

    engines = await asyncio.to_thread(engine_registry.list_engines)
    return {
        "engines": [engine.to_dict() for engine in engines],
        "allow_remote": _allow_remote(),
    }


@router.post("/api/engines")
async def api_upsert_engine(body: dict):
    """Create or update one engine record.

    Validation refuses a remote host unless `LUNARSHROUD_ALLOW_REMOTE_ENGINES` is set,
    and refuses an ``api_key_env`` that looks like a key instead of a variable name —
    both mistakes end with a secret or a LAN address in a backed-up JSON file.
    """
    from core import engine_registry

    try:
        engine = await asyncio.to_thread(
            engine_registry.upsert_engine, body, allow_remote=_allow_remote()
        )
    except engine_registry.EngineError as error:
        raise HTTPException(400, str(error)) from error
    return engine.to_dict()


@router.delete("/api/engines/{engine_id}")
async def api_remove_engine(engine_id: str):
    from core import engine_registry

    removed = await asyncio.to_thread(engine_registry.remove_engine, engine_id)
    if not removed:
        raise HTTPException(404, "engine not found")
    return {"deleted": True}


@router.post("/api/engines/{engine_id}/probe")
async def api_probe_engine(engine_id: str):
    """Check reachability and record the outcome.

    Returns a `kind`-specific capability list so the UI can disable controls with a
    stated reason instead of offering something the engine cannot do.
    """
    from core import engine_client, engine_registry

    engine = await asyncio.to_thread(engine_registry.get_engine, engine_id)
    if engine is None:
        raise HTTPException(404, "engine not found")

    result = await engine_client.probe(engine)
    await asyncio.to_thread(
        engine_registry.record_probe,
        engine_id,
        ok=bool(result["ok"]),
        models=result.get("models") or [],
        error=result.get("error"),
    )
    refreshed = await asyncio.to_thread(engine_registry.get_engine, engine_id)
    return {
        "ok": result["ok"],
        "models": result.get("models") or [],
        "error": result.get("error"),
        "engine": refreshed.to_dict() if refreshed else None,
    }


@router.get("/api/engines/{engine_id}/capabilities")
async def api_engine_capabilities(engine_id: str):
    """What this engine can do, expressed as capability names.

    A generic OpenAI server has no ``/tokenize`` and no ``/health``; the UI uses this to
    grey out the token counter and to label it as an estimate, rather than rendering a
    precise-looking number it cannot support.
    """
    from core import engine_registry

    engine = await asyncio.to_thread(engine_registry.get_engine, engine_id)
    if engine is None:
        raise HTTPException(404, "engine not found")
    return {
        "id": engine.id,
        "kind": engine.kind,
        "launch": engine.launch,
        "capabilities": sorted(engine.capabilities),
        "exact_token_count": engine.supports("tokenize"),
    }


@router.post("/api/engines/{engine_id}/chat/completions")
async def api_engine_chat(engine_id: str, body: dict):
    """Proxy a streamed chat completion to a registered external engine.

    **This route is what makes `docs/ENGINES.md` true.** The table there has always
    claimed "Chat: POST /v1/chat/completions", and `engine_client.chat_stream` was
    implemented and covered by `manual_engine_e2e.py`, but no route ever called it —
    so a user could register an engine, probe it, see it as reachable, and still have
    no way to talk to it. Document-versus-implementation drift of exactly the kind
    AGENTS §2.34 describes.

    The upstream body is forwarded **as the client sent it**, with two exceptions the
    engine client imposes and documents: `model` comes from the engine record (the
    configured model is the one that was probed) and `stream` is forced on.

    Errors are translated, not propagated raw: `EngineUnavailable` becomes a 502 with
    a readable reason, because "engine is not reachable" is a fact about the user's
    other process, not a defect in the launcher.
    """
    from core import engine_client, engine_registry

    engine = await asyncio.to_thread(engine_registry.get_engine, engine_id)
    if engine is None:
        raise HTTPException(404, "engine not found")
    if not isinstance(body, dict):
        raise HTTPException(400, "body must be an object")

    try:
        client, response = await engine_client.chat_stream(engine, body)
    except engine_client.EngineUnavailable as error:
        raise HTTPException(502, str(error)) from error

    async def relay():
        try:
            if response.status_code >= 400:
                detail = (await response.aread()).decode("utf-8", "replace")[:500]
                payload = {
                    "error": (
                        "the engine returned HTTP "
                        + str(response.status_code)
                        + ": "
                        + detail
                    )
                }
                import json

                yield ("data: " + json.dumps(payload) + "\n\n").encode()
                return
            async for chunk in response.aiter_bytes():
                yield chunk
        finally:
            await response.aclose()
            await client.aclose()

    return StreamingResponse(
        relay(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/api/speech/transcribe")
async def api_transcribe_audio(body: dict):
    """Transcribe one audio clip using the engine the user selected.

    **Why this is not a bundled model.** Whisper is a different binary with a
    different API, and every local option (faster-whisper, openai-whisper) pulls in
    torch and CUDA wheels that would take the portable package from 40 MB to
    gigabytes — `AGENTS.md` §4 rules that out. Users who want local speech already
    run a whisper.cpp or faster-whisper server, both of which expose this exact
    OpenAI-compatible endpoint. So the launcher registers it like any other engine.

    Three conditions, enforced here: an engine is selected, it exists, and the body
    carries base64 audio. A missing engine is a 400 with a message telling the user
    to pick one — not a silent no-op.
    """
    if not isinstance(body, dict):
        raise HTTPException(400, "body must be an object")
    from core import engine_client, engine_registry

    engine_id = str(body.get("engine_id") or "").strip()
    if not engine_id:
        raise HTTPException(
            400,
            "no speech engine is selected; register an OpenAI-compatible transcription "
            "server under Settings -> System & engines and pick it under Settings -> "
            "Shortcuts, or set speech_engine_id",
        )
    engine = await asyncio.to_thread(engine_registry.get_engine, engine_id)
    if engine is None:
        raise HTTPException(404, "speech engine not found")

    encoded = body.get("audio")
    if not isinstance(encoded, str) or not encoded:
        raise HTTPException(400, "audio must be a base64 string")
    import base64
    import binascii

    try:
        audio = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as error:
        raise HTTPException(400, f"audio is not valid base64: {error}") from error

    try:
        result = await engine_client.transcribe(
            engine,
            audio,
            filename=str(body.get("filename") or "audio.wav"),
            language=str(body.get("language") or ""),
            model=str(body.get("model") or ""),
        )
    except engine_client.EngineUnavailable as error:
        raise HTTPException(502, str(error)) from error
    return result
