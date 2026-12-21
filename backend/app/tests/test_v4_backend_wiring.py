import base64
import imaplib
from collections.abc import Callable
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.sync_status import reset_sync_status
from app.crud.entries import create_entry, get_entries_by_newsletter
from app.crud.newsletters import create_newsletter, delete_newsletter, get_newsletters
from app.crud.settings import create_or_update_settings
from app.main import app, lifespan
from app.schemas.entries import EntryCreate
from app.schemas.newsletters import NewsletterCreate
from app.schemas.settings import Settings, SettingsCreate
from app.services.email_processor import (
    _decode_part_bytes,
    _get_email_body,
    _prepare_entry_body,
    _synthetic_message_id,
    backfill_newsletter_emails,
    process_emails,
    reextract_newsletter_entries,
    reprocess_newsletter_emails,
)

# Minimal valid PNG header + IHDR chunk bytes so magic-byte verification passes.
_VALID_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR"
    b"\x00\x00\x00\x02\x00\x00\x00\x02\x08\x02\x00\x00\x00\xfd\xd4\x9as"
)


def _make_settings(
    db_session: Session,
    *,
    move_to_folder: str | None = "Archive",
    search_folder: str = "INBOX",
    mark_as_read: bool = False,
    auto_add_new_senders: bool = False,
) -> Settings:
    """Persist baseline IMAP settings for integration tests."""
    return create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.example.com",
            imap_username="reader@example.com",
            imap_password="secret-password",
            search_folder=search_folder,
            move_to_folder=move_to_folder,
            mark_as_read=mark_as_read,
            auto_add_new_senders=auto_add_new_senders,
        ),
    )


def _build_multipart_email(
    *,
    sender: str,
    subject: str,
    html_parts: list[str],
    message_id: str | None = "<msg-1@example.com>",
    date: str = "Sun, 20 Dec 2026 12:00:00 +0000",
    inline_png_cid: str | None = None,
) -> bytes:
    """Build a raw RFC 2822 MIME message with one or more HTML parts and optional CID PNG."""
    msg = MIMEMultipart("related")
    msg["From"] = sender
    msg["Subject"] = subject
    msg["Date"] = date
    if message_id is not None:
        msg["Message-ID"] = message_id

    for html_part in html_parts:
        msg.attach(MIMEText(html_part, "html", "utf-8"))

    if inline_png_cid is not None:
        image_part = MIMEImage(_VALID_PNG_BYTES, _subtype="png")
        image_part.add_header("Content-ID", f"<{inline_png_cid}>")
        image_part.add_header("Content-Disposition", "inline", filename="chart.png")
        msg.attach(image_part)

    return msg.as_bytes()


def _uid_dispatcher(
    *,
    search_uids: bytes,
    messages: dict[bytes, bytes],
) -> Callable[..., tuple[str, list[object]]]:
    """Return a mock IMAP4.uid handler serving SEARCH, FETCH, STORE, COPY, and MOVE."""

    def _uid(command: str, *args: str) -> tuple[str, list[object]]:
        if command == "SEARCH":
            return ("OK", [search_uids])
        if command == "FETCH":
            seq_set, _spec = args
            uids = [token.encode("ascii") for token in seq_set.split(",") if token]
            response_items: list[object] = []
            for uid in uids:
                payload = messages.get(uid)
                if payload is not None:
                    meta = b"1 (UID " + uid + b" BODY[])"
                    response_items.append((meta, payload))
            if not response_items:
                return ("NO", [])
            return ("OK", response_items)
        if command in ("STORE", "COPY", "MOVE"):
            return ("OK", [b""])
        raise AssertionError(f"Unexpected UID command: {command!r} {args!r}")

    return _uid


