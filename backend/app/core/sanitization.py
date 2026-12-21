import html
import re
from collections.abc import Mapping
from email.message import Message
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import nh3
from bs4 import BeautifulSoup, NavigableString, Tag

# Tag/attribute allowlist applied to every stored newsletter body. Note that
# `style` is intentionally NOT allowed on any element: attacker-controlled inline
# CSS enables data exfiltration / clickjacking in feed readers that honor it.
ALLOWED_TAGS = {
    "p",
    "strong",
    "em",
    "u",
    "b",
    "i",
    "small",
    "mark",
    "del",
    "s",
    "sub",
    "sup",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "blockquote",
    "pre",
    "code",
    "hr",
    "ul",
    "ol",
    "li",
    "a",
    "img",
    "br",
    "div",
    "span",
    "figure",
    "figcaption",
    "table",
    "thead",
    "tbody",
    "tfoot",
    "tr",
    "th",
    "td",
}
ALLOWED_ATTRIBUTES = {
    "a": {"href", "title"},
    "img": {"src", "alt", "width", "height"},
    "th": {"colspan", "rowspan"},
    "td": {"colspan", "rowspan"},
}


# We keep tab (\x09), newline (\x0a), and carriage return (\x0d).
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_DIMENSION_PX_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(?:px)?\s*$", re.IGNORECASE)
_BLANK_LINE_RE = re.compile(r"\r?\n\s*\r?\n")
_ANGLE_BRACKET_URL_RE = re.compile(r"<([^>]+)>")
_ZERO_WIDTH_CHARS_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff\u034f\u00ad]")
_NBSP_PADDING_RE = re.compile(r"(?:\u00a0\s*){3,}")
_HIDDEN_PREHEADER_TAGS = frozenset({"div", "span", "p", "td"})
_PRESERVE_WHITESPACE_PARENTS = frozenset({"script", "style", "pre", "code"})
_HIDDEN_STYLE_RE = re.compile(
    r"(?:^|;)\s*(?:"
    r"display\s*:\s*none(?:\s*!important)?(?:\s*;|$)"
    r"|visibility\s*:\s*hidden(?:\s*!important)?(?:\s*;|$)"
    r"|opacity\s*:\s*(?:0(?:\.0+)?|\.0+)(?:\s*!important)?(?:\s*;|$)"
    r"|max-height\s*:\s*(?:0(?:\.0+)?|\.0+)(?:px|pt|em|rem|%)?(?:\s*!important)?(?:\s*;|$)"
    r"|font-size\s*:\s*(?:0(?:\.0+)?|\.0+)(?:px|pt|em|rem|%)?(?:\s*!important)?(?:\s*;|$)"
    r")",
    re.IGNORECASE,
)
_TRACKING_PARAM_NAMES = frozenset(
    {
        "fbclid",
        "gclid",
        "dclid",
        "gbraid",
        "wbraid",
        "mc_cid",
        "mc_eid",
        "mkt_tok",
        "oly_enc_id",
        "oly_anon_id",
        "_hsenc",
        "_hsmi",
        "vero_id",
        "igshid",
        "s_cid",
    }
)
_CANONICAL_HEADER_NAMES = ("archived-at", "list-archive")
_CANONICAL_LINK_PHRASES = frozenset(
    {
        "view in browser",
        "view this email in your browser",
        "view online",
        "read online",
        "read in browser",
        "read on the web",
        "open in browser",
        "view on web",
        "web version",
        "view post",
        "read this online",
    }
)
_CANONICAL_TEXT_EDGE_PUNCT = " \t\r\n.,:;!|·•→↗›»>"
_MAX_CANONICAL_URL_LENGTH = 2048


def strip_control_chars(value: str) -> str:
    """Remove NULL bytes and control characters that can cause XML/HTML parsers to fail."""
    return _CONTROL_CHARS_RE.sub("", value)


def _is_tracking_param(key: str) -> bool:
    """Return True when a query parameter key is a known tracking parameter."""
    lowered = key.lower()
    return lowered.startswith("utm_") or lowered in _TRACKING_PARAM_NAMES


