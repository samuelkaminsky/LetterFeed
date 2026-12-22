"""Integration tests for R6 backend wiring: FTS5 search, async jobs, strip_before, unsubscribe, webhooks."""

import imaplib
import json
import threading
import time
from email.message import EmailMessage
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import settings as app_settings
from app.core.newsletter_jobs import get_newsletter_job
from app.crud.entries import create_entry, get_entries_by_newsletter
from app.crud.newsletters import create_newsletter, get_newsletter_by_identifier
from app.crud.settings import create_or_update_settings
from app.schemas.entries import EntryCreate
from app.schemas.newsletters import NewsletterCreate
from app.schemas.settings import SettingsCreate
from app.services import (
    email_content,
    email_processor,
    imap_client,
    imap_discovery,
    imap_reprocess,
)


def _configure_imap(
    db_session: Session,
    *,
    auto_add_new_senders: bool = False,
    move_to_folder: str | None = "Archive",
) -> None:
    """Persist baseline IMAP settings for integration tests."""
    create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.example.com",
            imap_username="reader@example.com",
            imap_password="secret",
            search_folder="INBOX",
            move_to_folder=move_to_folder,
            mark_as_read=False,
            auto_add_new_senders=auto_add_new_senders,
        ),
    )


def _build_email_bytes(
    *,
    sender: str,
    subject: str,
    message_id: str,
    html_body: str,
    date_header: str = "Sun, 20 Dec 2026 12:00:00 +0000",
    list_unsubscribe: str | None = None,
) -> bytes:
    """Build a minimal HTML MIME email with optional List-Unsubscribe header."""
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "reader@example.com"
    msg["Subject"] = subject
    msg["Date"] = date_header
    msg["Message-ID"] = message_id
    if list_unsubscribe:
        msg["List-Unsubscribe"] = list_unsubscribe
    msg.set_content(html_body, subtype="html")
    return msg.as_bytes()


def _make_folder_imap_mock(
    folders: dict[str, dict[bytes, bytes]],
    *,
    on_fetch: threading.Event | None = None,
    release_fetch: threading.Event | None = None,
) -> MagicMock:
    """Create a mock IMAP client supporting multi-folder SELECT and UID SEARCH/FETCH."""
    mock_mail = MagicMock(spec=imaplib.IMAP4_SSL)
    mock_mail.capabilities = (b"IMAP4REV1",)
    current_folder = {"name": "INBOX"}

    def _select(mailbox: str, readonly: bool = False):
        folder_name = mailbox.strip('"')
        if folder_name not in folders:
            return ("NO", [b"No such mailbox"])
        current_folder["name"] = folder_name
        return ("OK", [str(len(folders[folder_name])).encode("ascii")])

    def _uid(command: str, *args: str):
        folder_msgs = folders.get(current_folder["name"], {})
        if command == "SEARCH":
            uids = b" ".join(folder_msgs.keys())
            return ("OK", [uids])
        if command == "FETCH":
            seq_set = args[0]
            spec = args[1] if len(args) > 1 else ""
            if on_fetch is not None and "BODY.PEEK[]" in spec:
                on_fetch.set()
            if release_fetch is not None and "BODY.PEEK[]" in spec:
                release_fetch.wait(timeout=5)
            requested = [token.encode("ascii") for token in seq_set.split(",") if token]
            response_items: list[tuple[bytes, bytes]] = []
            for uid in requested:
                raw = folder_msgs.get(uid)
                if raw is None:
                    continue
                if "HEADER.FIELDS" in spec:
                    raw_headers = raw.split(b"\r\n\r\n", 1)[0] + b"\r\n\r\n"
                    if b"\r\n\r\n" not in raw:
                        raw_headers = raw.split(b"\n\n", 1)[0] + b"\n\n"
                    response_items.append(
                        (
                            b"1 (UID " + uid + b" BODY[HEADER.FIELDS] {100})",
                            raw_headers,
                        )
                    )
                else:
                    response_items.append((b"1 (UID " + uid + b" BODY[] {100})", raw))
            if not response_items:
                return ("NO", [])
            return ("OK", response_items)
        if command in ("COPY", "MOVE", "STORE"):
            return ("OK", [b""])
        raise AssertionError(f"Unexpected UID command: {command!r} {args!r}")

    mock_mail.select.side_effect = _select
    mock_mail.uid.side_effect = _uid
    mock_mail.list.return_value = ("OK", [b'(\\HasNoChildren \\Archive) "/" "Archive"'])
    return mock_mail


