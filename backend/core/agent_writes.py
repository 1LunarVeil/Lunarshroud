"""Workspace file tools for the agent workbench: write and exact-match edit.

Both tools resolve their target through `chat_tools.resolve_inside`, which
resolves symlinks and junctions before comparing against the authorized root — a
string-prefix comparison is bypassed by a single ``link -> C:\\Users``.

Writes go through a sibling temp file plus `os.replace`, which is atomic on the
same volume. A partial write is worse than no write: the next read sees a
truncated body, and a model that reads it back will "repair" the truncation with
invented content.

`create_directory` / `move_path` follow the same discipline, with one extra rule
for `move_path`: **both** endpoints go through the sandbox. A move is a write at
the destination and a delete at the source, so "the source is inside and the
destination is a relative name" would be two chances to leave the root — each
endpoint is resolved against the real filesystem (symlinks expanded) and only an
in-root real path is accepted.
"""
from __future__ import annotations

import os
import secrets
import shutil
from pathlib import Path
from typing import Any

from core import chat_tools

# A write larger than this is almost certainly a mistake (a model dumping a file
# into the workspace). Raising it must be deliberate, not silent.
MAX_WRITE_BYTES = 1_000_000

# Target extensions that turn "write a text file" into "stage something executable".
#
# Writing a `.ps1` or `.bat` into the authorized folder is not itself an escape — but it
# is persistence: the model can plant a script the user later double-clicks, and the
# approval card that said "write 900 bytes to notes.txt" would look identical. Risk is a
# *signal* for the human, so the grade has to reflect what the new file enables.
# Measured during the 2026-11-23 audit: every write showed risk `write` regardless of
# target, so a staged launcher looked exactly like a README edit.
# Note: `.py` / `.pyw` are source text, not double-clickable shell/binary targets;
# writing or editing a Python module in the workspace is an ordinary `write` and
# running it through an interpreter is graded separately by `command_risk`.
RISKY_WRITE_SUFFIXES = frozenset({
    ".ps1", ".psm1", ".psd1", ".bat", ".cmd", ".com", ".pif", ".scr", ".vbs", ".vbe",
    ".js", ".jse", ".mjs", ".wsf", ".wsh", ".hta", ".reg", ".inf", ".msi", ".msp",
    ".exe", ".dll", ".cpl", ".jar", ".sh", ".lnk", ".url", ".application",
})


def windows_effective_name(name: Any) -> str:
    """The file name Windows actually creates for a requested one.

    Windows silently strips **trailing dots and spaces** from the last path
    component: `evil.bat.` is created as `evil.bat`. That matters because risk is
    decided from the *requested* string. Measured 2026-11-27:
    `target_risk("evil.bat.")` returned `write` while
    `write_file({"path": "evil.bat."})` really created an executable `.bat` — so at
    the `delegate` level staging a script produced **zero approval prompts**.

    Only the last component is normalized: `dir. /evil.bat.` keeps the directory's
    dot. A name that is nothing but dots/spaces is returned unchanged, because the
    OS refuses it and an empty string would read as benign.
    """
    text = "" if name is None else str(name)
    head, sep, last = text.replace("\\", "/").rpartition("/")
    stripped = last.rstrip(" .")
    effective = stripped if stripped else last
    return effective


def target_risk(path: Any) -> str:
    """``high`` when the write target is something that can be executed later.

    Uses the **effective** name rather than the requested one: a trailing dot made
    `evil.bat.` look extension-less while Windows created `evil.bat`.
    """
    suffix = Path(windows_effective_name(path)).suffix.lower()
    return "high" if suffix in RISKY_WRITE_SUFFIXES else "write"


class AgentToolError(Exception):
    """A tool call that cannot be executed; the message is fed back to the model."""


def _authorized_root(root: Any) -> Path:
    try:
        return chat_tools._normalize_root(root)  # noqa: SLF001 - one implementation
    except chat_tools.ToolError as error:
        raise AgentToolError(str(error)) from error


def _resolve_target(root: Path, candidate: Any) -> Path:
    try:
        return chat_tools.resolve_inside(root, candidate)
    except chat_tools.ToolError as error:
        raise AgentToolError(str(error)) from error


def _display_path(root: Path, path: Path) -> str:
    try:
        relative = path.relative_to(root)
    except ValueError as error:
        raise AgentToolError("path escaped the authorized root") from error
    return str(relative).replace("\\", "/")


