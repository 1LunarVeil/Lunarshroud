"""Command execution for the agent workbench.

The single most dangerous capability in the product: it runs a program the model chose,
on the user's machine. Six invariants bound the damage, and each is pinned by a test.

1. **No shell.** ``argv`` is a list handed to `Popen(..., shell=False)`.
2. **No batch scripts.** On Windows, `CreateProcess` on a ``.bat``/``.cmd`` image always
   goes through ``cmd.exe /c`` — ``shell=False`` does **not** prevent that, and
   `list2cmdline` quoting is not batch-safe. Measured during the 2026-11-23 audit: a
   ``.bat`` invoked with an argument containing a quote-and-ampersand sequence wrote a
   file outside the authorized root. Batch/``.cmd``/``.com`` targets are refused.
3. **No executable resolution from a writable directory.** `CreateProcess` resolves a
   bare name against the **calling process's** working directory first — not the child's
   ``cwd=``. Measured: an ``agentprobe.exe`` planted in the launcher directory ran in
   place of the intended program. Every ``argv[0]`` is resolved to an absolute path
   through `which_on_path` (which refuses relative ``PATH`` entries and never counts the
   CWD); a separator-bearing relative path is resolved against the **child** working
   directory inside the authorized root.
4. **A minimal environment.** The child gets an allow-list, not the user's whole
   environment. Measured: an inherited ``OPENAI_API_KEY`` reached the tool result and
   therefore the model.
5. **Bounded time and output.** Output is read incrementally and truncated while
   reading; a timeout or a cancellation kills the process tree.
6. **Fixed working directory inside the authorized root**, through the same sandbox as
   every other path.

Execution only happens after a human approves the call; that gate lives in
`agent_approvals.py`, not here.
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
import threading
import time
from ipaddress import ip_address
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from core import agent_kill, agent_writes, chat_tools
from core.agent_writes import AgentToolError
from core.server_probe import sanitized_child_env, which_on_path

if TYPE_CHECKING:
    from core.agent_artifacts import ArtifactWriter

LOGGER = logging.getLogger(__name__)

# Command output budget. The result is stored as a `tool` message, and
# `chat_store.MAX_CONTENT_CHARS` is 200,000 — this keeps a wide margin.
MAX_COMMAND_OUTPUT_BYTES = 64_000
# Wall-clock ceiling for one command.
MAX_COMMAND_SECONDS = 300

# Extensions Windows executes through an interpreter with shell semantics, or that are not
# programs at all. Refused: `shell=False` cannot make a batch file safe.
FORBIDDEN_EXECUTABLE_SUFFIXES = frozenset({".bat", ".cmd", ".com", ".pif", ".scr"})

# Executables whose *name* implies something irreversible or shell-like. They are not
# blocked — the user approves each call and sees the argv — but the approval card must show
# a high risk level so a quick click is an informed one. Interpreters are included because
# "run python" is "run arbitrary code".
HIGH_RISK_COMMANDS = frozenset({
    "rm", "rmdir", "del", "rd", "format", "mkfs", "dd", "shutdown", "reboot",
    "reg", "regedit", "takeown", "icacls", "cacls", "bcdedit", "diskpart",
    "powershell", "pwsh", "cmd", "wsl", "netsh", "schtasks", "sc", "wmic",
    "python", "python3", "pythonw", "py", "node", "deno", "bun", "perl", "ruby", "php",
    # LOLBins: signed Windows binaries that execute attacker-supplied code or
    # fetch remote payloads. Measured 2026-11-27 — every one of these classified
    # `normal`, so at the `delegate` level they ran with no approval prompt:
    #   wscript/mshta        run a script / an HTA (arbitrary code)
    #   rundll32/regsvr32    load a DLL export
    #   certutil/bitsadmin   download a file from a URL
    #   forfiles             spawn a command per matched file
    #   installutil          run .NET assembly code
    #   msbuild              run a task from a project file
    #   odbcconf             load a DLL
    #   cscript               the CLI twin of wscript
    #   hh                    opens a compiled help file (historic code exec)
    #   wmic is already listed; /FORMAT: can load a remote XSL, so the fragment
    #   check below covers the flag rather than the binary alone.
    "wscript", "cscript", "mshta", "rundll32", "regsvr32", "certutil", "bitsadmin",
    "forfiles", "installutil", "msbuild", "odbcconf", "hh", "pcalua", "cmdkey",
})

# Substrings that turn an otherwise ordinary command into a destructive one.
RISKY_FRAGMENTS = (
    "rm -rf", "rm -fr", "del /s", "del /f", "format ", "> /dev/sda",
    # `wmic ... /format:"http://…"` loads a remote XSL stylesheet.
    "/format:",
)

# Interpreter flags that take an inline program. Their presence escalates the risk level.
INLINE_PROGRAM_FLAGS = frozenset({"-c", "/c", "-e", "--eval", "-command", "-encodedcommand", "--exec"})

#: Package-manager subcommands that publish or mutate external state irreversibly
#: enough to stay high even though `npm test` is a routine development command.
NPM_HIGH_RISK_SUBCOMMANDS = frozenset({"publish", "unpublish", "deprecate"})

#: Test frameworks runnable via `python -m <module>` inside the authorized folder.
ROUTINE_PYTHON_TEST_MODULES = frozenset({"pytest", "unittest"})

#: Git subcommands that never mutate the repository, index, refs or remote.
#: Everything else (reset/clean/checkout/restore/push/rebase/commit/...) is high:
#: at `delegate` only `high` asks for approval, and a destructive git command must
#: not look like `git status`.
GIT_READ_ONLY_SUBCOMMANDS = frozenset({
    "status", "log", "diff", "show", "rev-parse", "rev-list", "ls-files",
    "ls-tree", "cat-file", "blame", "shortlog", "describe", "version",
})
_GIT_GLOBAL_VALUE_FLAGS = frozenset({
    "-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env",
    "--super-prefix",
})
_GIT_CONFIG_WRITE_FLAGS = frozenset({
    "--add", "--unset", "--unset-all", "--replace-all", "--rename-section",
    "--remove-section", "--edit", "-e",
})

#: `git grep` options that cannot execute a program. Anything outside this
#: allow-list (`-O<pager>`, `--open-files-in-pager`, `--ext-grep`, `--textconv`,
#: or an option we do not know) is high: git grep reads repository content, and
#: a few of its options hand that content to a program or pager.
_GIT_GREP_SAFE_FLAGS = frozenset({
    "-i", "-I", "-n", "-l", "-L", "-w", "-v", "-c", "-E", "-G", "-F", "-P",
    "-h", "-H", "-q", "-a", "-p", "-W", "-z",
    "--ignore-case", "--line-number", "--files-with-matches",
    "--files-without-match", "--word-regexp", "--invert-match", "--count",
    "--extended-regexp", "--basic-regexp", "--fixed-strings", "--perl-regexp",
    "--full-name", "--quiet", "--text", "--only-matching",
    "--show-function", "--function-context", "--column", "--heading",
    "--break", "--cached", "--untracked", "--no-exclude-standard",
    "--exclude-standard", "--recurse-submodules", "--no-recurse-submodules",
    "--and", "--or", "--not", "--all-match", "--color", "--no-color",
    "--null", "--no-textconv",
})
_GIT_GREP_VALUE_FLAGS = frozenset({
    "-e", "-f", "-A", "-B", "-C", "-m",
    "--regexp", "--file", "--after-context", "--before-context", "--context",
    "--max-count", "--max-depth", "--threads", "--exclude",
    "--exclude-from", "--exclude-per-directory",
})

#: Read-only subcommands for package managers. Installs/builds/run arbitrary
#: code from the network or project scripts, so they must prompt at `delegate`.
_PIP_READ_ONLY_SUBCOMMANDS = frozenset({"list", "show", "freeze", "check", "help"})
#: Only local inventory commands stay normal. `view/info/show/outdated/search`
#: contact the registry (external egress), and `version [<arg>]` runs lifecycle
#: scripts / mutates package.json, so both classes are high.
_NPM_READ_ONLY_SUBCOMMANDS = frozenset({"ls", "list", "help"})
_PACKAGE_MANAGER_OUTBOUND_OPTION_PREFIXES = (
    "--registry", "--proxy", "--https-proxy", "--http-proxy", "--cafile",
    "--fetch-", "--userconfig", "--globalconfig",
)

#: Flags allowed on a loopback-only `curl`/`wget` invocation. Any upload/write
#: method, output-to-file, redirect-follow or arbitrary option escalates to high.
_SAFE_CURL_FLAGS = frozenset({
    "-s", "--silent", "-S", "--show-error", "-f", "--fail", "-i", "--include",
    "-I", "--head", "-v", "--verbose", "--compressed",
})
_SAFE_CURL_VALUE_FLAGS = frozenset({
    "-m", "--max-time", "--connect-timeout",
})
_SAFE_WGET_FLAGS = frozenset({
    "-q", "--quiet", "-nv", "--no-verbose", "-S", "--server-response",
    "--spider", "-nc", "--no-clobber",
})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

# The only environment variables a child receives. Everything else is dropped: the
# launcher's environment may hold API keys and cloud credentials a model must not read,
# and a deny-list cannot enumerate them.
ENV_ALLOW_LIST = frozenset({
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMDATA",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "COMMONPROGRAMFILES",
    "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE",
    "PROCESSOR_IDENTIFIER",
    "PROCESSOR_LEVEL",
    "PROCESSOR_REVISION",
    "OS",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TERM",
    "PYTHONIOENCODING",
})


def minimal_child_env() -> dict[str, str]:
    """An allow-listed environment for a model-chosen program.

    `sanitized_child_env()` only removes ``LUNARSHROUD_*``, which protects the launcher's
    token but not the user's other secrets. Measured during the audit: with
    ``OPENAI_API_KEY`` in the launcher's environment, a model-requested
    ``python -c "print(os.environ)"`` returned it in the tool result, which is fed back to
    the model. An allow-list is the only bounded answer.
    """
    parent = sanitized_child_env()
    allowed: dict[str, str] = {}
    for key, value in parent.items():
        if key.upper() in ENV_ALLOW_LIST:
            allowed[key] = value
    allowed.setdefault("SYSTEMROOT", os.environ.get("SystemRoot", r"C:\Windows"))
    return allowed


def windows_long_name(name: str) -> str:
    """Expand an 8.3 short name to its long form; return the input on any failure.

    `CMD~1.EXE` and `cmd.exe` are the same program. Risk classification compares
    stems against `HIGH_RISK_COMMANDS`, so an unexpanded short name reads as
    `normal` — measured `command_risk(["CMD~1.EXE"]) == "normal"` while
    `command_risk(["cmd.exe"]) == "high"`.

    `GetLongPathNameW` only answers for a path that **exists**. A bare name like
    `CMD~1.EXE` is not a path on disk, so it comes back unchanged — measured on this
    machine, where 8.3 name generation is also disabled volume-wide. That makes the
    API the wrong tool alone: the approval card must be right *before* the program
    runs, and for a bare name there may be nothing to stat.

    So the expansion has two steps: resolve through the filesystem when the name is
    a real path, and otherwise match the 8.3 shape against the high-risk table.
    The second step is what makes a bare `CMD~1.EXE` classify `high`.
    """
    if not name:
        return name
    resolved = _get_long_path(name)
    if resolved != name:
        return resolved
    # `FOO~1.EXT` — the 8.3 form is `<prefix>~<n><extension>`. Expand it against the
    # known high-risk names: `CMD~1.EXE` matches `cmd`, `WINRM~1.CMD` matches
    # `winrm`, `POWERS~1.EXE` matches `powers`. The numeric tail is part of the
    # format, so it is stripped before the prefix comparison.
    candidate = Path(name.replace("\\", "/")).name
    short = _SHORT_NAME_RE.match(candidate)
    if short is None:
        return name
    prefix = short.group(1).lower()
    extension = (short.group(3) or "").lower()
    # **Shortest matching name wins.** `CMD~1.EXE` must expand to `cmd`, not to
    # `cmdkey` — both are in the table and both start with "cmd", and the first
    # iteration order of a frozenset is arbitrary. Sorted-by-length makes the choice
    # deterministic and picks the program the 8.3 prefix actually abbreviates (the
    # 8.3 form keeps the *start* of the name, so a longer name sharing the prefix is
    # a different program).
    candidates = sorted(
        (known for known in HIGH_RISK_COMMANDS if known.startswith(prefix)),
        key=len,
    )
    if candidates:
        # Rebuild a long-looking name so the caller's stem comparison finds it.
        return candidates[0] + ("." + extension if extension else "")
    return name


#: `CMD~1.EXE` → (`CMD`, `1`, `EXE`). Groups: prefix, numeric tail, extension.
#: The prefix is what identifies the program in 8.3 form; `~n` disambiguates
#: collisions inside one directory.
_SHORT_NAME_RE = re.compile(r"^([^~]+)~(\d+)(?:\.([^.]+))?$", re.IGNORECASE)


def _get_long_path(name: str) -> str:
    """`GetLongPathNameW`, or the input when the name is not a resolvable path."""
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        needed = kernel32.GetLongPathNameW(str(name), None, 0)
        if not needed:
            return name
        buffer = ctypes.create_unicode_buffer(int(needed) + 1)
        written = kernel32.GetLongPathNameW(str(name), buffer, len(buffer))
        if not written:
            return name
        return buffer.value or name
    except Exception:  # noqa: BLE001 - classification must never fail on this
        return name


def command_risk(argv: list[str], root: Any = None) -> str:
    """Classify a command for the approval card: ``high`` or ``normal``.

    Conservative on purpose: an interpreter flag or a script extension escalates,
    because "run arbitrary code" is what those mean. Not a safety guarantee — a
    signal that stops a destructive command from looking identical to a test runner.

    The name is normalized the way Windows normalizes it before comparison.
    Measured 2026-11-27: `["cmd.exe.", "/k", …]` classified `normal` (stem
    `cmd.exe`, no suffix) and therefore ran with **no approval prompt** at the
    `delegate` level, while Windows created and executed `cmd.exe`. Trailing dots
    and spaces are stripped from the last component by the OS, so they must be
    stripped here too.

    **`root` escalates a command that names an absolute path outside it.** Command
    arguments cannot be path-confined in general — a resolver like `which_on_path`
    returns System32 paths, so "no absolute programs" would block everything. But
    an argument that *is* an absolute path outside the authorized folder is exactly
    the case a human should see, so it grades `high` and therefore prompts at the
    `delegate` level. Measured 2026-11-27: at `auto`,
    `["C:\\Windows\\System32\\cmd.exe", "/c", "echo x > C:\\outside\\f"]` ran with no
    prompt at all; this does not stop that (see `docs/AGENT_WORKBENCH.md`, which
    states `auto` does not confine commands), but it does make `delegate` ask.
    """
    if not argv:
        return "normal"
    # `windows_effective_name` is the single definition of "what does this name
    # actually become"; sharing it with `target_risk` keeps the two classifications
    # from disagreeing about the same trick.
    normalized = agent_writes.windows_effective_name(argv[0]).lower()
    # **8.3 short names are expanded before classification** (audit follow-up,
    # 2026-11-30). `CMD~1.EXE` and `POWERS~1.EXE` are the same programs as
    # `cmd.exe` / `powershell.exe`, but their stems are not in
    # `HIGH_RISK_COMMANDS` — measured: `command_risk(["CMD~1.EXE"])` returned
    # `normal` while `command_risk(["cmd.exe"])` returned `high`. At the `delegate`
    # level that is a silent, unprompted shell.
    #
    # Note what this is *not*: the execution path already refuses a short name that
    # is not on PATH (`resolve_program` → `which_on_path`), and an absolute short
    # path resolves to the long one. This closes the **approval card**, which is the
    # layer a user actually reads.
    expanded = windows_long_name(normalized)
    executable = Path(expanded).name.lower()
    stem = executable.rsplit(".", 1)[0]
    if Path(expanded).suffix.lower() in FORBIDDEN_EXECUTABLE_SUFFIXES:
        return "high"
    joined = " ".join(argv).lower()
    for fragment in RISKY_FRAGMENTS:
        if fragment in joined:
            return "high"
    raw_args = [str(item) for item in argv[1:]]
    inline_hits = {
        item for item in raw_args if item.lower() in INLINE_PROGRAM_FLAGS
    }
    # `git -C <dir>` only changes directory. `git -c key=value` can execute a
    # program through config (`core.fsmonitor`, hooks, aliases), so it is NOT
    # exempt: `_git_risk` grades `-c` in git's global option position as high.
    # `-c` after the subcommand (e.g. `git log -c` combined diff) is read-only;
    # leave it to the git classifier instead of the generic interpreter check.
    if stem == "git":
        inline_hits = {
            item for item in inline_hits if item not in {"-C", "-c"}
        }
    if inline_hits:
        return "high"
    if root is not None and _names_a_path_outside(argv, root):
        return "high"

    # Routine development/test commands (e.g. `pytest`, `python -m pytest`,
    # `npm test`) are the everyday `delegate` loop inside the authorized folder:
    # they already passed the destructive-fragment, inline-code and outside-path
    # checks above. Arbitrary interpreter scripts (`python foo.py`, `py foo.py`)
    # and inline `-c` code are NOT in this set — those still run arbitrary code
    # and stay `high` so `delegate` asks for them explicitly.
    if _is_routine_test_command(argv, stem):
        return "normal"
    package_risk = _package_manager_risk(argv, stem)
    if package_risk is not None:
        return package_risk
    if stem == "git":
        return _git_risk(argv)
    if stem in {"curl", "wget"}:
        return _http_client_risk(argv, stem)
    if stem == "npm" and len(argv) > 1 and argv[1].lower() in NPM_HIGH_RISK_SUBCOMMANDS:
        return "high"
    if stem in HIGH_RISK_COMMANDS or executable in HIGH_RISK_COMMANDS:
        return "high"
    return "normal"


def _is_routine_test_command(argv: list[str], stem: str) -> bool:
    if stem == "pytest":
        return True
    if stem in {"python", "python3", "pythonw", "py"}:
        return (
            len(argv) >= 3
            and argv[1] == "-m"
            and argv[2] in ROUTINE_PYTHON_TEST_MODULES
        )
    if stem == "npm" and len(argv) >= 2:
        if argv[1] == "test":
            return True
        if argv[1] == "run" and len(argv) >= 3 and argv[2] in {"test", "test:unit", "test:ci"}:
            return True
    return False


def _git_subcommand(argv: list[str]) -> tuple[str, list[str]]:
    """Return ``(subcommand, trailing args)`` skipping git's global options."""
    index = 1
    while index < len(argv):
        token = str(argv[index])
        if token.startswith("-"):
            if token in _GIT_GLOBAL_VALUE_FLAGS:
                index += 2
            else:
                index += 1
            continue
        return token.lower(), [str(item) for item in argv[index + 1 :]]
    return "", []


