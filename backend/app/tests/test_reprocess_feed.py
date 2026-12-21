"""Tests for reprocessing a newsletter feed from IMAP."""

import imaplib
from email.message import EmailMessage
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.crud.entries import (
    create_entry,
    get_entries_by_newsletter,
    get_metadata_version,
)
from app.crud.feed_cache import get_cached_feed, set_cached_feed
from app.crud.newsletters import create_newsletter
from app.crud.settings import create_or_update_settings
from app.schemas.entries import EntryCreate
from app.schemas.newsletters import NewsletterCreate
from app.schemas.settings import SettingsCreate
from app.services.email_processor import (
    _FULL_BODY_FETCH_SPEC,
    reprocess_newsletter_emails,
)


def _make_email_bytes(
    *,
    sender: str,
    subject: str,
    message_id: str,
    html_body: str,
    date_header: str = "Sun, 20 Dec 2026 12:00:00 +0000",
    list_id: str | None = None,
    archived_at: str | None = None,
) -> bytes:
    """Build a minimal MIME email as raw bytes."""
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "reader@example.com"
    msg["Subject"] = subject
    msg["Date"] = date_header
    msg["Message-ID"] = message_id
    if list_id:
        msg["List-Id"] = list_id
    if archived_at:
        msg["Archived-At"] = archived_at
    msg.set_content("Plain fallback")
    msg.add_alternative(html_body, subtype="html")
    return msg.as_bytes()


def _configure_imap_settings(
    db: Session,
    *,
    search_folder: str = "INBOX",
    move_to_folder: str | None = "Archive",
) -> None:
    """Persist valid IMAP settings for reprocess tests."""
    create_or_update_settings(
        db,
        SettingsCreate(
            imap_server="imap.example.com",
            imap_username="reader@example.com",
            imap_password="secret",
            search_folder=search_folder,
            move_to_folder=move_to_folder,
        ),
    )


def test_reprocess_scans_search_and_archive_updates_existing_and_ingests_new(
    db_session: Session,
) -> None:
    """Reprocess updates existing entries, ingests new ones, deduplicates folders, and busts caches."""
    _configure_imap_settings(
        db_session, search_folder="INBOX", move_to_folder="Archive"
    )
    nl = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Tech Digest",
            sender_emails=["digest@example.com"],
            tags=["tech"],
            extract_content=False,
        ),
    )
    assert nl is not None

    existing = create_entry(
        db_session,
        EntryCreate(
            subject="Old Subject",
            body="<p>Old stale body</p>",
            message_id="<msg-1@example.com>",
        ),
        nl.id,
        sanitize=False,
    )

    set_cached_feed(db_session, nl.id, '"etag-nl"', b"<feed/>")
    set_cached_feed(db_session, "master", '"etag-master"', b"<feed/>")
    set_cached_feed(db_session, "tag:tech", '"etag-tag"', b"<feed/>")
    version_before = get_metadata_version()

    msg1_bytes = _make_email_bytes(
        sender="digest@example.com",
        subject="Updated Subject",
        message_id="<msg-1@example.com>",
        archived_at="<https://example.com/posts/1?utm_source=email>",
        html_body=(
            '<div style="display:none">Hidden preheader</div>'
            '<p>Fresh body with <a href="https://example.com/a?utm_campaign=x&id=42">link</a></p>'
        ),
    )
    msg2_bytes = _make_email_bytes(
        sender="digest@example.com",
        subject="Missing Issue",
        message_id="<msg-2@example.com>",
        html_body='<p><a href="https://example.com/posts/2">View in browser</a></p><p>Second issue body</p>',
    )

    folder_messages: dict[str, dict[str, bytes]] = {
        '"INBOX"': {"101": msg1_bytes},
        '"Archive"': {"201": msg1_bytes, "202": msg2_bytes},
    }
    selected_folder: dict[str, str] = {"current": ""}

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.capabilities = ("IMAP4REV1",)

    def fake_select(mailbox: str, readonly: bool = False) -> tuple[str, list[bytes]]:
        assert readonly is True
        selected_folder["current"] = mailbox
        return ("OK", [b"1"])

    def fake_uid(command: str, *args: str) -> tuple[str, list[object]]:
        cmd = command.upper()
        msgs = folder_messages[selected_folder["current"]]
        if cmd == "SEARCH":
            uids = " ".join(msgs.keys()).encode("ascii")
            return ("OK", [uids])
        if cmd == "FETCH":
            uid_set, spec = args
            out: list[object] = []
            for uid in uid_set.split(","):
                raw = msgs[uid]
                if spec == _FULL_BODY_FETCH_SPEC:
                    out.append((f"{uid} (UID {uid} BODY[])".encode("ascii"), raw))
                else:
                    header_block = raw.split(b"\r\n\r\n", 1)[0] + b"\r\n\r\n"
                    out.append(
                        (
                            f"{uid} (UID {uid} BODY[HEADER])".encode("ascii"),
                            header_block,
                        )
                    )
            return ("OK", out)
        raise AssertionError(f"Unexpected mutating IMAP UID command: {command} {args}")

    mock_mail.select.side_effect = fake_select
    mock_mail.uid.side_effect = fake_uid

    with patch(
        "app.services.email_processor.open_imap_connection", return_value=mock_mail
    ):
        result = reprocess_newsletter_emails(db_session, nl.id, days=30, limit=25)

    assert result.updated == 1
    assert result.ingested == 1
    assert result.folders_scanned == ["INBOX", "Archive"]
    assert result.checked == 3

    entries = get_entries_by_newsletter(db_session, nl.id)
    by_mid = {entry.message_id: entry for entry in entries}
    assert len(by_mid) == 2

    updated_entry = by_mid["<msg-1@example.com>"]
    assert updated_entry.id == existing.id
    assert updated_entry.subject == "Updated Subject"
    assert updated_entry.url == "https://example.com/posts/1"
    assert "Hidden preheader" not in (updated_entry.body or "")
    assert "utm_campaign" not in (updated_entry.body or "")
    assert "id=42" in (updated_entry.body or "")

    new_entry = by_mid["<msg-2@example.com>"]
    assert new_entry.subject == "Missing Issue"
    assert new_entry.url == "https://example.com/posts/2"
    assert "Second issue body" in (new_entry.body or "")

    assert get_cached_feed(db_session, nl.id, '"etag-nl"') is None
    assert get_cached_feed(db_session, "master", '"etag-master"') is None
    assert get_cached_feed(db_session, "tag:tech", '"etag-tag"') is None
    assert get_metadata_version() != version_before
    mock_mail.expunge.assert_not_called()
    mock_mail.logout.assert_called_once()


