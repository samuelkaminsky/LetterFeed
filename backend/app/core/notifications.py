"""SMTP and webhook notification helpers for LetterFeed."""

import json
import smtplib
import urllib.request
from email.message import EmailMessage
from urllib.parse import urlsplit

from app.core.config import settings as env_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

_SMTP_TIMEOUT_SECONDS = 30
_WEBHOOK_TIMEOUT_SECONDS = 10


def _sanitize_header_value(value: str) -> str:
    """Return a single-line latin-1-safe string suitable for an HTTP header value."""
    single_line = " ".join(value.splitlines()).strip()
    return single_line.encode("latin-1", errors="ignore").decode("latin-1").strip()


def _validate_webhook_url(raw_url: str) -> str | None:
    """Validate that a webhook URL uses HTTP(S), has a hostname, and has no control chars."""
    candidate = raw_url.strip()
    if not candidate or any(ch.isspace() or ord(ch) < 0x20 for ch in candidate):
        return None
    try:
        parts = urlsplit(candidate)
        _ = parts.port
    except ValueError:
        return None
    if (
        parts.scheme.lower() not in {"http", "https"}
        or not parts.netloc
        or not parts.hostname
    ):
        return None
    return candidate


def send_smtp_email(
    subject: str,
    content: str,
    imap_username: str = "",
) -> bool:
    """Send a plain-text email using the configured SMTP settings.

    Args:
        subject: Email subject line.
        content: Plain-text email body.
        imap_username: Optional IMAP username fallback for the From header when
            ``smtp_username`` is unset.

    Returns:
        ``True`` if the email was handed off to the SMTP server, ``False`` otherwise.
    """
    if not (env_settings.smtp_server and env_settings.notification_email_to):
        return False

    from_address = (
        env_settings.smtp_username or imap_username or env_settings.imap_username
    )
    if not from_address:
        logger.warning(
            "Skipping notification email: no sender From address is configured."
        )
        return False

    try:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = from_address
        msg["To"] = env_settings.notification_email_to
        msg.set_content(content)

        with smtplib.SMTP(
            env_settings.smtp_server,
            env_settings.smtp_port,
            timeout=_SMTP_TIMEOUT_SECONDS,
        ) as server:
            server.starttls()
            if env_settings.smtp_username and env_settings.smtp_password:
                server.login(env_settings.smtp_username, env_settings.smtp_password)
            server.send_message(msg)
        logger.info(f"Notification email sent to {env_settings.notification_email_to}")
        return True
    except Exception as e:
        logger.error(f"Failed to send notification email: {e}")
        return False


def send_webhook_notification(
    title: str,
    message: str,
    *,
    event: str,
    extra: dict[str, object] | None = None,
) -> bool:
    """Post a JSON notification payload to the configured alert webhook URL.

    Compatible with Slack (``text``), Discord (``content``), ntfy.sh (``Title``
    header), and generic JSON webhook consumers. Never raises on network or
    configuration errors.

    Args:
        title: Notification title.
        message: Human-readable notification message body.
        event: Machine-readable event identifier (e.g. ``"new_newsletter"``).
        extra: Optional extra fields merged into the JSON payload without
            overwriting core notification keys.

    Returns:
        ``True`` if the webhook returned a 2xx HTTP status, ``False`` otherwise.
    """
    raw_url = (env_settings.alert_webhook_url or "").strip()
    if not raw_url:
        return False

    validated_url = _validate_webhook_url(raw_url)
    if validated_url is None:
        logger.warning(
            "Skipping webhook notification: invalid alert_webhook_url scheme or host."
        )
        return False

    summary_text = f"{title}\n\n{message}" if message else title
    payload: dict[str, object] = {
        "event": event,
        "title": title,
        "message": message,
        "text": summary_text,
        "content": summary_text,
        "instance": env_settings.app_base_url,
    }
    if extra:
        for key, value in extra.items():
            if key not in payload:
                payload[key] = value

    headers = {
        "Content-Type": "application/json",
        "User-Agent": "LetterFeed",
        "Title": _sanitize_header_value(title) or "LetterFeed",
    }

    try:
        data = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            validated_url,
            data=data,
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(
            request, timeout=_WEBHOOK_TIMEOUT_SECONDS
        ) as response:
            status = getattr(response, "status", None)
            if status is None:
                status = response.getcode()
            if status is not None and not (200 <= int(status) < 300):
                logger.warning(
                    f"Webhook notification failed with HTTP status {status}."
                )
                return False
        logger.info(f"Webhook notification sent for event '{event}'.")
        return True
    except Exception as e:
        logger.error(f"Failed to send webhook notification for event '{event}': {e}")
        return False


def send_new_newsletter_notification(
    newsletter_name: str,
    sender_email: str,
    rss_feed_url: str,
    imap_username: str = "",
) -> bool:
    """Notify via SMTP and/or webhook when a new newsletter is auto-added.

    Args:
        newsletter_name: Display name of the new newsletter.
        sender_email: Sender address associated with the newsletter.
        rss_feed_url: Feed URL for the newly created newsletter.
        imap_username: Optional IMAP username fallback for SMTP From address.

    Returns:
        ``True`` if at least one notification channel succeeded.
    """
    title = f"[LetterFeed] New Newsletter: {newsletter_name}"
    content = (
        "New newsletter detected!\n\n"
        f"Name: {newsletter_name}\n"
        f"Sender: {sender_email}\n"
        f"RSS Feed: {rss_feed_url}"
    )
    smtp_sent = send_smtp_email(
        subject=title,
        content=content,
        imap_username=imap_username,
    )
    webhook_sent = send_webhook_notification(
        title=title,
        message=content,
        event="new_newsletter",
        extra={
            "newsletter_name": newsletter_name,
            "sender_email": sender_email,
            "rss_feed_url": rss_feed_url,
        },
    )
    return smtp_sent or webhook_sent


def send_sync_failure_notification(
    consecutive_failures: int,
    error_message: str,
    imap_username: str = "",
) -> bool:
    """Notify via SMTP and/or webhook after repeated email sync failures.

    Args:
        consecutive_failures: Number of consecutive failed sync attempts.
        error_message: Latest synchronization error description.
        imap_username: Optional IMAP username fallback for SMTP From address.

    Returns:
        ``True`` if at least one notification channel succeeded.
    """
    title = f"[LetterFeed] Sync Failed ({consecutive_failures} consecutive)"
    content = (
        f"LetterFeed email synchronization has failed {consecutive_failures} consecutive time(s).\n\n"
        f"Latest error:\n{error_message}\n\n"
        f"Instance: {env_settings.app_base_url}"
    )
    smtp_sent = send_smtp_email(
        subject=title,
        content=content,
        imap_username=imap_username,
    )
    webhook_sent = send_webhook_notification(
        title=title,
        message=content,
        event="sync_failure",
        extra={
            "consecutive_failures": consecutive_failures,
            "error_message": error_message,
        },
    )
    return smtp_sent or webhook_sent
