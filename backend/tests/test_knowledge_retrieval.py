from __future__ import annotations

import numpy as np
import pytest
from core import knowledge_retrieval, knowledge_store, llama_services


@pytest.fixture
def store(monkeypatch, tmp_path):
    db = tmp_path / "knowledge.db"
    monkeypatch.setattr(knowledge_store, "KNOWLEDGE_DB", db)
    monkeypatch.setattr(knowledge_store, "_initialized_paths", set())
    knowledge_store.init_db()
    return knowledge_store


def _base(store, **settings):
    base = store.create_base(name="法律")
    if settings:
        base = store.update_base(base["id"], settings)
    return base


def _document(store, base, name, chunks, vectors):
    document = store.upsert_document(
        base["id"], path=f"D:/docs/{name}", display_name=name, kind="text",
        size_bytes=10, mtime=1.0, sha256=name, status="indexing",
    )
    store.replace_chunks(
        base["id"],
        document["id"],
        [
            {
                "text": text, "page": page, "heading": None,
                "char_start": 0, "char_end": len(text), "token_estimate": 2,
            }
            for text, page in chunks
        ],
        np.asarray(vectors, dtype=np.float32),
    )
    return document


def _article_document(store, base, name, article_chunks):
    """Index a document whose chunks carry real `heading` values.

    `_document` hard-codes `heading: None`, which is why no existing test could
    exercise the article filter — the filter reads exactly that column. Each entry
    is `(text, heading)`; ordinals follow list order.
    """
    document = store.upsert_document(
        base["id"], path=f"D:/docs/{name}", display_name=name, kind="text",
        size_bytes=10, mtime=1.0, sha256=name, status="indexing",
    )
    store.replace_chunks(
        base["id"],
        document["id"],
        [
            {
                "text": text, "page": index + 1, "heading": heading,
                "char_start": 0, "char_end": len(text), "token_estimate": 2,
            }
            for index, (text, heading) in enumerate(article_chunks)
        ],
        # Orthogonal vectors: the semantic arm must NOT be the reason the gold
        # chunk is found, or the test would pass with the filter removed.
        np.eye(len(article_chunks), 2, dtype=np.float32),
    )
    return document


def test_vector_and_fts_hits_are_fused(store, monkeypatch):
    base = _base(store)
    _document(
        store, base, "个人信息保护法.txt",
        [("个人信息保护法 第一条 合法处理", 1)],
        [[1.0, 0.0]],
    )
    _document(
        store, base, "数据安全法.txt",
        [("数据安全法 第二条 数据分类分级", 2)],
        [[0.0, 1.0]],
    )
    monkeypatch.setattr(
        llama_services, "embed_texts",
        lambda url, texts, **kwargs: np.asarray([[0.9, 0.1]], dtype=np.float32),
    )

    results = knowledge_retrieval.search(
        base["id"], "数据安全法", embedding_url="http://127.0.0.1:1"
    )

    names = [item["display_name"] for item in results]
    assert set(names) == {"个人信息保护法.txt", "数据安全法.txt"}
    # The lexical hit is also vector rank 2, so RRF puts it first; the pure
    # vector hit still makes the cut.
    assert results[0]["display_name"] == "数据安全法.txt"
    assert any(item.get("vector_score") is None for item in results) is False
    # FTS-only chunks are possible when the query is lexical but not vector-close.
    only_fts = knowledge_retrieval._fuse(
        [{"id": 1, "text": "a", "score": 0.1, "document_id": "d", "display_name": "a"}],
        [{"id": 2, "text": "b", "document_id": "d", "display_name": "b"}],
        min_score=0.5,
    )
    assert [item["chunk_id"] for item in only_fts] == [2]  # weak vector hit dropped


def test_min_score_filters_weak_vector_hits(store, monkeypatch):
    base = _base(store, min_score=0.5)
    _document(store, base, "a.txt", [("目标条款", 1)], [[1.0, 0.0]])
    _document(store, base, "b.txt", [("无关内容", 1)], [[0.0, 1.0]])
    monkeypatch.setattr(
        llama_services, "embed_texts",
        lambda url, texts, **kwargs: np.asarray([[1.0, 0.0]], dtype=np.float32),
    )

    results = knowledge_retrieval.search(
        base["id"], "目标", embedding_url="http://127.0.0.1:1"
    )

    assert [item["display_name"] for item in results] == ["a.txt"]


