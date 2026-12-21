import os
import re
import sqlite3
import tempfile
import uuid
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.scheduler import get_next_run_time
from app.core.sync_status import (
    record_sync_error,
    record_sync_start,
    record_sync_success,
    reset_sync_status,
)
from app.crud.settings import create_or_update_settings
from app.models.settings import Settings as SettingsModel
from app.schemas.settings import SettingsCreate


def test_health_check(client: TestClient):
    """Test the health check endpoint."""
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    # version is present; defaults to "unknown" when GIT_SHA is not set (dev/test).
    assert "version" in body


def test_update_imap_settings(client: TestClient):
    """Test updating IMAP settings."""
    settings_data = {
        "imap_server": "imap.example.com",
        "imap_username": "test@example.com",
        "imap_password": "password",
        "search_folder": "INBOX",
        "move_to_folder": "Processed",
        "mark_as_read": True,
    }
    response = client.post("/imap/settings", json=settings_data)
    assert response.status_code == 200
    assert response.json()["imap_server"] == "imap.example.com"
    assert response.json()["imap_username"] == "test@example.com"
    assert response.json()["search_folder"] == "INBOX"
    assert response.json()["move_to_folder"] == "Processed"
    assert response.json()["mark_as_read"]


def test_update_imap_settings_rejects_nonpositive_interval(client: TestClient):
    """email_check_interval <= 0 must be rejected (would unschedule the job)."""
    base = {
        "imap_server": "imap.example.com",
        "imap_username": "test@example.com",
        "imap_password": "password",
        "search_folder": "INBOX",
    }
    for bad in (0, -5):
        response = client.post(
            "/imap/settings", json={**base, "email_check_interval": bad}
        )
        assert response.status_code == 422, f"interval={bad} should be rejected"

    # A positive interval is still accepted.
    response = client.post("/imap/settings", json={**base, "email_check_interval": 30})
    assert response.status_code == 200
    assert response.json()["email_check_interval"] == 30


def test_get_imap_settings(client: TestClient):
    """Test getting IMAP settings."""
    settings_data = {
        "imap_server": "imap.example.com",
        "imap_username": "test@example.com",
        "imap_password": "password",
        "search_folder": "INBOX",
        "move_to_folder": "Processed",
        "mark_as_read": True,
    }
    client.post("/imap/settings", json=settings_data)

    response = client.get("/imap/settings")
    assert response.status_code == 200
    assert response.json()["imap_server"] == "imap.example.com"
    assert response.json()["imap_username"] == "test@example.com"


@patch("app.core.imap.imaplib.IMAP4_SSL")
def test_test_imap_connection(mock_imap, client: TestClient, db_session: Session):
    """Test the IMAP connection."""
    mock_imap.return_value.login.return_value = (None, None)
    mock_imap.return_value.logout.return_value = (None, None)

    settings_data = SettingsCreate(
        imap_server="imap.example.com",
        imap_username="test@example.com",
        imap_password="password",
        search_folder="INBOX",
        move_to_folder="Processed",
        mark_as_read=True,
    )
    create_or_update_settings(db_session, settings_data)

    response = client.post("/imap/test")
    assert response.status_code == 200
    assert response.json() == {"message": "Connection successful"}


@patch("app.core.imap.imaplib.IMAP4_SSL")
def test_get_imap_folders(mock_imap, client: TestClient, db_session: Session):
    """Test getting IMAP folders."""
    mock_imap.return_value.login.return_value = (None, None)
    mock_imap.return_value.logout.return_value = (None, None)
    mock_imap.return_value.list.return_value = (
        "OK",
        [b'(NOCONNECT NOSELECT) "/" "INBOX"', b'(NOCONNECT NOSELECT) "/" "Processed"'],
    )

    settings_data = SettingsCreate(
        imap_server="imap.example.com",
        imap_username="test@example.com",
        imap_password="password",
        search_folder="INBOX",
        move_to_folder="Processed",
        mark_as_read=True,
    )
    create_or_update_settings(db_session, settings_data)

    response = client.get("/imap/folders")
    assert response.status_code == 200
    assert response.json() == ["INBOX", "Processed"]


