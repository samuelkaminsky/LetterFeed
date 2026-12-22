import imaplib
from datetime import UTC, datetime, timedelta
from email.header import Header
from email.message import Message
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings as env_settings
from app.crud.entries import (
    create_entry,
    get_entries_by_newsletter,
    get_metadata_version,
)
from app.crud.feed_cache import (
    compute_feed_etag,
    get_cached_feed,
    set_cached_feed,
)
from app.crud.newsletters import SlugConflictError, create_newsletter, get_newsletters
from app.crud.settings import create_or_update_settings
from app.main import app, lifespan
from app.schemas.entries import EntryCreate
from app.schemas.newsletters import NewsletterCreate
from app.schemas.settings import Settings, SettingsCreate
from app.services.email_processor import (
    _DISCOVER_HEADER_FETCH_SPEC,
    _DISCOVER_MAX_SCAN,
    _process_single_email_with_count,
    backfill_newsletter_emails,
    discover_inbox_senders,
    process_emails,
    reextract_newsletter_entries,
)


def _make_settings(db_session: Session, **overrides) -> Settings:
    data = {
        "imap_server": "imap.example.com",
        "imap_username": "reader@example.com",
        "imap_password": "secret-password",
        "search_folder": "INBOX",
        "move_to_folder": None,
        "mark_as_read": False,
        "auto_add_new_senders": False,
    }
    data.update(overrides)
    return create_or_update_settings(db_session, SettingsCreate(**data))


def _build_raw_email(
    *,
    sender: str,
    subject: str = "Weekly Issue",
    message_id: str | None = "<msg-1@example.com>",
    date: str | None = "Sun, 20 Dec 2026 12:00:00 +0000",
    html_body: str = "<html><body><p>Hello world</p></body></html>",
    headers: dict[str, str] | None = None,
) -> bytes:
    msg = Message()
    msg["From"] = sender
    msg["Subject"] = subject
    if message_id is not None:
        msg["Message-ID"] = message_id
    if date is not None:
        msg["Date"] = date
    if headers:
        for key, value in headers.items():
            msg[key] = value
    msg.set_type("text/html")
    msg.set_payload(html_body, "utf-8")
    return msg.as_bytes()


def _uid_dispatcher(
    *,
    search_uids: bytes,
    messages: dict[bytes, bytes],
    search_status: str = "OK",
    omit_from_batch: set[bytes] | None = None,
):
    omit = omit_from_batch or set()

    def _uid(command: str, *args: str):
        if command == "SEARCH":
            return (search_status, [search_uids])
        if command == "FETCH":
            seq_set, _spec = args
            uids = [token.encode("ascii") for token in seq_set.split(",") if token]
            response_items: list[tuple[bytes, bytes]] = []
            for uid in uids:
                if len(uids) > 1 and uid in omit:
                    continue
                payload = messages.get(uid)
                if payload is not None:
                    meta = b"1 (UID " + uid + b" BODY[HEADER])"
                    response_items.append((meta, payload))
            if not response_items:
                return ("NO", [])
            return ("OK", response_items)
        if command in ("STORE", "COPY", "MOVE"):
            return ("OK", [b""])
        raise AssertionError(f"Unexpected UID command: {command!r} {args!r}")

    return _uid


@pytest.mark.anyio
async def test_lifespan_shuts_down_scheduler_with_wait_true():
    mock_scheduler = MagicMock()
    mock_scheduler.running = True
    with (
        patch("app.main.setup_logging"),
        patch("app.main.Base.metadata.create_all"),
        patch("app.main.SessionLocal"),
        patch("app.main.create_initial_settings"),
        patch("app.main.init_metadata_version_from_db"),
        patch("app.main.init_sync_status_from_db"),
        patch("app.main.start_scheduler_with_interval"),
        patch("app.main.scheduler", mock_scheduler),
    ):
        async with lifespan(app):
            pass
    mock_scheduler.shutdown.assert_called_once_with(wait=True)


