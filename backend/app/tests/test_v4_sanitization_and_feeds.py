import base64
import json
import uuid
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from email.message import EmailMessage
from types import SimpleNamespace

from sqlalchemy.orm import Session

from app.core.sanitization import (
    _filter_sanitized_attribute,
    extract_lead_image_url,
    resolve_cid_images,
    sanitize_html,
    strip_after_marker,
    strip_subject_prefix,
)
from app.crud.entries import create_entry
from app.crud.newsletters import create_newsletter
from app.schemas.entries import EntryCreate
from app.schemas.newsletters import NewsletterCreate
from app.services.feed_generator import (
    _build_json_feed,
    _render_feed,
    generate_feed,
    generate_master_feed,
)

# Minimal valid raster payloads matching each allowed format's magic header.
_PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
_JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 16
_GIF89_BYTES = b"GIF89a" + b"\x00" * 16
_GIF87_BYTES = b"GIF87a" + b"\x00" * 16
_WEBP_BYTES = b"RIFF\x18\x00\x00\x00WEBP" + b"\x00" * 16


def _to_data_uri(mime_type: str, payload: bytes) -> str:
    return f"data:{mime_type};base64,{base64.b64encode(payload).decode('ascii')}"


def _make_email_with_related_parts(
    html_body: str,
    attachments: list[tuple[str, str, bytes, str | None]],
) -> EmailMessage:
    """Build a multipart/related EmailMessage with HTML and inline attachments."""
    msg = EmailMessage()
    msg["Subject"] = "Inline Image Test"
    msg["From"] = "sender@example.com"
    msg["To"] = "reader@example.com"
    msg.set_content("Plain fallback")
    msg.add_alternative(html_body, subtype="html")
    html_part = msg.get_payload()[1]
    for maintype, subtype, payload, cid in attachments:
        headers = {"cid": cid} if cid is not None else {}
        html_part.add_related(payload, maintype=maintype, subtype=subtype, **headers)
    return msg


# ---------------------------------------------------------------------------
# 1. Inline cid: image preservation & strict data: URI sanitization
# ---------------------------------------------------------------------------


def test_resolve_cid_images_inlines_supported_raster_formats_and_normalizes_cids():
    raw_html = (
        '<p><img src="cid:Logo%40News.Example" alt="png">'
        '<img src="  CID:%3Cphoto%40news.example%3E  " alt="jpg">'
        '<img src="cid:anim@news.example" alt="gif">'
        '<img src="cid:hero@news.example" alt="webp">'
        '<img src="cid:missing@news.example" alt="missing"></p>'
    )
    msg = _make_email_with_related_parts(
        raw_html,
        [
            ("image", "png", _PNG_BYTES, "<logo@news.example>"),
            ("image", "jpeg", _JPEG_BYTES, "  <PHOTO@NEWS.EXAMPLE>  "),
            ("image", "gif", _GIF89_BYTES, "<anim@news.example>"),
            ("image", "webp", _WEBP_BYTES, "hero@news.example"),
        ],
    )

    resolved = resolve_cid_images(raw_html, msg)
    assert _to_data_uri("image/png", _PNG_BYTES) in resolved
    assert _to_data_uri("image/jpeg", _JPEG_BYTES) in resolved
    assert _to_data_uri("image/gif", _GIF89_BYTES) in resolved
    assert _to_data_uri("image/webp", _WEBP_BYTES) in resolved
    # Unmatched cid remains until sanitize_html removes it.
    assert "cid:missing@news.example" in resolved

    cleaned = sanitize_html(resolved)
    assert _to_data_uri("image/png", _PNG_BYTES) in cleaned
    assert _to_data_uri("image/jpeg", _JPEG_BYTES) in cleaned
    assert _to_data_uri("image/gif", _GIF89_BYTES) in cleaned
    assert _to_data_uri("image/webp", _WEBP_BYTES) in cleaned
    assert "cid:" not in cleaned.lower()
    assert "missing" not in cleaned


