import email
import fnmatch
import hashlib
import imaplib
import re
import smtplib
import threading
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from email.header import decode_header, make_header
from email.message import EmailMessage, Message
from email.parser import BytesHeaderParser

from bs4 import BeautifulSoup
from readability import Document
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.config import settings as env_settings
from app.core.database import SessionLocal
from app.core.imap import parse_folder_name, quote_mailbox, send_client_id
from app.core.logging import get_logger
from app.core.sanitization import (
    format_plain_text_as_html,
    sanitize_html,
    strip_control_chars,
)
from app.core.sync_status import (
    record_sync_error,
    record_sync_start,
    record_sync_success,
)
from app.crud.entries import (
    create_entry,
    get_entry_by_message_id,
    get_latest_entry_timestamp_cached,
)
from app.crud.feed_cache import compute_feed_etag, set_cached_feed
from app.crud.newsletters import create_newsletter, get_all_newsletters_for_processing
from app.crud.settings import get_settings
from app.models.newsletters import Newsletter
from app.schemas.entries import EntryCreate
from app.schemas.newsletters import NewsletterCreate
from app.schemas.settings import Settings
from app.services.feed_generator import generate_feed, generate_master_feed

logger = get_logger(__name__)

_HEADER_FETCH_SPEC = "(BODY.PEEK[HEADER.FIELDS (FROM MESSAGE-ID SUBJECT DATE LIST-ID)])"
_FULL_BODY_FETCH_SPEC = "(BODY.PEEK[])"
_HEADER_FETCH_BATCH_SIZE = 100
_SEQ_NUM_RE = re.compile(rb"^\s*(\d+)\b")


def _is_configured(settings: Settings | None) -> bool:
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


def _close_imap_connection(mail: imaplib.IMAP4_SSL | None) -> None:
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


def _connect_to_imap(
    settings: Settings, search_folder: str
) -> imaplib.IMAP4_SSL | None:
    """Connect to the IMAP server and select the mailbox."""
    mail: imaplib.IMAP4_SSL | None = None
    try:
        logger.info(f"Connecting to IMAP server: {settings.imap_server}")
        mail = imaplib.IMAP4_SSL(settings.imap_server, timeout=30)
        mail.login(settings.imap_username, settings.imap_password or "")
        send_client_id(mail)
        status, messages = mail.select(quote_mailbox(search_folder))
        if status != "OK":
            logger.error(
                f"Failed to select mailbox: {search_folder}, status: {status}, messages: {messages}"
            )
            _close_imap_connection(mail)
            return None
        logger.info(f"Selected mailbox: {search_folder}")
        return mail
    except Exception as e:
        logger.error(f"Failed to connect to IMAP server: {e}", exc_info=True)
        _close_imap_connection(mail)
        return None


def _find_archive_folder(mail: imaplib.IMAP4_SSL) -> str | None:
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


def _fetch_unread_email_ids(mail: imaplib.IMAP4_SSL) -> list[bytes]:
    """Fetch IDs of unread emails."""
    status, messages = mail.search(None, "(UNSEEN)")
    if status != "OK":
        logger.error(f"Failed to search for unseen emails, status: {status}")
        return []
    if not messages or not messages[0]:
        return []
    return messages[0].split()


def _normalize_email_id(num: str | bytes) -> bytes:
    """Normalize an IMAP sequence ID to ASCII bytes."""
    return num if isinstance(num, bytes) else num.encode("ascii")


def _format_email_id(num: str | bytes) -> str:
    """Normalize an IMAP sequence ID to an ASCII string."""
    return num.decode("ascii", "ignore") if isinstance(num, bytes) else num


def _extract_single_fetch_payload(data: Sequence[object] | None) -> bytes | None:
    """Return the first raw byte payload from an IMAP FETCH response."""
    if not data:
        return None
    for item in data:
        if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], bytes):
            return item[1]
    return None


def _fetch_email_headers(mail: imaplib.IMAP4_SSL, num: str | bytes) -> Message | None:
    """Fetch and parse identifying headers for a single email."""
    email_id = _format_email_id(num)
    status, data = mail.fetch(email_id, _HEADER_FETCH_SPEC)
    payload = _extract_single_fetch_payload(data)
    if status != "OK" or payload is None:
        logger.warning(
            f"Failed to fetch headers for email with id={email_id} or response data is invalid"
        )
        return None
    return BytesHeaderParser().parsebytes(payload)