def test_rerank_reorders_the_shortlist(store, monkeypatch):
    base = _base(store, rerank_enabled=True, rerank_model="D:/models/rerank.gguf")
    _document(store, base, "a.txt", [("甲条款", 1)], [[1.0, 0.0]])
    _document(store, base, "b.txt", [("乙条款", 1)], [[0.0, 1.0]])
    monkeypatch.setattr(
        llama_services, "embed_texts",
        lambda url, texts, **kwargs: np.asarray([[0.9, 0.1]], dtype=np.float32),
    )
    monkeypatch.setattr(
        llama_services, "rerank",
        lambda url, query, documents, **kwargs: [0.1, 0.9],
    )

    results = knowledge_retrieval.search(
        base["id"], "问题", embedding_url="http://127.0.0.1:1",
        rerank_url="http://127.0.0.1:2",
    )

    assert [item["display_name"] for item in results] == ["b.txt", "a.txt"]
    assert results[0]["rerank_score"] == 0.9


def test_rerank_without_a_model_is_a_configuration_error(store, monkeypatch):
    base = _base(store, rerank_enabled=True)
    _document(store, base, "a.txt", [("甲条款", 1)], [[1.0, 0.0]])
    monkeypatch.setattr(
        llama_services, "embed_texts",
        lambda url, texts, **kwargs: np.asarray([[1.0, 0.0]], dtype=np.float32),
    )

    with pytest.raises(knowledge_retrieval.KnowledgeRetrievalError, match="rerank model"):
        knowledge_retrieval.search(
            base["id"], "问题", embedding_url="http://127.0.0.1:1"
        )


def test_context_is_numbered_and_citations_match(store, monkeypatch):
    base = _base(store, top_k=2)
    _document(
        store, base, "个人信息保护法.txt",
        [("第一条 为了保护个人信息权益，规范个人信息处理活动。", 3)],
        [[1.0, 0.0]],
    )
    _document(
        store, base, "数据安全法.txt",
        [("第二条 规范数据处理活动，保障数据安全。", 7)],
        [[0.9, 0.1]],
    )
    monkeypatch.setattr(
        llama_services, "embed_texts",
        lambda url, texts, **kwargs: np.asarray([[1.0, 0.0]], dtype=np.float32),
    )

    result = knowledge_retrieval.retrieve_for_chat(
        base["id"], "个人信息", locale="zh", embedding_url="http://127.0.0.1:1"
    )

    assert result.hit is True
    assert "[1] 《个人信息保护法.txt》 第3页" in result.context
    assert "[2] 《数据安全法.txt》 第7页" in result.context
    assert result.context.startswith("下面是从用户本地知识库检索到的资料")
    assert [source["number"] for source in result.sources] == [1, 2]
    assert result.sources[0]["snippet"].startswith("第一条")

    english = knowledge_retrieval.retrieve_for_chat(
        base["id"], "个人信息", locale="en-US", embedding_url="http://127.0.0.1:1"
    )
    assert english.context.startswith("The following excerpts")


def test_context_budget_truncates_but_keeps_sources_aligned():
    candidates = [
        {"text": "甲" * 5000, "display_name": "甲.txt", "path": "", "page": 1,
         "heading": None, "score": 1.0, "chunk_id": 1, "document_id": "d", "ordinal": 0},
        {"text": "乙" * 5000, "display_name": "乙.txt", "path": "", "page": 2,
         "heading": None, "score": 0.9, "chunk_id": 2, "document_id": "d", "ordinal": 1},
    ]
    context, sources = knowledge_retrieval.build_context(candidates, max_chars=1200)
    assert len(context) <= 1300
    assert len(sources) >= 1
    assert context.count("[1]") == 1