def test_reprocess_auto_detects_archive_unless_keep_in_folder(
    db_session: Session,
) -> None:
    """Reprocess auto-detects Archive when move_to_folder is unset unless keep_in_folder is True."""
    _configure_imap_settings(
        db_session, search_folder="INBOX", move_to_folder="Processed"
    )
    nl_keep = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Keep In Inbox",
            sender_emails=["keep@example.com"],
            keep_in_folder=True,
        ),
    )
    assert nl_keep is not None

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.capabilities = ("IMAP4REV1",)
    mock_mail.select.return_value = ("OK", [b"0"])
    mock_mail.uid.return_value = ("OK", [b""])

    with patch(
        "app.services.email_processor.open_imap_connection", return_value=mock_mail
    ):
        result = reprocess_newsletter_emails(db_session, nl_keep.id)

    assert result.folders_scanned == ["INBOX"]
    mock_mail.list.assert_not_called()

    # Now with move_to_folder unset and keep_in_folder=False, auto-detect Archive via LIST
    _configure_imap_settings(db_session, search_folder="INBOX", move_to_folder=None)
    nl_archive = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Archived Feed",
            sender_emails=["arch@example.com"],
            keep_in_folder=False,
        ),
    )
    assert nl_archive is not None

    mock_mail_2 = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail_2.capabilities = ("IMAP4REV1",)
    mock_mail_2.list.return_value = (
        "OK",
        [b'(\\HasNoChildren \\Archive) "/" "[Gmail]/All Mail"'],
    )
    mock_mail_2.select.return_value = ("OK", [b"0"])
    mock_mail_2.uid.return_value = ("OK", [b""])

    with patch(
        "app.services.email_processor.open_imap_connection", return_value=mock_mail_2
    ):
        result_2 = reprocess_newsletter_emails(db_session, nl_archive.id)

    assert result_2.folders_scanned == ["INBOX", "[Gmail]/All Mail"]