def test_resolve_cid_images_blocks_svg_non_images_and_spoofed_payloads():
    raw_html = (
        '<img src="cid:svg@news.example" alt="svg">'
        '<img src="cid:spoof@news.example" alt="spoof">'
        '<img src="cid:doc@news.example" alt="doc">'
        '<img src="cid:ok@news.example" alt="ok">'
    )
    msg = _make_email_with_related_parts(
        raw_html,
        [
            (
                "image",
                "svg+xml",
                b'<svg onload="alert(1)"></svg>',
                "<svg@news.example>",
            ),
            ("image", "png", b'<svg onload="alert(1)"></svg>', "<spoof@news.example>"),
            ("text", "html", b"<script>alert(1)</script>", "<doc@news.example>"),
            ("image", "gif", _GIF87_BYTES, "<ok@news.example>"),
        ],
    )

    resolved = resolve_cid_images(raw_html, msg)
    assert "cid:svg@news.example" in resolved
    assert "cid:spoof@news.example" in resolved
    assert "cid:doc@news.example" in resolved
    assert _to_data_uri("image/gif", _GIF87_BYTES) in resolved

    cleaned = sanitize_html(resolved)
    assert "svg+xml" not in cleaned.lower()
    assert "alert(1)" not in cleaned
    assert "cid:" not in cleaned.lower()
    assert _to_data_uri("image/gif", _GIF87_BYTES) in cleaned


def test_resolve_cid_images_enforces_single_and_cumulative_byte_caps():
    max_single = b"\x89PNG\r\n\x1a\n" + b"\x01" * (256 * 1024 - 8)
    too_large = b"\x89PNG\r\n\x1a\n" + b"\x02" * (256 * 1024 - 7)
    assert len(max_single) == 256 * 1024
    assert len(too_large) == 256 * 1024 + 1

    # Single-image cap: 256 KiB succeeds, 256 KiB + 1 byte is left as cid:.
    html_single = (
        '<img src="cid:exact@news.example" alt="exact">'
        '<img src="cid:over@news.example" alt="over">'
    )
    msg_single = _make_email_with_related_parts(
        html_single,
        [
            ("image", "png", max_single, "<exact@news.example>"),
            ("image", "png", too_large, "<over@news.example>"),
        ],
    )
    resolved_single = resolve_cid_images(html_single, msg_single)
    assert "data:image/png;base64," in resolved_single
    assert "cid:over@news.example" in resolved_single

    cleaned_single = sanitize_html(resolved_single)
    assert "data:image/png;base64," in cleaned_single
    assert "cid:" not in cleaned_single.lower()

    # Cumulative 1 MiB cap: 4 x 256 KiB inlined, 5th image stops inlining.
    html_multi = "".join(f'<img src="cid:img{i}@news.example">' for i in range(5))
    msg_multi = _make_email_with_related_parts(
        html_multi,
        [("image", "png", max_single, f"<img{i}@news.example>") for i in range(5)],
    )
    resolved_multi = resolve_cid_images(html_multi, msg_multi)
    assert resolved_multi.count("data:image/png;base64,") == 4
    assert "cid:img4@news.example" in resolved_multi

    # Reusing the same CID still counts toward cumulative 1 MiB cap.
    html_repeat = "".join('<img src="cid:dup@news.example">' for _ in range(5))
    msg_repeat = _make_email_with_related_parts(
        html_repeat, [("image", "png", max_single, "<dup@news.example>")]
    )
    resolved_repeat = resolve_cid_images(html_repeat, msg_repeat)
    assert resolved_repeat.count("data:image/png;base64,") == 4
    assert "cid:dup@news.example" in resolved_repeat


def test_resolve_cid_images_fast_paths_without_cid():
    msg = EmailMessage()
    assert resolve_cid_images("", msg) == ""
    plain = '<p><img src="https://cdn.example.com/a.png"></p>'
    assert resolve_cid_images(plain, msg) == plain


