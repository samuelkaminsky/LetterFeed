import codecs
import email
import fnmatch
import hashlib
import imaplib
import re
import smtplib
import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.header import decode_header, make_header
from email.message import EmailMessage, Message
from email.parser import BytesHeaderParser
from typing import TypeGuard

from bs4 import BeautifulSoup
from readability import Document
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.config import settings as env_settings
from app.core.database import SessionLocal
from app.core.imap import (
    advertises_move,
    open_imap_connection,
    parse_folder_name,
    quote_mailbox,
    send_client_id,
)
from app.core.logging import get_logger
from app.core.sanitization import (
    extract_canonical_url,
    format_plain_text_as_html,
    resolve_cid_images,
    sanitize_html,
    strip_after_marker,
    strip_control_chars,
    strip_subject_prefix,
)
from app.core.sync_status import (
    record_sync_error,
    record_sync_start,
    record_sync_success,
)
from app.crud.entries import (
    bump_metadata_version,
    clear_latest_timestamp_cache,
    create_entry,
    get_all_entries_for_newsletter,
    get_entry_by_message_id,
    get_latest_entry_timestamp_cached,
)
from app.crud.feed_cache import (
    compute_feed_etag,
    delete_cached_feed,
    get_cached_feed,
    set_cached_feed,
)
from app.crud.newsletters import (
    create_newsletter,
    get_all_newsletters_for_processing,
    get_newsletter_by_identifier,
)
from app.crud.settings import get_settings
from app.models.newsletters import Newsletter
from app.schemas.entries import EntryCreate
from app.schemas.imap import DiscoveredSender, DiscoverSendersResponse
from app.schemas.newsletters import (
    BackfillResponse,
    NewsletterCreate,
    ReextractResponse,
    ReprocessResponse,
)
from app.schemas.settings import Settings
from app.services.feed_generator import generate_feed, generate_master_feed

logger = get_logger(__name__)

_HEADER_FETCH_SPEC = "(BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])"
_DISCOVER_HEADER_FETCH_SPEC = (
    "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE LIST-ID LIST-UNSUBSCRIBE)])"
)
_DISCOVER_MAX_SCAN = 250
_FULL_BODY_FETCH_SPEC = "(BODY.PEEK[])"
_HEADER_FETCH_BATCH_SIZE = 100
_SEQ_NUM_RE = re.compile(rb"^\s*(\d+)\b")
_UID_RE = re.compile(rb"\bUID\s+(\d+)\b", re.IGNORECASE)
_LIST_ID_ANGLE_RE = re.compile(r"<([^>]+)>")
_IMAP_MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


def _is_configured(settings: Settings | None) -> TypeGuard[Settings]:
    """Check if IMAP settings are configured."""
    if (
        not settings
        or not settings.imap_server
        or not settings.imap_username
        or not settings.imap_password
    ):
        logger.warning("IMAP settings are not configured. Skipping email processing.")
        return False
    return True


def _close_imap_connection(mail: imaplib.IMAP4 | None) -> None:
    """Close an IMAP connection cleanly without raising on teardown errors."""
    if mail is None:
        return
    try:
        mail.logout()
    except Exception:
        try:
            mail.shutdown()
        except Exception:
            pass


def _connect_to_imap_detailed(
    settings: Settings,
    search_folder: str,
    readonly: bool = False,
) -> tuple[imaplib.IMAP4 | None, str | None]:
    """Connect to the IMAP server and select the mailbox, returning any error detail."""
    mail: imaplib.IMAP4 | None = None
    try:
        logger.info(
            f"Connecting to IMAP server: {settings.imap_server}:{settings.imap_port} "
            f"(starttls={settings.imap_use_starttls})"
        )
        mail = open_imap_connection(
            settings.imap_server,
            port=settings.imap_port,
            use_starttls=settings.imap_use_starttls,
            timeout=30,
        )
        mail.login(settings.imap_username, settings.imap_password or "")
        send_client_id(mail)
        status, messages = mail.select(quote_mailbox(search_folder), readonly=readonly)
        if status != "OK":
            error_msg = (
                f"Failed to select mailbox '{search_folder}' "
                f"(status={status}, messages={messages})"
            )
            logger.error(error_msg)
            _close_imap_connection(mail)
            return None, error_msg
        logger.info(f"Selected mailbox: {search_folder} (readonly={readonly})")
        return mail, None
    except Exception as e:
        error_msg = f"Failed to connect to IMAP server '{settings.imap_server}': {e}"
        logger.error(error_msg, exc_info=True)
        _close_imap_connection(mail)
        return None, error_msg


def _connect_to_imap(settings: Settings, search_folder: str) -> imaplib.IMAP4 | None:
    """Connect to the IMAP server and select the mailbox."""
    mail, _ = _connect_to_imap_detailed(settings, search_folder)
    return mail


def _find_archive_folder(mail: imaplib.IMAP4) -> str | None:
    """Auto-detect an Archive folder on the IMAP server."""
    try:
        status, folders = mail.list()
        if status != "OK":
            logger.warning(f"Failed to list IMAP folders for auto-detection: {status}")
            return None

        archive_candidates: list[str] = []
        for folder in folders:
            if not isinstance(folder, bytes):
                continue
            try:
                folder_str = folder.decode("utf-8", "ignore")
            except Exception:
                continue

            name = parse_folder_name(folder_str)
            if not name:
                continue

            # Standard special-use flag check (\Archive)
            if r"\Archive" in folder_str:
                return name

            name_lower = name.lower()
            # Prioritize exact matches
            if name_lower == "archive":
                return name
            elif name_lower in [
                "archives",
                "archived",
                "all mail",
                "gmail/all mail",
                "[gmail]/all mail",
            ]:
                archive_candidates.append(name)

        if archive_candidates:
            # Prioritize candidates containing "archive" over "all mail"
            archive_candidates.sort(key=lambda x: 0 if "archive" in x.lower() else 1)
            return archive_candidates[0]

    except Exception as e:
        logger.warning(f"Error auto-detecting Archive folder: {e}", exc_info=True)
    return None


def _split_uid_search_response(messages: Sequence[object] | None) -> list[bytes]:
    """Extract UID tokens from an IMAP UID SEARCH response payload."""
    if not messages or not messages[0]:
        return []
    first = messages[0]
    if isinstance(first, bytes):
        return first.split()
    if isinstance(first, str):
        return first.encode("ascii").split()
    return []


def _fetch_unread_email_ids(mail: imaplib.IMAP4) -> list[bytes]:
    """Fetch UIDs of unread emails, raising on search failure."""
    status, messages = mail.uid("SEARCH", "(UNSEEN)")
    if status != "OK":
        error_msg = f"Failed to search for unseen emails, status: {status}"
        logger.error(error_msg)
        raise RuntimeError(error_msg)
    return _split_uid_search_response(messages)


def _normalize_email_id(num: str | bytes) -> bytes:
    """Normalize an IMAP UID to ASCII bytes."""
    return num if isinstance(num, bytes) else num.encode("ascii")


def _format_email_id(num: str | bytes) -> str:
    """Normalize an IMAP UID to an ASCII string."""
    return num.decode("ascii", "ignore") if isinstance(num, bytes) else num


def _extract_single_fetch_payload(data: Sequence[object] | None) -> bytes | None:
    """Return the first raw byte payload from an IMAP FETCH response."""
    if not data:
        return None
    for item in data:
        if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], bytes):
            return item[1]
    return None