@patch("app.routers.imap.start_background_email_processing")
def test_trigger_email_processing(mock_start_bg, client: TestClient):
    """Test triggering email processing asynchronously returns 202."""
    response = client.post("/imap/process")
    assert response.status_code == 202
    assert response.json() == {
        "message": "Email processing started.",
        "status": "running",
    }
    mock_start_bg.assert_called_once_with()


@patch("app.routers.imap.start_background_email_processing")
def test_trigger_email_processing_returns_409_when_locked(
    mock_start_bg, client: TestClient
):
    """POST /imap/process returns 409 when a sync job is already running."""
    from app.services.email_processor import ProcessingInProgressError

    mock_start_bg.side_effect = ProcessingInProgressError(
        "Email processing is already in progress."
    )
    response = client.post("/imap/process")
    assert response.status_code == 409


def test_create_newsletter(client: TestClient):
    """Test creating a newsletter."""
    unique_email = f"newsletter_{uuid.uuid4()}@example.com"
    newsletter_data = {"name": "Example Newsletter", "sender_emails": [unique_email]}
    response = client.post("/newsletters", json=newsletter_data)
    assert response.status_code == 200
    assert response.json()["name"] == "Example Newsletter"
    assert response.json()["is_active"]
    assert len(response.json()["senders"]) == 1
    assert response.json()["senders"][0]["email"] == unique_email


def test_get_newsletters(client: TestClient):
    """Test getting all newsletters."""
    unique_email = f"newsletter_{uuid.uuid4()}@example.com"
    newsletter_data = {"name": "Another Newsletter", "sender_emails": [unique_email]}
    client.post("/newsletters", json=newsletter_data)

    response = client.get("/newsletters")
    assert response.status_code == 200
    assert len(response.json()) >= 1
    assert any(
        unique_email in [s["email"] for s in nl["senders"]] for nl in response.json()
    )


def test_get_single_newsletter(client: TestClient):
    """Test getting a single newsletter."""
    unique_email = f"newsletter_{uuid.uuid4()}@example.com"
    newsletter_data = {"name": "Third Newsletter", "sender_emails": [unique_email]}
    create_response = client.post("/newsletters", json=newsletter_data)
    newsletter_id = create_response.json()["id"]

    response = client.get(f"/newsletters/{newsletter_id}")
    assert response.status_code == 200
    assert response.json()["senders"][0]["email"] == unique_email


def test_get_nonexistent_newsletter(client: TestClient):
    """Test getting a nonexistent newsletter."""
    response = client.get("/newsletters/nonexistent")
    assert response.status_code == 404
    assert response.json() == {"detail": "Newsletter not found"}


def test_get_newsletter_feed(client: TestClient):
    """Test generating a newsletter feed."""
    unique_email = f"feed_test_{uuid.uuid4()}@example.com"
    newsletter_data = {"name": "Feed Test Newsletter", "sender_emails": [unique_email]}
    create_response = client.post("/newsletters", json=newsletter_data)
    newsletter_id = create_response.json()["id"]

    # Add some entries to the newsletter
    entry_data_1 = {
        "subject": "Test Entry 1",
        "body": "<p>Content 1</p>",
        "message_id": f"<entry1_{uuid.uuid4()}@test.com>",
    }
    client.post(f"/newsletters/{newsletter_id}/entries", json=entry_data_1)
    entry_data_2 = {
        "subject": "Test Entry 2",
        "body": "<p>Content 2</p>",
        "message_id": f"<entry2_{uuid.uuid4()}@test.com>",
    }
    client.post(f"/newsletters/{newsletter_id}/entries", json=entry_data_2)

    response = client.get(f"/feeds/{newsletter_id}")
    assert response.status_code == 200
    assert "application/atom+xml" in response.headers["content-type"]
    assert "<title>Feed Test Newsletter</title>" in response.text
    import xml.etree.ElementTree as ET

    root = ET.fromstring(response.text)
    # Atom feed uses a namespace, so we need to include it in our tag searches
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    links = root.findall("atom:link", ns)
    assert any(link.get("rel") == "alternate" and link.get("href") for link in links)
    logo = root.find("atom:logo", ns)
    assert logo is not None
    icon = root.find("atom:icon", ns)
    assert icon is not None
    entry_titles = [
        entry.find("atom:title", ns).text for entry in root.findall("atom:entry", ns)
    ]
    assert "Test Entry 1" in entry_titles
    assert "Test Entry 2" in entry_titles


