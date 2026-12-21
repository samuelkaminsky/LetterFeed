from email.message import EmailMessage

from app.core.sanitization import (
    clean_tracking_params,
    extract_canonical_url,
    format_plain_text_as_html,
    html_to_plain_summary,
    sanitize_html,
)


def test_sanitize_html_preserves_rich_safe_tags_and_table_attrs():
    raw_html = (
        "<h1>Title</h1><h2>Subtitle</h2><h5>H5</h5><h6>H6</h6>"
        "<blockquote>Quote</blockquote>"
        "<pre><code>print(1)</code></pre>"
        "<hr>"
        "<p><del>old</del> <s>strike</s> <sub>2</sub> <sup>3</sup> "
        "<b>bold</b> <i>italic</i> <small>note</small> <mark>hi</mark></p>"
        "<table><thead><tr><th colspan='2'>Header</th></tr></thead>"
        "<tbody><tr><td rowspan='2'>A</td><td>B</td></tr></tbody>"
        "<tfoot><tr><td>Foot</td></tr></tfoot></table>"
    )
    cleaned = sanitize_html(raw_html)

    for tag in (
        "<h1>Title</h1>",
        "<h2>Subtitle</h2>",
        "<h5>H5</h5>",
        "<h6>H6</h6>",
        "<blockquote>Quote</blockquote>",
        "<pre><code>print(1)</code></pre>",
        "<hr>",
        "<del>old</del>",
        "<s>strike</s>",
        "<sub>2</sub>",
        "<sup>3</sup>",
        "<b>bold</b>",
        "<i>italic</i>",
        "<small>note</small>",
        "<mark>hi</mark>",
        "<table>",
        "<thead>",
        "<tbody>",
        "<tfoot>",
        "<tr>",
        '<th colspan="2">Header</th>',
        '<td rowspan="2">A</td>',
    ):
        assert tag in cleaned


def test_sanitize_html_strips_dangerous_tags_attrs_and_schemes():
    raw_html = (
        "<script>alert(1)</script>"
        "<style>body { display: none; }</style>"
        '<iframe src="https://evil.example"></iframe>'
        '<form action="/steal"><input name="pw"></form>'
        '<object data="evil.swf"></object>'
        '<p style="color:red" onclick="alert(1)">Safe text</p>'
        '<img src="https://example.com/ok.png" onerror="alert(1)" alt="ok">'
        '<a href="javascript:alert(1)">js link</a>'
        '<a href="data:text/html,<script>alert(1)</script>">data link</a>'
        '<img src="data:image/png;base64,AAAA" alt="data img">'
    )
    cleaned = sanitize_html(raw_html)

    for forbidden in (
        "<script",
        "alert(1)",
        "<style",
        "display: none",
        "<iframe",
        "<form",
        "<object",
        "style=",
        "onclick=",
        "onerror=",
        "javascript:",
        "data:",
    ):
        assert forbidden not in cleaned.lower()

    assert "<p>Safe text</p>" in cleaned
    assert 'src="https://example.com/ok.png"' in cleaned
    assert "js link" in cleaned
    assert "data link" in cleaned


def test_sanitize_html_strips_tracking_pixels_and_keeps_normal_images():
    raw_html = (
        '<img src="https://track.example/a.gif" width="1" height="1" alt="t1">'
        '<img src="https://track.example/b.gif" width="1px" height="20" alt="t2">'
        '<img src="https://track.example/c.gif" height="0" alt="t3">'
        '<img src="https://track.example/d.gif" height="0px" alt="t4">'
        '<img src="https://track.example/e.gif" width="0.5px" alt="t5">'
        '<img src="https://cdn.example/banner.png" width="600" height="400" alt="banner">'
        '<img src="https://cdn.example/fluid.png" width="100%" alt="fluid">'
        '<img src="https://cdn.example/auto.png" alt="auto">'
    )
    cleaned = sanitize_html(raw_html)

    assert "track.example" not in cleaned
    assert 'src="https://cdn.example/banner.png"' in cleaned
    assert 'src="https://cdn.example/fluid.png"' in cleaned
    assert 'src="https://cdn.example/auto.png"' in cleaned


def test_sanitize_html_strips_cid_images():
    raw_html = (
        "<p>Before</p>"
        '<img src="cid:logo@newsletter" alt="inline logo">'
        '<img src="  CID:header.png@abc  " alt="upper cid">'
        '<img src="https://cdn.example/real.png" alt="real">'
    )
    cleaned = sanitize_html(raw_html)

    assert "cid:" not in cleaned.lower()
    assert "inline logo" not in cleaned
    assert "upper cid" not in cleaned
    assert "<p>Before</p>" in cleaned
    assert 'src="https://cdn.example/real.png"' in cleaned


def test_sanitize_html_handles_empty_and_none():
    assert sanitize_html(None) == ""
    assert sanitize_html("") == ""