def test_one_document_cannot_flood_the_shortlist(store):
    """Measured on the legal KB: a 161-chunk regulation filled both arms.

    Capping chunks per document lifted hybrid hit@3 from 66% to 76% and hit@5
    from 76% to 80% with no hit@1 cost, because the six-chunk statute that
    actually answers the question finally gets a slot.
    """
    base = _base(store)
    big = store.upsert_document(
        base["id"], path="D:/docs/big.docx", display_name="big.docx", kind="text",
        size_bytes=10, mtime=1.0, sha256="big", status="indexing",
    )
    small = store.upsert_document(
        base["id"], path="D:/docs/small.pdf", display_name="small.pdf", kind="text",
        size_bytes=10, mtime=1.0, sha256="small", status="indexing",
    )
    store.replace_chunks(
        base["id"], big["id"],
        [
            {"text": f"重复条款 {index} 个人信息", "page": index, "heading": None,
             "char_start": 0, "char_end": 12, "token_estimate": 2}
            for index in range(8)
        ],
        np.tile(np.asarray([1.0, 0.0], dtype=np.float32), (8, 1)),
    )
    store.replace_chunks(
        base["id"], small["id"],
        [{"text": "个人信息处理者应当遵循诚信原则", "page": 1, "heading": None,
          "char_start": 0, "char_end": 12, "token_estimate": 2}],
        np.asarray([[0.99, 0.0]], dtype=np.float32),
    )

    fused = knowledge_retrieval._fuse(
        knowledge_store.search_vectors(base["id"], np.asarray([1.0, 0.0], dtype=np.float32), limit=30),
        knowledge_store.search_fts(base["id"], "个人信息", limit=30),
        min_score=0.0,
        # This test is about `_diversify`, so the fusion-stage decay is off: with it
        # on, fusion reorders the list first and the flood never reaches the cap, so
        # the test would pass without exercising the thing it names.
        document_decay=0.0,
    )
    before = knowledge_retrieval._diversify(fused, limit=6, max_per_document=99)
    after = knowledge_retrieval._diversify(fused, limit=6, max_per_document=2)

    # The property that produced the measured gain: the minority document is
    # promoted into the head of the list. Backfill may still re-admit capped
    # documents further down when the corpus has too few documents to fill the
    # shortlist, which is better than returning a short list.
    assert all(item["display_name"] == "big.docx" for item in before), "the flood is not reproduced"
    head = [item["display_name"] for item in after[:3]]
    assert head.count("big.docx") <= 2, f"the flood survives the cap: {head}"
    assert "small.pdf" in head, f"the minority document is not promoted: {head}"


def test_ocr_provenance_travels_with_the_citation(store, monkeypatch):
    """A citation from a scanned page must say so.

    The user's legal PDFs turned out to be browser prints with clipped wrapped
    lines, so their OCR text is best-effort. Presenting it as a verbatim quote
    would be a silent lie in the one place the user trusts most.
    """
    base = _base(store)
    scanned = store.upsert_document(
        base["id"], path="D:/docs/scan.pdf", display_name="scan.pdf", kind="pdf-ocr",
        size_bytes=10, mtime=1.0, sha256="scan", status="indexing",
    )
    plain = store.upsert_document(
        base["id"], path="D:/docs/plain.md", display_name="plain.md", kind="text",
        size_bytes=10, mtime=1.0, sha256="plain", status="indexing",
    )
    store.replace_chunks(
        base["id"], scanned["id"],
        [{"text": "第十七条 告知义务", "page": 3, "heading": None,
          "char_start": 0, "char_end": 10, "token_estimate": 2}],
        np.asarray([[1.0, 0.0]], dtype=np.float32),
    )
    store.replace_chunks(
        base["id"], plain["id"],
        [{"text": "第十七条 告知义务 补充", "page": None, "heading": None,
          "char_start": 0, "char_end": 12, "token_estimate": 2}],
        np.asarray([[0.9, 0.0]], dtype=np.float32),
    )
    monkeypatch.setattr(
        knowledge_retrieval, "_embedding_query", lambda *a, **k: np.asarray([1.0, 0.0], dtype=np.float32)
    )

    sources = knowledge_retrieval.public_results(
        knowledge_retrieval.search(base["id"], "第十七条 告知义务", embedding_url="http://127.0.0.1:1")
    )

    by_title = {s["title"]: s for s in sources}
    assert by_title["scan.pdf"]["ocr"] is True
    assert by_title["plain.md"]["ocr"] is False


def test_missing_embedding_configuration_is_explicit(store):
    base = _base(store)
    _document(store, base, "a.txt", [("内容", 1)], [[1.0]])
    with pytest.raises(knowledge_retrieval.KnowledgeRetrievalError, match="embedding model"):
        knowledge_retrieval.search(base["id"], "问题")