def test_get_newsletter_feed_nonexistent_newsletter(client: TestClient):
    """Test generating a feed for a nonexistent newsletter."""
    response = client.get("/feeds/nonexistent")
    assert response.status_code == 404
    assert response.json() == {"detail": "Newsletter not found"}


@patch("app.core.imap.imaplib.IMAP4_SSL")
def test_imap_test_does_not_reuse_password_when_server_or_user_differs(
    mock_imap, client: TestClient, db_session: Session
):
    """Stored IMAP password is reused only when both server and username match."""
    mock_imap.return_value.login.return_value = (None, None)
    mock_imap.return_value.logout.return_value = (None, None)

    create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.example.com",
            imap_username="test@example.com",
            imap_password="secret-password",
            search_folder="INBOX",
        ),
    )

    # Different server with same username and empty password must NOT reuse password.
    diff_server_empty = client.post(
        "/imap/test",
        json={
            "imap_server": "attacker.example.com",
            "imap_username": "test@example.com",
            "imap_password": "",
        },
    )
    assert diff_server_empty.status_code == 400
    mock_imap.assert_not_called()

    # Different server with same username and omitted password must NOT reuse password.
    diff_server_omitted = client.post(
        "/imap/test",
        json={
            "imap_server": "attacker.example.com",
            "imap_username": "test@example.com",
        },
    )
    assert diff_server_omitted.status_code == 400
    mock_imap.assert_not_called()

    # Same server with different username and empty password must NOT reuse password.
    diff_user = client.post(
        "/imap/test",
        json={
            "imap_server": "imap.example.com",
            "imap_username": "other@example.com",
            "imap_password": "",
        },
    )
    assert diff_user.status_code == 400
    mock_imap.assert_not_called()

    # Different port with same server/username and omitted password must NOT reuse password.
    diff_port = client.post(
        "/imap/test",
        json={
            "imap_server": "imap.example.com",
            "imap_username": "test@example.com",
            "imap_port": 1143,
        },
    )
    assert diff_port.status_code == 400
    mock_imap.assert_not_called()

    # Different STARTTLS mode with same server/username/port and omitted password must NOT reuse password.
    diff_starttls = client.post(
        "/imap/test",
        json={
            "imap_server": "imap.example.com",
            "imap_username": "test@example.com",
            "imap_port": 993,
            "imap_use_starttls": True,
        },
    )
    assert diff_starttls.status_code == 400
    mock_imap.assert_not_called()

    # Matching server, username, port, and STARTTLS (case-insensitive, stripped) reuses stored password.
    matching = client.post(
        "/imap/test",
        json={
            "imap_server": " IMAP.EXAMPLE.COM ",
            "imap_username": " Test@Example.COM ",
            "imap_password": "",
            "imap_port": 993,
            "imap_use_starttls": False,
        },
    )
    assert matching.status_code == 200
    mock_imap.assert_called_once_with("IMAP.EXAMPLE.COM", port=993, timeout=15)
    mock_imap.return_value.login.assert_called_once_with(
        " Test@Example.COM ", "secret-password"
    )

    # Empty or NULL saved server/username must not 500 or reuse the stored password.
    mock_imap.reset_mock()
    for saved_server, saved_user in (
        ("", ""),
        (None, "test@example.com"),
        ("imap.example.com", None),
    ):
        fake_settings = MagicMock(
            imap_server=saved_server,
            imap_username=saved_user,
            imap_password="secret-password",
            imap_port=993,
            imap_use_starttls=False,
        )
        with patch("app.routers.imap.get_settings", return_value=fake_settings):
            resp = client.post(
                "/imap/test",
                json={
                    "imap_server": "" if saved_server is None else saved_server,
                    "imap_username": "" if saved_user is None else saved_user,
                    "imap_password": "",
                },
            )
        assert resp.status_code == 400
        mock_imap.assert_not_called()