def _fetch_email_headers_batch(
    mail: imaplib.IMAP4_SSL, email_ids: list[bytes]
) -> dict[bytes, Message]:
    """Fetch and parse identifying headers for a batch of emails."""
    if not email_ids:
        return {}

    normalized_ids = [_normalize_email_id(num) for num in email_ids]
    sequence_set = ",".join(_format_email_id(num) for num in normalized_ids)
    try:
        status, data = mail.fetch(sequence_set, _HEADER_FETCH_SPEC)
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
    for item in data:
        if not (
            isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], bytes)
        ):
            continue
        meta, raw_headers = item[0], item[1]
        seq_id: bytes | None = None
        if isinstance(meta, bytes):
            match = _SEQ_NUM_RE.match(meta)
            if match:
                seq_id = match.group(1)
        elif meta is None and len(normalized_ids) == 1:
            seq_id = normalized_ids[0]

        if seq_id is not None:
            headers_by_id[seq_id] = header_parser.parsebytes(raw_headers)

    return headers_by_id


def _fetch_full_email(mail: imaplib.IMAP4_SSL, num: str | bytes) -> Message | None:
    """Fetch and parse the full MIME message for a single email."""
    email_id = _format_email_id(num)
    status, data = mail.fetch(email_id, _FULL_BODY_FETCH_SPEC)
    payload = _extract_single_fetch_payload(data)
    if status != "OK" or payload is None:
        logger.warning(
            f"Failed to fetch email with id={email_id} or response data is invalid"
        )
        return None
    return email.message_from_bytes(payload)


def _get_email_body(msg: Message) -> str:
    """Extract the HTML body from an email message, falling back to formatted plain text."""
    html_body = ""
    text_body = ""
    for part in msg.walk():
        ctype = part.get_content_type()
        cdispo = str(part.get("Content-Disposition"))
        if "attachment" in cdispo:
            continue

        if ctype == "text/html":
            try:
                payload = part.get_payload(decode=True)
                if isinstance(payload, bytes):
                    charset = part.get_content_charset() or "utf-8"
                    html_body = payload.decode(charset, "ignore")
            except Exception:
                pass
        elif ctype == "text/plain":
            try:
                payload = part.get_payload(decode=True)
                if isinstance(payload, bytes):
                    charset = part.get_content_charset() or "utf-8"
                    text_body = payload.decode(charset, "ignore")
            except Exception:
                pass

    # Prefer HTML body, but fall back to formatted plain text if HTML is empty
    return html_body or format_plain_text_as_html(text_body)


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


def _send_notification_email(
    newsletter_name: str,
    sender_email: str,
    rss_feed_url: str,
    imap_username: str = "",
) -> None:
    """Send an SMTP email notification when a new newsletter is detected."""
    if not (env_settings.smtp_server and env_settings.notification_email_to):
        return

    from_address = (
        env_settings.smtp_username or imap_username or env_settings.imap_username
    )
    if not from_address:
        logger.warning(
            "Skipping notification email: no sender From address is configured."
        )
        return

    try:
        msg = EmailMessage()
        msg["Subject"] = f"[LetterFeed] New Newsletter: {newsletter_name}"
        msg["From"] = from_address
        msg["To"] = env_settings.notification_email_to

        content = f"""New newsletter detected!

Name: {newsletter_name}
Sender: {sender_email}
RSS Feed: {rss_feed_url}"""
        msg.set_content(content)

        with smtplib.SMTP(
            env_settings.smtp_server, env_settings.smtp_port, timeout=30
        ) as server:
            server.starttls()
            if env_settings.smtp_username and env_settings.smtp_password:
                server.login(env_settings.smtp_username, env_settings.smtp_password)
            server.send_message(msg)
        logger.info(f"Notification email sent to {env_settings.notification_email_to}")
    except Exception as e:
        logger.error(f"Failed to send notification email: {e}")


class ProcessingInProgressError(Exception):
    """Exception raised when an email processing task is already running."""

    pass


_processing_lock = threading.Lock()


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