def test_decode_part_bytes_fallbacks_never_produce_empty_body() -> None:
    """Decode unknown, non-text, and invalid byte charsets safely via UTF-8/Latin-1."""
    # Declared valid charset.
    assert _decode_part_bytes("café".encode("iso-8859-1"), "iso-8859-1") == "café"

    # Unknown charset with valid UTF-8 payload falls back to strict UTF-8.
    utf8_payload = "<p>Hello — café 🚀</p>".encode("utf-8")
    assert _decode_part_bytes(utf8_payload, "x-nonexistent-charset") == (
        "<p>Hello — café 🚀</p>"
    )

    # Unknown charset with Latin-1 bytes invalid in UTF-8 falls back to Latin-1.
    latin1_payload = b"<p>Caf\xe9 au lait</p>"
    assert _decode_part_bytes(latin1_payload, "x-nonexistent-charset") == (
        "<p>Café au lait</p>"
    )

    # Non-text codec name (LookupError on bytes.decode) falls back safely.
    assert _decode_part_bytes(b"<p>Still decoded</p>", "base64") == (
        "<p>Still decoded</p>"
    )


def test_get_email_body_unknown_charset_multiple_html_parts_and_inline_cid_png() -> (
    None
):
    """Join multiple HTML parts, decode unknown charsets, skip attachments, and inline CID PNGs."""
    msg = MIMEMultipart("related")
    msg["From"] = "News <news@example.com>"
    msg["Subject"] = "Multipart CID Issue"

    part_one = MIMEText("", "html")
    part_one.set_payload(b"<p>First section caf\xe9</p>")
    part_one.replace_header("Content-Type", 'text/html; charset="x-unknown-999"')
    msg.attach(part_one)

    part_two = MIMEText(
        '<p>Second section <img src="cid:hero-chart@example.com" alt="Chart" width="120" height="80"></p>',
        "html",
        "utf-8",
    )
    msg.attach(part_two)

    attached_html = MIMEText("<p>Attachment should be ignored</p>", "html", "utf-8")
    attached_html.add_header("Content-Disposition", "attachment", filename="extra.html")
    msg.attach(attached_html)

    cid_image = MIMEImage(_VALID_PNG_BYTES, _subtype="png")
    cid_image.add_header("Content-ID", "<hero-chart@example.com>")
    cid_image.add_header("Content-Disposition", "inline", filename="chart.png")
    msg.attach(cid_image)

    body = _get_email_body(msg)
    expected_data_uri = (
        f"data:image/png;base64,{base64.b64encode(_VALID_PNG_BYTES).decode('ascii')}"
    )

    assert "First section café" in body
    assert "Second section" in body
    assert "Attachment should be ignored" not in body
    assert expected_data_uri in body
    assert "cid:hero-chart@example.com" not in body


def test_get_email_body_joins_multiple_plain_text_parts_when_no_html() -> None:
    """Combine multiple non-attachment text/plain parts when no HTML part is present."""
    msg = MIMEMultipart("mixed")
    msg.attach(MIMEText("First paragraph", "plain", "utf-8"))

    second_plain = MIMEText("", "plain")
    second_plain.set_payload(b"Second paragraph caf\xe9")
    second_plain.replace_header("Content-Type", 'text/plain; charset="unknown-8bit"')
    msg.attach(second_plain)

    body = _get_email_body(msg)
    assert "First paragraph" in body
    assert "Second paragraph café" in body


def test_strip_after_text_ignores_hidden_preheader_and_cuts_visible_footer(
    db_session: Session,
) -> None:
    """Apply strip_after_marker after sanitization so hidden preheaders do not trigger early cutoff."""
    nl = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Morning Brief",
            sender_emails=["brief@example.com"],
            extract_content=False,
            strip_after_text="Forwarded this email?",
        ),
    )
    assert nl is not None

    raw_html = (
        "<html><body>"
        '<div style="display:none">Forwarded this email? Preview snippet</div>'
        "<article><h1>Big Headline</h1>"
        "<p>Important article body that must survive intact.</p>"
        "</article>"
        "<hr>"
        "<p>Forwarded this email? Subscribe here to get future issues.</p>"
        "<p>Manage preferences | Unsubscribe</p>"
        "</body></html>"
    )

    prepared = _prepare_entry_body(raw_html, nl, "Issue #1", "brief@example.com")
    assert "Big Headline" in prepared
    assert "Important article body that must survive intact." in prepared
    assert "Forwarded this email?" not in prepared
    assert "Manage preferences" not in prepared


