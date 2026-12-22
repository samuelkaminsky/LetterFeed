"""IMAP backfill, reprocess, stored-entry re-extraction, and async job runners."""

import email
import imaplib
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.imap import open_imap_connection, quote_mailbox, send_client_id
from app.core.logging import get_logger
from app.core.newsletter_jobs import (
    NewsletterJobStatus,
    complete_newsletter_job,
    create_newsletter_job,
    fail_newsletter_job,
    update_newsletter_job,
)
from app.core.sanitization import (
    extract_canonical_url,
    extract_unsubscribe_url,
    strip_after_marker,
    strip_before_marker,
    strip_subject_prefix,
)
from app.crud.entries import (
    bump_metadata_version,
    clear_latest_timestamp_cache,
    create_entry,
    get_all_entries_for_newsletter,
    get_entry_by_message_id,
)
from app.crud.feed_cache import delete_cached_feed
from app.crud.newsletters import get_newsletter_by_identifier
from app.crud.settings import get_settings
from app.models.newsletters import Newsletter
from app.schemas.entries import EntryCreate
from app.schemas.newsletters import (
    BackfillResponse,
    ReextractResponse,
    ReprocessResponse,
)
from app.schemas.settings import Settings
from app.services.email_content import (
    _decode_header_value,
    _extract_and_clean_html,
    _get_email_body,
    _match_newsletters_for_sender,
    _matches_header_filter,
    _parse_optional_date,
    _parse_received_at,
    _persist_unsubscribe_url,
    _prepare_entry_body,
    _synthetic_message_id,
)
from app.services.imap_client import (
    _HEADER_FETCH_BATCH_SIZE,
    ProcessingInProgressError,
    _close_imap_connection,
    _connect_to_imap_detailed,
    _fetch_email_headers,
    _fetch_email_headers_batch,
    _fetch_full_email,
    _find_archive_folder,
    _format_imap_since_date,
    _is_configured,
    _normalize_email_id,
    _processing_lock,
    _search_newsletter_uids_since,
)

logger = get_logger(__name__)


class ConnectImapFn(Protocol):
    """Callable matching _connect_to_imap_detailed(settings, folder, readonly=...)."""

    def __call__(
        self,
        settings: Settings,
        search_folder: str,
        readonly: bool = False,
    ) -> tuple[imaplib.IMAP4 | None, str | None]:
        """Connect to IMAP and select search_folder."""
        ...


class JobProgressCallback(Protocol):
    """Callback invoked as backfill/reprocess loops advance."""

    def __call__(
        self,
        *,
        checked: int | None = None,
        updated: int | None = None,
        ingested: int | None = None,
        skipped_existing: int | None = None,
        folders_scanned: list[str] | None = None,
        current_folder: str | None = None,
    ) -> None:
        """Report updated progress metrics for an active backfill or reprocess job."""
        ...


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


def _validate_imap_job_preconditions(db: Session, newsletter_id: str) -> Newsletter:
    """Validate that the target newsletter exists and IMAP is configured."""
    newsletter = get_newsletter_by_identifier(db, identifier=newsletter_id)
    if newsletter is None:
        raise LookupError("Newsletter not found")

    settings = get_settings(db, with_password=True)
    if not _is_configured(settings):
        raise ValueError("IMAP settings are not configured.")

    return newsletter


def backfill_newsletter_emails(
    db: Session,
    newsletter_id: str,
    days: int = 7,
    limit: int = 10,
    *,
    connect_fn: ConnectImapFn | None = None,
    create_entry_fn: Callable[..., object] | None = None,
    prepare_body_fn: Callable[[str, Newsletter, str, str], str] | None = None,
    batch_size: int | None = None,
    now_fn: Callable[[], datetime] | None = None,
) -> BackfillResponse:
    """Fetch and ingest recent emails matching a newsletter in read-only mode."""
    if not _processing_lock.acquire(blocking=False):
        logger.warning("Email processing is already in progress. Skipping backfill.")
        raise ProcessingInProgressError("Email processing is already in progress.")

    try:
        return _backfill_newsletter_emails_locked(
            db,
            newsletter_id,
            days=days,
            limit=limit,
            connect_fn=connect_fn,
            create_entry_fn=create_entry_fn,
            prepare_body_fn=prepare_body_fn,
            batch_size=batch_size,
            now_fn=now_fn,
        )
    finally:
        _processing_lock.release()


