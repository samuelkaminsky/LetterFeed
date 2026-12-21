import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import ANY, patch

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.core.database import Base
from app.crud.entries import (
    create_entry,
    get_all_entries_for_newsletter,
    purge_old_entries,
)
from app.crud.newsletters import (
    create_newsletter,
    get_newsletter_by_identifier,
    rotate_newsletter_id,
    update_newsletter,
)
from app.crud.settings import create_initial_settings, create_or_update_settings
from app.models.entries import Entry
from app.schemas.entries import Entry as EntrySchema
from app.schemas.entries import EntryCreate
from app.schemas.imap import (
    DatabaseStats,
    DiscoveredSender,
    DiscoverSendersResponse,
)
from app.schemas.newsletters import (
    Newsletter as NewsletterSchema,
)
from app.schemas.newsletters import (
    NewsletterConfigItem,
    NewsletterCreate,
    NewsletterExportPayload,
    NewsletterImportRequest,
    NewsletterImportResponse,
    NewsletterUpdate,
    ReextractResponse,
)
from app.schemas.settings import SettingsCreate


def test_entry_url_validation_and_persistence(db_session: Session):
    """Validate Entry.url trimming, scheme checks, length limit, and DB persistence."""
    blank = EntryCreate(
        subject="Blank", body="<p>b</p>", message_id="<blank@t>", url="   "
    )
    assert blank.url is None

    empty = EntryCreate(
        subject="Empty", body="<p>b</p>", message_id="<empty@t>", url=""
    )
    assert empty.url is None

    trimmed = EntryCreate(
        subject="Trimmed",
        body="<p>b</p>",
        message_id="<trim@t>",
        url="  https://example.com/post?a=1  ",
    )
    assert trimmed.url == "https://example.com/post?a=1"

    max_url = "https://example.com/" + "a" * (2048 - len("https://example.com/"))
    assert len(max_url) == 2048
    exact_limit = EntryCreate(
        subject="Exact", body="<p>b</p>", message_id="<exact@t>", url=max_url
    )
    assert exact_limit.url == max_url

    for invalid_url in [
        "ftp://example.com/file",
        "javascript:alert(1)",
        "mailto:test@example.com",
        "/relative/path",
        "https://",
        "http://",
        "HTTP://example.com/upper",
        max_url + "x",
    ]:
        with pytest.raises(ValidationError):
            EntryCreate(
                subject="Bad", body="<p>b</p>", message_id="<bad@t>", url=invalid_url
            )

    nl = create_newsletter(
        db_session,
        NewsletterCreate(name="URL NL", sender_emails=["url@example.com"]),
    )
    assert nl is not None
    stored = create_entry(db_session, trimmed, nl.id)
    assert stored.url == "https://example.com/post?a=1"
    serialized = EntrySchema.model_validate(stored)
    assert serialized.url == "https://example.com/post?a=1"


def test_newsletter_imap_flags_crud_rotate_and_null_normalization(db_session: Session):
    """Persist, update, rotate, and NULL-normalize mark_as_read and keep_in_folder."""
    default_nl = create_newsletter(
        db_session,
        NewsletterCreate(name="Default Flags", sender_emails=["def@example.com"]),
    )
    assert default_nl is not None
    assert default_nl.mark_as_read is None
    assert default_nl.keep_in_folder is False

    custom_nl = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Custom Flags",
            slug="custom-flags",
            sender_emails=["cust@example.com"],
            mark_as_read=True,
            keep_in_folder=True,
        ),
    )
    assert custom_nl is not None
    assert custom_nl.mark_as_read is True
    assert custom_nl.keep_in_folder is True

    updated = update_newsletter(
        db_session,
        custom_nl.id,
        NewsletterUpdate.model_validate(
            {
                "name": "Custom Flags",
                "slug": "custom-flags",
                "sender_emails": ["cust@example.com"],
                "mark_as_read": False,
                "keep_in_folder": None,
            }
        ),
    )
    assert updated is not None
    assert updated.mark_as_read is False
    assert updated.keep_in_folder is False

    re_enabled = update_newsletter(
        db_session,
        custom_nl.id,
        NewsletterUpdate(
            name="Custom Flags",
            slug="custom-flags",
            sender_emails=["cust@example.com"],
            mark_as_read=False,
            keep_in_folder=True,
        ),
    )
    assert re_enabled is not None

    rotated = rotate_newsletter_id(db_session, re_enabled.id)
    assert rotated is not None
    assert rotated.id != re_enabled.id
    assert rotated.mark_as_read is False
    assert rotated.keep_in_folder is True

    cleared = update_newsletter(
        db_session,
        rotated.id,
        NewsletterUpdate(
            name="Custom Flags",
            slug="custom-flags",
            sender_emails=["cust@example.com"],
            mark_as_read=None,
            keep_in_folder=False,
        ),
    )
    assert cleared is not None
    assert cleared.mark_as_read is None
    assert cleared.keep_in_folder is False

    # Simulate a legacy row where keep_in_folder is NULL in SQLite.
    db_session.execute(
        text("UPDATE newsletters SET keep_in_folder = NULL WHERE id = :nl_id"),
        {"nl_id": default_nl.id},
    )
    db_session.commit()
    db_session.expire_all()
    legacy = get_newsletter_by_identifier(db_session, default_nl.id)
    assert legacy is not None
    assert legacy.keep_in_folder is None
    deserialized = NewsletterSchema.model_validate(legacy)
    assert deserialized.keep_in_folder is False