def test_canonical_url_captured_before_readability_in_sync_and_backfill(
    db_session: Session,
):
    settings = _make_settings(db_session, move_to_folder="Archive")
    nl = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Deep Dive",
            sender_emails=["deep@example.com"],
            extract_content=True,
        ),
    )
    assert nl is not None

    raw_html = (
        "<html><body>"
        '<div class="header"><a href="https://deep.example.com/issue-42?utm_source=email">'
        "View in browser</a></div>"
        "<article><h1>Deep Dive #42</h1>"
        + ("<p>Substantive newsletter analysis paragraph. </p>" * 20)
        + "</article></body></html>"
    )
    msg_bytes = _build_raw_email(
        sender="Deep Dive <deep@example.com>",
        subject="Issue 42",
        message_id="<issue-42@deep.example.com>",
        html_body=raw_html,
    )
    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.uid.side_effect = _uid_dispatcher(
        search_uids=b"1", messages={b"1": msg_bytes}
    )

    _process_single_email_with_count(
        "1",
        mock_mail,
        db_session,
        {"deep@example.com": [nl]},
        settings,
        supports_move=True,
    )

    entries = get_entries_by_newsletter(db_session, nl.id)
    assert len(entries) == 1
    assert entries[0].url == "https://deep.example.com/issue-42"

    # Also test backfill with Archived-At header taking precedence over body link.
    backfill_bytes = _build_raw_email(
        sender="Deep Dive <deep@example.com>",
        subject="Issue 43",
        message_id="<issue-43@deep.example.com>",
        html_body=raw_html,
        headers={
            "Archived-At": "<https://archive.deep.example.com/43?fbclid=xyz>",
        },
    )
    backfill_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    backfill_mail.uid.side_effect = _uid_dispatcher(
        search_uids=b"2", messages={b"2": backfill_bytes}
    )

    with patch(
        "app.services.email_processor._connect_to_imap_detailed",
        return_value=(backfill_mail, None),
    ) as mock_connect:
        resp = backfill_newsletter_emails(db_session, nl.id, days=7, limit=10)

    mock_connect.assert_called_once()
    assert mock_connect.call_args.kwargs.get("readonly") is True
    assert resp.ingested == 1

    all_entries = get_entries_by_newsletter(db_session, nl.id)
    by_mid = {entry.message_id: entry for entry in all_entries}
    assert (
        by_mid["<issue-43@deep.example.com>"].url
        == "https://archive.deep.example.com/43"
    )


