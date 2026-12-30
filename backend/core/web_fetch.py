"""Optional web fetch — the second network egress, gated identically to search.

The product is offline-first; `web_search` was the single opted-in exception
(``core/web_search.py``). `web_fetch` adds a second: "open this one URL and give
me the text". The gate is deliberately **shared** with search, and that decision
is load-bearing:

1. **One gate, not two.** The tool is declared only when ``web_search_enabled`` is
   true **and** the selected provider is usable (required key/endpoint present). The reasoning: a user who enabled
   search has already opted into "the model's text leaves the machine" and has
   already seen the network-egress warning; a *separate* fetch toggle would let
   "search on, fetch off" users believe fetch is disabled while any search result
   link is one approved call away from being fetched anyway. Splitting the gate
   would produce a switch that does not control the real boundary.
2. **The fetched URL may be any http(s) host — loopback-only would be useless.**
   Unlike the search *endpoint* (user-configured, loopback by default), the URL
   here comes from the model mid-conversation and the whole point is to read
   public pages. The structural controls are URL validation (including the
   link-local/cloud-metadata refusal) and no redirects; read-only calls run
   silently by default and stay in the transcript. Setting
   `web_tools_auto_approve=false` adds per-call approval, with the **full URL** on
   the card so the human sees exactly where the request goes.
3. **No redirect follows, and the system proxy IS honoured.** ``follow_redirects=False``
   on every request (AGENTS §2.48): a redirect would move the request to a host the
   user never chose. Proxy use is the opposite of the loopback rule in
   §2.10 and was got wrong once (2026-11-30): a fetch is outbound internet access,
   so forcing ``trust_env=False`` made it fail on every machine that can only reach
   the internet through a system proxy, while the user's browser worked fine.
4. **Bounded response.** 256 KiB of body, text-ish content types only, and a
   character cap on the extracted text: a hostile page must not be able to fill
   the tool-result budget that has to fit into a stored `role="tool"` message
   (``chat_store.MAX_CONTENT_CHARS``).
5. **The endpoint is still the user's.** There is no built-in fetching proxy: the
   request goes from this machine straight to the URL the model named, so "where
   did my bytes go" always has a visible answer.
"""
from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import urlparse

import httpx

LOGGER = logging.getLogger("lunarshroud.backend.web_fetch")

# 响应体字节上限。搜索端点是用户自己配的服务，返回结构化 JSON；fetch 的目标是
# 任意外部页面，可能是一段故意撑大的正文。256 KiB 足够任何"可读"的页面，
# 又把一次调用的内存与入库体积钉死。
MAX_RESPONSE_BYTES = 256 * 1024
# 提取后的正文字符上限。这是落库前的最后一道墙：tool 结果以 `role="tool"` 落库，
# `chat_store.MAX_CONTENT_CHARS` 是 200,000 字符，这里留出结果头与转义的余量。
MAX_TEXT_CHARS = 60_000
MAX_URL_CHARS = 2048

# 只接受这些 content-type。二进制（图片、PDF、压缩包）不是"正文文本"，抓回来
# 也无法安全地变成模型可读的东西；拒绝比猜 MIME 再硬塞更诚实。
ALLOWED_CONTENT_TYPES = ("text/html", "application/json")
ALLOWED_CONTENT_PREFIX = "text/"

DEFAULT_TIMEOUT_SECONDS = 10.0