def _write_atomic(target: Path, payload: bytes) -> None:
    """Write via an exclusively-created sibling temp file, then replace.

    **Two defects lived here, both measured during the 2026-11-23 audit.**

    The temp name was predictable (``.<name>.agent-tmp``), and `write_bytes` follows an
    existing symlink at that path. Pre-creating that name as a symlink to a file outside
    the root meant an approved `write_file("notes.txt")` — whose approval card showed only
    the in-root path — wrote through to the outside file. `os.replace` then moved the link
    into place.

    The fix is `O_CREAT | O_EXCL` with a random suffix: the open fails if the name already
    exists (so a planted symlink cannot be followed), and the randomness removes the
    ability to pre-create it at all. On Windows `O_EXCL` also refuses an existing symlink,
    which is the property this relies on.

    A second, related reason to avoid the predictable name: a concurrent caller writing the
    same target would clobber the first temp file and produce a truncated result.
    """
    directory = target.parent
    for _attempt in range(8):
        candidate = directory / ("." + target.name + "." + secrets.token_hex(8) + ".tmp")
        try:
            handle = os.open(
                candidate,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0),
                0o600,
            )
        except FileExistsError:
            continue
        except OSError as error:
            raise AgentToolError("could not create a temporary file: " + str(error)) from error
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(candidate, target)
            return
        except OSError as error:
            candidate.unlink(missing_ok=True)
            raise AgentToolError("could not write file: " + str(error)) from error
    raise AgentToolError("could not create a temporary file after several attempts")


def write_file(root: Any, path: Any, content: Any) -> dict[str, Any]:
    """Create or replace one file inside the authorized root.

    Returns a summary rather than the new content: the model already knows what it
    wrote, and echoing a large file back into the transcript wastes context.
    """
    base = _authorized_root(root)
    target = _resolve_target(base, path)

    if not isinstance(content, str):
        raise AgentToolError("content must be a string")
    encoded = content.encode("utf-8")
    if len(encoded) > MAX_WRITE_BYTES:
        raise AgentToolError(f"content is {len(encoded)} bytes; the limit is {MAX_WRITE_BYTES}")
    if target.exists() and target.is_dir():
        raise AgentToolError("target is a directory")

    existed = target.exists()
    previous_size = target.stat().st_size if existed and target.is_file() else 0

    # Create parents inside the root only. The target is already proven inside; a
    # parent walk must not climb out through a symlinked directory.
    resolved_parent = target.parent.resolve(strict=False)
    if resolved_parent != base and not resolved_parent.is_relative_to(base):
        raise AgentToolError("parent directory escaped the authorized root")
    resolved_parent.mkdir(parents=True, exist_ok=True)

    _write_atomic(target, encoded)
    return {
        "tool": "write_file",
        "path": _display_path(base, target),
        "created": not existed,
        "bytes": len(encoded),
        "previous_bytes": previous_size,
    }


def edit_file(
    root: Any,
    path: Any,
    old_text: Any,
    new_text: Any,
    replace_all: bool = False,
) -> dict[str, Any]:
    """Replace an exact substring in one existing file.

    Exact-match only — no regular expressions, no fuzzy matching. A model that
    guesses at formatting produces a "successful" edit of the wrong region, and the
    user approves a change they cannot predict. If the text is not found, the call
    fails and the model must read the file again.
    """
    base = _authorized_root(root)
    target = _resolve_target(base, path)

    if not target.is_file():
        raise AgentToolError("file does not exist")
    # A hard link inside the root points at a file outside it, and `resolve()`
    # cannot see that — the link is a real directory entry with a real inode
    # elsewhere. `read_file` and the search tools already refuse `st_nlink > 1`;
    # `edit_file` did not, so it would read the outside file to test the
    # exact-match. Measured 2026-11-27: `os.link(outside_secret, root/linked.txt)`
    # then `edit_file(root, "linked.txt", "TOPSECRET", "X")` succeeded, proving the
    # outside file's contents byte-for-byte.
    #
    # The write itself is safe (`_write_atomic` replaces the name and breaks the
    # link), so this closes an *information* leak, not a write-through.
    chat_tools.assert_single_link(base, target)
    if not isinstance(old_text, str) or not isinstance(new_text, str):
        raise AgentToolError("old_text and new_text must be strings")
    if not old_text:
        raise AgentToolError("old_text must not be empty")

    # Read and write **bytes** with an explicit UTF-8 decode, then re-encode.
    #
    # `read_text()` applies universal-newline translation, so a CRLF file came back with
    # LF and the write-back rewrote every line ending in the file. A one-line edit then
    # showed up as a whole-file diff, and for `.bat`/`.ps1` it changes semantics
    # (AGENTS §2.8 is the same hazard in another form).
    #
    # The size cap matters too: writes are capped at 1 MB but reads were not, so an
    # `edit_file` on a multi-GB file allocated the whole text plus a full replacement.
    try:
        if target.stat().st_size > MAX_WRITE_BYTES:
            raise AgentToolError(
                "file is larger than the editable limit ("
                + str(MAX_WRITE_BYTES)
                + " bytes); write it whole instead of editing it"
            )
        raw = target.read_bytes()
        original = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise AgentToolError("could not read file: " + str(error)) from error
    # Fail closed on a mixed-ending file rather than silently normalizing it.
    if b"\r\n" in raw and b"\n" in raw.replace(b"\r\n", b""):
        raise AgentToolError(
            "file has mixed line endings; refusing to rewrite it. Normalize it first."
        )

    occurrences = original.count(old_text)
    if occurrences == 0:
        raise AgentToolError(
            "old_text was not found; read the file again and copy the exact text"
        )
    if occurrences > 1 and not replace_all:
        raise AgentToolError(
            f"old_text occurs {occurrences} times; pass replace_all to change every "
            "one, or include more surrounding text so the match is unique"
        )

    updated = (
        original.replace(old_text, new_text)
        if replace_all
        else original.replace(old_text, new_text, 1)
    )
    encoded = updated.encode("utf-8")
    if len(encoded) > MAX_WRITE_BYTES:
        raise AgentToolError(f"result is {len(encoded)} bytes; the limit is {MAX_WRITE_BYTES}")

    _write_atomic(target, encoded)
    return {
        "tool": "edit_file",
        "path": _display_path(base, target),
        "replacements": occurrences if replace_all else 1,
        "bytes": len(encoded),
    }