def test_per_newsletter_mark_as_read_overrides(db_session: Session):
    raw_msg = _build_raw_email(
        sender="news@example.com", message_id="<mar-1@example.com>"
    )

    # Case 1: global False, single newsletter True -> marks \Seen
    settings_false = _make_settings(
        db_session, mark_as_read=False, move_to_folder="Archive"
    )
    nl_true = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Mark True",
            sender_emails=["news@example.com"],
            mark_as_read=True,
        ),
    )
    assert nl_true is not None
    mail_1 = MagicMock(spec=imaplib.IMAP4_SSL)
    mail_1.uid.side_effect = _uid_dispatcher(search_uids=b"1", messages={b"1": raw_msg})
    _process_single_email_with_count(
        "1",
        mail_1,
        db_session,
        {"news@example.com": [nl_true]},
        settings_false,
        supports_move=True,
    )
    assert ("STORE", "1", "+FLAGS", "\\Seen") in [
        c.args for c in mail_1.uid.call_args_list
    ]

    # Case 2: global True, single newsletter False -> leaves unread
    settings_true = _make_settings(
        db_session, mark_as_read=True, move_to_folder="Archive"
    )
    nl_false = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Mark False",
            sender_emails=["news2@example.com"],
            mark_as_read=False,
        ),
    )
    assert nl_false is not None
    raw_msg_2 = _build_raw_email(
        sender="news2@example.com", message_id="<mar-2@example.com>"
    )
    mail_2 = MagicMock(spec=imaplib.IMAP4_SSL)
    mail_2.uid.side_effect = _uid_dispatcher(
        search_uids=b"2", messages={b"2": raw_msg_2}
    )
    _process_single_email_with_count(
        "2",
        mail_2,
        db_session,
        {"news2@example.com": [nl_false]},
        settings_true,
        supports_move=True,
    )
    assert ("STORE", "2", "+FLAGS", "\\Seen") not in [
        c.args for c in mail_2.uid.call_args_list
    ]

    # Case 3: global True, single newsletter None -> inherits global True
    nl_inherit = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Mark Inherit",
            sender_emails=["news3@example.com"],
            mark_as_read=None,
        ),
    )
    assert nl_inherit is not None
    raw_msg_3 = _build_raw_email(
        sender="news3@example.com", message_id="<mar-3@example.com>"
    )
    mail_3 = MagicMock(spec=imaplib.IMAP4_SSL)
    mail_3.uid.side_effect = _uid_dispatcher(
        search_uids=b"3", messages={b"3": raw_msg_3}
    )
    _process_single_email_with_count(
        "3",
        mail_3,
        db_session,
        {"news3@example.com": [nl_inherit]},
        settings_true,
        supports_move=True,
    )
    assert ("STORE", "3", "+FLAGS", "\\Seen") in [
        c.args for c in mail_3.uid.call_args_list
    ]

    # Case 4: multi-newsletter (False + True) with global False -> marks \Seen
    nl_multi_false = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Multi False",
            sender_emails=["multi@example.com"],
            mark_as_read=False,
        ),
    )
    nl_multi_true = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Multi True",
            sender_emails=["multi@example.com"],
            mark_as_read=True,
        ),
    )
    assert nl_multi_false is not None and nl_multi_true is not None
    raw_msg_4 = _build_raw_email(
        sender="multi@example.com", message_id="<mar-4@example.com>"
    )
    mail_4 = MagicMock(spec=imaplib.IMAP4_SSL)
    mail_4.uid.side_effect = _uid_dispatcher(
        search_uids=b"4", messages={b"4": raw_msg_4}
    )
    _process_single_email_with_count(
        "4",
        mail_4,
        db_session,
        {"multi@example.com": [nl_multi_false, nl_multi_true]},
        settings_false,
        supports_move=True,
    )
    assert ("STORE", "4", "+FLAGS", "\\Seen") in [
        c.args for c in mail_4.uid.call_args_list
    ]


def test_keep_in_folder_skips_archive_and_warning_and_detection(
    db_session: Session, caplog
):
    settings = _make_settings(
        db_session,
        move_to_folder=None,
        mark_as_read=False,
        auto_add_new_senders=False,
    )
    nl_keep = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Keep NL",
            sender_emails=["keep@example.com"],
            keep_in_folder=True,
            move_to_folder="ShouldNotMove",
        ),
    )
    nl_normal = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Normal NL",
            sender_emails=["keep@example.com"],
            keep_in_folder=False,
        ),
    )
    assert nl_keep is not None and nl_normal is not None

    raw_msg = _build_raw_email(
        sender="keep@example.com", message_id="<keep-1@example.com>"
    )
    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.uid.side_effect = _uid_dispatcher(
        search_uids=b"10", messages={b"10": raw_msg}
    )

    with caplog.at_level("WARNING"):
        deleted, created = _process_single_email_with_count(
            "10",
            mock_mail,
            db_session,
            {"keep@example.com": [nl_normal, nl_keep]},
            settings,
            detected_archive="Archive",
            supports_move=True,
        )

    assert deleted is False
    assert created == 2
    commands = [c.args[0] for c in mock_mail.uid.call_args_list]
    assert "MOVE" not in commands
    assert "COPY" not in commands
    assert "Could not archive email" not in caplog.text

    # Full process_emails should NOT try to auto-detect Archive when all active
    # newsletters in the folder have keep_in_folder=True.
    nl_normal.keep_in_folder = True
    db_session.commit()

    sync_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    sync_mail.capability.return_value = ("OK", [b"IMAP4REV1 MOVE"])
    sync_mail.uid.side_effect = _uid_dispatcher(search_uids=b"", messages={})

    with (
        patch(
            "app.services.email_processor._connect_to_imap_detailed",
            return_value=(sync_mail, None),
        ),
        patch("app.services.email_processor._find_archive_folder") as mock_find_archive,
        patch("app.services.email_processor._prewarm_feed_caches"),
    ):
        process_emails(db_session)

    mock_find_archive.assert_not_called()