def clean_tracking_params(url: str) -> str:
    """Remove known tracking query parameters from HTTP and HTTPS URLs."""
    if not url:
        return url
    stripped = url.strip()
    try:
        parts = urlsplit(stripped)
    except ValueError:
        return url
    if parts.scheme.lower() not in {"http", "https"} or not parts.query:
        return url
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    kept = [(key, value) for key, value in pairs if not _is_tracking_param(key)]
    if len(kept) == len(pairs):
        return url
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(kept), parts.fragment)
    )


def _validate_canonical_url(raw_url: str) -> str | None:
    """Validate, clean, and length-check a candidate canonical HTTP(S) URL."""
    candidate = raw_url.strip()
    if not candidate or candidate.startswith("#"):
        return None
    cleaned = clean_tracking_params(candidate)
    try:
        parts = urlsplit(cleaned)
    except ValueError:
        return None
    if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
        return None
    if "unsubscribe" in parts.path.lower() or "unsubscribe" in parts.query.lower():
        return None
    if len(cleaned) > _MAX_CANONICAL_URL_LENGTH:
        return None
    return cleaned


def _header_url_candidates(raw_value: str) -> list[str]:
    """Extract URL candidates from an email header value, stripping angle brackets."""
    bracketed = _ANGLE_BRACKET_URL_RE.findall(raw_value)
    if bracketed:
        return [item.strip() for item in bracketed if item.strip()]
    fallback = raw_value.strip().strip("<>").strip()
    return [fallback] if fallback else []


def _extract_canonical_from_headers(headers: Mapping[str, str] | Message) -> str | None:
    """Return the first valid canonical URL from Archived-At or List-Archive headers."""
    items = [(key.lower(), value) for key, value in headers.items()]
    for header_name in _CANONICAL_HEADER_NAMES:
        for key, value in items:
            if key != header_name or not isinstance(value, str):
                continue
            for candidate in _header_url_candidates(value):
                validated = _validate_canonical_url(candidate)
                if validated is not None:
                    return validated
    return None


def _normalize_anchor_text(text: str) -> str:
    """Normalize visible link text for matching common web-version phrases."""
    without_zw = _ZERO_WIDTH_CHARS_RE.sub("", text)
    collapsed = " ".join(without_zw.split()).lower()
    return collapsed.strip(_CANONICAL_TEXT_EDGE_PUNCT)


def extract_canonical_url(
    raw_html: str | None, headers: Mapping[str, str] | Message | None = None
) -> str | None:
    """Extract a canonical HTTP(S) web URL from email headers or view-online links."""
    if headers is not None:
        header_url = _extract_canonical_from_headers(headers)
        if header_url is not None:
            return header_url

    if not raw_html or "<a" not in raw_html.lower():
        return None

    soup = BeautifulSoup(raw_html, "html.parser")
    for anchor in soup.find_all("a"):
        if not isinstance(anchor, Tag):
            continue
        href = anchor.get("href")
        if not isinstance(href, str):
            continue
        if _normalize_anchor_text(anchor.get_text(" ")) not in _CANONICAL_LINK_PHRASES:
            continue
        validated = _validate_canonical_url(href)
        if validated is not None:
            return validated
    return None


def _parse_dimension_px(value: object) -> float | None:
    """Parse a unitless or px HTML image dimension into a float, or return None."""
    if not isinstance(value, str):
        return None
    match = _DIMENSION_PX_RE.match(value)
    return float(match.group(1)) if match else None


def _is_tracking_pixel(tag: Tag) -> bool:
    """Return True when an img tag has a width or height <= 1 pixel."""
    width = _parse_dimension_px(tag.get("width"))
    height = _parse_dimension_px(tag.get("height"))
    return (width is not None and width <= 1) or (height is not None and height <= 1)


def _is_cid_image(tag: Tag) -> bool:
    """Return True when an img tag references an inline cid: attachment."""
    src = tag.get("src")
    return isinstance(src, str) and src.strip().lower().startswith("cid:")


