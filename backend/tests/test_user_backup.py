from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from core import user_backup


def _make_data(root: Path, value: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "config.json").write_text(json.dumps({"theme": value}), encoding="utf-8")
    (root / "model-defaults").mkdir(exist_ok=True)
    (root / "model-defaults" / f"{value}.json").write_text("{}", encoding="utf-8")
    for name in ("history.db", "chats.db"):
        with closing(sqlite3.connect(root / name)) as conn:
            with conn:
                conn.execute("CREATE TABLE marker (value TEXT)")
                conn.execute("INSERT INTO marker VALUES (?)", (value,))


def _read_marker(path: Path) -> str:
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("SELECT value FROM marker").fetchone()[0]


def _make_sqlite(path: Path, value: str) -> None:
    with closing(sqlite3.connect(path)) as conn:
        with conn:
            conn.execute("CREATE TABLE marker (value TEXT)")
            conn.execute("INSERT INTO marker VALUES (?)", (value,))


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def test_backup_inspect_list_and_tamper_detection(tmp_path):
    data = tmp_path / "data"
    _make_data(data, "alpha")
    created = user_backup.create_backup(data_dir=data, name="alpha-backup")
    assert created["files"] >= 4
    assert (data / "backups" / "alpha-backup" / "SHA256SUMS.txt").is_file()

    summary = user_backup.inspect_backup("alpha-backup", data)
    assert summary["files"] == created["files"]
    assert summary["bytes"] == created["bytes"]
    assert user_backup.list_backups(data)[0]["name"] == "alpha-backup"

    # A modified file must fail closed, and the list marks it invalid.
    (data / "backups" / "alpha-backup" / "config.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="checksum"):
        user_backup.inspect_backup("alpha-backup", data)
    listed = user_backup.list_backups(data)[0]
    assert listed["valid"] is False

    assert user_backup.delete_backup("alpha-backup", data) is True
    assert user_backup.delete_backup("alpha-backup", data) is False


def test_backup_name_and_manifest_path_traversal_are_rejected(tmp_path):
    data = tmp_path / "data"
    _make_data(data, "alpha")
    with pytest.raises(ValueError, match="invalid backup name"):
        user_backup.create_backup(data_dir=data, name="../escape")
    with pytest.raises(ValueError, match="invalid backup name"):
        user_backup.inspect_backup("..", data)

    root = data / "backups" / "manual"
    root.mkdir(parents=True)
    (root / "SHA256SUMS.txt").write_text(
        "0" * 64 + " *../outside.txt\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="escapes"):
        user_backup.inspect_backup("manual", data)

    # Traversal hidden behind one of the directory prefixes that restore now
    # accepts (tools/) must be rejected just the same.
    (root / "SHA256SUMS.txt").write_text(
        "0" * 64 + " *tools/../config.json\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="escapes"):
        user_backup.inspect_backup("manual", data)


def test_staged_restore_replaces_data_and_keeps_pre_restore(tmp_path):
    data = tmp_path / "data"
    _make_data(data, "alpha")
    user_backup.create_backup(data_dir=data, name="alpha-backup")

    (data / "config.json").write_text(json.dumps({"theme": "beta"}), encoding="utf-8")
    (data / "model-defaults" / "extra.json").write_text("{}", encoding="utf-8")
    for name in ("history.db", "chats.db"):
        with closing(sqlite3.connect(data / name)) as conn:
            with conn:
                conn.execute("UPDATE marker SET value = 'beta'")

    marker = user_backup.stage_restore("alpha-backup", data)
    assert marker["name"] == "alpha-backup"
    assert user_backup.pending_restore(data)["name"] == "alpha-backup"
    assert user_backup.cancel_pending_restore(data) is True
    assert user_backup.pending_restore(data) is None

    user_backup.stage_restore("alpha-backup", data)
    result = user_backup.apply_pending_restore(data)
    assert result["status"] == "restored"
    assert json.loads((data / "config.json").read_text(encoding="utf-8"))["theme"] == "alpha"
    assert _read_marker(data / "history.db") == "alpha"
    assert _read_marker(data / "chats.db") == "alpha"
    assert (data / "model-defaults" / "alpha.json").is_file()
    assert not (data / "model-defaults" / "extra.json").exists()
    assert not (data / "restore-pending.json").exists()
    assert any(
        item["name"].startswith("pre-restore-")
        for item in user_backup.list_backups(data)
    )
    result_file = json.loads((data / "restore-result.json").read_text(encoding="utf-8"))
    assert result_file["status"] == "restored"


def test_cannot_delete_pending_backup(tmp_path):
    data = tmp_path / "data"
    _make_data(data, "alpha")
    user_backup.create_backup(data_dir=data, name="alpha-backup")
    user_backup.stage_restore("alpha-backup", data)
    with pytest.raises(ValueError, match="pending restore"):
        user_backup.delete_backup("alpha-backup", data)


def test_a_failed_restore_puts_back_the_files_it_already_replaced(tmp_path, monkeypatch):
    """Audit M18: the pre-restore backup existed but was never used.

    The old path created `pre-restore-<ts>` and then, on failure, only wrote a
    `.failed.json` marker. Files replaced before the failure stayed at the **backup's**
    version while the rest stayed at the old one, and the application started
    normally on that mixture — the worst outcome for the most irreversible operation
    in the product.

    The injected failure is a checksum mismatch on the **last** file, so the earlier
    ones have already been overwritten. That ordering is the point: failing on the
    first file would leave nothing to roll back and the test would pass on the broken
    code.
    """
    data = tmp_path / "data"
    _make_data(data, "alpha")
    user_backup.create_backup(data_dir=data, name="alpha-backup")

    # Move the live data to "beta", so a partial restore is observable.
    (data / "config.json").write_text(json.dumps({"theme": "beta"}), encoding="utf-8")
    for name in ("history.db", "chats.db"):
        with closing(sqlite3.connect(data / name)) as conn:
            with conn:
                conn.execute("UPDATE marker SET value = 'beta'")

    real_restore_file = user_backup._restore_file
    written = {"n": 0}

    def flaky_restore(source: Path, target: Path) -> None:
        real_restore_file(source, target)
        written["n"] += 1
        # Corrupt the **third** file after it lands, so at least two files were
        # already replaced when the hash check below fails.
        if written["n"] == 3:
            target.write_text("corrupted", encoding="utf-8")

    monkeypatch.setattr(user_backup, "_restore_file", flaky_restore)
    user_backup.stage_restore("alpha-backup", data)
    result = user_backup.apply_pending_restore(data)
    monkeypatch.setattr(user_backup, "_restore_file", real_restore_file)

    assert result["status"] == "failed", result
    assert written["n"] >= 3, "the failure did not happen mid-restore"
    assert result["rolled_back"] is True, result
    # The live data must be **beta** again — the state the user was in before they
    # pressed restore — not a mix of alpha files and beta files.
    assert json.loads((data / "config.json").read_text(encoding="utf-8"))["theme"] == "beta"
    assert _read_marker(data / "history.db") == "beta"
    assert _read_marker(data / "chats.db") == "beta"
    # And the diagnosis is still on disk.
    assert (data / "restore-pending.failed.json").exists()


def test_backup_covers_current_user_state_and_excludes_machine_local_data(tmp_path):
    data = tmp_path / "data"
    _make_data(data, "alpha")
    _make_sqlite(data / "knowledge.db", "alpha")
    _write_json(
        data / "chat-presets.json",
        {
            "schema_version": 1,
            "presets": [{"id": "preset_1", "name": "Mine"}],
            "defaults": {"system": "hello", "params": {"temperature": 0.8}},
            "default_preset_id": "preset_1",
        },
    )
    _write_json(
        data / "mcp_servers.json",
        {"version": 1, "servers": [{"id": "mcp_1", "name": "local", "type": "stdio"}]},
    )
    _write_json(data / "tools-state.json", {"version": 1, "enabled": {"mypack": True}})
    _write_json(
        data / "runtime-preferences.json",
        {"defaults": {"gguf": "rt_1"}},
    )
    _write_json(
        data / "tools" / "mypack" / "tool.json",
        {"name": "mypack", "command": "python"},
    )
    (data / "tools" / "mypack" / "data.txt").write_text("custom", encoding="utf-8")

    excluded = {
        "runtimes/rt_1.json": "{}",
        "packages/pk_1.json": "{}",
        "agent-cache/blob.bin": "cache",
        "manifest-backups/old.yaml": "x",
        "logs/backend.log": "log",
        "presets/legacy.json": "{}",
        "engines.json": "{}",
    }
    for relative, content in excluded.items():
        path = data / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    created = user_backup.create_backup(data_dir=data, name="full")
    assert created["files"] >= 10
    entries = {
        entry["path"].replace("\\", "/")
        for entry in user_backup.inspect_backup("full", data)["entries"]
    }
    expected = {
        "config.json",
        "history.db",
        "chats.db",
        "knowledge.db",
        "model-defaults/alpha.json",
        "chat-presets.json",
        "mcp_servers.json",
        "tools-state.json",
        "runtime-preferences.json",
        "tools/mypack/tool.json",
        "tools/mypack/data.txt",
    }
    assert expected <= entries
    for prefix in (
        "runtimes/",
        "packages/",
        "agent-cache/",
        "manifest-backups/",
        "logs/",
        "presets/",
    ):
        assert not any(entry.startswith(prefix) for entry in entries), prefix
    assert "engines.json" not in entries


def test_restore_round_trip_restores_current_user_state_and_clears_extra_files(tmp_path):
    data = tmp_path / "data"
    _make_data(data, "alpha")
    _make_sqlite(data / "knowledge.db", "alpha")
    presets = {"schema_version": 1, "presets": [{"id": "preset_1", "name": "Mine"}]}
    mcp = {"version": 1, "servers": [{"id": "mcp_1", "name": "local", "type": "stdio"}]}
    tools_state = {"version": 1, "enabled": {"mypack": True}}
    runtime_prefs = {"defaults": {"gguf": "rt_1"}}
    _write_json(data / "chat-presets.json", presets)
    _write_json(data / "mcp_servers.json", mcp)
    _write_json(data / "tools-state.json", tools_state)
    _write_json(data / "runtime-preferences.json", runtime_prefs)
    _write_json(
        data / "tools" / "mypack" / "tool.json",
        {"name": "mypack", "command": "python"},
    )
    (data / "tools" / "mypack" / "data.txt").write_text("custom", encoding="utf-8")
    _write_json(data / "runtimes" / "rt.json", {"keep": "me"})
    (data / "logs").mkdir()
    (data / "logs" / "backend.log").write_text("log", encoding="utf-8")

    user_backup.create_backup(data_dir=data, name="full")

    # Move every backed-up domain away from the snapshot, and add extras that a
    # restore must remove instead of merging with the archived state.
    _write_json(data / "config.json", {"theme": "changed"})
    _write_json(data / "chat-presets.json", {"presets": []})
    _write_json(data / "mcp_servers.json", {"servers": []})
    _write_json(data / "tools-state.json", {"enabled": {}})
    _write_json(data / "runtime-preferences.json", {"defaults": {}})
    shutil.rmtree(data / "tools")
    _write_json(data / "tools" / "other" / "tool.json", {"name": "other"})
    (data / "tools" / "extra.txt").write_text("extra", encoding="utf-8")
    (data / "model-defaults" / "extra.json").write_text("{}", encoding="utf-8")
    with closing(sqlite3.connect(data / "knowledge.db")) as conn:
        with conn:
            conn.execute("UPDATE marker SET value = 'changed'")
    _write_json(data / "runtimes" / "rt.json", {"keep": "changed"})
    (data / "logs" / "backend.log").write_text("changed", encoding="utf-8")

    user_backup.stage_restore("full", data)
    result = user_backup.apply_pending_restore(data)
    assert result["status"] == "restored"
    assert json.loads((data / "config.json").read_text(encoding="utf-8"))["theme"] == "alpha"
    assert json.loads((data / "chat-presets.json").read_text(encoding="utf-8")) == presets
    assert json.loads((data / "mcp_servers.json").read_text(encoding="utf-8")) == mcp
    assert json.loads((data / "tools-state.json").read_text(encoding="utf-8")) == tools_state
    assert (
        json.loads((data / "runtime-preferences.json").read_text(encoding="utf-8"))
        == runtime_prefs
    )
    assert (data / "tools" / "mypack" / "tool.json").is_file()
    assert (data / "tools" / "mypack" / "data.txt").read_text(encoding="utf-8") == "custom"
    assert not (data / "tools" / "other").exists()
    assert not (data / "tools" / "extra.txt").exists()
    assert (data / "model-defaults" / "alpha.json").is_file()
    assert not (data / "model-defaults" / "extra.json").exists()
    assert _read_marker(data / "knowledge.db") == "alpha"
    # Machine-local / excluded directories are not part of the backup and must
    # survive outside the restored domains untouched.
    assert json.loads((data / "runtimes" / "rt.json").read_text(encoding="utf-8")) == {
        "keep": "changed"
    }
    assert (data / "logs" / "backend.log").read_text(encoding="utf-8") == "changed"


def test_legacy_backup_without_new_state_restores_without_touching_new_state(tmp_path):
    data = tmp_path / "data"
    _make_data(data, "legacy")
    user_backup.create_backup(data_dir=data, name="legacy")

    # The live directory has since gained 2.3.1 state that the legacy backup
    # does not mention; a legacy restore must not wipe those domains.
    _write_json(data / "config.json", {"theme": "changed"})
    _write_json(data / "model-defaults" / "legacy.json", {"changed": True})
    presets = {"schema_version": 1, "presets": [{"id": "preset_keep", "name": "Keep"}]}
    _write_json(data / "chat-presets.json", presets)
    _write_json(data / "mcp_servers.json", {"servers": [{"id": "mcp_keep"}]})
    _write_json(data / "tools-state.json", {"enabled": {"keep": True}})
    _write_json(data / "runtime-preferences.json", {"keep": True})
    _write_json(data / "tools" / "keep" / "tool.json", {"name": "keep"})

    user_backup.stage_restore("legacy", data)
    result = user_backup.apply_pending_restore(data)
    assert result["status"] == "restored"
    assert json.loads((data / "config.json").read_text(encoding="utf-8"))["theme"] == "legacy"
    assert json.loads(
        (data / "model-defaults" / "legacy.json").read_text(encoding="utf-8")
    ) == {}
    assert json.loads((data / "chat-presets.json").read_text(encoding="utf-8")) == presets
    assert json.loads((data / "mcp_servers.json").read_text(encoding="utf-8")) == {
        "servers": [{"id": "mcp_keep"}]
    }
    assert json.loads((data / "tools-state.json").read_text(encoding="utf-8")) == {
        "enabled": {"keep": True}
    }
    assert json.loads(
        (data / "runtime-preferences.json").read_text(encoding="utf-8")
    ) == {"keep": True}
    assert (data / "tools" / "keep" / "tool.json").is_file()


def _prepare_restore_failure_fixture(root: Path) -> Path:
    data = root / "data"
    _make_data(data, "alpha")
    # Backup state: a_old1 modified, b_new added, two tool packs.
    (data / "model-defaults" / "alpha.json").unlink()
    _write_json(data / "model-defaults" / "a_old1.json", {"new": 1})
    _write_json(data / "model-defaults" / "b_new.json", {"new": "only_in_backup"})
    _write_json(data / "tools" / "oldpack" / "tool.json", {"version": "backup"})
    _write_json(data / "tools" / "newpack" / "tool.json", {"version": "new"})
    user_backup.create_backup(data_dir=data, name="alpha-backup")

    # Live state the user was in before pressing restore: old files that the
    # backup does not contain (c_old2, preonly) alongside modified values.
    _write_json(data / "config.json", {"theme": "beta"})
    for name in ("history.db", "chats.db"):
        with closing(sqlite3.connect(data / name)) as conn:
            with conn:
                conn.execute("UPDATE marker SET value = 'beta'")
    shutil.rmtree(data / "model-defaults")
    _write_json(data / "model-defaults" / "a_old1.json", {"old": 1})
    _write_json(data / "model-defaults" / "c_old2.json", {"old": 2})
    shutil.rmtree(data / "tools")
    _write_json(data / "tools" / "oldpack" / "tool.json", {"version": "old"})
    _write_json(data / "tools" / "preonly" / "tool.json", {"version": "pre"})
    return data


def test_a_failed_restore_restores_old_files_and_removes_new_files(tmp_path, monkeypatch):
    data = _prepare_restore_failure_fixture(tmp_path)
    real_restore_file = user_backup._restore_file
    state = {"injected": False}

    def flaky_restore(source: Path, target: Path) -> None:
        real_restore_file(source, target)
        # Fail right after the backup-only file has landed, after the model
        # directories have already been replaced with the backup's contents.
        if (
            not state["injected"]
            and target.name == "b_new.json"
            and target.parent.name == "model-defaults"
        ):
            state["injected"] = True
            raise OSError("simulated disk error")

    monkeypatch.setattr(user_backup, "_restore_file", flaky_restore)
    user_backup.stage_restore("alpha-backup", data)
    result = user_backup.apply_pending_restore(data)

    assert state["injected"] is True, "the failure did not happen mid-restore"
    assert result["status"] == "failed", result
    assert "simulated disk error" in result["error"]
    assert result["rolled_back"] is True, result
    assert "rollback_error" not in result

    assert json.loads((data / "config.json").read_text(encoding="utf-8"))["theme"] == "beta"
    assert _read_marker(data / "history.db") == "beta"
    assert _read_marker(data / "chats.db") == "beta"
    assert sorted(p.name for p in (data / "model-defaults").iterdir()) == [
        "a_old1.json",
        "c_old2.json",
    ]
    assert json.loads(
        (data / "model-defaults" / "a_old1.json").read_text(encoding="utf-8")
    ) == {"old": 1}
    assert json.loads(
        (data / "model-defaults" / "c_old2.json").read_text(encoding="utf-8")
    ) == {"old": 2}
    # The whole tools directory is restored too: the backup-only pack is gone,
    # the pre-existing old pack and the pre-only pack are back.
    assert sorted(p.name for p in (data / "tools").iterdir()) == ["oldpack", "preonly"]
    assert json.loads(
        (data / "tools" / "oldpack" / "tool.json").read_text(encoding="utf-8")
    ) == {"version": "old"}
    assert json.loads(
        (data / "tools" / "preonly" / "tool.json").read_text(encoding="utf-8")
    ) == {"version": "pre"}

    # Marker and result stayed consistent and the backups remain available for a
    # retry or a manual restore.
    assert not (data / "restore-pending.json").exists()
    assert (data / "restore-pending.failed.json").exists()
    assert user_backup.pending_restore(data) is None
    result_file = json.loads((data / "restore-result.json").read_text(encoding="utf-8"))
    assert result_file["status"] == "failed"
    assert result_file["rolled_back"] is True
    assert result_file["pre_restore"].startswith("pre-restore-")
    assert Path(result_file["pre_restore_path"]).is_dir()
    assert user_backup.inspect_backup("alpha-backup", data)["files"] > 0
    pre_summary = user_backup.inspect_backup(result["pre_restore"], data)
    pre_paths = {
        entry["path"].replace("\\", "/") for entry in pre_summary["entries"]
    }
    assert "model-defaults/c_old2.json" in pre_paths
    assert "tools/preonly/tool.json" in pre_paths
    assert not list((data / "backups").glob(".restore-rollback-*"))
    assert user_backup.last_restore_result(data)["status"] == "failed"


def test_a_failed_rollback_is_reported_and_keeps_a_manual_recovery_snapshot(
    tmp_path, monkeypatch
):
    data = _prepare_restore_failure_fixture(tmp_path)
    real_restore_file = user_backup._restore_file
    state = {"injected": False}

    def flaky_restore(source: Path, target: Path) -> None:
        if (
            not state["injected"]
            and target.name == "b_new.json"
            and target.parent.name == "model-defaults"
        ):
            state["injected"] = True
            raise OSError("simulated disk error")
        if state["injected"]:
            raise OSError("simulated rollback disk error")
        real_restore_file(source, target)

    monkeypatch.setattr(user_backup, "_restore_file", flaky_restore)
    user_backup.stage_restore("alpha-backup", data)
    result = user_backup.apply_pending_restore(data)

    assert state["injected"] is True
    assert result["status"] == "failed", result
    assert result["rolled_back"] is False, result
    assert "simulated rollback disk error" in result["rollback_error"]
    assert result["pre_restore"].startswith("pre-restore-")
    assert Path(result["pre_restore_path"]).is_dir()
    assert user_backup.inspect_backup(result["pre_restore"], data)["files"] > 0
    # A failed rollback must not claim success; it leaves the raw snapshot with
    # the user's pre-restore files for manual recovery and says where it is.
    snapshot = Path(result["rollback_snapshot"])
    assert snapshot.is_dir()
    assert (snapshot / "top" / "config.json").is_file()
    assert json.loads(
        (snapshot / "dirs" / "model-defaults" / "a_old1.json").read_text(encoding="utf-8")
    ) == {"old": 1}
    assert (snapshot / "dirs" / "model-defaults" / "c_old2.json").is_file()
    assert (snapshot / "dirs" / "tools" / "preonly" / "tool.json").is_file()
    assert (data / "restore-pending.failed.json").exists()
    result_file = json.loads((data / "restore-result.json").read_text(encoding="utf-8"))
    assert result_file["rolled_back"] is False
    assert "simulated rollback disk error" in result_file["rollback_error"]
    assert user_backup.last_restore_result(data)["rolled_back"] is False


def test_a_failure_before_the_first_file_write_still_rolls_back_cleared_directories(
    tmp_path, monkeypatch
):
    data = _prepare_restore_failure_fixture(tmp_path)
    real_restore_file = user_backup._restore_file
    calls = {"n": 0}

    def fail_first(source: Path, target: Path) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("simulated first-write failure")
        real_restore_file(source, target)

    monkeypatch.setattr(user_backup, "_restore_file", fail_first)
    user_backup.stage_restore("alpha-backup", data)
    result = user_backup.apply_pending_restore(data)

    assert calls["n"] >= 2, "rollback never attempted to copy files back"
    assert result["status"] == "failed", result
    assert result["rolled_back"] is True, result
    assert json.loads((data / "config.json").read_text(encoding="utf-8"))["theme"] == "beta"
    assert sorted(p.name for p in (data / "model-defaults").iterdir()) == [
        "a_old1.json",
        "c_old2.json",
    ]
    assert json.loads(
        (data / "model-defaults" / "a_old1.json").read_text(encoding="utf-8")
    ) == {"old": 1}
    assert json.loads(
        (data / "model-defaults" / "c_old2.json").read_text(encoding="utf-8")
    ) == {"old": 2}
    assert sorted(p.name for p in (data / "tools").iterdir()) == ["oldpack", "preonly"]


def test_last_restore_result_ignores_missing_or_corrupt_results(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    assert user_backup.last_restore_result(data) is None
    (data / "restore-result.json").write_text("{broken", encoding="utf-8")
    assert user_backup.last_restore_result(data) is None
    (data / "restore-result.json").write_text(
        json.dumps(["not", "an", "object"]), encoding="utf-8"
    )
    assert user_backup.last_restore_result(data) is None
    payload = {
        "status": "failed",
        "name": "alpha-backup",
        "error": "boom",
        "rolled_back": False,
    }
    _write_json(data / "restore-result.json", payload)
    assert user_backup.last_restore_result(data) == payload