def _git_branch_is_read_only(args: list[str]) -> bool:
    if not args:
        return True  # bare `git branch` lists local branches
    read_only_flags = {
        "-a", "--all", "-r", "--remotes", "-v", "-vv", "--verbose", "-l",
        "--list", "--show-current", "--contains", "--merged", "--no-merged",
        "--no-contains",
    }
    write_flags = {
        "-d", "-D", "-m", "-M", "-c", "-C", "--delete", "--move", "--copy",
        "--edit-description", "--set-upstream-to", "--unset-upstream",
    }
    if any(token in write_flags for token in args):
        return False
    if any(
        token in {"-l", "--list"}
        or token.startswith(
            (
                "--contains", "--merged", "--no-merged", "--no-contains",
                "--points-at", "--sort=", "--format=",
            )
        )
        for token in args
    ):
        # Listing filters (`--list pattern`, `--contains <commit>`) are read-only.
        return True
    for token in args:
        if token in read_only_flags:
            continue
        return False
    return True


def _git_grep_is_read_only(args: list[str]) -> bool:
    """True only for `git grep` with known, non-executing options."""
    index = 0
    while index < len(args):
        token = str(args[index])
        lowered = token.lower()
        if token == "--":
            return True
        if not token.startswith("-") or token == "-":
            index += 1
            continue
        if token in _GIT_GREP_VALUE_FLAGS or (
            token.startswith("--") and lowered in _GIT_GREP_VALUE_FLAGS
        ):
            index += 2
            continue
        if any(
            lowered.startswith(flag + "=")
            for flag in _GIT_GREP_VALUE_FLAGS
            if flag.startswith("--")
        ):
            index += 1
            continue
        if token in _GIT_GREP_SAFE_FLAGS or (
            token.startswith("--") and lowered in _GIT_GREP_SAFE_FLAGS
        ):
            index += 1
            continue
        if any(
            lowered.startswith(flag + "=")
            for flag in _GIT_GREP_SAFE_FLAGS
            if flag.startswith("--")
        ):
            index += 1
            continue
        # Attached short-option values: `-ePATTERN`, `-m5`, `-C2`, ...
        if len(token) > 2 and token[:2] in {"-e", "-f", "-A", "-B", "-C", "-m"}:
            index += 1
            continue
        return False
    return True


