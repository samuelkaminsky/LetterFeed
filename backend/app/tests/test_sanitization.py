from app.core.sanitization import format_plain_text_as_html, sanitize_html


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