def test_reextract_newsletter_entries_applies_strip_after_text(
    db_session: Session,
) -> None:
    """Re-extracting stored entries also truncates content at newsletter.strip_after_text."""
    nl = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Deep Read",
            sender_emails=["deep@example.com"],
            extract_content=True,
            strip_after_text="Thanks for reading",
        ),
    )
    assert nl is not None

    stored_html = (
        "<article><h1>Deep Read Issue</h1>"
        + ("<p>Substantive analysis paragraph for readability retention.</p>" * 12)
        + "<p>Thanks for reading our newsletter. Share with a friend!</p>"
        + "</article>"
    )
    entry = create_entry(
        db_session,
        EntryCreate(
            subject="Deep Read Issue",
            body=stored_html,
            message_id="<deep-1@example.com>",
        ),
        nl.id,
        sanitize=False,
    )
    assert entry is not None

    result = reextract_newsletter_entries(db_session, nl.id)
    assert result.processed == 1
    assert result.updated == 1
    assert result.failed == 0

    refreshed_entries = get_entries_by_newsletter(db_session, nl.id)
    assert len(refreshed_entries) == 1
    assert "Substantive analysis paragraph" in refreshed_entries[0].body
    assert "Thanks for reading" not in refreshed_entries[0].body
    assert "Share with a friend" not in refreshed_entries[0].body