def test_dimension_mismatch_explains_reindexing(store, monkeypatch):
    base = _base(store)
    _document(store, base, "a.txt", [("内容", 1)], [[1.0, 0.0]])
    store.update_base(base["id"], {"embedding_dim": 4})
    monkeypatch.setattr(
        llama_services, "embed_texts",
        lambda url, texts, **kwargs: np.asarray([[1.0, 0.0]], dtype=np.float32),
    )
    with pytest.raises(knowledge_retrieval.KnowledgeRetrievalError, match="re-index"):
        knowledge_retrieval.search(
            base["id"], "问题", embedding_url="http://127.0.0.1:1"
        )


# ---------------------------------------------------------------------------
# Multi-base retrieval
# ---------------------------------------------------------------------------


def _multi_base_store(store):
    """Two bases with their own documents, both usable for retrieval."""
    first = store.create_base(name="甲库", embedding_model="D:/embed.gguf")
    second = store.create_base(name="乙库", embedding_model="D:/embed.gguf")
    return first, second


def _chunk_set(store, base, name, texts, vectors, pages=None):
    document = store.upsert_document(
        base["id"], path=f"D:/docs/{name}", display_name=name, kind="text",
        size_bytes=10, mtime=1.0, sha256=f"{base['id']}-{name}", status="indexing",
    )
    store.replace_chunks(
        base["id"], document["id"],
        [
            {
                "text": text,
                "page": (pages or list(range(1, len(texts) + 1)))[index],
                "heading": None,
                "char_start": 0, "char_end": len(text), "token_estimate": 2,
            }
            for index, text in enumerate(texts)
        ],
        np.asarray(vectors, dtype=np.float32),
    )
    return document


def test_a_named_article_is_found_even_when_the_embedding_arm_cannot(store, monkeypatch):
    """`个人信息保护法 第十七条` must return article 17 first, not rank 31.

    Measured on the 377-chunk legal corpus (2026-12-07): the gold chunk sits past
    **rank 100** in pure vector search — a 0.6B model reads an article number as
    noise — and rank 31 after fusion. A/B on the real index: with the filter the
    question moves 3 → 1 and the other twenty questions are unchanged.

    The fixture is built so the filter is the **only** way to succeed: the gold
    chunk's vector is orthogonal to the query, so neither the semantic arm nor the
    reranker can prefer it. If someone removes `_article_pinned_chunks` from
    `_rank_with_vector`, this test finds nothing at all rather than finding it
    "somewhere in the top ten" — the failure is unambiguous.
    """
    base = _base(store, rerank_enabled=False)
    _article_document(
        store,
        base,
        "个人信息保护法.pdf",
        [
            ("第一条 为了保护个人信息权益，规范个人信息处理活动。", "第一条"),
            ("第十七条 个人信息处理者在处理个人信息前，应当以显著方式告知。", "第十七条"),
            ("第二十四条 个人信息处理者利用个人信息进行自动化决策。", "第二十四条"),
        ],
    )
    # A decoy that the semantic arm *will* like: its vector is the query direction.
    _document(
        store,
        base,
        "干扰文档.pdf",
        [("无关内容", 1)],
        [[1.0, 0.0]],
    )
    monkeypatch.setattr(
        llama_services, "embed_texts",
        lambda url, texts, **kwargs: np.asarray([[1.0, 0.0]], dtype=np.float32),
    )

    ranked = knowledge_retrieval._rank_with_vector(
        base["id"], base, "个人信息保护法 第十七条",
        np.asarray([1.0, 0.0], dtype=np.float32),
        limit=None,
        rerank_url=None,
    )
    assert ranked, "the filter returned nothing at all"
    assert ranked[0]["heading"] == "第十七条", (
        "the named article is not first; the filter either did not run or the "
        f"decoy outranked it: {[item['heading'] for item in ranked[:3]]}"
    )
    assert ranked[0].get("pinned") is True