def test_export_import_imap_and_stats_schemas_serialize_utc_iso():
    """Verify new schemas validate constraints and emit UTC ISO-8601 JSON datetimes."""
    item = NewsletterConfigItem(
        name="Tech Digest",
        slug="tech-digest",
        sender_emails=["digest@example.com"],
        mark_as_read=True,
        keep_in_folder=False,
    )
    plus_two = timezone(timedelta(hours=2))
    export_payload = NewsletterExportPayload(
        exported_at=datetime(2026, 12, 20, 14, 30, 0, tzinfo=plus_two),
        newsletters=[item],
    )
    assert export_payload.version == 1
    export_json = json.loads(export_payload.model_dump_json())
    assert export_json["version"] == 1
    assert export_json["exported_at"] == "2026-12-20T12:30:00+00:00"
    assert export_json["newsletters"][0]["mark_as_read"] is True
    assert export_json["newsletters"][0]["keep_in_folder"] is False

    naive_export = NewsletterExportPayload(
        exported_at=datetime(2026, 12, 20, 12, 30, 0),
        newsletters=[],
    )
    assert json.loads(naive_export.model_dump_json())["exported_at"] == (
        "2026-12-20T12:30:00+00:00"
    )

    import_req = NewsletterImportRequest(newsletters=[item])
    assert import_req.skip_existing is True
    with pytest.raises(ValidationError):
        NewsletterImportRequest(newsletters=[item] * 201)

    import_resp = NewsletterImportResponse(created=1, skipped=0, errors=[])
    assert import_resp.model_dump() == {"created": 1, "skipped": 0, "errors": []}

    reextract_resp = ReextractResponse(processed=5, updated=4, failed=1)
    assert reextract_resp.model_dump() == {"processed": 5, "updated": 4, "failed": 1}

    sender = DiscoveredSender(
        email="news@example.com",
        name="Example News",
        count=3,
        latest_subject="Issue #3",
        latest_date=datetime(
            2026, 12, 20, 10, 0, 0, tzinfo=timezone(timedelta(hours=-5))
        ),
        list_id="news.example.com",
        has_unsubscribe=True,
    )
    sender_json = json.loads(sender.model_dump_json())
    assert sender_json["latest_date"] == "2026-12-20T15:00:00+00:00"

    discovery_resp = DiscoverSendersResponse(
        folder="INBOX", scanned_messages=10, candidates=[sender]
    )
    assert discovery_resp.folder == "INBOX"
    assert (
        DiscoveredSender(
            email="a@b.com", name="A", count=1, latest_subject="S"
        ).latest_date
        is None
    )

    stats = DatabaseStats(
        database_size_bytes=4096,
        total_newsletters=3,
        active_newsletters=2,
        paused_newsletters=1,
        total_entries=42,
        oldest_entry_at=datetime(2026, 11, 1, 8, 0, 0),
        newest_entry_at=datetime(2026, 12, 20, 10, 0, 0, tzinfo=plus_two),
        feed_retention_days=30,
    )
    stats_json = json.loads(stats.model_dump_json())
    assert stats_json["oldest_entry_at"] == "2026-11-01T08:00:00+00:00"
    assert stats_json["newest_entry_at"] == "2026-12-20T08:00:00+00:00"

    empty_stats = DatabaseStats(
        database_size_bytes=None,
        total_newsletters=0,
        active_newsletters=0,
        paused_newsletters=0,
        total_entries=0,
        feed_retention_days=None,
    )
    empty_stats_json = json.loads(empty_stats.model_dump_json())
    assert empty_stats_json["oldest_entry_at"] is None
    assert empty_stats_json["newest_entry_at"] is None


