"""Tests for R5 IMAP reliability, selective prewarming, concurrency, and sanitization."""

import imaplib
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from unittest.mock import MagicMock, patch

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.config import settings as env_settings
from app.core.sanitization import _is_tracking_pixel, sanitize_html
from app.core.sync_status import get_sync_status, reset_sync_status
from app.crud.entries import create_entry, get_entries_by_newsletter
from app.crud.feed_cache import (
    _feed_memory_cache,
    compute_feed_etag,
    get_cached_feed,
)
from app.crud.newsletters import (
    create_newsletter,
    get_all_newsletters_for_processing,
)
from app.crud.settings import create_or_update_settings
from app.models.entries import Entry
from app.schemas.entries import EntryCreate
from app.schemas.newsletters import NewsletterCreate, PreviewExtractRequest
from app.schemas.settings import SettingsCreate
from app.services.email_processor import (
    ProcessingInProgressError,
    _prewarm_feed_caches,
    _processing_lock,
    backfill_newsletter_emails,
    process_emails,
    reprocess_newsletter_emails,
    start_background_email_processing,
)


def _configure_settings(
    db: Session,
    *,
    search_folder: str = "INBOX",
    move_to_folder: str | None = "Archive",
    mark_as_read: bool = False,
    auto_add_new_senders: bool = False,
) -> None:
    """Persist IMAP settings for tests."""
    create_or_update_settings(
        db,
        SettingsCreate(
            imap_server="imap.example.com",
            imap_username="reader@example.com",
            imap_password="secret",
            search_folder=search_folder,
            move_to_folder=move_to_folder,
            mark_as_read=mark_as_read,
            auto_add_new_senders=auto_add_new_senders,
        ),
    )


def _make_email_bytes(
    *,
    sender: str,
    subject: str,
    message_id: str,
    html_body: str = "<p>Newsletter body</p>",
    date_header: str = "Mon, 21 Dec 2026 12:00:00 +0000",
) -> bytes:
    """Build a raw MIME email message as bytes."""
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "reader@example.com"
    msg["Subject"] = subject
    msg["Date"] = date_header
    msg["Message-ID"] = message_id
    msg.set_content("Plain fallback")
    msg.add_alternative(html_body, subtype="html")
    return msg.as_bytes()


# ---------------------------------------------------------------------------
# 1. Selective feed cache pre-warming
# ---------------------------------------------------------------------------


