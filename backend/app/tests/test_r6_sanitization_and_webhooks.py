"""Tests for R6 sanitization helpers, List-Unsubscribe extraction, and webhook notifications."""

import json
import urllib.error
from email.message import EmailMessage
from unittest.mock import MagicMock, patch
from urllib.parse import quote

import pytest

from app.core.config import Settings
from app.core.notifications import (
    send_new_newsletter_notification,
    send_smtp_email,
    send_sync_failure_notification,
    send_webhook_notification,
)
from app.core.sanitization import (
    clean_tracking_params,
    extract_canonical_url,
    extract_unsubscribe_url,
    sanitize_html,
    strip_after_marker,
    strip_before_marker,
    unwrap_redirect_url,
)

# ---------------------------------------------------------------------------
# 1. strip_before_marker
# ---------------------------------------------------------------------------


def test_strip_before_marker_handles_empty_missing_and_case_insensitive():
    html_doc = (
        "<p>Sponsored by Acme Corp.</p>"
        "<h2>Top Stories</h2>"
        "<p>First story body.</p>"
        "<p>Second story body.</p>"
    )
    assert strip_before_marker("", "Top Stories") == ""
    assert strip_before_marker(html_doc, None) == html_doc
    assert strip_before_marker(html_doc, "   ") == html_doc
    assert strip_before_marker(html_doc, "Not Found Marker") == html_doc

    stripped = strip_before_marker(html_doc, "  top stories ")
    assert "Sponsored by Acme" not in stripped
    assert "<h2>Top Stories</h2>" in stripped
    assert "<p>First story body.</p>" in stripped
    assert "<p>Second story body.</p>" in stripped


def test_strip_before_marker_handles_inline_prefix_siblings_and_unicode():
    inline_html = (
        '<div><p>Brought to you by <a href="https://ad.example">Sponsor</a>. '
        "In today's issue: Big news</p><p>Follow-up</p></div>"
    )
    stripped = strip_before_marker(inline_html, "in today's issue")
    assert stripped == "<div><p>In today's issue: Big news</p><p>Follow-up</p></div>"

    # Unicode case-folding length changes (e.g. 'İ' -> 'i\u0307') must not drift offsets.
    unicode_html = "<p>İstanbul sponsor intro. Top Stories: Market update</p>"
    assert strip_before_marker(unicode_html, "top stories") == (
        "<p>Top Stories: Market update</p>"
    )


def test_strip_before_marker_handles_nested_tables_and_skips_script_style_comments():
    table_html = (
        "<table><tbody>"
        '<tr><td><img src="https://cdn.example.com/ad.png"><p>Sponsor block</p></td></tr>'
        "<tr><td><h2>In today's issue</h2><p>Story 1</p></td></tr>"
        '<tr><td><img src="https://cdn.example.com/chart.png"><p>Story 2</p></td></tr>'
        "</tbody></table>"
    )
    stripped = strip_before_marker(table_html, "In today's issue")
    assert "Sponsor block" not in stripped
    assert "ad.png" not in stripped
    assert "<h2>In today's issue</h2>" in stripped
    assert "<p>Story 1</p>" in stripped
    assert "chart.png" in stripped
    assert "<p>Story 2</p>" in stripped

    # Marker appearing ONLY inside <script>, <style>, or HTML comment must not match.
    only_hidden = (
        "<style>/* Top Stories */ .a { color: red; }</style>"
        "<script>const title = 'Top Stories';</script>"
        "<!-- Top Stories -->"
        "<p>Keep everything unchanged</p>"
    )
    assert strip_before_marker(only_hidden, "Top Stories") == only_hidden

    # Marker inside <style> is skipped in favor of the real marker in visible text.
    style_plus_body = (
        "<style>/* Top Stories */</style>"
        "<p>Sponsor intro</p>"
        "<p>Top Stories</p>"
        "<p>Article body</p>"
    )
    stripped_body = strip_before_marker(style_plus_body, "Top Stories")
    assert "Sponsor intro" not in stripped_body
    assert "<p>Top Stories</p>" in stripped_body
    assert "<p>Article body</p>" in stripped_body