def _fetch_email_headers(
    mail: imaplib.IMAP4,
    num: str | bytes,
    fetch_spec: str = _HEADER_FETCH_SPEC,
) -> Message | None:
    """Fetch and parse identifying headers for a single email by UID."""
    email_uid = _format_email_id(num)
    status, data = mail.uid("FETCH", email_uid, fetch_spec)
    payload = _extract_single_fetch_payload(data)
    if status != "OK" or payload is None:
        logger.warning(
            f"Failed to fetch headers for email with uid={email_uid} or response data is invalid"
        )
        return None
    return BytesHeaderParser().parsebytes(payload)


def _fetch_email_headers_batch(
    mail: imaplib.IMAP4,
    email_uids: list[bytes],
    fetch_spec: str = _HEADER_FETCH_SPEC,
) -> dict[bytes, Message]:
    """Fetch and parse identifying headers for a batch of emails by UID."""
    if not email_uids:
        return {}

    normalized_ids = [_normalize_email_id(num) for num in email_uids]
    normalized_id_set = set(normalized_ids)
    sequence_set = ",".join(_format_email_id(num) for num in normalized_ids)
    try:
        status, data = mail.uid("FETCH", sequence_set, fetch_spec)
    except (imaplib.IMAP4.abort, OSError):
        raise
    except Exception as e:
        logger.warning(
            f"Batch header fetch failed for {len(normalized_ids)} emails, falling back to single fetch: {e}"
        )
        return {}

    if status != "OK" or not data:
        logger.warning(
            f"Batch header fetch returned status={status} for {len(normalized_ids)} emails, falling back to single fetch."
        )
        return {}

    header_parser = BytesHeaderParser()
    headers_by_id: dict[bytes, Message] = {}
    for idx, item in enumerate(data):
        if not (
            isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], bytes)
        ):
            continue
        meta, raw_headers = item[0], item[1]
        matched_uid: bytes | None = None
        if isinstance(meta, bytes):
            uid_match = _UID_RE.search(meta)
            if uid_match:
                matched_uid = uid_match.group(1)

        if matched_uid is None and idx + 1 < len(data):
            trailing = data[idx + 1]
            if isinstance(trailing, bytes):
                uid_match = _UID_RE.search(trailing)
                if uid_match:
                    matched_uid = uid_match.group(1)

        if matched_uid is None:
            if isinstance(meta, bytes):
                seq_match = _SEQ_NUM_RE.match(meta)
                if seq_match and seq_match.group(1) in normalized_id_set:
                    matched_uid = seq_match.group(1)
            elif meta is None and len(normalized_ids) == 1:
                matched_uid = normalized_ids[0]

        if matched_uid is not None:
            headers_by_id[matched_uid] = header_parser.parsebytes(raw_headers)

    return headers_by_id


def _fetch_full_email(mail: imaplib.IMAP4, num: str | bytes) -> Message | None:
    """Fetch and parse the full MIME message for a single email by UID."""
    email_uid = _format_email_id(num)
    status, data = mail.uid("FETCH", email_uid, _FULL_BODY_FETCH_SPEC)
    payload = _extract_single_fetch_payload(data)
    if status != "OK" or payload is None:
        logger.warning(
            f"Failed to fetch email with uid={email_uid} or response data is invalid"
        )
        return None
    return email.message_from_bytes(payload)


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


def _extract_and_clean_html(raw_html_content: str) -> dict[str, str]:
    """Extract and sanitize newsletter HTML (readability)."""
    # Remove NULL bytes and other control characters that can cause lxml to fail.
    clean_html_str = strip_control_chars(raw_html_content)

    doc = Document(clean_html_str)
    extracted_body = doc.summary(html_partial=True)

    cleaned_body = sanitize_html(extracted_body)

    title = doc.title()
    if not title or title == "no-title":
        soup = BeautifulSoup(cleaned_body, "html.parser")
        first_headline = soup.find(["h1", "h2", "h3"])
        title = first_headline.get_text(strip=True) if first_headline else "Newsletter"

    return {"title": title, "body": cleaned_body}


def _send_smtp_email(
    subject: str,
    content: str,
    imap_username: str = "",
) -> bool:
    """Send a plain-text email using the configured SMTP settings."""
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
            env_settings.smtp_server, env_settings.smtp_port, timeout=30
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


def _send_notification_email(
    newsletter_name: str,
    sender_email: str,
    rss_feed_url: str,
    imap_username: str = "",
) -> None:
    """Send an SMTP email notification when a new newsletter is detected."""
    content = f"""New newsletter detected!

Name: {newsletter_name}
Sender: {sender_email}
RSS Feed: {rss_feed_url}"""
    _send_smtp_email(
        subject=f"[LetterFeed] New Newsletter: {newsletter_name}",
        content=content,
        imap_username=imap_username,
    )


class ProcessingInProgressError(Exception):
    """Exception raised when an email processing task is already running."""

    pass


_processing_lock = threading.Lock()
_failure_alert_lock = threading.Lock()
_last_failure_alert_at: datetime | None = None


def reset_failure_alert_state() -> None:
    """Clear the sync failure alert cooldown timestamp."""
    global _last_failure_alert_at
    with _failure_alert_lock:
        _last_failure_alert_at = None


def _maybe_send_sync_failure_alert(
    consecutive_failures: int,
    error_message: str,
    imap_username: str = "",
) -> bool:
    """Send a cooldown-throttled SMTP alert after repeated sync failures."""
    global _last_failure_alert_at
    if consecutive_failures < env_settings.sync_failure_alert_threshold:
        return False

    cooldown = timedelta(minutes=env_settings.sync_failure_alert_cooldown_minutes)
    now = datetime.now(UTC)
    with _failure_alert_lock:
        if (
            _last_failure_alert_at is not None
            and (now - _last_failure_alert_at) < cooldown
        ):
            logger.debug(
                "Suppressing sync failure alert because cooldown period has not elapsed."
            )
            return False

    content = f"""LetterFeed email synchronization has failed {consecutive_failures} consecutive time(s).

Latest error:
{error_message}

Instance: {env_settings.app_base_url}"""
    sent = _send_smtp_email(
        subject=f"[LetterFeed] Sync Failed ({consecutive_failures} consecutive)",
        content=content,
        imap_username=imap_username,
    )
    if sent:
        with _failure_alert_lock:
            _last_failure_alert_at = now
    return sent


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


def _format_imap_since_date(dt: datetime) -> str:
    """Format a datetime as a locale-independent IMAP SINCE date token."""
    return f"{dt.day:02d}-{_IMAP_MONTHS[dt.month - 1]}-{dt.year}"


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


def _prepare_entry_body(
    body: str,
    newsletter: Newsletter,
    subject: str,
    sender: str,
) -> str:
    """Optionally extract main content, sanitize HTML, and apply footer cutoff."""
    if newsletter.extract_content:
        try:
            cleaned_data = _extract_and_clean_html(body)
            cleaned_body = cleaned_data["body"]
        except Exception as e:
            logger.warning(
                f"Failed to extract content from email '{subject}' from {sender} for newsletter {newsletter.name}: {e}. "
                "Falling back to the sanitized raw body."
            )
            cleaned_body = sanitize_html(body)
    else:
        cleaned_body = sanitize_html(body)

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