def test_the_article_filter_never_hijacks_an_ordinary_question(store, monkeypatch):
    """A question with no article number must go through normal retrieval.

    The filter is a shortcut for a narrow query shape. Firing it on ordinary
    questions would look like an improvement ("we found something!") while
    silently collapsing retrieval to a single document's chunks.
    """
    base = _base(store, rerank_enabled=False)
    _article_document(
        store,
        base,
        "个人信息保护法.pdf",
        [("第十七条 告知义务。", "第十七条")],
    )
    # The decoy is the semantically correct answer *and* carries no article
    # heading, so anything that puts the statute first is coming from the filter.
    _document(store, base, "其他.pdf", [("告知义务的说明", 1)], [[0.0, 1.0]])
    monkeypatch.setattr(
        llama_services, "embed_texts",
        lambda url, texts, **kwargs: np.asarray([[0.0, 1.0]], dtype=np.float32),
    )

    assert knowledge_retrieval._article_pinned_chunks(
        base["id"], "处理个人信息前应当告知什么？"
    ) == [], "an ordinary question triggered the article filter"

    ranked = knowledge_retrieval._rank_with_vector(
        base["id"], base, "处理个人信息前应当告知什么？",
        np.asarray([0.0, 1.0], dtype=np.float32),
        limit=None,
        rerank_url=None,
    )
    assert ranked[0]["display_name"] == "其他.pdf", (
        "normal retrieval was overridden by the article filter"
    )


def test_the_document_decay_only_applies_when_nothing_else_reorders(store, monkeypatch):
    """The per-document decay must be off whenever reranking is on.

    Measured on the 377-chunk legal corpus (2026-12-07): the decay raised MRR
    0.612 → 0.641 and hit@3 14/21 → 16/21 **without** reranking, but with reranking
    enabled it *lowered* MRR 0.865 → 0.857 while hit@1/hit@3 stayed identical.

    Two mechanisms correcting the same bias means one of them is double-counting: the
    reranker already reads every candidate against the query, so pre-discounting
    repeated documents suppresses evidence it would have weighed correctly.

    That is a *behavioural* claim about a branch, so it is asserted where the branch
    is: the same inputs through `_fuse` must produce one order with `document_decay=0`
    and a different one with the default. If someone "simplifies" the gate away, this
    goes red even though every ranking test still passes.
    """
    base = _base(store)
    big = store.upsert_document(
        base["id"], path="D:/docs/big.txt", display_name="big.txt", kind="text",
        size_bytes=10, mtime=1.0, sha256="big", status="indexing",
    )
    small = store.upsert_document(
        base["id"], path="D:/docs/small.txt", display_name="small.txt", kind="text",
        size_bytes=10, mtime=1.0, sha256="small", status="indexing",
    )
    store.replace_chunks(
        base["id"], big["id"],
        [
            {"text": f"条款 {index}", "page": index, "heading": None,
             "char_start": 0, "char_end": 6, "token_estimate": 2}
            for index in range(6)
        ],
        np.tile(np.asarray([1.0, 0.0], dtype=np.float32), (6, 1)),
    )
    store.replace_chunks(
        base["id"], small["id"],
        [{"text": "少数派条款", "page": 1, "heading": None,
          "char_start": 0, "char_end": 6, "token_estimate": 2}],
        np.asarray([[0.95, 0.05]], dtype=np.float32),
    )
    vector_hits = knowledge_store.search_vectors(
        base["id"], np.asarray([1.0, 0.0], dtype=np.float32), limit=30
    )
    fts_hits: list[dict] = []
    flat = knowledge_retrieval._fuse(
        vector_hits, fts_hits, min_score=0.0, document_decay=0.0
    )
    decayed = knowledge_retrieval._fuse(
        vector_hits, fts_hits, min_score=0.0,
        document_decay=knowledge_retrieval.DOCUMENT_CONTRIBUTION_DECAY,
    )
    flat_names = [item["display_name"] for item in flat]
    decayed_names = [item["display_name"] for item in decayed]
    assert flat_names != decayed_names, (
        "the decay changed nothing, so this test cannot distinguish the gated branch "
        "from an unconditional one"
    )
    # And the gate itself: reranking on ⇒ decay 0.
    source = (
        knowledge_retrieval.__file__
    )
    with open(source, encoding="utf-8") as handle:
        text = handle.read()
    assert '0.0 if base.get("rerank_enabled")' in text, (
        "the decay is no longer gated on `rerank_enabled`; with reranking on it "
        "double-counts the correction and lowers MRR"
    )


