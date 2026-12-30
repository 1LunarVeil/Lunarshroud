from __future__ import annotations

import secrets
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# 运行期生成的会话令牌，不是凭据（说明见 test_chat_api.py 同一处）。
AUTH_TOKEN = f"knowledge-it-{secrets.token_hex(16)}"
AUTH_HEADERS = {"X-LunarShroud-Token": AUTH_TOKEN}


@pytest.fixture
def knowledge_client(monkeypatch, tmp_path):
    import config
    import main
    from core import knowledge_indexer, knowledge_store

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "CONFIG_FILE", data_dir / "config.json")
    monkeypatch.setattr(knowledge_store, "KNOWLEDGE_DB", data_dir / "knowledge.db")
    monkeypatch.setattr(knowledge_store, "_initialized_paths", set())
    monkeypatch.setattr(main, "SESSION_TOKEN", AUTH_TOKEN)
    monkeypatch.setattr(main, "SESSION_ID", "knowledge-session")
    monkeypatch.setattr(main, "INSECURE_DEV_MODE", False)

    indexer = knowledge_indexer.KnowledgeIndexer()
    scheduled = []
    monkeypatch.setattr(
        indexer, "schedule", lambda base_id, force=False: scheduled.append((base_id, force))
    )
    cancelled = []
    monkeypatch.setattr(indexer, "cancel", lambda base_id: cancelled.append(base_id))
    monkeypatch.setattr(knowledge_indexer, "get_indexer", lambda: indexer)
    try:
        with TestClient(main.app, headers=AUTH_HEADERS) as client:
            yield client, main, scheduled, cancelled, tmp_path
    finally:
        indexer.shutdown()


def _create(client, **settings):
    body = {"name": "法律", **settings}
    response = client.post("/api/knowledge", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def test_knowledge_crud_and_validation(knowledge_client):
    client, _, _, _, _ = knowledge_client
    base = _create(
        client,
        description="本地法条",
        embedding_model="D:/models/embed.gguf",
        top_k=8,
        rerank_enabled=True,
        rerank_model="D:/models/rerank.gguf",
    )
    assert base["top_k"] == 8
    assert base["rerank_enabled"] is True
    assert base["rerank_model"] == "D:/models/rerank.gguf"

    listed = client.get("/api/knowledge").json()["bases"]
    assert [item["id"] for item in listed] == [base["id"]]
    detail = client.get(f"/api/knowledge/{base['id']}").json()
    assert detail["base"]["name"] == "法律"
    assert detail["documents"] == []

    patched = client.patch(f"/api/knowledge/{base['id']}", json={"chunk_chars": 900})
    assert patched.status_code == 200
    assert patched.json()["chunk_chars"] == 900
    assert client.patch(f"/api/knowledge/{base['id']}", json={"top_k": 99}).status_code == 400
    assert client.patch(
        f"/api/knowledge/{base['id']}", json={"unknown": 1}
    ).status_code == 400
    assert client.patch("/api/knowledge/missing", json={"top_k": 3}).status_code == 404

    assert client.post("/api/knowledge", json={"description": "no name"}).status_code == 400
    assert client.post("/api/knowledge", json={"name": "x", "top_k": "many"}).status_code == 400

    assert client.delete(f"/api/knowledge/{base['id']}").status_code == 200
    assert client.get(f"/api/knowledge/{base['id']}").status_code == 404
    assert client.delete(f"/api/knowledge/{base['id']}").status_code == 404


def test_document_endpoints_add_list_and_delete(knowledge_client):
    client, _, scheduled, _, tmp_path = knowledge_client
    base = _create(client, embedding_model="D:/models/embed.gguf")
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "a.txt").write_text("第一条", encoding="utf-8")
    (folder / "b.md").write_text("# 第二条", encoding="utf-8")

    added = client.post(
        f"/api/knowledge/{base['id']}/documents", json={"paths": [str(folder)]}
    )
    assert added.status_code == 200
    assert added.json()["added"] == 2
    assert scheduled == [(base["id"], False)]

    detail = client.get(f"/api/knowledge/{base['id']}").json()
    assert {doc["display_name"] for doc in detail["documents"]} == {"a.txt", "b.md"}
    document_id = detail["documents"][0]["id"]
    assert client.get(
        f"/api/knowledge/{base['id']}/documents/{document_id}/chunks"
    ).status_code == 200

    assert client.post(
        f"/api/knowledge/{base['id']}/documents", json={"paths": ["relative.txt"]}
    ).status_code == 400
    assert client.post(
        "/api/knowledge/missing/documents", json={"paths": [str(folder)]}
    ).status_code == 404

    assert client.delete(
        f"/api/knowledge/{base['id']}/documents/{document_id}"
    ).status_code == 200
    assert client.delete(
        f"/api/knowledge/{base['id']}/documents/{document_id}"
    ).status_code == 404


