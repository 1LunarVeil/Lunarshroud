"""Chat presets and the authoritative new-conversation defaults.

LM Studio-style presets bundle a system prompt with sampling parameters that
can be applied to a conversation in one click.  This module is the single
storage authority for both the presets and the "new conversation defaults":

* ``DATA_DIR/chat-presets.json`` (one small JSON document);
* all writes go through ``core.atomic_json.atomic_write_json``;
* every read tolerates a corrupt document: the bad file is quarantined as
  ``chat-presets.json.corrupt`` (never overwritten) and the default state is
  returned, so a damaged file cannot take down chat creation or startup;
* mutations are serialized with a module-level ``threading.RLock``.

Public parameters are a closed allow-list.  Unknown or empty keys are refused
instead of being silently dropped: the frontend renders backend errors through
its generic i18n mapping, and a silently ignored sampling parameter is exactly
the "UI says saved, model never saw it" failure this repository keeps guarding
against.
"""
from __future__ import annotations

import copy
import json
import logging
import math
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import config as _config

from core import chat_store
from core.atomic_json import atomic_write_json

LOGGER = logging.getLogger(__name__)

SCHEMA_VERSION = 1
STATE_FILENAME = "chat-presets.json"

MAX_PRESETS = 200
MAX_NAME_CHARS = 80
MAX_DESCRIPTION_CHARS = 2000
MAX_SYSTEM_CHARS = chat_store.MAX_SYSTEM_CHARS

# The defaults a fresh conversation gets when the request omits ``params``.
# ``max_tokens`` is 8192 (not the old frontend-only 2048): reasoning models
# spend part of the completion budget on thinking, and 2048 was routinely
# exhausted before the answer started.
DEFAULT_CHAT_PARAMS: dict[str, Any] = {
    "temperature": 0.8,
    "top_p": 0.95,
    "top_k": 40,
    "min_p": 0.05,
    "repeat_penalty": 1.1,
    "max_tokens": 8192,
    "thinking": "auto",
}

PARAM_KEYS = frozenset({*DEFAULT_CHAT_PARAMS, "seed"})

# Loaded ids are only used as opaque lookup keys.  Generated ids always match
# ``preset_<hex20>``; the looser pattern accepts older/hand-written ids without
# letting whitespace or control characters into API paths.
_PRESET_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")

_LOCK = threading.RLock()
_UNSET = object()


class _CorruptState(Exception):
    """Top-level document is unreadable or structurally wrong."""


def _state_path() -> Path:
    # Read config.DATA_DIR dynamically: tests (and data-dir migration) swap it.
    return Path(_config.DATA_DIR) / STATE_FILENAME


def _default_state() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "presets": [],
        "defaults": {
            "system": "",
            "params": copy.deepcopy(DEFAULT_CHAT_PARAMS),
        },
        "default_preset_id": None,
    }


def _clean_name(value: Any) -> str:
    if value is None:
        raise ValueError("name is required")
    if not isinstance(value, str):
        raise ValueError("name must be a string")
    name = value.strip()
    if not name:
        raise ValueError("name is required")
    if len(name) > MAX_NAME_CHARS:
        raise ValueError(f"name must be at most {MAX_NAME_CHARS} characters")
    return name


