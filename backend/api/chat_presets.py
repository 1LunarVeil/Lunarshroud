"""Chat presets and new-conversation default settings routes.

All state lives in ``core.chat_presets``.  Handlers only translate the HTTP
contract:

* ``GET    /api/chat-presets``             -> public state
* ``POST   /api/chat-presets``             -> ``{preset, state}``
* ``PUT    /api/chat-presets/defaults``    -> state (clears default preset)
* ``PUT    /api/chat-presets/default``     -> state
* ``PUT    /api/chat-presets/{preset_id}`` -> ``{preset, state}``
* ``DELETE /api/chat-presets/{preset_id}`` -> state

``/defaults`` and ``/default`` are registered before ``/{preset_id}`` so a
literal path can never be swallowed by the path parameter.
"""
from __future__ import annotations

import asyncio

from core import chat_presets
from fastapi import APIRouter, HTTPException

router = APIRouter()


@router.get("/api/chat-presets")
async def api_list_chat_presets():
    return await asyncio.to_thread(chat_presets.get_state)


@router.post("/api/chat-presets")
async def api_create_chat_preset(body: dict):
    set_default = body.get("set_default", False)
    if not isinstance(set_default, bool):
        raise HTTPException(400, "set_default must be a boolean")
    try:
        preset = await asyncio.to_thread(
            chat_presets.create_preset,
            body.get("name"),
            body.get("description", ""),
            body.get("system", ""),
            body.get("params"),
            set_default=set_default,
        )
        state = await asyncio.to_thread(chat_presets.get_state)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    return {"preset": preset, "state": state}


@router.put("/api/chat-presets/defaults")
async def api_update_chat_preset_defaults(body: dict):
    # ``system`` omitted means "unchanged"; an explicit empty string clears it
    # (a JSON null is accepted as the same explicit clear).  ``params: null`` is
    # "unchanged".  A body that supplies neither is a no-op and keeps the
    # current defaults and ``default_preset_id``.
    system = None
    if "system" in body:
        system = body.get("system")
        if system is None:
            system = ""
    params = None
    if "params" in body and body.get("params") is not None:
        params = body.get("params")
    try:
        return await asyncio.to_thread(
            chat_presets.update_defaults, system, params
        )
    except ValueError as error:
        raise HTTPException(400, str(error)) from error


@router.put("/api/chat-presets/default")
async def api_set_default_chat_preset(body: dict):
    if "preset_id" not in body:
        raise HTTPException(400, "preset_id is required (string or null)")
    try:
        return await asyncio.to_thread(
            chat_presets.set_default_preset, body.get("preset_id")
        )
    except KeyError as error:
        raise HTTPException(404, "preset not found") from error
    except ValueError as error:
        raise HTTPException(400, str(error)) from error


@router.put("/api/chat-presets/{preset_id}")
async def api_update_chat_preset(preset_id: str, body: dict):
    kwargs: dict = {}
    if "name" in body:
        kwargs["name"] = body.get("name")
    if "description" in body:
        kwargs["description"] = body.get("description")
    if "system" in body:
        value = body.get("system")
        kwargs["system"] = "" if value is None else value
    if "params" in body and body.get("params") is not None:
        kwargs["params"] = body.get("params")
    try:
        preset = await asyncio.to_thread(
            chat_presets.update_preset, preset_id, **kwargs
        )
        state = await asyncio.to_thread(chat_presets.get_state)
    except KeyError as error:
        raise HTTPException(404, "preset not found") from error
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    return {"preset": preset, "state": state}


@router.delete("/api/chat-presets/{preset_id}")
async def api_delete_chat_preset(preset_id: str):
    try:
        return await asyncio.to_thread(chat_presets.delete_preset, preset_id)
    except KeyError as error:
        raise HTTPException(404, "preset not found") from error
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