def _wait_for_job_terminal(
    client: TestClient, job_id: str, timeout: float = 5.0
) -> dict:
    """Poll GET /newsletters/jobs/{job_id} until completed or failed."""
    deadline = time.monotonic() + timeout
    last_payload: dict = {}
    while time.monotonic() < deadline:
        resp = client.get(f"/newsletters/jobs/{job_id}")
        assert resp.status_code == 200
        last_payload = resp.json()
        if last_payload["status"] in ("completed", "failed"):
            return last_payload
        time.sleep(0.02)
    raise AssertionError(f"Job {job_id} did not finish in time: {last_payload}")


def test_decomposed_service_modules_share_lock_and_exports() -> None:
    """Verify Wave 2 module decomposition preserves shared lock and public helpers."""
    assert email_processor._processing_lock is imap_client._processing_lock
    assert email_processor._processing_lock is imap_reprocess._processing_lock
    assert (
        email_processor.ProcessingInProgressError
        is imap_client.ProcessingInProgressError
    )
    assert callable(imap_client._search_newsletter_uids_since)
    assert callable(email_content._prepare_entry_body)
    assert callable(imap_discovery.discover_inbox_senders)
    assert callable(imap_reprocess.start_background_backfill)
    assert callable(imap_reprocess.start_background_reprocess)