def _auto_add_newsletter(
    db: Session,
    sender: str,
    msg: Message,
    settings: Settings,
) -> Newsletter | None:
    """Automatically add a new newsletter."""
    from app.models.newsletters import Sender

    # Check if this sender email already exists in the database
    existing_sender = (
        db.query(Sender).filter(func.lower(Sender.email) == sender.lower()).first()
    )
    if existing_sender:
        existing_nl = (
            db.query(Newsletter)
            .filter(Newsletter.id == existing_sender.newsletter_id)
            .first()
        )
        if existing_nl and not existing_nl.is_active:
            logger.info(
                f"Sender {sender} belongs to inactive newsletter {existing_nl.id}, skipping."
            )
            return None
        logger.warning(
            f"Sender {sender} is already registered to newsletter {existing_sender.newsletter_id}. "
            "Reusing existing newsletter to avoid constraint violation."
        )
        return existing_nl

    logger.info(f"Auto-adding new newsletter for sender: {sender}")
    # Decode the 'From' header to handle non-ASCII characters in the sender's name
    from_header = _decode_header_value(msg.get("From", ""))
    newsletter_name = email.utils.parseaddr(from_header)[0] or sender
    new_newsletter_schema = NewsletterCreate(
        name=newsletter_name,
        sender_emails=[sender],
    )
    new_nl = create_newsletter(db, new_newsletter_schema)
    if not new_nl:
        return None

    rss_feed_url = f"{env_settings.app_base_url.rstrip('/')}/api/feeds/{new_nl.id}"
    _send_notification_email(
        new_nl.name,
        sender,
        rss_feed_url,
        imap_username=settings.imap_username,
    )

    return new_nl


def _process_single_email_detailed(
    num: str | bytes,
    mail: imaplib.IMAP4,
    db: Session,
    sender_map: dict[str, list[Newsletter]],
    settings: Settings,
    detected_archive: str | None = None,
    header_msg: Message | None = None,
    supports_move: bool = False,
) -> tuple[bool, int, set[str]]:
    r"""Process a single email, returning (flagged \Deleted, created count, created newsletter IDs)."""
    email_id = _format_email_id(num)
    created_count = 0
    created_newsletter_ids: set[str] = set()
    try:
        if header_msg is None:
            header_msg = _fetch_email_headers(mail, email_id)
        if header_msg is None:
            return False, 0, created_newsletter_ids

        # Email addresses are matched case-insensitively: senders frequently
        # vary the case of the domain (and occasionally the local part).
        sender = email.utils.parseaddr(header_msg.get("From") or "")[1].lower()
        date_hdr = (header_msg.get("Date") or "").strip()
        raw_subject = header_msg.get("Subject") or "(No Subject)"
        raw_message_id = (header_msg.get("Message-ID") or "").strip()
        message_id = raw_message_id or _synthetic_message_id(
            sender, date_hdr, raw_subject
        )

        if not sender:
            logger.warning(
                f"Email uid={email_id} with Message-ID {message_id} has no sender address, skipping."
            )
            return False, 0, created_newsletter_ids

        if not raw_message_id:
            logger.info(
                f"Email from {sender} with subject '{raw_subject}' has no Message-ID; using synthetic ID {message_id}."
            )

        newsletters = _match_newsletters_for_sender(sender, sender_map)

        if not newsletters and settings.auto_add_new_senders:
            new_nl = _auto_add_newsletter(db, sender, header_msg, settings)
            if new_nl:
                newsletters = [new_nl]
                sender_map[sender] = [new_nl]

        if not newsletters:
            return False, 0, created_newsletter_ids

        decoded_subject = _decode_header_value(header_msg.get("Subject"))
        decoded_list_id = _decode_header_value(header_msg.get("List-Id"))
        newsletters = [
            nl
            for nl in newsletters
            if _matches_header_filter(decoded_subject, nl.subject_filter)
            and _matches_header_filter(decoded_list_id, nl.list_id_filter)
        ]
        if not newsletters:
            logger.debug(
                f"Email from {sender} with subject '{raw_subject}' did not match newsletter header filters."
            )
            return False, 0, created_newsletter_ids

        logger.debug(f"Processing email from {sender} with subject '{raw_subject}'")

        # Check which newsletters still need this message before fetching the full body.
        already_processed_count = 0
        failed_newsletters = 0
        move_folder: str | None = None
        pending_newsletters: list[Newsletter] = []

        for newsletter in newsletters:
            already_processed = (
                get_entry_by_message_id(db, message_id, newsletter.id) is not None
            )

            if already_processed:
                logger.info(
                    f"Email with Message-ID {message_id} already processed for newsletter {newsletter.name}, skipping database insertion."
                )
                already_processed_count += 1
            else:
                pending_newsletters.append(newsletter)

            if not move_folder:
                move_folder = newsletter.move_to_folder

        if pending_newsletters:
            msg = _fetch_full_email(mail, email_id)
            if msg is None:
                return False, 0, created_newsletter_ids

            subject = _decode_header_value(msg.get("Subject") or raw_subject)
            body = _get_email_body(msg)
            entry_url = extract_canonical_url(body, msg)
            received_at = _parse_received_at(msg.get("Date"))

            for newsletter in pending_newsletters:
                entry_subject = strip_subject_prefix(
                    subject, newsletter.subject_strip_prefix
                )
                entry_body = _prepare_entry_body(body, newsletter, subject, sender)
                entry_schema = EntryCreate(
                    subject=entry_subject,
                    body=entry_body,
                    message_id=message_id,
                    received_at=received_at,
                    url=entry_url,
                )
                new_entry = create_entry(
                    db, entry_schema, newsletter.id, sanitize=False
                )

                if new_entry:
                    logger.info(
                        f"Created new entry for newsletter '{newsletter.name}' from sender {sender}"
                    )
                    created_count += 1
                    created_newsletter_ids.add(newsletter.id)
                else:
                    logger.error(
                        f"Failed to create entry for newsletter '{newsletter.name}' from sender {sender}."
                    )
                    failed_newsletters += 1

        if failed_newsletters > 0:
            logger.error(
                f"Email uid={email_id} failed to persist for {failed_newsletters} matching newsletter(s). "
                "Leaving it unread and in place for retry."
            )
            return False, created_count, created_newsletter_ids

        if created_count == 0 and already_processed_count == 0:
            logger.error(
                f"Email uid={email_id} could not be successfully processed for any matching newsletters. Leaving it in place."
            )
            return False, created_count, created_newsletter_ids

        should_mark_read = any(
            (nl.mark_as_read if nl.mark_as_read is not None else settings.mark_as_read)
            for nl in newsletters
        )
        if should_mark_read:
            logger.debug(f"Marking email with uid={email_id} as read")
            mail.uid("STORE", email_id, "+FLAGS", "\\Seen")

        should_keep_in_folder = any(bool(nl.keep_in_folder) for nl in newsletters)
        if should_keep_in_folder:
            logger.debug(
                f"Keeping email with uid={email_id} in folder per newsletter setting."
            )
            return False, created_count, created_newsletter_ids

        # Resolve the final archive folder destination
        final_move_folder = move_folder or settings.move_to_folder or detected_archive
        if final_move_folder:
            quoted_dest = quote_mailbox(final_move_folder)
            logger.debug(f"Moving email with uid={email_id} to {final_move_folder}")
            if supports_move:
                imaplib.Commands.setdefault("MOVE", ("SELECTED",))
                move_status, move_response = mail.uid("MOVE", email_id, quoted_dest)
                if move_status == "OK":
                    return False, created_count, created_newsletter_ids
                logger.error(
                    f"Failed to move email uid={email_id} to folder '{final_move_folder}' "
                    f"(status={move_status}, response={move_response}). "
                    "Leaving it in place to avoid data loss."
                )
            else:
                copy_status, copy_response = mail.uid("COPY", email_id, quoted_dest)
                if copy_status == "OK":
                    mail.uid("STORE", email_id, "+FLAGS", "\\Deleted")
                    return True, created_count, created_newsletter_ids
                logger.error(
                    f"Failed to copy email uid={email_id} to folder '{final_move_folder}' "
                    f"(status={copy_status}, response={copy_response}). "
                    "Leaving it in place to avoid data loss."
                )
        else:
            logger.warning(
                f"Could not archive email with uid={email_id} because no move folder is configured and no Archive folder was auto-detected."
            )
    except (imaplib.IMAP4.abort, OSError):
        raise
    except Exception as e:
        logger.error(
            f"Failed to process single email uid={email_id}: {e}", exc_info=True
        )
    return False, created_count, created_newsletter_ids