def test_strip_before_and_after_markers_compose_cleanly():
    full = (
        "<p>Sponsor intro</p>"
        "<h2>Main Digest</h2>"
        "<p>Real content</p>"
        "<p>Forwarded this email? Subscribe now.</p>"
        "<p>Legal footer</p>"
    )
    trimmed = strip_after_marker(
        strip_before_marker(full, "Main Digest"), "Forwarded this email?"
    )
    assert trimmed == "<h2>Main Digest</h2><p>Real content</p>"


# ---------------------------------------------------------------------------
# 2. Click-tracker redirect unwrapping & clean_tracking_params integration
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "tracker_url",
    [
        f"https://click.example.com/abc?url={quote('https://dest.example.org/post?id=1', safe='')}",
        f"https://clicks.newsletter.io/x?u={quote('https://dest.example.org/post?id=1', safe='')}",
        f"https://link.mail.beehiiv.com/ss?target={quote('https://dest.example.org/post?id=1', safe='')}",
        f"https://links.publisher.com/v1?redirect={quote('https://dest.example.org/post?id=1', safe='')}",
        f"https://track.sender.net/t?dest={quote('https://dest.example.org/post?id=1', safe='')}",
        f"https://email.mg.substack.com/m?destination={quote('https://dest.example.org/post?id=1', safe='')}",
        f"https://url.example.net/x?redir={quote('https://dest.example.org/post?id=1', safe='')}",
        f"https://go.news.example/x?r={quote('https://dest.example.org/post?id=1', safe='')}",
        f"https://mandrillapp.com/track?link={quote('https://dest.example.org/post?id=1', safe='')}",
        f"https://mailchimp.com/m?URL={quote('https://dest.example.org/post?id=1', safe='')}",
        f"https://sendgrid.net/ls?url={quote('https://dest.example.org/post?id=1', safe='')}",
        f"https://awstrack.me/L0?url={quote('https://dest.example.org/post?id=1', safe='')}",
        f"https://nam12.safelinks.protection.outlook.com/?url={quote('https://dest.example.org/post?id=1', safe='')}&data=abc",
        f"https://urldefense.com/v3?u={quote('https://dest.example.org/post?id=1', safe='')}",
        f"https://newsletter.example.com/click?url={quote('https://dest.example.org/post?id=1', safe='')}",
        f"https://newsletter.example.com/redirect?target={quote('https://dest.example.org/post?id=1', safe='')}",
        f"https://newsletter.example.com/track/123?dest={quote('https://dest.example.org/post?id=1', safe='')}",
        f"https://newsletter.example.com/l/abc?u={quote('https://dest.example.org/post?id=1', safe='')}",
        f"https://newsletter.example.com/r/abc?r={quote('https://dest.example.org/post?id=1', safe='')}",
        f"https://newsletter.example.com/link/99?link={quote('https://dest.example.org/post?id=1', safe='')}",
        f"https://newsletter.example.com/out?url={quote('https://dest.example.org/post?id=1', safe='')}",
        f"https://newsletter.example.com/go/offer?redir={quote('https://dest.example.org/post?id=1', safe='')}",
        f"https://newsletter.example.com/c/xyz?destination={quote('https://dest.example.org/post?id=1', safe='')}",
    ],
)
def test_unwrap_redirect_url_unwraps_known_trackers(tracker_url: str):
    assert unwrap_redirect_url(tracker_url) == "https://dest.example.org/post?id=1"


