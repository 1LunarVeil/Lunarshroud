"""Manual cache inspection routes for agent artifacts.

The cache lives under ``<DATA_DIR>/agent-cache``; storage, quota and partial
retention rules are documented in ``core/agent_artifacts.py``.  These routes are
on the management app and protected by the global session-token middleware (the
token is never echoed).  Reads are plain text with integrity headers and are not
cacheable.  Only the explicit DELETE routes remove cached artifacts; deleting a
conversation never calls them.
"""
from __future__ import annotations

from core import agent_artifacts
from fastapi import APIRouter, HTTPException, Response

router = APIRouter()


@router.get("/api/agent/cache/status")
async def api_agent_cache_status():
    """Quota/warning state of the agent artifact cache (never creates files)."""
    return agent_artifacts.cache_status()


@router.get("/api/agent/artifacts/{artifact_id}")
async def api_agent_artifact(artifact_id: str):
    """Return one artifact's full retained text with integrity headers."""
    stored = agent_artifacts.read_artifact(artifact_id)
    if stored is None:
        raise HTTPException(status_code=404, detail="artifact not found")
    metadata = stored["metadata"]
    headers = {
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": f'inline; filename="{metadata["id"]}.txt"',
        "X-Artifact-Id": str(metadata["id"]),
        "X-Artifact-Sha256": str(metadata["sha256"]),
        "X-Artifact-Bytes": str(metadata["bytes"]),
        "X-Artifact-Lines": str(metadata["lines"]),
        "X-Artifact-Truncated": "true" if metadata["truncated"] else "false",
    }
    return Response(
        content=stored["content"],
        media_type="text/plain; charset=utf-8",
        headers=headers,
    )


@router.delete("/api/agent/artifacts/{artifact_id}", status_code=204)
async def api_agent_artifact_delete(artifact_id: str):
    """Explicitly delete one artifact; unknown/unsafe ids are 404."""
    if not agent_artifacts.delete_artifact(artifact_id):
        raise HTTPException(status_code=404, detail="artifact not found")
    return Response(status_code=204)


@router.delete("/api/agent/cache")
async def api_agent_cache_clear(conversation_id: str | None = None):
    """Explicitly clear all artifacts, or only those of one conversation."""
    return agent_artifacts.clear_artifacts(conversation_id=conversation_id)