def _process_single_email_with_count(
    num: str | bytes,
    mail: imaplib.IMAP4,
    db: Session,
    sender_map: dict[str, list[Newsletter]],
    settings: Settings,
    detected_archive: str | None = None,
    header_msg: Message | None = None,
    supports_move: bool = False,
) -> tuple[bool, int]:
    r"""Process a single email, returning (flagged \Deleted, created entry count)."""
    deleted, created_count, _ = _process_single_email_detailed(
        num,
        mail,
        db,
        sender_map,
        settings,
        detected_archive=detected_archive,
        header_msg=header_msg,
        supports_move=supports_move,
    )
    return deleted, created_count


def _process_single_email(
    num: str | bytes,
    mail: imaplib.IMAP4,
    db: Session,
    sender_map: dict[str, list[Newsletter]],
    settings: Settings,
    detected_archive: str | None = None,
    header_msg: Message | None = None,
    supports_move: bool = False,
) -> bool:
    r"""Process a single email message, returning True if flagged \Deleted."""
    deleted, _ = _process_single_email_with_count(
        num,
        mail,
        db,
        sender_map,
        settings,
        detected_archive=detected_archive,
        header_msg=header_msg,
        supports_move=supports_move,
    )
    return deleted


def _prewarm_feed_caches(
    db: Session,
    *,
    changed_newsletter_ids: set[str] | None = None,
    purged_any: bool = False,
) -> None:
    """Regenerate and cache affected feeds so the next reader poll is a cache hit.

    Without a request there is no trusted Host header, so feed links fall back
    to APP_BASE_URL. If that is still the internal docker default the links
    would be unreachable for subscribers, so skip rather than poison the cache.
    """
    if "backend:8000" in env_settings.app_base_url:
        logger.debug("APP_BASE_URL not configured; skipping feed cache pre-warm")
        return

    if (
        changed_newsletter_ids is not None
        and not changed_newsletter_ids
        and not purged_any
    ):
        logger.debug("No feed changes detected; skipping feed cache pre-warm")
        return

    try:
        master_ts = get_latest_entry_timestamp_cached(db)
        master_etag = compute_feed_etag("master", master_ts)
        if get_cached_feed(db, "master", master_etag) is None:
            master_content = generate_master_feed(db)
            if master_content:
                set_cached_feed(db, "master", master_etag, master_content)

        if purged_any or changed_newsletter_ids is None:
            target_ids = [nl.id for nl in get_all_newsletters_for_processing(db)]
        else:
            target_ids = list(changed_newsletter_ids)

        for nl_id in target_ids:
            nl_ts = get_latest_entry_timestamp_cached(db, newsletter_id=nl_id)
            nl_etag = compute_feed_etag(nl_id, nl_ts)
            if get_cached_feed(db, nl_id, nl_etag) is None:
                nl_content = generate_feed(
                    db, nl_id, limit=env_settings.newsletter_feed_limit
                )
                if nl_content:
                    set_cached_feed(db, nl_id, nl_etag, nl_content)
    except Exception as e:
        logger.warning(f"Failed to pre-warm feed cache after email processing: {e}")


