"""Core IMAP email synchronization orchestrator and backwards-compatible service facade."""

import email
import imaplib
import smtplib  # noqa: F401 - kept for backwards-compatible test patching
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from email.message import Message

from readability import Document
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core import notifications
from app.core.config import settings as env_settings
from app.core.database import SessionLocal
from app.core.imap import (
    advertises_move,
    advertises_uidplus,
    open_imap_connection,
    parse_folder_name,  # noqa: F401
    quote_mailbox,
    send_client_id,  # noqa: F401
)
from app.core.logging import get_logger
from app.core.newsletter_jobs import NewsletterJobStatus
from app.core.sanitization import (
    extract_canonical_url,
    extract_unsubscribe_url,
    strip_subject_prefix,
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
from app.crud.feed_cache import (
    compute_feed_etag,
    get_cached_feed,
    set_cached_feed,
)
from app.crud.newsletters import (
    create_newsletter,
    get_all_newsletters_for_processing,
)
from app.crud.settings import get_settings
from app.models.newsletters import Newsletter
from app.schemas.entries import EntryCreate
from app.schemas.imap import DiscoverSendersResponse
from app.schemas.newsletters import (
    BackfillResponse,
    NewsletterCreate,
    ReextractResponse,
    ReprocessResponse,
)
from app.schemas.settings import Settings
from app.services import email_content, imap_client, imap_discovery, imap_reprocess
from app.services.email_content import (  # noqa: F401
    _LIST_ID_ANGLE_RE,
    _decode_header_value,
    _decode_part_bytes,
    _extract_list_id,
    _get_email_body,
    _match_newsletters_for_sender,
    _matches_header_filter,
    _parse_optional_date,
    _parse_received_at,
    _parse_sender_from_header,
    _persist_unsubscribe_url,
    _synthetic_message_id,
)
from app.services.feed_generator import generate_feed, generate_master_feed
from app.services.imap_client import (  # noqa: F401
    _DISCOVER_HEADER_FETCH_SPEC,
    _DISCOVER_MAX_SCAN,
    _FULL_BODY_FETCH_SPEC,
    _HEADER_FETCH_BATCH_SIZE,
    _HEADER_FETCH_SPEC,
    _IMAP_GLOB_CHARS,
    _IMAP_MONTHS,
    _SEQ_NUM_RE,
    _UID_RE,
    ProcessingInProgressError,
    _close_imap_connection,
    _extract_single_fetch_payload,
    _fetch_email_headers,
    _fetch_email_headers_batch,
    _fetch_full_email,
    _fetch_unread_email_ids,
    _find_archive_folder,
    _format_email_id,
    _format_imap_since_date,
    _imap_from_search_token,
    _is_configured,
    _normalize_email_id,
    _processing_lock,
    _search_newsletter_uids_since,
    _sort_uids_newest_first,
    _split_uid_search_response,
)
from app.services.imap_discovery import _SenderCandidateState  # noqa: F401
from app.services.imap_reprocess import (  # noqa: F401
    _invalidate_newsletter_feed_caches,
    _ReprocessCandidate,
)

logger = get_logger(__name__)

_failure_alert_lock = threading.Lock()
_last_failure_alert_at: datetime | None = None


def _connect_to_imap_detailed(
    settings: Settings,
    search_folder: str,
    readonly: bool = False,
) -> tuple[imaplib.IMAP4 | None, str | None]:
    """Connect to the IMAP server and select the mailbox, returning any error detail."""
    return imap_client._connect_to_imap_detailed(
        settings,
        search_folder,
        readonly=readonly,
        opener=open_imap_connection,
    )


def _connect_to_imap(settings: Settings, search_folder: str) -> imaplib.IMAP4 | None:
    """Connect to the IMAP server and select the mailbox."""
    mail, _ = _connect_to_imap_detailed(settings, search_folder)
    return mail


def _extract_and_clean_html(raw_html_content: str) -> dict[str, str]:
    """Extract and sanitize newsletter HTML (readability)."""
    return email_content._extract_and_clean_html(
        raw_html_content,
        document_cls=Document,
    )


def _prepare_entry_body(
    body: str,
    newsletter: Newsletter,
    subject: str,
    sender: str,
) -> str:
    """Optionally extract main content, sanitize HTML, and apply before/after cutoffs."""
    return email_content._prepare_entry_body(
        body,
        newsletter,
        subject,
        sender,
        extractor=_extract_and_clean_html,
        warn_logger=logger,
    )


@contextmanager
def _synced_notification_settings(*, include_webhook: bool = True) -> Iterator[None]:
    """Mirror monkeypatched ``email_processor.env_settings`` into ``notifications``."""
    if env_settings is notifications.env_settings:
        yield
        return

    if include_webhook and not isinstance(
        getattr(env_settings, "alert_webhook_url", None), str
    ):
        yield
        return

    original = notifications.env_settings
    notifications.env_settings = env_settings
    try:
        yield
    finally:
        notifications.env_settings = original


def _send_smtp_email(
    subject: str,
    content: str,
    imap_username: str = "",
) -> bool:
    """Send a plain-text email using the configured SMTP settings."""
    with _synced_notification_settings(include_webhook=False):
        return notifications.send_smtp_email(
            subject=subject,
            content=content,
            imap_username=imap_username,
        )


_DEFAULT_SEND_SMTP_EMAIL = _send_smtp_email


def _send_notification_email(
    newsletter_name: str,
    sender_email: str,
    rss_feed_url: str,
    imap_username: str = "",
) -> bool:
    """Send SMTP and/or webhook notifications when a new newsletter is detected."""
    if (
        _send_smtp_email is _DEFAULT_SEND_SMTP_EMAIL
        and env_settings is notifications.env_settings
    ):
        return notifications.send_new_newsletter_notification(
            newsletter_name=newsletter_name,
            sender_email=sender_email,
            rss_feed_url=rss_feed_url,
            imap_username=imap_username,
        )

    title = f"[LetterFeed] New Newsletter: {newsletter_name}"
    content = (
        "New newsletter detected!\n\n"
        f"Name: {newsletter_name}\n"
        f"Sender: {sender_email}\n"
        f"RSS Feed: {rss_feed_url}"
    )
    smtp_sent = _send_smtp_email(
        subject=title,
        content=content,
        imap_username=imap_username,
    )
    with _synced_notification_settings(include_webhook=True):
        webhook_sent = notifications.send_webhook_notification(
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
    """Send a cooldown-throttled SMTP/webhook alert after repeated sync failures."""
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

    if (
        _send_smtp_email is _DEFAULT_SEND_SMTP_EMAIL
        and env_settings is notifications.env_settings
    ):
        sent = notifications.send_sync_failure_notification(
            consecutive_failures=consecutive_failures,
            error_message=error_message,
            imap_username=imap_username,
        )
    else:
        title = f"[LetterFeed] Sync Failed ({consecutive_failures} consecutive)"
        content = (
            f"LetterFeed email synchronization has failed {consecutive_failures} consecutive time(s).\n\n"
            f"Latest error:\n{error_message}\n\n"
            f"Instance: {env_settings.app_base_url}"
        )
        smtp_sent = _send_smtp_email(
            subject=title,
            content=content,
            imap_username=imap_username,
        )
        with _synced_notification_settings(include_webhook=True):
            webhook_sent = notifications.send_webhook_notification(
                title=title,
                message=content,
                event="sync_failure",
                extra={
                    "consecutive_failures": consecutive_failures,
                    "error_message": error_message,
                },
            )
        sent = smtp_sent or webhook_sent

    if sent:
        with _failure_alert_lock:
            _last_failure_alert_at = now
    return sent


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


def _imap_response_status(result: object) -> tuple[str | None, object]:
    """Extract (status, payload) from an imaplib command return tuple.

    Returns ``(None, result)`` for non-tuple values (such as unconfigured test
    mocks) so callers only treat explicit non-OK string statuses as failures.
    """
    if isinstance(result, tuple):
        status = result[0] if len(result) >= 1 and isinstance(result[0], str) else None
        payload = result[1] if len(result) >= 2 else None
        return status, payload
    return None, result


def _rollback_seen_flag(mail: imaplib.IMAP4, email_id: str) -> bool:
    r"""Best-effort rollback of \Seen so the next sync retries archiving."""
    try:
        status, response = _imap_response_status(
            mail.uid("STORE", email_id, "-FLAGS", "\\Seen")
        )
        if status is not None and status != "OK":
            logger.warning(
                f"Failed to roll back \\Seen flag on email uid={email_id} "
                f"(status={status}, response={response})."
            )
            return False
        return True
    except (imaplib.IMAP4.abort, OSError):
        raise
    except Exception as exc:
        logger.warning(
            f"Failed to roll back \\Seen flag on email uid={email_id}: {exc}"
        )
        return False


def _recover_interrupted_archives(
    settings: Settings,
    search_folder: str,
    email_ids: Sequence[str],
) -> None:
    r"""Reconnect once after a dropped archive and clear \Seen for UIDs still present."""
    unique_ids = list(dict.fromkeys(email_ids))
    if not unique_ids:
        return
    recovery_mail: imaplib.IMAP4 | None = None
    try:
        recovery_mail, conn_err = _connect_to_imap_detailed(settings, search_folder)
        if recovery_mail is None:
            logger.warning(
                f"Could not reconnect to '{search_folder}' to recover email uids={unique_ids}: "
                f"{conn_err or 'Unknown connection error.'}"
            )
            return
        for start in range(0, len(unique_ids), _HEADER_FETCH_BATCH_SIZE):
            chunk_ids = unique_ids[start : start + _HEADER_FETCH_BATCH_SIZE]
            uid_set = ",".join(chunk_ids)
            search_status, search_messages = _imap_response_status(
                recovery_mail.uid("SEARCH", f"UID {uid_set}")
            )
            if search_status != "OK":
                logger.warning(
                    f"Failed to verify presence of email uids={chunk_ids} in '{search_folder}' "
                    f"after interrupted archive (status={search_status})."
                )
                continue
            found_uids = (
                set(_split_uid_search_response(search_messages))
                if isinstance(search_messages, (list, tuple))
                else set()
            )
            for email_id in chunk_ids:
                if email_id.encode("ascii") in found_uids:
                    if _rollback_seen_flag(recovery_mail, email_id):
                        logger.info(
                            f"Cleared \\Seen on email uid={email_id} in '{search_folder}' after interrupted archive so the next sync retries."
                        )
    except Exception as exc:
        logger.warning(
            f"Failed to recover interrupted archives for email uids={unique_ids} in '{search_folder}': {exc}"
        )
    finally:
        _close_imap_connection(recovery_mail)


def _record_archive_failure(
    mail: imaplib.IMAP4,
    email_id: str,
    error_msg: str,
    *,
    marked_read: bool,
    archive_errors: list[str] | None,
    pending_archive_uids: list[str] | None,
    log_error: bool = True,
) -> None:
    r"""Record an archive failure, rolling back \Seen before dropping the pending UID."""
    if log_error:
        logger.error(f"{error_msg} Leaving it in place to avoid data loss.")
    if archive_errors is not None:
        archive_errors.append(error_msg)
    if marked_read:
        _rollback_seen_flag(mail, email_id)
    if pending_archive_uids is not None and email_id in pending_archive_uids:
        pending_archive_uids.remove(email_id)


def _process_single_email_detailed(
    num: str | bytes,
    mail: imaplib.IMAP4,
    db: Session,
    sender_map: dict[str, list[Newsletter]],
    settings: Settings,
    detected_archive: str | None = None,
    header_msg: Message | None = None,
    supports_move: bool = False,
    *,
    supports_uidplus: bool = False,
    source_folder: str | None = None,
    archive_errors: list[str] | None = None,
    pending_archive_uids: list[str] | None = None,
) -> tuple[bool, int, set[str]]:
    r"""Process a single email, returning (flagged \Deleted, created count, created newsletter IDs)."""
    email_id = _format_email_id(num)
    created_count = 0
    created_newsletter_ids: set[str] = set()
    marked_read = False
    archiving_started = False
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

            nl_move = (newsletter.move_to_folder or "").strip()
            if not move_folder and nl_move:
                move_folder = nl_move

        if pending_newsletters:
            msg = _fetch_full_email(mail, email_id)
            if msg is None:
                return False, 0, created_newsletter_ids

            subject = _decode_header_value(msg.get("Subject") or raw_subject)
            body = _get_email_body(msg)
            entry_url = extract_canonical_url(body, msg)
            unsub_url = extract_unsubscribe_url(msg)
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
                    _persist_unsubscribe_url(db, newsletter, unsub_url)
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
            try:
                seen_status, seen_response = _imap_response_status(
                    mail.uid("STORE", email_id, "+FLAGS", "\\Seen")
                )
            except (imaplib.IMAP4.abort, OSError):
                raise
            except Exception as exc:
                logger.warning(f"Failed to mark email uid={email_id} as read: {exc}")
            else:
                if seen_status is None or seen_status == "OK":
                    marked_read = True
                else:
                    logger.warning(
                        f"Failed to mark email uid={email_id} as read "
                        f"(status={seen_status}, response={seen_response})."
                    )

        should_keep_in_folder = any(bool(nl.keep_in_folder) for nl in newsletters)
        if should_keep_in_folder:
            logger.debug(
                f"Keeping email with uid={email_id} in folder per newsletter setting."
            )
            return False, created_count, created_newsletter_ids

        # Resolve the final archive folder destination
        final_move_folder = (
            move_folder
            or (settings.move_to_folder or "").strip()
            or (detected_archive or "").strip()
            or None
        )
        if not final_move_folder:
            logger.warning(
                f"Could not archive email with uid={email_id} because no move folder is configured and no Archive folder was auto-detected."
            )
            return False, created_count, created_newsletter_ids

        if (
            source_folder
            and quote_mailbox(final_move_folder).casefold()
            == quote_mailbox(source_folder.strip()).casefold()
        ):
            logger.warning(
                f"Skipping archive for email uid={email_id} because destination "
                f"'{final_move_folder}' matches source folder '{source_folder}'."
            )
            return False, created_count, created_newsletter_ids

        quoted_dest = quote_mailbox(final_move_folder)
        logger.debug(f"Moving email with uid={email_id} to {final_move_folder}")
        archiving_started = True
        if marked_read and pending_archive_uids is not None:
            pending_archive_uids.append(email_id)

        if supports_move:
            imaplib.Commands.setdefault("MOVE", ("SELECTED",))
            move_status, move_response = _imap_response_status(
                mail.uid("MOVE", email_id, quoted_dest)
            )
            if move_status is None or move_status == "OK":
                if (
                    pending_archive_uids is not None
                    and email_id in pending_archive_uids
                ):
                    pending_archive_uids.remove(email_id)
                logger.info(
                    f"Archived email uid={email_id} to '{final_move_folder}' via UID MOVE."
                )
                return False, created_count, created_newsletter_ids

            _record_archive_failure(
                mail,
                email_id,
                (
                    f"Failed to move email uid={email_id} to folder '{final_move_folder}' "
                    f"(status={move_status}, response={move_response})."
                ),
                marked_read=marked_read,
                archive_errors=archive_errors,
                pending_archive_uids=pending_archive_uids,
            )
            return False, created_count, created_newsletter_ids

        copy_status, copy_response = _imap_response_status(
            mail.uid("COPY", email_id, quoted_dest)
        )
        if copy_status is not None and copy_status != "OK":
            _record_archive_failure(
                mail,
                email_id,
                (
                    f"Failed to copy email uid={email_id} to folder '{final_move_folder}' "
                    f"(status={copy_status}, response={copy_response})."
                ),
                marked_read=marked_read,
                archive_errors=archive_errors,
                pending_archive_uids=pending_archive_uids,
            )
            return False, created_count, created_newsletter_ids

        delete_status, delete_response = _imap_response_status(
            mail.uid("STORE", email_id, "+FLAGS", "\\Deleted")
        )
        if delete_status is not None and delete_status != "OK":
            _record_archive_failure(
                mail,
                email_id,
                (
                    f"Failed to flag email uid={email_id} as \\Deleted after copy to "
                    f"'{final_move_folder}' (status={delete_status}, response={delete_response})."
                ),
                marked_read=marked_read,
                archive_errors=archive_errors,
                pending_archive_uids=pending_archive_uids,
            )
            return False, created_count, created_newsletter_ids

        if supports_uidplus:
            imaplib.Commands.setdefault("EXPUNGE", ("SELECTED",))
            try:
                expunge_status, expunge_response = _imap_response_status(
                    mail.uid("EXPUNGE", email_id)
                )
            except (imaplib.IMAP4.abort, OSError):
                raise
            except Exception as exc:
                logger.warning(
                    f"UID EXPUNGE raised an error for email uid={email_id} ({exc}); "
                    "falling back to folder EXPUNGE."
                )
            else:
                if expunge_status is None or expunge_status == "OK":
                    if (
                        pending_archive_uids is not None
                        and email_id in pending_archive_uids
                    ):
                        pending_archive_uids.remove(email_id)
                    logger.info(
                        f"Archived email uid={email_id} to '{final_move_folder}' via COPY+UID EXPUNGE."
                    )
                    return False, created_count, created_newsletter_ids
                logger.warning(
                    f"UID EXPUNGE failed for email uid={email_id} "
                    f"(status={expunge_status}, response={expunge_response}); "
                    "falling back to folder EXPUNGE."
                )

        logger.info(
            f"Queued email uid={email_id} for archive to '{final_move_folder}' via COPY+Deleted."
        )
        return True, created_count, created_newsletter_ids
    except (imaplib.IMAP4.abort, OSError):
        raise
    except Exception as e:
        logger.error(
            f"Failed to process single email uid={email_id}: {e}", exc_info=True
        )
        if archiving_started:
            _record_archive_failure(
                mail,
                email_id,
                f"Failed to archive email uid={email_id}: {e}",
                marked_read=marked_read,
                archive_errors=archive_errors,
                pending_archive_uids=pending_archive_uids,
                log_error=False,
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
        supports_uidplus = False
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
                    supports_uidplus = (
                        False if supports_move else advertises_uidplus(mail)
                    )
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
                        supports_uidplus = (
                            False if supports_move else advertises_uidplus(mail)
                        )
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

                any_deleted = False
                connection_dropped = False
                expunge_succeeded = False
                folder_archive_errors: list[str] = []
                pending_archive_uids: list[str] = []
                try:
                    # Check if any newsletter, global setting, or auto-added sender path lacks a move folder.
                    # If so, auto-detect a server Archive folder once per sync.
                    global_move_folder = (settings.move_to_folder or "").strip()
                    has_missing_move_folder = any(
                        not nl.keep_in_folder
                        and not (
                            (nl.move_to_folder or "").strip() or global_move_folder
                        )
                        for nl in newsletters_in_folder
                    ) or (
                        not global_move_folder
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
                                    supports_uidplus=supports_uidplus,
                                    source_folder=search_folder,
                                    archive_errors=folder_archive_errors,
                                    pending_archive_uids=pending_archive_uids,
                                )
                            )
                            ingested_count += created
                            changed_newsletter_ids.update(created_ids)
                            if deleted:
                                any_deleted = True

                except (imaplib.IMAP4.abort, OSError) as e:
                    connection_dropped = True
                    logger.error(
                        f"Error processing emails in folder '{search_folder}': {e}",
                        exc_info=True,
                    )
                    folder_errors.append(f"Folder '{search_folder}': {e}")
                    _close_imap_connection(mail)
                    mail = None
                    if not expunge_succeeded and pending_archive_uids:
                        _recover_interrupted_archives(
                            settings, search_folder, pending_archive_uids
                        )
                        pending_archive_uids.clear()
                except Exception as e:
                    logger.error(
                        f"Error processing emails in folder '{search_folder}': {e}",
                        exc_info=True,
                    )
                    folder_errors.append(f"Folder '{search_folder}': {e}")
                finally:
                    if any_deleted and not connection_dropped and mail is not None:
                        try:
                            logger.info(
                                f"Expunging deleted emails from '{search_folder}'"
                            )
                            expunge_status, expunge_response = _imap_response_status(
                                mail.expunge()
                            )
                            if expunge_status is None or expunge_status == "OK":
                                expunge_succeeded = True
                                pending_archive_uids.clear()
                            else:
                                error_msg = (
                                    f"Failed to expunge deleted emails from '{search_folder}' "
                                    f"(status={expunge_status}, response={expunge_response})."
                                )
                                logger.error(error_msg)
                                folder_archive_errors.append(error_msg)
                                for uid in list(pending_archive_uids):
                                    if _rollback_seen_flag(mail, uid):
                                        pending_archive_uids.remove(uid)
                                pending_archive_uids.clear()
                        except (imaplib.IMAP4.abort, OSError) as e:
                            connection_dropped = True
                            logger.error(
                                f"Connection dropped while expunging folder '{search_folder}': {e}",
                                exc_info=True,
                            )
                            folder_errors.append(f"Folder '{search_folder}': {e}")
                            _close_imap_connection(mail)
                            mail = None
                            if not expunge_succeeded and pending_archive_uids:
                                _recover_interrupted_archives(
                                    settings, search_folder, pending_archive_uids
                                )
                                pending_archive_uids.clear()
                        except Exception as e:
                            error_msg = f"Failed to expunge deleted emails from '{search_folder}': {e}"
                            logger.error(error_msg, exc_info=True)
                            folder_archive_errors.append(error_msg)
                            try:
                                for uid in list(pending_archive_uids):
                                    if _rollback_seen_flag(mail, uid):
                                        pending_archive_uids.remove(uid)
                            except (imaplib.IMAP4.abort, OSError):
                                connection_dropped = True
                                _close_imap_connection(mail)
                                mail = None
                                if pending_archive_uids:
                                    _recover_interrupted_archives(
                                        settings, search_folder, pending_archive_uids
                                    )
                            pending_archive_uids.clear()
                    folder_errors.extend(
                        f"Folder '{search_folder}': {err}"
                        for err in folder_archive_errors
                    )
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


def discover_inbox_senders(
    db: Session,
    days: int = 30,
    folder: str | None = None,
    limit: int = 50,
) -> DiscoverSendersResponse:
    """Scan an IMAP folder read-only and return unregistered candidate senders."""
    return imap_discovery.discover_inbox_senders(
        db,
        days=days,
        folder=folder,
        limit=limit,
        connect_fn=_connect_to_imap_detailed,
        batch_size=_HEADER_FETCH_BATCH_SIZE,
        now_fn=lambda: datetime.now(UTC),
    )


def backfill_newsletter_emails(
    db: Session,
    newsletter_id: str,
    days: int = 7,
    limit: int = 10,
) -> BackfillResponse:
    """Fetch and ingest recent emails matching a newsletter in read-only mode."""
    return imap_reprocess.backfill_newsletter_emails(
        db,
        newsletter_id,
        days=days,
        limit=limit,
        connect_fn=_connect_to_imap_detailed,
        create_entry_fn=create_entry,
        prepare_body_fn=_prepare_entry_body,
        batch_size=_HEADER_FETCH_BATCH_SIZE,
        now_fn=lambda: datetime.now(UTC),
    )


def _backfill_newsletter_emails_locked(
    db: Session,
    newsletter_id: str,
    days: int = 7,
    limit: int = 10,
) -> BackfillResponse:
    """Run newsletter backfill assuming the caller already holds _processing_lock."""
    return imap_reprocess._backfill_newsletter_emails_locked(
        db,
        newsletter_id,
        days=days,
        limit=limit,
        connect_fn=_connect_to_imap_detailed,
        create_entry_fn=create_entry,
        prepare_body_fn=_prepare_entry_body,
        batch_size=_HEADER_FETCH_BATCH_SIZE,
        now_fn=lambda: datetime.now(UTC),
    )


def reprocess_newsletter_emails(
    db: Session,
    newsletter_id: str,
    days: int = 30,
    limit: int = 25,
) -> ReprocessResponse:
    """Re-fetch recent emails from search and archive folders to update or ingest entries."""
    return imap_reprocess.reprocess_newsletter_emails(
        db,
        newsletter_id,
        days=days,
        limit=limit,
        open_imap_fn=open_imap_connection,
        find_archive_fn=_find_archive_folder,
        create_entry_fn=create_entry,
        prepare_body_fn=_prepare_entry_body,
        batch_size=_HEADER_FETCH_BATCH_SIZE,
        now_fn=lambda: datetime.now(UTC),
    )


def _reprocess_newsletter_emails_locked(
    db: Session,
    newsletter_id: str,
    days: int = 30,
    limit: int = 25,
) -> ReprocessResponse:
    """Run newsletter reprocess assuming the caller already holds _processing_lock."""
    return imap_reprocess._reprocess_newsletter_emails_locked(
        db,
        newsletter_id,
        days=days,
        limit=limit,
        open_imap_fn=open_imap_connection,
        find_archive_fn=_find_archive_folder,
        create_entry_fn=create_entry,
        prepare_body_fn=_prepare_entry_body,
        batch_size=_HEADER_FETCH_BATCH_SIZE,
        now_fn=lambda: datetime.now(UTC),
    )


def reextract_newsletter_entries(db: Session, newsletter_id: str) -> ReextractResponse:
    """Re-run readability extraction and sanitization on all stored entries."""
    return imap_reprocess.reextract_newsletter_entries(
        db,
        newsletter_id,
        extractor=_extract_and_clean_html,
    )


def start_background_backfill(
    db: Session,
    newsletter_id: str,
    days: int = 7,
    limit: int = 10,
) -> NewsletterJobStatus:
    """Start an asynchronous read-only IMAP backfill job for a newsletter."""
    return imap_reprocess.start_background_backfill(
        db,
        newsletter_id,
        days=days,
        limit=limit,
        session_factory=SessionLocal,
        connect_fn=_connect_to_imap_detailed,
        create_entry_fn=create_entry,
        prepare_body_fn=_prepare_entry_body,
        batch_size=_HEADER_FETCH_BATCH_SIZE,
        now_fn=lambda: datetime.now(UTC),
    )


def start_background_reprocess(
    db: Session,
    newsletter_id: str,
    days: int = 30,
    limit: int = 25,
) -> NewsletterJobStatus:
    """Start an asynchronous IMAP reprocess job for a newsletter."""
    return imap_reprocess.start_background_reprocess(
        db,
        newsletter_id,
        days=days,
        limit=limit,
        session_factory=SessionLocal,
        open_imap_fn=open_imap_connection,
        find_archive_fn=_find_archive_folder,
        create_entry_fn=create_entry,
        prepare_body_fn=_prepare_entry_body,
        batch_size=_HEADER_FETCH_BATCH_SIZE,
        now_fn=lambda: datetime.now(UTC),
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
    db: Session | None = None
    try:
        db = SessionLocal()
        _process_emails_locked(db)
    except Exception as exc:
        logger.error(f"Error in background email processing: {exc}", exc_info=True)
    finally:
        if db is not None:
            db.close()
        _processing_lock.release()


def start_background_email_processing() -> None:
    """Start email processing in a daemon thread or raise ProcessingInProgressError."""
    if not _processing_lock.acquire(blocking=False):
        logger.warning("Email processing is already in progress. Skipping.")
        raise ProcessingInProgressError("Email processing is already in progress.")

    try:
        record_sync_start()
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