def _backfill_newsletter_emails_locked(
    db: Session,
    newsletter_id: str,
    days: int = 7,
    limit: int = 10,
    *,
    on_progress: JobProgressCallback | None = None,
    connect_fn: ConnectImapFn | None = None,
    create_entry_fn: Callable[..., object] | None = None,
    prepare_body_fn: Callable[[str, Newsletter, str, str], str] | None = None,
    batch_size: int | None = None,
    now_fn: Callable[[], datetime] | None = None,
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
    current_time = now_fn() if now_fn is not None else datetime.now(UTC)
    since_dt = current_time - timedelta(days=days)
    since_str = _format_imap_since_date(since_dt)

    effective_connect = connect_fn or _connect_to_imap_detailed
    mail, conn_err = effective_connect(settings, search_folder, readonly=True)
    if mail is None:
        raise RuntimeError(conn_err or f"Failed to connect to folder '{search_folder}'")

    effective_create_entry = create_entry_fn or create_entry
    effective_prepare_body = prepare_body_fn or _prepare_entry_body
    effective_batch_size = (
        batch_size if batch_size is not None else _HEADER_FETCH_BATCH_SIZE
    )

    checked = 0
    ingested = 0
    skipped_existing = 0
    best_unsub_url: str | None = None
    best_unsub_date: datetime | None = None
    scanned_folders = [search_folder]

    if on_progress is not None:
        on_progress(
            checked=0,
            ingested=0,
            skipped_existing=0,
            folders_scanned=scanned_folders,
            current_folder=search_folder,
        )

    try:
        ordered_uids = _search_newsletter_uids_since(
            mail, search_folder, since_str, sender_patterns
        )
        for batch_start in range(0, len(ordered_uids), effective_batch_size):
            if ingested >= limit:
                break
            batch_uids = ordered_uids[batch_start : batch_start + effective_batch_size]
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
                    if on_progress is not None:
                        on_progress(
                            checked=checked,
                            ingested=ingested,
                            skipped_existing=skipped_existing,
                            folders_scanned=scanned_folders,
                            current_folder=search_folder,
                        )
                    continue

                sender = email.utils.parseaddr(header_msg.get("From") or "")[1].lower()
                if not sender or not _match_newsletters_for_sender(sender, sender_map):
                    if on_progress is not None:
                        on_progress(
                            checked=checked,
                            ingested=ingested,
                            skipped_existing=skipped_existing,
                            folders_scanned=scanned_folders,
                            current_folder=search_folder,
                        )
                    continue

                decoded_subject = _decode_header_value(header_msg.get("Subject"))
                decoded_list_id = _decode_header_value(header_msg.get("List-Id"))
                if not (
                    _matches_header_filter(decoded_subject, newsletter.subject_filter)
                    and _matches_header_filter(
                        decoded_list_id, newsletter.list_id_filter
                    )
                ):
                    if on_progress is not None:
                        on_progress(
                            checked=checked,
                            ingested=ingested,
                            skipped_existing=skipped_existing,
                            folders_scanned=scanned_folders,
                            current_folder=search_folder,
                        )
                    continue

                date_hdr = (header_msg.get("Date") or "").strip()
                raw_subject = header_msg.get("Subject") or "(No Subject)"
                raw_message_id = (header_msg.get("Message-ID") or "").strip()
                message_id = raw_message_id or _synthetic_message_id(
                    sender, date_hdr, raw_subject
                )

                if get_entry_by_message_id(db, message_id, newsletter.id) is not None:
                    skipped_existing += 1
                    if on_progress is not None:
                        on_progress(
                            checked=checked,
                            ingested=ingested,
                            skipped_existing=skipped_existing,
                            folders_scanned=scanned_folders,
                            current_folder=search_folder,
                        )
                    continue

                msg = _fetch_full_email(mail, uid)
                if msg is None:
                    if on_progress is not None:
                        on_progress(
                            checked=checked,
                            ingested=ingested,
                            skipped_existing=skipped_existing,
                            folders_scanned=scanned_folders,
                            current_folder=search_folder,
                        )
                    continue

                subject = _decode_header_value(msg.get("Subject") or raw_subject)
                entry_subject = strip_subject_prefix(
                    subject, newsletter.subject_strip_prefix
                )
                body = _get_email_body(msg)
                entry_url = extract_canonical_url(body, msg)
                received_at = _parse_received_at(msg.get("Date"))
                entry_body = effective_prepare_body(body, newsletter, subject, sender)
                entry_schema = EntryCreate(
                    subject=entry_subject,
                    body=entry_body,
                    message_id=message_id,
                    received_at=received_at,
                    url=entry_url,
                )
                new_entry = effective_create_entry(
                    db, entry_schema, newsletter.id, sanitize=False
                )
                if new_entry is not None:
                    ingested += 1
                    unsub_url = extract_unsubscribe_url(msg)
                    if unsub_url and (
                        best_unsub_url is None
                        or (
                            received_at is not None
                            and (
                                best_unsub_date is None or received_at > best_unsub_date
                            )
                        )
                    ):
                        best_unsub_url = unsub_url
                        best_unsub_date = received_at
                        _persist_unsubscribe_url(db, newsletter, unsub_url)

                if on_progress is not None:
                    on_progress(
                        checked=checked,
                        ingested=ingested,
                        skipped_existing=skipped_existing,
                        folders_scanned=scanned_folders,
                        current_folder=search_folder,
                    )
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


def reprocess_newsletter_emails(
    db: Session,
    newsletter_id: str,
    days: int = 30,
    limit: int = 25,
    *,
    open_imap_fn: Callable[..., imaplib.IMAP4] | None = None,
    find_archive_fn: Callable[[imaplib.IMAP4], str | None] | None = None,
    create_entry_fn: Callable[..., object] | None = None,
    prepare_body_fn: Callable[[str, Newsletter, str, str], str] | None = None,
    batch_size: int | None = None,
    now_fn: Callable[[], datetime] | None = None,
) -> ReprocessResponse:
    """Re-fetch recent emails from search and archive folders to update or ingest entries."""
    if not _processing_lock.acquire(blocking=False):
        logger.warning("Email processing is already in progress. Skipping reprocess.")
        raise ProcessingInProgressError("Email processing is already in progress.")

    try:
        return _reprocess_newsletter_emails_locked(
            db,
            newsletter_id,
            days=days,
            limit=limit,
            open_imap_fn=open_imap_fn,
            find_archive_fn=find_archive_fn,
            create_entry_fn=create_entry_fn,
            prepare_body_fn=prepare_body_fn,
            batch_size=batch_size,
            now_fn=now_fn,
        )
    finally:
        _processing_lock.release()


def _reprocess_newsletter_emails_locked(
    db: Session,
    newsletter_id: str,
    days: int = 30,
    limit: int = 25,
    *,
    on_progress: JobProgressCallback | None = None,
    open_imap_fn: Callable[..., imaplib.IMAP4] | None = None,
    find_archive_fn: Callable[[imaplib.IMAP4], str | None] | None = None,
    create_entry_fn: Callable[..., object] | None = None,
    prepare_body_fn: Callable[[str, Newsletter, str, str], str] | None = None,
    batch_size: int | None = None,
    now_fn: Callable[[], datetime] | None = None,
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
    current_time = now_fn() if now_fn is not None else datetime.now(UTC)
    since_dt = current_time - timedelta(days=days)
    since_str = _format_imap_since_date(since_dt)

    effective_open_imap = open_imap_fn or open_imap_connection
    effective_find_archive = find_archive_fn or _find_archive_folder
    effective_create_entry = create_entry_fn or create_entry
    effective_prepare_body = prepare_body_fn or _prepare_entry_body
    effective_batch_size = (
        batch_size if batch_size is not None else _HEADER_FETCH_BATCH_SIZE
    )

    mail: imaplib.IMAP4 | None = None
    try:
        mail = effective_open_imap(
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
    best_unsub_url: str | None = None
    best_unsub_date: datetime | None = None

    try:
        candidate_folders: list[str] = [search_folder]
        if not newsletter.keep_in_folder:
            if explicit_move_folder and explicit_move_folder not in candidate_folders:
                candidate_folders.append(explicit_move_folder)
            elif not explicit_move_folder:
                detected_archive = effective_find_archive(mail)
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
            if on_progress is not None:
                on_progress(
                    checked=checked,
                    updated=updated,
                    ingested=ingested,
                    folders_scanned=folders_scanned,
                    current_folder=folder,
                )

            ordered_uids = _search_newsletter_uids_since(
                mail, folder, since_str, sender_patterns
            )
            folder_matches = 0
            for batch_start in range(0, len(ordered_uids), effective_batch_size):
                if folder_matches >= limit:
                    break
                batch_uids = ordered_uids[
                    batch_start : batch_start + effective_batch_size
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
                        if on_progress is not None:
                            on_progress(
                                checked=checked,
                                updated=updated,
                                ingested=ingested,
                                folders_scanned=folders_scanned,
                                current_folder=folder,
                            )
                        continue

                    sender = email.utils.parseaddr(header_msg.get("From") or "")[
                        1
                    ].lower()
                    if not sender or not _match_newsletters_for_sender(
                        sender, sender_map
                    ):
                        if on_progress is not None:
                            on_progress(
                                checked=checked,
                                updated=updated,
                                ingested=ingested,
                                folders_scanned=folders_scanned,
                                current_folder=folder,
                            )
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
                        if on_progress is not None:
                            on_progress(
                                checked=checked,
                                updated=updated,
                                ingested=ingested,
                                folders_scanned=folders_scanned,
                                current_folder=folder,
                            )
                        continue

                    date_hdr = (header_msg.get("Date") or "").strip()
                    raw_subject = header_msg.get("Subject") or "(No Subject)"
                    raw_message_id = (header_msg.get("Message-ID") or "").strip()
                    message_id = raw_message_id or _synthetic_message_id(
                        sender, date_hdr, raw_subject
                    )
                    if message_id in seen_message_ids:
                        if on_progress is not None:
                            on_progress(
                                checked=checked,
                                updated=updated,
                                ingested=ingested,
                                folders_scanned=folders_scanned,
                                current_folder=folder,
                            )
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
                    if on_progress is not None:
                        on_progress(
                            checked=checked,
                            updated=updated,
                            ingested=ingested,
                            folders_scanned=folders_scanned,
                            current_folder=folder,
                        )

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

            if on_progress is not None:
                on_progress(
                    checked=checked,
                    updated=updated,
                    ingested=ingested,
                    folders_scanned=folders_scanned,
                    current_folder=folder,
                )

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
                entry_body = effective_prepare_body(
                    body, newsletter, subject, candidate.sender
                )

                unsub_url = extract_unsubscribe_url(msg)
                cand_dt = received_at or candidate.received_at
                if unsub_url and (
                    best_unsub_url is None
                    or (
                        cand_dt is not None
                        and (best_unsub_date is None or cand_dt > best_unsub_date)
                    )
                ):
                    best_unsub_url = unsub_url
                    best_unsub_date = cand_dt
                    _persist_unsubscribe_url(db, newsletter, unsub_url)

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
                    new_entry = effective_create_entry(
                        db, entry_schema, newsletter.id, sanitize=False
                    )
                    if new_entry is not None:
                        ingested += 1

                if on_progress is not None:
                    on_progress(
                        checked=checked,
                        updated=updated,
                        ingested=ingested,
                        folders_scanned=folders_scanned,
                        current_folder=folder,
                    )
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


def reextract_newsletter_entries(
    db: Session,
    newsletter_id: str,
    *,
    extractor: Callable[[str], dict[str, str]] | None = None,
) -> ReextractResponse:
    """Re-run readability extraction and sanitization on all stored entries."""
    newsletter = get_newsletter_by_identifier(db, identifier=newsletter_id)
    if newsletter is None:
        raise LookupError("Newsletter not found")

    extract_fn = extractor or _extract_and_clean_html
    entries = get_all_entries_for_newsletter(db, newsletter.id)
    processed = 0
    updated = 0
    failed = 0

    for entry in entries:
        processed += 1
        if not entry.body or not entry.body.strip():
            continue
        try:
            extracted = extract_fn(entry.body)
            new_body = extracted["body"]
            if newsletter.strip_before_text:
                new_body = strip_before_marker(new_body, newsletter.strip_before_text)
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


def _make_job_progress_callback(job_id: str) -> JobProgressCallback:
    """Create a progress callback that updates the registered job snapshot."""

    def _on_progress(
        *,
        checked: int | None = None,
        updated: int | None = None,
        ingested: int | None = None,
        skipped_existing: int | None = None,
        folders_scanned: list[str] | None = None,
        current_folder: str | None = None,
    ) -> None:
        update_newsletter_job(
            job_id,
            checked=checked,
            updated=updated,
            ingested=ingested,
            skipped_existing=skipped_existing,
            folders_scanned=folders_scanned,
            current_folder=current_folder,
        )

    return _on_progress


def start_background_backfill(
    db: Session,
    newsletter_id: str,
    days: int = 7,
    limit: int = 10,
    *,
    session_factory: Callable[[], Session] | None = None,
    connect_fn: ConnectImapFn | None = None,
    create_entry_fn: Callable[..., object] | None = None,
    prepare_body_fn: Callable[[str, Newsletter, str, str], str] | None = None,
    batch_size: int | None = None,
    now_fn: Callable[[], datetime] | None = None,
) -> NewsletterJobStatus:
    """Validate preconditions, acquire the processing lock, and run backfill asynchronously."""
    newsletter = _validate_imap_job_preconditions(db, newsletter_id)
    canonical_id = newsletter.id

    if not _processing_lock.acquire(blocking=False):
        logger.warning(
            "Email processing is already in progress. Skipping async backfill."
        )
        raise ProcessingInProgressError("Email processing is already in progress.")

    job: NewsletterJobStatus | None = None
    try:
        job = create_newsletter_job("backfill", canonical_id)
        job_id = job.job_id
        effective_session_factory = session_factory or SessionLocal

        def _runner() -> None:
            bg_db: Session | None = None
            try:
                bg_db = effective_session_factory()
                res = _backfill_newsletter_emails_locked(
                    bg_db,
                    canonical_id,
                    days=days,
                    limit=limit,
                    on_progress=_make_job_progress_callback(job_id),
                    connect_fn=connect_fn,
                    create_entry_fn=create_entry_fn,
                    prepare_body_fn=prepare_body_fn,
                    batch_size=batch_size,
                    now_fn=now_fn,
                )
                complete_newsletter_job(
                    job_id,
                    checked=res.checked,
                    ingested=res.ingested,
                    skipped_existing=res.skipped_existing,
                )
            except Exception as exc:
                logger.error(
                    f"Background backfill job_id={job_id} failed for newsletter_id={canonical_id}: {exc}",
                    exc_info=True,
                )
                fail_newsletter_job(job_id, str(exc))
            finally:
                if bg_db is not None:
                    bg_db.close()
                _processing_lock.release()

        thread = threading.Thread(
            target=_runner,
            name=f"letterfeed-backfill-{job_id}",
            daemon=True,
        )
        thread.start()
    except Exception as exc:
        if job is not None:
            fail_newsletter_job(job.job_id, str(exc))
        _processing_lock.release()
        raise

    return job


def start_background_reprocess(
    db: Session,
    newsletter_id: str,
    days: int = 30,
    limit: int = 25,
    *,
    session_factory: Callable[[], Session] | None = None,
    open_imap_fn: Callable[..., imaplib.IMAP4] | None = None,
    find_archive_fn: Callable[[imaplib.IMAP4], str | None] | None = None,
    create_entry_fn: Callable[..., object] | None = None,
    prepare_body_fn: Callable[[str, Newsletter, str, str], str] | None = None,
    batch_size: int | None = None,
    now_fn: Callable[[], datetime] | None = None,
) -> NewsletterJobStatus:
    """Validate preconditions, acquire the processing lock, and run reprocess asynchronously."""
    newsletter = _validate_imap_job_preconditions(db, newsletter_id)
    canonical_id = newsletter.id

    if not _processing_lock.acquire(blocking=False):
        logger.warning(
            "Email processing is already in progress. Skipping async reprocess."
        )
        raise ProcessingInProgressError("Email processing is already in progress.")

    job: NewsletterJobStatus | None = None
    try:
        job = create_newsletter_job("reprocess", canonical_id)
        job_id = job.job_id
        effective_session_factory = session_factory or SessionLocal

        def _runner() -> None:
            bg_db: Session | None = None
            try:
                bg_db = effective_session_factory()
                res = _reprocess_newsletter_emails_locked(
                    bg_db,
                    canonical_id,
                    days=days,
                    limit=limit,
                    on_progress=_make_job_progress_callback(job_id),
                    open_imap_fn=open_imap_fn,
                    find_archive_fn=find_archive_fn,
                    create_entry_fn=create_entry_fn,
                    prepare_body_fn=prepare_body_fn,
                    batch_size=batch_size,
                    now_fn=now_fn,
                )
                complete_newsletter_job(
                    job_id,
                    checked=res.checked,
                    updated=res.updated,
                    ingested=res.ingested,
                    folders_scanned=res.folders_scanned,
                )
            except Exception as exc:
                logger.error(
                    f"Background reprocess job_id={job_id} failed for newsletter_id={canonical_id}: {exc}",
                    exc_info=True,
                )
                fail_newsletter_job(job_id, str(exc))
            finally:
                if bg_db is not None:
                    bg_db.close()
                _processing_lock.release()

        thread = threading.Thread(
            target=_runner,
            name=f"letterfeed-reprocess-{job_id}",
            daemon=True,
        )
        thread.start()
    except Exception as exc:
        if job is not None:
            fail_newsletter_job(job.job_id, str(exc))
        _processing_lock.release()
        raise

    return job