def _process_emails_locked(db: Session) -> None:
    """Run email processing assuming the caller already holds _processing_lock."""
    record_sync_start()
    ingested_count = 0
    imap_username = ""
    try:
        logger.info("Starting email processing...")
        settings = get_settings(db, with_password=True)
        if settings and settings.imap_username:
            imap_username = settings.imap_username
        if not _is_configured(settings):
            record_sync_success(0, db=db)
            reset_failure_alert_state()
            return

        all_newsletters = get_all_newsletters_for_processing(db)
        active_newsletters = [nl for nl in all_newsletters if nl.is_active]
        logger.info(
            f"Processing emails for {len(active_newsletters)} active newsletters "
            f"({len(all_newsletters)} total)."
        )

        # Group active newsletters by search folder
        folder_groups: dict[str, list[Newsletter]] = {}
        for nl in active_newsletters:
            folder = nl.search_folder or settings.search_folder
            if folder not in folder_groups:
                folder_groups[folder] = []
            folder_groups[folder].append(nl)

        # If auto-adding is enabled, ensure the default search folder is always checked.
        if (
            settings.auto_add_new_senders
            and settings.search_folder not in folder_groups
        ):
            folder_groups[settings.search_folder] = []

        folder_errors: list[str] = []
        changed_newsletter_ids: set[str] = set()
        mail: imaplib.IMAP4 | None = None
        supports_move = False
        archive_detected = False
        detected_archive: str | None = None

        try:
            for search_folder, newsletters_in_folder in folder_groups.items():
                logger.info(
                    f"Processing folder '{search_folder}' for {len(newsletters_in_folder)} newsletters."
                )
                # Map sender email to list of newsletters (one-to-many)
                sender_map: dict[str, list[Newsletter]] = {}
                for nl in newsletters_in_folder:
                    for sender in nl.senders:
                        sender_map.setdefault(sender.email.lower(), []).append(nl)

                if mail is None:
                    mail, conn_err = _connect_to_imap_detailed(settings, search_folder)
                    if not mail:
                        error_detail = conn_err or "Unknown connection error."
                        logger.warning(
                            f"Skipping folder '{search_folder}' due to connection issue: {error_detail}"
                        )
                        folder_errors.append(
                            f"Folder '{search_folder}': {error_detail}"
                        )
                        continue
                    supports_move = advertises_move(mail)
                else:
                    try:
                        select_status, select_messages = mail.select(
                            quote_mailbox(search_folder), readonly=False
                        )
                    except (imaplib.IMAP4.abort, OSError) as exc:
                        logger.warning(
                            f"IMAP connection dropped while selecting '{search_folder}': {exc}. Reconnecting."
                        )
                        _close_imap_connection(mail)
                        mail = None
                        mail, conn_err = _connect_to_imap_detailed(
                            settings, search_folder
                        )
                        if not mail:
                            error_detail = conn_err or "Unknown connection error."
                            logger.warning(
                                f"Skipping folder '{search_folder}' due to connection issue: {error_detail}"
                            )
                            folder_errors.append(
                                f"Folder '{search_folder}': {error_detail}"
                            )
                            continue
                        supports_move = advertises_move(mail)
                    except Exception as exc:
                        logger.error(
                            f"Error selecting folder '{search_folder}': {exc}",
                            exc_info=True,
                        )
                        folder_errors.append(f"Folder '{search_folder}': {exc}")
                        continue
                    else:
                        if select_status != "OK":
                            error_msg = (
                                f"Failed to select mailbox '{search_folder}' "
                                f"(status={select_status}, messages={select_messages})"
                            )
                            logger.error(error_msg)
                            folder_errors.append(
                                f"Folder '{search_folder}': {error_msg}"
                            )
                            continue
                        logger.info(
                            f"Selected mailbox: {search_folder} (readonly=False)"
                        )

                try:
                    # Check if any newsletter, global setting, or auto-added sender path lacks a move folder.
                    # If so, auto-detect a server Archive folder once per sync.
                    has_missing_move_folder = any(
                        not nl.keep_in_folder
                        and not (nl.move_to_folder or settings.move_to_folder)
                        for nl in newsletters_in_folder
                    ) or (
                        not settings.move_to_folder
                        and settings.auto_add_new_senders
                        and (
                            not newsletters_in_folder
                            or search_folder == settings.search_folder
                        )
                    )
                    if has_missing_move_folder and not archive_detected:
                        detected_archive = _find_archive_folder(mail)
                        archive_detected = True
                        if detected_archive:
                            logger.info(
                                f"Auto-detected Archive folder for fallback: {detected_archive}"
                            )
                    folder_archive = (
                        detected_archive if has_missing_move_folder else None
                    )

                    email_ids = _fetch_unread_email_ids(mail)
                    logger.info(
                        f"Found {len(email_ids)} unseen emails in folder '{search_folder}'."
                    )
                    any_deleted = False
                    for batch_start in range(
                        0, len(email_ids), _HEADER_FETCH_BATCH_SIZE
                    ):
                        batch_ids = email_ids[
                            batch_start : batch_start + _HEADER_FETCH_BATCH_SIZE
                        ]
                        headers_by_id = (
                            _fetch_email_headers_batch(mail, batch_ids)
                            if len(batch_ids) > 1
                            else {}
                        )
                        for num in batch_ids:
                            header_msg = headers_by_id.get(_normalize_email_id(num))
                            deleted, created, created_ids = (
                                _process_single_email_detailed(
                                    num,
                                    mail,
                                    db,
                                    sender_map,
                                    settings,
                                    folder_archive,
                                    header_msg=header_msg,
                                    supports_move=supports_move,
                                )
                            )
                            ingested_count += created
                            changed_newsletter_ids.update(created_ids)
                            if deleted:
                                any_deleted = True

                    if any_deleted:
                        logger.info(f"Expunging deleted emails from '{search_folder}'")
                        mail.expunge()

                except (imaplib.IMAP4.abort, OSError) as e:
                    logger.error(
                        f"Error processing emails in folder '{search_folder}': {e}",
                        exc_info=True,
                    )
                    folder_errors.append(f"Folder '{search_folder}': {e}")
                    _close_imap_connection(mail)
                    mail = None
                except Exception as e:
                    logger.error(
                        f"Error processing emails in folder '{search_folder}': {e}",
                        exc_info=True,
                    )
                    folder_errors.append(f"Folder '{search_folder}': {e}")
        finally:
            _close_imap_connection(mail)

        # Clean up old entries based on retention settings (storage purge)
        purged_any = False
        if env_settings.feed_retention_days is not None:
            from app.crud.entries import purge_old_entries

            purged_any = purge_old_entries(db) > 0

        _prewarm_feed_caches(
            db,
            changed_newsletter_ids=changed_newsletter_ids,
            purged_any=purged_any,
        )

        if folder_errors:
            error_msg = "; ".join(folder_errors)
            failures = record_sync_error(
                error_msg, db=db, emails_processed=ingested_count
            )
            _maybe_send_sync_failure_alert(
                failures, error_msg, imap_username=imap_username
            )
            logger.warning(f"Email processing completed with errors: {error_msg}")
        else:
            record_sync_success(ingested_count, db=db)
            reset_failure_alert_state()
            logger.info("Email processing finished successfully.")
    except Exception as exc:
        failures = record_sync_error(str(exc), db=db, emails_processed=ingested_count)
        _maybe_send_sync_failure_alert(failures, str(exc), imap_username=imap_username)
        raise


_IMAP_GLOB_CHARS = frozenset("*?[]")


def _imap_from_search_token(pattern: str) -> str | None:
    """Derive a safe ASCII IMAP FROM substring token from a sender pattern, or None."""
    cleaned = pattern.strip().lower()
    if not cleaned:
        return None
    if any(ord(ch) < 32 or ord(ch) > 126 or ch in {'"', "\\"} for ch in cleaned):
        return None
    if not any(ch in _IMAP_GLOB_CHARS for ch in cleaned):
        return cleaned
    if cleaned.startswith("*@") and len(cleaned) > 2:
        domain = cleaned[1:]  # "@example.com"
        if not any(ch in _IMAP_GLOB_CHARS for ch in domain):
            return domain
    return None


def _sort_uids_newest_first(uids: Iterable[bytes]) -> list[bytes]:
    """Deduplicate IMAP UIDs and return them sorted numerically descending."""
    unique = set(uids)
    return sorted(
        unique,
        key=lambda uid: (int(uid) if uid.isdigit() else -1, uid),
        reverse=True,
    )


def _search_newsletter_uids_since(
    mail: imaplib.IMAP4,
    folder: str,
    since_str: str,
    sender_patterns: Sequence[str],
) -> list[bytes]:
    """Search a selected mailbox for recent UIDs matching newsletter senders (newest first).

    Uses RFC 3501 ``SINCE <date> FROM "<token>"`` server-side filtering whenever
    every sender pattern can be safely represented as an ASCII IMAP substring so
    large folders (such as Archive or All Mail) do not require fetching headers
    for thousands of unrelated messages. Falls back seamlessly to ``SINCE``-only
    search for complex glob patterns or if the IMAP server rejects a ``FROM`` query.
    """
    tokens: list[str] = []
    seen_tokens: set[str] = set()
    can_filter_server_side = bool(sender_patterns)
    for pattern in sender_patterns:
        token = _imap_from_search_token(pattern)
        if token is None:
            can_filter_server_side = False
            break
        if token not in seen_tokens:
            seen_tokens.add(token)
            tokens.append(token)

    if can_filter_server_side and tokens:
        matched_uids: list[bytes] = []
        fallback_needed = False
        for token in tokens:
            status, messages = mail.uid("SEARCH", f'(SINCE {since_str} FROM "{token}")')
            if status != "OK":
                logger.warning(
                    f"IMAP FROM search failed on folder '{folder}' for token='{token}' "
                    f"(status={status}); falling back to SINCE-only search."
                )
                fallback_needed = True
                break
            matched_uids.extend(_split_uid_search_response(messages))
        if not fallback_needed:
            return _sort_uids_newest_first(matched_uids)

    status, messages = mail.uid("SEARCH", f"(SINCE {since_str})")
    if status != "OK":
        raise RuntimeError(
            f"Failed to search mailbox '{folder}' since {since_str} (status={status})"
        )
    return list(reversed(_split_uid_search_response(messages)))


def backfill_newsletter_emails(
    db: Session,
    newsletter_id: str,
    days: int = 7,
    limit: int = 10,
) -> BackfillResponse:
    """Fetch and ingest recent emails matching a newsletter in read-only mode."""
    if not _processing_lock.acquire(blocking=False):
        logger.warning("Email processing is already in progress. Skipping backfill.")
        raise ProcessingInProgressError("Email processing is already in progress.")

    try:
        return _backfill_newsletter_emails_locked(
            db, newsletter_id, days=days, limit=limit
        )
    finally:
        _processing_lock.release()