def test_unwrap_redirect_url_handles_nested_hops_depth_cap_cycles_and_double_encoding():
    # Skips non-URL param r=12345 and unwraps url=...
    mixed_params = (
        "https://click.example.com/r?r=12345"
        f"&url={quote('https://article.example.com/story', safe='')}"
    )
    assert unwrap_redirect_url(mixed_params) == "https://article.example.com/story"

    # Double-encoded inner URL
    double_encoded = "https://click.example.com/r?url=" + quote(
        quote("https://article.example.com/double?a=1", safe=""), safe=""
    )
    assert (
        unwrap_redirect_url(double_encoded) == "https://article.example.com/double?a=1"
    )

    # 3-hop chain unwraps completely
    final = "https://final.example.com/story"
    hop3 = f"https://track.example.com/c?url={quote(final, safe='')}"
    hop2 = f"https://click.example.com/r?dest={quote(hop3, safe='')}"
    hop1 = f"https://nam01.safelinks.protection.outlook.com/?url={quote(hop2, safe='')}"
    assert unwrap_redirect_url(hop1) == final

    # 4-hop chain stops at max depth 3
    hop0 = f"https://link.example.com/out?target={quote(hop1, safe='')}"
    assert unwrap_redirect_url(hop0) == hop3

    # Self-loop terminates cleanly
    loop_url = "https://click.example.com/r?url=https%3A%2F%2Fclick.example.com%2Fr"
    assert unwrap_redirect_url(loop_url) == "https://click.example.com/r"


@pytest.mark.parametrize(
    "unchanged_url",
    [
        "",
        "mailto:user@example.com?url=https://dest.example.com",
        "javascript:alert(1)",
        "/click?url=https://dest.example.com",
        "http://[invalid",
        # Non-tracker host and path must not be unwrapped
        f"https://example.com/post?url={quote('https://other.example.com', safe='')}",
        f"https://example.com/articles/golang?u={quote('https://go.dev', safe='')}",
        f"https://example.com/outlook?url={quote('https://microsoft.com', safe='')}",
        f"https://web.archive.org/save?url={quote('https://example.com/page', safe='')}",
        # Unsafe or malformed targets must not be unwrapped
        f"https://click.example.com/r?url={quote('javascript:alert(1)', safe='')}",
        f"https://click.example.com/r?url={quote('data:text/html,<script>alert(1)</script>', safe='')}",
        f"https://click.example.com/r?url={quote('ftp://files.example.com/a', safe='')}",
        f"https://click.example.com/r?url={quote('file:///etc/passwd', safe='')}",
        f"https://click.example.com/r?url={quote('http://localhost/admin', safe='')}",
        f"https://click.example.com/r?url={quote('http://sub.localhost:8080/', safe='')}",
        f"https://click.example.com/r?url={quote('http://127.0.0.1/secret', safe='')}",
        f"https://click.example.com/r?url={quote('http://127.0.0.5:9000/', safe='')}",
        f"https://click.example.com/r?url={quote('http://[::1]/secret', safe='')}",
        f"https://click.example.com/r?url={quote('http://[::ffff:127.0.0.1]/secret', safe='')}",
        f"https://click.example.com/r?url={quote('http://0.0.0.0/', safe='')}",
        f"https://click.example.com/r?url={quote('https://:80/nohost', safe='')}",
        f"https://click.example.com/r?url={quote('https://example.com:99999/badport', safe='')}",
        f"https://click.example.com/r?url={quote('https://example.com/has space', safe='')}",
        f"https://click.example.com/r?url={quote('https://example.com/' + 'a' * 2040, safe='')}",
    ],
)
def test_unwrap_redirect_url_preserves_non_trackers_and_rejects_unsafe_targets(
    unchanged_url: str,
):
    assert unwrap_redirect_url(unchanged_url) == unchanged_url


def test_clean_tracking_params_sanitize_html_and_canonical_url_unwrap_redirects():
    target_with_utm = "https://blog.example.com/issue-42?utm_source=nl&id=7&fbclid=xyz"
    wrapped_with_utm = f"https://click.example.com/r?url={quote(target_with_utm, safe='')}&utm_medium=email"
    assert (
        clean_tracking_params(wrapped_with_utm)
        == "https://blog.example.com/issue-42?id=7"
    )

    # Unwrapped target with no query string must still return unwrapped URL
    wrapped_clean = f"https://click.example.com/r?url={quote('https://blog.example.com/clean', safe='')}"
    assert clean_tracking_params(wrapped_clean) == "https://blog.example.com/clean"

    # sanitize_html applies unwrapping + tracking removal to <a href>
    raw_html = f'<p><a href="{wrapped_with_utm}">View in browser</a></p>'
    cleaned_html = sanitize_html(raw_html)
    assert 'href="https://blog.example.com/issue-42?id=7"' in cleaned_html
    assert "click.example.com" not in cleaned_html
    assert "utm_source" not in cleaned_html

    # extract_canonical_url automatically unwraps view-online tracker links
    assert extract_canonical_url(raw_html) == "https://blog.example.com/issue-42?id=7"


