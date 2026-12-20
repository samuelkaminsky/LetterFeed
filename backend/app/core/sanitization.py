import html
import re

import nh3
from bs4 import BeautifulSoup, Tag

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


def strip_control_chars(value: str) -> str:
    """Remove NULL bytes and control characters that can cause XML/HTML parsers to fail."""
    return _CONTROL_CHARS_RE.sub("", value)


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


def _strip_unwanted_images(html_content: str) -> str:
    """Remove tracking pixel and cid: img tags before allowlist sanitization."""
    if "<img" not in html_content.lower():
        return html_content
    soup = BeautifulSoup(html_content, "html.parser")
    for img in list(soup.find_all("img")):
        if isinstance(img, Tag) and (_is_tracking_pixel(img) or _is_cid_image(img)):
            img.decompose()
    return str(soup)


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
    """Strip control chars, unwanted images, and sanitize HTML to the allowlist."""
    if not raw_html_content:
        return ""

    clean_html_str = strip_control_chars(raw_html_content)
    # Remove cid: and tracking pixel <img> tags before nh3 runs, because nh3
    # strips disallowed src schemes and would otherwise leave empty <img> tags.
    clean_html_str = _strip_unwanted_images(clean_html_str)
    return nh3.clean(clean_html_str, tags=ALLOWED_TAGS, attributes=ALLOWED_ATTRIBUTES)
