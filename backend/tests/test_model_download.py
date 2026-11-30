"""The optional model downloader: the six constraints in `docs/OFFLINE.md`.

Each test answers one way a downloader hands the user's disk to someone else. The
common shape is "the check runs before any bytes are written", because a downloader
that discovers a problem after 4 GB is a downloader that already wrote them.
"""
from __future__ import annotations

import hashlib
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import config  # noqa: E402
from api import models as models_api  # noqa: E402
from core import model_download  # noqa: E402


@pytest.fixture()
def data_dir(monkeypatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "HISTORY_DB", tmp_path / "history.db")
    monkeypatch.setattr(config, "CHATS_DB", tmp_path / "chats.db")
    monkeypatch.setattr(config, "KNOWLEDGE_DB", tmp_path / "knowledge.db")
    return tmp_path


class _Server:
    """A one-shot HTTP server that can answer with arbitrary bytes."""

    def __init__(self, body: bytes, *, status: int = 200, headers: dict | None = None):
        payload = body
        status_code = status
        extra = headers or {}

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def do_GET(self):  # noqa: N802
                self.send_response(status_code)
                for key, value in extra.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                return

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()
        return False

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/model.gguf"


# ---------------------------------------------------------------------------
# 1. Off by default; the source comes from the user.
# ---------------------------------------------------------------------------


def test_the_downloader_is_off_by_default():
    assert config.DEFAULT_CONFIG["model_download_enabled"] is False
    assert config.DEFAULT_CONFIG["model_download_dir"] == "", (
        "no directory may be pre-filled: the user has to say where a multi-GB file goes"
    )


def test_no_source_is_hard_coded_in_the_module():
    """A built-in mirror would make 'where did this come from' unanswerable."""
    import re
    from urllib.parse import urlparse

    source = (BACKEND_DIR / "core" / "model_download.py").read_text(encoding="utf-8")
    for url in re.findall(r"https?://[^\s'\"<>)]+", source):
        host = urlparse(url).hostname or ""
        assert host in {"localhost", "127.0.0.1", "::1"}, (
            f"model_download.py hard-codes a remote host ({host})"
        )


def test_the_route_refuses_when_disabled(data_dir: Path):
    cfg = config.get_config()
    cfg["model_download_enabled"] = False
    import asyncio

    import pytest as _pytest

    with _pytest.raises(Exception) as caught:
        asyncio.run(models_api.api_download_model({"url": "http://127.0.0.1/x.gguf"}))
    assert "disabled" in str(caught.value.detail if hasattr(caught.value, "detail") else caught.value)


def test_the_route_refuses_without_a_directory(data_dir: Path, monkeypatch):
    monkeypatch.setitem(config.get_config(), "model_download_enabled", True)
    monkeypatch.setitem(config.get_config(), "model_download_dir", "")
    monkeypatch.setitem(config.get_config(), "default_model_dir", "")
    import asyncio

    import pytest as _pytest

    with _pytest.raises(Exception) as caught:
        asyncio.run(models_api.api_download_model({"url": "http://127.0.0.1/x.gguf"}))
    message = str(getattr(caught.value, "detail", caught.value))
    assert "directory" in message.lower()


# ---------------------------------------------------------------------------
# 2. Source validation refuses what the client cannot safely fetch.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "ftp://127.0.0.1/model.gguf",  # wrong scheme
        "http://user:pw@127.0.0.1/model.gguf",  # credentials would be logged
        "http://127.0.0.1/model.gguf?x=1",  # query changes what is fetched
        "http://127.0.0.1/model.gguf#frag",
        "http://example.com/model.gguf",  # cleartext to a remote host
        "http://127.0.0.1:abc/model.gguf",  # httpx.InvalidURL, not an HTTPError
        "",
    ],
)
def test_unusable_sources_are_refused(url: str):
    with pytest.raises(model_download.DownloadError):
        model_download.validate_source(url)


def test_a_loopback_http_source_is_allowed():
    assert model_download.validate_source("http://127.0.0.1:8080/a.gguf")


# ---------------------------------------------------------------------------
# 3. Verify, then rename; a mismatched body never takes the real name.
# ---------------------------------------------------------------------------


def test_a_complete_download_lands_only_after_the_digest(tmp_path: Path):
    body = b"GGUF" + b"\x00" * 1000
    with _Server(body) as server:
        target = tmp_path / "model.gguf"
        job = model_download.download(server.url, target)
    assert job.state == "done"
    assert target.read_bytes() == body
    assert job.sha256 == hashlib.sha256(body).hexdigest()
    assert job.received_bytes == len(body)
    # The partial file must not survive a successful transfer.
    assert not target.with_name(target.name + ".part").exists()


