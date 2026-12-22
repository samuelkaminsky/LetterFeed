"""MIME decoding, header parsing, HTML extraction, and newsletter matching helpers."""

import codecs
import email.utils
import fnmatch
import hashlib
import logging
import re
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from email.header import decode_header, make_header
from email.message import Message

from bs4 import BeautifulSoup
from readability import Document
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.core.sanitization import (
    format_plain_text_as_html,
    resolve_cid_images,
    sanitize_html,
    strip_after_marker,
    strip_before_marker,
    strip_control_chars,
)
from app.models.newsletters import Newsletter

logger = get_logger(__name__)

_LIST_ID_ANGLE_RE = re.compile(r"<([^>]+)>")


def _decode_part_bytes(payload: bytes, charset: str | None) -> str:
    """Decode MIME part bytes using a validated charset with UTF-8 and Latin-1 fallbacks."""
    if charset:
        cleaned_charset = charset.strip()
        if cleaned_charset:
            try:
                codecs.lookup(cleaned_charset)
                return payload.decode(cleaned_charset, errors="replace")
            except (LookupError, UnicodeError):
                pass
    try:
        return payload.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return payload.decode("latin-1", errors="replace")


def _get_email_body(msg: Message) -> str:
    """Extract the HTML body with inlined cid images, falling back to plain text."""
    html_parts: list[str] = []
    text_parts: list[str] = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        ctype = part.get_content_type()
        cdispo = str(part.get("Content-Disposition") or "").lower()
        if "attachment" in cdispo:
            continue

        if ctype not in ("text/html", "text/plain"):
            continue

        try:
            payload = part.get_payload(decode=True)
        except Exception as exc:
            logger.warning(f"Failed to decode MIME payload for {ctype} part: {exc}")
            continue

        if not isinstance(payload, bytes) or not payload:
            continue

        decoded = _decode_part_bytes(payload, part.get_content_charset())
        if not decoded.strip():
            continue

        if ctype == "text/html":
            html_parts.append(decoded)
        else:
            text_parts.append(decoded)

    html_body = "\n".join(html_parts)
    if html_body:
        return resolve_cid_images(html_body, msg)

    text_body = "\n".join(text_parts)
    return format_plain_text_as_html(text_body)


def _extract_and_clean_html(
    raw_html_content: str,
    *,
    document_cls: Callable[[str], Document] | None = None,
) -> dict[str, str]:
    """Extract and sanitize newsletter HTML (readability)."""
    # Remove NULL bytes and other control characters that can cause lxml to fail.
    clean_html_str = strip_control_chars(raw_html_content)

    doc_factory = document_cls or Document
    doc = doc_factory(clean_html_str)
    extracted_body = doc.summary(html_partial=True)

    cleaned_body = sanitize_html(extracted_body)

    title = doc.title()
    if not title or title == "no-title":
        soup = BeautifulSoup(cleaned_body, "html.parser")
        first_headline = soup.find(["h1", "h2", "h3"])
        title = first_headline.get_text(strip=True) if first_headline else "Newsletter"

    return {"title": title, "body": cleaned_body}


def _decode_header_value(value: str | None) -> str:
    """Decode an RFC 2047 email header value safely to a string."""
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def _matches_header_filter(header_value: str, pattern: str | None) -> bool:
    """Return True when pattern is empty or matches header_value case-insensitively."""
    if not pattern:
        return True
    needle = pattern.strip().lower()
    if not needle:
        return True
    haystack = header_value.lower()
    if "*" in needle or "?" in needle:
        return fnmatch.fnmatchcase(haystack, needle)
    return needle in haystack


def _synthetic_message_id(sender: str, date_hdr: str, raw_subject: str) -> str:
    """Build a deterministic synthetic Message-ID when an email lacks one."""
    digest = hashlib.sha256(
        f"{sender}|{date_hdr}|{raw_subject}".encode("utf-8", "ignore")
    ).hexdigest()
    return f"<synthetic-{digest}@letterfeed.local>"


