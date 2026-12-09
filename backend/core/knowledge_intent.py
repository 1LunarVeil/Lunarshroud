"""Query intent parsing for the knowledge base: "which statute, which article".

Why this module exists
----------------------
Measured on the 377-chunk legal corpus (2026-12-07): the question
`个人信息保护法 第十七条` puts the gold chunk **past rank 100** in pure vector
search. A 0.6B embedding model has no idea what "第十七条" means — it reads an
article number as noise. The lexical arm does find it, but fusion then mixes it
back in with 29 semantic neighbours, and the answer lands at rank 31.

The information needed to answer this query correctly is **already in the index**
(`chunks.heading` holds `第十七条`, `documents.display_name` holds the statute
name). What is missing is a step that notices the user *named a specific article
of a specific document* and filters on those two fields instead of hoping the
ranking gets it right.

Design constraints, each from a way this could go wrong
------------------------------------------------------
1. **Pure functions, no database.** Parsing is testable without a corpus, and the
   retrieval path can decide what to do with the result. A parser that also
   queried would be untestable on the interesting cases.
2. **Never guess a document.** If the query names no document, or names more than
   one, this returns no document filter. Filtering by the *wrong* statute is worse
   than not filtering at all: it silently hides the right answer.
3. **Article numbers are compared as text, in the corpus's own form.** The index
   stores `第十七条` (Chinese numerals), and users may type `第17条` (Arabic). Both
   normalise to a comparable integer, so a filter matches either spelling without
   rewriting the stored heading.
4. **"第N条" alone is not enough.** A bare `第十七条` says nothing about *which*
   document, and the corpus has eight documents with a seventeenth article. That
   query keeps semantic retrieval; only the document+article pair earns a filter.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

#: A Chinese or Arabic article number, optionally with a sub-item suffix.
#:
#: Covers 第十七条 / 第17条 / 第十七条第二款 / 第 17 条. The suffix is captured but
#: only used for display: the corpus stores the bare article in `heading`, so
#: filtering happens on the article alone.
_ARTICLE_RE = re.compile(
    r"第\s*([0-9]{1,4}|[零〇一二三四五六七八九十百千]{1,8})\s*条"
    r"(?:\s*第\s*([0-9]{1,4}|[零〇一二三四五六七八九十百千]{1,8})\s*款)?"
)

#: Chapter / section markers. Captured so a query like "第三章 个人信息跨境" is not
#: mistaken for an article lookup, and so a heading that happens to contain one is
#: not filtered on as if it were an article.
_CHAPTER_RE = re.compile(r"第\s*([0-9]{1,4}|[零〇一二三四五六七八九十百千]{1,8})\s*[章节]")

_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000}


def chinese_to_int(text: str) -> int | None:
    """Convert `十七` / `十七` / `17` to 17. Returns None when unparseable.

    Deliberately narrow: it handles the forms legal documents actually use
    (up to 千, no 万 — no statute has a thousand-plus article body in practice,
    and a wrong large number would filter to nothing). Arabic digits pass through
    so `第17条` and `第十七条` compare equal.
    """
    raw = (text or "").strip()
    if not raw:
        return None
    if raw.isdigit():
        try:
            return int(raw)
        except ValueError:
            return None
    total = 0
    current = 0
    for char in raw:
        if char in _CN_DIGITS:
            current = _CN_DIGITS[char]
        elif char in _CN_UNITS:
            unit = _CN_UNITS[char]
            # "十七" = 1*10 + 7; a leading unit means 1 ("十" == 10).
            total += (current or 1) * unit
            current = 0
        else:
            return None
    return total + current


def article_label(number: int) -> str:
    """Render an integer as the corpus's heading form (`第十七条`).

    The index stores Chinese numerals because `_article_label` copies the marker
    out of the document text. Filtering compares normalised integers, but callers
    that need to *display* what was matched get the same spelling the citation
    will show.

    Written as an explicit digit walk rather than subtraction-with-carries: the
    carry rules ("一百零五" vs "一百一十") are where this kind of function goes
    wrong, and a straight top-down read is verifiable by eye.
    """
    if number <= 0:
        return ""
    if number > 9999:
        return f"第{number}条"
    digits = "零一二三四五六七八九"
    thousand, rest = divmod(number, 1000)
    hundred, rest = divmod(rest, 100)
    ten, one = divmod(rest, 10)
    parts: list[str] = []
    if thousand:
        parts.append(f"{digits[thousand]}千")
    if hundred:
        parts.append(f"{digits[hundred]}百")
    elif thousand and (ten or one):
        # 1005 → 一千零五: a skipped hundred still needs one 零 before the tail.
        parts.append("零")
    if ten:
        # 10–19 read as 十…, not 一十…; above that the digit is spoken.
        parts.append("十" if ten == 1 and not parts else f"{digits[ten]}十")
    elif one and parts and parts[-1] != "零":
        parts.append("零")
    if one:
        parts.append(digits[one])
    return f"第{''.join(parts)}条"


@dataclass(frozen=True)
class QueryIntent:
    """What the query asked for, as far as the index can tell.

    `article` is the normalised article number (17 for both `第十七条` and
    `第17条`). `document_hint` is the raw substring the user used to name a
    document — kept raw so the caller can decide how strict to be about matching.
    """

    article: int | None = None
    article_paragraph: int | None = None
    chapter: int | None = None
    document_hint: str = ""
    #: True when the query names an article AND a document, i.e. when metadata
    #: filtering is safe. A partial match is not enough (see module docstring).
    filterable: bool = field(default=False)

    def heading_matches(self, heading: str | None) -> bool:
        """Does one stored heading satisfy the article part of this intent?

        Compares numbers, not strings, so `第十七条` matches `第17条`. A heading
        like `第十七条第二款` still matches article 17 — the corpus sometimes folds
        the paragraph into the heading, and refusing those would drop real hits.
        """
        if self.article is None or not heading:
            return False
        match = _ARTICLE_RE.search(str(heading))
        if match is None:
            return False
        found = chinese_to_int(match.group(1))
        return found == self.article


def _normalise(text: str) -> str:
    """Full-width to half-width, collapsed whitespace, casefolded.

    Queries are pasted from documents and chat messages, so they carry `\u3000`,
    full-width digits and mixed case. Normalising once here keeps every comparison
    downstream simple.
    """
    folded = unicodedata.normalize("NFKC", str(text or ""))
    return re.sub(r"\s+", " ", folded).strip().casefold()


def _document_hint(query: str, document_names: list[str]) -> str:
    """The statute name the query mentions, if exactly one matches.

    Matching has to survive three forms the same statute takes in practice:

    - the index stores `中华人民共和国个人信息保护法.pdf`;
    - the user writes `个人信息保护法` (drops the country prefix and extension);
    - the user writes a **shortened** name: `国家秘密法` for
      `保守国家秘密法`, dropping a leading qualifier as well as the prefix.

    So a document matches when the user's phrase contains the document stem, or
    when the stem *ends with* the phrase and the phrase is at least 2 characters.
    The second rule is what catches abbreviations; without it `国家秘密法`
    matched nothing and fell back to semantic search, which is the case this
    module exists to fix.

    **Ambiguity still wins over cleverness.** If more than one document matches,
    this returns "" and the caller keeps semantic retrieval. The corpus has both
    `国家安全法.pdf` and `国家安全法（2025修订版）.pdf`; a shortened `国家安全法`
    must not silently pick one and hide the other's answer.
    """
    normalised_query = _normalise(query).replace("中华人民共和国", "")
    # Strip the article / chapter marker before name matching: the user writes
    # `国家秘密法 第二十一条`, so the phrase to compare is `国家秘密法`, not the
    # whole sentence. Leaving the marker in made every abbreviated name fail the
    # `endswith` test below.
    name_part = _ARTICLE_RE.sub(" ", normalised_query)
    name_part = _CHAPTER_RE.sub(" ", name_part)
    name_part = re.sub(r"\s+", " ", name_part).strip()
    # Strip only *leading* decoration. A blanket strip of brackets removes the
    # closing paren of an edition marker (`国家安全法(2025修订版)` → `…修订版`),
    # after which the stem is no longer a prefix of the phrase.
    name_part = name_part.lstrip(" 《〈<")
    if name_part.startswith("中华人民共和国"):
        name_part = name_part[len("中华人民共和国"):].strip()
    candidates: list[str] = []
    for name in document_names:
        stem = _normalise(name)
        for suffix in (".pdf", ".docx", ".txt", ".md", ".doc"):
            if stem.endswith(suffix):
                stem = stem[: -len(suffix)]
        stem = stem.replace("中华人民共和国", "")
        # Separate the edition marker (`（2025修订版）`) from the statute name before
        # trimming dates: an edition is metadata the user may or may not include,
        # while the name is what identifies the document.
        edition = ""
        edition_match = re.search(r"[（(]([^）)]*)[）)]", stem)
        if edition_match:
            edition = edition_match.group(1).strip()
            stem = re.sub(r"[（(][^）)]*[）)]", "", stem)
        stem = re.sub(r"[_\-]?\d{6,8}$", "", stem).strip()
        if not stem:
            continue

        # An edition marker in the query is a disambiguator: it means the user is
        # talking about a specific version, so unmarked documents must not match.
        query_edition = re.search(r"[（(]([^）)]*)[）)]", name_part)
        query_edition_text = query_edition.group(1).strip() if query_edition else ""

        matched = False
        if edition:
            # A versioned document matches only when the user named that version.
            if edition in name_part and stem in name_part:
                matched = True
        elif not query_edition_text:
            # An unmarked document against an unversioned query: the plain name must
            # appear, or the user typed a tail of it (`国家秘密法` for
            # `保守国家秘密法`).
            if stem in name_part:
                matched = True
            elif len(name_part) >= 2 and stem.endswith(name_part):
                matched = True
        # else: the query asked for a version and this document has none. Not a
        # match — the unmarked document is not the version the user named.
        if matched:
            candidates.append(name)
    if len(candidates) == 1:
        return candidates[0]
    return ""


def parse(query: str, *, document_names: list[str] | None = None) -> QueryIntent:
    """Parse one query into an intent.

    `document_names` is optional so the parser stays usable without a corpus (the
    tests that matter most are about ambiguity, and they supply their own names).
    When it is omitted, `document_hint` is empty and `filterable` is False, which
    makes the caller fall back to semantic retrieval — the pre-2026-12-07
    behaviour, never worse.
    """
    text = str(query or "")
    article: int | None = None
    paragraph: int | None = None
    match = _ARTICLE_RE.search(text)
    if match is not None:
        article = chinese_to_int(match.group(1))
        if match.group(2):
            paragraph = chinese_to_int(match.group(2))

    chapter: int | None = None
    chapter_match = _CHAPTER_RE.search(text)
    if chapter_match is not None:
        chapter = chinese_to_int(chapter_match.group(1))

    hint = _document_hint(text, document_names or [])
    return QueryIntent(
        article=article,
        article_paragraph=paragraph,
        chapter=chapter,
        document_hint=hint,
        # Both halves are required. An article with no document cannot be filtered
        # (eight documents share `第十七条`), and a document with no article is
        # already well served by ordinary retrieval.
        filterable=bool(article and hint),
    )