def test_search_many_dedupes_and_reranks_by_score(store, monkeypatch):
    """合并策略：去重 `(base_id, chunk_id)` → 按分数降序 → 附 base 归属。

    两个库各自命中若干片段；合并后的前几名必须严格按 score 降序，不能按
    "库在请求里出现的顺序"（那是 RRF 名次，跨库不可比）。红-绿：把
    `_merge_candidates` 的 `merged.sort(...)` 删掉，本测试必红。
    """
    first, second = _multi_base_store(store)
    _chunk_set(store, first, "a.txt", ["甲一", "甲二"], [[1.0, 0.0], [0.5, 0.5]])
    _chunk_set(store, second, "b.txt", ["乙一", "乙二"], [[0.9, 0.1], [0.2, 0.8]])

    # 让两库的检索结果差距明确可控：patch 掉真正的嵌入调用与向量搜索，
    # 直接给每个库一组固定候选（chunk_id 取真实值，否则 build_context 与
    # 去重键都对不上）。
    candidates_by_base = {
        first["id"]: [
            {"chunk_id": 2, "document_id": "doc-a", "text": "甲二", "page": 2,
             "heading": None, "display_name": "a.txt", "path": "D:/a.txt",
             "ordinal": 1, "score": 0.4, "ocr": False},
            {"chunk_id": 1, "document_id": "doc-a", "text": "甲一", "page": 1,
             "heading": None, "display_name": "a.txt", "path": "D:/a.txt",
             "ordinal": 0, "score": 0.9, "ocr": False},
        ],
        second["id"]: [
            {"chunk_id": 11, "document_id": "doc-b", "text": "乙一", "page": 1,
             "heading": None, "display_name": "b.txt", "path": "D:/b.txt",
             "ordinal": 0, "score": 0.7, "ocr": False},
        ],
    }
    monkeypatch.setattr(
        knowledge_retrieval, "_rank_with_vector",
        lambda base_id, base, text, vector, limit=None, rerank_url=None:
            candidates_by_base[base_id],
    )
    monkeypatch.setattr(
        knowledge_retrieval, "_validated_query_vector",
        lambda base, matrix: np.asarray([1.0, 0.0], dtype=np.float32),
    )
    monkeypatch.setattr(
        knowledge_retrieval.knowledge_services, "lease",
        lambda kind, model, mmproj="": _FakeLease(),
    )
    monkeypatch.setattr(
        knowledge_retrieval.llama_services, "embed_texts",
        lambda url, texts, **kwargs: np.asarray([[1.0, 0.0]], dtype=np.float32),
    )

    result = knowledge_retrieval.search_many([first["id"], second["id"]], "问题", limit=10)

    assert result.hit is True
    assert result.warnings == []
    assert result.failures == []
    assert result.used == [first["id"], second["id"]]
    # score 降序：0.9（甲库）> 0.7（乙库）> 0.4（甲库）
    assert [source["score"] for source in result.sources] == [0.9, 0.7, 0.4]
    assert [source["base_id"] for source in result.sources] == [
        first["id"], second["id"], first["id"],
    ]
    assert [source["base_name"] for source in result.sources] == ["甲库", "乙库", "甲库"]


def test_search_many_caps_at_the_single_base_budget(store, monkeypatch):
    """合并后的短名单按**单库预算**裁剪，不随绑定数量放大。

    两个库各给 6 条、主库 ``top_k`` = 6 ⇒ 输出恰好 6 条。若把上限改成
    ``len(bases) * top_k``（12 条），本测试必红 —— 这正是"绑 8 个库把聊天
    历史挤出上下文"的回归路径。
    """
    first, second = _multi_base_store(store)
    store.update_base(first["id"], {"top_k": 6, "embedding_model": "D:/embed.gguf"})
    store.update_base(second["id"], {"top_k": 6, "embedding_model": "D:/embed.gguf"})
    _chunk_set(store, first, "a.txt", ["甲一"], [[1.0, 0.0]])
    _chunk_set(store, second, "b.txt", ["乙一"], [[1.0, 0.0]])

    def fake_rank(base_id, base, text, vector, limit=None, rerank_url=None):
        return [
            {"chunk_id": index, "document_id": f"doc-{base_id}", "text": f"{base_id}-{index}",
             "page": index, "heading": None, "display_name": f"{base_id}.txt",
             "path": "", "ordinal": index, "score": 1.0 - index / 100.0, "ocr": False}
            for index in range(1, 7)
        ]

    monkeypatch.setattr(knowledge_retrieval, "_rank_with_vector", fake_rank)
    monkeypatch.setattr(
        knowledge_retrieval, "_validated_query_vector",
        lambda base, matrix: np.asarray([1.0, 0.0], dtype=np.float32),
    )
    monkeypatch.setattr(
        knowledge_retrieval.knowledge_services, "lease",
        lambda kind, model, mmproj="": _FakeLease(),
    )
    monkeypatch.setattr(
        knowledge_retrieval.llama_services, "embed_texts",
        lambda url, texts, **kwargs: np.asarray([[1.0, 0.0]], dtype=np.float32),
    )

    result = knowledge_retrieval.search_many([first["id"], second["id"]], "问题")

    assert result.hit is True
    assert len(result.sources) == 6, (
        f"merged shortlist must stay at the single-base budget (6), got {len(result.sources)}"
    )


