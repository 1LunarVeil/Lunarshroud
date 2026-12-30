"""Chat presets and new-conversation defaults: storage, API and inheritance.

The store is a small JSON document (``DATA_DIR/chat-presets.json``) written
through ``atomic_write_json``. These tests pin the public shape, the tolerant
corrupt-file recovery (``.corrupt`` quarantine + defaults, never a dead API),
the validation rules, and the one write-time integration point: a new
conversation created without explicit ``params`` inherits the effective
defaults; one created with explicit ``params`` (including ``{}``) keeps them
verbatim so imports and advanced callers do not silently gain fields.
"""
from __future__ import annotations

import json
import logging
import re
import secrets
import threading

import pytest

AUTH_TOKEN = f"presets-it-{secrets.token_hex(16)}"
AUTH_HEADERS = {"X-LunarShroud-Token": AUTH_TOKEN}


@pytest.fixture
def presets(monkeypatch, tmp_path):
    import config
    from core import chat_presets

    data_dir = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    return chat_presets


@pytest.fixture
def api_client(monkeypatch, tmp_path):
    import config
    import main
    from core import chat_store, history_store, process_manager
    from fastapi.testclient import TestClient

    data_dir = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "CONFIG_FILE", data_dir / "config.json")
    monkeypatch.setattr(config, "HISTORY_DB", data_dir / "history.db")
    monkeypatch.setattr(config, "CHATS_DB", data_dir / "chats.db")
    monkeypatch.setattr(config, "_config", config.DEFAULT_CONFIG.copy())
    monkeypatch.setattr(history_store, "HISTORY_DB", data_dir / "history.db")
    monkeypatch.setattr(chat_store, "CHATS_DB", data_dir / "chats.db")
    monkeypatch.setattr(chat_store, "_initialized_paths", set())
    from core import knowledge_store

    monkeypatch.setattr(knowledge_store, "KNOWLEDGE_DB", data_dir / "knowledge.db")
    monkeypatch.setattr(knowledge_store, "_initialized_paths", set())
    monkeypatch.setattr(main, "DATA_DIR", data_dir)
    monkeypatch.setattr(main, "SESSION_TOKEN", AUTH_TOKEN)
    monkeypatch.setattr(main, "SESSION_ID", "presets-session")
    monkeypatch.setattr(main, "INSECURE_DEV_MODE", False)
    monkeypatch.setattr(process_manager, "_process_manager", None)

    with TestClient(main.app, headers=AUTH_HEADERS) as client:
        yield client, main


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


def test_get_state_starts_with_complete_defaults(presets):
    state = presets.get_state()
    assert set(state) == {"schema_version", "presets", "defaults", "default_preset_id"}
    assert state["schema_version"] == 1
    assert state["presets"] == []
    assert state["default_preset_id"] is None
    assert state["defaults"]["system"] == ""
    assert state["defaults"]["params"] == presets.DEFAULT_CHAT_PARAMS
    assert state["defaults"]["params"] == {
        "temperature": 0.8,
        "top_p": 0.95,
        "top_k": 40,
        "min_p": 0.05,
        "repeat_penalty": 1.1,
        "max_tokens": 8192,
        "thinking": "auto",
    }
    assert presets.MAX_PRESETS == 200
    assert presets.MAX_NAME_CHARS == 80
    assert presets.MAX_SYSTEM_CHARS == 20_000


def test_create_update_delete_round_trip_and_disk_persistence(presets, tmp_path):
    created = presets.create_preset(
        "  Analyst  ",
        description="careful",
        system="You are terse.",
        params={"temperature": 0.2, "seed": 7},
    )
    assert re.fullmatch(r"preset_[0-9a-f]{20}", created["id"])
    assert created["name"] == "Analyst"
    assert created["description"] == "careful"
    assert created["system"] == "You are terse."
    assert created["params"]["temperature"] == 0.2
    assert created["params"]["seed"] == 7
    assert created["params"]["top_p"] == 0.95
    assert created["params"]["max_tokens"] == 8192
    assert created["params"]["min_p"] == 0.05
    assert created["params"]["thinking"] == "auto"
    assert created["created_at"] > 0
    assert created["created_at"] == created["updated_at"]

    # The document is on disk in the documented schema, so a fresh process
    # (which shares no memory with this module) reads the same preset back.
    path = tmp_path / "data" / "chat-presets.json"
    assert path.is_file()
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["schema_version"] == 1
    assert raw["presets"] == [created]
    assert raw["defaults"] == {
        "system": "",
        "params": presets.DEFAULT_CHAT_PARAMS,
    }
    assert raw["default_preset_id"] is None
    assert presets.get_state()["presets"] == [created]

    updated = presets.update_preset(
        created["id"],
        name="Analyst 2",
        description="",
        system="",
        params={"max_tokens": 4096},
    )
    assert updated["id"] == created["id"]
    assert updated["name"] == "Analyst 2"
    assert updated["description"] == ""
    assert updated["system"] == ""
    # Replace semantics: a key omitted from `params` does not leak over.
    assert "seed" not in updated["params"]
    assert updated["params"]["max_tokens"] == 4096
    assert updated["params"]["temperature"] == 0.8
    assert updated["created_at"] == created["created_at"]
    assert updated["updated_at"] >= created["updated_at"]
    assert presets.get_state()["presets"] == [updated]

    deleted = presets.delete_preset(created["id"])
    assert deleted["presets"] == []
    assert json.loads(path.read_text(encoding="utf-8"))["presets"] == []

    # Leftover temporary files from atomic writes are cleaned up.
    assert list((tmp_path / "data").glob(".chat-presets.json.*.tmp")) == []


def test_state_is_loaded_from_disk_when_written_by_another_process(presets, tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    preset_id = "preset_" + "a" * 20
    (data_dir / "chat-presets.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "presets": [
                    {
                        "id": preset_id,
                        "name": "From disk",
                        "description": "",
                        "system": "hi",
                        "params": {"temperature": 0.4},
                        "created_at": 1.0,
                        "updated_at": 2.0,
                    }
                ],
                "defaults": {"system": "d", "params": {"top_p": 0.5}},
                "default_preset_id": preset_id,
            }
        ),
        encoding="utf-8",
    )
    state = presets.get_state()
    assert [p["name"] for p in state["presets"]] == ["From disk"]
    assert state["presets"][0]["params"]["temperature"] == 0.4
    assert state["presets"][0]["params"]["max_tokens"] == 8192
    assert state["defaults"]["params"]["top_p"] == 0.5
    assert state["defaults"]["params"]["min_p"] == 0.05
    assert state["default_preset_id"] == preset_id

    # Mutating through the store preserves unrelated loaded fields.
    updated = presets.update_preset(preset_id, name="Renamed")
    assert updated["system"] == "hi"
    assert updated["params"]["temperature"] == 0.4
    assert updated["created_at"] == 1.0
    assert presets.effective_new_conversation_payload()["system"] == "hi"