# ---------------------------------------------------------------------------
# 3. extract_unsubscribe_url
# ---------------------------------------------------------------------------


def test_extract_unsubscribe_url_prefers_https_over_http_over_mailto():
    assert extract_unsubscribe_url(None) is None
    assert extract_unsubscribe_url({}) is None

    headers_all = {
        "List-Unsubscribe": (
            "<mailto:unsub@example.com?subject=unsubscribe>, "
            "<http://example.com/unsub?utm_source=nl>, "
            "<https://example.com/unsub?utm_medium=email&id=42&fbclid=abc>"
        )
    }
    assert extract_unsubscribe_url(headers_all) == "https://example.com/unsub?id=42"

    headers_http_mailto = {
        "list-unsubscribe": (
            "<mailto:unsub@example.com>,\r\n"
            " <http://example.com/unsub?utm_campaign=weekly&token=xyz>"
        )
    }
    assert (
        extract_unsubscribe_url(headers_http_mailto)
        == "http://example.com/unsub?token=xyz"
    )

    headers_mailto_only = {
        "LIST-UNSUBSCRIBE": "<mailto:unsub@example.com?subject=unsubscribe>"
    }
    assert (
        extract_unsubscribe_url(headers_mailto_only)
        == "mailto:unsub@example.com?subject=unsubscribe"
    )

    # Works with EmailMessage and multiple List-Unsubscribe headers
    msg = EmailMessage()
    msg["List-Unsubscribe"] = "<mailto:unsub@example.com>"
    msg["List-Unsubscribe"] = (
        f"<https://click.example.com/r?url={quote('https://example.com/unsub?utm_source=x&t=1', safe='')}>"
    )
    assert extract_unsubscribe_url(msg) == "https://example.com/unsub?t=1"


def test_extract_unsubscribe_url_rejects_unsafe_malformed_and_oversized_entries():
    too_long = f"https://example.com/unsub?token={'a' * 2050}"
    headers = {
        "List-Unsubscribe": (
            "<javascript:alert(1)>, "
            "<data:text/html,<script>alert(1)</script>>, "
            "<ftp://example.com/unsub>, "
            "<mailto:>, "
            "<mailto:?subject=unsub>, "
            "<mailto:not-an-email>, "
            "<mailto:@example.com>, "
            "<mailto:user@>, "
            "<https://:80/nohost>, "
            "<https://example.com:99999/badport>, "
            f"<{too_long}>"
        )
    }
    assert extract_unsubscribe_url(headers) is None

    # Falls back to valid mailto when HTTP(S) entry is invalid/too long
    mixed = {
        "List-Unsubscribe": f"<javascript:void(0)>, <{too_long}>, <mailto:leave@example.com>"
    }
    assert extract_unsubscribe_url(mixed) == "mailto:leave@example.com"

    # Unbracketed fallback works too
    assert (
        extract_unsubscribe_url(
            {"List-Unsubscribe": "https://example.com/leave?utm_source=1"}
        )
        == "https://example.com/leave"
    )


# ---------------------------------------------------------------------------
# 4. Config & Notifications (SMTP + Webhook)
# ---------------------------------------------------------------------------