def test_sanitize_html_blocks_xss_and_invalid_data_uris_on_img_and_anchor():
    valid_png_uri = _to_data_uri("image/png", _PNG_BYTES)
    svg_b64 = base64.b64encode(b'<svg onload="alert(1)"></svg>').decode("ascii")
    oversized_png = _to_data_uri(
        "image/png", b"\x89PNG\r\n\x1a\n" + b"\x00" * (256 * 1024)
    )

    raw_html = (
        f'<img src="  {valid_png_uri}  " alt="valid">'
        f'<img src="data:image/svg+xml;base64,{svg_b64}" alt="svg-b64">'
        '<img src="data:image/svg+xml,<svg onload=alert(1)>" alt="svg-raw">'
        '<img src="data:text/html,<script>alert(1)</script>" alt="html-img">'
        f'<img src="data:image/png;base64,{svg_b64}" alt="disguised-svg">'
        '<img src="data:image/png;base64,!!!invalid!!!" alt="bad-b64">'
        f'<img src="{oversized_png}" alt="too-big">'
        f'<img src="da&#x09;ta:image/svg+xml;base64,{svg_b64}" alt="tab-svg">'
        '<a href="data:text/html,<script>alert(1)</script>">html link</a>'
        f'<a href="{valid_png_uri}">png link</a>'
        '<a href="da&#x09;ta:text/html,evil">tab link</a>'
        '<a href="DATA:text/plain,upper">upper link</a>'
        '<a href="javascript:alert(1)">js link</a>'
        '<a href="mailto:hi@example.com">mail link</a>'
        '<a href="https://example.com/post">web link</a>'
    )
    cleaned = sanitize_html(raw_html)

    # Valid raster data:image survives with trimmed src.
    assert f'src="{valid_png_uri}"' in cleaned
    # Every dangerous / non-whitelisted img is decomposed.
    for dropped_alt in (
        "svg-b64",
        "svg-raw",
        "html-img",
        "disguised-svg",
        "bad-b64",
        "too-big",
        "tab-svg",
    ):
        assert dropped_alt not in cleaned
    # Anchors never keep data: or javascript: hrefs, even for valid PNG data URIs.
    assert "href=" in cleaned
    assert 'href="data:' not in cleaned.lower()
    assert "da\tta:" not in cleaned.lower()
    assert "javascript:" not in cleaned.lower()
    assert 'href="mailto:hi@example.com"' in cleaned
    assert 'href="https://example.com/post"' in cleaned
    # Anchor text is preserved when href is stripped.
    assert "html link" in cleaned
    assert "png link" in cleaned
    assert "tab link" in cleaned

    # Direct defense-in-depth check on nh3 attribute_filter.
    assert _filter_sanitized_attribute("a", "href", valid_png_uri) is None
    assert _filter_sanitized_attribute("a", "href", "da\tta:text/html,x") is None
    assert (
        _filter_sanitized_attribute(
            "img", "src", f"data:image/svg+xml;base64,{svg_b64}"
        )
        is None
    )
    assert _filter_sanitized_attribute("img", "src", valid_png_uri) == valid_png_uri


def test_sanitize_html_enforces_cumulative_cap_on_raw_data_images():
    chunk = b"\x89PNG\r\n\x1a\n" + b"\x03" * (250 * 1024 - 8)
    assert len(chunk) == 250 * 1024
    uri = _to_data_uri("image/png", chunk)
    # 5 x 250 KiB = 1250 KiB > 1 MiB -> first 4 survive (1000 KiB), 5th is decomposed.
    raw_html = "".join(f'<img src="{uri}" alt="raw-{i}">' for i in range(5))
    cleaned = sanitize_html(raw_html)

    assert cleaned.count("data:image/png;base64,") == 4
    assert 'alt="raw-3"' in cleaned
    assert 'alt="raw-4"' not in cleaned


# ---------------------------------------------------------------------------
# 2. Footer cutoff & subject prefix helpers
# ---------------------------------------------------------------------------