def _git_risk(argv: list[str]) -> str:
    """High for any git command that can mutate refs/worktree or use the network."""
    subcommand, args = _git_subcommand(argv)
    # Only global `-c` (before the subcommand) can inject config that executes
    # arbitrary programs (`git -c core.fsmonitor=calc.exe status`). The same
    # token after a subcommand is often a read-only flag (`git log -c`). Also
    # cover attached `-cname=value` and `--config-env`.
    index = 1
    while index < len(argv) and str(argv[index]).startswith("-"):
        token = str(argv[index])
        if token == "-c" or (
            token.startswith("-c") and not token.startswith("--")
        ):
            return "high"
        if token.lower().startswith("--config-env"):
            return "high"
        if token in _GIT_GLOBAL_VALUE_FLAGS:
            index += 2
        else:
            index += 1
    # `git log/diff --output=<file>` writes the result to an arbitrary file even
    # though the subcommand itself is read-only.
    if any(
        str(item).lower() in {"--output", "-o"}
        or str(item).lower().startswith("--output=")
        for item in argv[1:]
    ):
        return "high"
    # External diff/textconv drivers can execute configured programs even on
    # otherwise read-only subcommands.
    if any(
        str(item).lower() in {"--ext-diff", "--textconv"} for item in args
    ):
        return "high"
    if not subcommand:
        rest = [str(item).lower() for item in argv[1:]]
        if not rest or all(item in {"--version", "-v", "--help", "-h", "help"} for item in rest):
            return "normal"
        return "high"
    if subcommand in {"--version", "--help", "-v", "-h", "version", "help"}:
        return "normal"
    if subcommand == "grep":
        return "normal" if _git_grep_is_read_only(args) else "high"
    if subcommand in GIT_READ_ONLY_SUBCOMMANDS:
        return "normal"
    if subcommand == "branch":
        return "normal" if _git_branch_is_read_only(args) else "high"
    if subcommand == "remote":
        if not args or args[0].lower() in {"-v", "--verbose", "show", "get-url"}:
            return "normal"
        return "high"
    if subcommand == "tag":
        lowered = [item.lower() for item in args]
        if not lowered:
            return "normal"
        if any(item in {"-l", "--list"} for item in lowered):
            return "normal"
        if all(item.startswith("-") and not item.startswith("--create-reflog") for item in lowered):
            return "normal"
        return "high"
    if subcommand == "config":
        lowered = [item.lower() for item in args]
        if any(item in _GIT_CONFIG_WRITE_FLAGS for item in lowered):
            return "high"
        if any(item in {"-l", "--list"} or item.startswith("--get") for item in lowered):
            return "normal"
        positional = [item for item in lowered if not item.startswith("-")]
        # `git config key` reads; `git config key value` writes.
        return "normal" if len(positional) <= 1 else "high"
    if subcommand == "stash":
        return "normal" if args and args[0].lower() in {"list", "show"} else "high"
    if subcommand == "reflog":
        return "normal" if not args or args[0].lower() == "show" else "high"
    if subcommand == "worktree":
        return "normal" if args and args[0].lower() == "list" else "high"
    if subcommand == "submodule":
        return "normal" if args and args[0].lower() in {"status", "summary"} else "high"
    return "high"


