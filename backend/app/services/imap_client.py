"""IMAP connection, folder detection, UID search, and message fetch helpers."""

import email
import imaplib
import re
import threading
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime
from email.message import Message
from email.parser import BytesHeaderParser
from typing import TypeGuard

from app.core.imap import (
    open_imap_connection,
    parse_folder_name,
    quote_mailbox,
    send_client_id,
)
from app.core.logging import get_logger
from app.schemas.settings import Settings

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
_IMAP_GLOB_CHARS = frozenset("*?[]")


class ProcessingInProgressError(Exception):
    """Exception raised when an email processing task is already running."""

    pass


_processing_lock = threading.Lock()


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
    *,
    opener: Callable[..., imaplib.IMAP4] | None = None,
) -> tuple[imaplib.IMAP4 | None, str | None]:
    """Connect to the IMAP server and select the mailbox, returning any error detail."""
    mail: imaplib.IMAP4 | None = None
    connect_fn = opener or open_imap_connection
    try:
        logger.info(
            f"Connecting to IMAP server: {settings.imap_server}:{settings.imap_port} "
            f"(starttls={settings.imap_use_starttls})"
        )
        mail = connect_fn(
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

        archive_candidates: list[tuple[int, str]] = []
        for folder in folders:
            if not isinstance(folder, bytes):
                continue
            try:
                folder_str = folder.decode("utf-8", "ignore")
            except Exception:
                continue

            attr_match = re.match(r"^\(([^)]*)\)", folder_str.strip())
            attrs = (
                {tok.lower() for tok in attr_match.group(1).split()}
                if attr_match
                else set()
            )
            if r"\noselect" in attrs or r"\nonexistent" in attrs:
                continue

            name = parse_folder_name(folder_str)
            if not name:
                continue

            # Standard special-use flag check (\Archive)
            if r"\archive" in attrs:
                return name

            name_lower = name.lower()
            # Prioritize exact matches
            if name_lower == "archive":
                return name
            elif name_lower in ("archives", "archived"):
                archive_candidates.append((0, name))
            elif (
                name_lower in ("all mail", "gmail/all mail", "[gmail]/all mail")
                or r"\all" in attrs
            ):
                archive_candidates.append((1, name))

        if archive_candidates:
            # Prioritize "archives"/"archived" candidates over "all mail" / \All
            archive_candidates.sort(key=lambda item: item[0])
            return archive_candidates[0][1]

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


def _format_imap_since_date(dt: datetime) -> str:
    """Format a datetime as a locale-independent IMAP SINCE date token."""
    return f"{dt.day:02d}-{_IMAP_MONTHS[dt.month - 1]}-{dt.year}"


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
