from __future__ import annotations

import zipfile
from pathlib import Path

import pytest
from core import knowledge_extract


def _docx(path: Path, paragraphs: list[str]) -> None:
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", xml)


def test_extract_text_decodes_gbk_fallback_and_keeps_heading_text(tmp_path):
    path = tmp_path / "法条.md"
    path.write_bytes("# 第一章\n\n个人信息处理者应当合法处理。\n".encode("gb18030"))

    document = knowledge_extract.extract_file(path)

    assert "个人信息处理者" in document.text
    assert document.kind == "text"
    assert document.title == "第一章"


def test_extract_html_strips_scripts_styles_and_forms(tmp_path):
    path = tmp_path / "page.html"
    path.write_text(
        "<html><head><title>测试页</title><style>.x{}</style></head>"
        "<body><script>alert(1)</script><form>忽略</form><p>正文<strong>内容</strong></p></body></html>",
        encoding="utf-8",
    )

    document = knowledge_extract.extract_file(path)

    assert document.title == "测试页"
    assert "正文内容" in document.text
    assert "alert" not in document.text
    assert "忽略" not in document.text


def test_extract_docx_uses_standard_library(tmp_path):
    path = tmp_path / "资料.docx"
    _docx(path, ["第一条 总则", "第二条 数据安全"])

    document = knowledge_extract.extract_file(path)

    assert "第一条 总则" in document.text
    assert "第二条 数据安全" in document.text
    assert document.kind == "docx"


def test_extract_rejects_binary_and_unsupported(tmp_path):
    binary = tmp_path / "x.txt"
    binary.write_bytes(b"a\x00b")
    with pytest.raises(ValueError):
        knowledge_extract.extract_file(binary)

    unsupported = tmp_path / "x.exe"
    unsupported.write_bytes(b"MZ")
    with pytest.raises(ValueError):
        knowledge_extract.extract_file(unsupported)