def test_names_are_trimmed_bounded_and_unique_case_insensitively(presets):
    first = presets.create_preset("Helper")
    with pytest.raises(ValueError, match="already exists"):
        presets.create_preset("  helper ")
    with pytest.raises(ValueError, match="name"):
        presets.create_preset("   ")
    with pytest.raises(ValueError, match="name"):
        presets.create_preset(None)
    with pytest.raises(ValueError, match="name"):
        presets.create_preset(123)
    with pytest.raises(ValueError, match="at most 80"):
        presets.create_preset("x" * 81)
    assert len(presets.create_preset("y" * 80)["name"]) == 80

    second = presets.create_preset("Other")
    with pytest.raises(ValueError, match="already exists"):
        presets.update_preset(second["id"], name="HELPER")
    # Renaming to one's own name (with different case) is not a duplicate.
    renamed = presets.update_preset(first["id"], name="HELPER")
    assert renamed["name"] == "HELPER"
    with pytest.raises(ValueError, match="at most 80"):
        presets.update_preset(first["id"], name="z" * 81)


def test_system_length_and_clearing(presets):
    exact = "s" * 20_000
    created = presets.create_preset("Long", system=exact)
    assert presets.get_state()["presets"][0]["system"] == exact
    with pytest.raises(ValueError, match="at most 20000"):
        presets.create_preset("Too long", system="s" * 20_001)
    with pytest.raises(ValueError, match="system must be a string"):
        presets.create_preset("Bad system", system=123)
    with pytest.raises(ValueError, match="system must be a string"):
        presets.update_preset(created["id"], system=["bad"])
    cleared = presets.update_preset(created["id"], system="")
    assert cleared["system"] == ""
    # Explicit None on update/create clears rather than failing.
    assert presets.update_preset(created["id"], system=None)["system"] == ""
    assert presets.create_preset("Null system", system=None)["system"] == ""


@pytest.mark.parametrize(
    ("params", "fragment"),
    [
        ({"bogus": 1}, "unknown parameter"),
        ({"": 1}, "unknown parameter"),
        ("not-an-object", "params must be an object"),
        ([], "params must be an object"),
        ({"temperature": "hot"}, "temperature must be a number"),
        ({"temperature": True}, "temperature must be a number"),
        ({"temperature": float("nan")}, "finite"),
        ({"top_p": float("inf")}, "finite"),
        ({"temperature": -0.1}, "temperature must be between"),
        ({"temperature": 5.01}, "temperature must be between"),
        ({"top_p": -0.01}, "top_p must be between"),
        ({"top_p": 1.01}, "top_p must be between"),
        ({"top_k": 40.0}, "top_k must be an integer"),
        ({"top_k": True}, "top_k must be an integer"),
        ({"top_k": -1}, "top_k must be between"),
        ({"top_k": 1001}, "top_k must be between"),
        ({"min_p": -0.01}, "min_p must be between"),
        ({"min_p": 1.01}, "min_p must be between"),
        ({"min_p": "0.05"}, "min_p must be a number"),
        ({"repeat_penalty": 0.05}, "repeat_penalty must be between"),
        ({"repeat_penalty": 5.01}, "repeat_penalty must be between"),
        ({"max_tokens": 0}, "max_tokens must be between"),
        ({"max_tokens": 1_048_577}, "max_tokens must be between"),
        ({"max_tokens": 1.5}, "max_tokens must be an integer"),
        ({"max_tokens": "8192"}, "max_tokens must be an integer"),
        ({"seed": -2}, "seed must be between"),
        ({"seed": 2**53}, "seed must be between -1 and 9007199254740991"),
        ({"seed": 1.5}, "seed must be an integer"),
        ({"seed": True}, "seed must be an integer"),
        ({"thinking": "maybe"}, "thinking must be"),
        ({"thinking": 1}, "thinking must be"),
    ],
)
def test_params_validation_matrix(presets, params, fragment):
    with pytest.raises(ValueError) as caught:
        presets.create_preset("Valid", params=params)
    assert fragment in str(caught.value)
    assert presets.get_state()["presets"] == []


def test_params_accept_boundaries_and_keep_optional_seed(presets):
    preset = presets.create_preset(
        "Bounds",
        params={
            "temperature": 0,
            "top_p": 1,
            "top_k": 0,
            "min_p": 0,
            "repeat_penalty": 0.1,
            "max_tokens": 1_048_576,
            "seed": -1,
            "thinking": "on",
        },
    )
    params = preset["params"]
    assert params["temperature"] == 0
    assert params["top_p"] == 1
    assert params["top_k"] == 0
    assert params["min_p"] == 0
    assert params["repeat_penalty"] == 0.1
    assert params["max_tokens"] == 1_048_576
    assert params["seed"] == -1
    assert params["thinking"] == "on"

    upper = presets.create_preset(
        "Upper",
        params={
            "temperature": 5,
            "top_k": 1000,
            "repeat_penalty": 5,
            "seed": 2**53 - 1,
            "thinking": "off",
        },
    )
    assert upper["params"]["temperature"] == 5
    assert upper["params"]["top_k"] == 1000
    assert upper["params"]["repeat_penalty"] == 5
    assert upper["params"]["seed"] == 2**53 - 1
    assert upper["params"]["thinking"] == "off"

    # seed is optional and stays absent unless supplied.
    no_seed = presets.create_preset("No seed")
    assert "seed" not in no_seed["params"]
    assert no_seed["params"] == presets.DEFAULT_CHAT_PARAMS
    # An empty params object is completed with defaults.
    assert presets.create_preset("Empty", params={})["params"] == presets.DEFAULT_CHAT_PARAMS


