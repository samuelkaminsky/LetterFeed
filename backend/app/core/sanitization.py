import base64
import binascii
import html
import ipaddress
import re
from collections.abc import Mapping
from email.message import Message
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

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
_DIMENSION_PX_RE = re.compile(r"^\s*(\d+(?:\.\d+)?|\.\d+)\s*(?:px)?\s*$", re.IGNORECASE)
_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_CSS_IMPORTANT_RE = re.compile(r"\s*!\s*important\s*$", re.IGNORECASE)
_CSS_ZERO_DIM_RE = re.compile(
    r"^\s*(?:0+(?:\.0+)?|\.0+)(?:px|pt|em|rem|%|cm|mm|in)?\s*$", re.IGNORECASE
)
_BLANK_LINE_RE = re.compile(r"\r?\n\s*\r?\n")
_ANGLE_BRACKET_URL_RE = re.compile(r"<([^>]+)>")
_ZERO_WIDTH_CHARS_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff\u034f\u00ad]")
_NBSP_PADDING_RE = re.compile(r"(?:\u00a0\s*){3,}")
_HIDDEN_PREHEADER_TAGS = frozenset({"div", "span", "p", "td"})
_PRESERVE_WHITESPACE_PARENTS = frozenset({"script", "style", "pre", "code"})
_NON_PREHEADER_DESCENDANT_TAGS = frozenset(
    {
        "table",
        "tr",
        "td",
        "th",
        "div",
        "p",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "ul",
        "ol",
        "li",
        "blockquote",
        "pre",
        "figure",
        "section",
        "article",
        "header",
        "footer",
        "main",
        "a",
    }
)
# CSS declarations that unconditionally hide an element and its entire subtree.
_SUBTREE_HIDDEN_STYLE_RE = re.compile(
    r"(?:^|;)\s*(?:"
    r"display\s*:\s*none(?:\s*!important)?(?:\s*;|$)"
    r"|opacity\s*:\s*(?:0(?:\.0+)?|\.0+)(?:\s*!important)?(?:\s*;|$)"
    r")",
    re.IGNORECASE,
)
# CSS declarations commonly used on leaf preheaders, but also used on MJML /
# responsive email layout wrappers (e.g. `td style="font-size:0px"` wrapping
# visible `<div>`, `<table>`, or `<img>` children). Only treat as hidden when
# the element does not wrap structural/visible content.
_SOFT_HIDDEN_STYLE_RE = re.compile(
    r"(?:^|;)\s*(?:"
    r"visibility\s*:\s*hidden(?:\s*!important)?(?:\s*;|$)"
    r"|max-height\s*:\s*(?:0(?:\.0+)?|\.0+)(?:px|pt|em|rem|%)?(?:\s*!important)?(?:\s*;|$)"
    r"|font-size\s*:\s*(?:0(?:\.0+)?|\.0+)(?:px|pt|em|rem|%)?(?:\s*!important)?(?:\s*;|$)"
    r")",
    re.IGNORECASE,
)
_VISIBLE_OVERRIDE_STYLE_RE = re.compile(
    r"(?:^|;)\s*(?:"
    r"visibility\s*:\s*visible(?:\s*!important)?(?:\s*;|$)"
    r"|font-size\s*:\s*(?!(?:0(?:\.0+)?|\.0+)(?:px|pt|em|rem|%)?(?:\s*!important)?(?:\s*;|$))[^;]+"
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
_REDIRECT_PARAM_NAMES = frozenset(
    {
        "url",
        "u",
        "target",
        "redirect",
        "dest",
        "destination",
        "redir",
        "r",
        "link",
    }
)
_REDIRECT_HOST_PREFIXES = (
    "click.",
    "clicks.",
    "link.",
    "links.",
    "track.",
    "email.",
    "url.",
    "go.",
    "mandrillapp.",
    "mailchimp.",
    "sendgrid.",
    "awstrack.",
    "urldefense.",
)
_REDIRECT_EXACT_HOSTS = frozenset(
    {
        "safelinks.protection.outlook.com",
        "awstrack.me",
        "mandrillapp.com",
        "sendgrid.net",
    }
)
_REDIRECT_HOST_SUFFIXES = (
    ".safelinks.protection.outlook.com",
    ".awstrack.me",
    ".mandrillapp.com",
    ".sendgrid.net",
)
_REDIRECT_PATH_RE = re.compile(
    r"(?:^|/)(?:clicks?|redirects?|track(?:ing|er)?|links?|out|go|l|r|c)"
    r"(?:/|[-_](?:click|redirect|link|out|url)|\.[a-z0-9]+|$)",
    re.IGNORECASE,
)
_DOUBLE_ENCODED_HTTP_PREFIX_RE = re.compile(r"^https?%3a%2f%2f", re.IGNORECASE)
_MAX_REDIRECT_UNWRAP_DEPTH = 3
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
_ALLOWED_INLINE_IMAGE_MIMES = frozenset(
    {"image/png", "image/jpeg", "image/gif", "image/webp"}
)
_MAX_INLINE_IMAGE_BYTES = 256 * 1024
_MAX_TOTAL_INLINE_IMAGE_BYTES = 1024 * 1024
_MAX_DATA_IMAGE_URI_LENGTH = 400_000
_DATA_IMAGE_URI_RE = re.compile(
    r"^data:(image/(?:png|jpeg|gif|webp));base64,([A-Za-z0-9+/=]+)$"
)
_ASCII_CTRL_AND_SPACE_RE = re.compile(r"[\x00-\x20]+")
_ALLOWED_URL_SCHEMES = {"http", "https", "mailto", "data"}
_SUBJECT_SEP_CHARS = " \t\r\n:-\u2013\u2014|"
_MIN_LEAD_IMAGE_DIMENSION_PX = 32
_SKIP_MARKER_PARENTS = frozenset({"script", "style"})
_NON_REMOVABLE_CONTAINERS = frozenset({"[document]", "html", "body"})


def strip_control_chars(value: str) -> str:
    """Remove NULL bytes and control characters that can cause XML/HTML parsers to fail."""
    return _CONTROL_CHARS_RE.sub("", value)


def _is_tracking_param(key: str) -> bool:
    """Return True when a query parameter key is a known tracking parameter."""
    lowered = key.lower()
    return lowered.startswith("utm_") or lowered in _TRACKING_PARAM_NAMES


def _is_redirect_tracker_url(hostname: str, path: str) -> bool:
    """Return True when a URL's host or path matches known click-tracker patterns."""
    lowered_host = hostname.lower().rstrip(".")
    if (
        lowered_host.startswith(_REDIRECT_HOST_PREFIXES)
        or lowered_host in _REDIRECT_EXACT_HOSTS
        or lowered_host.endswith(_REDIRECT_HOST_SUFFIXES)
    ):
        return True
    return _REDIRECT_PATH_RE.search(path) is not None


def _is_loopback_host(hostname: str) -> bool:
    """Return True when a hostname is syntactically loopback or unspecified."""
    normalized = hostname.lower().rstrip(".")
    if normalized == "localhost" or normalized.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(normalized)
    except ValueError:
        return False
    if ip.is_loopback or ip.is_unspecified:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped.is_loopback or ip.ipv4_mapped.is_unspecified
    return False


def _validate_unwrapped_url(raw_candidate: str) -> str | None:
    """Validate an extracted redirect target as a bounded, non-loopback HTTP(S) URL."""
    candidate = raw_candidate.strip()
    if not candidate:
        return None
    if _DOUBLE_ENCODED_HTTP_PREFIX_RE.match(candidate):
        candidate = unquote(candidate).strip()
    if len(candidate) > _MAX_CANONICAL_URL_LENGTH:
        return None
    if any(ch.isspace() or ord(ch) < 0x20 for ch in candidate):
        return None
    try:
        parts = urlsplit(candidate)
        _ = parts.port
    except ValueError:
        return None
    if parts.scheme.lower() not in {"http", "https"}:
        return None
    if not parts.netloc or not parts.hostname:
        return None
    if _is_loopback_host(parts.hostname):
        return None
    return candidate


def unwrap_redirect_url(url: str) -> str:
    """Unwrap common click-tracker redirect query parameters without network requests.

    Follows up to three nested redirect hops when the outer URL uses HTTP(S),
    matches a known click-tracker host or path pattern, and carries a safe,
    non-loopback HTTP(S) target URL in a recognized redirect parameter.
    """
    if not url:
        return url

    current = url.strip()
    unwrapped_any = False
    seen = {current}

    for _ in range(_MAX_REDIRECT_UNWRAP_DEPTH):
        try:
            parts = urlsplit(current)
        except ValueError:
            break
        if (
            parts.scheme.lower() not in {"http", "https"}
            or not parts.hostname
            or not parts.query
        ):
            break
        if not _is_redirect_tracker_url(parts.hostname, parts.path):
            break

        next_url: str | None = None
        for key, value in parse_qsl(parts.query, keep_blank_values=False):
            if key.lower() not in _REDIRECT_PARAM_NAMES:
                continue
            validated = _validate_unwrapped_url(value)
            if validated is not None:
                next_url = validated
                break

        if next_url is None or next_url in seen:
            break
        seen.add(next_url)
        current = next_url
        unwrapped_any = True

    return current if unwrapped_any else url


def clean_tracking_params(url: str) -> str:
    """Unwrap click-tracker redirects and remove tracking query parameters from HTTP(S) URLs."""
    if not url:
        return url
    unwrapped = unwrap_redirect_url(url)
    stripped = unwrapped.strip()
    try:
        parts = urlsplit(stripped)
    except ValueError:
        return unwrapped
    if parts.scheme.lower() not in {"http", "https"} or not parts.query:
        return unwrapped
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    kept = [(key, value) for key, value in pairs if not _is_tracking_param(key)]
    if len(kept) == len(pairs):
        return unwrapped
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


def _extract_list_unsubscribe_candidates(raw_value: str) -> list[str]:
    """Extract URL candidates from an RFC 2369 List-Unsubscribe header value."""
    bracketed = _ANGLE_BRACKET_URL_RE.findall(raw_value)
    if bracketed:
        return [item.strip() for item in bracketed if item.strip()]
    return [
        item.strip().strip("<>").strip()
        for item in raw_value.split(",")
        if item.strip().strip("<>").strip()
    ]


def _validate_unsubscribe_candidate(raw_candidate: str) -> tuple[int, str] | None:
    """Validate a List-Unsubscribe candidate and return ``(priority, url)``.

    Priority order: ``0`` for ``https://``, ``1`` for ``http://``, ``2`` for ``mailto:``.
    """
    candidate = raw_candidate.strip()
    if not candidate or any(ch.isspace() or ord(ch) < 0x20 for ch in candidate):
        return None
    try:
        parts = urlsplit(candidate)
    except ValueError:
        return None

    scheme = parts.scheme.lower()
    if scheme in {"https", "http"}:
        cleaned = clean_tracking_params(candidate)
        if len(cleaned) > _MAX_CANONICAL_URL_LENGTH:
            return None
        try:
            cleaned_parts = urlsplit(cleaned)
            _ = cleaned_parts.port
        except ValueError:
            return None
        cleaned_scheme = cleaned_parts.scheme.lower()
        if (
            cleaned_scheme not in {"https", "http"}
            or not cleaned_parts.netloc
            or not cleaned_parts.hostname
        ):
            return None
        priority = 0 if cleaned_scheme == "https" else 1
        return (priority, cleaned)

    if scheme == "mailto":
        if len(candidate) > _MAX_CANONICAL_URL_LENGTH:
            return None
        raw_addresses = [addr.strip() for addr in parts.path.split(",") if addr.strip()]
        if not raw_addresses:
            return None
        for addr in raw_addresses:
            decoded_addr = unquote(addr)
            local, sep, domain = decoded_addr.partition("@")
            if not (sep and local and domain) or any(
                ch.isspace() for ch in decoded_addr
            ):
                return None
        return (2, candidate)

    return None


def extract_unsubscribe_url(
    headers: Mapping[str, str] | Message | None,
) -> str | None:
    """Extract the best unsubscribe URL from an RFC 2369 List-Unsubscribe header.

    Prefers valid ``https://`` over ``http://`` over ``mailto:`` entries, cleans
    tracking parameters on HTTP(S) URLs, enforces a 2048-character length cap,
    and rejects unsafe or malformed schemes.

    Args:
        headers: Email headers mapping or ``email.message.Message`` instance.

    Returns:
        The highest-priority valid unsubscribe URL, or ``None`` if unavailable.
    """
    if headers is None:
        return None

    best_priority: int | None = None
    best_url: str | None = None

    for key, value in headers.items():
        if key.lower() != "list-unsubscribe" or value is None:
            continue
        raw_value = value if isinstance(value, str) else str(value)
        for candidate in _extract_list_unsubscribe_candidates(raw_value):
            validated = _validate_unsubscribe_candidate(candidate)
            if validated is None:
                continue
            priority, normalized = validated
            if best_priority is None or priority < best_priority:
                best_priority = priority
                best_url = normalized
                if best_priority == 0:
                    return best_url

    return best_url


def _parse_dimension_px(value: object) -> float | None:
    """Parse a unitless or px HTML image dimension into a float, or return None."""
    if not isinstance(value, str):
        return None
    match = _DIMENSION_PX_RE.match(value)
    return float(match.group(1)) if match else None


def _parse_css_dimension_px(value: str) -> float | None:
    """Parse an inline CSS width/height value into pixels, or return None."""
    if _CSS_ZERO_DIM_RE.match(value):
        return 0.0
    return _parse_dimension_px(value)


def _parse_style_dimensions_px(style: str) -> tuple[float | None, float | None]:
    """Extract effective inline CSS width and height pixel values from a style string."""
    cleaned = _CSS_COMMENT_RE.sub("", style)
    width: float | None = None
    height: float | None = None
    width_important = False
    height_important = False

    for declaration in cleaned.split(";"):
        prop, sep, raw_value = declaration.partition(":")
        if not sep:
            continue
        prop_name = prop.strip().lower()
        if prop_name not in ("width", "height"):
            continue
        is_important = _CSS_IMPORTANT_RE.search(raw_value) is not None
        value_str = _CSS_IMPORTANT_RE.sub("", raw_value).strip()
        parsed = _parse_css_dimension_px(value_str)
        if prop_name == "width":
            if is_important or not width_important:
                width = parsed
                width_important = width_important or is_important
        else:
            if is_important or not height_important:
                height = parsed
                height_important = height_important or is_important

    return width, height


def _is_tracking_pixel(tag: Tag) -> bool:
    """Return True when an img tag has explicit width or height <= 1px in attrs or inline CSS."""
    if tag.name.lower() != "img":
        return False
    width = _parse_dimension_px(tag.get("width"))
    height = _parse_dimension_px(tag.get("height"))
    if (width is not None and width <= 1) or (height is not None and height <= 1):
        return True
    style = tag.get("style")
    if isinstance(style, str):
        style_width, style_height = _parse_style_dimensions_px(style)
        if (style_width is not None and style_width <= 1) or (
            style_height is not None and style_height <= 1
        ):
            return True
    return False


def _matches_image_magic(mime_type: str, data: bytes) -> bool:
    """Return True when raw bytes start with the magic header for the MIME type."""
    if mime_type == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if mime_type == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if mime_type == "image/gif":
        return data.startswith((b"GIF87a", b"GIF89a"))
    if mime_type == "image/webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    return False


def _has_data_scheme(raw_url: str) -> bool:
    """Return True when a URL resolves to a data: scheme after stripping ASCII control/space chars."""
    return _ASCII_CTRL_AND_SPACE_RE.sub("", raw_url).lower().startswith("data:")


def _decode_valid_data_image_size(raw_src: str) -> int | None:
    """Return decoded byte size for a valid bounded raster data:image URI, or None."""
    if len(raw_src) > _MAX_DATA_IMAGE_URI_LENGTH:
        return None
    match = _DATA_IMAGE_URI_RE.match(raw_src)
    if match is None:
        return None
    mime_type, b64_payload = match.group(1), match.group(2)
    try:
        decoded = base64.b64decode(b64_payload, validate=True)
    except (ValueError, binascii.Error):
        return None
    if not decoded or len(decoded) > _MAX_INLINE_IMAGE_BYTES:
        return None
    if not _matches_image_magic(mime_type, decoded):
        return None
    return len(decoded)


def _is_valid_data_image_uri(raw_src: str) -> bool:
    """Return True when an img src is a bounded, valid base64 raster data:image URI."""
    return _decode_valid_data_image_size(raw_src) is not None


def _normalize_header_cid(raw_cid: str) -> str:
    """Normalize a MIME Content-ID header value by trimming whitespace, angle brackets, and case."""
    return raw_cid.strip().strip("<>").strip().lower()


def _normalize_src_cid(raw_src: str) -> str:
    """Normalize an HTML img src cid: reference by unquoting and trimming angle brackets and case."""
    stripped = raw_src.strip()
    if not stripped.lower().startswith("cid:"):
        return ""
    return unquote(stripped[4:]).strip().strip("<>").strip().lower()


def resolve_cid_images(raw_html: str, msg: Message) -> str:
    """Inline matching raster cid: image attachments as base64 data URIs within size caps."""
    if not raw_html or "cid:" not in raw_html.lower():
        return raw_html

    cid_map: dict[str, tuple[str, bytes]] = {}
    for part in msg.walk():
        if part.is_multipart():
            continue
        content_type = part.get_content_type().lower()
        if content_type not in _ALLOWED_INLINE_IMAGE_MIMES:
            continue
        raw_cid = part.get("Content-ID")
        if raw_cid is None:
            continue
        cid = _normalize_header_cid(str(raw_cid))
        if not cid or cid in cid_map:
            continue
        payload = part.get_payload(decode=True)
        if not isinstance(payload, bytes):
            continue
        if not payload or len(payload) > _MAX_INLINE_IMAGE_BYTES:
            continue
        if not _matches_image_magic(content_type, payload):
            continue
        cid_map[cid] = (content_type, payload)

    if not cid_map:
        return raw_html

    soup = BeautifulSoup(raw_html, "html.parser")
    total_inlined_bytes = 0
    replaced_any = False

    for img in soup.find_all("img"):
        if not isinstance(img, Tag):
            continue
        src = img.get("src")
        if not isinstance(src, str):
            continue
        cid = _normalize_src_cid(src)
        if not cid or cid not in cid_map:
            continue
        content_type, payload = cid_map[cid]
        if total_inlined_bytes + len(payload) > _MAX_TOTAL_INLINE_IMAGE_BYTES:
            break
        encoded = base64.b64encode(payload).decode("ascii")
        img["src"] = f"data:{content_type};base64,{encoded}"
        total_inlined_bytes += len(payload)
        replaced_any = True

    return str(soup) if replaced_any else raw_html


def _is_cid_image(tag: Tag) -> bool:
    """Return True when an img tag references an inline cid: attachment."""
    src = tag.get("src")
    return isinstance(src, str) and src.strip().lower().startswith("cid:")


def _has_visible_content_descendant(tag: Tag) -> bool:
    """Return True when a tag wraps structural content, non-tracking images, or visible CSS overrides."""
    for child in tag.find_all(True):
        if not isinstance(child, Tag):
            continue
        child_name = child.name.lower()
        if child_name in _NON_PREHEADER_DESCENDANT_TAGS:
            return True
        if child_name == "img" and not _is_tracking_pixel(child):
            return True
        child_style = child.get("style")
        if (
            isinstance(child_style, str)
            and _VISIBLE_OVERRIDE_STYLE_RE.search(child_style) is not None
        ):
            return True
    return False


def _is_hidden_preheader(tag: Tag) -> bool:
    """Return True when a block/inline element is hidden via inline CSS."""
    style = tag.get("style")
    if not isinstance(style, str):
        return False
    if _SUBTREE_HIDDEN_STYLE_RE.search(style) is not None:
        return True
    if _SOFT_HIDDEN_STYLE_RE.search(style) is not None:
        return not _has_visible_content_descendant(tag)
    return False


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


def _filter_sanitized_attribute(tag: str, attr: str, value: str) -> str | None:
    """Enforce strict scheme rules on URL attributes as defense-in-depth inside nh3."""
    if tag == "a" and attr == "href":
        if _has_data_scheme(value):
            return None
        return value
    if tag == "img" and attr == "src":
        stripped = value.strip()
        if _has_data_scheme(stripped):
            return stripped if _is_valid_data_image_uri(stripped) else None
        return value
    return value


def _preprocess_html(html_content: str) -> str:
    """Remove hidden preheaders, unwanted images, unsafe data URIs, spacers, and tracking params."""
    soup = BeautifulSoup(html_content, "html.parser")

    for tag in list(soup.find_all(_HIDDEN_PREHEADER_TAGS)):
        if isinstance(tag, Tag) and not tag.decomposed and _is_hidden_preheader(tag):
            tag.decompose()

    total_data_image_bytes = 0
    for img in list(soup.find_all("img")):
        if not isinstance(img, Tag) or img.decomposed:
            continue
        if _is_tracking_pixel(img) or _is_cid_image(img):
            img.decompose()
            continue
        src = img.get("src")
        if isinstance(src, str):
            stripped_src = src.strip()
            if _has_data_scheme(stripped_src):
                decoded_size = _decode_valid_data_image_size(stripped_src)
                if (
                    decoded_size is not None
                    and total_data_image_bytes + decoded_size
                    <= _MAX_TOTAL_INLINE_IMAGE_BYTES
                ):
                    total_data_image_bytes += decoded_size
                    if stripped_src != src:
                        img["src"] = stripped_src
                else:
                    img.decompose()

    for anchor in list(soup.find_all("a")):
        if isinstance(anchor, Tag) and not anchor.decomposed:
            href = anchor.get("href")
            if isinstance(href, str):
                if _has_data_scheme(href):
                    del anchor["href"]
                else:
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


def _is_inside_skipped_marker_tag(node: NavigableString) -> bool:
    """Return True when a text node resides inside a script or style tag."""
    return any(
        isinstance(parent, Tag) and parent.name.lower() in _SKIP_MARKER_PARENTS
        for parent in node.parents
    )


def _is_effectively_empty_tag(tag: Tag) -> bool:
    """Return True when a removable container tag has no remaining text or images."""
    if tag.name.lower() in _NON_REMOVABLE_CONTAINERS:
        return False
    if tag.get_text(strip=True):
        return False
    return tag.find("img") is None


def _find_first_marker_match(
    soup: BeautifulSoup, needle: str
) -> tuple[NavigableString, int] | None:
    """Find the first case-insensitive match for needle in non-script/style text nodes."""
    marker_re = re.compile(re.escape(needle), re.IGNORECASE)
    for node in soup.find_all(string=True):
        if type(node) is not NavigableString or _is_inside_skipped_marker_tag(node):
            continue
        match = marker_re.search(str(node))
        if match is not None:
            return node, match.start()
    return None


def strip_before_marker(raw_html: str, marker: str | None) -> str:
    """Strip HTML content strictly before the first case-insensitive occurrence of a marker.

    Keeps the matched marker text and all subsequent content while removing
    preceding text in the matched node, preceding siblings, preceding siblings
    of ancestor containers, and any ancestor containers left empty. Text nodes
    inside ``<script>`` and ``<style>`` elements are ignored when searching.

    Args:
        raw_html: Input HTML string.
        marker: Case-insensitive marker text marking where kept content begins.

    Returns:
        HTML starting from the matched marker, or ``raw_html`` unchanged if
        ``marker`` is empty or not found.
    """
    if not raw_html or marker is None:
        return raw_html
    needle = marker.strip()
    if not needle:
        return raw_html

    soup = BeautifulSoup(raw_html, "html.parser")
    found = _find_first_marker_match(soup, needle)
    if found is None:
        return raw_html
    matched_node, match_index = found

    ancestors: list[Tag] = []
    current = matched_node.parent
    while isinstance(current, Tag) and current is not soup:
        ancestors.append(current)
        current = current.parent

    for sibling in list(matched_node.previous_siblings):
        if isinstance(sibling, Tag):
            sibling.decompose()
        else:
            sibling.extract()

    suffix_text = str(matched_node)[match_index:].lstrip()
    if suffix_text:
        matched_node.replace_with(NavigableString(suffix_text))
    else:
        matched_node.extract()

    for ancestor in ancestors:
        for sibling in list(ancestor.previous_siblings):
            if isinstance(sibling, Tag):
                sibling.decompose()
            else:
                sibling.extract()
        if _is_effectively_empty_tag(ancestor):
            ancestor.decompose()

    return str(soup)


def strip_after_marker(raw_html: str, marker: str | None) -> str:
    """Truncate HTML content at the first case-insensitive occurrence of a footer marker."""
    if not raw_html or marker is None:
        return raw_html
    needle = marker.strip()
    if not needle:
        return raw_html

    soup = BeautifulSoup(raw_html, "html.parser")
    found = _find_first_marker_match(soup, needle)
    if found is None:
        return raw_html
    matched_node, match_index = found

    ancestors: list[Tag] = []
    current = matched_node.parent
    while isinstance(current, Tag) and current is not soup:
        ancestors.append(current)
        current = current.parent

    for sibling in list(matched_node.next_siblings):
        if isinstance(sibling, Tag):
            sibling.decompose()
        else:
            sibling.extract()

    prefix_text = str(matched_node)[:match_index].rstrip()
    if prefix_text:
        matched_node.replace_with(NavigableString(prefix_text))
    else:
        matched_node.extract()

    for ancestor in ancestors:
        for sibling in list(ancestor.next_siblings):
            if isinstance(sibling, Tag):
                sibling.decompose()
            else:
                sibling.extract()
        if _is_effectively_empty_tag(ancestor):
            ancestor.decompose()

    return str(soup)


def strip_subject_prefix(subject: str, prefix: str | None) -> str:
    """Strip a leading prefix and trailing separator characters from an email subject."""
    if not subject or prefix is None:
        return subject
    normalized_prefix = prefix.strip()
    if not normalized_prefix:
        return subject

    stripped_subject = subject.lstrip()
    match = re.match(re.escape(normalized_prefix), stripped_subject, re.IGNORECASE)
    if match is None:
        return subject

    remainder = stripped_subject[match.end() :].lstrip(_SUBJECT_SEP_CHARS)
    return remainder if remainder.strip() else subject


def extract_lead_image_url(html_content: str | None) -> str | None:
    """Extract the first eligible HTTP(S) lead image URL from newsletter HTML."""
    if not html_content or "<img" not in html_content.lower():
        return None

    soup = BeautifulSoup(html_content, "html.parser")
    for img in soup.find_all("img"):
        if not isinstance(img, Tag):
            continue
        width = _parse_dimension_px(img.get("width"))
        height = _parse_dimension_px(img.get("height"))
        if (width is not None and width <= _MIN_LEAD_IMAGE_DIMENSION_PX) or (
            height is not None and height <= _MIN_LEAD_IMAGE_DIMENSION_PX
        ):
            continue

        src = img.get("src")
        if not isinstance(src, str):
            continue
        candidate = src.strip()
        if not candidate or any(ch.isspace() for ch in candidate):
            continue

        cleaned = clean_tracking_params(candidate)
        try:
            parts = urlsplit(cleaned)
        except ValueError:
            continue
        if (
            parts.scheme.lower() not in {"http", "https"}
            or not parts.netloc
            or not parts.hostname
        ):
            continue
        if len(cleaned) > _MAX_CANONICAL_URL_LENGTH:
            continue
        return cleaned

    return None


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
    # `data` is only permitted in url_schemes because _preprocess_html and
    # _filter_sanitized_attribute strictly restrict it to validated raster
    # data:image/* URIs on <img src> and never allow it on <a href>.
    return nh3.clean(
        clean_html_str,
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRIBUTES,
        attribute_filter=_filter_sanitized_attribute,
        url_schemes=_ALLOWED_URL_SCHEMES,
    )
