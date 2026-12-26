"""Running a llama.cpp tool that ships beside the registered llama-server.

**No existing gate covers this module.** The tests that pin the spawn rules for
``agent_commands``, ``mcp_client`` and ``tools_dir`` each name their own module,
and nothing scans the tree for ``subprocess.Popen``, so nothing would notice a
fourth channel that forgot the rules. They are therefore pinned here, for this
module:

* the tool is chosen from a closed table and its arguments are built in code —
  a caller supplies a model path and two numbers, never an executable or a
  free-form argument list;
* argv is a list and no shell parses it;
* the child gets the environment the server itself is launched with, minus the
  launcher's own ``LUNARSHROUD_*`` variables;
* the timeout kills the whole process tree, and output is capped in memory.

The parser fixtures are recorded from a real run (``llama-fit-params.exe`` of
build 13127 against a local Qwen3-TTS model on one CUDA device), not written from
memory of the source.
"""
from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from core import llama_tools, server_probe  # noqa: E402

# Recorded stdout of `llama-fit-params.exe --model <Qwen3-TTS-12Hz-1.7B-Base>` on a
# machine with one RTX 5060 Laptop GPU: the model's trained context fits, so the
# engine leaves the layer count to itself.
REAL_FITTED = "-c 32768 -ngl -1\n"
# Recorded stdout of the same tool with `--fit-print on`.
REAL_MEMORY_REPORT = "CUDA0 811 3584 647 \nHost 170 0 48 \n"
# The tool's own format when experts have to stay on the host (the shape printed by
# `tools/fit-params/fit-params.cpp`; patterns shortened).
REAL_FITTED_WITH_OVERRIDES = (
    "-c 4096 -ngl 48 "
    '-ot "blk\\.14\\.ffn_(up|down|gate)_(ch|)exps=CPU,blk\\.15\\.ffn_(up|down|gate)_(ch|)exps=CPU"\n'
)
REAL_FITTED_WITH_SPLIT = "-c 4096 -ngl 48 -ts 50,50\n"


class _FakeProcess:
    """Enough of ``subprocess.Popen`` for ``_run``; streams are real ``BytesIO`` so
    the bounded reader is exercised rather than replaced."""

    def __init__(self, *, stdout: bytes, stderr: bytes = b"", exit_code: int = 0, hang: bool = False):
        self.stdout = io.BytesIO(stdout)
        self.stderr = io.BytesIO(stderr)
        self.returncode = exit_code
        self.pid = 4242
        self.hang = hang
        self.wait_calls = 0

    def wait(self, timeout=None):
        if self.hang:
            self.wait_calls += 1
            raise subprocess.TimeoutExpired(cmd="llama-fit-params.exe", timeout=timeout or 0)
        return self.returncode


def _install(monkeypatch, process: _FakeProcess) -> dict:
    seen: dict = {}

    def fake_popen(argv, **kwargs):
        seen["argv"], seen["kwargs"] = argv, kwargs
        return process

    monkeypatch.setattr(llama_tools.subprocess, "Popen", fake_popen)
    return seen


@pytest.fixture
def build(tmp_path) -> Path:
    """A directory with the two files the preview needs."""
    directory = tmp_path / "bin"
    directory.mkdir()
    (directory / "llama-server.exe").write_bytes(b"x")
    (directory / "llama-fit-params.exe").write_bytes(b"x")
    return directory


@pytest.fixture
def model(tmp_path) -> Path:
    path = tmp_path / "model.gguf"
    path.write_bytes(b"GGUF")
    return path


# ========== 守卫：本模块不继承任何既有的 spawn 门禁 ==========


def test_the_tool_table_is_closed():
    assert set(llama_tools.TOOLS) == {"fit-params"}
    assert all(spec.executable.endswith(".exe") for spec in llama_tools.TOOLS.values())


def test_a_tool_this_executor_can_run_is_reported_as_wired():
    """执行器能跑的工具，集成包报告必须说"已接入"——两张表不能各说各话。"""
    from core import llama_package

    assert set(llama_tools.TOOLS) <= set(llama_package.WIRED_INTERFACES)