def test_strip_after_marker_handles_paragraphs_inline_and_no_match():
    simple = (
        "<p>Intro paragraph.</p>"
        "<p>Main story.</p>"
        "<p>Forwarded this email? Subscribe here.</p>"
        "<p>Unsubscribe | Privacy</p>"
    )
    assert strip_after_marker(simple, None) == simple
    assert strip_after_marker(simple, "   ") == simple
    assert strip_after_marker(simple, "not present anywhere") == simple

    cut = strip_after_marker(simple, "  forwarded this email? ")
    assert "<p>Intro paragraph.</p>" in cut
    assert "<p>Main story.</p>" in cut
    assert "Forwarded" not in cut
    assert "Unsubscribe" not in cut
    assert "<p></p>" not in cut

    mid_para = (
        '<p>Final thought. Forwarded this email? <a href="https://x.test">Sub</a></p>'
        "<p>Footer</p>"
    )
    cut_mid = strip_after_marker(mid_para, "Forwarded this email?")
    assert cut_mid == "<p>Final thought.</p>"

    # Characters whose .lower() changes length (e.g. 'İ' -> 'i\u0307') must not drift slice offsets.
    unicode_para = "<p>İstanbul news. Forwarded this email? Extra</p><p>Footer</p>"
    assert strip_after_marker(unicode_para, "forwarded this email?") == (
        "<p>İstanbul news.</p>"
    )


def test_strip_after_marker_preserves_article_in_nested_tables_and_wrappers():
    table_html = (
        "<table><tbody>"
        "<tr><td><p>Article paragraph 1</p><p>Article paragraph 2</p></td></tr>"
        '<tr><td><img src="https://cdn.example.com/chart.png"></td></tr>'
        '<tr><td><p>Forwarded this email? <a href="https://sub.example">Join</a></p></td></tr>'
        "<tr><td>Manage preferences</td></tr>"
        "</tbody></table>"
        "<div>Legal footer</div>"
    )
    cut_table = strip_after_marker(table_html, "Forwarded this email?")
    assert "Article paragraph 1" in cut_table
    assert "Article paragraph 2" in cut_table
    assert "https://cdn.example.com/chart.png" in cut_table
    assert "Forwarded this email?" not in cut_table
    assert "Manage preferences" not in cut_table
    assert "Legal footer" not in cut_table

    # Huge wrapper div containing both article and footer block.
    wrapper_html = (
        '<div class="wrapper">'
        "<p>Lead paragraph</p>"
        '<div><span>Thanks for reading!</span><a href="https://unsub.example">Unsub</a></div>'
        "<p>Trailing legal</p>"
        "</div>"
    )
    cut_wrapper = strip_after_marker(wrapper_html, "Thanks for reading!")
    assert "<p>Lead paragraph</p>" in cut_wrapper
    assert "Thanks for reading!" not in cut_wrapper
    assert "Unsub" not in cut_wrapper
    assert "Trailing legal" not in cut_wrapper

    # Image-only article row is preserved even when it has no text.
    image_only_table = (
        '<table><tr><td><img src="https://cdn.example.com/comic.png"></td></tr>'
        "<tr><td>Unsubscribe here</td></tr></table>"
    )
    cut_img = strip_after_marker(image_only_table, "Unsubscribe here")
    assert "https://cdn.example.com/comic.png" in cut_img
    assert "Unsubscribe here" not in cut_img

    # Marker text inside <style> or <script> must be ignored.
    style_html = (
        "<style>/* Forwarded this email? */ .a { color: red; }</style>"
        "<p>Real content</p>"
        "<p>Forwarded this email?</p><p>Footer</p>"
    )
    cut_style = strip_after_marker(style_html, "Forwarded this email?")
    assert "<p>Real content</p>" in cut_style
    assert "Footer" not in cut_style