def test_get_all_entries_for_newsletter_ignores_retention(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
):
    """Return all entries for one newsletter newest first regardless of retention."""
    nl1 = create_newsletter(
        db_session,
        NewsletterCreate(name="NL One", sender_emails=["one@example.com"]),
    )
    nl2 = create_newsletter(
        db_session,
        NewsletterCreate(name="NL Two", sender_emails=["two@example.com"]),
    )
    assert nl1 is not None and nl2 is not None

    now = datetime.now(UTC)
    old_entry = create_entry(
        db_session,
        EntryCreate(
            subject="Old",
            body="<p>old</p>",
            message_id="<old@t>",
            received_at=now - timedelta(days=60),
        ),
        nl1.id,
    )
    new_entry = create_entry(
        db_session,
        EntryCreate(
            subject="New",
            body="<p>new</p>",
            message_id="<new@t>",
            received_at=now - timedelta(hours=1),
        ),
        nl1.id,
    )
    create_entry(
        db_session,
        EntryCreate(
            subject="Other",
            body="<p>other</p>",
            message_id="<other@t>",
            received_at=now,
        ),
        nl2.id,
    )

    monkeypatch.setitem(settings.__dict__, "feed_retention_days", 1)
    entries = get_all_entries_for_newsletter(db_session, nl1.id)
    assert [e.id for e in entries] == [new_entry.id, old_entry.id]


