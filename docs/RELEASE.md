# Release and verification

LunarShroud ships through **one** channel: the portable zip (`LunarShroud-<version>-portable-x64.zip`).
The NSIS installer channel was removed on 2026-11-05. Portable artifacts are **not code-signed**, so Windows
SmartScreen may warn about an unknown publisher; verify the download against the checksums before running it.

## Download and verify

1. Download the zip and `SHA256SUMS.txt` from the same release.
2. Compute the zip digest and compare it with the checksum file:

   ```powershell
   Get-FileHash .\LunarShroud-<version>-portable-x64.zip -Algorithm SHA256
   ```

   A mismatch means the file is not the published artifact — do not run it.
3. Alternatively, let the repository verifier recompute every listed digest:

   ```powershell
   python tools\verify_checksums.py .\release-candidate-directory
   ```

## What the portable package contains

```text
LunarShroud.exe
backend/backend.exe
backend/_internal/...        (the PyInstaller onedir runtime)
LICENSE
README.md
使用说明.txt
```

Nothing else belongs in the archive: no source, tests, `.mimosa`, caches or user data. The packager
uses this whitelist and re-reads the finished zip, because a copy-step promise is not evidence.

## Release gates

- All manifests, both READMEs and the top CHANGELOG section carry the same version.
- The release is built from the release commit, not from stale local artifacts.
- The commit's own `CI / test` and `Dependency security` checks must succeed before tagging.
- The launcher is built with the path-remapping and `/Brepro` flags so the build identity stays
  reproducible; the packaged backend must not be older than the backend source it is meant to ship.
- `tools/package_portable.py` scans every staged file for builder identity (user home path,
  workspace path and workspace name) in bytes before writing the zip and refuses to publish on a hit.
  The scan is skipped on GitHub-hosted runners, whose home paths and workspace name are ephemeral
  public values (and whose repository name equals the product name); local and self-hosted builds
  still fail closed.

## Known limits

Code signing, an 8-hour real-model soak, a multi-hardware matrix and build-provenance attestation
are not complete. Auto-assigned instance ports still have a small probe-to-bind race, which startup
handles by retrying the next unreserved port within the configured range (bounded retries, bind races
only; explicit ports fail fast with a readable bind error). See the known-limits section of the README
for product boundaries; report security issues privately as described in [`SECURITY.md`](../SECURITY.md).