def test_entries_search_endpoint_via_testclient(
    client: TestClient, db_session: Session
) -> None:
    """Test GET /entries/search end-to-end including FTS5 triggers, filtering, and pagination."""
    nl_tech = create_newsletter(
        db_session,
        NewsletterCreate(name="Tech Weekly", sender_emails=["tech@example.com"]),
    )
    nl_food = create_newsletter(
        db_session,
        NewsletterCreate(name="Food Notes", sender_emails=["food@example.com"]),
    )
    assert nl_tech is not None and nl_food is not None

    create_entry(
        db_session,
        EntryCreate(
            subject="SQLite FTS5 Search Deep Dive",
            body="<p>Building fast full-text indexes for newsletters.</p>",
            message_id="<search-1@example.com>",
        ),
        nl_tech.id,
    )
    create_entry(
        db_session,
        EntryCreate(
            subject="Weekly Roundup",
            body="<p>A brief note mentioning sqlite performance.</p>",
            message_id="<search-2@example.com>",
        ),
        nl_tech.id,
    )
    create_entry(
        db_session,
        EntryCreate(
            subject="Sourdough Guide",
            body="<p>Fermentation tips with zero database talk.</p>",
            message_id="<search-3@example.com>",
        ),
        nl_food.id,
    )

    resp = client.get("/entries/search", params={"q": "sqlite"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["query"] == "sqlite"
    assert data["total"] == 2
    assert len(data["results"]) == 2
    # Subject hit ranks ahead of body-only hit.
    assert data["results"][0]["subject"] == "SQLite FTS5 Search Deep Dive"
    assert data["results"][0]["newsletter_name"] == "Tech Weekly"

    # Pagination works cleanly.
    paged = client.get(
        "/entries/search",
        params={"q": "sqlite", "limit": 1, "offset": 1},
    )
    assert paged.status_code == 200
    assert paged.json()["total"] == 2
    assert len(paged.json()["results"]) == 1
    assert paged.json()["results"][0]["subject"] == "Weekly Roundup"

    # Newsletter filter scopes results.
    filtered = client.get(
        "/entries/search",
        params={"q": "sqlite", "newsletter_id": nl_food.id},
    )
    assert filtered.status_code == 200
    assert filtered.json()["total"] == 0
    assert filtered.json()["results"] == []

    # Whitespace-only query returns empty results cleanly.
    blank = client.get("/entries/search", params={"q": "   "})
    assert blank.status_code == 200
    assert blank.json()["total"] == 0
    assert blank.json()["results"] == []

    # Creating an entry through the API updates FTS5 via triggers immediately.
    post_resp = client.post(
        f"/newsletters/{nl_food.id}/entries",
        json={
            "subject": "Matcha Tart Recipe",
            "body": "<p>Whisk ceremonial matcha smoothly.</p>",
            "message_id": "<matcha-1@example.com>",
        },
    )
    assert post_resp.status_code == 200
    created_entry_id = post_resp.json()["id"]
    matcha_resp = client.get("/entries/search", params={"q": "matcha"})
    assert matcha_resp.status_code == 200
    assert matcha_resp.json()["total"] == 1
    assert matcha_resp.json()["results"][0]["subject"] == "Matcha Tart Recipe"

    # Deleting the entry removes it from the FTS5 index via trigger.
    del_resp = client.delete(f"/newsletters/{nl_food.id}/entries/{created_entry_id}")
    assert del_resp.status_code == 200
    assert client.get("/entries/search", params={"q": "matcha"}).json()["total"] == 0


def test_async_backfill_polling_conflict_and_preconditions(
    client: TestClient, db_session: Session
) -> None:
    """Verify async backfill 202 lifecycle, progress polling, 409 conflict, and validation."""
    nl = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Async Backfill NL",
            slug="async-bf",
            sender_emails=["bf@example.com"],
        ),
    )
    assert nl is not None

    # Unknown job ID returns 404 (not swallowed by /newsletters/{newsletter_id}).
    assert client.get("/newsletters/jobs/doesnotexist").status_code == 404
    # Unknown newsletter latest job returns 404; valid newsletter with no jobs returns null.
    assert client.get("/newsletters/missing-id/jobs/latest").status_code == 404
    latest_empty = client.get(f"/newsletters/{nl.slug}/jobs/latest")
    assert latest_empty.status_code == 200
    assert latest_empty.json() is None

    # Preconditions: unknown newsletter -> 404, unconfigured IMAP -> 400 (before lock).
    assert client.post("/newsletters/does-not-exist/backfill/async").status_code == 404
    assert client.post(f"/newsletters/{nl.id}/backfill/async").status_code == 400
    assert not email_processor._processing_lock.locked()

    _configure_imap(db_session)

    # Even while lock is held, unknown newsletter still validates as 404 before 409.
    assert email_processor._processing_lock.acquire(blocking=False)
    try:
        assert (
            client.post("/newsletters/does-not-exist/backfill/async").status_code == 404
        )
        conflict_resp = client.post(f"/newsletters/{nl.id}/backfill/async")
        assert conflict_resp.status_code == 409
    finally:
        email_processor._processing_lock.release()

    # Run a real async backfill with synchronization to observe 202 -> running -> 409 -> completed.
    raw_email = _build_email_bytes(
        sender="BF <bf@example.com>",
        subject="Backfilled Async Issue",
        message_id="<async-bf-1@example.com>",
        html_body="<p>Hello from async backfill</p>",
        list_unsubscribe="<https://example.com/unsub?utm_source=email>",
    )
    fetch_started = threading.Event()
    allow_finish = threading.Event()
    mock_mail = _make_folder_imap_mock(
        {"INBOX": {b"10": raw_email}},
        on_fetch=fetch_started,
        release_fetch=allow_finish,
    )

    with patch(
        "app.services.email_processor._connect_to_imap_detailed",
        return_value=(mock_mail, None),
    ):
        start_resp = client.post(
            f"/newsletters/{nl.slug}/backfill/async",
            json={"days": 7, "limit": 5},
        )
        assert start_resp.status_code == 202
        job = start_resp.json()
        assert job["kind"] == "backfill"
        assert job["newsletter_id"] == nl.id
        assert job["status"] == "running"

        assert fetch_started.wait(timeout=5.0)
        # Concurrent async request while job is running returns 409 Conflict.
        assert client.post(f"/newsletters/{nl.id}/backfill/async").status_code == 409
        assert client.post(f"/newsletters/{nl.id}/reprocess/async").status_code == 409

        allow_finish.set()
        final_job = _wait_for_job_terminal(client, job["job_id"])

    assert final_job["status"] == "completed"
    assert final_job["checked"] == 1
    assert final_job["ingested"] == 1
    assert final_job["skipped_existing"] == 0
    assert final_job["folders_scanned"] == ["INBOX"]
    assert final_job["current_folder"] is None
    assert final_job["finished_at"] is not None
    assert not email_processor._processing_lock.locked()

    latest_resp = client.get(
        f"/newsletters/{nl.slug}/jobs/latest", params={"kind": "backfill"}
    )
    assert latest_resp.status_code == 200
    assert latest_resp.json()["job_id"] == job["job_id"]
    assert (
        client.get(
            f"/newsletters/{nl.slug}/jobs/latest", params={"kind": "reprocess"}
        ).json()
        is None
    )

    db_session.expire_all()
    entries = get_entries_by_newsletter(db_session, nl.id)
    assert len(entries) == 1
    assert entries[0].subject == "Backfilled Async Issue"
    refreshed_nl = get_newsletter_by_identifier(db_session, nl.id)
    assert refreshed_nl is not None
    assert refreshed_nl.unsubscribe_url == "https://example.com/unsub"


