"""Read-only IMAP inbox sender discovery service."""

import imaplib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.crud.newsletters import get_all_newsletters_for_processing
from app.crud.settings import get_settings
from app.models.newsletters import Newsletter
from app.schemas.imap import DiscoveredSender, DiscoverSendersResponse
from app.schemas.settings import Settings
from app.services.email_content import (
    _decode_header_value,
    _extract_list_id,
    _match_newsletters_for_sender,
    _parse_optional_date,
    _parse_sender_from_header,
)
from app.services.imap_client import (
    _DISCOVER_HEADER_FETCH_SPEC,
    _DISCOVER_MAX_SCAN,
    _HEADER_FETCH_BATCH_SIZE,
    _close_imap_connection,
    _connect_to_imap_detailed,
    _fetch_email_headers,
    _fetch_email_headers_batch,
    _format_imap_since_date,
    _is_configured,
    _normalize_email_id,
    _split_uid_search_response,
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


def discover_inbox_senders(
    db: Session,
    days: int = 30,
    folder: str | None = None,
    limit: int = 50,
    *,
    connect_fn: ConnectImapFn | None = None,
    batch_size: int | None = None,
    now_fn: Callable[[], datetime] | None = None,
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
    current_time = now_fn() if now_fn is not None else datetime.now(UTC)
    since_dt = current_time - timedelta(days=days)
    since_str = _format_imap_since_date(since_dt)

    effective_connect = connect_fn or _connect_to_imap_detailed
    mail, conn_err = effective_connect(settings, search_folder, readonly=True)
    if mail is None:
        raise RuntimeError(conn_err or f"Failed to connect to folder '{search_folder}'")

    effective_batch_size = (
        batch_size if batch_size is not None else _HEADER_FETCH_BATCH_SIZE
    )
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
        for batch_start in range(0, len(ordered_uids), effective_batch_size):
            batch_uids = ordered_uids[batch_start : batch_start + effective_batch_size]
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