def test_preset_count_is_capped(presets, monkeypatch):
    monkeypatch.setattr(presets, "MAX_PRESETS", 3)
    for index in range(3):
        presets.create_preset(f"P{index}")
    with pytest.raises(ValueError, match="too many presets"):
        presets.create_preset("P3")
    state = presets.get_state()
    assert len(state["presets"]) == 3
    # Updating an existing preset still works at the cap.
    assert presets.update_preset(state["presets"][0]["id"], name="P0 renamed")["name"] == "P0 renamed"


def test_deleting_and_unknown_ids(presets):
    with pytest.raises(KeyError):
        presets.update_preset("preset_missing", name="x")
    with pytest.raises(KeyError):
        presets.delete_preset("preset_missing")
    with pytest.raises(KeyError):
        presets.set_default_preset("preset_missing")
    with pytest.raises(ValueError, match="preset_id"):
        presets.set_default_preset(123)
    assert presets.get_state()["default_preset_id"] is None


def test_update_preset_params_none_preserves_and_empty_resets(presets):
    created = presets.create_preset(
        "P", params={"temperature": 0.2, "seed": 7}
    )
    kept = presets.update_preset(created["id"], params=None)
    assert kept["params"]["temperature"] == 0.2
    assert kept["params"]["seed"] == 7

    reset = presets.update_preset(created["id"], params={})
    assert reset["params"] == presets.DEFAULT_CHAT_PARAMS
    assert "seed" not in reset["params"]


def test_default_preset_takes_precedence_and_clearing_falls_back(presets):
    preset = presets.create_preset(
        "Focused",
        system="preset system",
        params={"temperature": 0.1, "max_tokens": 1024},
    )
    presets.update_defaults(system="default system", params={"temperature": 0.4})
    selected = presets.set_default_preset(preset["id"])
    assert selected["default_preset_id"] == preset["id"]

    effective = presets.effective_new_conversation_payload()
    assert effective["system"] == "preset system"
    assert effective["params"]["temperature"] == 0.1
    assert effective["params"]["max_tokens"] == 1024
    assert effective["params"]["min_p"] == 0.05
    assert effective["params"]["thinking"] == "auto"
    assert "system" not in effective["params"]

    cleared = presets.set_default_preset(None)
    assert cleared["default_preset_id"] is None
    effective = presets.effective_new_conversation_payload()
    assert effective["system"] == "default system"
    assert effective["params"]["temperature"] == 0.4
    assert effective["params"]["max_tokens"] == 8192
    assert effective["params"]["min_p"] == 0.05


def test_updating_defaults_clears_default_preset_and_merges_params(presets):
    preset = presets.create_preset("P", system="p", params={"top_p": 0.5})
    presets.set_default_preset(preset["id"])

    state = presets.update_defaults(
        system="fresh", params={"temperature": 0.3, "seed": 42}
    )
    assert state["default_preset_id"] is None
    assert state["defaults"]["system"] == "fresh"
    assert state["defaults"]["params"]["temperature"] == 0.3
    assert state["defaults"]["params"]["seed"] == 42
    assert state["defaults"]["params"]["max_tokens"] == 8192
    # The preset's overrides are not merged into defaults.
    assert state["defaults"]["params"]["top_p"] == 0.95

    # Later updates merge with the *current* defaults, not the factory set.
    merged = presets.update_defaults(params={"top_p": 0.8})
    params = merged["defaults"]["params"]
    assert params["top_p"] == 0.8
    assert params["temperature"] == 0.3
    assert params["seed"] == 42
    assert params["min_p"] == 0.05

    # A rejected update leaves the saved defaults untouched.
    before = presets.get_state()
    with pytest.raises(ValueError):
        presets.update_defaults(params={"temperature": 99})
    with pytest.raises(ValueError):
        presets.update_defaults(system="s" * 20_001)
    assert presets.get_state() == before

    cleared = presets.update_defaults(system="")
    assert cleared["defaults"]["system"] == ""
    assert cleared["defaults"]["params"]["temperature"] == 0.3


def test_deleting_the_default_preset_falls_back_to_defaults(presets):
    presets.update_defaults(system="saved", params={"temperature": 0.6})
    preset = presets.create_preset("P", system="p", params={"temperature": 0.2})
    presets.set_default_preset(preset["id"])

    state = presets.delete_preset(preset["id"])
    assert state["default_preset_id"] is None
    assert state["presets"] == []
    effective = presets.effective_new_conversation_payload()
    assert effective["system"] == "saved"
    assert effective["params"]["temperature"] == 0.6


def test_effective_payload_defaults_when_no_default_preset(presets):
    effective = presets.effective_new_conversation_payload()
    assert effective["system"] == ""
    assert effective["params"] == presets.DEFAULT_CHAT_PARAMS


def test_get_state_and_effective_payload_return_detached_copies(presets):
    presets.create_preset("Copy", params={"temperature": 0.4})
    state = presets.get_state()
    state["presets"][0]["params"]["temperature"] = 99
    state["defaults"]["params"]["max_tokens"] = 1
    fresh = presets.get_state()
    assert fresh["presets"][0]["params"]["temperature"] == 0.4
    assert fresh["defaults"]["params"]["max_tokens"] == 8192

    effective = presets.effective_new_conversation_payload()
    effective["params"]["max_tokens"] = 2
    assert presets.effective_new_conversation_payload()["params"]["max_tokens"] == 8192


def test_corrupt_state_file_is_quarantined_and_defaults_returned(
    presets, tmp_path, caplog
):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "chat-presets.json"
    path.write_text("{ not json", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="core.chat_presets"):
        state = presets.get_state()
    assert state["schema_version"] == 1
    assert state["presets"] == []
    assert state["default_preset_id"] is None
    assert state["defaults"]["params"] == presets.DEFAULT_CHAT_PARAMS
    backup = data_dir / "chat-presets.json.corrupt"
    assert backup.is_file()
    assert backup.read_text(encoding="utf-8") == "{ not json"
    assert any("chat presets" in record.getMessage().lower() for record in caplog.records)

    # The store keeps working after recovery.
    created = presets.create_preset("Recovered")
    assert presets.get_state()["presets"] == [created]
    assert json.loads(path.read_text(encoding="utf-8"))["presets"] == [created]

    # A second corruption never overwrites the first piece of evidence.
    path.write_text("still broken", encoding="utf-8")
    assert presets.get_state()["presets"] == []
    assert (data_dir / "chat-presets.json.corrupt").read_text(encoding="utf-8") == "{ not json"
    assert (data_dir / "chat-presets.json.corrupt.1").read_text(encoding="utf-8") == "still broken"