def test_discover_inbox_senders_filters_ranks_decodes_and_caps(db_session: Session):
    _make_settings(db_session, search_folder="INBOX")
    # Active exact, active wildcard, and inactive exact registered newsletters.
    create_newsletter(
        db_session,
        NewsletterCreate(
            name="Registered Exact",
            sender_emails=["existing@example.com"],
            is_active=True,
        ),
    )
    create_newsletter(
        db_session,
        NewsletterCreate(
            name="Registered Wildcard",
            sender_emails=["*@wildcard.org"],
            is_active=True,
        ),
    )
    create_newsletter(
        db_session,
        NewsletterCreate(
            name="Registered Inactive",
            sender_emails=["paused@example.com"],
            is_active=False,
        ),
    )

    encoded_from = f"{Header('Caf\u00e9 Weekly', 'utf-8').encode()} <cafe@news.io>"
    messages: dict[bytes, bytes] = {
        # Should be excluded (exact, wildcard, inactive)
        b"1": _build_raw_email(
            sender="existing@example.com", subject="Skip 1", message_id=None
        ),
        b"2": _build_raw_email(
            sender="alerts@wildcard.org", subject="Skip 2", message_id=None
        ),
        b"3": _build_raw_email(
            sender="PAUSED@example.com", subject="Skip 3", message_id=None
        ),
        # Unregistered newsletter candidate with List-Id & List-Unsubscribe (count=2)
        b"4": _build_raw_email(
            sender="cafe@news.io",
            subject="Old Cafe",
            message_id=None,
            date="Mon, 14 Dec 2026 09:00:00 +0000",
            headers={"List-Id": "Cafe List <cafe.news.io>"},
        ),
        b"5": _build_raw_email(
            sender=encoded_from,
            subject=Header("New Caf\u00e9 Issue", "utf-8").encode(),
            message_id=None,
            date="Fri, 18 Dec 2026 09:00:00 +0000",
            headers={
                "List-Unsubscribe": "<mailto:unsub@news.io>",
            },
        ),
        # Unregistered regular sender with higher count (count=3) but NO list headers
        b"6": _build_raw_email(
            sender="Friend <friend@personal.io>",
            subject="Hi 1",
            message_id=None,
            date="Wed, 16 Dec 2026 08:00:00 +0000",
        ),
        b"7": _build_raw_email(
            sender="friend@personal.io",
            subject="Hi 2",
            message_id=None,
            date="Thu, 17 Dec 2026 08:00:00 +0000",
        ),
        b"8": _build_raw_email(
            sender="Friend <friend@personal.io>",
            subject="Hi 3",
            message_id=None,
            date="invalid-date-header",
        ),
        # Unregistered newsletter with only List-Id (count=1)
        b"9": _build_raw_email(
            sender="digest@tech.dev",
            subject="Digest #1",
            message_id=None,
            date="Sat, 19 Dec 2026 12:00:00 +0000",
            headers={"List-Id": "<digest.tech.dev>"},
        ),
    }
    search_uids = b" ".join(str(i).encode("ascii") for i in range(1, 10))
    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.uid.side_effect = _uid_dispatcher(
        search_uids=search_uids,
        messages=messages,
        # Force single-fetch fallback for UID 5
        omit_from_batch={b"5"},
    )

    with patch(
        "app.services.email_processor._connect_to_imap_detailed",
        return_value=(mock_mail, None),
    ) as mock_connect:
        result = discover_inbox_senders(db_session, days=30, folder="Reading", limit=10)

    mock_connect.assert_called_once()
    assert mock_connect.call_args.args[1] == "Reading"
    assert mock_connect.call_args.kwargs.get("readonly") is True
    assert result.folder == "Reading"
    assert result.scanned_messages == 9
    # Verify _DISCOVER_HEADER_FETCH_SPEC was used
    fetch_specs = [
        call_obj.args[2]
        for call_obj in mock_mail.uid.call_args_list
        if call_obj.args[0] == "FETCH"
    ]
    assert fetch_specs
    assert all(spec == _DISCOVER_HEADER_FETCH_SPEC for spec in fetch_specs)

    # Ranking: newsletter candidates (cafe count=2, digest count=1) come before friend (count=3)
    assert [c.email for c in result.candidates] == [
        "cafe@news.io",
        "digest@tech.dev",
        "friend@personal.io",
    ]
    cafe = result.candidates[0]
    assert cafe.name == "Caf\u00e9 Weekly"
    assert cafe.count == 2
    assert cafe.latest_subject == "New Caf\u00e9 Issue"
    assert cafe.list_id == "cafe.news.io"
    assert cafe.has_unsubscribe is True
    assert cafe.latest_date == datetime(2026, 12, 18, 9, 0, 0)

    digest = result.candidates[1]
    assert digest.list_id == "digest.tech.dev"
    assert digest.has_unsubscribe is False

    friend = result.candidates[2]
    assert friend.count == 3
    assert friend.name == "Friend"
    assert friend.latest_subject == "Hi 2"
    assert friend.latest_date == datetime(2026, 12, 17, 8, 0, 0)

    # Test scan cap of _DISCOVER_MAX_SCAN (250 newest UIDs) and limit slicing.
    many_uids = [str(i).encode("ascii") for i in range(1, _DISCOVER_MAX_SCAN + 25)]
    many_messages = {
        uid: _build_raw_email(
            sender=f"s{uid.decode()}@bulk.example",
            subject="Bulk",
            message_id=None,
        )
        for uid in many_uids
    }
    cap_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    cap_mail.uid.side_effect = _uid_dispatcher(
        search_uids=b" ".join(many_uids), messages=many_messages
    )
    with patch(
        "app.services.email_processor._connect_to_imap_detailed",
        return_value=(cap_mail, None),
    ):
        capped = discover_inbox_senders(db_session, days=30, limit=5)

    assert capped.folder == "INBOX"
    assert capped.scanned_messages == _DISCOVER_MAX_SCAN
    assert len(capped.candidates) == 5
    mock_mail.logout.assert_called_once()
    cap_mail.logout.assert_called_once()