def test_reprocess_endpoint_success_and_error_mappings(
    client: TestClient, db_session: Session
) -> None:
    """POST /newsletters/{id}/reprocess maps 200, 404, 400, 422, and 502 cleanly."""
    # 404 for unknown newsletter
    resp_404 = client.post("/newsletters/nonexistent/reprocess")
    assert resp_404.status_code == 404

    nl = create_newsletter(
        db_session,
        NewsletterCreate(name="API Test", sender_emails=["api@example.com"]),
    )
    assert nl is not None

    # 422 for out-of-range bounds
    resp_422 = client.post(
        f"/newsletters/{nl.id}/reprocess", json={"days": 0, "limit": 200}
    )
    assert resp_422.status_code == 422

    # 400 when IMAP is not configured
    resp_400 = client.post(f"/newsletters/{nl.id}/reprocess")
    assert resp_400.status_code == 400

    # 502 on mid-session IMAP abort
    _configure_imap_settings(
        db_session, search_folder="INBOX", move_to_folder="Archive"
    )
    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.capabilities = ("IMAP4REV1",)
    mock_mail.select.return_value = ("OK", [b"1"])
    mock_mail.uid.side_effect = imaplib.IMAP4.abort("connection dropped")

    with patch(
        "app.services.email_processor.open_imap_connection", return_value=mock_mail
    ):
        resp_502 = client.post(
            f"/newsletters/{nl.id}/reprocess", json={"days": 14, "limit": 10}
        )
    assert resp_502.status_code == 502
    assert "IMAP reprocess failed" in resp_502.json()["detail"]

    # 200 on happy path
    mock_mail_ok = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail_ok.capabilities = ("IMAP4REV1",)
    mock_mail_ok.select.return_value = ("OK", [b"0"])
    mock_mail_ok.uid.return_value = ("OK", [b""])

    with patch(
        "app.services.email_processor.open_imap_connection", return_value=mock_mail_ok
    ):
        resp_200 = client.post(
            f"/newsletters/{nl.id}/reprocess", json={"days": 7, "limit": 5}
        )
    assert resp_200.status_code == 200
    assert resp_200.json() == {
        "checked": 0,
        "updated": 0,
        "ingested": 0,
        "folders_scanned": ["INBOX", "Archive"],
    }


def test_reprocess_uses_imap_from_search_and_falls_back_safely(
    db_session: Session,
) -> None:
    """Reprocess pushes exact and *@domain senders into IMAP SEARCH and falls back cleanly."""
    _configure_imap_settings(db_session, search_folder="INBOX", move_to_folder=None)

    # 1) Wildcard *@patreon.com + exact sender issues FROM searches and merges newest-first
    nl_wildcard = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Patreon",
            sender_emails=["*@patreon.com", "bingo@patreon.com"],
            keep_in_folder=True,
        ),
    )
    assert nl_wildcard is not None

    search_queries: list[str] = []
    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.capabilities = ("IMAP4REV1",)
    mock_mail.select.return_value = ("OK", [b"2"])

    def fake_uid(command: str, *args: str) -> tuple[str, list[object]]:
        if command.upper() == "SEARCH":
            search_queries.append(args[0])
            return ("OK", [b""])
        raise AssertionError(f"Unexpected UID command: {command} {args}")

    mock_mail.uid.side_effect = fake_uid
    with patch(
        "app.services.email_processor.open_imap_connection", return_value=mock_mail
    ):
        reprocess_newsletter_emails(db_session, nl_wildcard.id, days=30, limit=25)

    assert len(search_queries) == 2
    assert 'FROM "@patreon.com")' in search_queries[0]
    assert 'FROM "bingo@patreon.com")' in search_queries[1]

    # 2) Server rejecting FROM falls back seamlessly to SINCE-only search
    fallback_queries: list[str] = []
    mock_mail_fb = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail_fb.capabilities = ("IMAP4REV1",)
    mock_mail_fb.select.return_value = ("OK", [b"0"])

    def fake_uid_fallback(command: str, *args: str) -> tuple[str, list[object]]:
        if command.upper() == "SEARCH":
            fallback_queries.append(args[0])
            if "FROM" in args[0]:
                return ("NO", [b"Unsupported FROM"])
            return ("OK", [b""])
        raise AssertionError(f"Unexpected UID command: {command} {args}")

    mock_mail_fb.uid.side_effect = fake_uid_fallback
    with patch(
        "app.services.email_processor.open_imap_connection", return_value=mock_mail_fb
    ):
        res_fb = reprocess_newsletter_emails(
            db_session, nl_wildcard.id, days=30, limit=25
        )
    assert res_fb.folders_scanned == ["INBOX"]
    assert len(fallback_queries) == 2
    assert "FROM" in fallback_queries[0]
    assert "FROM" not in fallback_queries[1]
    assert fallback_queries[1].startswith("(SINCE ")


