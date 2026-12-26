"""llama.cpp integration packages: inventory, save, bind.

The routes are thin on purpose. Everything that decides *what a directory is* lives
in :mod:`core.llama_package`, so the same answer is produced for the settings page,
for the tests and for any later caller.

Detection spawns the package's own binaries, so every route that runs it declares a
long timeout; the page shows a "detecting…" state rather than appearing to hang.
"""
from __future__ import annotations

import asyncio
import logging

from core import llama_package
from fastapi import APIRouter, HTTPException

LOGGER = logging.getLogger("lunarshroud.backend")

router = APIRouter()


def _package_error(error: Exception) -> HTTPException:
    if isinstance(error, KeyError):
        return HTTPException(404, "package not found")
    if isinstance(error, llama_package.PackageError):
        return HTTPException(400, str(error))
    if isinstance(error, ValueError):
        return HTTPException(400, str(error))
    return HTTPException(500, f"package operation failed: {error}")


@router.get("/api/packages")
async def api_list_packages():
    """Saved packages, each re-checked against the disk."""
    items = await asyncio.to_thread(llama_package.list_packages)
    return {"packages": items}


@router.post("/api/packages/detect")
async def api_detect_package(body: dict):
    """Inventory a directory **without** saving it.

    Separate from create so the page can show the matrix and the gaps before the
    user commits to anything: a wrong directory (the repo root, a model folder) is
    caught here and costs nothing.
    """
    directory = body.get("path")
    if not isinstance(directory, str) or not directory.strip():
        raise HTTPException(400, "path is required")
    try:
        manifest = await asyncio.to_thread(llama_package.detect_package, directory)
    except Exception as error:  # noqa: BLE001 - translated to a status the page renders
        raise _package_error(error) from error
    return llama_package.with_live_gaps(manifest)


@router.post("/api/packages")
async def api_create_package(body: dict):
    """Detect and remember a package in one step."""
    directory = body.get("path")
    if not isinstance(directory, str) or not directory.strip():
        raise HTTPException(400, "path is required")
    try:
        manifest = await asyncio.to_thread(llama_package.detect_package, directory)
        await asyncio.to_thread(llama_package.save_package, manifest)
    except Exception as error:  # noqa: BLE001
        raise _package_error(error) from error
    return llama_package.with_live_gaps(manifest)


@router.get("/api/packages/{package_id}")
async def api_get_package(package_id: str):
    try:
        manifest = await asyncio.to_thread(llama_package.get_package, package_id)
    except Exception as error:  # noqa: BLE001
        raise _package_error(error) from error
    if manifest is None:
        raise HTTPException(404, "package not found")
    return llama_package.with_live_gaps(manifest)


@router.post("/api/packages/{package_id}/bind")
async def api_bind_package(package_id: str):
    """Register the package's own ``llama-server.exe`` as a runtime.

    Binding is what makes the package usable by the launch path; it deliberately
    goes through the runtime registry instead of introducing a second way to start
    a process.
    """
    try:
        result = await asyncio.to_thread(llama_package.bind_package, package_id)
    except Exception as error:  # noqa: BLE001
        raise _package_error(error) from error
    result["package"] = llama_package.with_live_gaps(result["package"])
    return result


@router.delete("/api/packages/{package_id}")
async def api_delete_package(package_id: str):
    """Forget a package. The directory itself is never touched."""
    try:
        await asyncio.to_thread(llama_package.remove_package, package_id)
    except Exception as error:  # noqa: BLE001
        raise _package_error(error) from error
    return {"removed": package_id}