@pytest.mark.parametrize(
    "payload",
    [
        "[]",
        json.dumps({"schema_version": 99, "presets": []}),
        json.dumps(
            {"schema_version": 1, "presets": "not-a-list", "defaults": {"system": "", "params": {}}}
        ),
        json.dumps({"schema_version": 1, "presets": [], "defaults": "nope"}),
    ],
)
def test_structurally_invalid_state_is_quarantined(presets, tmp_path, payload):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "chat-presets.json").write_text(payload, encoding="utf-8")
    state = presets.get_state()
    assert state["presets"] == []
    assert state["default_preset_id"] is None
    assert state["defaults"]["params"] == presets.DEFAULT_CHAT_PARAMS
    assert (data_dir / "chat-presets.json.corrupt").read_text(encoding="utf-8") == payload


def test_invalid_entries_are_skipped_without_losing_valid_ones(presets, tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    good_id = "preset_" + "a" * 20
    state = {
        "schema_version": 1,
        "presets": [
            {
                "id": good_id,
                "name": "Good",
                "description": "",
                "system": "",
                "params": {"temperature": 0.5},
                "created_at": 1.0,
                "updated_at": 1.0,
            },
            {
                "id": "preset_" + "b" * 20,
                "name": "Bad params",
                "params": {"bogus": 1},
            },
            "not-an-object",
        ],
        "defaults": {"system": "", "params": {"temperature": 0.3}},
        "default_preset_id": "preset_" + "b" * 20,
    }
    (data_dir / "chat-presets.json").write_text(json.dumps(state), encoding="utf-8")
    loaded = presets.get_state()
    assert [p["name"] for p in loaded["presets"]] == ["Good"]
    assert loaded["presets"][0]["params"]["temperature"] == 0.5
    assert loaded["presets"][0]["params"]["max_tokens"] == 8192
    assert loaded["defaults"]["params"]["temperature"] == 0.3
    assert loaded["defaults"]["params"]["max_tokens"] == 8192
    # A default pointing at a skipped preset falls back instead of dangling.
    assert loaded["default_preset_id"] is None
    assert not (data_dir / "chat-presets.json.corrupt").exists()


def test_concurrent_creates_are_serialized_and_leave_valid_json(presets, tmp_path):
    errors: list[BaseException] = []
    results: list[dict] = []

    def worker(index: int) -> None:
        try:
            results.append(presets.create_preset(f"Concurrent {index}"))
        except BaseException as error:  # noqa: BLE001 - surfaced by the assertion below
            errors.append(error)

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    state = presets.get_state()
    assert len(state["presets"]) == 12
    assert len(results) == 12
    assert {p["name"] for p in state["presets"]} == {
        f"Concurrent {index}" for index in range(12)
    }
    data_dir = tmp_path / "data"
    raw = json.loads((data_dir / "chat-presets.json").read_text(encoding="utf-8"))
    assert len(raw["presets"]) == 12
    assert list(data_dir.glob(".chat-presets.json.*.tmp")) == []


# ---------------------------------------------------------------------------
# HTTP API
# ---------------------------------------------------------------------------


def test_presets_routes_require_the_session_token(api_client):
    client, _ = api_client
    for method, path in (
        ("GET", "/api/chat-presets"),
        ("POST", "/api/chat-presets"),
        ("PUT", "/api/chat-presets/defaults"),
        ("PUT", "/api/chat-presets/default"),
        ("DELETE", "/api/chat-presets/preset_missing"),
    ):
        response = client.request(
            method, path, headers={"X-LunarShroud-Token": "wrong-token"}
        )
        assert response.status_code == 401, (method, path, response.status_code)


def test_get_chat_presets_returns_empty_public_state(api_client):
    client, _ = api_client
    from core import chat_presets

    response = client.get("/api/chat-presets")
    assert response.status_code == 200
    assert response.json() == {
        "schema_version": 1,
        "presets": [],
        "defaults": {
            "system": "",
            "params": chat_presets.DEFAULT_CHAT_PARAMS,
        },
        "default_preset_id": None,
    }


def test_corrupt_presets_file_does_not_break_the_api_or_new_chats(api_client, tmp_path):
    client, _ = api_client
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "chat-presets.json").write_text("{broken", encoding="utf-8")

    state_response = client.get("/api/chat-presets")
    assert state_response.status_code == 200
    assert state_response.json()["presets"] == []
    assert state_response.json()["defaults"]["params"]["max_tokens"] == 8192
    assert (data_dir / "chat-presets.json.corrupt").read_text(encoding="utf-8") == "{broken"

    created = client.post("/api/chats", json={"title": "after corruption"})
    assert created.status_code == 200, created.text
    assert created.json()["params"]["max_tokens"] == 8192
    assert created.json()["params"]["min_p"] == 0.05


def test_create_update_delete_preset_routes(api_client):
    client, _ = api_client
    created = client.post(
        "/api/chat-presets",
        json={
            "name": "Creative",
            "description": "warmer",
            "system": "Be creative.",
            "params": {"temperature": 1.2, "top_p": 0.9},
            "set_default": True,
        },
    )
    assert created.status_code == 200, created.text
    body = created.json()
    assert set(body) == {"preset", "state"}
    preset = body["preset"]
    assert re.fullmatch(r"preset_[0-9a-f]{20}", preset["id"])
    assert preset["name"] == "Creative"
    assert preset["description"] == "warmer"
    assert preset["system"] == "Be creative."
    assert preset["params"]["temperature"] == 1.2
    assert preset["params"]["top_p"] == 0.9
    assert preset["params"]["max_tokens"] == 8192
    assert preset["params"]["min_p"] == 0.05
    assert preset["params"]["repeat_penalty"] == 1.1
    assert preset["params"]["top_k"] == 40
    assert preset["params"]["thinking"] == "auto"
    assert "seed" not in preset["params"]
    assert body["state"]["presets"] == [preset]
    assert body["state"]["default_preset_id"] == preset["id"]
    assert body["state"]["defaults"]["params"]["max_tokens"] == 8192
    assert client.get("/api/chat-presets").json() == body["state"]

    updated = client.put(
        f"/api/chat-presets/{preset['id']}",
        json={
            "name": "Creative 2",
            "system": "",
            "params": {"max_tokens": 4096},
        },
    )
    assert updated.status_code == 200, updated.text
    updated_body = updated.json()
    assert set(updated_body) == {"preset", "state"}
    assert updated_body["preset"]["id"] == preset["id"]
    assert updated_body["preset"]["name"] == "Creative 2"
    assert updated_body["preset"]["description"] == "warmer"
    assert updated_body["preset"]["system"] == ""
    assert updated_body["preset"]["params"]["max_tokens"] == 4096
    assert "seed" not in updated_body["preset"]["params"]
    # Updating a preset does not clear the selection even if it is the default.
    assert updated_body["state"]["default_preset_id"] == preset["id"]

    deleted = client.delete(f"/api/chat-presets/{preset['id']}")
    assert deleted.status_code == 200
    deleted_state = deleted.json()
    assert deleted_state["presets"] == []
    assert deleted_state["default_preset_id"] is None