def _process_single_email_with_count(
    num: str | bytes,
    mail: imaplib.IMAP4_SSL,
    db: Session,
    sender_map: dict[str, list[Newsletter]],
    settings: Settings,
    detected_archive: str | None = None,
    header_msg: Message | None = None,
) -> tuple[bool, int]:
    r"""Process a single email, returning (flagged \Deleted, created entry count)."""
    email_id = _format_email_id(num)
    created_count = 0
    try:
        if header_msg is None:
            header_msg = _fetch_email_headers(mail, email_id)
        if header_msg is None:
            return False, 0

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
                f"Email id={email_id} with Message-ID {message_id} has no sender address, skipping."
            )
            return False, 0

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
            return False, 0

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
            return False, 0

        logger.debug(f"Processing email from {sender} with subject '{raw_subject}'")

        # Check which newsletters still need this message before fetching the full body.
        any_success = False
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
                any_success = True
            else:
                pending_newsletters.append(newsletter)

            if not move_folder:
                move_folder = newsletter.move_to_folder

        if pending_newsletters:
            msg = _fetch_full_email(mail, email_id)
            if msg is None:
                return False, 0

            subject = _decode_header_value(msg.get("Subject") or raw_subject)
            body = _get_email_body(msg)
            date_str = msg["Date"]

            received_at: datetime | None = None
            if date_str:
                try:
                    parsed_dt = email.utils.parsedate_to_datetime(date_str)
                    received_at = (
                        parsed_dt.astimezone(UTC).replace(tzinfo=None)
                        if parsed_dt.tzinfo is not None
                        else parsed_dt
                    )
                except Exception as e:
                    logger.warning(
                        f"Failed to parse email date '{date_str}': {e}. Falling back to current UTC time."
                    )
                    received_at = datetime.now(UTC).replace(tzinfo=None)

            for newsletter in pending_newsletters:
                # Prepare and sanitize entry body once before persistence
                entry_body = body
                if newsletter.extract_content:
                    try:
                        cleaned_data = _extract_and_clean_html(body)
                        entry_body = cleaned_data["body"]
                    except Exception as e:
                        logger.warning(
                            f"Failed to extract content from email '{subject}' from {sender} for newsletter {newsletter.name}: {e}. "
                            "Falling back to the sanitized raw body."
                        )
                        entry_body = sanitize_html(body)
                else:
                    entry_body = sanitize_html(body)

                entry_schema = EntryCreate(
                    subject=subject,
                    body=entry_body,
                    message_id=message_id,
                    received_at=received_at,
                )
                new_entry = create_entry(
                    db, entry_schema, newsletter.id, sanitize=False
                )

                if new_entry:
                    logger.info(
                        f"Created new entry for newsletter '{newsletter.name}' from sender {sender}"
                    )
                    any_success = True
                    created_count += 1
                else:
                    logger.error(
                        f"Failed to create entry for newsletter '{newsletter.name}' from sender {sender}."
                    )

        if not any_success:
            logger.error(
                f"Email id={email_id} could not be successfully processed for any matching newsletters. Leaving it in place."
            )
            return False, created_count

        if settings.mark_as_read:
            logger.debug(f"Marking email with id={email_id} as read")
            mail.store(email_id, "+FLAGS", "\\Seen")

        # Resolve the final archive folder destination
        final_move_folder = move_folder or settings.move_to_folder or detected_archive
        if final_move_folder:
            logger.debug(f"Moving email with id={email_id} to {final_move_folder}")
            copy_status, copy_response = mail.copy(
                email_id, quote_mailbox(final_move_folder)
            )
            if copy_status == "OK":
                mail.store(email_id, "+FLAGS", "\\Deleted")
                return True, created_count
            logger.error(
                f"Failed to copy email id={email_id} to folder '{final_move_folder}' "
                f"(status={copy_status}, response={copy_response}). "
                "Leaving it in place to avoid data loss."
            )
        else:
            logger.warning(
                f"Could not archive email with id={email_id} because no move folder is configured and no Archive folder was auto-detected."
            )
    except Exception as e:
        logger.error(
            f"Failed to process single email id={email_id}: {e}", exc_info=True
        )
    return False, created_count