def test_purge_old_entries_wal_truncate_and_conditional_vacuum(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Run WAL TRUNCATE checkpoint and VACUUM only on non-memory DBs meeting thresholds."""
    db_file = tmp_path / "maint.db"
    file_engine = create_engine(
        f"sqlite:///{db_file}", connect_args={"check_same_thread": False}
    )
    with file_engine.connect() as conn:
        conn.execute(text("PRAGMA journal_mode=WAL"))
        conn.commit()
    Base.metadata.create_all(bind=file_engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=file_engine)
    session = session_factory()
    executed_sql: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        executed_sql.append(statement)

    try:
        create_initial_settings(session)
        nl = create_newsletter(
            session,
            NewsletterCreate(name="Maint NL", sender_emails=["maint@example.com"]),
        )
        assert nl is not None

        old_dt = datetime.now(UTC) - timedelta(days=30)
        large_body = "<p>" + ("x" * 20000) + "</p>"
        for idx in range(25):
            create_entry(
                session,
                EntryCreate(
                    subject=f"Old {idx}",
                    body=large_body,
                    message_id=f"<old-{idx}@t>",
                    received_at=old_dt,
                ),
                nl.id,
            )

        monkeypatch.setitem(settings.__dict__, "feed_retention_days", 7)
        event.listen(file_engine, "before_cursor_execute", _capture)
        try:
            assert purge_old_entries(session) == 25
        finally:
            event.remove(file_engine, "before_cursor_execute", _capture)

        assert any("PRAGMA optimize" in sql for sql in executed_sql)
        assert any("PRAGMA wal_checkpoint(TRUNCATE)" in sql for sql in executed_sql)
        assert any(sql.strip().upper() == "VACUUM" for sql in executed_sql)
        assert session.query(Entry).count() == 0

        # Small deletion relative to database size should NOT trigger VACUUM.
        keep_body = "<p>" + ("y" * 20000) + "</p>"
        for idx in range(15):
            create_entry(
                session,
                EntryCreate(
                    subject=f"Keep {idx}",
                    body=keep_body,
                    message_id=f"<keep-{idx}@t>",
                    received_at=datetime.now(UTC),
                ),
                nl.id,
            )
        create_entry(
            session,
            EntryCreate(
                subject="Tiny Old",
                body="<p>small</p>",
                message_id="<tiny-old@t>",
                received_at=old_dt,
            ),
            nl.id,
        )

        executed_sql.clear()
        event.listen(file_engine, "before_cursor_execute", _capture)
        try:
            assert purge_old_entries(session) == 1
        finally:
            event.remove(file_engine, "before_cursor_execute", _capture)

        assert any("PRAGMA wal_checkpoint(TRUNCATE)" in sql for sql in executed_sql)
        assert not any(sql.strip().upper() == "VACUUM" for sql in executed_sql)
    finally:
        session.close()
        file_engine.dispose()


def test_purge_old_entries_skips_vacuum_on_memory_db(monkeypatch: pytest.MonkeyPatch):
    """Never run VACUUM against an in-memory SQLite database."""
    mem_engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=mem_engine)
    mem_session = sessionmaker(autocommit=False, autoflush=False, bind=mem_engine)()
    executed_sql: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        executed_sql.append(statement)

    try:
        create_initial_settings(mem_session)
        nl = create_newsletter(
            mem_session,
            NewsletterCreate(name="Mem NL", sender_emails=["mem@example.com"]),
        )
        assert nl is not None
        old_dt = datetime.now(UTC) - timedelta(days=30)
        for idx in range(10):
            create_entry(
                mem_session,
                EntryCreate(
                    subject=f"Mem Old {idx}",
                    body="<p>" + ("z" * 10000) + "</p>",
                    message_id=f"<mem-{idx}@t>",
                    received_at=old_dt,
                ),
                nl.id,
            )

        monkeypatch.setitem(settings.__dict__, "feed_retention_days", 7)
        event.listen(mem_engine, "before_cursor_execute", _capture)
        try:
            assert purge_old_entries(mem_session) == 10
        finally:
            event.remove(mem_engine, "before_cursor_execute", _capture)

        assert any("PRAGMA wal_checkpoint(TRUNCATE)" in sql for sql in executed_sql)
        assert not any(sql.strip().upper() == "VACUUM" for sql in executed_sql)
    finally:
        mem_session.close()
        mem_engine.dispose()


def test_purge_old_entries_survives_vacuum_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Return purged count even when post-purge VACUUM raises an error."""
    db_file = tmp_path / "vacuum_err.db"
    file_engine = create_engine(
        f"sqlite:///{db_file}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(bind=file_engine)
    session = sessionmaker(autocommit=False, autoflush=False, bind=file_engine)()

    def _fail_vacuum(conn, cursor, statement, parameters, context, executemany):
        if statement.strip().upper() == "VACUUM":
            raise RuntimeError("disk full")

    try:
        create_initial_settings(session)
        nl = create_newsletter(
            session,
            NewsletterCreate(name="Err NL", sender_emails=["err@example.com"]),
        )
        assert nl is not None
        old_dt = datetime.now(UTC) - timedelta(days=30)
        for idx in range(10):
            create_entry(
                session,
                EntryCreate(
                    subject=f"Err Old {idx}",
                    body="<p>" + ("q" * 10000) + "</p>",
                    message_id=f"<err-{idx}@t>",
                    received_at=old_dt,
                ),
                nl.id,
            )
        monkeypatch.setitem(settings.__dict__, "feed_retention_days", 7)
        event.listen(file_engine, "before_cursor_execute", _fail_vacuum)
        try:
            assert purge_old_entries(session) == 10
        finally:
            event.remove(file_engine, "before_cursor_execute", _fail_vacuum)
    finally:
        session.close()
        file_engine.dispose()


@patch("app.core.scheduler.SessionLocal")
@patch("app.core.scheduler.scheduler")
def test_scheduler_hardened_job_options(
    mock_scheduler, mock_session_local, db_session: Session
):
    """Configure overlap prevention, coalescing, and misfire grace times on scheduler jobs."""
    create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.test.com",
            imap_username="user@test.com",
            imap_password="secret",
            email_check_interval=15,
        ),
    )
    mock_session_local.return_value = db_session
    mock_scheduler.running = False

    from app.core.scheduler import start_scheduler_with_interval

    start_scheduler_with_interval()

    calls = mock_scheduler.add_job.call_args_list
    assert len(calls) == 2
    mock_scheduler.add_job.assert_any_call(
        ANY,
        "interval",
        minutes=15,
        id="email_check_job",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=300,
    )
    mock_scheduler.add_job.assert_any_call(
        ANY,
        "date",
        run_date=ANY,
        id="initial_email_check",
        replace_existing=True,
        misfire_grace_time=60,
    )
    mock_scheduler.start.assert_called_once()