def _package_manager_risk(argv: list[str], stem: str) -> str | None:
    """Classify install/exec style package managers; ``None`` if not one."""
    args = [str(item).lower() for item in argv[1:]]
    if stem in {"pip", "pip3", "pipx"}:
        subcommand = next((item for item in args if not item.startswith("-")), "")
        if not subcommand and any(item in {"--version", "-v", "-V", "help"} for item in args):
            return "normal"
        return "normal" if subcommand in _PIP_READ_ONLY_SUBCOMMANDS else "high"
    if stem == "uv":
        if not args or args[0] in {"--version", "-v", "help"}:
            return "normal"
        return "high"
    if stem == "npm":
        if not args or args[0] in {"--version", "-v"}:
            return "normal"
        if (
            args[0] in _NPM_READ_ONLY_SUBCOMMANDS
            and not _has_outbound_package_option(args)
        ):
            return "normal"
        return "high"
    if stem == "npx":
        return "high"
    if stem in {"yarn", "pnpm"}:
        if not args or args[0] in {"--version", "-v"}:
            return "normal"
        if (
            args[0] in {"list", "why"}
            and not _has_outbound_package_option(args)
        ):
            return "normal"
        return "high"
    return None


def _has_outbound_package_option(args: list[str]) -> bool:
    """Whether a package-manager invocation names a registry/proxy gateway."""
    return any(
        item.startswith(prefix)
        for item in args
        for prefix in _PACKAGE_MANAGER_OUTBOUND_OPTION_PREFIXES
    )


