"""Run a llama.cpp tool that ships beside the registered llama-server.

A package is a directory of tools, not only ``llama-server.exe``. This module is
the one way the launcher runs any of the others (today: ``llama-fit-params.exe``),
so a new tool cannot quietly become a new way to start a process.

The rules are the ones every other spawn channel follows (AGENTS §2.50, §2.63):

* the tool is picked from a closed table and its arguments are built here — a
  caller hands over a model path and two numbers, never an executable or a
  free-form argument list;
* argv is a list and no shell parses it;
* the child gets the environment the server itself is launched with, minus the
  launcher's ``LUNARSHROUD_*`` variables;
* the timeout kills the whole process tree, and output is capped in memory.

**None of this is inherited.** The tests that pin those rules for
``agent_commands``, ``mcp_client`` and ``tools_dir`` each name their own module and
nothing scans the tree for ``subprocess.Popen``. ``test_llama_tools.py`` pins them
for this one; adding a rule here means adding it there in the same change.

Why ``sanitized_child_env()`` and not ``minimal_child_env()``: the allow-list is
for programs a *model* chose, and its output goes back to the model. These tools
are the user's own build, chosen when the runtime was registered, and their output
goes to the page. The preview is only honest if the tool sees what the server will
see, and the allow-list drops variables such as ``VK_ICD_FILENAMES`` or
``HIP_VISIBLE_DEVICES`` that decide which devices exist at all.
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core import agent_commands, llama_package, server_probe

LOGGER = logging.getLogger(__name__)

MAX_OUTPUT_BYTES = 256 * 1024
#: How much of the tool's stderr is quoted when it fails. These tools print a
#: handful of lines; anything longer is noise around the one line that matters.
MAX_ERROR_EXCERPT = 600


class LlamaToolError(RuntimeError):
    """A tool could not be run, or did not answer with something usable."""


@dataclass(frozen=True)
class ToolSpec:
    """One tool: the file it lives in, and how long it may take."""

    executable: str
    timeout: float


#: The closed table. A tool that is not here cannot be started through this module.
TOOLS: dict[str, ToolSpec] = {
    # Reading a large GGUF's metadata from a cold disk and initialising a GPU
    # backend are both slow the first time; a warm run takes well under a second.
    "fit-params": ToolSpec("llama-fit-params.exe", timeout=90.0),
}

#: ``-c <n> -ngl <n>`` and, only when the fit needed them, ``-ts a,b`` and
#: ``-ot "pattern=CPU,..."`` — the order and spelling of
#: ``tools/fit-params/fit-params.cpp``.
_FITTED_LINE = re.compile(
    r'^\s*-c\s+(\d+)\s+-ngl\s+(-?\d+)' r'(?:\s+-ts\s+([\d.,]+))?' r'(?:\s+-ot\s+"(.*)")?\s*$'
)
#: ``<device> <model MiB> <context MiB> <compute MiB>``, then one ``Host`` row
#: (``common_fit_print`` in ``common/fit.cpp``).
_MEMORY_ROW = re.compile(r"^(\S+)\s+(\d+)\s+(\d+)\s+(\d+)$")
_FIT_TARGET = re.compile(r"^\d+(?:,\d+)*$")


@dataclass(frozen=True)
class ToolResult:
    exit_code: int
    stdout: str
    stderr: str


def tool_path(server_path: str | Path, name: str) -> Path:
    """Where a named tool of the build that owns ``server_path`` lives.

    The tool is always the one **beside the server**: a preview produced by a
    different build than the one that launches would describe a different engine.
    """
    spec = TOOLS.get(name)
    if spec is None:
        raise LlamaToolError(f"unknown llama.cpp tool: {name}")
    exe = Path(str(server_path or "")).expanduser()
    if not str(server_path or "").strip():
        raise LlamaToolError("no llama-server is configured")
    if not exe.is_absolute():
        raise LlamaToolError(f"the llama-server path must be absolute: {server_path}")
    return exe.resolve().parent / spec.executable


def _run(exe: Path, argv: list[str], *, timeout: float) -> ToolResult:
    """Start one tool and collect its output. Raises :class:`LlamaToolError`."""
    # Windows routes `.bat` / `.cmd` through cmd.exe, which expands `%1` in argv.
    # The table only names `.exe` files; this keeps that true if it ever stops.
    agent_commands.assert_executable_image(exe, error=LlamaToolError)
    if not exe.is_file():
        raise LlamaToolError(f"{exe.name} is not part of this build")
    try:
        process = subprocess.Popen(  # noqa: S603 - a fixed tool from the user's own build
            [str(exe), *argv],
            cwd=str(exe.parent),
            env=server_probe.sanitized_child_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
    except OSError as error:
        raise LlamaToolError(f"could not start {exe.name}: {error}") from error

    # Bounded readers on their own threads: a tool that never stops printing must
    # not grow the backend's memory, and a grandchild holding the pipe must not be
    # able to pin this thread. Same discipline as `tools_dir.execute_pack_tool`.
    out_reader = agent_commands._BoundedReader(  # noqa: SLF001 - one implementation of the budget
        process.stdout, MAX_OUTPUT_BYTES
    )
    err_reader = agent_commands._BoundedReader(  # noqa: SLF001
        process.stderr, MAX_OUTPUT_BYTES
    )
    out_reader.start()
    err_reader.start()
    timed_out = False
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        server_probe._terminate_probe_tree(process)
        try:
            process.wait(timeout=5)
        except (subprocess.TimeoutExpired, OSError):
            pass
    out_reader.join(timeout=5)
    err_reader.join(timeout=5)
    for reader, stream in ((out_reader, process.stdout), (err_reader, process.stderr)):
        # A live reader owns its pipe's lock; closing from here would wait forever.
        if stream is not None and not reader.is_alive():
            try:
                stream.close()
            except OSError:
                pass
    stdout_bytes, out_truncated = out_reader.snapshot()
    stderr_bytes, err_truncated = err_reader.snapshot()
    stdout = stdout_bytes.decode("utf-8", errors="replace")
    stderr = stderr_bytes.decode("utf-8", errors="replace")

    if timed_out:
        raise LlamaToolError(f"{exe.name} did not finish within {timeout:.0f} seconds")
    if out_truncated or err_truncated:
        # What is left after truncation is half a line of arguments. Parsing it
        # would turn a cap into a wrong answer.
        raise LlamaToolError(f"{exe.name} produced more than {MAX_OUTPUT_BYTES} bytes of output")
    if process.returncode != 0:
        excerpt = stderr.strip()[-MAX_ERROR_EXCERPT:] or stdout.strip()[-MAX_ERROR_EXCERPT:]
        raise LlamaToolError(
            f"{exe.name} exited with code {process.returncode}: {excerpt or 'no output'}"
        )
    return ToolResult(exit_code=0, stdout=stdout, stderr=stderr)


def parse_fitted_arguments(stdout: str) -> dict[str, Any]:
    """The launch arguments the engine would choose, read from the tool's last line.

    ``expressible_in_editor`` is the point of the whole field: the editor has no
    control for ``-ts`` or ``-ot``, and writing back only ``-c`` / ``-ngl`` from a
    fit that needed them produces a configuration that does not start. Pinning the
    layer count stops ``--fit`` from adjusting it, which is exactly how the
    overrides were going to make room.
    """
    lines = [line for line in stdout.splitlines() if line.strip()]
    if not lines:
        raise LlamaToolError("llama-fit-params printed nothing")
    match = _FITTED_LINE.match(lines[-1])
    if match is None:
        raise LlamaToolError(
            f"llama-fit-params printed an unexpected line: {lines[-1].strip()[:200]}"
        )
    n_ctx, n_gpu_layers, tensor_split, overrides = match.groups()
    return {
        "n_ctx": int(n_ctx),
        "n_gpu_layers": int(n_gpu_layers),
        "tensor_split": [int(item) for item in tensor_split.split(",")] if tensor_split else None,
        "tensor_overrides": overrides or None,
        "expressible_in_editor": tensor_split is None and overrides is None,
    }


def parse_memory_report(stdout: str) -> list[dict[str, int | str]]:
    rows: list[dict[str, int | str]] = []
    for line in stdout.splitlines():
        match = _MEMORY_ROW.match(line.strip())
        if match is not None:
            rows.append(
                {
                    "name": match.group(1),
                    "model_mib": int(match.group(2)),
                    "context_mib": int(match.group(3)),
                    "compute_mib": int(match.group(4)),
                }
            )
    if not rows:
        raise LlamaToolError("llama-fit-params printed no memory table")
    return rows


def _validated_model(model: Any) -> Path:
    text = str(model or "").strip()
    path = Path(text).expanduser()
    if not text or not path.is_absolute() or not path.is_file():
        # The path is never echoed back in full for a non-file: what the user typed
        # is shown by the field it was typed into.
        raise ValueError("the model must be an existing file, given as an absolute path")
    return path


def _fit_knobs(fit_target: Any, fit_ctx: Any) -> list[str]:
    """The two `--fit` settings, each checked against what it claims to be.

    They are placed into a fixed slot of an argv list, so a hostile string cannot
    become a second argument. The checks still matter: a value that is not a
    number here is a bug in the page, and the tool's own error for it is harder to
    read than this one.
    """
    argv: list[str] = []
    if fit_target not in (None, ""):
        if not isinstance(fit_target, str) or not _FIT_TARGET.match(fit_target):
            raise ValueError("fit_target must be a comma-separated list of MiB values")
        argv += ["-fitt", fit_target]
    if fit_ctx is not None:
        if isinstance(fit_ctx, bool) or not isinstance(fit_ctx, int) or not 0 <= fit_ctx <= 1_048_576:
            raise ValueError("fit_ctx must be a non-negative integer")
        argv += ["-fitc", str(fit_ctx)]
    return argv


def preview_fit(
    server_path: str | Path,
    *,
    model: str,
    fit_target: str = "",
    fit_ctx: int | None = None,
) -> dict[str, Any]:
    """Ask the engine what ``--fit`` would choose for ``model`` on this machine, now.

    Nothing is pinned when the tool is asked. Passing the form's current ``-c`` or
    ``-ngl`` would make the answer "whatever was passed", because ``--fit`` only
    adjusts arguments that were left unset. The answer is therefore what a launch
    with ``ctx_size = 0`` would get — and writing it back into the form turns that
    into explicit values, which stop depending on how much memory happened to be
    free.

    Two states are kept apart from a plain answer. ``devices_missing``: the build
    ships a GPU backend but the tool saw only the host, so the numbers describe a
    CPU-only launch and not this machine. ``expressible_in_editor`` false: the fit
    needed ``-ts`` or ``-ot``, which the editor has no control for.
    """
    model_path = _validated_model(model)
    exe = tool_path(server_path, "fit-params")
    knobs = _fit_knobs(fit_target, fit_ctx)

    spec = TOOLS["fit-params"]
    fitted = parse_fitted_arguments(
        _run(exe, ["--model", str(model_path), *knobs], timeout=spec.timeout).stdout
    )
    # Measured for the configuration that would actually launch, not for the
    # engine's starting point.
    devices = parse_memory_report(
        _run(
            exe,
            [
                "--fit-print", "on",
                "--model", str(model_path),
                "-c", str(fitted["n_ctx"]),
                "-ngl", str(fitted["n_gpu_layers"]),
                *knobs,
            ],
            timeout=spec.timeout,
        ).stdout
    )

    gpu_visible = any(row["name"] != "Host" for row in devices)
    build_has_gpu = any(
        (exe.parent / name).is_file() for name in llama_package._BACKEND_LIBS  # noqa: SLF001
    )
    return {
        "model": str(model_path),
        "n_ctx": fitted["n_ctx"],
        "n_gpu_layers": fitted["n_gpu_layers"],
        "tensor_split": fitted["tensor_split"],
        "tensor_overrides": fitted["tensor_overrides"],
        "expressible_in_editor": fitted["expressible_in_editor"],
        "devices": devices,
        "gpu_visible": gpu_visible,
        "build_has_gpu_backend": build_has_gpu,
        "devices_missing": build_has_gpu and not gpu_visible,
    }