def test_strip_subject_prefix_variants_and_empty_guard():
    assert strip_subject_prefix("Weekly Issue 1", None) == "Weekly Issue 1"
    assert strip_subject_prefix("Weekly Issue 1", "   ") == "Weekly Issue 1"
    assert strip_subject_prefix("Unrelated Subject", "Digest") == "Unrelated Subject"

    assert strip_subject_prefix("[Tech Weekly] Issue 42", "[tech weekly]") == "Issue 42"
    assert strip_subject_prefix("  Daily Digest: AI News", "Daily Digest") == "AI News"
    assert strip_subject_prefix("Stratechery - Big Tech", "stratechery") == "Big Tech"
    assert strip_subject_prefix("Stratechery – Big Tech", "Stratechery") == "Big Tech"
    assert strip_subject_prefix("Stratechery — Big Tech", "Stratechery") == "Big Tech"
    assert strip_subject_prefix("Morning Brew | Markets", "Morning Brew") == "Markets"

    # Never return empty string if stripping removes the entire subject.
    assert strip_subject_prefix("Daily Digest", "Daily Digest") == "Daily Digest"
    assert strip_subject_prefix("Daily Digest: — | ", "daily digest") == (
        "Daily Digest: — | "
    )


# ---------------------------------------------------------------------------
# 3. Lead image extraction
# ---------------------------------------------------------------------------


def test_extract_lead_image_url_filters_skips_and_cleans():
    assert extract_lead_image_url(None) is None
    assert extract_lead_image_url("") is None
    assert extract_lead_image_url("<p>No images here</p>") is None

    valid_data_uri = _to_data_uri("image/png", _PNG_BYTES)
    long_url = f"https://cdn.example.com/{'a' * 2040}.jpg"
    html_doc = (
        f'<img src="{valid_data_uri}" width="600" height="400">'
        '<img src="cid:inline@news.example" width="600" height="400">'
        '<img src="/relative/banner.png" width="600" height="400">'
        '<img src="//protocol-relative.example/a.png" width="600" height="400">'
        '<img src="https://:80/hostless.png" width="600" height="400">'
        '<img src="https://user@/hostless-user.png" width="600" height="400">'
        '<img src="https://track.example/pixel.gif" width="1" height="1">'
        '<img src="https://cdn.example.com/icon16.png" width="16" height="16">'
        '<img src="https://cdn.example.com/icon32.png" width="32px" height="64">'
        '<img src="https://cdn.example.com/thin.png" width="600" height="32">'
        f'<img src="{long_url}" width="800" height="600">'
        '<img src="https://cdn.example.com/hero.webp?utm_source=nl&w=1200&fbclid=abc" width="800" height="450">'
        '<img src="https://cdn.example.com/second.jpg" width="800">'
    )
    assert (
        extract_lead_image_url(html_doc) == "https://cdn.example.com/hero.webp?w=1200"
    )

    # 33px and fluid/unsized images are accepted.
    assert (
        extract_lead_image_url(
            '<img src="http://cdn.example.com/thumb.png" width="33" height="33">'
        )
        == "http://cdn.example.com/thumb.png"
    )
    assert (
        extract_lead_image_url(
            '<img src="https://cdn.example.com/fluid.jpg" width="100%">'
        )
        == "https://cdn.example.com/fluid.jpg"
    )


# ---------------------------------------------------------------------------
# 4. Feed output enrichment (icon_url, JSON summary/image, Atom/RSS enclosures)
# ---------------------------------------------------------------------------


