"""Whole-library chat export/import.

The import must be idempotent and conflict-safe: running the same bundle twice
adds nothing, and an equivalent conversation that already exists is skipped
rather than overwritten. These are the properties the Data tab's "import all"
relies on; "created" is only meaningful if "skipped" is also honest.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from core import chat_store  # noqa: E402


@pytest.fixture
def chats(monkeypatch, tmp_path):
    db = tmp_path / "chats.db"
    monkeypatch.setattr(chat_store, "CHATS_DB", db)
    monkeypatch.setattr(chat_store, "_initialized_paths", set())
    chat_store.init_db()
    return chat_store


def _seed(chats, tmp_path, monkeypatch, title: str, text: str) -> dict:
    conversation = chats.create_conversation(title=title)
    chats.append_message(conversation["id"], "user", text)
    chats.append_message(conversation["id"], "assistant", f"re: {text}")
    return chats.get_conversation(conversation["id"])


def test_export_all_is_versioned_and_import_all_creates_then_skips(chats, tmp_path, monkeypatch):
    _seed(chats, tmp_path, monkeypatch, "First", "alpha")
    _seed(chats, tmp_path, monkeypatch, "Second", "beta")

    bundle = chats.export_all_conversations()
    assert bundle["format"] == chat_store.BUNDLE_FORMAT
    assert bundle["version"] == chat_store.BUNDLE_VERSION
    assert bundle["conversation_count"] == 2
    assert len(bundle["conversations"]) == 2

    # A fresh store: the bundle creates both conversations.
    monkeypatch.setattr(chat_store, "CHATS_DB", tmp_path / "fresh.db")
    monkeypatch.setattr(chat_store, "_initialized_paths", set())
    chats.init_db()

    first = chats.import_all_conversations(bundle)
    assert first == {
        "created": 2,
        "skipped": 0,
        "invalid": 0,
        "total": 2,
        "version": chat_store.BUNDLE_VERSION,
    }
    assert len(chats.list_conversations()) == 2

    # The same bundle again: nothing is created, nothing is duplicated.
    second = chats.import_all_conversations(bundle)
    assert second["created"] == 0
    assert second["skipped"] == 2
    assert len(chats.list_conversations()) == 2

    # Content survives the round trip (not just the row count).
    titles = sorted(item["title"] for item in chats.list_conversations())
    assert titles == ["First", "Second"]


def test_import_all_skips_a_conversation_that_already_exists(chats, tmp_path, monkeypatch):
    existing = _seed(chats, tmp_path, monkeypatch, "Keep me", "same content")
    bundle = {
        "format": chat_store.BUNDLE_FORMAT,
        "version": chat_store.BUNDLE_VERSION,
        "conversations": [existing],
    }

    result = chats.import_all_conversations(bundle)

    assert result["created"] == 0
    assert result["skipped"] == 1
    assert len(chats.list_conversations()) == 1


def test_import_all_reports_invalid_entries_without_failing_the_bundle(chats):
    bundle = {
        "format": chat_store.BUNDLE_FORMAT,
        "version": chat_store.BUNDLE_VERSION,
        "conversations": [
            {"title": "ok", "messages": [{"role": "user", "content": "hi"}]},
            "not-an-object",
        ],
    }
    result = chats.import_all_conversations(bundle)
    assert result["created"] == 1
    assert result["invalid"] == 1


@pytest.mark.parametrize(
    "payload",
    [
        {"format": "something-else", "version": 1, "conversations": []},
        {"format": chat_store.BUNDLE_FORMAT, "version": 0, "conversations": []},
        {"format": chat_store.BUNDLE_FORMAT, "version": 1},
        [],
    ],
)
def test_import_all_rejects_a_malformed_bundle(chats, payload):
    with pytest.raises(ValueError):
        chats.import_all_conversations(payload)