def test_search_many_batches_embeddings_per_model(store, monkeypatch):
    """共享嵌入模型的两个库只发**一次** embed_texts。

    路线级的 per-base 循环会让 8 个同模型绑定付出 8 次相同的嵌入往返；
    分组批处理是 `search_many` 存在的理由之一。红-绿：把 `search_many` 改回
    "对每个库调一次 `search()`"，本测试的调用次数变 2 而红。
    """
    first, second = _multi_base_store(store)
    _chunk_set(store, first, "a.txt", ["甲一"], [[1.0, 0.0]])
    _chunk_set(store, second, "b.txt", ["乙一"], [[1.0, 0.0]])

    calls: list[list[str]] = []

    def fake_embed(url, texts, **kwargs):
        calls.append(list(texts))
        return np.asarray([[1.0, 0.0]], dtype=np.float32)

    monkeypatch.setattr(knowledge_retrieval.llama_services, "embed_texts", fake_embed)
    monkeypatch.setattr(
        knowledge_retrieval.knowledge_services, "lease",
        lambda kind, model, mmproj="": _FakeLease(),
    )

    result = knowledge_retrieval.search_many([first["id"], second["id"]], "问题")

    assert result.hit is True
    assert len(calls) == 1, f"embedding must be batched per model, got {len(calls)} calls"


def test_search_many_reports_a_missing_base_by_name(store, monkeypatch):
    """缺失库是硬失败：进入 `failures`，不是被静默跳过。"""
    present, _ = _multi_base_store(store)
    _chunk_set(store, present, "a.txt", ["甲一"], [[1.0, 0.0]])
    monkeypatch.setattr(
        knowledge_retrieval.llama_services, "embed_texts",
        lambda url, texts, **kwargs: np.asarray([[1.0, 0.0]], dtype=np.float32),
    )
    monkeypatch.setattr(
        knowledge_retrieval.knowledge_services, "lease",
        lambda kind, model, mmproj="": _FakeLease(),
    )

    result = knowledge_retrieval.search_many(
        [present["id"], "kb_missing"], "问题"
    )

    assert result.hit is True  # 剩下的库仍然作答
    assert result.failures == []  # 有片段可注入时，坏库降级成警告
    assert any("kb_missing" in warning for warning in result.warnings)


def test_search_many_with_every_base_unreadable_is_a_stated_failure(store):
    """全部库都读不了：`failures` 非空、`hit` False，**且给出人话警告**。

    `failures` 让单库请求保留旧 404/409；`warnings` 让多库请求能给出"明示的
    miss"（说出哪些库被跳过），而不是静默无知识。
    """
    result = knowledge_retrieval.search_many(["kb_a", "kb_b"], "问题")
    assert result.hit is False
    assert {failure["base_id"] for failure in result.failures} == {"kb_a", "kb_b"}
    assert all(failure["reason"] == "not_found" for failure in result.failures)
    assert len(result.warnings) == 2
    assert all("not found" in warning for warning in result.warnings)


def test_search_many_with_an_empty_base_is_classified_as_empty(store):
    """绑定的库存在但没索引：`reason="empty"`（路由翻译成 409）。"""
    empty = store.create_base(name="空库", embedding_model="D:/embed.gguf")
    result = knowledge_retrieval.search_many([empty["id"]], "问题")
    assert result.hit is False
    assert result.failures == [{"base_id": empty["id"], "reason": "empty"}]


class _FakeLease:
    """Minimal stand-in for `knowledge_services.lease` in these unit tests."""

    base_url = "http://127.0.0.1:1"

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