def test_reprocess_prioritizes_newest_emails_across_inbox_and_archive(
    db_session: Session,
) -> None:
    """Reprocess picks the newest emails globally across INBOX and Archive when limit is reached."""
    _configure_imap_settings(
        db_session, search_folder="INBOX", move_to_folder="Archive"
    )
    nl = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Patreon",
            sender_emails=["bingo@updates.patreon.com"],
            extract_content=False,
        ),
    )
    assert nl is not None

    # Pre-existing blank entry for the newest email (sitting in Archive)
    newest_entry = create_entry(
        db_session,
        EntryCreate(
            subject="Newest Archived Post",
            body="<div><table><tbody><tr></tr></tbody></table></div>",
            message_id="<newest-archive@updates.patreon.com>",
        ),
        nl.id,
        sanitize=False,
    )

    old_inbox_1 = _make_email_bytes(
        sender="bingo@updates.patreon.com",
        subject="Old Inbox 1",
        message_id="<old-1@updates.patreon.com>",
        date_header="Mon, 14 Dec 2026 05:00:00 +0000",
        html_body="<p>Old inbox body 1</p>",
    )
    old_inbox_2 = _make_email_bytes(
        sender="bingo@updates.patreon.com",
        subject="Old Inbox 2",
        message_id="<old-2@updates.patreon.com>",
        date_header="Thu, 17 Dec 2026 05:00:00 +0000",
        html_body="<p>Old inbox body 2</p>",
    )
    newest_archive = _make_email_bytes(
        sender="bingo@updates.patreon.com",
        subject="Newest Archived Post",
        message_id="<newest-archive@updates.patreon.com>",
        date_header="Mon, 21 Dec 2026 05:06:14 +0000",
        html_body='<td style="font-size:0px"><div style="font-size:16px">Restored Patreon body</div></td>',
    )

    folder_messages: dict[str, dict[str, bytes]] = {
        '"INBOX"': {"101": old_inbox_1, "102": old_inbox_2},
        '"Archive"': {"201": newest_archive},
    }
    selected_folder: dict[str, str] = {"current": ""}

    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.capabilities = ("IMAP4REV1",)

    def fake_select(mailbox: str, readonly: bool = False) -> tuple[str, list[bytes]]:
        assert readonly is True
        selected_folder["current"] = mailbox
        return ("OK", [b"1"])

    def fake_uid(command: str, *args: str) -> tuple[str, list[object]]:
        cmd = command.upper()
        msgs = folder_messages[selected_folder["current"]]
        if cmd == "SEARCH":
            return ("OK", [" ".join(msgs.keys()).encode("ascii")])
        if cmd == "FETCH":
            uid_set, spec = args
            out: list[object] = []
            for uid in uid_set.split(","):
                raw = msgs[uid]
                if spec == _FULL_BODY_FETCH_SPEC:
                    out.append((f"{uid} (UID {uid} BODY[])".encode("ascii"), raw))
                else:
                    header_block = raw.split(b"\r\n\r\n", 1)[0] + b"\r\n\r\n"
                    out.append(
                        (
                            f"{uid} (UID {uid} BODY[HEADER])".encode("ascii"),
                            header_block,
                        )
                    )
            return ("OK", out)
        raise AssertionError(f"Unexpected UID command: {command} {args}")

    mock_mail.select.side_effect = fake_select
    mock_mail.uid.side_effect = fake_uid

    # limit=2 with 2 older emails in INBOX and 1 newer email in Archive:
    # MUST update the newest email from Archive + ingest Old Inbox 2 (Dec 17), skipping Old Inbox 1 (Dec 14).
    with patch(
        "app.services.email_processor.open_imap_connection", return_value=mock_mail
    ):
        result = reprocess_newsletter_emails(db_session, nl.id, days=30, limit=2)

    assert result.folders_scanned == ["INBOX", "Archive"]
    assert result.updated == 1
    assert result.ingested == 1

    entries = {e.message_id: e for e in get_entries_by_newsletter(db_session, nl.id)}
    assert set(entries.keys()) == {
        "<newest-archive@updates.patreon.com>",
        "<old-2@updates.patreon.com>",
    }
    assert entries["<newest-archive@updates.patreon.com>"].id == newest_entry.id
    assert "Restored Patreon body" in (
        entries["<newest-archive@updates.patreon.com>"].body or ""
    )