def test_imap_status_endpoint_and_next_run_time(client: TestClient):
    """GET /imap/status reports sync lifecycle state and next scheduled run time."""
    from datetime import timedelta, timezone

    reset_sync_status()
    try:
        with patch("app.core.scheduler.scheduler") as mock_scheduler:
            mock_scheduler.running = False
            assert get_next_run_time() is None

            idle_resp = client.get("/imap/status")
            assert idle_resp.status_code == 200
            assert idle_resp.json() == {
                "is_running": False,
                "last_run_at": None,
                "last_success_at": None,
                "last_status": "idle",
                "last_error": None,
                "last_emails_processed": 0,
                "consecutive_failures": 0,
                "recent_runs": [],
                "next_run_at": None,
                "imap_idle_active": False,
            }

            expected_next = datetime(2026, 12, 20, 7, 15, 0, tzinfo=UTC)
            mock_job = MagicMock()
            mock_job.next_run_time = expected_next.astimezone(
                timezone(timedelta(hours=-5))
            )
            mock_scheduler.running = True
            mock_scheduler.get_job.return_value = None
            assert get_next_run_time() is None
            mock_scheduler.get_job.return_value = mock_job

            record_sync_start()
            running_resp = client.get("/imap/status").json()
            assert running_resp["is_running"] is True
            assert running_resp["last_status"] == "running"
            assert running_resp["last_run_at"] is not None
            assert running_resp["last_error"] is None
            assert running_resp["consecutive_failures"] == 0
            assert running_resp["recent_runs"] == []
            assert running_resp["next_run_at"] == "2026-12-20T07:15:00+00:00"
            assert datetime.fromisoformat(running_resp["next_run_at"]) == expected_next

            record_sync_success(4)
            ok_resp = client.get("/imap/status").json()
            assert ok_resp["is_running"] is False
            assert ok_resp["last_status"] == "success"
            assert ok_resp["last_success_at"] is not None
            assert ok_resp["last_emails_processed"] == 4
            assert ok_resp["last_error"] is None
            assert ok_resp["consecutive_failures"] == 0
            assert len(ok_resp["recent_runs"]) == 1
            assert ok_resp["recent_runs"][0]["status"] == "success"
            assert ok_resp["recent_runs"][0]["emails_processed"] == 4

            record_sync_error("imap timeout")
            err_resp = client.get("/imap/status").json()
            assert err_resp["is_running"] is False
            assert err_resp["last_status"] == "error"
            assert err_resp["last_error"] == "imap timeout"
            assert err_resp["last_success_at"] == ok_resp["last_success_at"]
            assert err_resp["consecutive_failures"] == 1
            assert len(err_resp["recent_runs"]) == 2
            assert err_resp["recent_runs"][0]["status"] == "error"
            assert err_resp["recent_runs"][0]["error"] == "imap timeout"
    finally:
        reset_sync_status()


def test_imap_folders_and_test_forward_port_and_starttls(
    client: TestClient, db_session: Session
):
    """POST /imap/test and GET /imap/folders forward saved port and STARTTLS settings."""
    create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="127.0.0.1",
            imap_username="bridge@local",
            imap_password="secret",
            imap_port=1143,
            imap_use_starttls=True,
        ),
    )
    with patch(
        "app.routers.imap._test_imap_connection", return_value=(True, "ok")
    ) as mock_test:
        resp = client.post("/imap/test")
    assert resp.status_code == 200
    mock_test.assert_called_once_with(
        server="127.0.0.1",
        username="bridge@local",
        password="secret",
        port=1143,
        use_starttls=True,
    )

    with patch("app.routers.imap.get_folders", return_value=["INBOX"]) as mock_folders:
        folders_resp = client.get("/imap/folders")
    assert folders_resp.status_code == 200
    assert folders_resp.json() == ["INBOX"]
    mock_folders.assert_called_once_with(
        server="127.0.0.1",
        username="bridge@local",
        password="secret",
        port=1143,
        use_starttls=True,
    )