def test_format_plain_text_as_html():
    assert format_plain_text_as_html("") == ""
    assert format_plain_text_as_html("   \r\n \n\n  ") == ""

    raw = "Hello <b>world</b> & 'friends'\nLine two\r\n\r\nSecond para\r\nLine B\n  \nThird\x00!"
    formatted = format_plain_text_as_html(raw)
    assert formatted == (
        "<p>Hello &lt;b&gt;world&lt;/b&gt; &amp; &#x27;friends&#x27;<br>Line two</p>"
        "<p>Second para<br>Line B</p>"
        "<p>Third!</p>"
    )


def test_clean_tracking_params_removes_all_known_trackers_case_insensitively():
    url = (
        "https://example.com/post?id=42&UTM_SOURCE=nl&utm_medium=email&utm_custom=1"
        "&fbclid=fb&GCLID=gc&dclid=dc&gbraid=gb&wbraid=wb&mc_cid=mc1&mc_eid=mc2"
        "&mkt_tok=mt&oly_enc_id=oe&oly_anon_id=oa&_hsenc=he&_hsmi=hm&vero_id=vr"
        "&igshid=ig&s_cid=sc&empty=&page=2&page=3#comments"
    )
    assert (
        clean_tracking_params(url)
        == "https://example.com/post?id=42&empty=&page=2&page=3#comments"
    )
    assert (
        clean_tracking_params("http://example.com/only?utm_campaign=launch")
        == "http://example.com/only"
    )


def test_clean_tracking_params_preserves_legitimate_and_non_http_urls():
    clean_url = "https://example.com/read?sort=desc&flag=&topic=tech#top"
    assert clean_tracking_params(clean_url) == clean_url

    for non_http in (
        "",
        "mailto:hi@example.com?utm_source=x",
        "javascript:void(0)",
        "/relative/path?utm_source=x",
        "#section",
        "http://[invalid",
    ):
        assert clean_tracking_params(non_http) == non_http


def test_extract_canonical_url_from_headers_priority_and_message():
    headers = {
        "list-archive": "<https://example.com/archive/list?utm_source=x>",
        "ARCHIVED-AT": " <https://example.com/archive/issue-1?fbclid=123&id=7> ",
    }
    assert (
        extract_canonical_url("<p>body</p>", headers=headers)
        == "https://example.com/archive/issue-1?id=7"
    )

    msg = EmailMessage()
    msg["Archived-At"] = "<mailto:archive@example.com>"
    msg["List-Archive"] = (
        "<mailto:list@example.com>, <https://example.com/unsubscribe?id=1>, "
        "<https://example.com/issues/99?utm_medium=email>"
    )
    assert extract_canonical_url(None, headers=msg) == "https://example.com/issues/99"


def test_extract_canonical_url_from_anchor_phrases_and_rejections():
    html_with_phrases = (
        '<p><a href="#top">View in browser</a></p>'
        '<p><a href="mailto:test@example.com">View online</a></p>'
        '<p><a href="javascript:alert(1)">Read online</a></p>'
        '<p><a href="https://example.com/unsubscribe?token=1">Web version</a></p>'
        f'<p><a href="https://example.com/{"a" * 2050}">View post</a></p>'
        '<p><a href="https://example.com/posts/42?utm_source=nl&ref=ok">'
        "  Read\u200b this   online \u00a0 → </a></p>"
    )
    assert (
        extract_canonical_url(html_with_phrases)
        == "https://example.com/posts/42?ref=ok"
    )

    unrelated_html = (
        '<p><a href="https://example.com/books">Learn to read online books</a></p>'
        '<p><a href="/relative">View in browser</a></p>'
    )
    assert extract_canonical_url(unrelated_html) is None
    assert extract_canonical_url(None) is None


def test_extract_canonical_url_supports_expected_web_phrases():
    for phrase in (
        "View in browser",
        "View this email in your browser",
        "View online",
        "Read online",
        "Read in browser",
        "Read on the web",
        "Open in browser",
        "View on web",
        "Web version",
        "View post",
        "Read this online",
    ):
        html_doc = f'<a href="https://news.example.com/post">{phrase}</a>'
        assert extract_canonical_url(html_doc) == "https://news.example.com/post"


