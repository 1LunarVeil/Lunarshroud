# Building on Windows

Install Python 3.11+, Node.js 22, WebView2, Visual Studio Build Tools with “Desktop development with C++”, and Rust MSVC. The repository pins Rust in `rust-toolchain.toml`; install Tauri CLI `2.11.4` with Cargo.

```powershell
.\setup.ps1

# 1) 前端必须先构建。`tauri.conf.json` 的 `frontendDist` 指向 `ui/dist`，而
#    `src-tauri/build.rs` 在 release 构建里**直接 panic** 于缺失的
#    `ui/dist/index.html` —— 它不会替你跑 Vite（没有 `beforeBuildCommand`）。
#    此外有三个后端测试要读 `ui/dist/index.html`，缺了会红而不是跳过。
Set-Location ui
npm ci
npm run build
Set-Location ..

# 2) 后端。固定元数据让构建可重复：没有这两个变量，连续两次 PyInstaller
#    产物会不同。
#    **必须从 backend/ 里跑** —— PyInstaller 写到"当前目录"的 dist/，从仓库根
#    跑会产出 <repo>/dist/ 并把旧的 binary 留在 backend/dist/，见下文。
$env:SOURCE_DATE_EPOCH = '1790000000'
$env:PYTHONHASHSEED = '0'
Set-Location backend
..\.venv\Scripts\python.exe -m PyInstaller backend.spec --clean -y
Set-Location ..\src-tauri

# 3) 启动器。RUSTFLAGS 里两件事都是必需的：
#  1. cargo registry 的 crate 路径（含构建机用户名）会经 Rust panic location
#     字符串进二进制；重映射到中性前缀，公开产物才不带构建者身份。
#  2. `/Brepro` 让 MSVC 链接器写内容派生的 PE 时间戳而不是当前时间。没有它，
#     即使设了 SOURCE_DATE_EPOCH，启动器哈希每次构建仍然不同：实测 COFF
#     TimeDateStamp 一次是 `1793601298`（墙钟），加 /Brepro 后是 `968523806`；
#     两次带 /Brepro 的构建在源码未变时得到同一个哈希 7eae1d96…。
#     **只设 SOURCE_DATE_EPOCH 不管用。**
$env:RUSTFLAGS = "--remap-path-prefix=$env:USERPROFILE\.cargo\registry\src=cargo-registry -C link-arg=/Brepro"
cargo tauri build --ci --no-bundle -- --locked
```

PyInstaller writes an **onedir** backend to `backend/dist/backend/`: `backend.exe`
plus the `_internal/` runtime. They are one deployment unit; `src-tauri/build.rs`
refuses a release build without them and stages the whole directory for the
bundle. Do not copy the exe alone.

With the fixed environment (including `/Brepro`), two consecutive builds on
unchanged sources produce an identical `lunarshroud.exe` (verified 2026-11-02:
`7eae1d96…` twice at that revision; the 1.0.0 release launcher is `064f6895…`).
Earlier claims that `SOURCE_DATE_EPOCH` alone made the launcher reproducible
were wrong — the PE timestamp kept tracking the wall clock, which is exactly the
kind of claim that only a second build disproves.
The 2026-10-18 onedir backend also reproduced `08C8FAFC…` across two builds.
(An NSIS installer was also measured at one point; that channel was removed on
2026-11-05, so it is no longer built or verified.)

Release builds require the `backend/dist/backend/` directory (`backend.exe` plus its `_internal/` runtime). `src-tauri/build.rs` stages the whole directory beside the compiled launcher and aborts a release build when it is absent; never copy a previously built backend across source revisions, and never copy only the exe. The sidecar is **onedir** so startup does not extract to `%TEMP%` — see `backend/backend.spec` for the rationale (a redirectable or read-only temp directory makes a onefile bootloader hang with no usable error).

`tools/package_portable.py` byte-scans every staged file (launcher, backend executable, `_internal` runtime and docs) for builder identity (user home paths, `C:\Users` profile paths, workspace path and workspace name) before creating the zip and refuses to publish on a hit. The remap above covers the known source of such strings; this scan is the automated verification. On a GitHub-hosted runner the scan is skipped: its home directory, workspace path and workspace name are ephemeral public values, and the repository name equals the product name, so they cannot identify a maintainer. Local and self-hosted builders still fail closed.

For reproducible review, build from a clean checkout, retain the source commit/tag and `Cargo.lock`, capture tool versions, and publish SHA-256 checksums. Python runtime and dev dependencies are hash-locked (`backend/requirements.lock` / `requirements-dev.lock`) and CI plus `setup.ps1` install with `--require-hashes`; when a pin changes, regenerate both the `.txt` and the corresponding lock (see the lock header for the exact commands).

For a local portable runtime, run `tools/Publish-PortableRuntime.ps1` after both builds. It copies the exact release launcher and its matching PyInstaller backend, verifies SHA-256 for both files, and rewrites the Desktop shortcut. Do not point a shortcut at an old standalone EXE.

