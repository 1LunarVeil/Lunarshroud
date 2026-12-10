# Dependency Audit Baseline

Audit date: 2026-08-17 (baseline) · revalidated: 2026-09-19, 2026-10-17, 2026-12-10.

## Rust — three vulnerabilities fixed 2026-12-10

`cargo audit --file src-tauri/Cargo.lock` failed on the 2026-12-09 push with
**three** vulnerabilities, all in `serde_json 1.0.151`:

| Advisory | Title | Fixed in |
| --- | --- | --- |
| RUSTSEC-2026-0659 | Deserialization of `bool` in a map key can produce non-UTF-8 error message | ≥ 1.0.156 |
| RUSTSEC-2026-0649 | Deserializing `RawValue` from Map skips JSON validation | ≥ 1.0.157 |
| RUSTSEC-2026-0650 | Parsing `Value` from untrusted input can overflow stack | ≥ 1.0.157 |

`serde_json` is a **direct** dependency (`src-tauri/Cargo.toml`), so this was a
lockfile update rather than an upstream wait. `cargo update -p serde_json -p serde
-p serde_core -p serde_derive -p pin-project-lite` moved:

- `serde_json` 1.0.151 → **1.0.157** (clears all three)
- `serde` / `serde_core` / `serde_derive` 1.0.229 → **1.0.230** and
  `pin-project-lite` 0.2.17 → **0.2.19** — the previous versions were **yanked**,
  which `cargo audit` reports separately.

Re-audited after the update: **0 vulnerabilities**, 9 allowed warnings. The Rust
test suite passes against the new lockfile (`cargo test --lib` → 30 passed).

The 9 warnings are: `chrono` unmaintained, `proc-macro-error` unmaintained, five
`unic-* 0.9.0` crates (unmaintained, pulled in on Windows via Tauri's
`urlpattern`), `glib 0.18.5` unsound (Linux-only — not in the Windows graph), and
`tokio 1.53.1` (`AsyncFd::new` I/O-safety, which this launcher never calls: it only
uses `tokio::sync`). None is a reachable vulnerability here; all are recorded
rather than suppressed, and the weekly scheduled workflow re-reads them.

## Python

`pip-audit 2.10.1 -r backend/requirements.txt` reported no known vulnerabilities for the resolved runtime dependency set.

Revalidated 2026-09-19 against the same pinned set: no known vulnerabilities.
Revalidated 2026-10-17 (`pip-audit 2.10.1 -r backend/requirements.txt`): no known vulnerabilities.

Dev-only dependencies in `backend/requirements-dev.txt` (`pytest`, `pytest-cov`, `pyinstaller`, `ruff`, and since 2026-09-24 `Pillow` for `tools/gen_icons.py`) are outside this baseline: the scheduled audit runs `-r backend/requirements.txt` only. `Pillow` is deliberately not a runtime dependency and `backend.spec` excludes it from the packaged backend.

## Rust

`cargo-audit 0.22.2` scanned 468 locked crate dependencies against 1,216 RustSec advisories and reported no vulnerability findings. It reported 17 allowed warnings:

- GTK3/glib and `proc-macro-error` maintenance/unsoundness advisories are not present in the `x86_64-pc-windows-msvc` dependency tree; they remain in the cross-platform lockfile.
- Five unmaintained `unic-* 0.9.0` crates are present on Windows through Tauri's `urlpattern` dependency. No patched direct version is under this project's control; track upstream Tauri/urlpattern updates and re-audit on every dependency change.

Revalidated 2026-09-19: the refreshed advisory database reported two advisories that postdate the 2026-08-17 baseline — `h2` unbounded empty DATA frames (RUSTSEC-2026-0258) and a `rustls` TLS 1.3 handshake issue (RUSTSEC-2026-0285). Neither is reachable from this launcher (it only speaks plain HTTP to loopback addresses; no TLS and no HTTP/2 connections are made), but the lockfile was updated to the patched versions anyway: `h2 0.4.19`, `rustls 0.23.45`, `rustls-webpki 0.103.15`.

Revalidated 2026-10-17 against 1,334 advisories: four new `rustls` advisories
(RUSTSEC-2026-0346 … 0349) affected 0.23.45. The lockfile now pins
`rustls 0.23.46`; `cargo audit --file src-tauri/Cargo.lock` reports **zero
vulnerabilities** and 7 allowed warnings. `rustls` and `glib` are not in the
Windows dependency graph at all (`cargo tree --target x86_64-pc-windows-msvc -i
rustls` and `-i glib` print nothing) — they exist only in the cross-platform
lockfile. `cargo audit` scans the whole lockfile and cannot filter by target
graph, so its list is a superset of what ships. The warning set is:
`proc-macro-error` (unmaintained), five `unic-* 0.9.0` crates pulled in on
Windows through Tauri's `urlpattern`, and the Linux-only `glib 0.18.5`
unsoundness advisory.

Both historical warning counts are correct and not comparable: 17 was the
whole-lockfile figure from the 2026-08-17 baseline; 7 is the current
whole-lockfile result. Numbers move whenever the advisory database or the
lockfile moves, so read them off the audit output at the time of writing rather
than copying the previous figure forward. `cargo audit --file
src-tauri/Cargo.lock` is the command; the scheduled workflow runs it weekly.

Revalidated 2026-11-30 for the 2.1.1 release:

- `pip-audit 2.10.1 -r backend/requirements.txt` → **No known vulnerabilities
  found**.
- `cargo-audit 0.22.2 audit --file src-tauri/Cargo.lock` → **0 vulnerabilities**,
  **9 allowed warnings**: `chrono` (RUSTSEC-2026-0543, unmaintained),
  `proc-macro-error` (RUSTSEC-2024-0370, unmaintained), five `unic-* 0.9.0`
  crates (unmaintained, via Tauri's `urlpattern`), plus `glib`
  (RUSTSEC-2024-0429, unsound) and `tokio 1.53.1` (RUSTSEC-2026-0386, unsound).
  `glib` is Linux-only and `tokio`'s advisory concerns `AsyncFd` (Unix I/O
  readiness) — neither is reachable from this launcher, which speaks plain HTTP
  to loopback and does no Unix async I/O. They remain in the cross-platform
  lockfile, which is what `cargo audit` scans.

The `tokio` entry is new since the 2026-10-17 pass (advisory dated 2026-10-13),
which is exactly the drift this section warns about: the count went 7 → 9
without any dependency being added.

These results are time-bound checks of known advisories, not a proof of security. The scheduled GitHub workflow refreshes both databases weekly.

## Hash-locked installs and Dependabot

CI and `setup.ps1` install the Python closure from `backend/requirements-dev.lock`
with `--require-hashes`; the lock is what actually ships. Dependabot updates
`requirements*.txt`, not the lockfiles, so a dependency PR must also regenerate
`requirements.lock` / `requirements-dev.lock` (commands are in each lock header)
and keep the runtime lock complete — e.g. `colorama` is required by `click` on
Windows even though it is not a direct dependency. A Dependabot PR that only
bumps a `.txt` pin is expected to fail the hash gate until the locks are
regenerated; do not relax `--require-hashes` to make it pass.