def test_discover_endpoint_status_codes_and_validation(client: TestClient, db_session):
    # Unconfigured IMAP -> 400
    resp_400 = client.get("/imap/discover")
    assert resp_400.status_code == 400

    # Validation bounds
    assert client.get("/imap/discover?days=0").status_code == 422
    assert client.get("/imap/discover?days=91").status_code == 422
    assert client.get("/imap/discover?limit=0").status_code == 422
    assert client.get("/imap/discover?limit=101").status_code == 422

    _make_settings(db_session)

    # Connect error -> 502
    with patch(
        "app.services.email_processor._connect_to_imap_detailed",
        return_value=(None, "Connection refused"),
    ):
        resp_502_conn = client.get("/imap/discover")
    assert resp_502_conn.status_code == 502
    assert "Connection refused" in resp_502_conn.json()["detail"]

    # IMAP search error -> 502 and connection still closed
    bad_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    bad_mail.uid.side_effect = imaplib.IMAP4.error("SEARCH failed")
    with patch(
        "app.services.email_processor._connect_to_imap_detailed",
        return_value=(bad_mail, None),
    ):
        resp_502_imap = client.get("/imap/discover")
    assert resp_502_imap.status_code == 502
    bad_mail.logout.assert_called_once()

    # Happy path UTC ISO-8601 serialization
    ok_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    ok_mail.uid.side_effect = _uid_dispatcher(
        search_uids=b"1",
        messages={
            b"1": _build_raw_email(
                sender="Writer <writer@sub.example>",
                subject="Hello",
                message_id=None,
                date="Sun, 20 Dec 2026 07:00:00 -0500",
                headers={"List-Unsubscribe": "<https://sub.example/unsub>"},
            )
        },
    )
    with patch(
        "app.services.email_processor._connect_to_imap_detailed",
        return_value=(ok_mail, None),
    ):
        resp_ok = client.get("/imap/discover?days=14&limit=5")
    assert resp_ok.status_code == 200
    body = resp_ok.json()
    assert body["scanned_messages"] == 1
    assert body["candidates"][0]["latest_date"] == "2026-12-20T12:00:00+00:00"
    assert body["candidates"][0]["has_unsubscribe"] is True


