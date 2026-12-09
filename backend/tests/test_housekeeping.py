"""Housekeeping: log retention, regenerable-cache clearing, new config keys.

These cover the parts a settings-page click depends on but that must hold without
the HTTP layer: the retention scan never leaves ``logs/instances`` and never
touches a fresh file; the cache clear only calls regenerable-cache clearers and
never unlinks user data; and the new keys are accepted at their defaults while
out-of-set values are refused.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import config as backend_config  # noqa: E402
from core import cache_cleanup, knowledge_store, log_retention  # noqa: E402


def _age(path: Path, seconds: int) -> None:
    """Set mtime to ``now - seconds`` so retention sees a genuinely old file."""
    stamp = time.time() - seconds
    os.utime(path, (stamp, stamp))


# ---------------------------------------------------------------------------
# Instance log retention
# ---------------------------------------------------------------------------


def test_retention_removes_only_old_instance_logs_and_reports_both_halves(tmp_path):
    logs = tmp_path / "logs"
    instances = logs / "instances"
    instances.mkdir(parents=True)
    old = instances / "a.log"
    rotated = instances / "a.log.1"
    fresh = instances / "b.log"
    foreign = logs / "backend.log"
    for path in (old, rotated, fresh, foreign):
        path.write_bytes(b"x" * 10)
    _age(old, 40 * 86_400)
    _age(rotated, 40 * 86_400)
    _age(foreign, 40 * 86_400)  # old, but not an *instance* log

    result = log_retention.cleanup_instance_logs(logs, 30)

    assert result["matched_files"] == 2
    assert result["matched_bytes"] == 20
    assert result["removed_files"] == 2
    assert result["removed_bytes"] == 20
    assert sorted(result["files"]) == ["a.log", "a.log.1"]
    assert not old.exists() and not rotated.exists()
    # Newer than the threshold, and outside `instances`, both survive.
    assert fresh.exists()
    assert foreign.exists()


def test_retention_dry_run_counts_without_deleting(tmp_path):
    instances = tmp_path / "logs" / "instances"
    instances.mkdir(parents=True)
    old = instances / "old.log"
    old.write_bytes(b"12345")
    _age(old, 10 * 86_400)

    result = log_retention.cleanup_instance_logs(tmp_path / "logs", 1, dry_run=True)

    assert result["dry_run"] is True
    assert result["matched_files"] == 1
    assert result["removed_files"] == 0
    assert old.exists()


def test_retention_zero_means_forever_and_missing_dir_is_safe(tmp_path):
    instances = tmp_path / "logs" / "instances"
    instances.mkdir(parents=True)
    old = instances / "old.log"
    old.write_bytes(b"1")
    _age(old, 999 * 86_400)

    disabled = log_retention.cleanup_instance_logs(tmp_path / "logs", 0)
    assert disabled["retention_disabled"] is True
    assert disabled["removed_files"] == 0
    assert old.exists()

    missing = log_retention.cleanup_instance_logs(tmp_path / "absent", 30)
    assert missing["directory_missing"] is True
    assert missing["removed_files"] == 0


def test_retention_rejects_an_out_of_range_threshold():
    with pytest.raises(ValueError):
        log_retention.cleanup_instance_logs(Path("."), 3651)
    with pytest.raises(ValueError):
        log_retention.cleanup_instance_logs(Path("."), True)


# ---------------------------------------------------------------------------
# Regenerable cache clearing
# ---------------------------------------------------------------------------


def test_cache_clear_only_clears_whitelisted_caches_and_orphan_temps(tmp_path, monkeypatch):
    called: list[str] = []
    for module_name, function_name in (
        ("gguf_probe", "clear_probe_cache"),
        ("server_probe", "clear_server_cache"),
        ("model_manifest", "clear_manifest_cache"),
        ("mcp_tools", "bust_cache"),
    ):
        module = __import__(f"core.{module_name}", fromlist=[function_name])
        monkeypatch.setattr(
            module,
            function_name,
            lambda *args, _name=function_name, **kwargs: called.append(_name),
        )

    class Monitor:
        cleared = False

        def clear_cache(self) -> None:
            Monitor.cleared = True

    data = tmp_path / "data"
    data.mkdir()
    chats_db = data / "chats.db"
    chats_db.write_bytes(b"user conversations")
    config_json = data / "config.json"
    config_json.write_text("{}", encoding="utf-8")
    models = data / "models"
    models.mkdir()
    (models / "a.gguf").write_bytes(b"model")

    orphan = data / ".config.abc123.tmp"
    orphan.write_bytes(b"partial")
    _age(orphan, 7200)
    fresh_tmp = data / ".config.def456.tmp"
    fresh_tmp.write_bytes(b"in-flight")

    defaults = data / "model-defaults"
    defaults.mkdir()
    old_defaults_tmp = defaults / ".x.zzz.tmp"
    old_defaults_tmp.write_bytes(b"abc")
    _age(old_defaults_tmp, 7200)

    result = cache_cleanup.clear_regenerable_caches(data, monitor=Monitor())

    assert called == [
        "clear_probe_cache",
        "clear_server_cache",
        "clear_manifest_cache",
        "bust_cache",
    ]
    assert Monitor.cleared is True
    # User data, configuration and models are untouched.
    assert chats_db.exists() and config_json.exists() and (models / "a.gguf").exists()
    # Old orphan temps are gone; a fresh one (possibly another writer) stays.
    assert not orphan.exists()
    assert not old_defaults_tmp.exists()
    assert fresh_tmp.exists()
    entries = {entry["name"]: entry for entry in result["cleared"]}
    assert entries["orphan-temp-files"]["files"] == 2
    assert entries["orphan-temp-files"]["bytes"] == 10
    assert result["freed_files"] == 2
    assert result["freed_bytes"] == 10


# ---------------------------------------------------------------------------
# New config keys
# ---------------------------------------------------------------------------


def test_housekeeping_and_appearance_defaults_validate():
    defaults = backend_config.DEFAULT_CONFIG
    assert defaults["log_retention_days"] == 30
    assert defaults["ui_density"] == "comfortable"
    assert defaults["code_theme"] == "auto"
    assert defaults["code_line_numbers"] is False
    assert defaults["code_wrap"] is False
    assert defaults["code_ligatures"] is True
    assert defaults["embedding_model"] == ""
    assert defaults["rerank_model"] == ""
    assert backend_config.validate_config(dict(defaults))


@pytest.mark.parametrize(
    "key, value",
    [
        ("log_retention_days", -1),
        ("log_retention_days", 3651),
        ("log_retention_days", True),
        ("log_retention_days", "30"),
        ("ui_density", "dense"),
        ("code_theme", "solarized"),
        ("code_line_numbers", "yes"),
        ("code_wrap", 1),
        ("code_ligatures", None),
        ("embedding_model", 7),
        ("rerank_model", "x" * 4097),
        ("embedding_model", "bad\npath"),
    ],
)
def test_housekeeping_and_appearance_invalid_values_are_rejected(key, value):
    with pytest.raises(ValueError):
        backend_config.validate_config(
            {**backend_config.DEFAULT_CONFIG, key: value}
        )


def test_global_models_are_only_a_fallback(monkeypatch):
    monkeypatch.setattr(
        backend_config,
        "get_config",
        lambda: {"embedding_model": "D:/m/global-embed.gguf", "rerank_model": ""},
    )
    # A base's own value wins; an empty field falls back to the global default.
    assert (
        knowledge_store.effective_embedding_model({"embedding_model": "D:/own.gguf"})
        == "D:/own.gguf"
    )
    assert (
        knowledge_store.effective_embedding_model({"embedding_model": ""})
        == "D:/m/global-embed.gguf"
    )
    assert knowledge_store.effective_rerank_model({}) == ""