def _is_hidden_preheader(tag: Tag) -> bool:
    """Return True when a block/inline element is hidden via inline CSS."""
    style = tag.get("style")
    return isinstance(style, str) and _HIDDEN_STYLE_RE.search(style) is not None


def _is_inside_preserved_tag(node: NavigableString) -> bool:
    """Return True when a text node resides inside script, style, pre, or code."""
    return any(
        isinstance(parent, Tag) and parent.name.lower() in _PRESERVE_WHITESPACE_PARENTS
        for parent in node.parents
    )


def _strip_invisible_spacers(text: str) -> str:
    """Remove zero-width spacer characters and collapse repeated NBSP padding."""
    cleaned = _ZERO_WIDTH_CHARS_RE.sub("", text)
    return _NBSP_PADDING_RE.sub(" ", cleaned)


def _preprocess_html(html_content: str) -> str:
    """Remove hidden preheaders, unwanted images, spacer padding, and tracking params."""
    soup = BeautifulSoup(html_content, "html.parser")

    for tag in list(soup.find_all(_HIDDEN_PREHEADER_TAGS)):
        if isinstance(tag, Tag) and not tag.decomposed and _is_hidden_preheader(tag):
            tag.decompose()

    for img in list(soup.find_all("img")):
        if (
            isinstance(img, Tag)
            and not img.decomposed
            and (_is_tracking_pixel(img) or _is_cid_image(img))
        ):
            img.decompose()

    for anchor in list(soup.find_all("a")):
        if isinstance(anchor, Tag) and not anchor.decomposed:
            href = anchor.get("href")
            if isinstance(href, str):
                cleaned_href = clean_tracking_params(href)
                if cleaned_href != href:
                    anchor["href"] = cleaned_href

    for node in list(soup.find_all(string=True)):
        if type(node) is not NavigableString or _is_inside_preserved_tag(node):
            continue
        original = str(node)
        cleaned = _strip_invisible_spacers(original)
        if cleaned != original:
            node.replace_with(cleaned)

    return str(soup)


def html_to_plain_summary(html_content: str, max_length: int = 300) -> str:
    """Convert HTML into a single-line plain-text summary truncated at a word boundary."""
    if not html_content or max_length <= 0:
        return ""
    soup = BeautifulSoup(html_content, "html.parser")
    for tag in list(soup.find_all(("script", "style"))):
        if isinstance(tag, Tag) and not tag.decomposed:
            tag.decompose()
    raw_text = _strip_invisible_spacers(soup.get_text(separator=" ", strip=True))
    text = " ".join(raw_text.split())
    if len(text) <= max_length:
        return text
    if max_length <= 3:
        return text[:max_length]
    limit = max_length - 3
    candidate = text[: limit + 1]
    if candidate[-1].isspace():
        truncated = candidate[:-1].rstrip()
    else:
        last_space = candidate.rfind(" ")
        truncated = (
            candidate[:last_space].rstrip() if last_space > 0 else text[:limit].rstrip()
        )
    return f"{truncated}..."


def format_plain_text_as_html(raw_text: str) -> str:
    """Convert plain text into HTML-escaped paragraphs with line breaks."""
    if not raw_text:
        return ""
    escaped = html.escape(strip_control_chars(raw_text))
    paragraphs = (chunk.strip() for chunk in _BLANK_LINE_RE.split(escaped))
    return "".join(
        f"<p>{paragraph.replace('\r\n', '\n').replace('\n', '<br>')}</p>"
        for paragraph in paragraphs
        if paragraph
    )


def sanitize_html(raw_html_content: str | None) -> str:
    """Strip control chars, preheaders, unwanted images, tracking params, and sanitize HTML."""
    if not raw_html_content:
        return ""

    clean_html_str = strip_control_chars(raw_html_content)
    # Preprocess before nh3 runs because nh3 strips inline `style` (needed to
    # spot hidden preheaders) and disallowed `src` schemes (leaving empty <img>).
    clean_html_str = _preprocess_html(clean_html_str)
    return nh3.clean(clean_html_str, tags=ALLOWED_TAGS, attributes=ALLOWED_ATTRIBUTES)