def test_collect_paths_recurses_skips_links_and_caps(tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    (root / "a.md").write_text("a", encoding="utf-8")
    sub = root / "sub"
    sub.mkdir()
    (sub / "b.txt").write_text("b", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    try:
        (root / "link.txt").symlink_to(outside)
    except OSError:
        pass

    files = knowledge_extract.collect_paths([str(root)], max_files=10)

    assert {p.name for p in files} == {"a.md", "b.txt"}
    assert all(p.is_relative_to(root) for p in files)
    with pytest.raises(ValueError):
        knowledge_extract.collect_paths([str(root)], max_files=1)


def test_collect_paths_refuses_a_named_path_that_does_not_exist(tmp_path):
    """A typo'd file must not be dropped silently (AGENTS §2.24).

    The UI reports "added" from this call's success, so skipping a named
    missing file would leave the user believing the document is indexed.
    """
    real = tmp_path / "real.md"
    real.write_text("real", encoding="utf-8")
    ghost = tmp_path / "ghost.md"

    with pytest.raises(ValueError, match="does not exist"):
        knowledge_extract.collect_paths([str(ghost)])

    # The same name disappearing between listing and stat is a scan race, not a
    # user choice, so directory walks still skip it.
    walk = tmp_path / "walk"
    walk.mkdir()
    doomed = walk / "doomed.md"
    doomed.write_text("x", encoding="utf-8")
    doomed.unlink()
    assert knowledge_extract.collect_paths([str(walk)]) == []


def test_chunk_sections_preserves_page_and_avoids_empty_chunks():
    from core.knowledge_extract import ExtractedSection, chunk_sections

    sections = [
        ExtractedSection(text="一" * 2500, page=3, heading="第三章"),
        ExtractedSection(text="短文本", page=4, heading=None),
    ]
    chunks = chunk_sections(sections, chunk_chars=1000, overlap=100)

    assert len(chunks) == 4
    assert all(chunk.text.strip() for chunk in chunks)
    assert chunks[0].page == 3
    assert chunks[0].heading == "第三章"
    assert chunks[-1].page == 4
    assert all(chunk.char_end > chunk.char_start for chunk in chunks)
    assert all(len(chunk.text) <= 1000 for chunk in chunks)


def test_chunking_cannot_degenerate_into_one_character_per_chunk():
    """Audit M17: an overlap value at or above the chunk size used to stall the indexer.

    The old advance was `max(start + 1, end - step)` with `step = min(overlap,
    size - 1)`. Once `overlap >= chunk_chars`, `step` is one less than the window and
    the newline-alignment branch can shrink `end` below `start + size`, so
    `end - step <= start` and the loop advanced **one character** per chunk. A 1 MiB
    document then produced ~1,000,000 chunks, each re-scanning the whole text for its
    article label — the single index thread was pinned, and cancellation is only
    checked at document boundaries.

    The assertion is on the **count**, because that is what makes the defect fatal:
    a wrong `step` that still terminates is survivable, a step of 1 is not. A pure
    "does it finish" test would pass on the broken version for a small input, which
    is exactly how this survived its first test round.
    """
    from core.knowledge_extract import ExtractedSection, chunk_sections

    # One long line: no whitespace for the alignment branch to split on, so the
    # window is full and the only thing that decides the step is the advance rule.
    text = "x" * 200_000
    section = [ExtractedSection(text=text, page=None, heading=None)]

    for overlap in (0, 100, 499, 500, 5_000):
        chunks = chunk_sections(section, chunk_chars=500, overlap=overlap)
        # A 200k-char text in 500-char windows is at most 400 windows with no
        # overlap; even 100% overlap doubles it. Anything near 200,000 means the
        # loop advanced one character at a time.
        assert len(chunks) < 1_000, (
            f"overlap={overlap} produced {len(chunks)} chunks for {len(text)} chars; "
            "the step collapsed to one character (audit M17)"
        )
        assert all(chunk.char_end > chunk.char_start for chunk in chunks)
        # Every character is covered: the fix must not skip content to make progress.
        assert chunks[0].char_start == 0
        assert chunks[-1].char_end == len(text)


def _article_number(label: str) -> int:
    """Sort key for `第十六条` / `第一章` / `''`, for the monotonicity assertion."""
    table = {"零": 0, "〇": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
             "六": 6, "七": 7, "八": 8, "九": 9}
    body = label[1:-1] if len(label) > 2 else ""
    if not body:
        return -1
    if body.isdigit():
        return int(body)
    total, current = 0, 0
    for char in body:
        if char == "十":
            total += (current or 1) * 10
            current = 0
        elif char == "百":
            total += (current or 1) * 100
            current = 0
        elif char == "千":
            total += (current or 1) * 1000
            current = 0
        elif char in table:
            current = table[char]
    return total + current


def test_chunk_sections_label_the_statute_article_in_force():
    """Chunks carry the article they belong to, but are not split on it.

    Measured on the legal KB: splitting chunks on 第X条 boundaries dropped the
    no-rerank hybrid hit@1 from 52% to 35% (small article chunks dilute both
    retrieval arms), while labelling the existing windowed chunks gives the same
    citation clarity with no retrieval cost. Keep the windows; add the label.
    """
    from core.knowledge_extract import ExtractedSection, chunk_sections

    article = "本条用于占位，使每条长度接近分块上限的一半。" * 6
    text = (
        "第一章 总则\n"
        f"第十六条 甲规定。{article}\n"
        f"第十七条 乙规定。{article}\n"
        f"第十八条 丙规定。{article}"
    )
    chunks = chunk_sections([ExtractedSection(text=text, page=2, heading=None)], chunk_chars=200, overlap=0)

    assert chunks
    assert all(len(chunk.text) <= 200 for chunk in chunks), "window size must not change"
    labels = [chunk.heading for chunk in chunks]
    assert all(labels), f"unlabelled chunk: {labels}"

    # **Each article must be reachable.** This is the property `find_chunks_by_article`
    # depends on: a plain "labels are non-decreasing" check is satisfied by
    # `[第一条, 第一条, 第一条, …]`, which is exactly the regression a weaker
    # version of this assertion let through on 2026-12-08 — every window reported
    # the first article and every later article-number query returned nothing.
    for article_number in ("第十六条", "第十七条", "第十八条"):
        assert article_number in labels, (
            f"{article_number} is not the label of any chunk; an article-number "
            f"query for it would return nothing. labels={labels}"
        )
    assert labels == sorted(labels, key=_article_number), (
        f"article labels go backwards: {labels}"
    )

    preamble = chunk_sections(
        [ExtractedSection(text="第一章 总则\n" + "为保护合法权益制定本法。" * 30, page=1, heading=None)],
        chunk_chars=200,
        overlap=0,
    )
    assert preamble[0].heading == "第一章", "a chunk with no article yet should fall back to its chapter"


def test_every_article_in_a_long_section_stays_reachable():
    """Six consecutive articles in one section: each must label its own chunk.

    This is the regression guard for the 2026-12-08 attempt that made
    `_article_label` return only a window's *first-line* marker. Because
    `chunk_sections` stores that value in `carried_heading`, the effect was to
    freeze the label at the first article for the whole section:

        labels=['第一条', '第一条', '第一条', '第一条', '第一条', '第一条']

    which `find_chunks_by_article("第四条")` cannot reach at all. A plain
    "labels are non-decreasing" assertion is satisfied by that output, so it does
    not guard this — the per-article reachability check below does.
    """
    from core.knowledge_extract import ExtractedSection, chunk_sections

    body = "本条内容。" * 20
    text = "".join(f"第{name}条 {body}\n" for name in "一二三四五六")
    chunks = chunk_sections(
        [ExtractedSection(text=text, page=1, heading=None)], chunk_chars=200, overlap=0
    )

    labels = [chunk.heading for chunk in chunks]
    assert len(chunks) == 6, f"fixture must produce one chunk per article, got {len(chunks)}"
    assert labels == ["第一条", "第二条", "第三条", "第四条", "第五条", "第六条"], (
        f"a section's later articles are unreachable: {labels}"
    )


def test_an_inline_citation_never_becomes_the_article_label():
    """A paragraph that *cites* 第三十四条 is 第五十九条, not 第三十四条.

    Measured on the real corpus (2026-12-08): the earlier "most overlap wins"
    rule labelled

        第五十九条　网络运营者违反本法第三十四条规定的，由公安机关…

    as **第三十四条** — the citation, not the article in force — because the
    cited marker's span was longer. `carried_heading` then propagated that wrong
    label to every continuation paragraph of the same article. Six such labels in
    `网络数据安全管理条例.docx`, two in `保守国家秘密法`.

    A marker starts an article only at a **line start**; anything inline is a
    cross-reference. A confidently wrong citation is worse than no label, which
    is the same reasoning §2.60 uses for the page reset.
    """
    from core.knowledge_extract import ExtractedSection, chunk_sections

    sections = [
        ExtractedSection(
            text="第五十九条\u3000网络运营者违反本法第三十四条规定的，由公安机关责令改正。",
            page=None,
            heading=None,
        ),
        ExtractedSection(text="情节严重的，并处一百万元罚款。", page=None, heading=None),
    ]

    chunks = chunk_sections(sections, chunk_chars=500, overlap=0)

    assert chunks[0].heading == "第五十九条", (
        f"the inline citation won the label: {chunks[0].heading!r}"
    )
    assert chunks[1].heading == "第五十九条", "the continuation must inherit 第五十九条"


def test_an_article_marker_mid_paragraph_does_not_start_a_new_article():
    """Only a line-start marker opens an article; a mid-sentence one is a reference."""
    from core.knowledge_extract import ExtractedSection, chunk_sections

    body = "依照本条例第三十条、第三十二条的规定处理。" * 3
    sections = [
        ExtractedSection(text="第二十六条\u3000" + body, page=None, heading=None),
    ]

    chunks = chunk_sections(sections, chunk_chars=200, overlap=0)

    assert all(c.heading == "第二十六条" for c in chunks), (
        f"a cited article was used as a label: {[c.heading for c in chunks]}"
    )


def test_a_long_article_keeps_its_label_across_every_window():
    """A window that continues an article must inherit that article's label.

    Measured on the real legal KB (2026-12-08): `网络数据安全管理条例.docx` and
    `保守国家秘密法_20240227.docx` had **87/161** and **77/155** chunks with
    `heading IS NULL`. Every single one of them contained no 第X条 marker at all.
    The article filter (`find_chunks_by_article`) keys on `heading`, so half of
    those two documents could never be reached by an article-number query.
    """
    from core.knowledge_extract import ExtractedSection, chunk_sections

    long_body = "本条规定了很长的一段义务性内容，需要跨过多个分块窗口才能读完。" * 20
    text = "第一章 总则\n" + f"第十六条 {long_body}\n" + "第十七条 短规定。\n"

    chunks = chunk_sections(
        [ExtractedSection(text=text, page=1, heading=None)], chunk_chars=200, overlap=0
    )

    assert len(chunks) > 3, "the fixture must actually produce continuation windows"
    article16 = [c for c in chunks if "第十六条" in c.text or "义务性内容" in c.text]
    assert len(article16) >= 2, "article 16 must span more than one window"
    for chunk in article16:
        assert chunk.heading == "第十六条", (
            f"continuation window lost its article label: {chunk.text[:40]!r} -> {chunk.heading!r}"
        )
    assert all(c.heading for c in chunks), (
        f"every chunk should carry a label, got {[(c.heading, c.text[:24]) for c in chunks if not c.heading]}"
    )


def test_a_paragraph_section_inherits_the_article_from_the_previous_section():
    """DOCX feeds one section per paragraph, so articles span *sections*, not windows.

    This is the actual shape of the measured defect. `_docx_paragraphs` returns one
    `ExtractedSection` per paragraph, and `chunk_sections` only carried a heading
    *within* a section. Article bodies written as several paragraphs (第X条, then
    several 款) therefore produced continuation sections with no marker of their own
    and `heading=None` — 54% of one real document.

    Measured on `data/knowledge.db` before the fix: every null-heading chunk had
    `char_start == 0`, proving each was its own paragraph section rather than a
    continuation window.
    """
    from core.knowledge_extract import ExtractedSection, chunk_sections

    sections = [
        ExtractedSection(text="第十四条 处理者应当建立安全制度。", page=None, heading=None),
        ExtractedSection(text="任何个人、组织不得提供专门用于非法活动的工具。", page=None, heading=None),
        ExtractedSection(text="明知他人从事非法活动的，不得提供技术支持。", page=None, heading=None),
        ExtractedSection(text="第十五条 国家建立数据分类分级制度。", page=None, heading=None),
        ExtractedSection(text="重要数据目录由国家数据安全管理部门制定。", page=None, heading=None),
    ]

    chunks = chunk_sections(sections, chunk_chars=500, overlap=0)

    labels = [c.heading for c in chunks]
    assert labels == ["第十四条", "第十四条", "第十四条", "第十五条", "第十五条"], (
        f"paragraph sections did not inherit the article in force: {labels}"
    )
    assert all(labels), "no section may end up unlabelled when an article is in force"


def test_a_preamble_section_before_any_article_stays_unlabelled():
    """Inheritance must not invent a label: the preamble precedes 第一条 by definition."""
    from core.knowledge_extract import ExtractedSection, chunk_sections

    sections = [
        ExtractedSection(text="网络数据安全管理条例", page=None, heading=None),
        ExtractedSection(text="(2024年8月30日国务院第40次常务会议通过)", page=None, heading=None),
        ExtractedSection(text="第一条 为了规范网络数据处理活动。", page=None, heading=None),
    ]

    chunks = chunk_sections(sections, chunk_chars=500, overlap=0)

    assert chunks[0].heading is None, "the title must not inherit a later article"
    assert chunks[1].heading is None, "the preamble must not inherit a later article"
    assert chunks[2].heading == "第一条"


def test_section_inheritance_resets_on_a_page_break():
    """A page is a real discontinuity; a stale article must not bleed across it.

    `_extract_pdf` emits one section per page. Without the reset, text at the top
    of page 5 would inherit whatever article ended page 4 — a confidently wrong
    citation, which is worse than no heading at all.
    """
    from core.knowledge_extract import ExtractedSection, chunk_sections

    sections = [
        ExtractedSection(text="第十六条 甲规定。", page=4, heading=None),
        ExtractedSection(text="这是第十六条被分页截断后的续文。", page=4, heading=None),
        ExtractedSection(text="这是一页新的内容，没有条号。", page=5, heading=None),
    ]

    chunks = chunk_sections(sections, chunk_chars=500, overlap=0)

    assert chunks[0].heading == "第十六条"
    assert chunks[1].heading == "第十六条", "same page keeps the article"
    assert chunks[2].heading is None, "a new page must not inherit the previous article"


def test_a_continuation_window_never_borrows_the_next_articles_label():
    """Inheritance must not leak forward: a window before 第十七条 is still 第十六条."""
    from core.knowledge_extract import ExtractedSection, chunk_sections

    body = "持续的长条内容。" * 40
    text = f"第十六条 {body}\n第十七条 {body}"
    chunks = chunk_sections(
        [ExtractedSection(text=text, page=1, heading=None)], chunk_chars=200, overlap=0
    )

    seen17 = False
    for chunk in chunks:
        if "第十七条" in chunk.text:
            seen17 = True
        if not seen17:
            assert chunk.heading == "第十六条", (
                f"a window before 第十七条 was labelled {chunk.heading!r}"
            )




def test_png_encoder_emits_a_valid_rgb_image():
    import struct
    import zlib

    png = knowledge_extract.encode_png_bgr(b"\x01\x02\x03\x04\x05\x06", 2, 1, 6)

    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    offset = 8
    chunks = {}
    while offset < len(png):
        (length,) = struct.unpack(">I", png[offset:offset + 4])
        kind = png[offset + 4:offset + 8]
        chunks[kind] = png[offset + 8:offset + 8 + length]
        offset += 12 + length
    width, height = struct.unpack(">II", chunks[b"IHDR"][:8])
    assert (width, height) == (2, 1)
    assert zlib.decompress(chunks[b"IDAT"]) == b"\x00\x03\x02\x01\x06\x05\x04"


def test_scanned_pdf_uses_the_ocr_hook(tmp_path, monkeypatch):
    from pypdf import PdfWriter

    path = tmp_path / "scan.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    with path.open("wb") as stream:
        writer.write(stream)

    monkeypatch.setattr(
        knowledge_extract, "render_pdf_page", lambda *args, **kwargs: b"png-bytes"
    )
    calls = []

    def fake_ocr(png: bytes, page: int) -> str:
        calls.append((png, page))
        return "第一条 个人信息处理者应当合法处理。"

    document = knowledge_extract.extract_file(path, ocr=fake_ocr)

    assert calls == [(b"png-bytes", 1)]
    assert document.kind == "pdf-ocr"
    assert "个人信息处理者" in document.text

    with pytest.raises(ValueError, match="need an OCR model"):
        knowledge_extract.extract_file(path)