def _is_loopback_url(url: str) -> bool:
    text = url.strip()
    if not text or "\\" in text:
        return False
    candidate = text if "://" in text else "http://" + text
    try:
        parts = urlsplit(candidate)
    except ValueError:
        return False
    if parts.scheme.lower() not in {"http", "https"}:
        return False
    host = (parts.hostname or "").lower()
    if host in _LOOPBACK_HOSTS:
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def _http_client_risk(argv: list[str], stem: str) -> str:
    """curl/wget are high unless they are plain read-only loopback requests.

    At `delegate` a `normal` command runs without a card. Any outbound host,
    upload/body method (`-T`, `-d`, `-F`, `--post-data`), output file or
    redirect-following option can exfiltrate data / fetch remote payloads, so
    it must be `high`. A local `curl -s http://127.0.0.1:.../health` stays
    `normal` so local development checks are not over-escalated.
    """
    args = [str(item) for item in argv[1:]]
    safe_flags = _SAFE_CURL_FLAGS if stem == "curl" else _SAFE_WGET_FLAGS
    value_flags = _SAFE_CURL_VALUE_FLAGS if stem == "curl" else frozenset()
    urls: list[str] = []
    no_redirects = False
    index = 0
    while index < len(args):
        token = args[index]
        lowered = token.lower()
        if stem == "wget" and lowered.startswith("--max-redirect"):
            # wget follows redirects by default, so a loopback URL can still
            # be bounced to an external host. Only an explicit zero is safe.
            if lowered == "--max-redirect=0":
                no_redirects = True
                index += 1
                continue
            if lowered == "--max-redirect":
                if index + 1 < len(args) and str(args[index + 1]) == "0":
                    no_redirects = True
                    index += 2
                    continue
            return "high"
        if lowered in value_flags:
            index += 2
            continue
        if any(
            flag.startswith("--") and lowered.startswith(flag + "=")
            for flag in value_flags
        ):
            index += 1
            continue
        if token.startswith("-") and token != "-":
            if lowered in safe_flags:
                index += 1
                continue
            if (
                not lowered.startswith("--")
                and len(lowered) > 1
                and all("-" + char in safe_flags for char in lowered[1:])
            ):
                index += 1
                continue
            return "high"
        urls.append(token)
        index += 1
    if not urls:
        return "high"
    if stem == "wget" and not no_redirects:
        return "high"
    return "normal" if all(_is_loopback_url(url) for url in urls) else "high"