def test_custom_newsletter_icon_url_in_atom_rss_and_json_feeds(db_session: Session):
    custom_icon = "https://assets.example.com/brand-icon.png"
    nl_with_icon = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Branded Weekly",
            sender_emails=["brand@example.com"],
            icon_url=custom_icon,
        ),
    )
    create_entry(
        db_session,
        EntryCreate(
            subject="Branded Issue",
            body="<p>Hello world</p>",
            message_id=f"<{uuid.uuid4()}@example.com>",
        ),
        nl_with_icon.id,
    )

    base = "https://feeds.example.com"

    # Atom uses custom icon for logo & icon.
    atom_bytes = generate_feed(
        db_session, nl_with_icon.id, base_url=base, feed_format="atom"
    )
    assert atom_bytes is not None
    atom_root = ET.fromstring(atom_bytes)
    atom_ns = {"atom": "http://www.w3.org/2005/Atom"}
    assert atom_root.findtext("atom:logo", namespaces=atom_ns) == custom_icon
    assert atom_root.findtext("atom:icon", namespaces=atom_ns) == custom_icon

    # RSS uses custom icon for channel image.
    rss_bytes = generate_feed(
        db_session, nl_with_icon.id, base_url=base, feed_format="rss"
    )
    assert rss_bytes is not None
    rss_root = ET.fromstring(rss_bytes)
    assert rss_root.findtext("channel/image/url") == custom_icon

    # JSON Feed uses custom icon for icon & favicon.
    json_bytes = generate_feed(
        db_session, nl_with_icon.id, base_url=base, feed_format="json"
    )
    assert json_bytes is not None
    json_data = json.loads(json_bytes.decode("utf-8"))
    assert json_data["icon"] == custom_icon
    assert json_data["favicon"] == custom_icon

    # Invalid or hostless icon_url falls back to default logo.png and favicon.ico.
    for invalid_icon in (
        "javascript:alert(1)",
        "https://:80/icon.png",
        "https://user@/icon.png",
    ):
        fallback_json = json.loads(
            _build_json_feed(
                title="Fallback",
                feed_url=f"{base}/api/feeds/1?format=json",
                description="Desc",
                base_url=base,
                entries=[],
                icon_url=invalid_icon,
            ).decode("utf-8")
        )
        assert fallback_json["icon"] == f"{base}/logo.png"
        assert fallback_json["favicon"] == f"{base}/favicon.ico"

    # Master feed continues using default logo & favicon.
    master_json = json.loads(
        generate_master_feed(db_session, base_url=base, feed_format="json").decode(
            "utf-8"
        )
    )
    assert master_json["icon"] == f"{base}/logo.png"
    assert master_json["favicon"] == f"{base}/favicon.ico"


