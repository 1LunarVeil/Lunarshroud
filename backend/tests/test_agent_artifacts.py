"""Agent cache artifacts: quota, partial retention, persistence and safety.

The cache lives under ``<DATA_DIR>/agent-cache`` so it works in a packaged install
without touching the repository. These tests isolate ``config.DATA_DIR`` per test;
the real user data directory is never used.
"""
from __future__ import annotations

import hashlib
import importlib
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from core import agent_artifacts, agent_commands, chat_store  # noqa: E402

METADATA_KEYS = {
    "id",
    "run_id",
    "conversation_id",
    "call_id",
    "tool",
    "sha256",
    "bytes",
    "lines",
    "truncated",
    "created_at",
}


@pytest.fixture(autouse=True)
def isolated_cache(monkeypatch, tmp_path):
    import config

    data_dir = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "CHATS_DB", data_dir / "chats.db")
    monkeypatch.setattr(chat_store, "CHATS_DB", data_dir / "chats.db")
    monkeypatch.setattr(chat_store, "_initialized_paths", set())
    assert agent_artifacts.cache_root() == data_dir / "agent-cache"
    yield


def _writer(**overrides):
    options = {
        "run_id": "run_test",
        "conversation_id": "chat_test",
        "call_id": "call_test",
        "tool": "run_command",
    }
    options.update(overrides)
    return agent_artifacts.create_writer(**options)


def _write(**overrides):
    options = {
        "run_id": "run_test",
        "conversation_id": "chat_test",
        "call_id": "call_test",
        "tool": "read_file",
        "text": "hello\n",
    }
    options.update(overrides)
    return agent_artifacts.write_text_artifact(**options)


def test_cache_status_shape_and_root_under_data_dir():
    import config

    status = agent_artifacts.cache_status()
    assert agent_artifacts.QUOTA_BYTES == 3 * 1024 ** 3
    assert agent_artifacts.WARN_BYTES == 2684354560
    assert agent_artifacts.MAX_ARTIFACT_BYTES == 64 * 1024 * 1024
    assert agent_artifacts.cache_root() == config.DATA_DIR / "agent-cache"
    assert status["root"] == str(config.DATA_DIR / "agent-cache")
    assert status["used_bytes"] == 0
    assert status["quota_bytes"] == agent_artifacts.QUOTA_BYTES
    assert status["warn_bytes"] == agent_artifacts.WARN_BYTES
    assert status["warning"] is False
    assert status["artifact_count"] == 0
    assert status["remaining_bytes"] == agent_artifacts.QUOTA_BYTES


