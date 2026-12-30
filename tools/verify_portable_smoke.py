"""Repeatable non-GUI smoke for an extracted portable package.

This deliberately avoids WebView2 remote debugging.  It verifies the archive
and executable hashes, extracts into an isolated temporary directory, launches
the packaged launcher with isolated APPDATA/LOCALAPPDATA/TEMP/TMP, waits for
its backend log line, checks the unauthenticated health response is 401, checks
the listening socket is loopback-only, closes the real main window with
WM_CLOSE, and verifies the launcher, backend and port are gone.

All machine-specific paths come from arguments.  The source contains no local
user, workspace or model paths.  GUI interaction/acceptance remains a manual or
CUA checklist; this script only records what can be checked mechanically.

Usage:
    python tools/verify_portable_smoke.py --zip <portable.zip> --output <dir>
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def validate_zip_entries(archive: zipfile.ZipFile) -> list[str]:
    names: list[str] = []
    for info in archive.infolist():
        raw = info.filename.replace("\\", "/")
        candidate = PurePosixPath(raw)
        if raw.startswith("/") or candidate.is_absolute() or ".." in candidate.parts:
            raise ValueError(f"unsafe archive entry: {info.filename!r}")
        if len(raw) >= 2 and raw[1] == ":":
            raise ValueError(f"drive-qualified archive entry: {info.filename!r}")
        names.append(info.filename)
    return names


def find_package_root(extracted: Path) -> Path:
    candidates = [
        marker.parent
        for marker in extracted.rglob("portable.txt")
        if (marker.parent / "LunarShroud.exe").is_file()
    ]
    if len(candidates) != 1:
        raise RuntimeError(f"expected exactly one portable root, found {len(candidates)}")
    return candidates[0]


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def tail_lines(path: Path, limit: int = 30) -> list[str]:
    return read_text(path).splitlines()[-limit:]


def collect_logs(profile: Path | None, package_root: Path | None) -> dict[str, list[str]]:
    """Collect launcher/backend logs from both the profile and package root."""
    launcher_parts: list[str] = []
    child_parts: list[str] = []
    if profile is not None:
        for log_path in profile.rglob("launcher.log"):
            launcher_parts.append(read_text(log_path))
        for log_path in profile.rglob("backend-child.log"):
            child_parts.append(read_text(log_path))
    if package_root is not None:
        for log_path in (package_root / "logs" / "launcher.log", package_root / "launcher.log"):
            if log_path.is_file():
                launcher_parts.append(read_text(log_path))
        child_path = package_root / "backend" / "backend-child.log"
        if child_path.is_file():
            child_parts.append(read_text(child_path))
    launcher_text = "\n".join(part for part in launcher_parts if part)
    child_text = "\n".join(part for part in child_parts if part)
    return {
        "launcher_boot": tail_lines(package_root / "launcher-boot.log") if package_root else [],
        "launcher": launcher_text.splitlines()[-30:],
        "backend_child": child_text.splitlines()[-30:],
        "backend": tail_lines(package_root / "data" / "logs" / "backend.log") if package_root else [],
    }


def wait_for_backend_ready(
    proc: subprocess.Popen[bytes],
    profile: Path,
    package_root: Path,
    timeout: float,
) -> tuple[int, int, Path, str]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"launcher exited early with code {proc.returncode}")
        candidates = list(profile.rglob("launcher.log"))
        fallback = package_root / "logs" / "launcher.log"
        if fallback.is_file():
            candidates.append(fallback)
        for log_path in candidates:
            text = read_text(log_path)
            match = re.search(r"backend ready pid=(\d+) port=(\d+)", text)
            if match:
                return int(match.group(1)), int(match.group(2)), log_path, text
            for line in reversed(text.splitlines()):
                if "error: backend start failed:" in line or "error: backend not ready within" in line:
                    raise RuntimeError(f"launcher reported startup error: {line}")
        time.sleep(0.2)
    raise RuntimeError(f"launcher.log did not report backend ready within {timeout}s")


def tcp_listeners_for_pid(pid: int) -> list[dict[str, Any]]:
    import psutil

    try:
        connections = psutil.Process(pid).net_connections(kind="tcp")
    except psutil.AccessDenied:
        connections = [
            item for item in psutil.net_connections(kind="tcp") if item.pid == pid
        ]
    return [
        {
            "address": getattr(item.laddr, "ip", None) or item.laddr[0],
            "port": getattr(item.laddr, "port", None) or item.laddr[1],
            "status": item.status,
        }
        for item in connections
        if item.status == psutil.CONN_LISTEN
    ]


def health_without_token(port: int) -> tuple[int, str]:
    url = f"http://127.0.0.1:{port}/api/system/health"
    try:
        with urllib.request.urlopen(url, timeout=5) as response:  # noqa: S310 - loopback only
            return int(response.status), response.read(4096).decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return int(error.code), error.read(4096).decode("utf-8", "replace")


def find_main_window(pid: int) -> int | None:
    if os.name != "nt":
        return None
    user32 = ctypes.windll.user32
    callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    found: list[int] = []

    def callback(hwnd: int, _lparam: int) -> bool:
        owner = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid:
            buffer = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, buffer, 512)
            if buffer.value == "LunarShroud":
                found.append(int(hwnd))
        return True

    user32.EnumWindows(callback_type(callback), 0)
    return found[0] if found else None


def close_window(hwnd: int) -> bool:
    if os.name != "nt":
        return False
    return bool(ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0))


def port_closed(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        return probe.connect_ex(("127.0.0.1", port)) != 0


def terminate_own_process_tree(proc: subprocess.Popen[bytes], backend_pid: int | None) -> None:
    import psutil

    if backend_pid:
        try:
            psutil.Process(backend_pid).kill()
        except psutil.Error:
            pass
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def run_smoke(args: argparse.Namespace) -> dict[str, Any]:
    import psutil

    zip_path = Path(args.zip).expanduser().resolve()
    if not zip_path.is_file():
        raise FileNotFoundError(f"zip not found: {zip_path}")
    output = Path(args.output).expanduser().resolve() if args.output else None
    if output is not None:
        output.mkdir(parents=True, exist_ok=True)
        workdir = Path(tempfile.mkdtemp(prefix="portable-smoke-", dir=str(output)))
    else:
        workdir = Path(tempfile.mkdtemp(prefix="lunarshroud-portable-smoke-"))
    summary: dict[str, Any] = {
        "ok": False,
        "started_at": datetime.now(UTC).isoformat(),
        "errors": [],
    }
    proc: subprocess.Popen[bytes] | None = None
    backend_pid: int | None = None
    port: int | None = None
    close_method = ""
    package_root: Path | None = None
    profile: Path | None = None
    try:
        summary["zip"] = {
            "path": str(zip_path),
            "bytes": zip_path.stat().st_size,
            "sha256": sha256_file(zip_path),
        }
        with zipfile.ZipFile(zip_path) as archive:
            names = validate_zip_entries(archive)
            summary["zip"]["entries"] = len(names)
            archive.extractall(workdir / "extract")
        package_root = find_package_root(workdir / "extract")
        launcher = package_root / "LunarShroud.exe"
        backend = package_root / "backend" / "backend.exe"
        summary["package"] = {
            "root_name": package_root.name,
            "launcher_bytes": launcher.stat().st_size,
            "launcher_sha256": sha256_file(launcher),
            "backend_bytes": backend.stat().st_size,
            "backend_sha256": sha256_file(backend),
            "portable_marker": (package_root / "portable.txt").is_file(),
        }
        if not summary["package"]["portable_marker"]:
            raise RuntimeError("portable.txt is missing")
        profile = workdir / "profile"
        appdata = profile / "AppData" / "Roaming"
        localappdata = profile / "AppData" / "Local"
        temp_dir = profile / "Temp"
        for path in (appdata, localappdata, temp_dir):
            path.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env.update(
            {
                "APPDATA": str(appdata),
                "LOCALAPPDATA": str(localappdata),
                "TEMP": str(temp_dir),
                "TMP": str(temp_dir),
            }
        )
        started = time.monotonic()
        proc = subprocess.Popen([str(launcher)], cwd=str(package_root), env=env)
        backend_pid, port, _, _ = wait_for_backend_ready(proc, profile, package_root, args.timeout)
        summary["startup"] = {
            "launcher_pid": proc.pid,
            "backend_pid": backend_pid,
            "port": port,
            "seconds": round(time.monotonic() - started, 3),
        }
        backend_proc = psutil.Process(backend_pid)
        summary["startup"]["backend_executable"] = backend_proc.exe()
        summary["startup"]["backend_parent_is_launcher"] = (
            backend_proc.ppid() == proc.pid
        )
        if backend_proc.ppid() != proc.pid:
            raise RuntimeError("backend is not a child of the packaged launcher")
        listeners = tcp_listeners_for_pid(backend_pid)
        summary["listeners"] = listeners
        if not listeners:
            raise RuntimeError("backend is not listening on a TCP socket")
        if any(item["port"] != port for item in listeners):
            raise RuntimeError(f"unexpected listener ports: {listeners}")
        if any(item["address"] not in {"127.0.0.1", "::1"} for item in listeners):
            raise RuntimeError(f"non-loopback listener: {listeners}")
        status, body = health_without_token(port)
        summary["health_without_token"] = {"status": status, "body": body}
        if status != 401:
            raise RuntimeError(f"unauthenticated health returned {status}, expected 401")

        # Let the Tauri setup append its post-ShowWindow visibility line.
        boot_path = package_root / "launcher-boot.log"
        boot_text = ""
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            boot_text = read_text(boot_path)
            if "visible_after=true" in boot_text:
                break
            time.sleep(0.2)
        summary["logs"] = collect_logs(profile, package_root)
        if "setup: main window created" not in boot_text or "visible_after=true" not in boot_text:
            raise RuntimeError("launcher-boot.log does not prove a visible main window")
        data_dir = package_root / "data"
        summary["data"] = {
            "path": str(data_dir),
            "under_package": data_dir.resolve().is_relative_to(package_root.resolve()),
            "files": sorted(item.name for item in data_dir.iterdir())
            if data_dir.is_dir()
            else [],
        }
        if not summary["data"]["under_package"] or "config.json" not in summary["data"]["files"]:
            raise RuntimeError("portable data was not created next to portable.txt")
        if "Traceback" in "\n".join(summary["logs"]["backend_child"]):
            raise RuntimeError("backend-child.log contains a traceback")

        hwnd = find_main_window(proc.pid)
        summary["window"] = {"hwnd": hwnd}
        if hwnd is None:
            raise RuntimeError("main LunarShroud window was not found")
        closed_at = time.monotonic()
        if not close_window(hwnd):
            raise RuntimeError("WM_CLOSE could not be posted")
        close_method = "wm_close"
        deadline = time.monotonic() + args.close_timeout
        while time.monotonic() < deadline:
            if proc.poll() is not None and not psutil.pid_exists(backend_pid):
                break
            time.sleep(0.2)
        summary["close"] = {
            "method": close_method,
            "launcher_exited": proc.poll() is not None,
            "launcher_exit_code": proc.poll(),
            "backend_gone": not psutil.pid_exists(backend_pid),
            "port_released": port_closed(port),
            "seconds": round(time.monotonic() - closed_at, 3),
        }
        if not all(
            (
                summary["close"]["launcher_exited"],
                summary["close"]["backend_gone"],
                summary["close"]["port_released"],
            )
        ):
            raise RuntimeError(f"clean exit not confirmed: {summary['close']}")
        summary["ok"] = True
        return summary
    except Exception as error:  # noqa: BLE001 - summary must include the failure
        summary["errors"].append(f"{type(error).__name__}: {error}")
        if package_root is not None:
            # Startup failures used to report only "did not become ready"; the
            # launcher/backend logs are what actually say why (CI diagnostics).
            summary["logs"] = collect_logs(profile, package_root)
        summary["close"] = {"method": close_method or "none"}
        return summary
    finally:
        if proc is not None and (proc.poll() is None or (backend_pid and psutil.pid_exists(backend_pid))):
            terminate_own_process_tree(proc, backend_pid)
        if output is not None:
            log_dir = output / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            for log_path in workdir.rglob("*.log"):
                if log_path.name not in {
                    "launcher-boot.log",
                    "launcher.log",
                    "backend-child.log",
                    "backend.log",
                }:
                    continue
                try:
                    if log_path.stat().st_size <= 2_000_000:
                        target = log_dir / log_path.name
                        shutil.copy2(log_path, target)
                except OSError:
                    pass
        shutil.rmtree(workdir, ignore_errors=True)
        summary["cleanup"] = {"workdir_removed": not workdir.exists()}
        if output is not None:
            summary_path = output / "portable-smoke-summary.json"
            summary_path.write_text(
                json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            summary["summary_path"] = str(summary_path)


def main() -> int:
    # The summary includes Chinese backend log lines. On an English-locale
    # Windows console (cp1252) printing it raised UnicodeEncodeError *after*
    # the smoke had already run; escape unencodable characters instead.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip", required=True, help="portable zip to verify")
    parser.add_argument(
        "--output",
        help="directory for summary/logs (default: a temporary directory that is removed)",
    )
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--close-timeout", type=float, default=20.0)
    args = parser.parse_args()
    summary = run_smoke(args)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