def _names_a_path_outside(argv: list[str], root: Any) -> bool:
    """Whether any argv element is an absolute path outside the authorized root.

    A *heuristic*, stated as such: argv elements are not typed, so an element is
    only treated as a path when it parses as absolute and exists. That keeps
    `--flag=/a/b` and version strings from being mistaken for files while still
    catching `C:\\Windows\\…` and `\\\\server\\share\\…`.

    UNC counts as outside regardless of `root` — a share is not the authorized
    folder under any permission level.
    """
    try:
        base = Path(str(root)).resolve(strict=False)
    except (OSError, RuntimeError):
        return False
    for item in argv:
        text = str(item).strip()
        if not text:
            continue
        if text.startswith(("\\\\", "//")):
            return True
        looks_absolute = Path(text).is_absolute() or (len(text) > 1 and text[1] == ":")
        if not looks_absolute:
            continue
        try:
            candidate = Path(text).resolve(strict=False)
        except (OSError, RuntimeError):
            continue
        try:
            candidate.relative_to(base)
        except ValueError:
            return True
    return False


def _workdir(root: Any, cwd: Any, *, confined: bool = True) -> Path:
    """Resolve the child's working directory.

    ``confined=False`` (the `full` level) must resolve **exactly** as
    `agent_preview._command_plan` does, or the approval card and the process
    disagree about where the command runs. Measured 2026-11-27:

    * preview of `cwd="sub"` at `full` named the *backend's* `…\\sub`, while this
      function returned `<root>\\sub`;
    * preview of `cwd="C:\\\\Windows"` at `full` was accepted, while this function
      refused it — so the card showed "ok" for a call that could not run.

    The unconfined branch mirrors the preview: a relative cwd is anchored to the
    authorized folder (still the meaningful base), an absolute one is taken as-is.
    """
    try:
        base = chat_tools._normalize_root(root)  # noqa: SLF001 - one sandbox
    except chat_tools.ToolError as error:
        raise AgentToolError(str(error)) from error

    if cwd is None or cwd == "":
        return base

    if not confined:
        text = str(cwd).strip()
        is_absolute = Path(text).is_absolute() or (len(text) > 1 and text[1] == ":")
        try:
            candidate = (
                Path(text).resolve(strict=False)
                if is_absolute
                else (base / text).resolve(strict=False)
            )
        except (OSError, RuntimeError) as error:
            raise AgentToolError(f"could not resolve cwd: {error}") from error
        if not candidate.is_dir():
            raise AgentToolError("cwd must be an existing directory")
        return candidate

    verdict = chat_tools.search_root_verdict(base, cwd)
    if not verdict.get("ok") or not verdict.get("path"):
        raise AgentToolError(str(verdict.get("reason") or "cwd rejected"))
    candidate = Path(str(verdict["path"]))
    if not candidate.is_dir():
        raise AgentToolError("cwd must be an existing directory inside the authorized root")
    return candidate


def assert_executable_image(path: Any, *, error: type[Exception] = AgentToolError) -> None:
    """Public wrapper: refuse an image Windows would route through an interpreter.

    **Why this exists as a public function** (2026-12-08 security audit): the guard
    below was private to `run_command`, so the two *other* spawn paths — MCP stdio
    servers (`mcp_client._resolve_command`) and tool packs
    (`tools_dir._resolve_command`) — accepted a `.bat` / `.cmd` launcher. Measured:
    a batch whose body only echoes `%1` created a file from a payload embedded in
    its **argument**, because `CreateProcess` hands `.bat` to `cmd.exe`, which
    expands `%1` / `%VAR%` in argv. That defeats the "the model cannot supply argv"
    property those channels rely on: the model supplies nothing, but the *user's
    configured* arguments become shell syntax.

    `error` lets each caller raise its own exception type so the message reaches
    the right surface (tool result vs registry validation error) without the three
    channels growing three different tables of forbidden suffixes.
    """
    try:
        _reject_forbidden_image(Path(str(path)))
    except AgentToolError as failure:
        raise error(str(failure)) from None


def _reject_forbidden_image(path: Path) -> None:
    """Refuse an image Windows would run through an interpreter.

    **Trailing dots and spaces are stripped by Windows before it resolves a name**
    (audit follow-up, 2026-11-30). `Path("probe2.exe.").suffix` is `""`, so a
    suffix-only check let `probe2.exe.` through — and measured on this machine,
    `subprocess.run(["<abs>/probe2.exe.", "/c", "echo ..."])` **launched it**
    (`returncode: 0`). The guard was reading a different name than Windows executes.

    `agent_writes.windows_effective_name()` already exists for exactly this ("what
    does this name actually become") and is what `command_risk` uses; sharing it keeps
    the two classifications from disagreeing about the same trick.

    The shebang branch below still uses the *original* path, because `is_file()` and
    `open()` must address the file that exists — with a trailing dot Windows resolves
    it, but Python's `stat` does not (measured: `Path("probe2.exe.").exists()` is
    `False`).
    """
    from core import agent_writes

    effective = agent_writes.windows_effective_name(path.name).lower()
    suffix = Path(effective).suffix
    if suffix in FORBIDDEN_EXECUTABLE_SUFFIXES:
        raise AgentToolError(
            "refusing to run "
            + path.name
            + ": batch and command scripts are executed through cmd.exe, so their "
            "arguments become shell syntax. Run the underlying program directly."
        )
    if suffix == "" and path.is_file():
        try:
            with path.open("rb") as handle:
                head = handle.read(2)
        except OSError:
            head = b""
        if head == b"#!":
            raise AgentToolError(
                "refusing to run a shebang script; invoke its interpreter with an absolute path"
            )