def _parse_received_at(date_str: str | None) -> datetime | None:
    """Parse an RFC 2822 Date header into a naive UTC datetime."""
    if not date_str:
        return None
    try:
        parsed_dt = email.utils.parsedate_to_datetime(date_str)
        return (
            parsed_dt.astimezone(UTC).replace(tzinfo=None)
            if parsed_dt.tzinfo is not None
            else parsed_dt
        )
    except Exception as e:
        logger.warning(
            f"Failed to parse email date '{date_str}': {e}. Falling back to current UTC time."
        )
        return datetime.now(UTC).replace(tzinfo=None)


def _extract_list_id(raw_value: str) -> str | None:
    """Extract a clean List-Id identifier, preferring any angle-bracketed token."""
    stripped = raw_value.strip()
    if not stripped:
        return None
    match = _LIST_ID_ANGLE_RE.search(stripped)
    extracted = (match.group(1) if match else stripped).strip()
    return extracted or None


def _parse_optional_date(date_str: str | None) -> datetime | None:
    """Parse an RFC 2822 Date header into a naive UTC datetime, or return None."""
    if not date_str or not date_str.strip():
        return None
    try:
        parsed_dt = email.utils.parsedate_to_datetime(date_str.strip())
        return (
            parsed_dt.astimezone(UTC).replace(tzinfo=None)
            if parsed_dt.tzinfo is not None
            else parsed_dt
        )
    except Exception:
        return None


def _parse_sender_from_header(from_raw: str) -> tuple[str, str]:
    """Extract decoded display name and lowercase email address from a From header."""
    from_decoded = _decode_header_value(from_raw)
    display_name, raw_addr = email.utils.parseaddr(from_decoded)
    if not raw_addr:
        raw_display, raw_addr = email.utils.parseaddr(from_raw)
        display_name = _decode_header_value(raw_display) or display_name
    return display_name.strip(), raw_addr.strip().lower()


def _prepare_entry_body(
    body: str,
    newsletter: Newsletter,
    subject: str,
    sender: str,
    *,
    extractor: Callable[[str], dict[str, str]] | None = None,
    warn_logger: logging.Logger | None = None,
) -> str:
    """Optionally extract main content, sanitize HTML, and apply before/after cutoffs."""
    extract_fn = extractor or _extract_and_clean_html
    active_logger = warn_logger or logger
    if newsletter.extract_content:
        try:
            cleaned_data = extract_fn(body)
            cleaned_body = cleaned_data["body"]
        except Exception as e:
            active_logger.warning(
                f"Failed to extract content from email '{subject}' from {sender} for newsletter {newsletter.name}: {e}. "
                "Falling back to the sanitized raw body."
            )
            cleaned_body = sanitize_html(body)
    else:
        cleaned_body = sanitize_html(body)

    if newsletter.strip_before_text:
        cleaned_body = strip_before_marker(cleaned_body, newsletter.strip_before_text)

    if newsletter.strip_after_text:
        cleaned_body = strip_after_marker(cleaned_body, newsletter.strip_after_text)

    return cleaned_body


def _match_newsletters_for_sender(
    sender: str, sender_map: dict[str, list[Newsletter]]
) -> list[Newsletter]:
    """Collect all unique newsletters matching sender across exact and wildcard patterns."""
    matched: list[Newsletter] = []
    seen_ids: set[str] = set()

    def _add_candidates(candidates: object) -> None:
        if not candidates:
            return
        items: Iterable[Newsletter]
        if isinstance(candidates, list | tuple):
            items = candidates
        elif isinstance(candidates, Newsletter):
            items = (candidates,)
        else:
            return
        for nl in items:
            if nl.id not in seen_ids:
                seen_ids.add(nl.id)
                matched.append(nl)

    _add_candidates(sender_map.get(sender))
    for sender_pattern, nls in sender_map.items():
        if sender_pattern != sender and fnmatch.fnmatchcase(sender, sender_pattern):
            _add_candidates(nls)
    return matched


def _persist_unsubscribe_url(
    db: Session,
    newsletter: Newsletter,
    unsub_url: str | None,
) -> bool:
    """Persist a newly discovered unsubscribe URL on a newsletter if changed."""
    if not unsub_url or newsletter.unsubscribe_url == unsub_url:
        return False
    try:
        newsletter.unsubscribe_url = unsub_url
        db.commit()
        return True
    except Exception as exc:
        db.rollback()
        logger.warning(
            f"Failed to persist unsubscribe_url for newsletter_id={newsletter.id}: {exc}"
        )
        return False