def _backfill_newsletter_emails_locked(
    db: Session,
    newsletter_id: str,
    days: int = 7,
    limit: int = 10,
) -> BackfillResponse:
    """Run newsletter backfill assuming the caller already holds _processing_lock."""
    newsletter = get_newsletter_by_identifier(db, identifier=newsletter_id)
    if newsletter is None:
        raise LookupError("Newsletter not found")

    settings = get_settings(db, with_password=True)
    if not _is_configured(settings):
        raise ValueError("IMAP settings are not configured.")

    if not newsletter.senders:
        return BackfillResponse(checked=0, ingested=0, skipped_existing=0)

    sender_patterns = [sender.email.lower() for sender in newsletter.senders]
    sender_map: dict[str, list[Newsletter]] = {
        pattern: [newsletter] for pattern in sender_patterns
    }
    search_folder = newsletter.search_folder or settings.search_folder
    since_dt = datetime.now(UTC) - timedelta(days=days)
    since_str = _format_imap_since_date(since_dt)

    mail, conn_err = _connect_to_imap_detailed(settings, search_folder, readonly=True)
    if mail is None:
        raise RuntimeError(conn_err or f"Failed to connect to folder '{search_folder}'")

    checked = 0
    ingested = 0
    skipped_existing = 0
    try:
        ordered_uids = _search_newsletter_uids_since(
            mail, search_folder, since_str, sender_patterns
        )
        for batch_start in range(0, len(ordered_uids), _HEADER_FETCH_BATCH_SIZE):
            if ingested >= limit:
                break
            batch_uids = ordered_uids[
                batch_start : batch_start + _HEADER_FETCH_BATCH_SIZE
            ]
            headers_by_uid = (
                _fetch_email_headers_batch(mail, batch_uids)
                if len(batch_uids) > 1
                else {}
            )
            for uid in batch_uids:
                if ingested >= limit:
                    break
                checked += 1
                header_msg = headers_by_uid.get(_normalize_email_id(uid))
                if header_msg is None:
                    header_msg = _fetch_email_headers(mail, uid)
                if header_msg is None:
                    continue

                sender = email.utils.parseaddr(header_msg.get("From") or "")[1].lower()
                if not sender:
                    continue

                if not _match_newsletters_for_sender(sender, sender_map):
                    continue

                decoded_subject = _decode_header_value(header_msg.get("Subject"))
                decoded_list_id = _decode_header_value(header_msg.get("List-Id"))
                if not (
                    _matches_header_filter(decoded_subject, newsletter.subject_filter)
                    and _matches_header_filter(
                        decoded_list_id, newsletter.list_id_filter
                    )
                ):
                    continue

                date_hdr = (header_msg.get("Date") or "").strip()
                raw_subject = header_msg.get("Subject") or "(No Subject)"
                raw_message_id = (header_msg.get("Message-ID") or "").strip()
                message_id = raw_message_id or _synthetic_message_id(
                    sender, date_hdr, raw_subject
                )

                if get_entry_by_message_id(db, message_id, newsletter.id) is not None:
                    skipped_existing += 1
                    continue

                msg = _fetch_full_email(mail, uid)
                if msg is None:
                    continue

                subject = _decode_header_value(msg.get("Subject") or raw_subject)
                entry_subject = strip_subject_prefix(
                    subject, newsletter.subject_strip_prefix
                )
                body = _get_email_body(msg)
                entry_url = extract_canonical_url(body, msg)
                received_at = _parse_received_at(msg.get("Date"))
                entry_body = _prepare_entry_body(body, newsletter, subject, sender)
                entry_schema = EntryCreate(
                    subject=entry_subject,
                    body=entry_body,
                    message_id=message_id,
                    received_at=received_at,
                    url=entry_url,
                )
                new_entry = create_entry(
                    db, entry_schema, newsletter.id, sanitize=False
                )
                if new_entry is not None:
                    ingested += 1
    except (imaplib.IMAP4.abort, imaplib.IMAP4.error, OSError) as exc:
        logger.error(
            f"IMAP error during backfill for newsletter_id={newsletter.id}: {exc}",
            exc_info=True,
        )
        raise RuntimeError(f"IMAP backfill failed: {exc}") from exc
    finally:
        _close_imap_connection(mail)

    return BackfillResponse(
        checked=checked,
        ingested=ingested,
        skipped_existing=skipped_existing,
    )


@dataclass
class _SenderCandidateState:
    """Accumulated discovery metadata for an unregistered sender."""

    email: str
    name: str = ""
    count: int = 0
    latest_subject: str = ""
    latest_date: datetime | None = None
    list_id: str | None = None
    has_unsubscribe: bool = False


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


def discover_inbox_senders(
    db: Session,
    days: int = 30,
    folder: str | None = None,
    limit: int = 50,
) -> DiscoverSendersResponse:
    """Scan an IMAP folder read-only and return unregistered candidate senders."""
    settings = get_settings(db, with_password=True)
    if not _is_configured(settings):
        raise ValueError("IMAP settings are not configured.")

    all_newsletters = get_all_newsletters_for_processing(db)
    sender_map: dict[str, list[Newsletter]] = {}
    for nl in all_newsletters:
        for nl_sender in nl.senders:
            sender_map.setdefault(nl_sender.email.lower(), []).append(nl)

    search_folder = (
        folder.strip() if folder and folder.strip() else settings.search_folder
    )
    since_dt = datetime.now(UTC) - timedelta(days=days)
    since_str = _format_imap_since_date(since_dt)

    mail, conn_err = _connect_to_imap_detailed(settings, search_folder, readonly=True)
    if mail is None:
        raise RuntimeError(conn_err or f"Failed to connect to folder '{search_folder}'")

    scanned_count = 0
    aggregated: dict[str, _SenderCandidateState] = {}
    try:
        status, messages = mail.uid("SEARCH", f"(SINCE {since_str})")
        if status != "OK":
            raise RuntimeError(
                f"Failed to search mailbox '{search_folder}' since {since_str} "
                f"(status={status})"
            )

        ordered_uids = list(reversed(_split_uid_search_response(messages)))[
            :_DISCOVER_MAX_SCAN
        ]
        for batch_start in range(0, len(ordered_uids), _HEADER_FETCH_BATCH_SIZE):
            batch_uids = ordered_uids[
                batch_start : batch_start + _HEADER_FETCH_BATCH_SIZE
            ]
            headers_by_uid = (
                _fetch_email_headers_batch(
                    mail, batch_uids, fetch_spec=_DISCOVER_HEADER_FETCH_SPEC
                )
                if len(batch_uids) > 1
                else {}
            )
            for uid in batch_uids:
                header_msg = headers_by_uid.get(_normalize_email_id(uid))
                if header_msg is None:
                    header_msg = _fetch_email_headers(
                        mail, uid, fetch_spec=_DISCOVER_HEADER_FETCH_SPEC
                    )
                if header_msg is None:
                    continue

                scanned_count += 1
                display_name, sender_email = _parse_sender_from_header(
                    header_msg.get("From") or ""
                )
                if not sender_email:
                    continue
                if _match_newsletters_for_sender(sender_email, sender_map):
                    continue

                subject = _decode_header_value(header_msg.get("Subject")).strip()
                list_id = _extract_list_id(
                    _decode_header_value(header_msg.get("List-Id"))
                )
                has_unsubscribe = bool(
                    (header_msg.get("List-Unsubscribe") or "").strip()
                )
                msg_date = _parse_optional_date(header_msg.get("Date"))

                candidate = aggregated.setdefault(
                    sender_email, _SenderCandidateState(email=sender_email)
                )
                candidate.count += 1

                is_newer = False
                if msg_date is not None and (
                    candidate.latest_date is None or msg_date > candidate.latest_date
                ):
                    is_newer = True
                elif candidate.latest_date is None and candidate.count == 1:
                    is_newer = True

                if is_newer:
                    if msg_date is not None:
                        candidate.latest_date = msg_date
                    if subject:
                        candidate.latest_subject = subject
                elif not candidate.latest_subject and subject:
                    candidate.latest_subject = subject

                if display_name and (not candidate.name or is_newer):
                    candidate.name = display_name
                if list_id and not candidate.list_id:
                    candidate.list_id = list_id
                if has_unsubscribe:
                    candidate.has_unsubscribe = True
    except (imaplib.IMAP4.abort, imaplib.IMAP4.error, OSError) as exc:
        logger.error(
            f"IMAP error during sender discovery in '{search_folder}': {exc}",
            exc_info=True,
        )
        raise RuntimeError(f"IMAP sender discovery failed: {exc}") from exc
    finally:
        _close_imap_connection(mail)

    ranked = sorted(
        aggregated.values(),
        key=lambda item: (
            item.has_unsubscribe or bool(item.list_id),
            item.count,
            item.latest_date.replace(tzinfo=UTC).timestamp()
            if item.latest_date is not None
            else float("-inf"),
        ),
        reverse=True,
    )[:limit]

    candidates = [
        DiscoveredSender(
            email=item.email,
            name=item.name,
            count=item.count,
            latest_subject=item.latest_subject,
            latest_date=item.latest_date,
            list_id=item.list_id,
            has_unsubscribe=item.has_unsubscribe,
        )
        for item in ranked
    ]
    return DiscoverSendersResponse(
        folder=search_folder,
        scanned_messages=scanned_count,
        candidates=candidates,
    )