def test_async_reprocess_progress_and_failure_releases_lock(
    client: TestClient, db_session: Session
) -> None:
    """Verify async reprocess updates entries across folders and releases lock on failure."""
    _configure_imap(db_session, move_to_folder="Archive")
    nl = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Async Reprocess NL",
            slug="async-reproc",
            sender_emails=["reproc@example.com"],
            strip_before_text="Main Story",
            strip_after_text="Footer Cut",
        ),
    )
    assert nl is not None

    create_entry(
        db_session,
        EntryCreate(
            subject="Old Title",
            body="<p>Old body</p>",
            message_id="<reproc-1@example.com>",
        ),
        nl.id,
    )

    updated_raw = _build_email_bytes(
        sender="Reproc <reproc@example.com>",
        subject="Updated Reprocess Title",
        message_id="<reproc-1@example.com>",
        date_header="Sun, 20 Dec 2026 12:00:00 +0000",
        html_body=(
            "<p>Top promo banner</p>"
            "<h2>Main Story</h2>"
            "<p>Fresh article content</p>"
            "<p>Footer Cut</p>"
            "<p>Legal boilerplate</p>"
        ),
        list_unsubscribe="<https://example.com/unsub-newest>",
    )
    new_raw = _build_email_bytes(
        sender="Reproc <reproc@example.com>",
        subject="Archived Missing Issue",
        message_id="<reproc-2@example.com>",
        date_header="Sat, 19 Dec 2026 12:00:00 +0000",
        html_body="<p>Header noise</p><p>Main Story archive body</p><p>Footer Cut</p>",
        list_unsubscribe="<https://example.com/unsub-older>",
    )
    mock_mail = _make_folder_imap_mock(
        {"INBOX": {b"10": updated_raw}, "Archive": {b"20": new_raw}}
    )

    with patch(
        "app.services.email_processor.open_imap_connection",
        return_value=mock_mail,
    ):
        resp = client.post(
            f"/newsletters/{nl.slug}/reprocess/async",
            json={"days": 30, "limit": 10},
        )
        assert resp.status_code == 202
        job = resp.json()
        assert job["kind"] == "reprocess"
        final_job = _wait_for_job_terminal(client, job["job_id"])

    assert final_job["status"] == "completed"
    assert final_job["checked"] == 2
    assert final_job["updated"] == 1
    assert final_job["ingested"] == 1
    assert final_job["folders_scanned"] == ["INBOX", "Archive"]
    assert not email_processor._processing_lock.locked()

    db_session.expire_all()
    by_mid = {e.message_id: e for e in get_entries_by_newsletter(db_session, nl.id)}
    assert "Top promo banner" not in by_mid["<reproc-1@example.com>"].body
    assert "Main Story" in by_mid["<reproc-1@example.com>"].body
    assert "Fresh article content" in by_mid["<reproc-1@example.com>"].body
    assert "Legal boilerplate" not in by_mid["<reproc-1@example.com>"].body
    assert "Header noise" not in by_mid["<reproc-2@example.com>"].body
    assert "Main Story archive body" in by_mid["<reproc-2@example.com>"].body

    refreshed_nl = get_newsletter_by_identifier(db_session, nl.id)
    assert refreshed_nl is not None
    # Newer email's unsubscribe URL wins over the older archived email.
    assert refreshed_nl.unsubscribe_url == "https://example.com/unsub-newest"

    # Failure path: IMAP connection failure marks job failed and releases lock.
    with patch(
        "app.services.email_processor.open_imap_connection",
        side_effect=OSError("imap down"),
    ):
        fail_resp = client.post(f"/newsletters/{nl.id}/reprocess/async")
        assert fail_resp.status_code == 202
        failed_job = _wait_for_job_terminal(client, fail_resp.json()["job_id"])

    assert failed_job["status"] == "failed"
    assert failed_job["error"] and "imap down" in failed_job["error"]
    assert failed_job["finished_at"] is not None
    assert not email_processor._processing_lock.locked()
    assert get_newsletter_job(failed_job["job_id"]) is not None


