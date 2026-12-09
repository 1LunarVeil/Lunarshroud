"""Knowledge-base tools exported to the model (``kb_list`` / ``kb_search`` /
``kb_read`` / ``kb_manage``).

Ported from Cherry Studio's built-in tool surface, but scoped to what this
product's own knowledge store already does — no second index, no model stack:

* ``kb_list``   — list the local bases, or one base's documents.
* ``kb_search`` — keyword search over the existing FTS index (fast, no process);
  ``semantic=true`` additionally reuses the base's configured embedding model
  through ``knowledge_retrieval.search`` (the same path the Knowledge page uses).
* ``kb_read``   — read one indexed document, paged by character offsets.
* ``kb_manage`` — create a base / import files / delete documents / re-index.
  This is the only mutating tool here and is graded ``write`` + every-call
  approval in ``agent_tools`` / ``api/tools.py``.

Why the keyword default: a *read* tool must not silently launch an embedding
``llama-server`` (``knowledge_services`` would) on every call. Keyword search is
a pure SQLite read; semantic search is explicit in the argument and reuses the
same guarded service path the UI already has.

Every failure is a :class:`KbToolError` with a sentence the user can act on.
``agent_tools`` translates it into ``AgentToolError`` so the chat route answers
400, never 500 (AGENTS §2.39).
"""
from __future__ import annotations

from typing import Any

from core import knowledge_indexer, knowledge_retrieval, knowledge_store

MAX_LIST_BASES = 50
MAX_LIST_DOCUMENTS = 200
MAX_SEARCH_BASES = 10
MAX_SEARCH_HITS = 20
MAX_SEARCH_QUERY_CHARS = 500
MAX_READ_CHARS = 20000
MAX_READ_CHUNKS = 2000
MAX_MANAGE_PATHS = 20
MAX_MANAGE_DOCUMENTS = 50
SNIPPET_CHARS = 600


class KbToolError(Exception):
    """A readable reason a knowledge tool call failed."""


def _optional_base_id(args: dict[str, Any]) -> str:
    value = args.get("base_id")
    if value is None or value == "":
        return ""
    text = str(value).strip()
    if not text:
        raise KbToolError("base_id must be a non-empty string when given")
    return text


def _clamp_int(value: Any, *, default: int, minimum: int, maximum: int, label: str) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise KbToolError(f"{label} must be an integer")
    try:
        number = int(value)
    except (TypeError, ValueError) as error:
        raise KbToolError(f"{label} must be an integer") from error
    return max(minimum, min(maximum, number))


def _text(value: Any, *, limit: int = 0) -> str:
    text = "" if value is None else str(value)
    return text[:limit] if limit else text


def _require_base(base_id: str) -> dict[str, Any]:
    base = knowledge_store.get_base(base_id)
    if base is None:
        raise KbToolError("knowledge base not found: " + base_id)
    return base


def _base_public(base: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(base.get("id") or ""),
        "name": str(base.get("name") or ""),
        "description": str(base.get("description") or ""),
        "status": str(base.get("status") or "idle"),
        "progress": int(base.get("progress") or 0),
        "document_count": int(base.get("document_count") or 0),
        "chunk_count": int(base.get("chunk_count") or 0),
        "embedding_model": str(base.get("embedding_model") or ""),
        "error": str(base.get("error") or ""),
    }


def _document_public(document: dict[str, Any]) -> dict[str, Any]:
    return {
        "document_id": str(document.get("id") or ""),
        "title": str(document.get("display_name") or ""),
        "path": str(document.get("path") or ""),
        "kind": str(document.get("kind") or ""),
        "size_bytes": int(document.get("size_bytes") or 0),
        "status": str(document.get("status") or ""),
        "chunk_count": int(document.get("chunk_count") or 0),
        "error": str(document.get("error") or ""),
    }


def list_knowledge(args: dict[str, Any]) -> dict[str, Any]:
    """List bases, or outline one base's documents."""
    base_id = _optional_base_id(args)
    if base_id:
        base = _require_base(base_id)
        documents = knowledge_store.list_documents(base_id)
        limit = _clamp_int(
            args.get("limit"),
            default=MAX_LIST_DOCUMENTS,
            minimum=1,
            maximum=MAX_LIST_DOCUMENTS,
            label="limit",
        )
        return {
            "tool": "kb_list",
            "base": _base_public(base),
            "documents": [_document_public(item) for item in documents[:limit]],
            "document_total": len(documents),
            "truncated": len(documents) > limit,
        }
    limit = _clamp_int(
        args.get("limit"),
        default=20,
        minimum=1,
        maximum=MAX_LIST_BASES,
        label="limit",
    )
    bases = knowledge_store.list_bases()
    return {
        "tool": "kb_list",
        "bases": [_base_public(item) for item in bases[:limit]],
        "total": len(bases),
        "truncated": len(bases) > limit,
    }