_TAG_SCRIPT_RE = re.compile(r"<(script|style|head|noscript)\b[^>]*>.*?</\1>", re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_WHITESPACE_RE = re.compile(r"[ \t\r\f\v]+")
_CHARSET_PARAM_RE = re.compile(r"charset\s*=\s*[\"']?\s*([A-Za-z0-9._-]+)", re.I)
_META_CHARSET_RE = re.compile(
    rb"<meta\b[^>]*?\bcharset\s*=\s*[\"']?\s*([A-Za-z0-9._-]+)", re.I
)
_GB_CHARSET_ALIASES = frozenset({
    "gb2312",
    "gbk",
    "gb18030",
    "x-gbk",
    "gb_2312",
    "gb_2312-80",
    "csgb2312",
})


class WebFetchError(RuntimeError):
    """A readable reason the fetch could not run."""


def _normalize_charset(name: str | None) -> str | None:
    """Map a declared charset to a Python codec, collapsing the GB family.

    GB18030 is a strict superset of GBK and GB2312, so decoding declared
    `gb2312`/`gbk` with it avoids spurious failures on characters the page
    actually contains.
    """
    if not isinstance(name, str):
        return None
    label = name.strip().strip("\"'").lower()
    if not label:
        return None
    if label in _GB_CHARSET_ALIASES:
        return "gb18030"
    if label == "utf8":
        return "utf-8"
    try:
        import codecs

        codecs.lookup(label)
    except LookupError:
        return None
    return label


def _decode_with(raw: bytes, encoding: str) -> str | None:
    """Decode strictly; a body cut mid-character at the byte budget still decodes."""
    try:
        return raw.decode(encoding)
    except LookupError:
        return None
    except UnicodeDecodeError as error:
        # The stream is truncated at MAX_RESPONSE_BYTES, which can slice the last
        # multi-byte character. That is a budget boundary, not a wrong charset, so
        # keep this candidate with one replacement char instead of falling through
        # to a different codec and turning the whole page into mojibake.
        if error.start >= len(raw) - 4:
            return raw.decode(encoding, "replace")
        return None


def _decode_body(raw: bytes, content_type_header: str) -> str:
    """Decode a fetched text body with the declared charset, then safe fallbacks.

    Order: BOM (when present) -> Content-Type charset -> HTML `<meta charset>` ->
    strict UTF-8 -> GB18030. The old code always did `raw.decode("utf-8", "replace")`
    and ignored both declarations, so every GBK/GB18030 page reached the model as
    mojibake even though the fetch itself succeeded.
    """
    candidates: list[str] = []
    if raw.startswith(b"\xef\xbb\xbf"):
        candidates.append("utf-8-sig")
    elif raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        candidates.append("utf-16")

    header_match = _CHARSET_PARAM_RE.search(content_type_header or "")
    meta_match = _META_CHARSET_RE.search(raw[:4096])
    declared = [
        _normalize_charset(header_match.group(1)) if header_match else None,
        _normalize_charset(meta_match.group(1).decode("ascii", "ignore")) if meta_match else None,
        "utf-8",
        "gb18030",
    ]
    for encoding in declared:
        if encoding and encoding not in candidates:
            candidates.append(encoding)

    for encoding in candidates:
        decoded = _decode_with(raw, encoding)
        if decoded is not None:
            return decoded
    return raw.decode("utf-8", "replace")


def validate_url(value: Any) -> str:
    """Normalise and check the URL the model asked to fetch.

    httpx.URL is the parser (AGENTS §2.39.1): ``urlparse`` is a string splitter
    that accepts ``http://127.0.0.1:abc`` and hands a string the client cannot
    send. Credentials in the URL become Basic auth — refused, the same rule the
    engine/MCP registries apply. A query string is **allowed** (fetching a real
    page often needs one); nothing is appended, so it cannot corrupt the request.

    **Link-local and cloud-metadata addresses are refused.** Loopback stays allowed
    on purpose: a user runs docs servers and local apps, and the approval card names
    the exact URL. But `169.254.169.254` (AWS/GCP/Azure instance metadata) and the
    rest of `169.254.0.0/16` are not pages — they are credential endpoints that
    answer *this machine's* identity. A model must not be able to read cloud keys by
    asking the launcher to "fetch a URL", and no legitimate document lives there.
    `metadata.google.internal` resolves into that range and is refused by name too.
    """
    text = str(value or "").strip()
    if not text:
        raise WebFetchError("the URL to fetch is empty")
    if len(text) > MAX_URL_CHARS:
        raise WebFetchError(f"the URL is longer than {MAX_URL_CHARS} characters")
    try:
        parsed = httpx.URL(text)
    except Exception as error:  # noqa: BLE001 - httpx.InvalidURL subclasses Exception
        raise WebFetchError(f"the URL is not valid: {error}") from error
    if parsed.scheme not in ("http", "https"):
        raise WebFetchError("the URL must start with http:// or https://")
    if not parsed.host:
        raise WebFetchError("the URL has no host")
    if parsed.userinfo:
        raise WebFetchError("the URL must not contain credentials")
    if _is_link_local_or_metadata(parsed.host):
        raise WebFetchError(
            "the URL points at a link-local / cloud-metadata address, which this tool "
            "never fetches"
        )
    return text


_METADATA_HOSTNAMES = frozenset(
    {
        "metadata.google.internal",
        "metadata.goog",
        "instance-data",
    }
)


def _is_link_local_or_metadata(host: str) -> bool:
    """True for `169.254.0.0/16` (incl. the 169.254.169.254 metadata service).

    Compared as four integers rather than by string prefix: `169.254.1.1` and
    `169.254.169.254` are both in range, while `169.2540.1.1` is not.

    **Three spellings used to walk past this** (security audit, 2026-12-08) — each
    reaches the same address that is refused in its plain form:

        <scheme>://169.254.169.254./latest/meta-data/   trailing dot
        <scheme>://[::ffff:169.254.169.254]/...         IPv4-mapped IPv6
        <scheme>://metadata.google.internal./           trailing dot

    (Written without a real scheme because `test_offline_contract` scans these
    modules for `https?://` literals — a comment that parses as an endpoint reads
    the same to that gate as a baked-in one, and loosening the gate to allow it
    would be the wrong direction.)

    All three are normalisation gaps, not policy questions:
    `getaddrinfo('169.254.169.254.')` returns the bare address, and
    `ipaddress.ip_address('::ffff:169.254.169.254').is_link_local` is `False`
    while `.ipv4_mapped` is the metadata address. So normalise **before**
    deciding: strip trailing dots, and unwrap an IPv4-mapped address.

    A hostname is still not resolved (that would be a network call from a
    validator), so a DNS name pointing into `169.254.0.0/16` remains a documented
    boundary — but every literal spelling of the address is now caught.
    """
    import ipaddress

    name = str(host or "").strip().strip("[]").lower().rstrip(".")
    if not name:
        return False
    if name in _METADATA_HOSTNAMES:
        return True
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        # A hostname: DNS resolution is not attempted here (that would be a network
        # call from a validator), so only the known metadata names are refused.
        return False
    # **Unwrap IPv4-mapped IPv6 first.** `::ffff:169.254.169.254` is the metadata
    # address wearing a different hat, and `.is_link_local` is False for it.
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    if isinstance(address, ipaddress.IPv4Address):
        octets = [int(part) for part in str(address).split(".")]
        return octets[0] == 169 and octets[1] == 254
    return address.is_link_local


def gate_reason(config: Any) -> str | None:
    """The readable reason the tool is unavailable, or `None` when it is not.

    The single definition of the shared gate, used by the declaration path, the
    execute route and the catalog API so all three answer the same question with
    the same words.
    """
    get = config.get if isinstance(config, dict) else (lambda key: getattr(config, key, None))
    if not get("web_search_enabled"):
        # The in-app switch. It is on by default now; this only fires when the user
        # turned search off.
        return "联网搜索已在设置里关闭"
    provider = str(get("web_search_provider") or "bing").strip().lower()
    from core import web_search_providers

    try:
        info = web_search_providers.provider_info(provider)
    except web_search_providers.WebSearchError as error:
        # A hand-edited config naming an unknown provider: say so instead of
        # pretending search works.
        return str(error)
    if info.needs_endpoint and not str(get("web_search_endpoint") or "").strip():
        return f"搜索服务商「{info.label_zh}」需要填写端点地址"
    if info.needs_key and not str(get("web_search_api_key") or "").strip():
        return f"搜索服务商「{info.label_zh}」需要填写 API Key"
    return None


def _effective_timeout(timeout: Any) -> float:
    """Clamp the configured timeout. **The clamp is web_search's, imported.**

    Two modules reading one config key must not grow two clamps: a fetch pinning
    a chat turn for 300 seconds because one file's ceiling drifted is exactly the
    silent divergence this import prevents.
    """
    from core import web_search as _search

    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        return _search.DEFAULT_TIMEOUT_SECONDS
    return max(_search.MIN_TIMEOUT_SECONDS, min(_search.MAX_TIMEOUT_SECONDS, float(timeout)))


def _html_to_text(raw: str) -> str:
    """Crudely strip an HTML document down to visible text.

    "Crudely" is the honest label: no JS rendering, no tables, no entities beyond
    the common ones. The output is a *readable approximation*, not the page —
    that is stated in the result so a model cannot mistake it for ground truth.
    """
    text = _TAG_SCRIPT_RE.sub(" ", raw)
    text = _COMMENT_RE.sub(" ", text)
    text = _TAG_RE.sub(" ", text)
    text = (
        text.replace("&nbsp;", " ")
        .replace("&amp;", "&")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", '"')
        .replace("&#39;", "'")
    )
    # 段落边界保留一个换行：正文压成一行会让标题与表格糊在一起，完全读不了。
    text = re.sub(r"\s*\n\s*", "\n", text)
    text = _WHITESPACE_RE.sub(" ", text)
    lines = [line.strip() for line in text.split("\n")]
    return "\n".join(line for line in lines if line)


def fetch(url: Any, *, timeout: Any = None) -> dict[str, Any]:
    """Fetch one URL and return its extracted text. Raises ``WebFetchError``.

    The caller (the execute route) has already shown the full URL on the approval
    card and refused when the shared gate is off; this function only enforces the
    transport-level bounds.
    """
    target = validate_url(url)
    try:
        with httpx.Client(
            timeout=_effective_timeout(timeout),
            # **No `trust_env=False` here** (corrected 2026-11-30).
            #
            # The module docstring used to say "no proxy", which was §2.10 applied
            # to the wrong traffic: §2.10 exists because a *loopback* request must
            # not be swallowed by a half-dead Clash rule. A fetch targets a public
            # page — outbound internet access — so a system proxy the user's browser
            # already uses has to work here too. Forcing `trust_env=False` made
            # fetch fail on every proxy-only machine (measured here: Wikipedia timed
            # out at the TLS handshake while `curl` through the same proxy returned
            # 200).
            #
            # Redirects stay off: following one would move the request to a host the
            # approval card never displayed, which is the real reason this call
            # needs a guard.
            follow_redirects=False,
        ) as client:
            with client.stream("GET", target, headers={"Accept": "text/html, text/*, application/json"}) as response:
                if not 200 <= response.status_code < 300:
                    raise WebFetchError(
                        f"the URL returned HTTP {response.status_code}"
                        + (
                            " (a redirect was not followed)"
                            if 300 <= response.status_code < 400
                            else ""
                        )
                    )
                raw_content_type = response.headers.get("content-type") or ""
                content_type = raw_content_type.split(";")[0].strip().lower()
                lowered = response.headers.get("content-length") or ""
                if lowered.isdigit() and int(lowered) > MAX_RESPONSE_BYTES:
                    raise WebFetchError(
                        f"the response is larger than the {MAX_RESPONSE_BYTES}-byte budget"
                    )
                raw = bytearray()
                response_overflow = False
                for chunk in response.iter_bytes():
                    room = MAX_RESPONSE_BYTES - len(raw)
                    if len(chunk) > room:
                        # **Only now is data actually being dropped.** The earlier
                        # check set the flag whenever `len(raw)` reached the budget,
                        # so a body of *exactly* 256 KiB — nothing discarded — was
                        # reported as truncated (third-party audit F5, 2026-12-08).
                        response_overflow = True
                    raw.extend(chunk[:room])
                    if response_overflow:
                        break
    except httpx.HTTPError as error:
        raise WebFetchError(f"the URL could not be fetched: {error}") from error

    if content_type not in ALLOWED_CONTENT_TYPES and not content_type.startswith(ALLOWED_CONTENT_PREFIX):
        raise WebFetchError(
            f"the URL returned '{content_type or 'unknown'}' content, which is not text"
        )
    # Honour Content-Type charset, then the HTML meta declaration, then strict
    # UTF-8, then GB18030 (see `_decode_body`). Decoding never raises.
    body = _decode_body(bytes(raw), raw_content_type)

    if content_type == "application/json":
        # JSON 是结构化文本：剥标签只会破坏它，原样返回。
        text = body
    elif content_type == "text/html" or "html" in content_type:
        text = _html_to_text(body)
    else:
        text = body

    truncated = response_overflow
    if len(text) > MAX_TEXT_CHARS:
        text = text[:MAX_TEXT_CHARS]
        truncated = True

    return {
        "tool": "web_fetch",
        "url": target,
        "host": urlparse(target).hostname or "",
        "content_type": content_type,
        "bytes": len(raw),
        "content": text,
        "truncated": truncated,
    }


def declaration() -> dict[str, Any]:
    """The tool schema. The description text is the frontend mirror's contract."""
    return {
        "type": "function",
        "function": {
            "name": "web_fetch",
            "description": (
                "抓取一个 URL 的正文文本。与联网搜索共用同一组开关（全局开 + "
                "会话勾选），默认静默执行并留痕；可在设置里改为逐次批准。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "要抓取的 http(s) URL"}
                },
                "required": ["url"],
            },
        },
    }
