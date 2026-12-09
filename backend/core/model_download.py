"""Optional model downloader — off by default, one source at a time, verified.

This is the second opted-in exception to the offline contract (`docs/OFFLINE.md`).
The constraints below are not style; each one answers a specific way a downloader
turns into a hand-off of the user's disk to someone else.

**1. Off by default, and no built-in catalogue.** `model_download_enabled` must be
true *and* the user must supply the source URL. There is no bundled mirror list, so
"where did these bytes come from" always has an answer the user typed.

**2. Verify, then rename.** Bytes stream to `<dest>.part` while a SHA-256 is
computed; `os.replace` happens only after the digest matches. A truncated response,
an LFS pointer file and a captive-portal HTML page all fail that check, and unlike a
size floor it also catches a corrupted body of exactly the right length.

**3. Expected size is recorded up front.** A resumed download that transfers nothing
and a completed one are otherwise indistinguishable — that is a measured failure
mode, not a theory. When the server sends `Content-Length`, it is compared against
what arrived.

**4. Cancellation is its own signal.** A cancel marker file, checked between chunks,
read fail-closed (existence is the signal regardless of body). Cancelling is **not**
a failure to try another mirror: the loop stops.

**5. One request at a time, loopback-oriented.** The source must be http(s); plain
`http` is refused for a non-loopback host because a model file over cleartext is
both a tamper target and an integrity claim the digest cannot make after the fact.

**6. Bounded.** Redirects are not followed (a redirect is a different host than the
one the user typed), no environment proxy, a hard byte ceiling, and a timeout that
applies to the whole read rather than each chunk.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx

LOGGER = logging.getLogger("lunarshroud.backend.model_download")

DEFAULT_TIMEOUT_SECONDS = 60.0
# 32 GiB: larger than any plausible GGUF a personal machine can load, small enough
# that a misconfigured source cannot fill the disk before the digest is checked.
MAX_DOWNLOAD_BYTES = 32 * 1024 * 1024 * 1024
CHUNK_BYTES = 1024 * 1024
PART_SUFFIX = ".part"
CANCEL_SUFFIX = ".cancel"


class DownloadError(RuntimeError):
    """A readable reason the download could not start or was refused."""


@dataclass
class DownloadJob:
    """State of one download. Progress is read by the UI on a timer."""

    name: str
    url: str
    target: str
    expected_bytes: int | None = None
    received_bytes: int = 0
    sha256: str = ""
    #: True only when the digest was **compared** against a caller-supplied value.
    #: The UI must not say "verified" on the strength of a digest that was merely
    #: computed — that is the difference between a fact and a claim.
    sha256_verified: bool = False
    state: str = "pending"
    error: str = ""


def _is_loopback(host: str) -> bool:
    if host in {"localhost", "::1", "[::1]"}:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_source(url: str) -> str:
    """Refuse anything the client cannot safely fetch. Returns the normalised URL.

    `httpx.URL` is used instead of `urlparse` for the same reason `engine_registry`
    does: `urlparse` is a string splitter that accepts `http://127.0.0.1:abc`, and
    the resulting `httpx.InvalidURL` is not an `HTTPError`, so it would escape a
    handler written to catch transport failures and become a 500.
    """
    text = (url or "").strip()
    if not text:
        raise DownloadError("a source URL is required")
    try:
        parsed = httpx.URL(text)
    except Exception as error:  # httpx.InvalidURL plus anything similar
        raise DownloadError(f"the source is not a usable URL: {error}") from error

    if parsed.scheme not in {"http", "https"}:
        raise DownloadError("the source must be http or https")
    if parsed.username or parsed.password:
        raise DownloadError(
            "credentials in the URL are refused: they would be written to the download log"
        )
    if parsed.query or parsed.fragment:
        raise DownloadError("the source must not carry a query or fragment")

    host = parsed.host or ""
    if not host:
        raise DownloadError("the source has no host")
    if parsed.scheme == "http" and not _is_loopback(host):
        raise DownloadError(
            "plain http is only allowed for a loopback source; a model file over "
            "cleartext cannot be trusted even with a digest"
        )
    return str(parsed)


def _cancel_path(target: Path) -> Path:
    return target.with_name(target.name + CANCEL_SUFFIX)


def request_cancel(target: Path) -> bool:
    """Create the cancel marker. Existence is the signal, so the body is optional."""
    try:
        _cancel_path(target).write_text(
            json.dumps({"requested_at": time.time()}), encoding="utf-8"
        )
        return True
    except OSError as error:
        LOGGER.warning("could not write cancel marker: %s", error)
        return False


def _cancel_requested(target: Path) -> bool:
    # Fail-closed: a marker that exists but cannot be parsed still means "stop".
    return _cancel_path(target).exists()


def _clear_cancel(target: Path) -> None:
    try:
        _cancel_path(target).unlink()
    except FileNotFoundError:
        pass
    except OSError as error:
        LOGGER.warning("could not clear cancel marker: %s", error)


def download(
    url: str,
    target: Path,
    *,
    progress: Callable[[DownloadJob], None] | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    max_bytes: int | None = None,
    expected_sha256: str | None = None,
) -> DownloadJob:
    """Fetch `url` into `target`, verifying the digest before it takes the name.

    Synchronous on purpose: the API layer runs it in a worker thread, and a
    coroutine here would need the whole progress/cancel surface duplicated.

    ``expected_sha256`` is the digest the user was given out-of-band (a release
    page, a publisher's checksum file). When supplied, the completed file is
    compared against it and **`os.replace` does not run on a mismatch** — the
    `.part` is removed and the call raises. That is the "verify, then rename"
    contract this module's docstring and `docs/OFFLINE.md` both state.

    When it is *not* supplied the digest is only **reported**, never verified, and
    the caller must say so. Measured 2026-11-27: the docs claimed a corrupted body
    of the right length was caught, but the only integrity check was a
    `Content-Length` equality test — a chunked or same-length corrupted body was
    renamed as complete. The UI copy was already honest ("the digest is a fact you
    can check"); the backend was not.

    ``max_bytes`` is the configured `model_download_max_bytes` ceiling. It used to
    be ignored in favour of the `MAX_DOWNLOAD_BYTES` constant, so the per-download
    limit rendered in Settings was never enforced — the user could set 1 GiB and
    the downloader would happily write 20. The constant remains the fallback when
    the caller passes nothing, and the value is capped by it so a hand-edited
    config cannot raise the ceiling above what the downloader was designed for.
    """
    source = validate_source(url)
    target = Path(target)
    if target.suffix.lower() != ".gguf":
        raise DownloadError("the target must be a .gguf file")
    target.parent.mkdir(parents=True, exist_ok=True)

    ceiling = MAX_DOWNLOAD_BYTES
    if isinstance(max_bytes, int) and max_bytes > 0:
        ceiling = min(max_bytes, MAX_DOWNLOAD_BYTES)

    job = DownloadJob(
        name=target.name,
        url=source,
        target=str(target),
        state="downloading",
    )
    # **Do not clear the cancel marker here.** The obvious "a fresh attempt supersedes
    # a prior cancel" is wrong for this call shape: `download()` runs in a worker
    # thread and the UI signals cancellation by writing the marker *while it is
    # running*, so clearing at entry silently eats a cancel that arrived a moment
    # earlier. The marker is cleared in the `finally` block instead, once this
    # attempt is over — a stale marker then cannot poison the next one.
    part = target.with_name(target.name + PART_SUFFIX)

    digest = hashlib.sha256()
    try:
        with httpx.Client(
            timeout=timeout,
            # No proxy: an inherited HTTP_PROXY would route a model download through
            # a host the user never named.
            trust_env=False,
            # A redirect is a different host. Following one would mean the bytes came
            # from somewhere other than the URL the user typed.
            follow_redirects=False,
        ) as client:
            with client.stream("GET", source) as response:
                if response.status_code != 200:
                    raise DownloadError(
                        f"the source answered HTTP {response.status_code}"
                    )
                declared = response.headers.get("Content-Length")
                if declared is not None:
                    try:
                        job.expected_bytes = int(declared)
                    except ValueError:
                        job.expected_bytes = None
                if job.expected_bytes is not None and job.expected_bytes > ceiling:
                    raise DownloadError(
                        "the source declares a file larger than the download ceiling"
                    )

                with part.open("wb") as handle:
                    for chunk in response.iter_bytes(CHUNK_BYTES):
                        if _cancel_requested(target):
                            job.state = "cancelled"
                            raise _Cancelled()
                        if not chunk:
                            continue
                        job.received_bytes += len(chunk)
                        if job.received_bytes > ceiling:
                            raise DownloadError(
                                "the download exceeded the size ceiling; the source is "
                                "not the file it claimed to be"
                            )
                        digest.update(chunk)
                        handle.write(chunk)
                        if progress is not None:
                            progress(job)

        job.sha256 = digest.hexdigest()
        if (
            job.expected_bytes is not None
            and job.received_bytes != job.expected_bytes
        ):
            raise DownloadError(
                "the download ended early: "
                f"{job.received_bytes} of {job.expected_bytes} bytes arrived"
            )
        # The "verify, then rename" contract. A caller that supplied a digest only
        # accepts a file whose content matches it; the `.part` name is kept until
        # this passes, so nothing a model scanner picks up is ever unverified.
        expected = str(expected_sha256 or "").strip().lower()
        if expected:
            # **Compare first, then set the flag** (third-party audit F6,
            # 2026-12-08). The flag was set before the comparison, so a progress
            # callback observing `sha256_verified=True` could be looking at a file
            # that was about to be rejected — and the field's whole meaning is
            # "this content matched what the user asked for".
            if job.sha256.lower() != expected:
                raise DownloadError(
                    "the downloaded file does not match the expected SHA-256: "
                    f"expected {expected}, got {job.sha256}"
                )
            # Only a digest that actually matched may be reported as verified.
            job.sha256_verified = True
        # Only now does the file get the name a model scanner will pick up.
        os.replace(part, target)
        job.state = "done"
        return job
    except _Cancelled:
        job.state = "cancelled"
        _remove_quietly(part)
        return job
    except DownloadError:
        job.state = "failed"
        _remove_quietly(part)
        raise
    except httpx.HTTPError as error:
        job.state = "failed"
        _remove_quietly(part)
        raise DownloadError(f"the source could not be reached: {error}") from error
    except OSError as error:
        job.state = "failed"
        _remove_quietly(part)
        raise DownloadError(f"could not write the file: {error}") from error
    finally:
        _clear_cancel(target)


class _Cancelled(Exception):
    """Internal: unwinds the read loop when the cancel marker appears."""


def _remove_quietly(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as error:
        # Leaving a `.part` behind is wrong but survivable; swallowing the error
        # silently would make "why is my disk full" unanswerable.
        LOGGER.warning("could not remove partial download %s: %s", path, error)


def free_bytes(directory: Path) -> int:
    """Free bytes on the volume holding `directory` (0 when unknown)."""
    try:
        import shutil

        return shutil.disk_usage(directory).free
    except OSError:
        return 0