def resolve_program(
    name: str, workdir: Path, *, confined: bool = True, root: Path | None = None
) -> str:
    """Resolve ``argv[0]`` to an absolute path, or refuse.

    * **Absolute** — returned as-is unless ``confined`` **and** ``root`` are given,
      in which case it must sit inside ``root``.
    * **Relative with a separator** — resolved against the **child** working directory and
      re-validated against the root. Measured: ``..\\evil.exe`` resolved against the
      launcher's directory and escaped the root.
    * **Bare name** — through `which_on_path`, which refuses relative ``PATH`` entries and
      never counts the CWD (AGENTS §2.1). The resolved absolute path is **not**
      root-checked: System32 is outside any authorized folder and every system tool the
      launcher legitimately runs lives there.

    **Why ``confined`` is opt-in rather than always-on** (third-party audit 2.2,
    2026-12-08): the absolute branch used to ``return candidate`` at *every* level, so
    at `auto` the model could run `C:\\Windows\\System32\\cmd.exe` with no prompt and no
    confinement. But `request`/`delegate` are not the same problem — they show the full
    argv on an approval card, and running `python -c …` or a repo-local script outside
    the folder is a normal workflow the user explicitly approves. So the caller passes
    ``confined=True`` only for the level that does **not** ask (`auto`); see
    `run_command`'s call site. `full` never confines.
    """
    candidate = str(name).strip()
    if not candidate:
        raise AgentToolError("argv[0] must not be empty")
    # A network share is not "somewhere on this machine". Refused at every
    # permission level, including `full`, because reaching one is an outbound
    # connection rather than a local path (docs/OFFLINE.md). Measured
    # 2026-11-27: a UNC `argv[0]` was accepted and, at `delegate`/`auto`, ran with
    # no prompt.
    if candidate.startswith(("\\\\", "//")) or chat_tools.is_unc_spelling(candidate):
        raise AgentToolError(
            "UNC paths are not allowed; a network share is an outbound connection"
        )

    is_absolute = Path(candidate).is_absolute() or (len(candidate) > 1 and candidate[1] == ":")
    if is_absolute:
        if confined and root is not None:
            try:
                Path(candidate).resolve(strict=False).relative_to(root)
            except (ValueError, OSError, RuntimeError) as error:
                raise AgentToolError(
                    "the program is outside the authorized folder: "
                    + candidate
                    + ". At the `auto` level nothing asks, so only programs inside "
                    "the folder may run; use `request`/`delegate` to approve this "
                    "explicitly, or `full` to lift the restriction."
                ) from error
        _reject_forbidden_image(Path(candidate))
        return candidate

    if "/" in candidate or "\\" in candidate:
        joined = (workdir / candidate).resolve(strict=False)
        try:
            joined.relative_to(workdir.resolve())
        except ValueError as error:
            raise AgentToolError(
                "relative program path escapes the authorized folder: " + candidate
            ) from error
        _reject_forbidden_image(joined)
        return str(joined)

    resolved = which_on_path(candidate)
    if resolved is None:
        raise AgentToolError(
            "cannot run "
            + candidate
            + " by bare name: it is not on PATH. Pass an absolute path to the program."
        )
    _reject_forbidden_image(Path(resolved))
    return resolved


class _BoundedReader(threading.Thread):
    """Read a pipe to EOF, keeping at most ``limit`` bytes in memory.

    A separate thread because waiting for pipe EOF would let a grandchild that holds the
    handle pin the caller; reading incrementally means a command emitting gigabytes never
    allocates more than the budget.

    **本线程独占管道的关闭权**（与 process_manager._read_stdout、mcp_client._LineReader
    同一纪律）：``close()`` 要拿该文件的 IO 锁，而本线程在阻塞读时正握着它 ——
    调用线程去 close 会一直等到 EOF，而 EOF 恰恰永远不来（孙进程仍握着继承的管道），
    于是这一次工具调用连同它的工作线程一起挂死。EOF/被杀时由 finally 自己收尾。
    """

    def __init__(
        self,
        stream: Any,
        limit: int,
        *,
        artifact: ArtifactWriter | None = None,
        channel: str = "",
    ) -> None:
        super().__init__(daemon=True)
        self._stream = stream
        self._limit = limit
        self._data = bytearray()
        self._truncated = False
        self._lock = threading.Lock()
        self._artifact = artifact
        self._channel = channel

    def run(self) -> None:
        try:
            while True:
                chunk = self._stream.read(8192)
                if not chunk:
                    break
                # The full raw stream goes to the optional artifact writer before
                # the in-memory cap trims it; this does not enlarge `_data` or
                # change what the model sees.  A broken hook must never break
                # reading the command's pipes.
                artifact = self._artifact
                if artifact is not None:
                    try:
                        artifact.write(self._channel, chunk)
                    except Exception:
                        LOGGER.warning(
                            "artifact writer raised on channel %s; continuing without it",
                            self._channel,
                            exc_info=True,
                        )
                        self._artifact = None
                with self._lock:
                    room = self._limit - len(self._data)
                    if room > 0:
                        self._data.extend(chunk[:room])
                    if len(chunk) > room:
                        self._truncated = True
        except (OSError, ValueError):
            # The pipe was closed by a kill; expected.
            pass
        finally:
            # 只能由读线程关闭（见类文档）。关闭已关闭的流是 no-op，调用方据此
            # 判断"管道已被本线程收走"。
            try:
                self._stream.close()
            except (OSError, ValueError):
                pass

    def snapshot(self) -> tuple[bytes, bool]:
        with self._lock:
            return bytes(self._data), self._truncated