def test_imap_stats_endpoint_file_wal_empty_and_non_file(
    client: TestClient, db_session: Session, tmp_path: Path
):
    # Empty DB with :memory: URL -> database_size_bytes is None
    mem_settings = env_settings.model_copy(
        update={"database_url": "sqlite:///:memory:"}
    )
    with patch("app.routers.imap.settings", mem_settings):
        empty_resp = client.get("/imap/stats")
    assert empty_resp.status_code == 200
    assert empty_resp.json() == {
        "database_size_bytes": None,
        "total_newsletters": 0,
        "active_newsletters": 0,
        "paused_newsletters": 0,
        "total_entries": 0,
        "oldest_entry_at": None,
        "newest_entry_at": None,
        "feed_retention_days": env_settings.feed_retention_days,
    }

    # Non-SQLite URL -> database_size_bytes is None
    pg_settings = env_settings.model_copy(
        update={"database_url": "postgresql://u:p@host/db"}
    )
    with patch("app.routers.imap.settings", pg_settings):
        assert client.get("/imap/stats").json()["database_size_bytes"] is None

    # File DB + WAL file
    db_file = tmp_path / "stats.db"
    wal_file = tmp_path / "stats.db-wal"
    db_file.write_bytes(b"a" * 4096)
    wal_file.write_bytes(b"b" * 1024)
    file_settings = env_settings.model_copy(
        update={"database_url": f"sqlite:///{db_file}"}
    )

    nl_active = create_newsletter(
        db_session,
        NewsletterCreate(name="Active NL", sender_emails=["a@example.com"]),
    )
    create_newsletter(
        db_session,
        NewsletterCreate(
            name="Paused NL", sender_emails=["p@example.com"], is_active=False
        ),
    )
    assert nl_active is not None
    t1 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    t2 = datetime(2026, 12, 19, 18, 30, 0, tzinfo=UTC)
    create_entry(
        db_session,
        EntryCreate(subject="Old", body="<p>1</p>", message_id="<s1>", received_at=t1),
        nl_active.id,
    )
    create_entry(
        db_session,
        EntryCreate(subject="New", body="<p>2</p>", message_id="<s2>", received_at=t2),
        nl_active.id,
    )

    with patch("app.routers.imap.settings", file_settings):
        stats = client.get("/imap/stats").json()
    assert stats["database_size_bytes"] == 5120
    assert stats["total_newsletters"] == 2
    assert stats["active_newsletters"] == 1
    assert stats["paused_newsletters"] == 1
    assert stats["total_entries"] == 2
    assert stats["oldest_entry_at"] == "2026-12-10T12:00:00+00:00"
    assert stats["newest_entry_at"] == "2026-12-19T18:30:00+00:00"