def test_create_preset_ignores_client_supplied_ids(api_client):
    client, _ = api_client
    response = client.post(
        "/api/chat-presets", json={"id": "preset_custom", "name": "Mine"}
    )
    assert response.status_code == 200
    preset = response.json()["preset"]
    assert preset["id"] != "preset_custom"
    assert re.fullmatch(r"preset_[0-9a-f]{20}", preset["id"])


def test_preset_routes_return_404_and_400(api_client):
    client, _ = api_client
    assert client.put("/api/chat-presets/preset_missing", json={"name": "x"}).status_code == 404
    assert client.delete("/api/chat-presets/preset_missing").status_code == 404
    assert (
        client.put("/api/chat-presets/default", json={"preset_id": "preset_missing"}).status_code
        == 404
    )

    bad_name = client.post("/api/chat-presets", json={"name": "   "})
    assert bad_name.status_code == 400
    assert "name" in bad_name.json()["detail"]
    missing_name = client.post("/api/chat-presets", json={})
    assert missing_name.status_code == 400
    unknown = client.post("/api/chat-presets", json={"name": "x", "params": {"bogus": 1}})
    assert unknown.status_code == 400
    assert "unknown parameter" in unknown.json()["detail"]
    out_of_range = client.post(
        "/api/chat-presets", json={"name": "x", "params": {"temperature": 9}}
    )
    assert out_of_range.status_code == 400
    assert "temperature" in out_of_range.json()["detail"]
    bad_thinking = client.post(
        "/api/chat-presets", json={"name": "x", "params": {"thinking": "sometimes"}}
    )
    assert bad_thinking.status_code == 400
    assert "thinking" in bad_thinking.json()["detail"]
    too_long = client.post(
        "/api/chat-presets", json={"name": "x", "system": "s" * 20_001}
    )
    assert too_long.status_code == 400
    assert "system" in too_long.json()["detail"]

    first = client.post("/api/chat-presets", json={"name": "Dup"}).json()["preset"]
    duplicate = client.post("/api/chat-presets", json={"name": " dup "})
    assert duplicate.status_code == 400
    assert "already exists" in duplicate.json()["detail"]
    assert (
        client.post(
            "/api/chat-presets", json={"name": "ok", "set_default": "yes"}
        ).status_code
        == 400
    )
    assert client.put("/api/chat-presets/default", json={}).status_code == 400
    assert client.put("/api/chat-presets/default", json={"preset_id": 123}).status_code == 400
    assert (
        client.put(
            f"/api/chat-presets/{first['id']}", json={"params": {"top_p": 2}}
        ).status_code
        == 400
    )
    assert (
        client.put(f"/api/chat-presets/{first['id']}", json={"name": "   "}).status_code
        == 400
    )
    # Failed writes leave state untouched.
    state = client.get("/api/chat-presets").json()
    assert [p["name"] for p in state["presets"]] == ["Dup"]
    assert state["default_preset_id"] is None


def test_update_defaults_route_merges_and_clears_default_preset(api_client):
    client, _ = api_client
    preset = client.post(
        "/api/chat-presets",
        json={
            "name": "P",
            "system": "p",
            "params": {"temperature": 0.2},
            "set_default": True,
        },
    ).json()["preset"]
    assert client.get("/api/chat-presets").json()["default_preset_id"] == preset["id"]

    response = client.put(
        "/api/chat-presets/defaults",
        json={
            "system": "You are helpful.",
            "params": {"max_tokens": 4096, "seed": 11},
        },
    )
    assert response.status_code == 200, response.text
    state = response.json()
    assert state["default_preset_id"] is None
    assert state["defaults"]["system"] == "You are helpful."
    params = state["defaults"]["params"]
    assert params["max_tokens"] == 4096
    assert params["seed"] == 11
    assert params["temperature"] == 0.8
    assert params["min_p"] == 0.05
    assert params["thinking"] == "auto"
    assert len(state["presets"]) == 1

    # A second update merges with the current defaults, not the factory set.
    merged = client.put(
        "/api/chat-presets/defaults", json={"params": {"temperature": 0.35}}
    )
    assert merged.status_code == 200
    merged_params = merged.json()["defaults"]["params"]
    assert merged_params["temperature"] == 0.35
    assert merged_params["max_tokens"] == 4096
    assert merged_params["seed"] == 11
    assert merged.json()["defaults"]["system"] == "You are helpful."

    cleared = client.put("/api/chat-presets/defaults", json={"system": ""})
    assert cleared.json()["defaults"]["system"] == ""

    bad = client.put(
        "/api/chat-presets/defaults", json={"params": {"top_p": 2}}
    )
    assert bad.status_code == 400
    assert "top_p" in bad.json()["detail"]
    assert (
        client.put(
            "/api/chat-presets/defaults", json={"params": {"unknown": 1}}
        ).status_code
        == 400
    )
    assert (
        client.put(
            "/api/chat-presets/defaults", json={"params": {"thinking": "?"}}
        ).status_code
        == 400
    )
    # Rejected writes did not change the saved state.
    current = client.get("/api/chat-presets").json()
    assert current["defaults"]["params"]["top_p"] == 0.95
    assert current["defaults"]["params"]["temperature"] == 0.35