def test_backfill_newsletter_endpoint_maps_responses_and_errors(client: TestClient):
    """POST /newsletters/{id}/backfill supports default body and maps domain errors."""
    from app.schemas.newsletters import BackfillResponse

    expected = BackfillResponse(checked=5, ingested=2, skipped_existing=1)
    with patch(
        "app.routers.newsletters.backfill_newsletter_emails", return_value=expected
    ) as mock_backfill:
        res_default = client.post("/newsletters/nl-1/backfill")
    assert res_default.status_code == 200
    assert res_default.json() == {"checked": 5, "ingested": 2, "skipped_existing": 1}
    mock_backfill.assert_called_once()
    assert mock_backfill.call_args.kwargs == {"days": 7, "limit": 10}

    with patch(
        "app.routers.newsletters.backfill_newsletter_emails", return_value=expected
    ) as mock_backfill:
        res_custom = client.post(
            "/newsletters/nl-1/backfill", json={"days": 30, "limit": 5}
        )
    assert res_custom.status_code == 200
    assert mock_backfill.call_args.kwargs == {"days": 30, "limit": 5}

    with patch(
        "app.routers.newsletters.backfill_newsletter_emails",
        side_effect=LookupError("Newsletter not found"),
    ):
        assert client.post("/newsletters/missing/backfill").status_code == 404

    with patch(
        "app.routers.newsletters.backfill_newsletter_emails",
        side_effect=ValueError("IMAP settings are not configured."),
    ):
        assert client.post("/newsletters/nl-1/backfill").status_code == 400

    with patch(
        "app.routers.newsletters.backfill_newsletter_emails",
        side_effect=RuntimeError("IMAP down"),
    ):
        res_err = client.post("/newsletters/nl-1/backfill")
    assert res_err.status_code == 502
    assert res_err.json()["detail"] == "IMAP down"


def test_imap_backup_downloads_valid_sqlite_and_cleans_temp_file(
    client: TestClient, db_session: Session
):
    """GET /imap/backup streams a valid SQLite snapshot and removes the temp file."""
    create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.example.com",
            imap_username="backup-user@example.com",
            imap_password="password",
            search_folder="INBOX",
        ),
    )

    created_paths: list[str] = []
    real_named_temp = tempfile.NamedTemporaryFile

    def spy_named_temp(*args, **kwargs):
        tmp = real_named_temp(*args, **kwargs)
        created_paths.append(tmp.name)
        return tmp

    with patch(
        "app.routers.imap.tempfile.NamedTemporaryFile", side_effect=spy_named_temp
    ):
        response = client.get("/imap/backup")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/x-sqlite3")
    disposition = response.headers.get("content-disposition", "")
    assert re.search(r"letterfeed-backup-\d{8}-\d{6}\.db", disposition)
    assert response.content.startswith(b"SQLite format 3\x00")
    assert len(created_paths) == 1
    assert not os.path.exists(created_paths[0])

    # Confirm the downloaded payload is a readable SQLite DB containing the committed row.
    with real_named_temp(suffix=".db", delete=False) as verify_tmp:
        verify_path = verify_tmp.name
        verify_tmp.write(response.content)
    try:
        conn = sqlite3.connect(verify_path)
        try:
            row = conn.execute("SELECT imap_username FROM settings LIMIT 1").fetchone()
            assert row == ("backup-user@example.com",)
        finally:
            conn.close()
    finally:
        os.remove(verify_path)


def test_imap_backup_rejects_non_sqlite_and_memory_and_cleans_up_on_error(
    client: TestClient,
):
    """GET /imap/backup validates database_url and deletes temp files on backup error."""
    with patch("app.routers.imap.settings") as mock_settings:
        mock_settings.database_url = "postgresql://user:pass@localhost/letterfeed"
        assert client.get("/imap/backup").status_code == 400

        mock_settings.database_url = "sqlite:///:memory:"
        assert client.get("/imap/backup").status_code == 400

    created_paths: list[str] = []
    real_named_temp = tempfile.NamedTemporaryFile

    def spy_named_temp(*args, **kwargs):
        tmp = real_named_temp(*args, **kwargs)
        created_paths.append(tmp.name)
        return tmp

    with (
        patch(
            "app.routers.imap.tempfile.NamedTemporaryFile", side_effect=spy_named_temp
        ),
        patch(
            "app.routers.imap.sqlite3.connect",
            side_effect=sqlite3.OperationalError("locked"),
        ),
    ):
        err_resp = client.get("/imap/backup")

    assert err_resp.status_code == 500
    assert len(created_paths) == 1
    assert not os.path.exists(created_paths[0])