def _invalidate_newsletter_feed_caches(db: Session, newsletter: Newsletter) -> None:
    """Clear cached feeds and bump metadata version for a newsletter and related feeds."""
    clear_latest_timestamp_cache()
    delete_cached_feed(db, newsletter.id)
    delete_cached_feed(db, "master")
    if newsletter.tags:
        for raw_tag in newsletter.tags.split(","):
            tag = raw_tag.strip().lower()
            if tag:
                delete_cached_feed(db, f"tag:{tag}")
    bump_metadata_version(db)


@dataclass(frozen=True)
class _ReprocessCandidate:
    """Matched IMAP email header candidate queued for reprocessing."""

    folder: str
    uid: bytes
    message_id: str
    raw_subject: str
    sender: str
    received_at: datetime | None


def reprocess_newsletter_emails(
    db: Session,
    newsletter_id: str,
    days: int = 30,
    limit: int = 25,
) -> ReprocessResponse:
    """Re-fetch recent emails from search and archive folders to update or ingest entries."""
    if not _processing_lock.acquire(blocking=False):
        logger.warning("Email processing is already in progress. Skipping reprocess.")
        raise ProcessingInProgressError("Email processing is already in progress.")

    try:
        return _reprocess_newsletter_emails_locked(
            db, newsletter_id, days=days, limit=limit
        )
    finally:
        _processing_lock.release()