def test_json_feed_summary_image_and_atom_rss_enclosures():
    received = datetime(2026, 12, 10, 14, 0, tzinfo=UTC)
    newsletter = SimpleNamespace(name="Visual Weekly", tags="Design")

    entries = [
        SimpleNamespace(
            id="entry-png",
            subject="PNG Hero",
            body=(
                '<p><img src="https://cdn.example.com/icon.png" width="16" height="16">'
                '<img src="https://cdn.example.com/hero.PNG?utm_source=nl&w=800" width="800">'
                "First paragraph summary text.</p>"
            ),
            received_at=received,
            url="https://visual.example.com/posts/1",
            newsletter=newsletter,
        ),
        SimpleNamespace(
            id="entry-webp",
            subject="WebP Hero",
            body='<p><img src="https://cdn.example.com/pic.webp">WebP body</p>',
            received_at=received,
            url=None,
            newsletter=newsletter,
        ),
        SimpleNamespace(
            id="entry-gif",
            subject="GIF Hero",
            body='<p><img src="https://cdn.example.com/anim.gif">GIF body</p>',
            received_at=received,
            url=None,
            newsletter=newsletter,
        ),
        SimpleNamespace(
            id="entry-default-jpeg",
            subject="No Ext Hero",
            body='<p><img src="https://cdn.example.com/media/12345">JPEG fallback</p>',
            received_at=received,
            url=None,
            newsletter=newsletter,
        ),
        SimpleNamespace(
            id="entry-no-img",
            subject="Empty Body Fallback Subject",
            body="",
            received_at=received,
            url=None,
            newsletter=newsletter,
        ),
    ]

    # JSON Feed: summary always set (falls back to subject), image set when lead image exists.
    json_bytes = _render_feed(
        feed_format="json",
        feed_id="urn:letterfeed:test",
        title="Visual Weekly",
        feed_url="https://feeds.example.com/api/feeds/visual?format=json",
        description="Visual feed",
        base_url="https://feeds.example.com",
        entries=entries,
    )
    items_by_id = {
        item["id"]: item for item in json.loads(json_bytes.decode("utf-8"))["items"]
    }
    assert (
        items_by_id["urn:letterfeed:entry:entry-png"]["summary"]
        == "First paragraph summary text."
    )
    assert (
        items_by_id["urn:letterfeed:entry:entry-png"]["image"]
        == "https://cdn.example.com/hero.PNG?w=800"
    )
    assert (
        items_by_id["urn:letterfeed:entry:entry-webp"]["image"]
        == "https://cdn.example.com/pic.webp"
    )
    assert (
        items_by_id["urn:letterfeed:entry:entry-no-img"]["summary"]
        == "Empty Body Fallback Subject"
    )
    assert "image" not in items_by_id["urn:letterfeed:entry:entry-no-img"]

    # RSS 2.0: valid XML with <enclosure url="..." length="0" type="..."/>.
    rss_bytes = _render_feed(
        feed_format="rss",
        feed_id="urn:letterfeed:test",
        title="Visual Weekly",
        feed_url="https://feeds.example.com/api/feeds/visual?format=rss",
        description="Visual feed",
        base_url="https://feeds.example.com",
        entries=entries,
    )
    rss_root = ET.fromstring(rss_bytes)
    rss_items = {
        item.findtext("guid"): item for item in rss_root.findall("channel/item")
    }
    expected_enclosures = {
        "urn:letterfeed:entry:entry-png": (
            "https://cdn.example.com/hero.PNG?w=800",
            "image/png",
        ),
        "urn:letterfeed:entry:entry-webp": (
            "https://cdn.example.com/pic.webp",
            "image/webp",
        ),
        "urn:letterfeed:entry:entry-gif": (
            "https://cdn.example.com/anim.gif",
            "image/gif",
        ),
        "urn:letterfeed:entry:entry-default-jpeg": (
            "https://cdn.example.com/media/12345",
            "image/jpeg",
        ),
    }
    for guid, (expected_url, expected_type) in expected_enclosures.items():
        enc = rss_items[guid].find("enclosure")
        assert enc is not None
        assert enc.get("url") == expected_url
        assert enc.get("length") == "0"
        assert enc.get("type") == expected_type
    assert rss_items["urn:letterfeed:entry:entry-no-img"].find("enclosure") is None

    # Atom: valid XML with <link rel="enclosure" type="..." length="0"/> alongside alternate link.
    atom_bytes = _render_feed(
        feed_format="atom",
        feed_id="urn:letterfeed:test",
        title="Visual Weekly",
        feed_url="https://feeds.example.com/api/feeds/visual",
        description="Visual feed",
        base_url="https://feeds.example.com",
        entries=entries,
    )
    atom_root = ET.fromstring(atom_bytes)
    atom_ns = {"atom": "http://www.w3.org/2005/Atom"}
    atom_entries = {
        el.findtext("atom:id", namespaces=atom_ns): el
        for el in atom_root.findall("atom:entry", atom_ns)
    }

    png_links = atom_entries["urn:letterfeed:entry:entry-png"].findall(
        "atom:link", atom_ns
    )
    alt_links = [lnk for lnk in png_links if lnk.get("rel") == "alternate"]
    assert len(alt_links) == 1
    assert alt_links[0].get("href") == "https://visual.example.com/posts/1"

    for entry_id, (expected_url, expected_type) in expected_enclosures.items():
        links = atom_entries[entry_id].findall("atom:link", atom_ns)
        enc_links = [lnk for lnk in links if lnk.get("rel") == "enclosure"]
        assert len(enc_links) == 1
        assert enc_links[0].get("href") == expected_url
        assert enc_links[0].get("type") == expected_type
        assert enc_links[0].get("length") == "0"

    assert (
        atom_entries["urn:letterfeed:entry:entry-no-img"].findall("atom:link", atom_ns)
        == []
    )