def test_config_alert_webhook_url_defaults_and_aliases():
    cfg = Settings()
    assert cfg.alert_webhook_url is None

    from_unprefixed = Settings.model_validate(
        {"ALERT_WEBHOOK_URL": "https://hooks.example.com/unprefixed"}
    )
    assert from_unprefixed.alert_webhook_url == "https://hooks.example.com/unprefixed"

    from_prefixed = Settings.model_validate(
        {"LETTERFEED_ALERT_WEBHOOK_URL": "https://hooks.example.com/prefixed"}
    )
    assert from_prefixed.alert_webhook_url == "https://hooks.example.com/prefixed"


def test_send_smtp_email_guards_delivery_and_error_handling():
    with (
        patch("app.core.notifications.env_settings") as mock_env,
        patch("app.core.notifications.smtplib.SMTP") as mock_smtp_cls,
    ):
        mock_env.smtp_server = None
        mock_env.notification_email_to = "ops@example.com"
        assert send_smtp_email("Subj", "Body") is False
        mock_smtp_cls.assert_not_called()

        mock_env.smtp_server = "smtp.example.com"
        mock_env.smtp_port = 587
        mock_env.smtp_username = ""
        mock_env.smtp_password = ""
        mock_env.imap_username = ""
        assert send_smtp_email("Subj", "Body") is False
        mock_smtp_cls.assert_not_called()

        # Falls back to imap_username when smtp_username is empty
        assert (
            send_smtp_email("Test Subject", "Hello", imap_username="imap@example.com")
            is True
        )
        mock_smtp = mock_smtp_cls.return_value.__enter__.return_value
        mock_smtp.starttls.assert_called_once()
        mock_smtp.login.assert_not_called()
        mock_smtp.send_message.assert_called_once()
        sent_msg = mock_smtp.send_message.call_args[0][0]
        assert sent_msg["From"] == "imap@example.com"
        assert sent_msg["To"] == "ops@example.com"
        assert sent_msg["Subject"] == "Test Subject"

        # Logs in when smtp_username and smtp_password are both configured
        mock_env.smtp_username = "bot@example.com"
        mock_env.smtp_password = "secret"
        assert send_smtp_email("Auth Subject", "Body") is True
        mock_smtp.login.assert_called_once_with("bot@example.com", "secret")

        # Never raises on SMTP failure
        mock_smtp_cls.side_effect = OSError("SMTP unreachable")
        assert send_smtp_email("Fail Subject", "Body") is False


def test_send_webhook_notification_noop_and_url_validation():
    with (
        patch("app.core.notifications.env_settings") as mock_env,
        patch("app.core.notifications.urllib.request.urlopen") as mock_urlopen,
    ):
        for unset_or_invalid in (
            None,
            "",
            "   ",
            "file:///etc/passwd",
            "ftp://hooks.example.com/x",
            "javascript:alert(1)",
            "https://:80/nohost",
            "https://hooks.example.com:99999/badport",
            "https://hooks.example.com/has space",
        ):
            mock_env.alert_webhook_url = unset_or_invalid
            assert (
                send_webhook_notification("Title", "Body", event="test_event") is False
            )
        mock_urlopen.assert_not_called()