def test_rotate_master_feed_token(client: TestClient, db_session: Session):
    """Rotating master_feed_token invalidates the old token immediately and enables the new one."""
    # Lifespan seeds a default settings row; remove it to verify the 404 path.
    db_session.query(SettingsModel).delete()
    db_session.commit()
    assert client.post("/imap/master-feed-token/rotate").status_code == 404

    created = create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.example.com",
            imap_username="test@example.com",
            imap_password="password",
            auth_username="admin",
            auth_password="password",
        ),
    )
    old_token = created.master_feed_token
    assert old_token is not None

    # Old token works (and populates the in-memory cache).
    assert client.get(f"/feeds/all?token={old_token}").status_code == 200

    # Endpoint is protected when auth is enabled.
    assert client.post("/imap/master-feed-token/rotate").status_code == 401

    login_res = client.post(
        "/auth/login", data={"username": "admin", "password": "password"}
    )
    assert login_res.status_code == 200
    headers = {"Authorization": f"Bearer {login_res.json()['access_token']}"}

    rotate_res = client.post("/imap/master-feed-token/rotate", headers=headers)
    assert rotate_res.status_code == 200
    new_token = rotate_res.json()["master_feed_token"]
    assert isinstance(new_token, str) and len(new_token) == 32
    assert new_token != old_token

    # Old token must now be rejected and new token accepted.
    assert client.get(f"/feeds/all?token={old_token}").status_code == 401
    assert client.get(f"/feeds/all?token={new_token}").status_code == 200

    # Persisted metadata_version must change and survive a simulated restart.
    import secrets

    from app.crud import entries as entries_crud

    db_settings = db_session.query(SettingsModel).first()
    assert db_settings is not None
    persisted_version = db_settings.metadata_version
    assert persisted_version is not None
    assert persisted_version == entries_crud.get_metadata_version()

    entries_crud._metadata_version = secrets.token_hex(8)
    assert entries_crud.init_metadata_version_from_db(db_session) == persisted_version