def test_sanitize_html_decomposes_hidden_preheaders_and_preserves_visible_styles():
    raw_html = (
        '<div style="display: none; color: #fff">Hidden display</div>'
        '<span style="VISIBILITY: HIDDEN">Hidden visibility</span>'
        '<p style="opacity: 0">Hidden opacity int</p>'
        '<p style="opacity: 0.00; color: red">Hidden opacity float</p>'
        '<div style="max-height: 0px; overflow: hidden">Hidden max-height px</div>'
        '<div style="max-height: 0em">Hidden max-height em</div>'
        '<div style="max-height: 0rem">Hidden max-height rem</div>'
        '<div style="max-height: 0%">Hidden max-height pct</div>'
        '<div style="max-height: 0.0px">Hidden max-height float px</div>'
        '<td style="font-size: 0">Hidden font unitless</td>'
        '<span style="font-size: 0px !important">Hidden font px</span>'
        '<div style="font-size: 0.0px">Hidden font float px</div>'
        '<div style="font-size: 0.0rem">Hidden font float rem</div>'
        '<div style="font-size: 0pt">Hidden font pt</div>'
        '<span style="opacity: .0">Hidden opacity dot zero</span>'
        '<div style="display: none"><span style="display: none">Nested hidden</span></div>'
        '<div style="opacity: 0.5">Keep opacity 0.5</div>'
        '<div style="opacity: .05">Keep opacity .05</div>'
        '<p style="font-size: 0.9rem">Keep font 0.9rem</p>'
        '<p style="font-size: 0.875rem">Keep font 0.875rem</p>'
        '<div style="max-height: 0.5em">Keep max-height 0.5em</div>'
        '<div style="max-height: 0.5rem">Keep max-height 0.5rem</div>'
        '<p style="min-font-size: 0px">Keep non-matching prop</p>'
    )
    cleaned = sanitize_html(raw_html)

    assert "Hidden " not in cleaned
    assert "Nested hidden" not in cleaned
    assert "Keep opacity 0.5" in cleaned
    assert "Keep opacity .05" in cleaned
    assert "Keep font 0.9rem" in cleaned
    assert "Keep font 0.875rem" in cleaned
    assert "Keep max-height 0.5em" in cleaned
    assert "Keep max-height 0.5rem" in cleaned
    assert "Keep non-matching prop" in cleaned
    assert "style=" not in cleaned.lower()


def test_sanitize_html_preserves_mjml_font_size_zero_layout_wrappers():
    mjml_html = (
        '<div style="display:none">Real hidden preheader</div>'
        '<span style="font-size:0px">Leaf zero-font preheader</span>'
        "<table><tbody><tr>"
        '<td style="direction:ltr;font-size:0px;padding:30px 16px 0;text-align:center;">'
        '<div style="display:inline-block;font-size:13px;">'
        "<table><tbody><tr>"
        '<td style="font-size:0px;padding:10px 16px;">'
        '<div class="styled-via-css-class">Headline inside MJML td</div>'
        "</td>"
        '<td style="font-size:0px;padding:0;">'
        '<img src="https://cdn.example/hero.jpg" alt="Hero">'
        "</td>"
        '<td style="font-size:0px;">'
        '<a href="https://example.com/post">Upgrade to unlock</a>'
        "</td>"
        "</tr></tbody></table>"
        "</div>"
        "</td>"
        "</tr></tbody></table>"
        '<div style="visibility:hidden"><span style="visibility:visible">Explicitly visible child</span></div>'
        '<div style="font-size:0px"><span style="font-size:14px">Inline positive font child</span></div>'
    )
    cleaned = sanitize_html(mjml_html)

    assert "Real hidden preheader" not in cleaned
    assert "Leaf zero-font preheader" not in cleaned
    assert "Headline inside MJML td" in cleaned
    assert 'src="https://cdn.example/hero.jpg"' in cleaned
    assert 'href="https://example.com/post"' in cleaned
    assert "Upgrade to unlock" in cleaned
    assert "Explicitly visible child" in cleaned
    assert "Inline positive font child" in cleaned


def test_sanitize_html_strips_spacers_and_cleans_anchor_hrefs():
    raw_html = (
        "<p>Hello\u200b\u200c\u200d\u2060\ufeff\u034f\u00adworld</p>"
        "<p>Alpha&nbsp; &nbsp; &nbsp; &nbsp;Beta</p>"
        "<p>One\u00a0Two\u00a0\u00a0Three Four</p>"
        "<pre><code>keep\u200bhere\u00a0\u00a0\u00a0\u00a0end</code></pre>"
        '<p><a href="https://example.com/story?utm_source=nl&id=9&gclid=xyz#s1">Read</a></p>'
    )
    cleaned = sanitize_html(raw_html)

    assert "<p>Helloworld</p>" in cleaned
    assert "<p>Alpha Beta</p>" in cleaned
    assert "<p>One&nbsp;Two&nbsp;&nbsp;Three Four</p>" in cleaned
    assert (
        "<pre><code>keep\u200bhere&nbsp;&nbsp;&nbsp;&nbsp;end</code></pre>" in cleaned
    )
    assert 'href="https://example.com/story?id=9#s1"' in cleaned
    assert "utm_source" not in cleaned
    assert "gclid" not in cleaned


def test_html_to_plain_summary():
    assert html_to_plain_summary("") == ""
    assert html_to_plain_summary("<p>Hello</p>", max_length=0) == ""

    rich = (
        "<style>.x{color:red}</style><script>bad()</script>"
        "<p>First\u200b paragraph.</p><p>Second\u00a0\u00a0\u00a0\u00a0paragraph.</p>"
    )
    assert html_to_plain_summary(rich) == "First paragraph. Second paragraph."

    assert (
        html_to_plain_summary("<p>alpha beta gamma delta</p>", max_length=13)
        == "alpha beta..."
    )
    assert (
        html_to_plain_summary("<p>alpha beta gamma delta</p>", max_length=12)
        == "alpha..."
    )
    assert (
        html_to_plain_summary("<p>supercalifragilistic</p>", max_length=10)
        == "superca..."
    )
    assert html_to_plain_summary("<p>abcdef</p>", max_length=3) == "abc"