def test_default_preset_route_sets_switches_and_clears(api_client):
    client, _ = api_client
    a = client.post("/api/chat-presets", json={"name": "A"}).json()["preset"]
    b = client.post("/api/chat-presets", json={"name": "B"}).json()["preset"]

    selected = client.put("/api/chat-presets/default", json={"preset_id": a["id"]})
    assert selected.status_code == 200
    assert selected.json()["default_preset_id"] == a["id"]
    switched = client.put("/api/chat-presets/default", json={"preset_id": b["id"]})
    assert switched.status_code == 200
    assert switched.json()["default_preset_id"] == b["id"]
    cleared = client.put("/api/chat-presets/default", json={"preset_id": None})
    assert cleared.status_code == 200
    assert cleared.json()["default_preset_id"] is None

    # Deleting whichever preset is selected clears the selection.
    client.put("/api/chat-presets/default", json={"preset_id": a["id"]})
    deleted = client.delete(f"/api/chat-presets/{a['id']}")
    assert deleted.status_code == 200
    assert deleted.json()["default_preset_id"] is None
    assert [p["id"] for p in deleted.json()["presets"]] == [b["id"]]

    # Deleting a non-default preset keeps the current selection.
    assert (
        client.put("/api/chat-presets/default", json={"preset_id": b["id"]}).json()[
            "default_preset_id"
        ]
        == b["id"]
    )
    c = client.post("/api/chat-presets", json={"name": "C"}).json()["preset"]
    kept = client.delete(f"/api/chat-presets/{c['id']}").json()
    assert kept["default_preset_id"] == b["id"]
    assert [p["id"] for p in kept["presets"]] == [b["id"]]


def test_empty_defaults_update_is_a_noop_and_keeps_the_default_preset(api_client):
    client, _ = api_client
    preset = client.post(
        "/api/chat-presets",
        json={
            "name": "P",
            "system": "p",
            "params": {"temperature": 0.2},
            "set_default": True,
        },
    ).json()["preset"]
    before = client.get("/api/chat-presets").json()
    assert before["default_preset_id"] == preset["id"]

    for body in ({}, {"params": None}):
        response = client.put("/api/chat-presets/defaults", json=body)
        assert response.status_code == 200, response.text
        assert response.json() == before
        assert response.json()["default_preset_id"] == preset["id"]

    # An explicit system update still clears the selection.
    cleared = client.put("/api/chat-presets/defaults", json={"system": "updated"})
    assert cleared.status_code == 200
    assert cleared.json()["default_preset_id"] is None
    assert cleared.json()["defaults"]["system"] == "updated"


def test_update_preset_params_null_is_a_noop_and_empty_resets(api_client):
    client, _ = api_client
    from core import chat_presets

    preset = client.post(
        "/api/chat-presets",
        json={
            "name": "P",
            "system": "s",
            "params": {"temperature": 0.2, "seed": 7},
        },
    ).json()["preset"]

    identical = client.put(f"/api/chat-presets/{preset['id']}", json={"params": None})
    assert identical.status_code == 200, identical.text
    assert identical.json()["preset"]["params"]["temperature"] == 0.2
    assert identical.json()["preset"]["params"]["seed"] == 7

    renamed = client.put(f"/api/chat-presets/{preset['id']}", json={"name": "P2"})
    assert renamed.status_code == 200
    assert renamed.json()["preset"]["params"]["temperature"] == 0.2
    assert renamed.json()["preset"]["params"]["seed"] == 7

    reset = client.put(f"/api/chat-presets/{preset['id']}", json={"params": {}})
    assert reset.status_code == 200
    assert reset.json()["preset"]["params"] == chat_presets.DEFAULT_CHAT_PARAMS
    assert "seed" not in reset.json()["preset"]["params"]


def test_create_with_set_default_is_one_atomic_write(api_client, monkeypatch):
    client, _ = api_client
    from core import chat_presets

    real_save = chat_presets._save_state
    calls = {"n": 0}

    def fail_on_second_save(state):
        calls["n"] += 1
        if calls["n"] == 2:
            raise ValueError("simulated second-step failure")
        real_save(state)

    monkeypatch.setattr(chat_presets, "_save_state", fail_on_second_save)
    created = client.post(
        "/api/chat-presets",
        json={"name": "Atomic", "system": "sys", "set_default": True},
    )
    assert created.status_code == 200, created.text
    assert calls["n"] == 1, "create+set_default must be one state write"
    body = created.json()
    assert body["state"]["default_preset_id"] == body["preset"]["id"]
    assert [p["name"] for p in body["state"]["presets"]] == ["Atomic"]

    # A failed combined write leaves neither half behind, and a retry is not
    # blocked by a preset name that was never actually persisted.
    calls["n"] = 0
    should_fail = {"armed": True}

    def fail_first_save(state):
        calls["n"] += 1
        if should_fail["armed"]:
            raise ValueError("disk write failed")
        real_save(state)

    monkeypatch.setattr(chat_presets, "_save_state", fail_first_save)
    failed = client.post(
        "/api/chat-presets", json={"name": "Second", "set_default": True}
    )
    assert failed.status_code == 400
    assert "disk write failed" in failed.json()["detail"]
    state = client.get("/api/chat-presets").json()
    assert [p["name"] for p in state["presets"]] == ["Atomic"]
    assert state["default_preset_id"] == body["preset"]["id"]

    should_fail["armed"] = False
    retry = client.post(
        "/api/chat-presets", json={"name": "Second", "set_default": True}
    )
    assert retry.status_code == 200, retry.text
    assert retry.json()["state"]["default_preset_id"] == retry.json()["preset"]["id"]
    assert [p["name"] for p in retry.json()["state"]["presets"]] == ["Atomic", "Second"]


def test_description_and_name_limits_are_enforced(api_client):
    client, _ = api_client
    description = "d" * 2000
    created = client.post(
        "/api/chat-presets", json={"name": "D", "description": description}
    )
    assert created.status_code == 200, created.text
    preset = created.json()["preset"]
    assert preset["description"] == description

    too_long = client.put(
        f"/api/chat-presets/{preset['id']}", json={"description": "d" * 2001}
    )
    assert too_long.status_code == 400
    assert "description must be at most 2000" in too_long.json()["detail"]
    assert client.get("/api/chat-presets").json()["presets"][0]["description"] == description