def _fts_candidates(base_id: str, query: str, limit: int) -> list[dict[str, Any]]:
    rows = knowledge_store.search_fts(base_id, query, limit=limit)
    return [
        {
            "chunk_id": int(row.get("id") or 0),
            "document_id": str(row.get("document_id") or ""),
            "text": str(row.get("text") or ""),
            "page": row.get("page"),
            "heading": row.get("heading"),
            "display_name": str(row.get("display_name") or ""),
            "path": str(row.get("path") or ""),
            "score": 0.0,
        }
        for row in rows
    ]


def _normalized_candidates(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for row in rows:
        normalized.append(
            {
                "chunk_id": int(row.get("chunk_id") or 0),
                "document_id": str(row.get("document_id") or ""),
                "text": str(row.get("text") or ""),
                "page": row.get("page"),
                "heading": row.get("heading"),
                "display_name": str(row.get("display_name") or ""),
                "path": str(row.get("path") or ""),
                "score": float(row.get("score") or 0.0),
            }
        )
    return normalized


def search_knowledge(args: dict[str, Any]) -> dict[str, Any]:
    """Search one or more bases. Keyword by default; ``semantic`` opts into
    the existing hybrid retriever (which may start the base's embedding model)."""
    query = str(args.get("query") or "").strip()
    if not query:
        raise KbToolError("query must be a non-empty string")
    if len(query) > MAX_SEARCH_QUERY_CHARS:
        raise KbToolError(
            f"query must be at most {MAX_SEARCH_QUERY_CHARS} characters"
        )
    limit = _clamp_int(args.get("limit"), default=8, minimum=1, maximum=MAX_SEARCH_HITS, label="limit")
    semantic = bool(args.get("semantic", False))

    raw_ids = args.get("base_ids")
    base_ids: list[str] = []
    if raw_ids is not None:
        if not isinstance(raw_ids, list):
            raise KbToolError("base_ids must be a list of base ids")
        for item in raw_ids:
            if not isinstance(item, str) or not item.strip():
                raise KbToolError("base_ids must not contain empty entries")
            if item.strip() not in base_ids:
                base_ids.append(item.strip())
        if len(base_ids) > MAX_SEARCH_BASES:
            raise KbToolError(f"base_ids must hold at most {MAX_SEARCH_BASES} entries")
    if not base_ids:
        base_ids = [str(item.get("id") or "") for item in knowledge_store.list_bases()]
        base_ids = [item for item in base_ids if item]

    warnings: list[str] = []
    hits: list[dict[str, Any]] = []
    for base_id in base_ids:
        base = knowledge_store.get_base(base_id)
        if base is None:
            warnings.append("knowledge base not found: " + base_id)
            continue
        if knowledge_store.count_chunks(base_id) == 0:
            warnings.append("knowledge base has no indexed content: " + base_id)
            continue
        candidates: list[dict[str, Any]] | None = None
        if semantic and knowledge_store.effective_embedding_model(base):
            try:
                candidates = _normalized_candidates(
                    knowledge_retrieval.search(base_id, query, limit=limit)
                )
            except Exception as error:  # noqa: BLE001 - degrade to keyword, never fail the turn
                warnings.append(
                    f"semantic search failed for {base_id} ({error}); keyword results returned"
                )
        if candidates is None:
            candidates = _fts_candidates(base_id, query, limit)
        base_name = str(base.get("name") or "")
        for candidate in candidates:
            hits.append(
                {
                    "base_id": base_id,
                    "base_name": base_name,
                    "document_id": candidate["document_id"],
                    "title": candidate["display_name"],
                    "path": candidate["path"],
                    "page": candidate["page"],
                    "heading": candidate["heading"],
                    "score": round(float(candidate["score"]), 4),
                    "content": _text(candidate["text"], limit=SNIPPET_CHARS),
                }
            )
    hits.sort(key=lambda item: float(item.get("score") or 0.0), reverse=True)
    hits = hits[:limit]
    return {
        "tool": "kb_search",
        "query": query,
        "hits": hits,
        "count": len(hits),
        "warnings": warnings,
    }


def _document_text(base_id: str, document_id: str) -> str:
    chunks = knowledge_store.get_document_chunks(
        base_id, document_id, limit=MAX_READ_CHUNKS
    )
    return "\n\n".join(
        str(chunk.get("text") or "")
        for chunk in chunks
        if str(chunk.get("text") or "").strip()
    )


def read_knowledge(args: dict[str, Any]) -> dict[str, Any]:
    base_id = _optional_base_id(args)
    if not base_id:
        raise KbToolError("base_id is required")
    base = _require_base(base_id)
    document_id = str(args.get("document_id") or "").strip()
    path = str(args.get("path") or "").strip()
    document: dict[str, Any] | None = None
    if document_id:
        document = knowledge_store.get_document(base_id, document_id)
    elif path:
        for item in knowledge_store.list_documents(base_id):
            if str(item.get("path") or "") == path:
                document = item
                break
    else:
        raise KbToolError("document_id or path is required")
    if document is None:
        raise KbToolError("document not found in this knowledge base")

    text = _document_text(base_id, str(document["id"]))
    total = len(text)
    start = _clamp_int(args.get("char_start"), default=0, minimum=0, maximum=total, label="char_start")
    requested_end = args.get("char_end")
    end = _clamp_int(
        requested_end,
        default=min(total, start + MAX_READ_CHARS),
        minimum=start,
        maximum=total,
        label="char_end",
    )
    if end <= start and total:
        end = min(total, start + MAX_READ_CHARS)
    content = text[start:end]
    truncated = end < total
    return {
        "tool": "kb_read",
        "base_id": base_id,
        "base_name": str(base.get("name") or ""),
        "document": _document_public(document),
        "total_chars": total,
        "char_start": start,
        "char_end": end,
        "content": content,
        "truncated": truncated,
        "next_char_start": end if truncated else None,
    }


def _string_list(value: Any, label: str, limit: int) -> list[str]:
    if not isinstance(value, list) or not value:
        raise KbToolError(f"{label} must be a non-empty list")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise KbToolError(f"{label} must not contain empty entries")
        result.append(item.strip())
    if len(result) > limit:
        raise KbToolError(f"{label} must hold at most {limit} entries")
    return result


def manage_knowledge(args: dict[str, Any]) -> dict[str, Any]:
    """Create a base, import files, delete documents, or re-index."""
    action = str(args.get("action") or "").strip()
    if action == "create":
        name = str(args.get("name") or "").strip()
        if not name:
            raise KbToolError("name is required for action=create")
        try:
            base = knowledge_store.create_base(name)
        except ValueError as error:
            raise KbToolError(str(error)) from error
        return {
            "tool": "kb_manage",
            "action": "create",
            "created": {"base_id": str(base["id"]), "name": str(base["name"])},
        }

    base_id = _optional_base_id(args)
    if not base_id:
        raise KbToolError("base_id is required for action=" + (action or "(missing)"))
    _require_base(base_id)

    if action == "add":
        paths = _string_list(args.get("paths"), "paths", MAX_MANAGE_PATHS)
        try:
            result = knowledge_indexer.get_indexer().add_sources(base_id, paths)
        except KeyError as error:
            raise KbToolError("knowledge base not found: " + base_id) from error
        except ValueError as error:
            raise KbToolError(str(error)) from error
        return {"tool": "kb_manage", "action": "add", "base_id": base_id, "result": result}

    if action == "delete":
        document_ids = _string_list(
            args.get("document_ids"), "document_ids", MAX_MANAGE_DOCUMENTS
        )
        deleted: list[str] = []
        not_found: list[str] = []
        for document_id in document_ids:
            if knowledge_store.delete_document(base_id, document_id):
                deleted.append(document_id)
            else:
                not_found.append(document_id)
        return {
            "tool": "kb_manage",
            "action": "delete",
            "base_id": base_id,
            "deleted": deleted,
            "not_found": not_found,
        }

    if action == "refresh":
        force = bool(args.get("force", False))
        knowledge_indexer.get_indexer().schedule(base_id, force=force)
        return {
            "tool": "kb_manage",
            "action": "refresh",
            "base_id": base_id,
            "scheduled": True,
            "force": force,
        }

    raise KbToolError(
        "action must be one of: add, create, delete, refresh"
    )