def test_a_truncated_body_never_takes_the_real_name(tmp_path: Path, monkeypatch):
    """A body shorter than the declared length must not become the model file.

    The server cannot be made to emit a mismatched `Content-Length` honestly —
    `http.server` sends its own computed one, and two length headers are rejected by
    httpx before our code runs (which is itself correct behaviour). So the comparison
    is exercised directly: the read loop finishes with fewer bytes than declared.
    """
    body = b"x" * 4096
    real_download = model_download.download

    monkeypatch.setattr(
        model_download,
        "MAX_DOWNLOAD_BYTES",
        model_download.MAX_DOWNLOAD_BYTES,
    )
    with _Server(body) as server:
        target = tmp_path / "model.gguf"
        # Declare more than arrives by patching the header read.
        import httpx as _httpx

        original_stream = _httpx.Client.stream

        def stream_with_inflated_length(self, *args, **kwargs):
            ctx = original_stream(self, *args, **kwargs)

            class Wrapper:
                def __enter__(inner):
                    response = ctx.__enter__()
                    response.headers["Content-Length"] = str(len(body) + 1000)
                    return response

                def __exit__(inner, *exc):
                    return ctx.__exit__(*exc)

            return Wrapper()

        monkeypatch.setattr(_httpx.Client, "stream", stream_with_inflated_length)
        with pytest.raises(model_download.DownloadError) as caught:
            real_download(server.url, target)
        monkeypatch.setattr(_httpx.Client, "stream", original_stream)

    assert "ended early" in str(caught.value)
    assert not target.exists(), "a short body must not become the model file"
    assert not target.with_name(target.name + ".part").exists(), (
        "the partial file must be cleaned up so a later scan does not pick it up"
    )


def test_a_non_200_response_is_refused(tmp_path: Path):
    with _Server(b"captive portal", status=404) as server:
        with pytest.raises(model_download.DownloadError):
            model_download.download(server.url, tmp_path / "model.gguf")


def test_the_target_must_be_a_gguf(tmp_path: Path):
    with _Server(b"data") as server:
        with pytest.raises(model_download.DownloadError):
            model_download.download(server.url, tmp_path / "model.bin")


# ---------------------------------------------------------------------------
# 4. Cancellation is its own signal, read fail-closed.
# ---------------------------------------------------------------------------


def test_a_cancel_marker_stops_the_download(tmp_path: Path):
    body = b"y" * 200_000
    target = tmp_path / "model.gguf"
    with _Server(body) as server:
        # The marker exists before the first chunk is read, so the loop stops.
        model_download.request_cancel(target)
        job = model_download.download(server.url, target)
    assert job.state == "cancelled"
    assert not target.exists()
    assert not target.with_name(target.name + ".part").exists()


def test_a_corrupt_cancel_marker_still_means_stop(tmp_path: Path):
    """Read fail-closed: existence is the signal, not the body."""
    target = tmp_path / "model.gguf"
    marker = target.with_name(target.name + model_download.CANCEL_SUFFIX)
    marker.write_text("{not json", encoding="utf-8")
    with _Server(b"z" * 1000) as server:
        job = model_download.download(server.url, target)
    assert job.state == "cancelled"


# ---------------------------------------------------------------------------
# 5. Bounded: the size ceiling is enforced while reading, not after.
# ---------------------------------------------------------------------------