def test_ingest_backfill_and_reprocess_strip_prefix_strip_footer_and_inline_cid(
    db_session: Session,
) -> None:
    """Verify strip_subject_prefix, strip_after_text, subject_filter, synthetic ID, and CID PNG across all 3 paths."""
    _make_settings(db_session, move_to_folder="Archive")
    nl = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Weekly Tech",
            sender_emails=["tech@example.com"],
            subject_filter="[Weekly Tech]",
            subject_strip_prefix="[Weekly Tech]",
            strip_after_text="Forwarded this email?",
            extract_content=False,
            keep_in_folder=True,
        ),
    )
    assert nl is not None

    expected_data_uri = (
        f"data:image/png;base64,{base64.b64encode(_VALID_PNG_BYTES).decode('ascii')}"
    )
    html_part = (
        '<div style="display:none">Forwarded this email?</div>'
        "<p>Main story content</p>"
        '<p><img src="cid:diagram@example.com" alt="Diagram" width="200" height="100"></p>'
        "<p>Forwarded this email? Sign up now!</p>"
    )

    # 1) Regular ingest via process_emails (with NO Message-ID so synthetic ID is checked)
    raw_subject_ingest = "[Weekly Tech]: Building Fast Feeds"
    ingest_date = "Sun, 20 Dec 2026 12:00:00 +0000"
    ingest_bytes = _build_multipart_email(
        sender="Weekly Tech <tech@example.com>",
        subject=raw_subject_ingest,
        html_parts=[html_part],
        message_id=None,
        date=ingest_date,
        inline_png_cid="diagram@example.com",
    )

    mock_mail_ingest = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail_ingest.capabilities = (b"IMAP4REV1",)
    mock_mail_ingest.uid.side_effect = _uid_dispatcher(
        search_uids=b"10",
        messages={b"10": ingest_bytes},
    )

    with patch(
        "app.services.email_processor._connect_to_imap_detailed",
        return_value=(mock_mail_ingest, None),
    ):
        process_emails(db_session)

    entries_after_ingest = get_entries_by_newsletter(db_session, nl.id)
    assert len(entries_after_ingest) == 1
    ingested_entry = entries_after_ingest[0]
    assert ingested_entry.subject == "Building Fast Feeds"
    assert ingested_entry.message_id == _synthetic_message_id(
        "tech@example.com", ingest_date, raw_subject_ingest
    )
    assert "Main story content" in ingested_entry.body
    assert "Forwarded this email?" not in ingested_entry.body
    assert expected_data_uri in ingested_entry.body

    # 2) Backfill path via backfill_newsletter_emails
    backfill_bytes = _build_multipart_email(
        sender="Weekly Tech <tech@example.com>",
        subject="[Weekly Tech] - Backfilled Edition",
        html_parts=[html_part],
        message_id="<backfill-1@example.com>",
        date="Sat, 19 Dec 2026 12:00:00 +0000",
        inline_png_cid="diagram@example.com",
    )
    mock_mail_backfill = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail_backfill.uid.side_effect = _uid_dispatcher(
        search_uids=b"20",
        messages={b"20": backfill_bytes},
    )

    with patch(
        "app.services.email_processor._connect_to_imap_detailed",
        return_value=(mock_mail_backfill, None),
    ):
        backfill_resp = backfill_newsletter_emails(db_session, nl.id, days=7, limit=10)

    assert backfill_resp.ingested == 1
    entries_by_mid = {
        e.message_id: e for e in get_entries_by_newsletter(db_session, nl.id)
    }
    backfilled = entries_by_mid["<backfill-1@example.com>"]
    assert backfilled.subject == "Backfilled Edition"
    assert "Main story content" in backfilled.body
    assert "Forwarded this email?" not in backfilled.body
    assert expected_data_uri in backfilled.body

    # 3) Reprocess path via reprocess_newsletter_emails (updates existing + ingests new)
    # Seed an existing entry with an unstripped subject & raw footer to verify update.
    backfilled.subject = "[Weekly Tech] - Old Unstripped Title"
    backfilled.body = "<p>Old body with Forwarded this email? footer</p>"
    db_session.commit()

    reprocess_new_bytes = _build_multipart_email(
        sender="Weekly Tech <tech@example.com>",
        subject="[Weekly Tech] | Reprocessed New Issue",
        html_parts=[html_part],
        message_id="<reprocess-new@example.com>",
        date="Fri, 18 Dec 2026 12:00:00 +0000",
        inline_png_cid="diagram@example.com",
    )
    mock_mail_reprocess = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail_reprocess.select.return_value = ("OK", [b"2"])
    mock_mail_reprocess.uid.side_effect = _uid_dispatcher(
        search_uids=b"20 30",
        messages={b"20": backfill_bytes, b"30": reprocess_new_bytes},
    )

    with patch(
        "app.services.email_processor.open_imap_connection",
        return_value=mock_mail_reprocess,
    ):
        reprocess_resp = reprocess_newsletter_emails(
            db_session, nl.id, days=30, limit=25
        )

    assert reprocess_resp.updated == 1
    assert reprocess_resp.ingested == 1

    entries_after_reprocess = {
        e.message_id: e for e in get_entries_by_newsletter(db_session, nl.id)
    }
    updated_entry = entries_after_reprocess["<backfill-1@example.com>"]
    assert updated_entry.subject == "Backfilled Edition"
    assert "Forwarded this email?" not in updated_entry.body
    assert expected_data_uri in updated_entry.body

    new_reprocessed = entries_after_reprocess["<reprocess-new@example.com>"]
    assert new_reprocessed.subject == "Reprocessed New Issue"
    assert "Forwarded this email?" not in new_reprocessed.body
    assert expected_data_uri in new_reprocessed.body