**If you built with `CARGO_TARGET_DIR` outside the repo — which this project requires — you must pass `-LauncherSource`.** The script's default points at `src-tauri/target/release/lunarshroud.exe`, and that path does not exist in that setup:

```powershell
$env:CARGO_TARGET_DIR = 'D:\ct2'
cargo tauri build --no-bundle          # run from src-tauri/
powershell.exe -NoProfile -ExecutionPolicy Bypass -File tools\Publish-PortableRuntime.ps1 `
  -LauncherSource "D:\ct2\release\lunarshroud.exe" `
  -Destination . -BackupDirectory "tmp\portable-backups"
```

Without `-LauncherSource` the deploy fails with
`Launcher source does not exist: <repo>\src-tauri\target\release\lunarshroud.exe`
even though the build succeeded. Measured 2026-11-26.

**Run `PyInstaller` from inside `backend/`, not from the repository root.** The
`Set-Location backend` above is load-bearing: without it PyInstaller writes to
`<repo>/dist/backend/` and leaves the *previous* build sitting in
`backend/dist/backend/`. The deployer then copies the stale one, and the only
symptom is that a newly added backend module is missing from the shipped exe — which
`tests/test_packaging_contracts.py` cannot see, because both directories look like a
valid onedir runtime. Measured 2026-11-26: `backend.exe` in `backend/dist/` was nine
minutes older than the source it was supposed to contain.

## Portable smoke without remote debugging

For a repeatable non-GUI smoke of an extracted portable zip, run:

```powershell
python tools\verify_portable_smoke.py --zip release\LunarShroud-2.3.1-portable-x64.zip --output tmp\portable-smoke
```

The script validates the archive and executable hashes, extracts into an isolated
temporary directory, starts the packaged launcher with isolated
`APPDATA`/`LOCALAPPDATA`/`TEMP`/`TMP`, waits for the backend-ready log line, checks
the listener is loopback-only and unauthenticated `/api/system/health` is 401,
requires the launcher boot log to show a visible main window, posts native
`WM_CLOSE`, and verifies the launcher, backend and port are gone. It uses no CDP
or remote-debugging port; interactive GUI/model acceptance remains a separate
manual or CUA checklist.

## Running the browser gate locally

The gate is what CI runs; run it the same way or it will report failures that
do not exist (or miss ones that do).

```bash
# 1. backend on the port the gate expects, with an ISOLATED data directory
LUNARSHROUD_ALLOW_INSECURE_DEV=1 LUNARSHROUD_LAUNCHER_PORT=17520 \
  python tools/dev_backend.py

# 2. browser runtime — playwright-core ships no browser binary, and
#    `npx playwright install` fetches the *latest* Playwright, whose revision
#    does not match the pinned one (measured: npx pulls 1248, the pinned
#    playwright-core@1.57 wants 1200). Use the pinned CLI.
node node_modules/playwright-core/cli.js install chromium

# 3. the gate
npm run test:browser        # full browser gate; workers:1, fullyParallel:false (shared backend state)
npm run test:browser:core   # playwright test --grep @core — the fast subset
```

Two things that produce **false reds** if skipped:

- `LUNARSHROUD_LAUNCHER_PORT` must equal the port the tests use.
  `trusted_origins()` derives the WebSocket allow-list from the *configured*
  port, so a mismatch returns HTTP 200 for REST but `403 Forbidden` for every
  WebSocket handshake.
- Use `tools/dev_backend.py`, not `python -m uvicorn`: it points `DATA_DIR` at
  a temp directory, so the suite cannot rewrite your real chats/history.

`ui/playwright.config.ts` pins a single `chromium` project and reads only
`LUNARSHROUD_TEST_URL`. There is no browser-channel switch: to run against the
installed Edge you currently have to edit that `projects` entry yourself.

### Branches your machine cannot reach

Some defects only appear in states a normal developer box never enters — no GPU
(therefore the empty hardware-chip branch), light colour scheme (headless
Chromium reports `prefers-color-scheme: light` while most dev machines are
dark), a clean database, or a machine without the registry entries that give
`.mjs` a MIME type. CI is the only place those states occur naturally, which is
why a suite can be green locally for weeks and red on every run.

Construct the state explicitly instead of waiting for CI:

```js
await page.evaluate(() => {
  document.body.className = 'theme-light';
  document.querySelectorAll('[data-testid="status-gpu"]').forEach((c) => c.classList.add('is-empty'));
});
```

When a gate fails, make it say *which* node and *what* numbers — a message like
`color-contrast: 2 node(s)` costs a debugging round; `#6d6d76 on #eeeef1 =
4.42:1 (needs 4.5)` identifies the cause immediately. `describeViolations()` in
`ui/tests/browser/a11y.spec.ts` does this for axe results.

And after a fix, prove the gate can still fail: inject a real defect and watch
it go red. "It turned green" alone cannot distinguish a fix from a loosened
assertion.