def test_an_oversized_declared_length_is_refused_before_writing(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(model_download, "MAX_DOWNLOAD_BYTES", 1024)
    with _Server(b"x" * 100) as server:
        import httpx as _httpx

        original_stream = _httpx.Client.stream

        def stream_with_big_length(self, *args, **kwargs):
            ctx = original_stream(self, *args, **kwargs)

            class Wrapper:
                def __enter__(inner):
                    response = ctx.__enter__()
                    response.headers["Content-Length"] = "2048"
                    return response

                def __exit__(inner, *exc):
                    return ctx.__exit__(*exc)

            return Wrapper()

        monkeypatch.setattr(_httpx.Client, "stream", stream_with_big_length)
        with pytest.raises(model_download.DownloadError) as caught:
            model_download.download(server.url, tmp_path / "model.gguf")
        monkeypatch.setattr(_httpx.Client, "stream", original_stream)
    assert "ceiling" in str(caught.value)


def test_the_configured_ceiling_is_the_one_enforced(tmp_path: Path, monkeypatch):
    """`model_download_max_bytes` must decide the ceiling, not a module constant.

    The setting is rendered in Settings (in MiB) and validated by the backend, but
    `download()` only ever compared against `MAX_DOWNLOAD_BYTES` — so a user who
    set 1 MiB still got a 32 GiB allowance. Found 2026-11-27 by scanning for config
    keys with no backend reader.

    Asserted on the *behaviour* (the transfer is refused), not on the argument: a
    parameter that is accepted and then ignored would pass an argument-level check.
    """
    body = b"GGUF" + b"\x00" * 4000
    with _Server(body) as server:
        with pytest.raises(model_download.DownloadError) as caught:
            model_download.download(server.url, tmp_path / "model.gguf", max_bytes=1024)
    assert "ceiling" in str(caught.value)

    # The same file succeeds with a larger ceiling, so the assertion above is not
    # passing merely because downloading is broken.
    with _Server(body) as server:
        job = model_download.download(
            server.url, tmp_path / "ok.gguf", max_bytes=10 * 1024 * 1024
        )
    assert job.state == "done"


def test_a_configured_ceiling_cannot_exceed_the_designed_maximum(tmp_path: Path, monkeypatch):
    """A hand-edited config must not raise the ceiling above what was tested.

    `download` clamps to `MAX_DOWNLOAD_BYTES`, so "set it to 10 TB" degrades to the
    designed limit instead of removing the bound.
    """
    monkeypatch.setattr(model_download, "MAX_DOWNLOAD_BYTES", 1024)
    body = b"GGUF" + b"\x00" * 4000
    with _Server(body) as server:
        with pytest.raises(model_download.DownloadError):
            model_download.download(
                server.url, tmp_path / "model.gguf", max_bytes=10 * 1024 * 1024 * 1024
            )


def test_a_supplied_digest_is_compared_and_a_mismatch_keeps_nothing(tmp_path: Path):
    """The "verify, then rename" contract, asserted on content rather than claims.

    Before 2026-11-27 the digest was computed and *returned* but never compared: the
    only integrity check was `Content-Length` equality, so a same-length corrupted
    body — or any body over a chunked response, which has no length — was renamed as
    a complete model. `docs/OFFLINE.md` said the opposite.

    Two directions, both required: a wrong digest must leave no `.gguf` behind, and
    a right one must land. A test that only checked the failure side could pass on a
    downloader that rejects everything.
    """
    import hashlib

    body = b"GGUF" + b"\x01" * 200
    good = hashlib.sha256(body).hexdigest()
    wrong = "0" * 63 + "1"

    with _Server(body) as server:
        with pytest.raises(model_download.DownloadError) as caught:
            model_download.download(
                server.url, tmp_path / "bad.gguf", expected_sha256=wrong
            )
    assert "does not match" in str(caught.value)
    assert not (tmp_path / "bad.gguf").exists(), (
        "a mismatched body must not take the name a model scanner picks up"
    )
    assert not list(tmp_path.glob("*.part")), "the .part file must be removed"

    with _Server(body) as server:
        job = model_download.download(
            server.url, tmp_path / "good.gguf", expected_sha256=good.upper()
        )
    assert job.state == "done"
    assert job.sha256_verified is True
    assert (tmp_path / "good.gguf").read_bytes() == body


def test_without_a_digest_the_job_says_it_was_not_verified(tmp_path: Path):
    """`sha256_verified` distinguishes "computed" from "confirmed".

    The UI must not print "verified" on the strength of a hash nobody compared —
    that is the difference between a fact the user can check and a claim this
    program cannot support.
    """
    body = b"GGUF" + b"\x02" * 100
    with _Server(body) as server:
        job = model_download.download(server.url, tmp_path / "m.gguf")
    assert job.state == "done"
    assert job.sha256
    assert job.sha256_verified is False


def test_no_environment_proxy_is_used(tmp_path: Path, monkeypatch):
    """A download must not travel through an inherited proxy."""
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    body = b"GGUF" + b"\x01" * 100
    with _Server(body) as server:
        target = tmp_path / "model.gguf"
        job = model_download.download(server.url, target)
    # A proxy would have failed to connect; reaching the server proves it was ignored.
    assert job.state == "done"
    assert target.read_bytes() == body
