"""Backend startup must not depend on the Windows ANSI code page.

Regression: on an English-locale Windows (cp1252) the packaged backend's
redirected stdout could not encode the Chinese startup line printed in
``api/lifecycle.py``. Lifespan raised UnicodeEncodeError, backend.exe exited 3,
and the app never became ready. The v2.3.1 release smoke test caught it.
"""
from __future__ import annotations

import sys
from pathlib import Path

import main


def test_force_utf8_stdio_reconfigures_redirected_streams(monkeypatch):
    class FakeStream:
        def __init__(self):
            self.calls = []

        def reconfigure(self, **kwargs):
            self.calls.append(kwargs)

    out, err = FakeStream(), FakeStream()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    main._force_utf8_stdio()
    assert out.calls == [{"encoding": "utf-8", "errors": "replace"}]
    assert err.calls == [{"encoding": "utf-8", "errors": "replace"}]


def test_force_utf8_stdio_tolerates_plain_or_missing_streams(monkeypatch):
    class Plain:
        pass

    monkeypatch.setattr(sys, "stdout", Plain())
    monkeypatch.setattr(sys, "stderr", None)
    main._force_utf8_stdio()


def test_startup_print_survives_a_cp1252_stdout(monkeypatch):
    import io

    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", stream)
    main._force_utf8_stdio()
    print("[启动器] 历史数据库已初始化")
    stream.flush()
    assert "[启动器] 历史数据库已初始化" in raw.getvalue().decode("utf-8")


def test_launcher_exports_utf8_env_to_both_backend_spawn_paths():
    source = (
        Path(__file__).resolve().parents[2] / "src-tauri" / "src" / "lib.rs"
    ).read_text(encoding="utf-8")
    assert source.count('.env("PYTHONUTF8", "1")') >= 2, (
        "both packaged and source-mode backend spawns must force UTF-8"
    )
    assert source.count('.env("PYTHONIOENCODING", "utf-8")') >= 2