def test_export_and_import_newsletters_round_trip_and_isolation(
    client: TestClient, db_session: Session
):
    _make_settings(db_session, imap_password="super-secret-value")
    nl = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Tech Digest",
            slug="tech-digest",
            sender_emails=["digest@example.com", "alt@example.com"],
            search_folder="Newsletters",
            move_to_folder="Archive",
            is_active=False,
            extract_content=True,
            tags=["tech", "ai"],
            subject_filter="Weekly*",
            list_id_filter="digest.example.com",
            mark_as_read=True,
            keep_in_folder=True,
        ),
    )
    assert nl is not None
    create_entry(
        db_session,
        EntryCreate(
            subject="Issue 1",
            body="<p>Secret entry content</p>",
            message_id="<e1@example.com>",
            received_at=datetime.now(UTC) - timedelta(days=1),
        ),
        nl.id,
    )

    export_resp = client.get("/newsletters/export")
    assert export_resp.status_code == 200
    payload = export_resp.json()
    assert payload["version"] == 1
    assert payload["exported_at"].endswith("+00:00")
    assert len(payload["newsletters"]) == 1
    exported_item = payload["newsletters"][0]
    assert "id" not in exported_item
    assert "entries" not in exported_item
    assert "entries_count" not in exported_item
    assert "super-secret-value" not in export_resp.text
    assert exported_item == {
        "name": "Tech Digest",
        "slug": "tech-digest",
        "sender_emails": ["digest@example.com", "alt@example.com"],
        "search_folder": "Newsletters",
        "move_to_folder": "Archive",
        "is_active": False,
        "extract_content": True,
        "tags": ["tech", "ai"],
        "subject_filter": "Weekly*",
        "list_id_filter": "digest.example.com",
        "mark_as_read": True,
        "keep_in_folder": True,
        "icon_url": None,
        "strip_before_text": None,
        "strip_after_text": None,
        "subject_strip_prefix": None,
    }

    # Import into fresh state (skip duplicates & test error isolation)
    dup_slug = dict(exported_item, sender_emails=["other@example.com"])
    dup_sender_subset = dict(
        exported_item, name="Subset", slug="subset", sender_emails=["ALT@EXAMPLE.COM"]
    )
    brand_new = {
        "name": "Design Notes",
        "slug": "design-notes",
        "sender_emails": ["notes@design.io"],
        "tags": ["design"],
        "mark_as_read": False,
        "keep_in_folder": False,
    }
    dup_in_batch = dict(brand_new, name="Design Notes Copy")

    import_resp = client.post(
        "/newsletters/import",
        json={
            "newsletters": [
                exported_item,
                dup_slug,
                dup_sender_subset,
                brand_new,
                dup_in_batch,
            ],
            "skip_existing": True,
        },
    )
    assert import_resp.status_code == 200
    assert import_resp.json() == {"created": 1, "skipped": 4, "errors": []}

    # skip_existing=False reports slug conflict without failing valid siblings
    another_new = {
        "name": "Science Brief",
        "slug": "science-brief",
        "sender_emails": ["brief@science.io"],
    }
    import_conflict = client.post(
        "/newsletters/import",
        json={
            "newsletters": [exported_item, another_new],
            "skip_existing": False,
        },
    )
    assert import_conflict.status_code == 200
    conflict_body = import_conflict.json()
    assert conflict_body["created"] == 1
    assert conflict_body["skipped"] == 0
    assert len(conflict_body["errors"]) == 1
    assert "tech-digest" in conflict_body["errors"][0]

    # Simulate IntegrityError / SlugConflictError on one item; other items succeed
    failing_item = {
        "name": "Boom NL",
        "slug": "boom-nl",
        "sender_emails": ["boom@example.com"],
    }
    good_item = {
        "name": "Survivor NL",
        "slug": "survivor-nl",
        "sender_emails": ["survivor@example.com"],
    }
    real_create = create_newsletter

    def _flaky_create(db, newsletter):
        if newsletter.name == "Boom NL":
            raise IntegrityError("stmt", "params", Exception("boom"))
        if newsletter.name == "Slug Boom":
            raise SlugConflictError("slug boom")
        return real_create(db, newsletter)

    with patch("app.routers.newsletters.create_newsletter", side_effect=_flaky_create):
        err_resp = client.post(
            "/newsletters/import",
            json={
                "newsletters": [
                    failing_item,
                    {
                        "name": "Slug Boom",
                        "slug": "slug-boom",
                        "sender_emails": ["slugboom@example.com"],
                    },
                    good_item,
                ],
                "skip_existing": True,
            },
        )
    assert err_resp.status_code == 200
    err_body = err_resp.json()
    assert err_body["created"] == 1
    assert err_body["skipped"] == 0
    assert len(err_body["errors"]) == 2
    all_names = {nl_row.name for nl_row in get_newsletters(db_session)}
    assert "Survivor NL" in all_names