def test_prewarm_skips_completely_on_quiet_sync_and_targets_only_changed_newsletters(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Quiet syncs do 0 prewarm work; changed syncs only warm master + affected feeds."""
    monkeypatch.setitem(
        env_settings.__dict__, "app_base_url", "https://feeds.example.com"
    )
    _feed_memory_cache.clear()

    nl_a = create_newsletter(
        db_session,
        NewsletterCreate(name="Alpha", sender_emails=["alpha@example.com"]),
    )
    nl_b = create_newsletter(
        db_session,
        NewsletterCreate(name="Beta", sender_emails=["beta@example.com"]),
    )
    assert nl_a is not None and nl_b is not None

    create_entry(
        db_session,
        EntryCreate(subject="A1", body="<p>A1</p>", message_id="<a1@example.com>"),
        nl_a.id,
    )
    create_entry(
        db_session,
        EntryCreate(subject="B1", body="<p>B1</p>", message_id="<b1@example.com>"),
        nl_b.id,
    )

    # 1) Quiet sync: changed_newsletter_ids=set(), purged_any=False -> 0 work.
    with (
        patch("app.services.email_processor.generate_master_feed") as mock_master,
        patch("app.services.email_processor.generate_feed") as mock_feed,
    ):
        _prewarm_feed_caches(db_session, changed_newsletter_ids=set(), purged_any=False)
    mock_master.assert_not_called()
    mock_feed.assert_not_called()
    assert "master" not in _feed_memory_cache
    assert nl_a.id not in _feed_memory_cache
    assert nl_b.id not in _feed_memory_cache

    # 2) Only nl_a changed -> warms master and nl_a, leaves nl_b untouched.
    with (
        patch(
            "app.services.email_processor.generate_master_feed",
            wraps=__import__(
                "app.services.feed_generator", fromlist=["generate_master_feed"]
            ).generate_master_feed,
        ) as mock_master,
        patch(
            "app.services.email_processor.generate_feed",
            wraps=__import__(
                "app.services.feed_generator", fromlist=["generate_feed"]
            ).generate_feed,
        ) as mock_feed,
    ):
        _prewarm_feed_caches(
            db_session, changed_newsletter_ids={nl_a.id}, purged_any=False
        )
    mock_master.assert_called_once()
    mock_feed.assert_called_once()
    assert mock_feed.call_args.args[1] == nl_a.id
    assert "master" in _feed_memory_cache
    assert nl_a.id in _feed_memory_cache
    assert nl_b.id not in _feed_memory_cache

    # 3) Repeating with same ETag skips regeneration for both master and nl_a.
    with (
        patch("app.services.email_processor.generate_master_feed") as mock_master_2,
        patch("app.services.email_processor.generate_feed") as mock_feed_2,
    ):
        _prewarm_feed_caches(
            db_session, changed_newsletter_ids={nl_a.id}, purged_any=False
        )
    mock_master_2.assert_not_called()
    mock_feed_2.assert_not_called()

    # 4) Default call (changed_newsletter_ids=None) warms any uncached feed (nl_b)
    # while skipping already-warm feeds (master, nl_a).
    with (
        patch("app.services.email_processor.generate_master_feed") as mock_master_3,
        patch(
            "app.services.email_processor.generate_feed",
            wraps=__import__(
                "app.services.feed_generator", fromlist=["generate_feed"]
            ).generate_feed,
        ) as mock_feed_3,
    ):
        _prewarm_feed_caches(db_session)
    mock_master_3.assert_not_called()
    mock_feed_3.assert_called_once()
    assert mock_feed_3.call_args.args[1] == nl_b.id
    assert nl_b.id in _feed_memory_cache


def test_process_emails_prewarms_selectively_and_rebuilds_on_purge(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """process_emails skips prewarm on quiet syncs, warms changed feeds, and warms all on purge."""
    monkeypatch.setitem(
        env_settings.__dict__, "app_base_url", "https://feeds.example.com"
    )
    monkeypatch.setitem(env_settings.__dict__, "feed_retention_days", None)
    _feed_memory_cache.clear()
    reset_sync_status()

    _configure_settings(db_session, search_folder="INBOX", move_to_folder="Archive")
    nl_a = create_newsletter(
        db_session,
        NewsletterCreate(name="Alpha", sender_emails=["alpha@example.com"]),
    )
    nl_b = create_newsletter(
        db_session,
        NewsletterCreate(name="Beta", sender_emails=["beta@example.com"]),
    )
    assert nl_a is not None and nl_b is not None

    # Quiet sync: 0 unseen emails -> 0 feed generations.
    quiet_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    quiet_mail.capabilities = ("IMAP4REV1",)
    quiet_mail.capability.return_value = ("OK", [b"IMAP4REV1"])
    quiet_mail.select.return_value = ("OK", [b"0"])
    quiet_mail.uid.return_value = ("OK", [b""])

    with (
        patch("app.core.imap.imaplib.IMAP4_SSL", return_value=quiet_mail),
        patch("app.services.email_processor.generate_master_feed") as mock_master,
        patch("app.services.email_processor.generate_feed") as mock_feed,
    ):
        process_emails(db_session)
    mock_master.assert_not_called()
    mock_feed.assert_not_called()

    # Active sync with 1 email for nl_a -> only master + nl_a prewarmed.
    msg_a = _make_email_bytes(
        sender="alpha@example.com",
        subject="Alpha Issue",
        message_id="<alpha-sync-1@example.com>",
    )
    active_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    active_mail.capabilities = ("IMAP4REV1", "MOVE")
    active_mail.select.return_value = ("OK", [b"1"])

    def active_uid(command: str, *args: str) -> tuple[str, list[object]]:
        if command == "SEARCH":
            return ("OK", [b"1"])
        if command == "FETCH":
            return ("OK", [(b"1 (UID 1 BODY[])", msg_a)])
        if command in ("MOVE", "STORE"):
            return ("OK", [b""])
        raise AssertionError(f"Unexpected UID command: {command} {args}")

    active_mail.uid.side_effect = active_uid
    with (
        patch("app.core.imap.imaplib.IMAP4_SSL", return_value=active_mail),
        patch(
            "app.services.email_processor.generate_feed",
            wraps=__import__(
                "app.services.feed_generator", fromlist=["generate_feed"]
            ).generate_feed,
        ) as mock_feed_active,
    ):
        process_emails(db_session)
    assert [c.args[1] for c in mock_feed_active.call_args_list] == [nl_a.id]

    # Retention purge with 0 new emails -> purged_any=True warms master + all newsletters.
    old_entry = create_entry(
        db_session,
        EntryCreate(subject="Old B", body="<p>Old</p>", message_id="<old-b@example>"),
        nl_b.id,
    )
    db_session.query(Entry).filter(Entry.id == old_entry.id).update(
        {"received_at": datetime.now(UTC).replace(tzinfo=None) - timedelta(days=45)}
    )
    db_session.commit()
    monkeypatch.setitem(env_settings.__dict__, "feed_retention_days", 7)

    with (
        patch("app.core.imap.imaplib.IMAP4_SSL", return_value=quiet_mail),
        patch(
            "app.services.email_processor.generate_feed",
            wraps=__import__(
                "app.services.feed_generator", fromlist=["generate_feed"]
            ).generate_feed,
        ) as mock_feed_purge,
    ):
        process_emails(db_session)

    warmed_ids = {c.args[1] for c in mock_feed_purge.call_args_list}
    assert warmed_ids == {nl_a.id, nl_b.id}
    assert (
        get_cached_feed(
            db_session,
            nl_b.id,
            compute_feed_etag(nl_b.id, None),
        )
        is not None
    )


# ---------------------------------------------------------------------------
# 2. Single IMAP connection reuse across multiple folders
# ---------------------------------------------------------------------------


def test_process_emails_reuses_single_imap_connection_across_multiple_folders(
    db_session: Session,
) -> None:
    """Multi-folder sync opens one IMAP connection, checks capabilities/archive once, and switches via SELECT."""
    reset_sync_status()
    _configure_settings(
        db_session,
        search_folder="INBOX",
        move_to_folder=None,
        mark_as_read=True,
    )
    nl_inbox = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Inbox NL",
            sender_emails=["inbox@example.com"],
            search_folder="INBOX",
        ),
    )
    nl_tech = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Tech NL",
            sender_emails=["tech@example.com"],
            search_folder="News/Tech",
        ),
    )
    nl_finance = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Finance NL",
            sender_emails=["finance@example.com"],
            search_folder="News/Finance",
        ),
    )
    assert nl_inbox and nl_tech and nl_finance

    folder_messages: dict[str, dict[str, bytes]] = {
        '"INBOX"': {
            "10": _make_email_bytes(
                sender="inbox@example.com",
                subject="Inbox Issue",
                message_id="<inbox-1@example.com>",
            )
        },
        '"News/Tech"': {
            "20": _make_email_bytes(
                sender="tech@example.com",
                subject="Tech Issue",
                message_id="<tech-1@example.com>",
            )
        },
        '"News/Finance"': {
            "30": _make_email_bytes(
                sender="finance@example.com",
                subject="Finance Issue",
                message_id="<finance-1@example.com>",
            )
        },
    }
    selected: dict[str, str] = {"folder": ""}
    expunged_in: list[str] = []

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.capabilities = ("IMAP4REV1", "ID")
    mock_mail.capability.return_value = ("OK", [b"IMAP4REV1 ID"])
    mock_mail.list.return_value = (
        "OK",
        [b'(\\HasNoChildren \\Archive) "/" "Archive"'],
    )

    def fake_select(mailbox: str, readonly: bool = False) -> tuple[str, list[bytes]]:
        assert readonly is False
        selected["folder"] = mailbox
        return ("OK", [b"1"])

    def fake_expunge() -> tuple[str, list[bytes]]:
        expunged_in.append(selected["folder"])
        return ("OK", [b"1"])

    def fake_uid(command: str, *args: str) -> tuple[str, list[object]]:
        msgs = folder_messages[selected["folder"]]
        if command == "SEARCH":
            return ("OK", [" ".join(msgs.keys()).encode("ascii")])
        if command == "FETCH":
            uid = args[0]
            return ("OK", [(f"1 (UID {uid} BODY[])".encode("ascii"), msgs[uid])])
        if command in ("COPY", "STORE"):
            return ("OK", [b""])
        raise AssertionError(f"Unexpected UID command: {command} {args}")

    mock_mail.select.side_effect = fake_select
    mock_mail.expunge.side_effect = fake_expunge
    mock_mail.uid.side_effect = fake_uid

    with (
        patch("app.core.imap.imaplib.IMAP4_SSL", return_value=mock_mail) as mock_cls,
        patch(
            "app.services.email_processor.advertises_move", return_value=False
        ) as mock_move_cap,
    ):
        process_emails(db_session)

    # Single TCP/TLS connection, single login, single capability check, single LIST, single logout.
    assert mock_cls.call_count == 1
    assert mock_mail.login.call_count == 1
    assert mock_move_cap.call_count == 1
    assert mock_mail.list.call_count == 1
    assert mock_mail.logout.call_count == 1

    # All 3 folders selected once each and expunged in place before switching away.
    selected_folders = [c.args[0] for c in mock_mail.select.call_args_list]
    assert len(selected_folders) == 3
    assert set(selected_folders) == {'"INBOX"', '"News/Tech"', '"News/Finance"'}
    assert expunged_in == selected_folders

    assert len(get_entries_by_newsletter(db_session, nl_inbox.id)) == 1
    assert len(get_entries_by_newsletter(db_session, nl_tech.id)) == 1
    assert len(get_entries_by_newsletter(db_session, nl_finance.id)) == 1
    assert get_sync_status().last_status == "success"
    assert get_sync_status().last_emails_processed == 3


def test_process_emails_reconnects_automatically_after_select_or_folder_abort(
    db_session: Session,
) -> None:
    """Automatic reconnect recovers when a reused connection drops on SELECT or mid-folder."""
    reset_sync_status()
    _configure_settings(db_session, search_folder="INBOX", move_to_folder="Archive")
    for idx in (1, 2, 3):
        created = create_newsletter(
            db_session,
            NewsletterCreate(
                name=f"Folder{idx}",
                sender_emails=[f"f{idx}@example.com"],
                search_folder=f"Folder{idx}",
            ),
        )
        assert created is not None

    first_nl, second_nl, third_nl = get_all_newsletters_for_processing(db_session)
    assert first_nl.search_folder and second_nl.search_folder and third_nl.search_folder
    f1, f2, f3 = first_nl.search_folder, second_nl.search_folder, third_nl.search_folder

    msg_1 = _make_email_bytes(
        sender=first_nl.senders[0].email, subject="S1", message_id="<m1@example.com>"
    )
    msg_2 = _make_email_bytes(
        sender=second_nl.senders[0].email, subject="S2", message_id="<m2@example.com>"
    )
    msg_3 = _make_email_bytes(
        sender=third_nl.senders[0].email, subject="S3", message_id="<m3@example.com>"
    )

    # Scenario A: Connection 1 drops on SELECT for f2 -> reconnects cleanly -> f2 & f3 succeed with 0 errors.
    mail_1 = MagicMock(spec=imaplib.IMAP4_SSL)
    mail_1.capabilities = ("IMAP4REV1", "MOVE")
    mail_1.select.side_effect = imaplib.IMAP4.abort("peer closed idle connection")
    mail_1.uid.side_effect = [
        ("OK", [b"1"]),
        ("OK", [(b"1 (UID 1 BODY[])", msg_1)]),
        ("OK", [(b"1 (UID 1 BODY[])", msg_1)]),
        ("OK", [b""]),
    ]

    mail_2 = MagicMock(spec=imaplib.IMAP4_SSL)
    mail_2.capabilities = ("IMAP4REV1", "MOVE")
    mail_2.select.return_value = ("OK", [b"1"])
    mail_2.uid.side_effect = [
        # f2
        ("OK", [b"2"]),
        ("OK", [(b"1 (UID 2 BODY[])", msg_2)]),
        ("OK", [(b"1 (UID 2 BODY[])", msg_2)]),
        ("OK", [b""]),
        # f3 (reusing mail_2)
        ("OK", [b"3"]),
        ("OK", [(b"1 (UID 3 BODY[])", msg_3)]),
        ("OK", [(b"1 (UID 3 BODY[])", msg_3)]),
        ("OK", [b""]),
    ]

    with patch(
        "app.services.email_processor._connect_to_imap_detailed",
        side_effect=[(mail_1, None), (mail_2, None)],
    ) as mock_connect:
        process_emails(db_session)

    assert mock_connect.call_count == 2
    assert mock_connect.call_args_list[0].args[1] == f1
    assert mock_connect.call_args_list[1].args[1] == f2
    mail_1.select.assert_called_once_with(f'"{f2}"', readonly=False)
    mail_1.logout.assert_called_once()
    mail_2.select.assert_called_once_with(f'"{f3}"', readonly=False)
    mail_2.logout.assert_called_once()

    assert len(get_entries_by_newsletter(db_session, first_nl.id)) == 1
    assert len(get_entries_by_newsletter(db_session, second_nl.id)) == 1
    assert len(get_entries_by_newsletter(db_session, third_nl.id)) == 1
    assert get_sync_status().last_status == "success"

    # Scenario B: Mid-folder OSError on f1 closes connection and reconnects for f2.
    msg_2b = _make_email_bytes(
        sender=second_nl.senders[0].email, subject="S2b", message_id="<m2b@example.com>"
    )
    bad_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    bad_mail.capabilities = ("IMAP4REV1", "MOVE")
    bad_mail.uid.side_effect = OSError("network reset mid-search")

    recovered_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    recovered_mail.capabilities = ("IMAP4REV1", "MOVE")
    recovered_mail.select.return_value = ("OK", [b"0"])
    recovered_mail.uid.side_effect = [
        # f2
        ("OK", [b"20"]),
        ("OK", [(b"1 (UID 20 BODY[])", msg_2b)]),
        ("OK", [(b"1 (UID 20 BODY[])", msg_2b)]),
        ("OK", [b""]),
        # f3 (empty)
        ("OK", [b""]),
    ]

    with patch(
        "app.services.email_processor._connect_to_imap_detailed",
        side_effect=[(bad_mail, None), (recovered_mail, None)],
    ) as mock_connect_b:
        process_emails(db_session)

    assert mock_connect_b.call_count == 2
    assert mock_connect_b.call_args_list[0].args[1] == f1
    assert mock_connect_b.call_args_list[1].args[1] == f2
    bad_mail.logout.assert_called_once()
    recovered_mail.logout.assert_called_once()
    assert len(get_entries_by_newsletter(db_session, second_nl.id)) == 2
    status = get_sync_status()
    assert status.last_status == "error"
    assert f"Folder '{f1}'" in (status.last_error or "")


def test_process_emails_handles_non_ok_select_without_dropping_connection(
    db_session: Session,
) -> None:
    """A non-OK SELECT on one folder records an error and reuses the connection for remaining folders."""
    reset_sync_status()
    _configure_settings(db_session, search_folder="INBOX", move_to_folder="Archive")
    for idx in ("A", "B", "C"):
        created = create_newsletter(
            db_session,
            NewsletterCreate(
                name=f"NL_{idx}",
                sender_emails=[f"{idx.lower()}@example.com"],
                search_folder=f"Folder_{idx}",
            ),
        )
        assert created is not None

    first_nl, missing_nl, third_nl = get_all_newsletters_for_processing(db_session)
    assert (
        first_nl.search_folder and missing_nl.search_folder and third_nl.search_folder
    )
    missing_folder = missing_nl.search_folder
    third_folder = third_nl.search_folder

    msg_third = _make_email_bytes(
        sender=third_nl.senders[0].email,
        subject="Third Issue",
        message_id="<c-1@example.com>",
    )

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.capabilities = ("IMAP4REV1", "MOVE")

    def fake_select(mailbox: str, readonly: bool = False) -> tuple[str, list[bytes]]:
        if mailbox == f'"{missing_folder}"':
            return ("NO", [b"Mailbox does not exist"])
        return ("OK", [b"1"])

    mock_mail.select.side_effect = fake_select
    mock_mail.uid.side_effect = [
        # first_nl folder (empty)
        ("OK", [b""]),
        # third_nl folder (1 email)
        ("OK", [b"5"]),
        ("OK", [(b"1 (UID 5 BODY[])", msg_third)]),
        ("OK", [(b"1 (UID 5 BODY[])", msg_third)]),
        ("OK", [b""]),
    ]

    with patch(
        "app.services.email_processor._connect_to_imap_detailed",
        return_value=(mock_mail, None),
    ) as mock_connect:
        process_emails(db_session)

    mock_connect.assert_called_once()
    assert [c.args[0] for c in mock_mail.select.call_args_list] == [
        f'"{missing_folder}"',
        f'"{third_folder}"',
    ]
    mock_mail.logout.assert_called_once()
    assert len(get_entries_by_newsletter(db_session, third_nl.id)) == 1
    status = get_sync_status()
    assert status.last_status == "error"
    assert missing_folder in (status.last_error or "")


# ---------------------------------------------------------------------------
# 3. IMAP sync vs. backfill & reprocess concurrency lock
# ---------------------------------------------------------------------------


def test_backfill_and_reprocess_respect_processing_lock_and_return_409(
    client: TestClient, db_session: Session
) -> None:
    """Active processing lock blocks backfill/reprocess with 409 and always releases on exit."""
    _configure_settings(db_session)
    nl = create_newsletter(
        db_session,
        NewsletterCreate(name="Concurrent NL", sender_emails=["conc@example.com"]),
    )
    assert nl is not None

    # 1) When lock is held (e.g. background sync running), service functions raise ProcessingInProgressError
    #    and HTTP endpoints return 409 Conflict with matching detail.
    assert _processing_lock.acquire(blocking=False)
    try:
        with pytest.raises(
            ProcessingInProgressError, match="Email processing is already in progress."
        ):
            backfill_newsletter_emails(db_session, nl.id)

        with pytest.raises(
            ProcessingInProgressError, match="Email processing is already in progress."
        ):
            reprocess_newsletter_emails(db_session, nl.id)

        resp_bf = client.post(f"/newsletters/{nl.id}/backfill")
        assert resp_bf.status_code == 409
        assert resp_bf.json()["detail"] == "Email processing is already in progress."

        resp_rp = client.post(f"/newsletters/{nl.id}/reprocess")
        assert resp_rp.status_code == 409
        assert resp_rp.json()["detail"] == "Email processing is already in progress."
    finally:
        _processing_lock.release()

    # 2) While backfill holds the lock, sync and reprocess are rejected, and lock releases afterward.
    def during_backfill_connect(*_args: object, **_kwargs: object) -> tuple[None, str]:
        with pytest.raises(ProcessingInProgressError):
            process_emails(db_session)
        with pytest.raises(ProcessingInProgressError):
            start_background_email_processing()
        with pytest.raises(ProcessingInProgressError):
            reprocess_newsletter_emails(db_session, nl.id)
        return None, "simulated connect failure"

    with (
        patch(
            "app.services.email_processor._connect_to_imap_detailed",
            side_effect=during_backfill_connect,
        ),
        pytest.raises(RuntimeError, match="simulated connect failure"),
    ):
        backfill_newsletter_emails(db_session, nl.id)

    # Lock must be released even after RuntimeError / LookupError.
    assert _processing_lock.acquire(blocking=False)
    _processing_lock.release()

    with pytest.raises(LookupError):
        backfill_newsletter_emails(db_session, "does-not-exist")
    assert _processing_lock.acquire(blocking=False)
    _processing_lock.release()

    # 3) While reprocess holds the lock, sync and backfill are rejected, and lock releases afterward.
    def during_reprocess_open(*_args: object, **_kwargs: object) -> MagicMock:
        with pytest.raises(ProcessingInProgressError):
            process_emails(db_session)
        with pytest.raises(ProcessingInProgressError):
            backfill_newsletter_emails(db_session, nl.id)
        raise OSError("simulated open failure")

    with (
        patch(
            "app.services.email_processor.open_imap_connection",
            side_effect=during_reprocess_open,
        ),
        pytest.raises(RuntimeError, match="simulated open failure"),
    ):
        reprocess_newsletter_emails(db_session, nl.id)

    assert _processing_lock.acquire(blocking=False)
    _processing_lock.release()

    with pytest.raises(LookupError):
        reprocess_newsletter_emails(db_session, "does-not-exist")
    assert _processing_lock.acquire(blocking=False)
    _processing_lock.release()


# ---------------------------------------------------------------------------
# 4. CSS tracking-pixel stripping & live cutoff preview
# ---------------------------------------------------------------------------


def test_is_tracking_pixel_and_sanitize_html_strip_css_pixels_and_preserve_legitimate_images() -> (
    None
):
    """Strip inline CSS <=1px tracking pixels (including !important) without harming MJML/real images."""
    raw_html = (
        # Inline CSS tracking pixels -> MUST be stripped.
        '<img src="https://track.example/p1.gif" style="width: 1px; height: 1px" alt="p1">'
        '<img src="https://track.example/p2.gif" style="width:0;height:0" alt="p2">'
        '<img src="https://track.example/p3.gif" style="height: 0px !important; border: 0" alt="p3">'
        '<img src="https://track.example/p4.gif" style="WIDTH: 1PX !IMPORTANT; display: block" alt="p4">'
        '<img src="https://track.example/p5.gif" style="width: 0.5px; height: 20px" alt="p5">'
        '<img src="https://track.example/p6.gif" style="height: .5px" alt="p6">'
        '<img src="https://track.example/p7.gif" style="width: 0em" alt="p7">'
        '<img src="https://track.example/p8.gif" style="width: 1px !important; width: 600px" alt="p8">'
        # Hidden preheader wrapping ONLY a CSS 1x1 pixel -> MUST be stripped.
        '<div style="font-size:0px"><img src="https://track.example/p9.gif" style="width:1px;height:1px"></div>'
        # MJML / legitimate images -> MUST survive!
        '<table><tbody><tr><td style="font-size:0px;padding:0;">'
        '<img src="https://cdn.example/mjml-hero.jpg" '
        'style="border:0;border-width:1px;display:block;outline:none;height:auto;width:100%;font-size:13px;" '
        'width="600" alt="mjml-hero">'
        "</td></tr></tbody></table>"
        '<img src="https://cdn.example/border.png" style="border-width: 1px; min-width: 0; line-height: 1px; max-width: 100%" alt="border">'
        '<img src="https://cdn.example/emoji.png" style="width: 1em; height: 1em" alt="emoji">'
        '<img src="https://cdn.example/small2px.png" style="width: 2px; height: 2px" alt="small2px">'
        '<img src="https://cdn.example/override.png" style="width: 1px; width: 320px" alt="override">'
        '<img src="https://cdn.example/imp-override.png" style="width: 320px !important; width: 1px" alt="imp-override">'
    )
    cleaned = sanitize_html(raw_html)

    assert "track.example" not in cleaned
    for kept in (
        "https://cdn.example/mjml-hero.jpg",
        "https://cdn.example/border.png",
        "https://cdn.example/emoji.png",
        "https://cdn.example/small2px.png",
        "https://cdn.example/override.png",
        "https://cdn.example/imp-override.png",
    ):
        assert kept in cleaned

    # Direct guard check: non-img elements with 1px style are never treated as tracking pixels.
    soup = BeautifulSoup(
        '<div style="width:1px;height:1px">spacer</div>', "html.parser"
    )
    div_tag = soup.find("div")
    assert div_tag is not None
    assert _is_tracking_pixel(div_tag) is False


def test_preview_extract_applies_strip_after_text_after_sanitization_and_validates_bounds(
    client: TestClient,
) -> None:
    """POST /newsletters/preview-extract applies strip_after_text after sanitization and validates max_length."""
    # Schema validation bounds (max_length=200)
    assert PreviewExtractRequest(html="<p>x</p>").strip_after_text is None
    assert (
        len(
            PreviewExtractRequest(
                html="<p>x</p>", strip_after_text="a" * 200
            ).strip_after_text
            or ""
        )
        == 200
    )
    with pytest.raises(ValidationError):
        PreviewExtractRequest(html="<p>x</p>", strip_after_text="a" * 201)

    resp_422 = client.post(
        "/newsletters/preview-extract",
        json={"html": "<p>Hello</p>", "strip_after_text": "x" * 201},
    )
    assert resp_422.status_code == 422

    # Hidden preheader containing the cutoff marker must NOT trigger early cutoff;
    # visible footer after the marker MUST be stripped from both raw_sanitized and extracted.
    sample_html = (
        "<html><body>"
        '<div style="display:none">Forwarded this email? Hidden preview text</div>'
        "<article><h1>Big Newsletter Story</h1>"
        + ("<p>Substantive reporting paragraph that readability preserves.</p>" * 10)
        + "<p>Forwarded this email? Subscribe to get every issue.</p>"
        + "<p>Manage preferences | Unsubscribe</p>"
        + "</article></body></html>"
    )

    resp_cut = client.post(
        "/newsletters/preview-extract",
        json={
            "html": sample_html,
            "strip_after_text": "forwarded this email?",
        },
    )
    assert resp_cut.status_code == 200
    data = resp_cut.json()
    for field in ("raw_sanitized", "extracted"):
        assert "Big Newsletter Story" in data[field]
        assert "Substantive reporting paragraph" in data[field]
        assert "Hidden preview text" not in data[field]
        assert "Forwarded this email?" not in data[field]
        assert "Manage preferences" not in data[field]

    # Blank / whitespace-only strip_after_text leaves footer intact.
    resp_blank = client.post(
        "/newsletters/preview-extract",
        json={"html": sample_html, "strip_after_text": "   "},
    )
    assert resp_blank.status_code == 200
    assert "Forwarded this email?" in resp_blank.json()["raw_sanitized"]

    # Readability exception fallback still applies strip_after_text to both fields.
    with patch(
        "app.routers.newsletters.Document", side_effect=RuntimeError("parse boom")
    ):
        resp_fallback = client.post(
            "/newsletters/preview-extract",
            json={
                "html": "<p>Keep me</p><p>CUT HERE</p><p>Drop me</p>",
                "strip_after_text": "cut here",
            },
        )
    assert resp_fallback.status_code == 200
    fb = resp_fallback.json()
    assert fb["raw_sanitized"] == "<p>Keep me</p>"
    assert fb["extracted"] == "<p>Keep me</p>"