def test_an_unknown_tool_is_refused_before_anything_is_started(tmp_path, monkeypatch):
    def explode(argv, **kwargs):  # noqa: ARG001 - must not be called
        raise AssertionError("a refused tool must not reach Popen")

    monkeypatch.setattr(llama_tools.subprocess, "Popen", explode)

    with pytest.raises(llama_tools.LlamaToolError, match="unknown llama.cpp tool"):
        llama_tools.tool_path(str(tmp_path / "llama-server.exe"), "quantize")


def test_the_tool_is_taken_from_the_server_s_own_directory(build):
    tool = llama_tools.tool_path(str(build / "llama-server.exe"), "fit-params")

    assert tool == (build / "llama-fit-params.exe").resolve()


def test_a_relative_server_path_is_refused(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    with pytest.raises(llama_tools.LlamaToolError, match="absolute"):
        llama_tools.tool_path("llama-server.exe", "fit-params")


def test_the_child_gets_the_server_s_launch_environment(build, monkeypatch):
    """预演要看到的是引擎启动时看到的东西。

    所以环境必须与 llama-server 的启动环境同源（`sanitized_child_env`），而不是
    给模型选的程序用的允许清单 —— 那份清单会丢掉 `VK_ICD_FILENAMES`、
    `HIP_VISIBLE_DEVICES` 这类决定"看得到哪块 GPU"的变量，预演就和真实启动对不上。
    启动器自己的 `LUNARSHROUD_*`（含会话令牌）照例不继承。
    """
    seen = _install(monkeypatch, _FakeProcess(stdout=b"-c 4096 -ngl 99\n"))
    monkeypatch.setenv("LUNARSHROUD_SESSION_TOKEN", "t" * 64)

    llama_tools._run(build / "llama-fit-params.exe", ["--model", "m.gguf"], timeout=5)

    argv, kwargs = seen["argv"], seen["kwargs"]
    assert argv == [str(build / "llama-fit-params.exe"), "--model", "m.gguf"], "a list; no shell parses it"
    assert kwargs["shell"] is False
    assert kwargs["cwd"] == str(build), "the DLL search order stays on the package"
    assert kwargs["stdin"] == subprocess.DEVNULL
    env = kwargs["env"]
    assert not [key for key in env if key.upper().startswith("LUNARSHROUD_")], env
    assert set(env) == set(server_probe.sanitized_child_env()), "the server's own launch environment"
    assert env["PATH"] == os.environ["PATH"], "a CUDA Toolkit keeps cublas on PATH"
    if os.name == "nt":
        assert kwargs["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)


def test_a_script_launcher_is_refused_even_if_the_table_names_one(build, monkeypatch):
    """Windows hands `.bat` / `.cmd` to cmd.exe, which expands `%1` in argv."""
    (build / "llama-fit-params.cmd").write_bytes(b"@echo %1\r\n")
    monkeypatch.setattr(
        llama_tools, "TOOLS", {"fit-params": llama_tools.ToolSpec("llama-fit-params.cmd", 5.0)}
    )
    seen = _install(monkeypatch, _FakeProcess(stdout=b""))

    with pytest.raises(llama_tools.LlamaToolError):
        llama_tools._run(build / "llama-fit-params.cmd", [], timeout=5)

    assert seen == {}, "a refused image must not be started"


def test_a_missing_tool_is_named_not_crashed(build):
    (build / "llama-fit-params.exe").unlink()

    with pytest.raises(llama_tools.LlamaToolError, match="not part of this build"):
        llama_tools._run(build / "llama-fit-params.exe", [], timeout=5)


def test_a_hanging_tool_is_killed_with_its_whole_tree(build, monkeypatch):
    killed: list = []
    monkeypatch.setattr(
        llama_tools.server_probe, "_terminate_probe_tree", lambda process: killed.append(process)
    )
    process = _FakeProcess(stdout=b"", hang=True)
    _install(monkeypatch, process)

    with pytest.raises(llama_tools.LlamaToolError, match="did not finish within 5"):
        llama_tools._run(build / "llama-fit-params.exe", [], timeout=5)

    assert killed == [process]


def test_output_beyond_the_cap_is_an_error_not_a_half_answer(build, monkeypatch):
    """截断后剩下的是半行参数。宁可报错，也不解析半截输出。"""
    monkeypatch.setattr(llama_tools, "MAX_OUTPUT_BYTES", 64)
    _install(monkeypatch, _FakeProcess(stdout=b"x" * 5000))

    with pytest.raises(llama_tools.LlamaToolError, match="more than 64 bytes"):
        llama_tools._run(build / "llama-fit-params.exe", [], timeout=5)


def test_a_failed_tool_surfaces_its_own_error_output(build, monkeypatch):
    _install(
        monkeypatch,
        _FakeProcess(
            stdout=b"",
            stderr=b"error while handling argument \"--fit-ctx\": invalid value\n",
            exit_code=1,
        ),
    )

    with pytest.raises(llama_tools.LlamaToolError, match="invalid value"):
        llama_tools._run(build / "llama-fit-params.exe", [], timeout=5)


# ========== 解析：真实输出样本 ==========


@pytest.mark.parametrize(
    ("stdout", "expected"),
    [
        (
            REAL_FITTED,
            {
                "n_ctx": 32768,
                "n_gpu_layers": -1,
                "tensor_split": None,
                "tensor_overrides": None,
                "expressible_in_editor": True,
            },
        ),
        (
            REAL_FITTED_WITH_SPLIT,
            {
                "n_ctx": 4096,
                "n_gpu_layers": 48,
                "tensor_split": [50, 50],
                "tensor_overrides": None,
                "expressible_in_editor": False,
            },
        ),
        (
            REAL_FITTED_WITH_OVERRIDES,
            {
                "n_ctx": 4096,
                "n_gpu_layers": 48,
                "tensor_split": None,
                "tensor_overrides": (
                    "blk\\.14\\.ffn_(up|down|gate)_(ch|)exps=CPU,"
                    "blk\\.15\\.ffn_(up|down|gate)_(ch|)exps=CPU"
                ),
                "expressible_in_editor": False,
            },
        ),
    ],
)
def test_the_fitted_line_is_parsed_from_the_tool_s_own_format(stdout, expected):
    assert llama_tools.parse_fitted_arguments(stdout) == expected


def test_only_context_and_layers_can_be_written_back_into_the_editor():
    """编辑器没有 `-ot` / `-ts`。含它们的适配结果回填 `-c` / `-ngl` 等于给出一份
    起不来的配置：显式钉住的层数让 `--fit` 不再调整，而它本来要靠 `-ot` 才放得下。"""
    assert llama_tools.parse_fitted_arguments(REAL_FITTED)["expressible_in_editor"] is True
    assert llama_tools.parse_fitted_arguments(REAL_FITTED_WITH_SPLIT)["expressible_in_editor"] is False
    assert llama_tools.parse_fitted_arguments(REAL_FITTED_WITH_OVERRIDES)["expressible_in_editor"] is False


@pytest.mark.parametrize(
    "stdout", ["", "\n", "usage: llama-fit-params [options]\n", "-c abc -ngl 1\n", "--fit on\n"]
)
def test_unexpected_output_is_an_error_not_a_guess(stdout):
    with pytest.raises(llama_tools.LlamaToolError):
        llama_tools.parse_fitted_arguments(stdout)


def test_the_memory_report_names_the_devices_the_tool_actually_saw():
    rows = llama_tools.parse_memory_report(REAL_MEMORY_REPORT)

    assert rows == [
        {"name": "CUDA0", "model_mib": 811, "context_mib": 3584, "compute_mib": 647},
        {"name": "Host", "model_mib": 170, "context_mib": 0, "compute_mib": 48},
    ]


def test_an_empty_memory_report_is_an_error():
    with pytest.raises(llama_tools.LlamaToolError, match="no memory table"):
        llama_tools.parse_memory_report("")


# ========== 预演：问引擎"留给你决定的话你会选多少" ==========


def _canned(monkeypatch, *, fitted: str = REAL_FITTED, report: str = REAL_MEMORY_REPORT) -> list:
    calls: list = []

    def fake_run(exe, argv, *, timeout):
        calls.append(list(argv))
        if argv[0] == "--fit-print":
            return llama_tools.ToolResult(exit_code=0, stdout=report, stderr="")
        return llama_tools.ToolResult(exit_code=0, stdout=fitted, stderr="")

    monkeypatch.setattr(llama_tools, "_run", fake_run)
    return calls


def test_nothing_is_pinned_when_the_engine_is_asked(build, model, monkeypatch):
    """显式传 `-c` / `-ngl` 会让结果变成"你传了什么就是什么"：`--fit` 只调未显式
    设置的参数。所以预演不传当前表单里的这两项。"""
    calls = _canned(monkeypatch)

    answer = llama_tools.preview_fit(str(build / "llama-server.exe"), model=str(model))

    assert calls[0] == ["--model", str(model)], "no -c / -ngl: the engine chooses"
    assert calls[1] == [
        "--fit-print", "on", "--model", str(model), "-c", "32768", "-ngl", "-1",
    ], "the memory table is measured for the configuration that would launch"
    assert answer["n_ctx"] == 32768
    assert answer["n_gpu_layers"] == -1
    assert answer["expressible_in_editor"] is True
    assert answer["gpu_visible"] is True
    assert answer["devices_missing"] is False
    assert answer["devices"][0]["name"] == "CUDA0"


def test_the_fit_knobs_are_passed_in_their_own_slots(build, model, monkeypatch):
    calls = _canned(monkeypatch)

    llama_tools.preview_fit(
        str(build / "llama-server.exe"), model=str(model), fit_target="2048", fit_ctx=8192
    )

    assert calls[0][-4:] == ["-fitt", "2048", "-fitc", "8192"]


@pytest.mark.parametrize(
    ("knobs", "words"),
    [
        ({"fit_target": "1024; calc"}, "fit_target"),
        ({"fit_target": "-1"}, "fit_target"),
        ({"fit_target": "1024,,2048"}, "fit_target"),
        ({"fit_ctx": -1}, "fit_ctx"),
        ({"fit_ctx": "8192"}, "fit_ctx"),
    ],
)
def test_fit_knobs_that_are_not_what_they_claim_are_refused_before_any_run(
    build, model, monkeypatch, knobs, words
):
    calls = _canned(monkeypatch)

    with pytest.raises(ValueError, match=words):
        llama_tools.preview_fit(str(build / "llama-server.exe"), model=str(model), **knobs)

    assert calls == [], "the tool must not be started with a value the page should not send"


@pytest.mark.parametrize("model_path", ["", "relative.gguf", "Z:/does/not/exist.gguf"])
def test_a_model_that_is_not_a_file_is_refused(build, model_path):
    with pytest.raises(ValueError, match="model"):
        llama_tools.preview_fit(str(build / "llama-server.exe"), model=model_path)


def test_a_gpu_build_that_only_sees_the_host_says_so(build, model, monkeypatch):
    """包里带着 GPU 后端、工具却只看到 Host：数字是按纯内存算的，与真实启动无关。"""
    (build / "ggml-cuda.dll").write_bytes(b"x")
    _canned(monkeypatch, report="Host 170 0 48 \n")

    answer = llama_tools.preview_fit(str(build / "llama-server.exe"), model=str(model))

    assert answer["build_has_gpu_backend"] is True
    assert answer["gpu_visible"] is False
    assert answer["devices_missing"] is True


def test_a_cpu_build_seeing_only_the_host_is_not_a_warning(build, model, monkeypatch):
    _canned(monkeypatch, report="Host 170 0 48 \n")

    answer = llama_tools.preview_fit(str(build / "llama-server.exe"), model=str(model))

    assert answer["build_has_gpu_backend"] is False
    assert answer["devices_missing"] is False


def test_a_tool_that_this_build_does_not_ship_is_named(build, model):
    (build / "llama-fit-params.exe").unlink()

    with pytest.raises(llama_tools.LlamaToolError, match="not part of this build"):
        llama_tools.preview_fit(str(build / "llama-server.exe"), model=str(model))