@pytest.mark.anyio
async def test_lifespan_starts_and_stops_imap_idle_watcher() -> None:
    """Lifespan starts IMAP IDLE watcher on startup and stops it on shutdown."""
    mock_scheduler = MagicMock()
    mock_scheduler.running = True
    with (
        patch("app.main.setup_logging"),
        patch("app.main.Base.metadata.create_all"),
        patch("app.main.SessionLocal"),
        patch("app.main.create_initial_settings"),
        patch("app.main.init_metadata_version_from_db"),
        patch("app.main.init_sync_status_from_db"),
        patch("app.main.start_scheduler_with_interval") as mock_start_sched,
        patch("app.main.start_imap_idle_watcher") as mock_start_idle,
        patch("app.main.stop_imap_idle_watcher") as mock_stop_idle,
        patch("app.main.scheduler", mock_scheduler),
    ):
        async with lifespan(app):
            mock_start_sched.assert_called_once()
            mock_start_idle.assert_called_once()
            mock_stop_idle.assert_not_called()
        mock_stop_idle.assert_called_once()
        mock_scheduler.shutdown.assert_called_once_with(wait=True)


def test_imap_status_exposes_imap_idle_active_and_settings_restarts_idle(
    client: TestClient,
) -> None:
    """GET /imap/status includes imap_idle_active and POST /imap/settings restarts IDLE watcher."""
    reset_sync_status()
    with patch("app.routers.imap.is_imap_idle_active", return_value=False):
        resp_inactive = client.get("/imap/status")
    assert resp_inactive.status_code == 200
    assert resp_inactive.json()["imap_idle_active"] is False

    with patch("app.routers.imap.is_imap_idle_active", return_value=True):
        resp_active = client.get("/imap/status")
    assert resp_active.status_code == 200
    assert resp_active.json()["imap_idle_active"] is True

    with (
        patch("app.routers.imap.reschedule_email_job") as mock_reschedule,
        patch("app.routers.imap.restart_imap_idle_watcher") as mock_restart_idle,
    ):
        update_resp = client.post(
            "/imap/settings",
            json={
                "imap_server": "imap.example.com",
                "imap_username": "reader@example.com",
                "imap_password": "secret-password",
                "search_folder": "INBOX",
                "email_check_interval": 15,
                "imap_idle_enabled": True,
            },
        )
    assert update_resp.status_code == 200
    assert update_resp.json()["imap_idle_enabled"] is True
    mock_reschedule.assert_called_once_with(15)
    mock_restart_idle.assert_called_once()


def test_newsletters_export_and_import_round_trip_v4_fields(
    client: TestClient,
    db_session: Session,
) -> None:
    """Export and import round-trip icon_url, strip_after_text, and subject_strip_prefix."""
    created = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Curated Weekly",
            slug="curated-weekly",
            sender_emails=["curated@example.com"],
            icon_url="https://cdn.example.com/icons/curated.png",
            strip_after_text="Forwarded this email?",
            subject_strip_prefix="[Curated Weekly]",
        ),
    )
    assert created is not None

    export_resp = client.get("/newsletters/export")
    assert export_resp.status_code == 200
    exported_items = export_resp.json()["newsletters"]
    assert len(exported_items) == 1
    item = exported_items[0]
    assert item["icon_url"] == "https://cdn.example.com/icons/curated.png"
    assert item["strip_after_text"] == "Forwarded this email?"
    assert item["subject_strip_prefix"] == "[Curated Weekly]"

    # Delete the newsletter, then re-import the exported payload and verify parity.
    assert delete_newsletter(db_session, created.id) is not None
    assert get_newsletters(db_session) == []

    import_resp = client.post(
        "/newsletters/import",
        json={"newsletters": exported_items, "skip_existing": True},
    )
    assert import_resp.status_code == 200
    assert import_resp.json() == {"created": 1, "skipped": 0, "errors": []}

    reimported = get_newsletters(db_session)
    assert len(reimported) == 1
    assert reimported[0].icon_url == "https://cdn.example.com/icons/curated.png"
    assert reimported[0].strip_after_text == "Forwarded this email?"
    assert reimported[0].subject_strip_prefix == "[Curated Weekly]"