def test_index_cancel_and_search_routes(knowledge_client, monkeypatch):
    client, main, scheduled, cancelled, _ = knowledge_client
    from core import knowledge_store

    base = _create(client, embedding_model="D:/models/embed.gguf")
    assert client.post(f"/api/knowledge/{base['id']}/index", json={"force": True}).status_code == 200
    assert scheduled[-1] == (base["id"], True)
    assert client.post(f"/api/knowledge/{base['id']}/cancel").status_code == 200
    assert cancelled == [base["id"]]

    assert client.get(
        f"/api/knowledge/{base['id']}/search", params={"q": "个人信息"}
    ).status_code == 409

    document = knowledge_store.upsert_document(
        base["id"], path="D:/docs/a.txt", display_name="a.txt", kind="text",
        size_bytes=1, mtime=1.0, sha256="h", status="indexing",
    )
    knowledge_store.replace_chunks(
        base["id"], document["id"],
        [{"text": "个人信息保护", "page": 1, "heading": None, "char_start": 0,
          "char_end": 6, "token_estimate": 2}],
        [[1.0, 0.0]],
    )
    monkeypatch.setattr(
        main.knowledge_retrieval, "search",
        lambda base_id, query, limit=None: [{
            "chunk_id": 1, "document_id": document["id"], "text": "个人信息保护",
            "page": 1, "heading": None, "display_name": "a.txt",
            "path": "D:/docs/a.txt", "ordinal": 0, "score": 0.9,
        }],
    )
    response = client.get(
        f"/api/knowledge/{base['id']}/search", params={"q": "个人信息"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    assert body["results"][0]["title"] == "a.txt"
    assert body["results"][0]["number"] == 1

    assert client.post("/api/knowledge/services/unload").status_code == 200


def _chunk(text: str, *, heading: str | None = None, page: int = 1) -> dict:
    return {
        "text": text,
        "page": page,
        "heading": heading,
        "char_start": 0,
        "char_end": len(text),
        "token_estimate": max(1, len(text) // 2),
    }


def test_services_status_lists_only_kb_instances_and_unload_releases_idle(
    knowledge_client, monkeypatch
):
    """The chat-home unload pill reads status and posts unload; pin both routes.

    ``status`` must expose only the ``[KB] `` managed processes (with their kind,
    name and port) and never unrelated running chat models. ``unload`` must ask
    ``release_idle(0.0)`` — the lease-aware path — and return the released count
    so the UI can tell "unloaded" from "still busy" instead of faking success.
    """
    from types import SimpleNamespace

    from core import knowledge_services
    from core.process_manager import InstanceStatus

    client, main, _, _, _ = knowledge_client
    instances = [
        SimpleNamespace(
            id="kb-embedding",
            name="[KB] Embedding bge.gguf",
            status=InstanceStatus.RUNNING,
            port=9932,
        ),
        SimpleNamespace(
            id="kb-rerank",
            name="[KB] Rerank bge-reranker.gguf",
            status=InstanceStatus.RUNNING,
            port=9933,
        ),
        SimpleNamespace(
            id="chat-1",
            name="Demo chat",
            status=InstanceStatus.RUNNING,
            port=9931,
        ),
    ]

    class _ProcessManager:
        def list_instances(self):
            return list(instances)

    monkeypatch.setattr(main, "get_process_manager", lambda: _ProcessManager())

    response = client.get("/api/knowledge/services/status")
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 2
    assert [
        (
            service["instance_id"],
            service["kind"],
            service["name"],
            service["status"],
            service["port"],
        )
        for service in body["services"]
    ] == [
        ("kb-embedding", "embedding", "[KB] Embedding bge.gguf", "running", 9932),
        ("kb-rerank", "rerank", "[KB] Rerank bge-reranker.gguf", "running", 9933),
    ]

    seen: list[float] = []

    def fake_release_idle(max_idle: float = knowledge_services.IDLE_UNLOAD_SECONDS) -> int:
        seen.append(max_idle)
        return 2

    monkeypatch.setattr(knowledge_services, "release_idle", fake_release_idle)
    unloaded = client.post("/api/knowledge/services/unload")
    assert unloaded.status_code == 200
    assert unloaded.json() == {"released": 2}
    assert seen == [0.0]


def test_detail_flags_only_unlabelled_line_start_article_chunks_without_writing(
    knowledge_client, monkeypatch
):
    client, _, scheduled, _, _ = knowledge_client
    from core import knowledge_store

    base = _create(client)
    empty = client.get(f"/api/knowledge/{base['id']}")
    assert empty.status_code == 200
    assert empty.json()["legacy_article_chunks"] == 0

    document = knowledge_store.upsert_document(
        base["id"],
        path="D:/docs/old-index.docx",
        display_name="old-index.docx",
        kind="docx",
        size_bytes=100,
        mtime=1.0,
        sha256="old-index",
        status="indexing",
    )
    knowledge_store.replace_chunks(
        base["id"],
        document["id"],
        [
            _chunk("第十七条 个人信息处理者处理个人信息，应当遵循合法、正当、必要原则。"),
            _chunk("前言\n　第二十条　国家机关处理个人信息的活动，适用本法。", heading=""),
            _chunk("依据第十七条规定，处理个人信息应当具有明确、合理的目的。"),
            _chunk("这是一段普通文字，不包含法条编号。"),
            _chunk("第一条 为了保护个人信息权益，规范个人信息处理活动。", heading="第一条"),
            _chunk("第一章 总则"),
            _chunk("前款规定的处理目的应当明确、合理。"),
        ],
        None,
    )
    before = knowledge_store.get_document_chunks(base["id"], document["id"])
    detail = client.get(f"/api/knowledge/{base['id']}")
    assert detail.status_code == 200
    assert detail.json()["legacy_article_chunks"] == 2
    after = knowledge_store.get_document_chunks(base["id"], document["id"])
    assert after == before, "旧索引诊断必须是只读的，不得改写 chunk"
    assert scheduled == [], "诊断不得自动调度重建"
    listed = client.get("/api/knowledge").json()["bases"]
    assert "legacy_article_chunks" not in listed[0], "列表热路径不应做全表扫描"

    def fail_if_list_scans(*_args, **_kwargs):
        raise AssertionError("list endpoint must not run the legacy chunk scan")

    monkeypatch.setattr(knowledge_store, "count_legacy_article_chunks", fail_if_list_scans)
    assert client.get("/api/knowledge").status_code == 200


def test_legacy_article_count_clears_after_relabel_and_handles_indexing_or_error(
    knowledge_client,
):
    client, _, _, _, _ = knowledge_client
    from core import knowledge_store

    base = _create(client)
    document = knowledge_store.upsert_document(
        base["id"],
        path="D:/docs/rebuild.docx",
        display_name="rebuild.docx",
        kind="docx",
        size_bytes=50,
        mtime=1.0,
        sha256="rebuild",
        status="indexing",
    )
    knowledge_store.replace_chunks(
        base["id"],
        document["id"],
        [_chunk("第十七条 个人信息处理者应当依法处理个人信息。")],
        None,
    )
    knowledge_store.set_base_status(base["id"], "indexing", progress=20)
    indexing = client.get(f"/api/knowledge/{base['id']}")
    assert indexing.status_code == 200
    assert indexing.json()["legacy_article_chunks"] == 1

    knowledge_store.replace_chunks(
        base["id"],
        document["id"],
        [_chunk("第十七条 个人信息处理者应当依法处理个人信息。", heading="第十七条")],
        None,
    )
    knowledge_store.set_base_status(base["id"], "idle", progress=100)
    rebuilt = client.get(f"/api/knowledge/{base['id']}")
    assert rebuilt.status_code == 200
    assert rebuilt.json()["legacy_article_chunks"] == 0

    broken = knowledge_store.upsert_document(
        base["id"],
        path="D:/docs/broken.txt",
        display_name="broken.txt",
        kind="text",
        size_bytes=5,
        mtime=1.0,
        sha256="broken",
        status="error",
    )
    knowledge_store.set_document_status(base["id"], broken["id"], "error", error="boom")
    knowledge_store.set_base_status(base["id"], "error", progress=100, message="1 failed")
    failed = client.get(f"/api/knowledge/{base['id']}")
    assert failed.status_code == 200
    assert failed.json()["legacy_article_chunks"] == 0


def test_legacy_article_detection_false_positive_edges_and_large_index(
    knowledge_client,
):
    client, _, _, _, _ = knowledge_client
    import time

    from core import knowledge_store

    base = _create(client)
    edge_doc = knowledge_store.upsert_document(
        base["id"],
        path="D:/docs/edges.txt",
        display_name="edges.txt",
        kind="text",
        size_bytes=100,
        mtime=1.0,
        sha256="edges",
        status="indexing",
    )
    knowledge_store.replace_chunks(
        base["id"],
        edge_doc["id"],
        [
            _chunk("第十二条：个人信息处理者应当依法处理个人信息。", heading="　"),
            _chunk("　第二十条　国家机关处理个人信息的活动，适用本法。", heading=""),
            _chunk("依据第十七条规定，处理个人信息应当具有明确目的。"),
            _chunk("第一 条不是标准条号标记，也不是行首条号。"),
            _chunk("第二章 数据安全制度"),
            _chunk("1. 第十七条 这是一个带编号的普通列表。"),
            _chunk("普通文字\n其中提到第十七条但没有行首标记。"),
            _chunk("第十二条", heading="第十二条"),
        ],
        None,
    )
    assert knowledge_store.count_legacy_article_chunks(base["id"]) == 2

    large_doc = knowledge_store.upsert_document(
        base["id"],
        path="D:/docs/large.txt",
        display_name="large.txt",
        kind="text",
        size_bytes=500_000,
        mtime=1.0,
        sha256="large",
        status="indexing",
    )
    chunks = [
        _chunk(f"普通文本片段 {index}，不包含任何法条编号。") for index in range(3000)
    ]
    chunks.extend(
        [
            _chunk("第101条 示例条文第一段。"),
            _chunk("第102条 示例条文第二段。"),
            _chunk("第103条 示例条文第三段。"),
        ]
    )
    knowledge_store.replace_chunks(base["id"], large_doc["id"], chunks, None)
    started = time.perf_counter()
    count = knowledge_store.count_legacy_article_chunks(base["id"])
    elapsed = time.perf_counter() - started
    assert count == 5
    assert elapsed < 5.0, f"3008 chunks took {elapsed:.2f}s; detail scan became too slow"
    detail = client.get(f"/api/knowledge/{base['id']}")
    assert detail.status_code == 200
    assert detail.json()["legacy_article_chunks"] == 5