def create_directory(root: Any, path: Any) -> dict[str, Any]:
    """在授权根内创建目录（含必要的父目录）。

    已存在的**目录**不报错（幂等，``created: False``）；已存在的**文件**必须
    拒绝——`mkdir` 在 Windows 上会抛 `FileExistsError`，但报错原因必须可读，
    而不是让模型从 OSError 里猜。父目录由 ``mkdir(parents=True)`` 一次建齐；
    目标已经过 ``resolve_inside`` 证明在根内，所以新建的每一层都必然在根内。
    """
    base = _authorized_root(root)
    target = _resolve_target(base, path)
    if target.exists() and not target.is_dir():
        raise AgentToolError("a file already exists at that path")
    created = not target.is_dir()
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise AgentToolError("could not create directory: " + str(error)) from error
    return {
        "tool": "create_directory",
        "path": _display_path(base, target),
        "created": created,
    }


def _resolve_move_target(base: Path, candidate: Any, *, confined: bool) -> Path:
    """Resolve one move endpoint under the level's confinement rule."""
    if confined:
        return _resolve_target(base, candidate)
    raw = "" if candidate is None else str(candidate).strip()
    if not raw:
        raise AgentToolError("path must not be empty")
    verdict = chat_tools.path_verdict(base, raw, confined=False)
    if not verdict.get("ok"):
        reason = str(verdict.get("reason") or "rejected")
        if reason == "unc-path":
            raise AgentToolError("UNC paths are not allowed")
        raise AgentToolError("path " + reason)
    target = Path(str(verdict["path"]))
    if target == base:
        raise AgentToolError("path must name something inside the root, not the root itself")
    return target


def _display_move_path(base: Path, path: Path) -> str:
    """Relative for in-root targets; absolute for a `full` move outside the root."""
    try:
        return str(path.relative_to(base)).replace("\\", "/")
    except ValueError:
        return str(path)


def move_path(
    root: Any, source: Any, destination: Any, *, confined: bool = True
) -> dict[str, Any]:
    """移动/重命名一个文件或目录。

    三条拒绝规则，每条对应一种"看似成功实则出错"的移动：

    1. **源就是根**（或空串）——``resolve_inside`` 直接拒绝；移动整个授权根
       没有意义，而且会把它的解析基准一起搬走。
    2. **目标已存在**——一律拒绝，包括目录。`shutil.move` 对已存在的目录是
       "移进它的子目录"，对已存在的文件是"覆盖"：两种行为都不是审批卡上
       "移动到 X"这几个字能预知的。语义宁可死板也要可预测；覆盖应当显式地
       走 write_file。
    3. **任一端解析后落在根外**——两端都过 ``resolve_inside``（符号链接展开后
       比较真实路径）。``root/link -> outside`` 作为源或目标都会在这里被拒，
       不存在"用链接把内容搬出根"的通道。

    目标的父目录不存在时随 `mkdir(parents=True)` 建齐（与 write_file 的父目录
    纪律一致：目标已在根内，新建的父层必然也在根内）。

    ``confined=False``（`full` 档）与单路径工具一致：两端都可以在授权根之外，
    但仍经 ``path_verdict`` 解析真实路径并拒绝 UNC/网络共享；源不能是授权根本身，
    目标已存在仍拒绝覆盖。
    """
    base = _authorized_root(root)
    # resolve_inside（confined）拒绝空串与根自身：源为根（"."、"") 在这里就被挡下。
    source_path = _resolve_move_target(base, source, confined=confined)
    destination_path = _resolve_move_target(base, destination, confined=confined)
    if not source_path.exists():
        raise AgentToolError("source does not exist")
    if destination_path.exists():
        raise AgentToolError("destination already exists; refusing to overwrite")
    if destination_path == source_path:
        raise AgentToolError("source and destination are the same path")
    # 目标父目录必须在根内且可建。destination_path 已经过 resolve_inside，
    # 这里只是把"父目录不存在"变成一次显式创建而不是 shutil.move 的报错。
    try:
        destination_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source_path), str(destination_path))
    except OSError as error:
        raise AgentToolError("could not move path: " + str(error)) from error
    return {
        "tool": "move_path",
        "source": _display_move_path(base, source_path),
        "destination": _display_move_path(base, destination_path),
    }