def _clean_description(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("description must be a string")
    if len(value) > MAX_DESCRIPTION_CHARS:
        raise ValueError(
            f"description must be at most {MAX_DESCRIPTION_CHARS} characters"
        )
    return value


def _clean_system(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("system must be a string")
    if len(value) > MAX_SYSTEM_CHARS:
        raise ValueError(f"system must be at most {MAX_SYSTEM_CHARS} characters")
    return value


def _clean_param_value(key: str, value: Any) -> Any:
    if key not in PARAM_KEYS:
        raise ValueError(f"unknown parameter: {key!r}")
    # One shared table with conversation storage: ranges, integer rules, the
    # JS-safe seed bound and the exact error wording all live in chat_store.
    return chat_store.validate_generation_param(key, value)


def _validate_params_object(provided: Any) -> dict[str, Any]:
    if provided is None:
        return {}
    if not isinstance(provided, dict):
        raise ValueError("params must be an object")
    cleaned: dict[str, Any] = {}
    for key, value in provided.items():
        if not isinstance(key, str) or not key or key not in PARAM_KEYS:
            raise ValueError(f"unknown parameter: {key!r}")
        cleaned[key] = _clean_param_value(key, value)
    return cleaned


def _complete_params(provided: Any) -> dict[str, Any]:
    """Return a full parameter set: defaults overlaid with ``provided``."""
    cleaned = copy.deepcopy(DEFAULT_CHAT_PARAMS)
    cleaned.update(_validate_params_object(provided))
    return cleaned


def _merge_params(base: Any, provided: Any) -> dict[str, Any]:
    """Merge ``provided`` onto ``base`` (defaults for anything missing/invalid)."""
    merged = copy.deepcopy(DEFAULT_CHAT_PARAMS)
    if isinstance(base, dict):
        for key, value in base.items():
            if isinstance(key, str) and key in PARAM_KEYS:
                merged[key] = _clean_param_value(key, value)
    merged.update(_validate_params_object(provided))
    return merged


def _unique_name_key(name: str) -> str:
    return name.casefold()


def _ensure_unique_name(
    presets: list[dict[str, Any]], name: str, *, exclude_id: str | None = None
) -> None:
    target = _unique_name_key(name)
    for preset in presets:
        if exclude_id is not None and preset.get("id") == exclude_id:
            continue
        if _unique_name_key(str(preset.get("name") or "")) == target:
            raise ValueError(f"a preset named {name!r} already exists")


def _new_preset_id(presets: list[dict[str, Any]]) -> str:
    existing = {str(preset.get("id")) for preset in presets}
    while True:
        candidate = f"preset_{uuid.uuid4().hex[:20]}"
        if candidate not in existing:
            return candidate


def _quarantine_corrupt(path: Path, reason: str) -> Path | None:
    """Rename a corrupt document aside without ever overwriting older evidence."""
    base = Path(str(path) + ".corrupt")
    target = base
    counter = 1
    while target.exists():
        target = Path(f"{base}.{counter}")
        counter += 1
    try:
        os.replace(path, target)
    except OSError as error:
        LOGGER.warning(
            "chat presets file %s is corrupt (%s) and could not be quarantined: %s; "
            "using defaults",
            path,
            reason,
            error,
        )
        return None
    LOGGER.warning(
        "chat presets file %s is corrupt (%s); moved it to %s and reset to defaults",
        path,
        reason,
        target.name,
    )
    return target


def _loaded_timestamp(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    try:
        numeric = float(value)
    except (OverflowError, TypeError, ValueError):
        return 0.0
    return numeric if math.isfinite(numeric) else 0.0


def _load_preset(raw: Any, seen_ids: set[str], seen_names: set[str]) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        LOGGER.warning("skipping malformed chat preset entry")
        return None
    preset_id = raw.get("id")
    if (
        not isinstance(preset_id, str)
        or not _PRESET_ID_RE.match(preset_id)
        or preset_id in seen_ids
    ):
        LOGGER.warning("skipping chat preset with an invalid or duplicate id")
        return None
    try:
        preset = {
            "id": preset_id,
            "name": _clean_name(raw.get("name")),
            "description": _clean_description(raw.get("description", "")),
            "system": _clean_system(raw.get("system", "")),
            "params": _complete_params(raw.get("params")),
            "created_at": _loaded_timestamp(raw.get("created_at")),
            "updated_at": _loaded_timestamp(raw.get("updated_at")),
        }
    except ValueError as error:
        LOGGER.warning("skipping invalid chat preset %r: %s", preset_id, error)
        return None
    name_key = _unique_name_key(preset["name"])
    if name_key in seen_names:
        LOGGER.warning("skipping chat preset with duplicate name %r", preset["name"])
        return None
    seen_ids.add(preset_id)
    seen_names.add(name_key)
    return preset


def _load_state() -> dict[str, Any]:
    """Read the document from disk, tolerating and quarantining corruption."""
    path = _state_path()
    try:
        raw_text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return _default_state()
    except UnicodeError:
        _quarantine_corrupt(path, "not valid UTF-8")
        return _default_state()
    except OSError as error:
        LOGGER.warning("could not read chat presets file %s: %s; using defaults", path, error)
        return _default_state()
    try:
        data = json.loads(raw_text)
    except (ValueError, RecursionError) as error:
        _quarantine_corrupt(path, f"invalid JSON: {error}")
        return _default_state()
    try:
        if not isinstance(data, dict):
            raise _CorruptState("top-level value is not an object")
        if data.get("schema_version") != SCHEMA_VERSION:
            raise _CorruptState("unsupported schema_version")
        raw_presets = data.get("presets")
        if not isinstance(raw_presets, list):
            raise _CorruptState("presets is not a list")
        raw_defaults = data.get("defaults")
        if not isinstance(raw_defaults, dict):
            raise _CorruptState("defaults is not an object")
    except _CorruptState as error:
        _quarantine_corrupt(path, str(error))
        return _default_state()

    presets: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_names: set[str] = set()
    for raw in raw_presets:
        if len(presets) >= MAX_PRESETS:
            LOGGER.warning(
                "chat presets file holds more than %s entries; extra entries ignored",
                MAX_PRESETS,
            )
            break
        preset = _load_preset(raw, seen_ids, seen_names)
        if preset is not None:
            presets.append(preset)

    try:
        default_system = _clean_system(raw_defaults.get("system", ""))
    except ValueError as error:
        LOGGER.warning("invalid preset defaults.system (%s); using empty", error)
        default_system = ""
    raw_default_params = raw_defaults.get("params")
    try:
        default_params = _merge_params(DEFAULT_CHAT_PARAMS, raw_default_params)
    except ValueError as error:
        LOGGER.warning("invalid preset defaults.params (%s); using defaults", error)
        default_params = copy.deepcopy(DEFAULT_CHAT_PARAMS)

    raw_default_id = data.get("default_preset_id")
    if isinstance(raw_default_id, str) and raw_default_id in seen_ids:
        default_preset_id: str | None = raw_default_id
    else:
        if raw_default_id is not None:
            LOGGER.warning(
                "default preset %r does not exist; falling back to default settings",
                raw_default_id,
            )
        default_preset_id = None

    return {
        "schema_version": SCHEMA_VERSION,
        "presets": presets,
        "defaults": {"system": default_system, "params": default_params},
        "default_preset_id": default_preset_id,
    }


def _save_state(state: dict[str, Any]) -> None:
    atomic_write_json(_state_path(), state)


def _find_preset(state: dict[str, Any], preset_id: Any) -> dict[str, Any]:
    if not isinstance(preset_id, str) or not preset_id:
        raise KeyError(str(preset_id))
    for preset in state["presets"]:
        if preset["id"] == preset_id:
            return preset
    raise KeyError(preset_id)


def get_state() -> dict[str, Any]:
    """Return the public state (freshly loaded and detached from internal data)."""
    with _LOCK:
        return copy.deepcopy(_load_state())


def create_preset(
    name: str,
    description: str = "",
    system: str = "",
    params: dict[str, Any] | None = None,
    set_default: bool = False,
) -> dict[str, Any]:
    """Create one preset and return it.

    ``set_default=True`` selects it as the new-conversation default in the same
    state write, so a failed write can never leave a half-created preset that
    a retry then rejects as a duplicate name.
    """
    clean_name = _clean_name(name)
    clean_description = _clean_description(description)
    clean_system = _clean_system(system)
    clean_params = _complete_params(params)
    chat_store.validate_params_payload(clean_system, clean_params)
    with _LOCK:
        state = _load_state()
        if len(state["presets"]) >= MAX_PRESETS:
            raise ValueError(f"too many presets (max {MAX_PRESETS})")
        _ensure_unique_name(state["presets"], clean_name)
        now = time.time()
        preset = {
            "id": _new_preset_id(state["presets"]),
            "name": clean_name,
            "description": clean_description,
            "system": clean_system,
            "params": clean_params,
            "created_at": now,
            "updated_at": now,
        }
        state["presets"].append(preset)
        if set_default:
            state["default_preset_id"] = preset["id"]
        _save_state(state)
        return copy.deepcopy(preset)


def update_preset(
    preset_id: str,
    name: Any = _UNSET,
    description: Any = _UNSET,
    system: Any = _UNSET,
    params: Any = _UNSET,
) -> dict[str, Any]:
    """Update the supplied fields of one preset; omitted fields stay unchanged.

    Supplying ``params`` replaces the complete parameter set (missing keys are
    filled with the defaults); it does not merge with the preset's old params.
    ``params=None`` (and omission) leaves the stored params untouched, matching
    ``PUT /defaults``: there is no "reset to factory" spelling through null —
    send ``{}`` for that.
    """
    with _LOCK:
        state = _load_state()
        preset = _find_preset(state, preset_id)
        if name is not _UNSET:
            clean_name = _clean_name(name)
            _ensure_unique_name(
                state["presets"], clean_name, exclude_id=preset["id"]
            )
            preset["name"] = clean_name
        if description is not _UNSET:
            preset["description"] = _clean_description(description)
        if system is not _UNSET:
            preset["system"] = _clean_system(system)
        if params is not _UNSET and params is not None:
            preset["params"] = _complete_params(params)
        chat_store.validate_params_payload(preset["system"], preset["params"])
        preset["updated_at"] = time.time()
        _save_state(state)
        return copy.deepcopy(preset)


def delete_preset(preset_id: str) -> dict[str, Any]:
    """Delete one preset and return the resulting public state."""
    with _LOCK:
        state = _load_state()
        preset = _find_preset(state, preset_id)
        state["presets"] = [
            item for item in state["presets"] if item["id"] != preset["id"]
        ]
        if state.get("default_preset_id") == preset["id"]:
            state["default_preset_id"] = None
        _save_state(state)
        return copy.deepcopy(state)


def set_default_preset(preset_id: str | None) -> dict[str, Any]:
    """Select (or clear) the default preset and return the public state."""
    with _LOCK:
        state = _load_state()
        if preset_id is None:
            state["default_preset_id"] = None
        else:
            if not isinstance(preset_id, str):
                raise ValueError("preset_id must be a string or null")
            preset = _find_preset(state, preset_id)
            # Every preset selected as the default must be inheritable by a new
            # conversation; validate system+params against the session budget.
            chat_store.validate_params_payload(preset["system"], preset["params"])
            state["default_preset_id"] = preset["id"]
        _save_state(state)
        return copy.deepcopy(state)


def update_defaults(
    system: str | None = None, params: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Update the default conversation settings and clear the default preset.

    ``system=None`` / ``params=None`` mean "leave that field unchanged"; pass
    ``system=""`` to clear the stored system prompt.  Supplied params are merged
    onto the current defaults and then validated as one complete set.  When
    neither field is supplied (e.g. ``PUT /defaults {}`` or ``params: null``)
    this is a no-op: the current defaults and ``default_preset_id`` are kept.
    """
    with _LOCK:
        state = _load_state()
        changed = False
        if system is not None:
            state["defaults"]["system"] = _clean_system(system)
            changed = True
        if params is not None:
            state["defaults"]["params"] = _merge_params(
                state["defaults"]["params"], params
            )
            changed = True
        if not changed:
            return copy.deepcopy(state)
        chat_store.validate_params_payload(
            state["defaults"]["system"], state["defaults"]["params"]
        )
        # The freshly saved defaults must take effect immediately: keeping a
        # stale default preset selected would shadow them forever.
        state["default_preset_id"] = None
        _save_state(state)
        return copy.deepcopy(state)


def effective_new_conversation_payload() -> dict[str, Any]:
    """Return ``{system, params}`` a new conversation should start with.

    The selected default preset wins when it still exists; otherwise the saved
    defaults apply.  ``system`` is returned separately (possibly ``""``) and is
    injected into ``params["system"]`` by the caller only when non-empty.
    """
    with _LOCK:
        state = _load_state()
        default_id = state.get("default_preset_id")
        if isinstance(default_id, str):
            for preset in state["presets"]:
                if preset["id"] == default_id:
                    return {
                        "system": preset["system"],
                        "params": copy.deepcopy(preset["params"]),
                    }
        return {
            "system": state["defaults"]["system"],
            "params": copy.deepcopy(state["defaults"]["params"]),
        }
