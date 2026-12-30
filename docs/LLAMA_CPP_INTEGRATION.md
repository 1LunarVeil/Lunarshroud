# llama.cpp integration packages and runtime tools

How LunarShroud binds a llama.cpp build and how speech synthesis runs on it.
This page describes the contract, not the reasoning. For the decision history see
`CHANGELOG.md`; for the security boundaries that apply to every child process see
[`SECURITY_MODEL.md`](SECURITY_MODEL.md).

## 1. What an integration package is

A **package** is a directory of llama.cpp build output — the one produced by
`cmake --build build` (everything lands in `build/bin`). You point the launcher at
the directory, not at a single executable, and it does the rest:

```
[Settings → System & engines] pick a directory → the launcher inventories it
                                                 → reports what it can do and what is missing
                                                 → binds the package's llama-server.exe
```

**System & engines is the only place a build is chosen.** A single
`llama-server.exe` is registered there as a runtime, and a whole build output
directory is bound there as an integration package; binding the package registers
its server as that same kind of runtime. The General settings tab shows the active
build and links here rather than offering a fourth way to pick one.

Binding a package is not a copy step. The files stay where they are; the launcher
stores one manifest in its data directory (under `packages/`, as `pk_<id>.json`,
where the id is derived from the directory's path) and refers to the package path.
The manifest therefore follows the data directory to another machine or a
restored backup. Moving or deleting the directory makes the package
**unavailable**: the launcher re-checks the disk every time it lists packages, so
a stale "usable" verdict cannot make a launch look possible when it is not.

Binding registers the package's own `llama-server.exe` through the same runtime
registry as a hand-picked executable, and makes it the default runtime. There is
still one launch path, and chat and embeddings run on the same build.

## 2. Components

The inventory groups every artifact into one of six layers.

| Layer | Files | Needed for |
| --- | --- | --- |
| `runtime` | `llama.dll`, `llama-common.dll`, `ggml.dll`, `ggml-base.dll`, `ggml-cpu.dll` or `ggml-cpu-*.dll`, the backend DLLs (`ggml-cuda.dll`, `ggml-vulkan.dll`, …), `mtmd.dll` | everything |
| `server` | `llama-server.exe`, `llama-server-impl.dll` | chat, embeddings, rerank |
| `tool-impl` | every other `llama-*-impl.dll` | the tools below |
| `media` | `llama-tts.exe`, `llama-mtmd-cli.exe`, `llama-mtmd-debug.exe`, `llama-diffusion-cli.exe`, the vision CLIs | upstream offline multimodal CLIs (inventoried only) |
| `tool-exe` | every other `llama-*.exe` — quantize, bench, gguf-split, imatrix, fit-params, … | offline work |
| `test` | `test-*.exe` | upstream regression only — listed, never bound |

The runtime DLLs are not prefixed uniformly (`llama.dll`, `ggml.dll`,
`mtmd.dll`), which is why they are matched by name and not by prefix.

The launcher binds `llama-server.exe` and never starts `llama.exe`. `llama.exe`
is a multi-command dispatcher (`llama server`, `llama cli`, …) that links eight
`*-impl.dll` libraries, so it fails to load when any one of them is missing, and
it carries `download` and `update` subcommands.

### Connected and recognized

The report lists every entry point the package ships and says whether the
launcher **drives** it:

| Status | Entry points |
| --- | --- |
| connected | chat, the OpenAI-compatible chat and completion endpoints, embeddings, the memory-fit preview |
| recognized, not connected | `media`, `quantize`, `bench`, `gguf-split`, `imatrix` |

A file in the directory is not a feature: the launcher has no path that runs
`llama-quantize` or `llama-bench`, and the report says so instead of counting
files.

## 3. The report

Three verdicts answer three different questions:

| Verdict | Meaning |
| --- | --- |
| **usable here** | `llama-server.exe` runs on this machine |
| **distributable** | usable *and* free of runtime and build gaps — safe to hand to someone else |
| **unavailable** | the directory is gone |

A `llama-server.exe` that cannot start is a gap, not a pass: wrong architecture,
a loader failure, or a `--version` probe that fails or does not return within
20 seconds all make the package unusable here.

### Gap categories

Four kinds of problem, because they need different fixes. Each gap carries a
stable `code`; the interface shows the text for that code, in its own language.

| Category | Codes | What to do |
| --- | --- | --- |
| **component** | `component.core`, `component.architecture`, `component.notPe`, `component.probeFailed`, `component.probeTimedOut` | use a complete build output directory built for this machine's architecture |
| **runtime** | `runtime.dep.missing`, `runtime.dep.path`, `runtime.loader.dllNotFound`, `runtime.loader.badImage` | install the missing library, or put it beside the executables |
| **model side** | _(empty in 2.3.1)_ | reserved category bucket; speech gaps are not injected because speech is not wired |
| **build flag** | `build.cpuSingleVariant`, `build.cudaSingleArch`, `build.loader.illegalInstruction` | rebuild with a distributable configuration (§8) |

**Runtime libraries** are checked for the two things a build does not bundle:
the CUDA cuBLAS libraries (only when the package has `ggml-cuda.dll`) and OpenMP
(`libomp.dll` or `vcomp140.dll`, whichever the compiler used). They are looked up
in the loader's own order — the package, then the system directory, then `PATH` —
and the answer is split in two:

- `runtime.dep.path` — found only on `PATH`. The package runs here, because an
  installation outside it provides the library; it will not on a machine without
  that installation.
- `runtime.dep.missing` — found nowhere. A CUDA build cannot start.

The runtime libraries of the ROCm, SYCL, Vulkan, OpenCL and OpenVINO backends are
not checked.

**Loader failures** are classified by exit code, before any keyword matching:
`0xC0000135` means a DLL could not be found, `0xC000007B` a 32/64-bit mismatch,
`0xC000001D` an instruction this CPU does not have. They are reported as gaps with
their own codes.

**Model-side gap bucket** is part of the four-bucket report shape, but with speech
withdrawn from `2.3.1` the launcher does not inject TTS model/mmproj gaps into it:
`gaps_by_category["model"]` is an empty list. The `speech` capability itself is still
detected on the package (a build without `mtmd.dll` still lists `speech` in a missing
component's `blocks`), and its interface entry is reported as `registered` (recognized,
not wired), never `connected`.

## 4. Previewing the engine's memory fit

With `--fit` on, llama.cpp sizes the arguments that were left unset — context
length and GPU layers — to the memory that is free at launch. The parameter
editor's estimate cannot predict that, because it is arithmetic on the file. The
**Preview the automatic fit** button, under the context and GPU-layer rows, asks
the engine instead.

It runs `llama-fit-params.exe` from the directory of the runtime that would
launch, so the answer describes that engine: twice, once with nothing pinned to
get the values the engine would choose, and once with those values to measure
memory per device. The answer is the context length, the GPU layer count and a
memory table (model / context / compute, in MiB) for every device the fitter saw,
followed by a `Host` row.

A usable answer can be written into the form as explicit values for the two
controls the editor has. Three answers are not:

- the build ships a GPU backend but the fitter saw only system memory — the
  numbers describe a CPU-only launch, not this machine;
- the fit needed `-ot` to keep some tensors on the host, or `-ts` to split the
  model across GPUs — the editor has no control for either, and pinning `-c` and
  `-ngl` from such a fit produces a configuration that does not start;
- the package does not ship `llama-fit-params.exe`.

In the first two cases set the context length to `0` and let `--fit` do the whole
adjustment at launch.

The tool is started directly, without a shell, with the environment the server
itself is launched with, and each run is bounded (90 seconds, 256 KiB of output).
A build whose fitter does not exist, hangs or fails is reported as such.

## 5. Speech status (not connected in 2.3.1)

`2.3.1` ships **no speech features**: there is no speech synthesis or voice-cloning
page, no reply read-aloud button, no realtime voice panel or WebSocket proxy, and no
`tts_model_path` / `tts_mmproj_path` configuration keys. The management backend
mounts no `/api/voice/*` routes and no `/ws/realtime` socket.

A build directory's own speech capability is still inventoried honestly:

- A package with the required media libraries has `speech` in its capability list;
  a missing component that blocks speech still names `speech` in `blocks`.
- Because the launcher does not drive `/tts`, the `interfaces` row for speech is
  reported as `registered` ("recognized, not connected"), not `connected`.
- Model-library badges may still show `is_tts_model` from GGUF metadata. That badge
  is informational only and does not enable any speech route.

LLM chat, embeddings and the fit preview all run on the same bound llama.cpp build.

## 6. On-demand loading and the gateway's protocols

Two behaviours of the bound build are exposed to other programs, and both matter when
wiring a client to the local API server.

### Models load on demand

The gateway accepts a `model` that is on disk but not running: it starts it through the
same `ProcessManager` a manual launch uses, waits for it to report ready, then answers.
llama.cpp's router flags have three settings as their counterpart:

| Setting | What it does | Router equivalent |
| --- | --- | --- |
| `resident_max` (default 2) | how many chat models may stay loaded; past it the least recently used is unloaded | `--models-max` |
| `resident_idle_seconds` (default 900) | an unused on-demand model is unloaded to free VRAM; 0 never unloads | `--sleep-idle-seconds` |
| `resident_vram_headroom_gib` (default 1) | free VRAM kept for the system; a load that cannot fit is refused before it starts | (upstream measures with a short-lived child process) |

A bare filename is resolved against the configured model directory only when exactly
one file matches — two matches is an error, not a guess. Only models the gateway started
on demand are ever unloaded; one you started by hand is reused but never stopped.

`resident_max = 0` restores the older behaviour: the gateway only talks to instances
already running.

### Protocols

`/v1/chat/completions`, `/v1/responses` (OpenAI Responses), `/v1/messages` (Anthropic),
`/v1/embeddings` and three token-count routes are served on the gateway's own port
with its Bearer key. `/v1/audio/speech` is not exposed. The Responses and Messages routes convert into
the same chat completion and stream each protocol's **own** event vocabulary rather
than passing chat chunks through — the official SDKs dispatch on those event names, so
a pass-through fails on the first frame.

## 7. Offline behaviour

Detection runs the package's own `llama-server.exe --version` locally, and the memory
fit preview runs the package's own `llama-fit-params.exe` locally. The launcher never
asks a server to download a model — `-hf` / `--hf-repo` is not among its parameters —
so a build compiled without HTTPS support loses nothing here. Web search is the only
launcher feature that intentionally makes outbound requests. Read-only search and
fetch run silently and are recorded by default; per-call approval can be restored in
Settings (`web_tools_auto_approve=false`).

## 8. Building a package that can be shared

A build made for one machine is not redistributable. Three settings decide that,
and all three are visible in the report:

| Setting | Distributable value | Why |
| --- | --- | --- |
| `GGML_NATIVE` | `OFF` | otherwise the CPU code is compiled for the build machine's instruction set, with a single `ggml-cpu.dll` and no runtime fallback |
| `GGML_CPU_ALL_VARIANTS` | `ON` | ships one `ggml-cpu-*.dll` per microarchitecture plus `libomp.dll` |
| `CMAKE_CUDA_ARCHITECTURES` | e.g. `75;80;86;89;120a` (add `-virtual` for PTX) | the default with `GGML_NATIVE=ON` is `native`, i.e. only the build machine's GPU, with no PTX to JIT |

Also ship the runtime libraries the build does not bundle: `cublas64_*`,
`cublasLt64_*` and `vcomp140.dll` (or `libomp.dll`). Without them `ggml-cuda.dll`
cannot load; in a build without `GGML_BACKEND_DL` that failure takes the whole
process down — including CPU-only use.

Licences are not copied into `build/bin` by CMake. A redistributed package must
carry llama.cpp's MIT licence and its vendored licences, and any bundled CUDA
libraries need NVIDIA's redistributable terms.

## 9. Native server tools (`--tools` / `--agent`) are off by default

llama-server's own `--tools` and `--agent` execute inside llama.cpp with no launcher
approval card and without the launcher's authorized-folder sandbox (their working
directory is the `llama-server.exe` directory). They are disabled by default:

- `native_llama_tools_enabled` defaults to `false`; `param_builder.build_argv` strips
  `--tools` and `--agent` coming from parameters, recipes, or `extra_args`, and
  `declared_read_only_tools` reports nothing so the chat UI keeps using its own
  approval-gated tool loop.
- Setting `native_llama_tools_enabled: true` in `config.json` explicitly passes them
  through and logs a warning. Prefer the launcher's built-in tools unless you accept
  unsandboxed server-side execution.