def _reprocess_newsletter_emails_locked(
    db: Session,
    newsletter_id: str,
    days: int = 30,
    limit: int = 25,
) -> ReprocessResponse:
    """Run newsletter reprocess assuming the caller already holds _processing_lock."""
    newsletter = get_newsletter_by_identifier(db, identifier=newsletter_id)
    if newsletter is None:
        raise LookupError("Newsletter not found")

    settings = get_settings(db, with_password=True)
    if not _is_configured(settings):
        raise ValueError("IMAP settings are not configured.")

    if not newsletter.senders:
        return ReprocessResponse(checked=0, updated=0, ingested=0, folders_scanned=[])

    sender_patterns = [sender.email.lower() for sender in newsletter.senders]
    sender_map: dict[str, list[Newsletter]] = {
        pattern: [newsletter] for pattern in sender_patterns
    }
    search_folder = newsletter.search_folder or settings.search_folder
    explicit_move_folder = newsletter.move_to_folder or settings.move_to_folder
    since_dt = datetime.now(UTC) - timedelta(days=days)
    since_str = _format_imap_since_date(since_dt)

    mail: imaplib.IMAP4 | None = None
    try:
        mail = open_imap_connection(
            settings.imap_server,
            port=settings.imap_port,
            use_starttls=settings.imap_use_starttls,
            timeout=30,
        )
        mail.login(settings.imap_username, settings.imap_password or "")
        send_client_id(mail)
    except Exception as exc:
        logger.error(
            f"Failed to connect to IMAP server during reprocess for newsletter_id={newsletter.id}: {exc}",
            exc_info=True,
        )
        _close_imap_connection(mail)
        raise RuntimeError(f"Failed to connect to IMAP server: {exc}") from exc

    checked = 0
    updated = 0
    ingested = 0
    folders_scanned: list[str] = []
    select_errors: list[str] = []
    seen_message_ids: set[str] = set()
    candidates: list[_ReprocessCandidate] = []
    current_selected_folder: str | None = None

    try:
        candidate_folders: list[str] = [search_folder]
        if not newsletter.keep_in_folder:
            if explicit_move_folder and explicit_move_folder not in candidate_folders:
                candidate_folders.append(explicit_move_folder)
            elif not explicit_move_folder:
                detected_archive = _find_archive_folder(mail)
                if detected_archive and detected_archive not in candidate_folders:
                    candidate_folders.append(detected_archive)

        # Pass 1: scan headers across ALL candidate folders so newer archived
        # emails are never starved when older messages remain in search_folder.
        for folder in candidate_folders:
            select_status, select_messages = mail.select(
                quote_mailbox(folder), readonly=True
            )
            if select_status != "OK":
                logger.warning(
                    f"Skipping folder '{folder}' during reprocess for newsletter_id={newsletter.id}: "
                    f"status={select_status}, messages={select_messages}"
                )
                select_errors.append(f"Folder '{folder}': status={select_status}")
                continue

            current_selected_folder = folder
            folders_scanned.append(folder)

            ordered_uids = _search_newsletter_uids_since(
                mail, folder, since_str, sender_patterns
            )
            folder_matches = 0
            for batch_start in range(0, len(ordered_uids), _HEADER_FETCH_BATCH_SIZE):
                if folder_matches >= limit:
                    break
                batch_uids = ordered_uids[
                    batch_start : batch_start + _HEADER_FETCH_BATCH_SIZE
                ]
                headers_by_uid = (
                    _fetch_email_headers_batch(mail, batch_uids)
                    if len(batch_uids) > 1
                    else {}
                )
                for uid in batch_uids:
                    if folder_matches >= limit:
                        break
                    checked += 1
                    header_msg = headers_by_uid.get(_normalize_email_id(uid))
                    if header_msg is None:
                        header_msg = _fetch_email_headers(mail, uid)
                    if header_msg is None:
                        continue

                    sender = email.utils.parseaddr(header_msg.get("From") or "")[
                        1
                    ].lower()
                    if not sender:
                        continue

                    if not _match_newsletters_for_sender(sender, sender_map):
                        continue

                    decoded_subject = _decode_header_value(header_msg.get("Subject"))
                    decoded_list_id = _decode_header_value(header_msg.get("List-Id"))
                    if not (
                        _matches_header_filter(
                            decoded_subject, newsletter.subject_filter
                        )
                        and _matches_header_filter(
                            decoded_list_id, newsletter.list_id_filter
                        )
                    ):
                        continue

                    date_hdr = (header_msg.get("Date") or "").strip()
                    raw_subject = header_msg.get("Subject") or "(No Subject)"
                    raw_message_id = (header_msg.get("Message-ID") or "").strip()
                    message_id = raw_message_id or _synthetic_message_id(
                        sender, date_hdr, raw_subject
                    )
                    if message_id in seen_message_ids:
                        continue
                    seen_message_ids.add(message_id)
                    candidates.append(
                        _ReprocessCandidate(
                            folder=folder,
                            uid=uid,
                            message_id=message_id,
                            raw_subject=raw_subject,
                            sender=sender,
                            received_at=_parse_optional_date(date_hdr),
                        )
                    )
                    folder_matches += 1

        # Sort matched candidates globally newest-first across all folders.
        candidates.sort(
            key=lambda item: (
                item.received_at is not None,
                item.received_at or datetime.min,
            ),
            reverse=True,
        )
        selected_candidates = candidates[:limit]

        # Group by folder, processing the currently selected folder first to
        # avoid an unnecessary extra SELECT round-trip.
        candidates_by_folder: dict[str, list[_ReprocessCandidate]] = {}
        for candidate in selected_candidates:
            candidates_by_folder.setdefault(candidate.folder, []).append(candidate)

        fetch_folder_order = list(candidates_by_folder.keys())
        if (
            current_selected_folder in candidates_by_folder
            and fetch_folder_order[0] != current_selected_folder
        ):
            fetch_folder_order.remove(current_selected_folder)
            fetch_folder_order.insert(0, current_selected_folder)

        # Pass 2: fetch full bodies for the top `limit` newest candidates and
        # update existing entries or ingest missing ones.
        for folder in fetch_folder_order:
            if folder != current_selected_folder:
                select_status, select_messages = mail.select(
                    quote_mailbox(folder), readonly=True
                )
                if select_status != "OK":
                    logger.warning(
                        f"Failed to re-select folder '{folder}' during reprocess fetch "
                        f"for newsletter_id={newsletter.id}: status={select_status}, "
                        f"messages={select_messages}"
                    )
                    continue
                current_selected_folder = folder

            for candidate in candidates_by_folder[folder]:
                msg = _fetch_full_email(mail, candidate.uid)
                if msg is None:
                    continue

                subject = _decode_header_value(
                    msg.get("Subject") or candidate.raw_subject
                )
                entry_subject = strip_subject_prefix(
                    subject, newsletter.subject_strip_prefix
                )
                body = _get_email_body(msg)
                entry_url = extract_canonical_url(body, msg)
                received_at = _parse_received_at(msg.get("Date"))
                entry_body = _prepare_entry_body(
                    body, newsletter, subject, candidate.sender
                )

                existing = get_entry_by_message_id(
                    db, candidate.message_id, newsletter.id
                )
                if existing is not None:
                    try:
                        existing.subject = entry_subject
                        existing.body = entry_body
                        existing.url = entry_url
                        if received_at is not None:
                            existing.received_at = received_at
                        db.commit()
                        updated += 1
                    except Exception as exc:
                        db.rollback()
                        logger.error(
                            f"Failed to update entry id={existing.id} during reprocess "
                            f"for newsletter_id={newsletter.id}: {exc}",
                            exc_info=True,
                        )
                else:
                    entry_schema = EntryCreate(
                        subject=entry_subject,
                        body=entry_body,
                        message_id=candidate.message_id,
                        received_at=received_at,
                        url=entry_url,
                    )
                    new_entry = create_entry(
                        db, entry_schema, newsletter.id, sanitize=False
                    )
                    if new_entry is not None:
                        ingested += 1
    except (imaplib.IMAP4.abort, imaplib.IMAP4.error, OSError) as exc:
        logger.error(
            f"IMAP error during reprocess for newsletter_id={newsletter.id}: {exc}",
            exc_info=True,
        )
        raise RuntimeError(f"IMAP reprocess failed: {exc}") from exc
    finally:
        _close_imap_connection(mail)
        if updated > 0 or ingested > 0:
            _invalidate_newsletter_feed_caches(db, newsletter)

    if not folders_scanned:
        detail = (
            "; ".join(select_errors)
            if select_errors
            else f"Failed to select folder '{search_folder}'"
        )
        raise RuntimeError(f"IMAP reprocess failed: {detail}")

    return ReprocessResponse(
        checked=checked,
        updated=updated,
        ingested=ingested,
        folders_scanned=folders_scanned,
    )


def reextract_newsletter_entries(db: Session, newsletter_id: str) -> ReextractResponse:
    """Re-run readability extraction and sanitization on all stored entries."""
    newsletter = get_newsletter_by_identifier(db, identifier=newsletter_id)
    if newsletter is None:
        raise LookupError("Newsletter not found")

    entries = get_all_entries_for_newsletter(db, newsletter.id)
    processed = 0
    updated = 0
    failed = 0

    for entry in entries:
        processed += 1
        if not entry.body or not entry.body.strip():
            continue
        try:
            extracted = _extract_and_clean_html(entry.body)
            new_body = extracted["body"]
            if newsletter.strip_after_text:
                new_body = strip_after_marker(new_body, newsletter.strip_after_text)
            if new_body and new_body.strip() and new_body != entry.body:
                entry.body = new_body
                updated += 1
        except Exception as exc:
            failed += 1
            logger.warning(
                f"Failed to re-extract entry id={entry.id} "
                f"for newsletter_id={newsletter.id}: {exc}"
            )

    if updated > 0:
        try:
            db.commit()
        except Exception:
            db.rollback()
            raise
        _invalidate_newsletter_feed_caches(db, newsletter)

    return ReextractResponse(
        processed=processed,
        updated=updated,
        failed=failed,
    )


def process_emails(db: Session) -> None:
    """Process unread emails, add them as entries, and manage newsletters."""
    if not _processing_lock.acquire(blocking=False):
        logger.warning("Email processing is already in progress. Skipping.")
        raise ProcessingInProgressError("Email processing is already in progress.")

    try:
        _process_emails_locked(db)
    finally:
        _processing_lock.release()


def _run_background_email_processing() -> None:
    """Execute email processing in a dedicated DB session and release the lock."""
    db = SessionLocal()
    try:
        _process_emails_locked(db)
    except Exception as exc:
        logger.error(f"Error in background email processing: {exc}", exc_info=True)
    finally:
        db.close()
        _processing_lock.release()


def start_background_email_processing() -> None:
    """Start email processing in a daemon thread or raise ProcessingInProgressError."""
    if not _processing_lock.acquire(blocking=False):
        logger.warning("Email processing is already in progress. Skipping.")
        raise ProcessingInProgressError("Email processing is already in progress.")

    record_sync_start()
    try:
        thread = threading.Thread(
            target=_run_background_email_processing,
            name="letterfeed-email-processor",
            daemon=True,
        )
        thread.start()
    except Exception as exc:
        record_sync_error(str(exc))
        _processing_lock.release()
        raise