def run_command(
    root: Any,
    argv: Any,
    timeout_seconds: Any = None,
    cwd: Any = None,
    cancel: Any | None = None,
    *,
    deadline: float | None = None,
    confined: bool = True,
    program_confined: bool | None = None,
    artifact: ArtifactWriter | None = None,
) -> dict[str, Any]:
    """Run one program inside the authorized root, without a shell.

    ``program_confined`` governs the **executable** separately from ``confined``
    (which governs the working directory). It defaults to **False**: a direct
    `run_command` call is a caller that has decided to run this program, and the
    pre-existing contract was "an absolute program is used as-is". Only
    `agent_tools.run` passes True, and only for `auto` — the one level that shows
    the user no approval card (audit 2.2, 2026-12-08).

    ``argv`` must already be a list. Accepting a string and splitting it here would
    reintroduce the shell's quoting rules, and on Windows ``shlex`` also mangles the
    backslashes in paths.

    ``cancel`` is an optional flag with a ``tripped()`` method: a long command must stop
    when the run is cancelled, otherwise the run reports "cancelled" while the process
    keeps writing files.

    ``deadline`` is an absolute epoch timestamp from the owning agent run. The
    effective timeout is the smaller of the per-command budget and the time left
    in the run, so a 300 s command cannot silently carry a 900 s run to 1200 s.
    A deadline hit is still reported as ``timed_out`` and also carries
    ``deadline_exceeded`` so the batch can fail the run with its own reason.

    ``artifact`` is an optional streaming writer from
    ``core.agent_artifacts.create_writer``.  When supplied, every raw chunk read
    from stdout/stderr (before the 64,000-byte in-memory cap) is fed to
    ``writer.write(channel, chunk)`` in the reader threads.  Nothing about the
    returned result, timeout, cancellation or kill paths changes.  The caller
    owns finalisation: after this function returns, call ``writer.finish()``
    (or ``writer.discard()``); ``finish`` is idempotent.  ``None`` performs no
    artifact I/O at all.
    """
    if not isinstance(argv, list) or not argv:
        raise AgentToolError("argv must be a non-empty list of strings")
    if not all(isinstance(item, str) for item in argv):
        raise AgentToolError("every argv element must be a string")
    if any(not item for item in argv):
        raise AgentToolError("argv elements must not be empty")

    workdir = _workdir(root, cwd, confined=confined)
    # `root` is passed so the absolute-program check compares against the
    # authorized folder rather than merely resolving the name (audit 2.2). The
    # flag is separate from `confined` on purpose: an approved card may name a
    # program outside the folder, but `auto` shows no card at all.
    program_scope = False if program_confined is None else program_confined
    program = resolve_program(
        argv[0],
        workdir,
        confined=program_scope,
        root=chat_tools._normalize_root(root) if program_scope else None,
    )
    command = [program, *argv[1:]]

    budget = MAX_COMMAND_SECONDS
    if timeout_seconds is not None:
        try:
            requested = int(timeout_seconds)
        except (TypeError, ValueError) as error:
            raise AgentToolError("timeout_seconds must be an integer") from error
        if requested <= 0:
            raise AgentToolError("timeout_seconds must be positive")
        budget = min(requested, MAX_COMMAND_SECONDS)

    deadline_budget: float | None = None
    if deadline is not None:
        try:
            remaining = float(deadline) - time.time()
        except (TypeError, ValueError) as error:
            raise AgentToolError("deadline must be a number") from error
        if remaining <= 0:
            raise AgentToolError("the run exceeded its wall-clock budget")
        deadline_budget = remaining

    try:
        process = subprocess.Popen(  # noqa: S603 - argv list, shell=False, allow-listed env
            command,
            cwd=str(workdir),
            env=minimal_child_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError as error:
        raise AgentToolError("command not found: " + program) from error
    except OSError as error:
        raise AgentToolError("could not start command: " + str(error)) from error

    out_reader = _BoundedReader(
        process.stdout,
        MAX_COMMAND_OUTPUT_BYTES,
        artifact=artifact,
        channel="stdout",
    )
    err_reader = _BoundedReader(
        process.stderr,
        MAX_COMMAND_OUTPUT_BYTES,
        artifact=artifact,
        channel="stderr",
    )
    out_reader.start()
    err_reader.start()

    started = time.monotonic()
    timed_out = False
    deadline_exceeded = False
    was_cancelled = False
    while process.poll() is None:
        if cancel is not None and cancel.tripped():
            was_cancelled = True
            agent_kill.kill_process_tree(process.pid)
            break
        elapsed = time.monotonic() - started
        if deadline_budget is not None and elapsed >= deadline_budget:
            timed_out = True
            deadline_exceeded = True
            agent_kill.kill_process_tree(process.pid)
            break
        if elapsed > budget:
            timed_out = True
            agent_kill.kill_process_tree(process.pid)
            break
        time.sleep(0.05)

    # The loop above kills on timeout/cancel, so this wait is a formality in the
    # normal case. It used to be `timeout=10` with a second kill afterwards, which
    # meant a 1-second budget could return after 11 seconds — the budget was a
    # suggestion, not a bound. Keep it short: the process was already signalled.
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        agent_kill.kill_process_tree(process.pid)
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass

    out_reader.join(timeout=2)
    err_reader.join(timeout=2)
    stdout_bytes, out_truncated = out_reader.snapshot()
    stderr_bytes, err_truncated = err_reader.snapshot()

    # 只关闭"读线程已退出"的管道：读线程还活着说明 EOF 尚未到来（孙进程可能
    # 仍握着句柄），此时任何别的线程 close 都会与它互等 —— 那正是要避免的挂死。
    # 正常情况下 _BoundedReader 已在 finally 里关好，这里只兜底线程未能启动的情形。
    for reader, stream in ((out_reader, process.stdout), (err_reader, process.stderr)):
        if stream is not None and not reader.is_alive():
            try:
                stream.close()
            except OSError:
                pass

    stdout = stdout_bytes.decode("utf-8", "replace")
    stderr = stderr_bytes.decode("utf-8", "replace")
    if out_truncated:
        stdout += "\n[output truncated at " + str(MAX_COMMAND_OUTPUT_BYTES) + " bytes]"
    if err_truncated:
        stderr += "\n[output truncated at " + str(MAX_COMMAND_OUTPUT_BYTES) + " bytes]"

    return {
        "tool": "run_command",
        "argv": command,
        "cwd": str(workdir),
        "exit_code": None if (timed_out or was_cancelled) else process.returncode,
        "timed_out": timed_out,
        "deadline_exceeded": deadline_exceeded,
        "cancelled": was_cancelled,
        "stdout": stdout,
        "stderr": stderr,
        "truncated": out_truncated or err_truncated,
    }