def test_strip_before_text_in_preview_ingest_reextract_and_export(
    client: TestClient, db_session: Session
) -> None:
    """Verify strip_before_text works in preview-extract, ingest, reextract, and export/import."""
    preview_resp = client.post(
        "/newsletters/preview-extract",
        json={
            "html": (
                "<html><body>"
                "<div style='display:none'>Start Here hidden preheader</div>"
                "<p>Sponsored intro</p>"
                "<h2>Start Here</h2>"
                "<p>Real body paragraph with enough words for readability to keep it intact.</p>"
                "<p>End Here</p>"
                "<p>Unsubscribe footer</p>"
                "</body></html>"
            ),
            "strip_before_text": "Start Here",
            "strip_after_text": "End Here",
        },
    )
    assert preview_resp.status_code == 200
    preview = preview_resp.json()
    for field in ("raw_sanitized", "extracted"):
        assert "Sponsored intro" not in preview[field]
        assert "Start Here" in preview[field]
        assert "Real body paragraph" in preview[field]
        assert "Unsubscribe footer" not in preview[field]

    # Create newsletter with strip_before_text and verify export/import round-trip.
    _configure_imap(db_session)
    nl = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Marker NL",
            slug="marker-nl",
            sender_emails=["marker@example.com"],
            strip_before_text="Begin Issue",
            strip_after_text="Thanks for reading",
        ),
    )
    assert nl is not None

    export_resp = client.get("/newsletters/export")
    assert export_resp.status_code == 200
    exported_items = export_resp.json()["newsletters"]
    assert len(exported_items) == 1
    assert exported_items[0]["strip_before_text"] == "Begin Issue"
    assert exported_items[0]["strip_after_text"] == "Thanks for reading"

    # Ingest via process_emails applies strip_before_text and captures unsubscribe_url.
    raw_msg = _build_email_bytes(
        sender="Marker <marker@example.com>",
        subject="Issue #1",
        message_id="<marker-1@example.com>",
        html_body=(
            "<p>Preamble ad</p>"
            "<h1>Begin Issue</h1>"
            "<p>Core newsletter content</p>"
            "<p>Thanks for reading</p>"
            "<p>Trailing promo</p>"
        ),
        list_unsubscribe="<mailto:unsub@example.com>, <https://marker.example.com/unsub?utm_medium=email>",
    )
    mock_mail = _make_folder_imap_mock({"INBOX": {b"1": raw_msg}})
    with patch(
        "app.services.email_processor._connect_to_imap_detailed",
        return_value=(mock_mail, None),
    ):
        email_processor.process_emails(db_session)

    entries = get_entries_by_newsletter(db_session, nl.id)
    assert len(entries) == 1
    assert "Preamble ad" not in entries[0].body
    assert "Begin Issue" in entries[0].body
    assert "Core newsletter content" in entries[0].body
    assert "Trailing promo" not in entries[0].body

    # Verify unsubscribe_url exposed through GET /newsletters/{id}.
    nl_resp = client.get(f"/newsletters/{nl.id}")
    assert nl_resp.status_code == 200
    assert nl_resp.json()["unsubscribe_url"] == "https://marker.example.com/unsub"

    # Re-extract stored entry with updated strip_before_text.
    entries[0].body = (
        "<p>Old intro</p>"
        "<p>Begin Issue</p>"
        "<article><p>Long meaningful article body that readability preserves cleanly.</p></article>"
        "<p>Thanks for reading</p>"
        "<p>Footer stuff</p>"
    )
    db_session.commit()
    reextract_resp = client.post(f"/newsletters/{nl.id}/reextract-entries")
    assert reextract_resp.status_code == 200
    assert reextract_resp.json()["updated"] == 1
    db_session.expire_all()
    updated_body = get_entries_by_newsletter(db_session, nl.id)[0].body
    assert "Old intro" not in updated_body
    assert "Begin Issue" in updated_body
    assert "Footer stuff" not in updated_body