def test_reextract_entries_endpoint_updates_invalidates_caches_and_isolates_errors(
    client: TestClient, db_session: Session
):
    assert client.post("/newsletters/nonexistent/reextract-entries").status_code == 404

    nl = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Long Reads",
            slug="long-reads",
            sender_emails=["reads@example.com"],
            tags=["Reading", "Tech"],
        ),
    )
    assert nl is not None

    dirty_html = (
        "<html><body><nav>Home | About | Unsubscribe</nav>"
        "<article><h1>Big Story</h1>"
        + ("<p>Meaningful journalism paragraph with details and context.</p>" * 12)
        + "</article><footer>Copyright 2026</footer></body></html>"
    )
    e_dirty = create_entry(
        db_session,
        EntryCreate(
            subject="Dirty",
            body=dirty_html,
            message_id="<re-1>",
            received_at=datetime(2026, 12, 19, 10, 0, 0, tzinfo=UTC),
        ),
        nl.id,
        sanitize=False,
    )
    create_entry(
        db_session,
        EntryCreate(
            subject="Empty",
            body="   ",
            message_id="<re-2>",
            received_at=datetime(2026, 12, 18, 10, 0, 0, tzinfo=UTC),
        ),
        nl.id,
        sanitize=False,
    )
    e_fail = create_entry(
        db_session,
        EntryCreate(
            subject="Fail",
            body="<p>Trigger error</p>",
            message_id="<re-3>",
            received_at=datetime(2026, 12, 17, 10, 0, 0, tzinfo=UTC),
        ),
        nl.id,
        sanitize=False,
    )

    # Seed feed caches (newsletter, master, and both tags) before re-extraction.
    for key in (nl.id, "master", "tag:reading", "tag:tech"):
        etag = compute_feed_etag(key, datetime(2026, 12, 19, 10, 0, 0))
        set_cached_feed(db_session, key, etag, "<feed/>")
    old_meta = get_metadata_version()

    from app.services import email_processor as ep_mod

    real_extract = ep_mod._extract_and_clean_html

    def _flaky_extract(raw_html: str) -> dict[str, str]:
        if "Trigger error" in raw_html:
            raise ValueError("lxml failed")
        return real_extract(raw_html)

    with patch(
        "app.services.email_processor._extract_and_clean_html",
        side_effect=_flaky_extract,
    ):
        resp = client.post(f"/newsletters/{nl.slug}/reextract-entries")

    assert resp.status_code == 200
    assert resp.json() == {"processed": 3, "updated": 1, "failed": 1}

    db_session.expire_all()
    refreshed = {e.id: e for e in get_entries_by_newsletter(db_session, nl.id)}
    assert refreshed[e_dirty.id].body != dirty_html
    assert "Meaningful journalism" in refreshed[e_dirty.id].body
    assert refreshed[e_fail.id].body == "<p>Trigger error</p>"

    assert get_metadata_version() != old_meta
    for key in (nl.id, "master", "tag:reading", "tag:tech"):
        etag = compute_feed_etag(key, datetime(2026, 12, 19, 10, 0, 0))
        assert get_cached_feed(db_session, key, etag) is None

    # No-op run when updated == 0 should leave metadata version untouched.
    meta_after = get_metadata_version()
    with patch(
        "app.services.email_processor._extract_and_clean_html",
        side_effect=lambda raw_html: {"title": "T", "body": raw_html},
    ):
        noop = reextract_newsletter_entries(db_session, nl.id)
    assert noop.processed == 3
    assert noop.updated == 0
    assert noop.failed == 0
    assert get_metadata_version() == meta_after


def test_database_stats_missing_sqlite_file_returns_none_size(
    client: TestClient, tmp_path: Path
):
    missing = tmp_path / "missing.db"
    missing_settings = env_settings.model_copy(
        update={"database_url": f"sqlite:///{missing}"}
    )
    with patch("app.routers.imap.settings", missing_settings):
        resp = client.get("/imap/stats")
    assert resp.status_code == 200
    assert resp.json()["database_size_bytes"] is None