def test_command_output_artifact_keeps_full_2000_line_output(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    expected = "".join(f"row {i:04d} " + "x" * 50 + "\n" for i in range(2000)).encode()
    script = (
        "import sys\n"
        "sys.stdout.buffer.write(b''.join((f'row {i:04d} ' + 'x' * 50 + '\\n').encode() for i in range(2000)))\n"
    )
    writer = _writer()
    assert writer is not None
    result = agent_commands.run_command(
        project, [sys.executable, "-c", script], artifact=writer
    )
    meta = writer.finish()
    assert meta is not None
    assert METADATA_KEYS <= set(meta)
    assert meta["run_id"] == "run_test"
    assert meta["conversation_id"] == "chat_test"
    assert meta["call_id"] == "call_test"
    assert meta["tool"] == "run_command"
    assert meta["truncated"] is False

    # The model-visible result is still the bounded 64 kB prefix, with the marker.
    assert result["truncated"] is True
    assert agent_commands.MAX_COMMAND_OUTPUT_BYTES == 64_000
    assert len(result["stdout"].encode("utf-8")) < agent_commands.MAX_COMMAND_OUTPUT_BYTES + 200
    assert "[output truncated at 64000 bytes]" in result["stdout"]
    assert "row 0000" in result["stdout"]
    assert "row 1999" not in result["stdout"]

    stored = agent_artifacts.read_artifact(meta["id"])
    assert stored is not None
    assert stored["metadata"] == meta
    assert stored["content"] == expected
    assert meta["bytes"] == len(expected)
    assert meta["lines"] == 2000
    assert meta["created_at"]
    assert meta["id"] == stored["metadata"]["id"]
    assert (agent_artifacts.cache_root() / f"{meta['id']}.bin").read_bytes() == expected
    assert agent_artifacts.cache_status()["artifact_count"] == 1


def test_run_command_without_artifact_writes_nothing_to_cache(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    result = agent_commands.run_command(
        project, [sys.executable, "-c", "print('hello')"]
    )
    assert result["stdout"].strip() == "hello"
    assert agent_artifacts.list_artifacts() == []
    assert not agent_artifacts.cache_root().exists()


def test_broken_artifact_writer_does_not_break_run_command(tmp_path):
    class BrokenWriter:
        def __init__(self):
            self.calls = 0

        def write(self, channel, data):
            self.calls += 1
            raise OSError("disk disappeared")

    project = tmp_path / "project"
    project.mkdir()
    broken = BrokenWriter()
    result = agent_commands.run_command(
        project, [sys.executable, "-c", "print('still ok')"], artifact=broken
    )
    assert result["stdout"].strip() == "still ok"
    assert result["exit_code"] == 0
    assert broken.calls == 1


def test_command_artifact_preserves_stdout_and_stderr_with_channel_headers(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    script = (
        "import sys; "
        "sys.stdout.buffer.write(b'out-one\\nout-two\\n'); "
        "sys.stderr.buffer.write(b'err-one\\nerr-two\\n')"
    )
    writer = _writer()
    assert writer is not None
    agent_commands.run_command(project, [sys.executable, "-c", script], artifact=writer)
    meta = writer.finish()
    assert meta is not None
    assert meta["truncated"] is False
    stored = agent_artifacts.read_artifact(meta["id"])
    assert stored is not None
    content = stored["content"].decode("utf-8")
    assert "===== stdout =====\n" in content
    assert "===== stderr =====\n" in content
    assert content.index("===== stdout =====") < content.index("===== stderr =====")
    assert "out-one\nout-two\n" in content
    assert "err-one\nerr-two\n" in content
    assert content.startswith("===== stdout =====\n")
    assert meta["bytes"] == len(stored["content"])
    assert meta["lines"] == content.count("\n")
    assert meta["sha256"] == hashlib.sha256(stored["content"]).hexdigest()


def test_write_text_artifact_metadata_and_empty_text():
    assert _write(text="") is None
    assert agent_artifacts.list_artifacts() == []

    text = "one\ntwo\nthree"
    meta = _write(run_id="run_text", conversation_id="chat_text", call_id="call_text", text=text)
    assert meta is not None
    assert METADATA_KEYS <= set(meta)
    assert meta["id"].startswith("art_")
    assert len(meta["id"]) == 4 + 32
    assert meta["run_id"] == "run_text"
    assert meta["conversation_id"] == "chat_text"
    assert meta["call_id"] == "call_text"
    assert meta["tool"] == "read_file"
    assert meta["bytes"] == len(text.encode("utf-8"))
    assert meta["lines"] == 3
    assert meta["sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert meta["truncated"] is False
    assert meta["created_at"]
    assert "content" not in meta

    stored = agent_artifacts.read_artifact(meta["id"])
    assert stored is not None
    assert stored["content"] == text.encode("utf-8")
    listed = agent_artifacts.list_artifacts(conversation_id="chat_text")
    assert listed == [meta]
    assert "content" not in listed[0]


def test_artifact_survives_module_reload():
    meta = _write(conversation_id="chat_persist", text="alpha\nbeta\n")
    assert meta is not None
    importlib.reload(agent_artifacts)
    stored = agent_artifacts.read_artifact(meta["id"])
    assert stored is not None
    assert stored["content"] == b"alpha\nbeta\n"
    assert stored["metadata"] == meta
    assert [item["id"] for item in agent_artifacts.list_artifacts("chat_persist")] == [meta["id"]]


def test_tiny_quota_refuses_writer_before_any_write(monkeypatch):
    monkeypatch.setattr(agent_artifacts, "QUOTA_BYTES", 128)
    assert _writer() is None
    assert _write(text="x") is None
    assert agent_artifacts.cache_status()["artifact_count"] == 0


def test_quota_reached_refuses_new_artifacts_and_keeps_existing(monkeypatch):
    first = _write(text="keep me\n")
    assert first is not None
    used = agent_artifacts.cache_status()["used_bytes"]
    assert used > first["bytes"]

    monkeypatch.setattr(agent_artifacts, "QUOTA_BYTES", used)
    assert _writer() is None
    assert _write(text="refused\n") is None
    status = agent_artifacts.cache_status()
    assert status["artifact_count"] == 1
    assert status["used_bytes"] == used
    assert status["remaining_bytes"] == 0
    stored = agent_artifacts.read_artifact(first["id"])
    assert stored is not None
    assert stored["content"] == b"keep me\n"

    monkeypatch.setattr(agent_artifacts, "QUOTA_BYTES", used - 1)
    assert _writer() is None
    assert _write(text="still refused\n") is None
    assert agent_artifacts.read_artifact(first["id"]) is not None


def test_warning_threshold_triggers_at_boundary_without_deleting(monkeypatch):
    meta = _write(text="warn me\n")
    assert meta is not None
    used = agent_artifacts.cache_status()["used_bytes"]

    monkeypatch.setattr(agent_artifacts, "WARN_BYTES", used + 1)
    assert agent_artifacts.cache_status()["warning"] is False
    monkeypatch.setattr(agent_artifacts, "WARN_BYTES", used)
    status = agent_artifacts.cache_status()
    assert status["warning"] is True
    assert status["artifact_count"] == 1
    assert agent_artifacts.read_artifact(meta["id"])["content"] == b"warn me\n"
    monkeypatch.setattr(agent_artifacts, "WARN_BYTES", used - 1)
    assert agent_artifacts.cache_status()["warning"] is True
    assert [item["id"] for item in agent_artifacts.list_artifacts()] == [meta["id"]]


def test_partial_retention_when_quota_remaining_is_small(monkeypatch):
    seed = _write(text="seed\n")
    assert seed is not None
    used = agent_artifacts.cache_status()["used_bytes"]
    monkeypatch.setattr(agent_artifacts, "QUOTA_BYTES", used + 2048)
    text = "0123456789" * 500 + "\n"
    payload = text.encode("utf-8")
    assert len(payload) == 5001

    meta = _write(text=text)
    assert meta is not None
    assert meta["truncated"] is True
    assert 0 < meta["bytes"] < len(payload)
    stored = agent_artifacts.read_artifact(meta["id"])
    assert stored is not None
    assert stored["content"] == payload[: meta["bytes"]]
    assert meta["sha256"] == hashlib.sha256(stored["content"]).hexdigest()
    status = agent_artifacts.cache_status()
    assert status["used_bytes"] <= status["quota_bytes"]
    assert status["artifact_count"] == 2
    assert agent_artifacts.read_artifact(seed["id"])["content"] == b"seed\n"


def test_partial_retention_through_streaming_writer(monkeypatch):
    seed = _write(text="seed\n")
    assert seed is not None
    used = agent_artifacts.cache_status()["used_bytes"]
    monkeypatch.setattr(agent_artifacts, "QUOTA_BYTES", used + 2048)
    writer = _writer()
    assert writer is not None
    payload = b"abcdefghij" * 500
    writer.write("stdout", payload)
    meta = writer.finish()
    assert meta is not None
    assert meta["truncated"] is True
    stored = agent_artifacts.read_artifact(meta["id"])
    assert stored is not None
    assert 0 < len(stored["content"]) < len(payload)
    assert payload.startswith(stored["content"])
    assert agent_artifacts.cache_status()["used_bytes"] <= agent_artifacts.QUOTA_BYTES


def test_per_file_cap_keeps_prefix_and_marks_truncated(monkeypatch):
    monkeypatch.setattr(agent_artifacts, "MAX_ARTIFACT_BYTES", 1024)
    text = ("x" * 100 + "\n") * 20
    meta = _write(text=text)
    assert meta is not None
    assert meta["truncated"] is True
    assert meta["bytes"] == 1024
    stored = agent_artifacts.read_artifact(meta["id"])
    assert stored is not None
    assert stored["content"] == text.encode("utf-8")[:1024]
    assert meta["sha256"] == hashlib.sha256(stored["content"]).hexdigest()
    status = agent_artifacts.cache_status()
    assert status["used_bytes"] <= status["quota_bytes"]


def test_finish_truncated_flag_is_explicit_and_idempotent():
    writer = _writer()
    assert writer is not None
    writer.write("stdout", b"line1\nline2\n")
    first = writer.finish(truncated=True)
    assert first is not None
    assert first["truncated"] is True
    second = writer.finish()
    assert second == first
    writer.write("stdout", b"after finish must be ignored\n")
    stored = agent_artifacts.read_artifact(first["id"])
    assert stored is not None
    assert stored["content"] == b"line1\nline2\n"
    assert agent_artifacts.cache_status()["artifact_count"] == 1


def test_writer_finish_without_data_returns_none_and_cleans_temp():
    writer = _writer()
    assert writer is not None
    assert writer.finish() is None
    assert writer.finish() is None
    assert agent_artifacts.list_artifacts() == []
    assert agent_artifacts.cache_status()["used_bytes"] == 0


def test_writer_write_never_raises_on_bad_input():
    writer = _writer()
    assert writer is not None
    # A bad channel or bad payload must not reach the caller; finish still works.
    writer.write("../escape", b"ignored")
    writer.write("stdout", "not-bytes")  # type: ignore[arg-type]
    writer.write("stdout", b"kept\n")
    meta = writer.finish()
    assert meta is not None
    assert agent_artifacts.read_artifact(meta["id"])["content"] == b"kept\n"


@pytest.mark.parametrize(
    "bad_id",
    [
        "",
        "../art_" + "0" * 32,
        "art_" + "0" * 31,
        "art_" + "g" * 32,
        "ART_" + "0" * 32,
        "art_" + "0" * 32 + "/../x",
        "art_" + "0" * 32 + "\x00",
        "art_" + "0" * 33,
        None,
        123,
    ],
)
def test_unknown_or_unsafe_ids_are_rejected(bad_id):
    assert agent_artifacts.read_artifact(bad_id) is None
    assert agent_artifacts.delete_artifact(bad_id) is False


def test_unknown_valid_id_is_rejected():
    unknown = "art_" + "0" * 32
    assert agent_artifacts.read_artifact(unknown) is None
    assert agent_artifacts.delete_artifact(unknown) is False


def test_manual_delete_and_clear_respect_scope_and_leave_foreign_files():
    first = _write(conversation_id="conv-a", text="a1\n")
    keep = _write(conversation_id="conv-a", text="a2\n")
    other = _write(conversation_id="conv-b", text="b1\n")
    assert first and keep and other

    assert agent_artifacts.delete_artifact(first["id"]) is True
    assert agent_artifacts.delete_artifact(first["id"]) is False
    assert agent_artifacts.read_artifact(first["id"]) is None
    assert [item["id"] for item in agent_artifacts.list_artifacts("conv-a")] == [keep["id"]]

    foreign = agent_artifacts.cache_root() / "notes.txt"
    foreign.write_bytes(b"user file")
    scoped = agent_artifacts.clear_artifacts(conversation_id="conv-a")
    assert scoped["deleted"] == 1
    assert scoped["freed_bytes"] > 0
    assert agent_artifacts.list_artifacts("conv-a") == []
    assert agent_artifacts.read_artifact(other["id"])["content"] == b"b1\n"
    assert foreign.read_bytes() == b"user file"

    cleared = agent_artifacts.clear_artifacts()
    assert cleared["deleted"] == 1
    assert cleared["freed_bytes"] > 0
    assert agent_artifacts.list_artifacts() == []
    status = agent_artifacts.cache_status()
    assert status["artifact_count"] == 0
    assert status["used_bytes"] == len(b"user file")
    assert foreign.exists()


def test_quota_and_warning_never_delete_history_or_existing_artifacts(monkeypatch):
    conversation = chat_store.create_conversation(title="keep history")
    cid = conversation["id"]
    chat_store.append_message(cid, "user", "please keep this message")
    chat_store.append_message(cid, "assistant", "kept answer")
    first = _write(conversation_id=cid, text="existing artifact\n")
    assert first is not None
    used = agent_artifacts.cache_status()["used_bytes"]

    monkeypatch.setattr(agent_artifacts, "WARN_BYTES", used - 1)
    monkeypatch.setattr(agent_artifacts, "QUOTA_BYTES", used)
    status = agent_artifacts.cache_status()
    assert status["warning"] is True
    assert status["used_bytes"] >= status["quota_bytes"]
    assert _writer(conversation_id=cid) is None
    assert _write(conversation_id=cid, text="refused\n") is None

    messages = chat_store.get_conversation(cid)["messages"]
    contents = [message["content"] for message in messages]
    assert "please keep this message" in contents
    assert "kept answer" in contents
    stored = agent_artifacts.read_artifact(first["id"])
    assert stored is not None
    assert stored["content"] == b"existing artifact\n"
    assert [item["id"] for item in agent_artifacts.list_artifacts(cid)] == [first["id"]]


def test_deleting_conversation_does_not_auto_delete_artifact():
    conversation = chat_store.create_conversation(title="to delete")
    cid = conversation["id"]
    meta = _write(conversation_id=cid, text="survives\n")
    assert meta is not None
    assert chat_store.delete_conversation(cid) is True
    stored = agent_artifacts.read_artifact(meta["id"])
    assert stored is not None
    assert stored["content"] == b"survives\n"
    assert [item["id"] for item in agent_artifacts.list_artifacts(cid)] == [meta["id"]]


def test_unusable_cache_root_returns_none_instead_of_raising():
    root = agent_artifacts.cache_root()
    root.parent.mkdir(parents=True, exist_ok=True)
    root.write_text("not a directory", encoding="utf-8")
    assert _writer() is None
    assert _write(text="x") is None
    assert agent_artifacts.read_artifact("art_" + "0" * 32) is None
    assert agent_artifacts.delete_artifact("art_" + "0" * 32) is False
    assert agent_artifacts.list_artifacts() == []
    status = agent_artifacts.cache_status()
    assert status["artifact_count"] == 0
    assert status["used_bytes"] == 0