def test_webhook_notifications_on_sync_failure_and_auto_add(
    db_session: Session,
) -> None:
    """Verify webhook alerts fire on sync failure (with cooldown) and auto-added senders."""
    _configure_imap(db_session, auto_add_new_senders=True)

    captured_requests: list[tuple[str, dict[str, object]]] = []

    class _FakeHttpResponse:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    def _fake_urlopen(request, timeout: int = 10):
        captured_requests.append((request.full_url, json.loads(request.data.decode())))
        return _FakeHttpResponse()

    # 1) Auto-add triggers webhook with event="new_newsletter" even with SMTP disabled.
    raw_msg = _build_email_bytes(
        sender="Fresh Writer <fresh@example.com>",
        subject="Welcome Issue",
        message_id="<auto-webhook-1@example.com>",
        html_body="<p>Welcome aboard!</p>",
    )
    mock_mail = _make_folder_imap_mock({"INBOX": {b"1": raw_msg}})

    webhook_settings = app_settings.model_copy(
        update={
            "alert_webhook_url": "https://hooks.example.com/letterfeed",
            "smtp_server": None,
            "notification_email_to": None,
            "sync_failure_alert_threshold": 2,
            "sync_failure_alert_cooldown_minutes": 360,
        }
    )

    with (
        patch("app.services.email_processor.env_settings", webhook_settings),
        patch("app.core.notifications.env_settings", webhook_settings),
        patch(
            "app.core.notifications.urllib.request.urlopen", side_effect=_fake_urlopen
        ),
    ):
        with patch(
            "app.services.email_processor._connect_to_imap_detailed",
            return_value=(mock_mail, None),
        ):
            email_processor.process_emails(db_session)

        assert len(captured_requests) == 1
        url, payload = captured_requests[0]
        assert url == "https://hooks.example.com/letterfeed"
        assert payload["event"] == "new_newsletter"
        assert payload["sender_email"] == "fresh@example.com"

        # 2) Sync failures fire webhook at threshold=2 and respect cooldown on 3rd failure.
        with patch(
            "app.services.email_processor._connect_to_imap_detailed",
            return_value=(None, "connection refused"),
        ):
            email_processor.process_emails(db_session)
            assert len(captured_requests) == 1

            email_processor.process_emails(db_session)
            assert len(captured_requests) == 2
            _, fail_payload = captured_requests[1]
            assert fail_payload["event"] == "sync_failure"
            assert fail_payload["consecutive_failures"] == 2
            assert "connection refused" in str(fail_payload["error_message"])

            # 3rd failure within cooldown is suppressed.
            email_processor.process_emails(db_session)
            assert len(captured_requests) == 2

        # 3) Patching email_processor._send_smtp_email still dispatches webhook without short-circuiting.
        email_processor.reset_failure_alert_state()
        with patch(
            "app.services.email_processor._send_smtp_email", return_value=True
        ) as mock_smtp:
            sent = email_processor._maybe_send_sync_failure_alert(
                consecutive_failures=2,
                error_message="disk full",
                imap_username="reader@example.com",
            )
            assert sent is True
            mock_smtp.assert_called_once()
            assert len(captured_requests) == 3
            assert captured_requests[2][1]["event"] == "sync_failure"


def test_background_session_factory_and_startup_errors_release_lock(
    client: TestClient, db_session: Session
) -> None:
    """Verify session_factory/startup failures mark async jobs failed and always release _processing_lock."""
    _configure_imap(db_session)
    nl = create_newsletter(
        db_session,
        NewsletterCreate(name="Lock Safety NL", sender_emails=["lock@example.com"]),
    )
    assert nl is not None

    def _boom_session() -> Session:
        raise RuntimeError("db session pool exhausted")

    # 1) Backfill runner fails cleanly and releases lock when session_factory raises.
    bf_job = imap_reprocess.start_background_backfill(
        db_session, nl.id, session_factory=_boom_session
    )
    bf_final = _wait_for_job_terminal(client, bf_job.job_id)
    assert bf_final["status"] == "failed"
    assert bf_final["error"] and "db session pool exhausted" in bf_final["error"]
    assert not email_processor._processing_lock.locked()

    # 2) Reprocess runner fails cleanly and releases lock when session_factory raises.
    rp_job = imap_reprocess.start_background_reprocess(
        db_session, nl.id, session_factory=_boom_session
    )
    rp_final = _wait_for_job_terminal(client, rp_job.job_id)
    assert rp_final["status"] == "failed"
    assert rp_final["error"] and "db session pool exhausted" in rp_final["error"]
    assert not email_processor._processing_lock.locked()

    # 3) Post-acquire create_newsletter_job failure still releases lock.
    with patch(
        "app.services.imap_reprocess.create_newsletter_job",
        side_effect=RuntimeError("registry error"),
    ):
        try:
            imap_reprocess.start_background_backfill(db_session, nl.id)
        except RuntimeError as exc:
            assert "registry error" in str(exc)
        else:
            raise AssertionError("Expected RuntimeError from create_newsletter_job")
    assert not email_processor._processing_lock.locked()

    # 4) Background sync runner releases lock even when SessionLocal raises.
    assert email_processor._processing_lock.acquire(blocking=False)
    with patch("app.services.email_processor.SessionLocal", side_effect=_boom_session):
        email_processor._run_background_email_processing()
    assert not email_processor._processing_lock.locked()