def test_long_system_preset_is_saved_set_as_default_and_inherited(api_client):
    client, _ = api_client
    long_system = "中" * 20_000
    assert len(long_system.encode("utf-8")) == 60_000

    created = client.post(
        "/api/chat-presets",
        json={
            "name": "Long CJK",
            "system": long_system,
            "params": {"temperature": 0.2, "max_tokens": 4096, "seed": 42},
        },
    )
    assert created.status_code == 200, created.text
    preset = created.json()["preset"]
    assert preset["system"] == long_system

    selected = client.put(
        "/api/chat-presets/default", json={"preset_id": preset["id"]}
    )
    assert selected.status_code == 200, selected.text
    assert selected.json()["default_preset_id"] == preset["id"]

    inherited = client.post("/api/chats", json={"title": "inherits long"})
    assert inherited.status_code == 200, inherited.text
    params = inherited.json()["params"]
    assert params["system"] == long_system
    assert params["temperature"] == 0.2
    assert params["max_tokens"] == 4096
    assert params["seed"] == 42

    # Apply the preset to an existing conversation the same way the manager
    # does: generation keys + system merged onto stored capability keys.
    conversation = client.post(
        "/api/chats",
        json={
            "title": "apply",
            "knowledge_base_ids": ["kb_one", "kb_two"],
            "params": {
                "enabled_tools": ["read_file"],
                "memory": True,
                "include_tool_packs": True,
                "web_search": False,
                "skill_id": "skill_a",
                "enabled_mcp_servers": ["mcp_demo"],
            },
        },
    ).json()
    merged = dict(conversation["params"])
    merged.update(
        {
            "temperature": 0.2,
            "top_p": 0.95,
            "top_k": 40,
            "min_p": 0.05,
            "repeat_penalty": 1.1,
            "max_tokens": 4096,
            "thinking": "auto",
            "seed": 42,
            "system": long_system,
        }
    )
    patched = client.patch(
        f"/api/chats/{conversation['id']}", json={"params": merged}
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["params"] == merged

    detail = client.get(f"/api/chats/{conversation['id']}").json()
    assert detail["params"] == merged
    assert detail["knowledge_base_ids"] == ["kb_one", "kb_two"]
    for key in (
        "enabled_tools",
        "memory",
        "include_tool_packs",
        "web_search",
        "skill_id",
        "enabled_mcp_servers",
    ):
        assert detail["params"][key] == conversation["params"][key]


def test_json_escaping_worst_case_system_still_fits_the_session_budget(api_client):
    client, _ = api_client
    # 20,000 NUL characters serialize to 6 bytes each (\u0000) = 120,000 bytes
    # inside the JSON payload, the worst case for any allowed system prompt.
    worst = "\x00" * 20_000
    created = client.post(
        "/api/chat-presets", json={"name": "Escaped", "system": worst}
    )
    assert created.status_code == 200, created.text
    preset = created.json()["preset"]
    assert (
        client.put("/api/chat-presets/default", json={"preset_id": preset["id"]}).status_code
        == 200
    )
    chat = client.post("/api/chats", json={"title": "escaped"})
    assert chat.status_code == 200, chat.text
    assert chat.json()["params"]["system"] == worst


def test_over_budget_writes_are_rejected_at_every_entry_and_never_persist(
    api_client, monkeypatch
):
    client, _ = api_client
    from core import chat_store

    long_system = "s" * 2000
    created = client.post(
        "/api/chat-presets", json={"name": "Long", "system": long_system}
    )
    assert created.status_code == 200, created.text
    preset = created.json()["preset"]
    assert (
        client.put(
            "/api/chat-presets/default", json={"preset_id": preset["id"]}
        ).status_code
        == 200
    )
    baseline_state = client.get("/api/chat-presets").json()
    baseline_chat = client.post("/api/chats", json={"title": "base"}).json()

    # Tighten the one shared budget: every entry must enforce it identically.
    monkeypatch.setattr(chat_store, "MAX_PARAMS_BYTES", 1024)

    too_big = client.post(
        "/api/chat-presets", json={"name": "Too big", "system": long_system}
    )
    assert too_big.status_code == 400
    assert "params is too large" in too_big.json()["detail"]

    updated = client.put(
        f"/api/chat-presets/{preset['id']}", json={"system": long_system}
    )
    assert updated.status_code == 400
    assert "params is too large" in updated.json()["detail"]

    selected = client.put(
        "/api/chat-presets/default", json={"preset_id": preset["id"]}
    )
    assert selected.status_code == 400
    assert "params is too large" in selected.json()["detail"]

    defaults = client.put(
        "/api/chat-presets/defaults", json={"system": long_system}
    )
    assert defaults.status_code == 400
    assert "params is too large" in defaults.json()["detail"]

    # Failed writes changed neither defaults nor the selected default preset.
    assert client.get("/api/chat-presets").json() == baseline_state

    patched = client.patch(
        f"/api/chats/{baseline_chat['id']}",
        json={"params": {"system": long_system}},
    )
    assert patched.status_code == 400
    assert "params is too large" in patched.json()["detail"]
    assert (
        client.get(f"/api/chats/{baseline_chat['id']}").json()["params"]
        == baseline_chat["params"]
    )

    before = len(client.get("/api/chats").json()["conversations"])
    explicit = client.post(
        "/api/chats", json={"title": "big", "params": {"system": long_system}}
    )
    assert explicit.status_code == 400
    assert "params is too large" in explicit.json()["detail"]
    assert len(client.get("/api/chats").json()["conversations"]) == before

    # Inheriting the now-over-budget default preset must fail cleanly too.
    inherited = client.post("/api/chats", json={"title": "inherits too big"})
    assert inherited.status_code == 400
    assert "params is too large" in inherited.json()["detail"]
    assert len(client.get("/api/chats").json()["conversations"]) == before


# ---------------------------------------------------------------------------
# New-conversation inheritance
# ---------------------------------------------------------------------------


def test_new_chat_inherits_defaults_when_params_are_omitted(api_client):
    client, _ = api_client
    from core import chat_presets

    created = client.post("/api/chats", json={"title": "inherits"})
    assert created.status_code == 200, created.text
    conversation = created.json()
    params = conversation["params"]
    assert params == chat_presets.DEFAULT_CHAT_PARAMS
    assert params["max_tokens"] == 8192
    assert params["min_p"] == 0.05
    assert "system" not in params

    detail = client.get(f"/api/chats/{conversation['id']}").json()
    assert detail["params"] == params

    # Explicit null is the same "omit" contract.
    inherited_null = client.post("/api/chats", json={"params": None})
    assert inherited_null.status_code == 200
    assert inherited_null.json()["params"] == chat_presets.DEFAULT_CHAT_PARAMS


def test_new_chat_keeps_explicit_params_verbatim(api_client):
    client, _ = api_client
    client.put(
        "/api/chat-presets/defaults",
        json={"system": "DEFAULT SYSTEM", "params": {"temperature": 0.1}},
    )
    explicit = client.post(
        "/api/chats", json={"params": {"temperature": 0.9}}
    )
    assert explicit.status_code == 200
    assert explicit.json()["params"] == {"temperature": 0.9}
    empty = client.post("/api/chats", json={"params": {}})
    assert empty.status_code == 200
    assert empty.json()["params"] == {}
    # Explicit params still go through the existing allow-list/validation.
    invalid = client.post("/api/chats", json={"params": {"temperature": "hot"}})
    assert invalid.status_code == 400
    assert "temperature" in invalid.json()["detail"]


def test_new_chat_inherits_updated_defaults_and_default_preset(api_client):
    client, _ = api_client
    client.put(
        "/api/chat-presets/defaults",
        json={
            "system": "Be brief.",
            "params": {"temperature": 0.25, "max_tokens": 4096},
        },
    )
    first = client.post("/api/chats", json={"title": "first"}).json()
    assert first["params"]["system"] == "Be brief."
    assert first["params"]["temperature"] == 0.25
    assert first["params"]["max_tokens"] == 4096
    assert first["params"]["min_p"] == 0.05
    assert first["params"]["top_k"] == 40
    assert first["params"]["repeat_penalty"] == 1.1
    assert first["params"]["top_p"] == 0.95
    assert first["params"]["thinking"] == "auto"

    preset = client.post(
        "/api/chat-presets",
        json={
            "name": "Coder",
            "system": "Write code.",
            "params": {"temperature": 0.05, "max_tokens": 16384, "seed": 9},
        },
    ).json()["preset"]
    assert (
        client.put(
            "/api/chat-presets/default", json={"preset_id": preset["id"]}
        ).status_code
        == 200
    )
    second = client.post("/api/chats", json={"title": "second"}).json()
    assert second["params"]["system"] == "Write code."
    assert second["params"]["temperature"] == 0.05
    assert second["params"]["max_tokens"] == 16384
    assert second["params"]["seed"] == 9
    assert second["params"]["min_p"] == 0.05
    assert second["params"]["thinking"] == "auto"

    # Existing conversations are never rewritten by a later default change.
    assert client.get(f"/api/chats/{first['id']}").json()["params"] == first["params"]

    # Deleting the default preset falls back to the saved defaults.
    client.delete(f"/api/chat-presets/{preset['id']}")
    third = client.post("/api/chats", json={"title": "third"}).json()
    assert third["params"]["system"] == "Be brief."
    assert third["params"]["temperature"] == 0.25
    assert third["params"]["max_tokens"] == 4096
    assert "seed" not in third["params"]


def test_default_with_empty_system_does_not_inject_an_empty_system_key(api_client):
    client, _ = api_client
    client.put(
        "/api/chat-presets/defaults",
        json={"system": "   ", "params": {"temperature": 0.5}},
    )
    conversation = client.post("/api/chats", json={"title": "blank system"}).json()
    assert "system" not in conversation["params"]
    assert conversation["params"]["temperature"] == 0.5


def test_patch_params_accepts_min_p_and_replaces_the_whole_object(api_client):
    client, _ = api_client
    created = client.post("/api/chats", json={"title": "patch"}).json()
    patched = client.patch(
        f"/api/chats/{created['id']}",
        json={"params": {"min_p": 0.15, "temperature": 0.4}},
    )
    assert patched.status_code == 200, patched.text
    params = patched.json()["params"]
    assert params == {"min_p": 0.15, "temperature": 0.4}
    assert "max_tokens" not in params

    bad = client.patch(
        f"/api/chats/{created['id']}", json={"params": {"min_p": "low"}}
    )
    assert bad.status_code == 400
    assert "min_p" in bad.json()["detail"]
    bad_bool = client.patch(
        f"/api/chats/{created['id']}", json={"params": {"min_p": True}}
    )
    assert bad_bool.status_code == 400
    # The rejected PATCH left the stored params intact.
    assert client.get(f"/api/chats/{created['id']}").json()["params"] == params


def test_min_p_survives_storage_normalization_and_reaches_the_model_request(
    api_client, monkeypatch
):
    client, main = api_client
    from core import chat_proxy
    from core.process_manager import InstanceStatus

    conversation = client.post(
        "/api/chats", json={"params": {"min_p": 0.07, "temperature": 0.3}}
    ).json()
    assert conversation["params"]["min_p"] == 0.07

    payload = chat_proxy.normalize_chat_payload(
        {
            "messages": [{"role": "user", "content": "hi"}],
            **conversation["params"],
        }
    )
    assert payload["min_p"] == 0.07
    assert payload["temperature"] == 0.3

    captured: dict = {}

    class FakeUpstream:
        status_code = 200
        closed = False

        async def aiter_raw(self):
            yield b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n'
            yield b"data: [DONE]\n\n"

        async def aread(self):
            return b""

        async def aclose(self):
            self.closed = True

    class FakeClient:
        async def aclose(self):
            pass

    class FakeInstance:
        id = "inst"
        host = "127.0.0.1"
        port = 18080
        params: dict = {}

        def __init__(self, status):
            self.status = status

    class FakePM:
        def list_instances(self):
            return []

        def get_instance(self, instance_id):
            if instance_id != "inst":
                return None
            return FakeInstance(InstanceStatus.RUNNING)

    async def fake_open(inst, payload):
        captured["payload"] = payload
        return FakeClient(), FakeUpstream()

    async def no_fit(inst, payload):
        return 0

    monkeypatch.setattr(main, "_open_chat_upstream", fake_open)
    monkeypatch.setattr(main, "_fit_chat_payload_to_context", no_fit)
    monkeypatch.setattr(main, "get_process_manager", lambda: FakePM())

    response = client.post(
        "/api/instances/inst/chat/completions",
        json={
            "messages": [{"role": "user", "content": "hello"}],
            "min_p": 0.07,
            "temperature": 0.3,
            "max_tokens": 8192,
        },
    )
    assert response.status_code == 200, response.text
    assert captured["payload"]["min_p"] == 0.07
    assert captured["payload"]["temperature"] == 0.3
    assert captured["payload"]["max_tokens"] == 8192

    bad = client.post(
        "/api/instances/inst/chat/completions",
        json={
            "messages": [{"role": "user", "content": "hello"}],
            "min_p": "hot",
        },
    )
    assert bad.status_code == 400
    assert "min_p" in bad.json()["detail"]