def test_tag_feed_formats_etag_gzip_and_auth(client: TestClient, db_session: Session):
    """GET/HEAD /feeds/tag/{tag} supports Atom/RSS/JSON, 304 ETag, gzip, 404, and token auth."""
    import json
    import xml.etree.ElementTree as ET

    # Unknown tag returns 404 when auth is disabled.
    assert client.get("/feeds/tag/nonexistent").status_code == 404

    nl_ai_1 = client.post(
        "/newsletters",
        json={
            "name": "AI One",
            "sender_emails": [f"ai1_{uuid.uuid4()}@example.com"],
            "tags": ["AI", "tech"],
        },
    ).json()["id"]
    nl_ai_2 = client.post(
        "/newsletters",
        json={
            "name": "AI Two",
            "sender_emails": [f"ai2_{uuid.uuid4()}@example.com"],
            "tags": ["ai"],
        },
    ).json()["id"]
    nl_other = client.post(
        "/newsletters",
        json={
            "name": "Other NL",
            "sender_emails": [f"other_{uuid.uuid4()}@example.com"],
            "tags": ["cooking"],
        },
    ).json()["id"]

    for nid, subj, body in (
        (nl_ai_1, "First AI", "<p>" + "A" * 1500 + "</p>"),
        (nl_ai_2, "Second AI", "<p>Short AI</p>"),
        (nl_other, "Pasta Recipe", "<p>Other</p>"),
    ):
        client.post(
            f"/newsletters/{nid}/entries",
            json={
                "subject": subj,
                "body": body,
                "message_id": f"<tag_{uuid.uuid4()}@test.com>",
            },
        )

    # Atom (case-insensitive tag lookup, gzip enabled)
    atom_res = client.get("/feeds/tag/%20AI%20", headers={"Accept-Encoding": "gzip"})
    assert atom_res.status_code == 200
    assert "application/atom+xml" in atom_res.headers["content-type"]
    assert atom_res.headers.get("content-encoding") == "gzip"
    assert "<title>LetterFeed: #ai</title>" in atom_res.text
    assert "[AI One] First AI" in atom_res.text
    assert "[AI Two] Second AI" in atom_res.text
    assert "Pasta Recipe" not in atom_res.text

    # HEAD and 304 ETag
    etag = atom_res.headers["ETag"]
    head_res = client.head("/feeds/tag/ai")
    assert head_res.status_code == 200
    assert head_res.content == b""
    assert head_res.headers["ETag"] == etag
    assert (
        client.get("/feeds/tag/ai", headers={"If-None-Match": etag}).status_code == 304
    )

    # RSS format
    rss_res = client.get("/feeds/tag/ai?format=rss")
    assert rss_res.status_code == 200
    assert "application/rss+xml" in rss_res.headers["content-type"]
    rss_root = ET.fromstring(rss_res.text)
    rss_titles = [el.text for el in rss_root.findall("./channel/item/title")]
    assert "[AI One] First AI" in rss_titles
    assert "[AI Two] Second AI" in rss_titles
    assert rss_root.find("./channel/title").text == "LetterFeed: #ai"

    # JSON Feed 1.1 format
    json_res = client.get("/feeds/tag/ai?format=json")
    assert json_res.status_code == 200
    assert "application/feed+json" in json_res.headers["content-type"]
    payload = json.loads(json_res.text)
    assert payload["version"] == "https://jsonfeed.org/version/1.1"
    assert payload["title"] == "LetterFeed: #ai"
    assert "/api/feeds/tag/ai?format=json" in payload["feed_url"]
    assert {item["title"] for item in payload["items"]} == {
        "[AI One] First AI",
        "[AI Two] Second AI",
    }

    # New entry in tagged newsletter busts ETag immediately.
    client.post(
        f"/newsletters/{nl_ai_1}/entries",
        json={
            "subject": "Third AI",
            "body": "<p>New</p>",
            "message_id": f"<tag_{uuid.uuid4()}@test.com>",
        },
    )
    fresh_res = client.get("/feeds/tag/ai", headers={"If-None-Match": etag})
    assert fresh_res.status_code == 200
    assert fresh_res.headers["ETag"] != etag
    assert "[AI One] Third AI" in fresh_res.text

    # Auth enforcement: 401 before 404 when auth is enabled, 200 with valid token.
    settings = create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.example.com",
            imap_username="test@example.com",
            imap_password="password",
            auth_username="admin",
            auth_password="password",
        ),
    )
    assert client.get("/feeds/tag/ai").status_code == 401
    assert client.get("/feeds/tag/ai?token=wrong").status_code == 401
    assert client.get("/feeds/tag/nonexistent").status_code == 401
    authed = client.get(f"/feeds/tag/ai?token={settings.master_feed_token}")
    assert authed.status_code == 200
    assert authed.headers["Cache-Control"].startswith("private,")
    assert (
        client.get(
            f"/feeds/tag/nonexistent?token={settings.master_feed_token}"
        ).status_code
        == 404
    )


def test_api_timestamps_serialize_with_utc_offset(
    client: TestClient, db_session: Session
):
    """Entry.received_at and Newsletter.last_received_at serialize as UTC ISO-8601 strings."""
    from datetime import timedelta

    nl = client.post(
        "/newsletters",
        json={
            "name": "UTC JSON NL",
            "sender_emails": [f"utc_{uuid.uuid4()}@example.com"],
        },
    ).json()
    assert nl["last_received_at"] is None

    target_utc = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=2)
    # Send naive UTC timestamp (matches how SQLite stores and returns Entry.received_at).
    created_entry = client.post(
        f"/newsletters/{nl['id']}/entries",
        json={
            "subject": "UTC Entry",
            "body": "<p>Body</p>",
            "message_id": f"<utc_{uuid.uuid4()}@test.com>",
            "received_at": target_utc.replace(tzinfo=None).isoformat(),
        },
    ).json()
    assert created_entry["received_at"].endswith(("+00:00", "Z"))
    assert datetime.fromisoformat(created_entry["received_at"]) == target_utc

    entries = client.get(f"/newsletters/{nl['id']}/entries").json()
    assert len(entries) == 1
    assert entries[0]["received_at"].endswith(("+00:00", "Z"))
    assert datetime.fromisoformat(entries[0]["received_at"]) == target_utc

    fetched_nl = client.get(f"/newsletters/{nl['id']}").json()
    assert fetched_nl["last_received_at"] is not None
    assert fetched_nl["last_received_at"].endswith(("+00:00", "Z"))
    assert datetime.fromisoformat(fetched_nl["last_received_at"]) == target_utc