def test_send_webhook_notification_payload_headers_and_error_safety():
    mock_response = MagicMock()
    mock_response.status = 204
    mock_response.__enter__.return_value = mock_response

    with (
        patch("app.core.notifications.env_settings") as mock_env,
        patch(
            "app.core.notifications.urllib.request.urlopen",
            return_value=mock_response,
        ) as mock_urlopen,
    ):
        mock_env.alert_webhook_url = "https://ntfy.example.com/letterfeed"
        mock_env.app_base_url = "https://feeds.example.com"

        ok = send_webhook_notification(
            "Alert 🚀\nSecond line",
            "Something happened",
            event="sync_failure",
            extra={"consecutive_failures": 3, "event": "cannot_override"},
        )
        assert ok is True
        mock_urlopen.assert_called_once()
        req, kwargs = mock_urlopen.call_args.args[0], mock_urlopen.call_args.kwargs
        assert kwargs["timeout"] == 10
        assert req.full_url == "https://ntfy.example.com/letterfeed"
        assert req.get_method() == "POST"
        assert req.get_header("Content-type") == "application/json"
        assert req.get_header("User-agent") == "LetterFeed"
        # Header sanitized to single-line latin-1 (no CR/LF or non-latin-1 emoji)
        title_header = req.get_header("Title")
        assert title_header is not None
        assert "\n" not in title_header
        assert "Alert" in title_header
        assert "Second line" in title_header

        body = json.loads(req.data.decode("utf-8"))
        assert body["event"] == "sync_failure"
        assert body["title"] == "Alert 🚀\nSecond line"
        assert body["message"] == "Something happened"
        assert body["text"] == "Alert 🚀\nSecond line\n\nSomething happened"
        assert body["content"] == "Alert 🚀\nSecond line\n\nSomething happened"
        assert body["instance"] == "https://feeds.example.com"
        assert body["consecutive_failures"] == 3

        # Non-2xx status returns False
        mock_response.status = 500
        assert send_webhook_notification("T", "M", event="e") is False

        # Network exceptions return False without raising
        mock_urlopen.side_effect = urllib.error.URLError("connection refused")
        assert send_webhook_notification("T", "M", event="e") is False


def test_send_new_newsletter_and_sync_failure_dispatch_both_channels():
    # Both channels must be invoked even when SMTP returns True (no short-circuiting).
    with (
        patch("app.core.notifications.send_smtp_email", return_value=True) as mock_smtp,
        patch(
            "app.core.notifications.send_webhook_notification", return_value=True
        ) as mock_webhook,
    ):
        assert (
            send_new_newsletter_notification(
                "Morning Tech",
                "news@tech.example",
                "https://feeds.example.com/api/feeds/1",
                imap_username="imap@example.com",
            )
            is True
        )
        mock_smtp.assert_called_once()
        mock_webhook.assert_called_once()
        assert mock_webhook.call_args.kwargs["event"] == "new_newsletter"
        assert mock_webhook.call_args.kwargs["extra"] == {
            "newsletter_name": "Morning Tech",
            "sender_email": "news@tech.example",
            "rss_feed_url": "https://feeds.example.com/api/feeds/1",
        }

    # Webhook-only success returns True; both failing returns False.
    with (
        patch("app.core.notifications.send_smtp_email", return_value=False),
        patch("app.core.notifications.send_webhook_notification", return_value=True),
    ):
        assert send_new_newsletter_notification("NL", "a@b.com", "https://f/1") is True

    with (
        patch("app.core.notifications.send_smtp_email", return_value=False),
        patch("app.core.notifications.send_webhook_notification", return_value=False),
    ):
        assert send_new_newsletter_notification("NL", "a@b.com", "https://f/1") is False

    # Sync failure dispatches both channels with expected event & extra metadata.
    with (
        patch("app.core.notifications.env_settings") as mock_env,
        patch("app.core.notifications.send_smtp_email", return_value=True) as mock_smtp,
        patch(
            "app.core.notifications.send_webhook_notification", return_value=False
        ) as mock_webhook,
    ):
        mock_env.app_base_url = "https://feeds.example.com"
        assert (
            send_sync_failure_notification(
                3, "IMAP connection timed out", imap_username="imap@example.com"
            )
            is True
        )
        mock_smtp.assert_called_once()
        assert "3 consecutive" in mock_smtp.call_args.kwargs["subject"]
        assert "IMAP connection timed out" in mock_smtp.call_args.kwargs["content"]
        mock_webhook.assert_called_once()
        assert mock_webhook.call_args.kwargs["event"] == "sync_failure"
        assert mock_webhook.call_args.kwargs["extra"] == {
            "consecutive_failures": 3,
            "error_message": "IMAP connection timed out",
        }

    with (
        patch("app.core.notifications.env_settings") as mock_env,
        patch("app.core.notifications.send_smtp_email", return_value=False),
        patch("app.core.notifications.send_webhook_notification", return_value=False),
    ):
        mock_env.app_base_url = "https://feeds.example.com"
        assert send_sync_failure_notification(3, "boom") is False
