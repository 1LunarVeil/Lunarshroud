"""Article-intent parsing and the metadata filter it enables.

Why this file exists
--------------------
Measured 2026-12-07 on the 377-chunk legal corpus: `个人信息保护法 第十七条` puts
its gold chunk **past rank 100** in pure vector search, and rank 31 after fusion.
A 0.6B embedding model reads `第十七条` as noise — it is a *label*, not a phrase.

The index already stores both halves of the answer (`chunks.heading` holds the
article, `documents.display_name` holds the statute), so the fix is a filter, not
a smarter ranking. These tests pin the parts that decide whether filtering is
*allowed* to happen, because a wrong filter is worse than no filter: it silently
hides the right answer behind a confident-looking wrong one.

Three properties, each corresponding to a way this could go wrong:

1. the numeral conversion round-trips (`第十七条` ⇄ 17), so a filter matches what
   the corpus stores regardless of how the user typed it;
2. a query naming an article **without** a document does not filter (eight
   documents share `第十七条` — guessing one would hide the others);
3. an ambiguous document name does not filter (`国家安全法` vs
   `国家安全法（2025修订版）`), for the same reason.
"""

from __future__ import annotations

import pytest
from core import knowledge_intent as ki

REAL_NAMES = [
    "中华人民共和国个人信息保护法.pdf",
    "中华人民共和国保守国家秘密法_20240227.docx",
    "中华人民共和国反间谍法.pdf",
    "中华人民共和国国家安全法.pdf",
    "中华人民共和国国家安全法（2025修订版）.pdf",
    "中华人民共和国密码法.pdf",
    "中华人民共和国数据安全法.pdf",
    "网络数据安全管理条例.docx",
]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("十七", 17),
        ("二十", 20),
        ("一百零五", 105),
        ("一千二百", 1200),
        ("十", 10),
        ("三", 3),
        ("七十三", 73),
        ("二百", 200),
        ("17", 17),
        ("", None),
        ("第", None),
    ],
)
def test_chinese_numerals_parse(text, expected):
    assert ki.chinese_to_int(text) == expected


def test_article_labels_round_trip_through_their_own_parser():
    """`article_label` exists for display, but it must agree with the parser.

    A label the parser cannot read back would make a filtered citation
    inconsistent with the lookup that produced it — and the failure would only
    show up on whichever article number happened to be written wrong.
    """
    mismatches = []
    for number in [*range(1, 130), 200, 999, 1000, 1005, 1100, 1234]:
        label = ki.article_label(number)
        parsed = ki.chinese_to_int(label[1:-1])
        if parsed != number:
            mismatches.append((number, label, parsed))
    assert not mismatches, f"label/parse disagreement: {mismatches}"


def test_a_named_article_and_document_is_filterable():
    intent = ki.parse("个人信息保护法 第十七条", document_names=REAL_NAMES)
    assert intent.article == 17
    assert intent.document_hint == "中华人民共和国个人信息保护法.pdf"
    assert intent.filterable is True


def test_arabic_article_numbers_filter_the_same_as_chinese():
    """`第17条` must not silently fall back to semantic search.

    Users type Arabic numerals; the corpus stores Chinese ones. If only the
    Chinese form parsed, this spelling would look like an ordinary question and
    lose the filter entirely — a difference the user could never attribute.
    """
    intent = ki.parse("个人信息保护法第17条", document_names=REAL_NAMES)
    assert intent.article == 17
    assert intent.filterable is True


def test_a_bare_article_number_never_filters():
    """Eight documents have a seventeenth article; picking one would hide seven.

    This is the failure mode that makes metadata filtering dangerous: the result
    *looks* like a confident answer to "第十七条" while silently answering about a
    statute the user never mentioned.
    """
    intent = ki.parse("第十七条", document_names=REAL_NAMES)
    assert intent.article == 17
    assert intent.document_hint == ""
    assert intent.filterable is False


def test_an_unversioned_query_picks_the_unversioned_document():
    """`国家安全法` names the unmarked document, and that is not ambiguity.

    The corpus has two files whose stems both normalise to `国家安全法` once the
    edition marker is separated: the original and `（2025修订版）`. The first
    version of this test asserted that the pair always cancelled each other out,
    which is wrong in a way that matters: the user asked for the statute and did
    **not** ask for the 2025 revision, so the revision is not a candidate at all.

    Filtering to the unmarked document is the correct reading. The genuinely
    ambiguous case — no version named, both versions plausible — cannot arise once
    the marker is treated as a disambiguator rather than part of the name.
    """
    intent = ki.parse("国家安全法 第三条", document_names=REAL_NAMES)
    assert intent.article == 3
    assert intent.document_hint == "中华人民共和国国家安全法.pdf"
    assert intent.filterable is True


def test_naming_a_version_selects_only_that_version():
    """And conversely: naming the edition must not fall back to the unmarked file."""
    intent = ki.parse("国家安全法（2025修订版） 第三条", document_names=REAL_NAMES)
    assert intent.filterable is True
    assert intent.document_hint == "中华人民共和国国家安全法（2025修订版）.pdf"


def test_a_shortened_statute_name_is_recognised():
    """`国家秘密法` is how people refer to `保守国家秘密法`.

    Without this, the most natural query for that document fell through to
    semantic search — the exact case the filter exists to fix. Matching is by
    suffix, so `国家秘密法` finds it while `秘密法` (a middle fragment) does not
    get treated as an alias.
    """
    intent = ki.parse("国家秘密法 第二十一条", document_names=REAL_NAMES)
    assert intent.filterable is True
    assert intent.document_hint == "中华人民共和国保守国家秘密法_20240227.docx"


def test_an_ordinary_question_is_not_filterable():
    """The filter must be invisible to normal use.

    A parser that fired on `第三章` or on the word 条 inside a sentence would send
    ordinary questions down a path that only looks at one article.
    """
    for query in (
        "处理个人信息前应当以显著方式告知哪些事项？",
        "数据安全法有哪些规定？",
        "第三章 个人信息跨境提供的规则",
    ):
        intent = ki.parse(query, document_names=REAL_NAMES)
        assert intent.filterable is False, f"{query!r} should not filter"


def test_a_paragraph_suffix_does_not_change_which_article_is_found():
    """`第十七条第二款` is still article 17 for lookup purposes.

    The corpus stores the bare article in `heading`; a filter that insisted on
    the paragraph would match nothing and quietly fall back.
    """
    intent = ki.parse("个人信息保护法 第十七条第二款", document_names=REAL_NAMES)
    assert intent.article == 17
    assert intent.article_paragraph == 2
    assert intent.filterable is True


def test_heading_matching_compares_numbers_not_strings():
    intent = ki.parse("个人信息保护法 第十七条", document_names=REAL_NAMES)
    assert intent.heading_matches("第十七条") is True
    assert intent.heading_matches("第17条") is True, (
        "a corpus re-indexed with Arabic numerals would stop matching"
    )
    assert intent.heading_matches("第十七条第二款") is True, (
        "the corpus sometimes folds the paragraph into the heading"
    )
    assert intent.heading_matches("第十八条") is False
    assert intent.heading_matches(None) is False
    assert intent.heading_matches("") is False
