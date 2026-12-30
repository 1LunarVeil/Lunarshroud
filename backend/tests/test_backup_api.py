from __future__ import annotations

import json
import secrets
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# 运行期生成的会话令牌，不是凭据（说明见 test_chat_api.py 同一处）。
AUTH_TOKEN = f"backup-it-{secrets.token_hex(16)}"
AUTH_HEADERS = {"X-LunarShroud-Token": AUTH_TOKEN}


@pytest.fixture
def backup_client(monkeypatch, tmp_path):
    import config
    import main
    from core import chat_store, history_store, process_manager, user_backup

    data_dir = tmp_path / "data"
    defaults_dir = data_dir / "model-defaults"
    defaults_dir.mkdir(parents=True)
    (data_dir / "config.json").write_text("{}", encoding="utf-8")
    (defaults_dir / "one.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "CONFIG_FILE", data_dir / "config.json")
    monkeypatch.setattr(config, "HISTORY_DB", data_dir / "history.db")
    monkeypatch.setattr(config, "CHATS_DB", data_dir / "chats.db")
    monkeypatch.setattr(config, "_config", config.DEFAULT_CONFIG.copy())
    monkeypatch.setattr(history_store, "HISTORY_DB", data_dir / "history.db")
    monkeypatch.setattr(chat_store, "CHATS_DB", data_dir / "chats.db")
    monkeypatch.setattr(chat_store, "_initialized_paths", set())
    monkeypatch.setattr(main, "DATA_DIR", data_dir)
    monkeypatch.setattr(main, "SESSION_TOKEN", AUTH_TOKEN)
    monkeypatch.setattr(main, "SESSION_ID", "backup-session")
    monkeypatch.setattr(main, "INSECURE_DEV_MODE", False)
    monkeypatch.setattr(process_manager, "_process_manager", None)
    with TestClient(main.app, headers=AUTH_HEADERS) as client:
        yield client, main, data_dir, user_backup


class FakePM:
    def __init__(self, instances=None):
        self.instances = instances or []

    def list_instances(self):
        return self.instances

    def stop_instance(self, instance_id, force=False):
        return None


def test_backup_crud_and_restore_staging(backup_client, monkeypatch):
    client, main, data_dir, user_backup = backup_client
    initial = client.get("/api/backups").json()
    assert initial["backups"] == []
    assert initial["last_restore"] is None

    created = client.post("/api/backups", json={})
    assert created.status_code == 200
    name = created.json()["name"]
    assert (data_dir / "backups" / name / "SHA256SUMS.txt").is_file()

    listed = client.get("/api/backups").json()
    assert listed["backups"][0]["name"] == name
    assert listed["backups"][0]["valid"] is True

    inspected = client.get(f"/api/backups/{name}")
    assert inspected.status_code == 200
    assert inspected.json()["files"] >= 3

    monkeypatch.setattr(main, "get_process_manager", lambda: FakePM())
    staged = client.post("/api/backups/restore", json={"name": name})
    assert staged.status_code == 200
    assert staged.json()["restart_required"] is True
    assert client.get("/api/backups").json()["pending"]["name"] == name
    assert client.delete("/api/backups/pending").json()["cancelled"] is True
    assert client.get("/api/backups").json()["pending"] is None

    assert client.delete(f"/api/backups/{name}").status_code == 200
    assert client.get(f"/api/backups/{name}").status_code == 404
    assert user_backup.list_backups(data_dir) == []


def test_backup_restore_carries_saved_conversations(backup_client):
    """A backup is only useful if user content survives the round trip.

    This used to assert the **prompt library** round-tripped. That feature was
    removed on 2026-11-30 (routes, client, dialog, store functions), so the test
    was asserting a capability the product no longer has. Conversations are the
    same kind of data — rows in `chats.db`, snapshotted through the SQLite backup
    API — and are what a user would actually miss.
    """
    client, main, data_dir, user_backup = backup_client
    created = client.post("/api/chats", json={"title": "Backup me"}).json()
    assert created["id"].startswith("chat_")
    name = client.post("/api/backups", json={}).json()["name"]

    assert client.delete(f"/api/chats/{created['id']}").status_code == 200
    titles = [row["title"] for row in client.get("/api/chats").json()["conversations"]]
    assert "Backup me" not in titles

    staged = client.post("/api/backups/restore", json={"name": name})
    assert staged.status_code == 200
    result = user_backup.apply_pending_restore(data_dir)
    assert result["status"] == "restored"
    titles = [row["title"] for row in client.get("/api/chats").json()["conversations"]]
    assert "Backup me" in titles
    assert client.get("/api/backups").json()["last_restore"]["status"] == "restored"


def test_restore_rejects_active_instances(backup_client, monkeypatch):
    client, main, _, _ = backup_client
    from types import SimpleNamespace

    from core.process_manager import InstanceStatus

    name = client.post("/api/backups", json={}).json()["name"]
    running = SimpleNamespace(id="inst", status=InstanceStatus.RUNNING)
    monkeypatch.setattr(main, "get_process_manager", lambda: FakePM([running]))
    response = client.post("/api/backups/restore", json={"name": name})
    assert response.status_code == 409
    assert "stop all" in response.json()["detail"]


def test_restore_missing_backup_returns_404(backup_client, monkeypatch):
    client, main, _, _ = backup_client
    monkeypatch.setattr(main, "get_process_manager", lambda: FakePM())
    response = client.post("/api/backups/restore", json={"name": "missing"})
    assert response.status_code == 404


def test_failed_restore_is_visible_through_the_backups_api(backup_client, monkeypatch):
    """Audit P2-28: a failed restore used to vanish from the API and the UI.

    Failure only wrote `restore-result.json` (read by nobody) and renamed the
    pending marker, so `GET /api/backups` returned `pending: null` and the user
    had no way to learn that their restore failed or that data was rolled back.
    """
    client, main, data_dir, user_backup = backup_client
    defaults = data_dir / "model-defaults"
    # Backup state: config + one.json + b_new.json.
    (defaults / "b_new.json").write_text(json.dumps({"new": 1}), encoding="utf-8")
    user_backup.create_backup(data_dir=data_dir, name="bk")
    # Move the live data to the pre-restore state, including files that are not
    # in the backup, so a partial restore/rollback is observable.
    (data_dir / "config.json").write_text(json.dumps({"theme": "pre"}), encoding="utf-8")
    (defaults / "one.json").write_text(json.dumps({"pre": 1}), encoding="utf-8")
    (defaults / "b_new.json").unlink()
    (defaults / "c_preonly.json").write_text(
        json.dumps({"pre": 2}), encoding="utf-8"
    )

    real_restore_file = user_backup._restore_file
    state = {"injected": False}

    def flaky_restore(source: Path, target: Path) -> None:
        real_restore_file(source, target)
        if (
            not state["injected"]
            and target.name == "b_new.json"
            and target.parent.name == "model-defaults"
        ):
            state["injected"] = True
            raise OSError("simulated disk error")

    monkeypatch.setattr(user_backup, "_restore_file", flaky_restore)
    monkeypatch.setattr(main, "get_process_manager", lambda: FakePM())
    staged = client.post("/api/backups/restore", json={"name": "bk"})
    assert staged.status_code == 200
    assert client.get("/api/backups").json()["pending"]["name"] == "bk"

    result = user_backup.apply_pending_restore(data_dir)
    assert state["injected"] is True
    assert result["status"] == "failed", result
    assert result["rolled_back"] is True, result

    listed = client.get("/api/backups")
    assert listed.status_code == 200
    body = listed.json()
    assert body["pending"] is None
    last = body["last_restore"]
    assert last["status"] == "failed"
    assert last["name"] == "bk"
    assert "simulated disk error" in last["error"]
    assert last["rolled_back"] is True
    assert last["pre_restore"].startswith("pre-restore-")
    assert Path(last["pre_restore_path"]).is_dir()
    # The original backup is still listed and valid, and the failed marker is
    # kept as the diagnostic trail, so the user can retry or restore manually.
    assert any(entry["name"] == "bk" and entry.get("valid") for entry in body["backups"])
    assert (data_dir / "restore-pending.failed.json").is_file()
    assert not (data_dir / "restore-pending.json").exists()
    assert (data_dir / "restore-result.json").is_file()
    assert user_backup.pending_restore(data_dir) is None

    # Rolled-back state is the complete pre-restore state, not a mix.
    assert json.loads((data_dir / "config.json").read_text(encoding="utf-8")) == {
        "theme": "pre"
    }
    assert json.loads((defaults / "one.json").read_text(encoding="utf-8")) == {"pre": 1}
    assert not (defaults / "b_new.json").exists()
    assert json.loads(
        (defaults / "c_preonly.json").read_text(encoding="utf-8")
    ) == {"pre": 2}


def test_backups_api_tolerates_a_corrupt_restore_result(backup_client):
    client, _, data_dir, _ = backup_client
    (data_dir / "restore-result.json").write_text("{broken", encoding="utf-8")
    response = client.get("/api/backups")
    assert response.status_code == 200
    assert response.json()["last_restore"] is None