def _process_single_email(
    num: str | bytes,
    mail: imaplib.IMAP4_SSL,
    db: Session,
    sender_map: dict[str, list[Newsletter]],
    settings: Settings,
    detected_archive: str | None = None,
    header_msg: Message | None = None,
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
    )
    return deleted


def _prewarm_feed_caches(db: Session) -> None:
    """Regenerate and cache every feed so the next reader poll is a cache hit.

    Without a request there is no trusted Host header, so feed links fall back
    to APP_BASE_URL. If that is still the internal docker default the links
    would be unreachable for subscribers, so skip rather than poison the cache.
    """
    if "backend:8000" in env_settings.app_base_url:
        logger.debug("APP_BASE_URL not configured; skipping feed cache pre-warm")
        return

    try:
        master_ts = get_latest_entry_timestamp_cached(db)
        master_content = generate_master_feed(db)
        if master_content:
            set_cached_feed(
                db, "master", compute_feed_etag("master", master_ts), master_content
            )

        for nl in get_all_newsletters_for_processing(db):
            nl_ts = get_latest_entry_timestamp_cached(db, newsletter_id=nl.id)
            nl_content = generate_feed(
                db, nl.id, limit=env_settings.newsletter_feed_limit
            )
            if nl_content:
                set_cached_feed(db, nl.id, compute_feed_etag(nl.id, nl_ts), nl_content)
    except Exception as e:
        logger.warning(f"Failed to pre-warm feed cache after email processing: {e}")


def _process_emails_locked(db: Session) -> None:
    """Run email processing assuming the caller already holds _processing_lock."""
    record_sync_start()
    ingested_count = 0
    try:
        logger.info("Starting email processing...")
        settings = get_settings(db, with_password=True)
        if not _is_configured(settings):
            record_sync_success(0)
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

        for search_folder, newsletters_in_folder in folder_groups.items():
            logger.info(
                f"Processing folder '{search_folder}' for {len(newsletters_in_folder)} newsletters."
            )
            # Map sender email to list of newsletters (one-to-many)
            sender_map: dict[str, list[Newsletter]] = {}
            for nl in newsletters_in_folder:
                for sender in nl.senders:
                    sender_map.setdefault(sender.email.lower(), []).append(nl)

            mail = _connect_to_imap(settings, search_folder)
            if not mail:
                logger.warning(
                    f"Skipping folder '{search_folder}' due to connection issue."
                )
                continue

            try:
                # Check if any newsletter, global setting, or auto-added sender path lacks a move folder.
                # If so, try to auto-detect a server Archive folder.
                detected_archive = None
                has_missing_move_folder = any(
                    not (nl.move_to_folder or settings.move_to_folder)
                    for nl in newsletters_in_folder
                ) or (
                    not settings.move_to_folder
                    and settings.auto_add_new_senders
                    and (
                        not newsletters_in_folder
                        or search_folder == settings.search_folder
                    )
                )
                if has_missing_move_folder:
                    detected_archive = _find_archive_folder(mail)
                    if detected_archive:
                        logger.info(
                            f"Auto-detected Archive folder for fallback: {detected_archive}"
                        )

                email_ids = _fetch_unread_email_ids(mail)
                logger.info(
                    f"Found {len(email_ids)} unseen emails in folder '{search_folder}'."
                )
                any_deleted = False
                for batch_start in range(0, len(email_ids), _HEADER_FETCH_BATCH_SIZE):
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
                        deleted, created = _process_single_email_with_count(
                            num,
                            mail,
                            db,
                            sender_map,
                            settings,
                            detected_archive,
                            header_msg=header_msg,
                        )
                        ingested_count += created
                        if deleted:
                            any_deleted = True

                if any_deleted:
                    logger.info(f"Expunging deleted emails from '{search_folder}'")
                    mail.expunge()

            except Exception as e:
                logger.error(
                    f"Error processing emails in folder '{search_folder}': {e}",
                    exc_info=True,
                )
            finally:
                _close_imap_connection(mail)

        # Clean up old entries based on retention settings (storage purge)
        if env_settings.feed_retention_days is not None:
            from app.crud.entries import purge_old_entries

            purge_old_entries(db)

        _prewarm_feed_caches(db)

        record_sync_success(ingested_count)
        logger.info("Email processing finished successfully.")
    except Exception as exc:
        record_sync_error(str(exc))
        raise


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
