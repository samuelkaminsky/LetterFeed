from datetime import UTC, datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.imap import (
    _test_imap_connection,
    advertises_capability,
    advertises_move,
    advertises_uidplus,
    get_folders,
    open_imap_connection,
    parse_imap_host_port,
)
from app.core.sync_status import (
    SYNC_HISTORY_LIMIT,
    SyncRunSummary,
    SyncStatus,
    get_sync_status,
    init_sync_status_from_db,
    record_sync_error,
    record_sync_start,
    record_sync_success,
    reset_sync_status,
)
from app.crud.settings import create_or_update_settings, get_settings
from app.models.settings import Settings as SettingsModel
from app.models.sync_runs import SyncRun
from app.schemas.newsletters import (
    BackfillRequest,
    BackfillResponse,
    PreviewExtractRequest,
)
from app.schemas.settings import SettingsCreate


@pytest.fixture(autouse=True)
def _reset_sync_state():
    """Keep global sync status isolated across tests."""
    reset_sync_status()
    yield
    reset_sync_status()


def test_sync_run_persistence_pruning_and_hydration(db_session: Session):
    """Persist sync runs, prune beyond SYNC_HISTORY_LIMIT, and hydrate on startup."""
    total_runs = SYNC_HISTORY_LIMIT + 5
    for idx in range(total_runs):
        record_sync_start()
        if idx % 3 == 0:
            failures = record_sync_error(
                f"err-{idx}", db=db_session, emails_processed=1
            )
            assert failures >= 1
        else:
            record_sync_success(idx, db=db_session)

    rows = (
        db_session.execute(select(SyncRun).order_by(SyncRun.id.asc())).scalars().all()
    )
    assert len(rows) == SYNC_HISTORY_LIMIT
    assert rows[-1].status == "error"
    assert rows[-1].error == f"err-{total_runs - 1}"
    assert rows[-1].emails_processed == 1
    assert rows[0].started_at.tzinfo is None

    live_status = get_sync_status()
    assert len(live_status.recent_runs) == SYNC_HISTORY_LIMIT
    assert live_status.consecutive_failures == 1
    assert live_status.last_emails_processed == 1
    assert live_status.last_status == "error"

    reset_sync_status()
    assert get_sync_status().last_status == "idle"

    init_sync_status_from_db(db_session)
    hydrated = get_sync_status()
    assert hydrated.is_running is False
    assert hydrated.last_status == "error"
    assert hydrated.last_error == f"err-{total_runs - 1}"
    assert hydrated.last_emails_processed == 1
    assert hydrated.consecutive_failures == 1
    assert hydrated.last_success_at is not None
    assert hydrated.last_run_at is not None
    assert hydrated.last_run_at.tzinfo == UTC
    assert hydrated.last_success_at.tzinfo == UTC
    assert len(hydrated.recent_runs) == SYNC_HISTORY_LIMIT
    assert hydrated.recent_runs[0].id == rows[-1].id
    assert hydrated.recent_runs[-1].id == rows[0].id


def test_sync_error_truncates_and_counts_consecutive_failures(db_session: Session):
    """Truncate long errors to 2000 chars and reset failure counter on success."""
    long_error = "x" * 2500
    assert record_sync_error(long_error, db=db_session) == 1
    assert record_sync_error("second failure", db=db_session, emails_processed=-3) == 2

    status = get_sync_status()
    assert status.consecutive_failures == 2
    assert status.last_emails_processed == 0
    assert status.last_error == "second failure"
    assert status.recent_runs[1].error is not None
    assert len(status.recent_runs[1].error) == 2000

    row = (
        db_session.execute(select(SyncRun).order_by(SyncRun.id.asc())).scalars().first()
    )
    assert row is not None
    assert row.error is not None
    assert len(row.error) == 2000

    record_sync_success(3, db=db_session)
    recovered = get_sync_status()
    assert recovered.consecutive_failures == 0
    assert recovered.last_status == "success"
    assert recovered.last_error is None
    assert recovered.last_emails_processed == 3


def test_sync_status_db_failure_rolls_back_without_breaking_memory():
    """DB persistence errors roll back cleanly and still update in-memory status."""
    broken_db = MagicMock(spec=Session)
    broken_db.commit.side_effect = RuntimeError("db locked")

    record_sync_start()
    record_sync_success(7, db=broken_db)
    broken_db.rollback.assert_called_once()
    assert get_sync_status().last_status == "success"
    assert get_sync_status().last_emails_processed == 7
    assert get_sync_status().recent_runs[0].id is None

    broken_db.reset_mock()
    assert record_sync_error("boom", db=broken_db) == 1
    broken_db.rollback.assert_called_once()
    assert get_sync_status().last_status == "error"
    assert get_sync_status().last_error == "boom"


def test_init_sync_status_from_empty_db(db_session: Session):
    """Hydrating from an empty sync_runs table resets status to idle."""
    record_sync_success(2)
    init_sync_status_from_db(db_session)
    status = get_sync_status()
    assert status.last_status == "idle"
    assert status.recent_runs == []
    assert status.consecutive_failures == 0


def test_sync_status_utc_json_serialization():
    """Serialize naive and offset datetimes as UTC ISO-8601 strings in JSON mode."""
    naive_start = datetime(2026, 12, 20, 12, 0, 0)
    offset_finish = datetime(
        2026, 12, 20, 8, 5, 0, tzinfo=timezone(timedelta(hours=-4))
    )
    summary = SyncRunSummary(
        id=1,
        started_at=naive_start,
        finished_at=offset_finish,
        status="success",
        emails_processed=2,
    )
    summary_json = summary.model_dump(mode="json")
    assert summary_json["started_at"] == "2026-12-20T12:00:00+00:00"
    assert summary_json["finished_at"] == "2026-12-20T12:05:00+00:00"

    status = SyncStatus(
        last_run_at=naive_start,
        last_success_at=offset_finish,
        last_status="success",
        recent_runs=[summary],
    )
    status_json = status.model_dump(mode="json")
    assert status_json["last_run_at"] == "2026-12-20T12:00:00+00:00"
    assert status_json["last_success_at"] == "2026-12-20T12:05:00+00:00"
    assert status_json["recent_runs"][0]["started_at"] == "2026-12-20T12:00:00+00:00"


@pytest.mark.parametrize(
    ("raw_server", "default_port", "expected"),
    [
        ("imap.example.com", 993, ("imap.example.com", 993)),
        ("imap.example.com", 143, ("imap.example.com", 143)),
        ("imap.example.com:1143", 993, ("imap.example.com", 1143)),
        ("  imap.example.com:995  ", 143, ("imap.example.com", 995)),
        ("[::1]:1143", 993, ("::1", 1143)),
        ("[::1]", 143, ("::1", 143)),
        ("::1", 993, ("::1", 993)),
    ],
)
def test_parse_imap_host_port_valid(
    raw_server: str, default_port: int, expected: tuple[str, int]
):
    """Parse plain hosts, host:port strings, and IPv6 literals."""
    assert parse_imap_host_port(raw_server, default_port=default_port) == expected


@pytest.mark.parametrize(
    ("raw_server", "default_port"),
    [
        ("", 993),
        ("   ", 993),
        ("imap.example.com:0", 993),
        ("imap.example.com:65536", 993),
        ("imap.example.com:abc", 993),
        ("imap.example.com:", 993),
        (":1143", 993),
        ("[::1", 993),
        ("[]", 993),
        ("[::1]:", 993),
        ("[::1]:99999", 993),
        ("[::1]extra", 993),
        ("imap.example.com", 0),
        ("imap.example.com", 70000),
    ],
)
def test_parse_imap_host_port_invalid(raw_server: str, default_port: int):
    """Reject empty addresses, malformed IPv6 syntax, and out-of-range ports."""
    with pytest.raises(ValueError):
        parse_imap_host_port(raw_server, default_port=default_port)


@patch("app.core.imap.imaplib.IMAP4_SSL")
@patch("app.core.imap.imaplib.IMAP4")
def test_open_imap_connection_ssl(mock_imap4, mock_imap4_ssl):
    """Open implicit SSL connection using parsed host and port."""
    conn = open_imap_connection("imap.example.com:1993", port=993, timeout=10)
    assert conn is mock_imap4_ssl.return_value
    mock_imap4_ssl.assert_called_once_with("imap.example.com", port=1993, timeout=10)
    mock_imap4.assert_not_called()


@patch("app.core.imap.ssl.create_default_context")
@patch("app.core.imap.imaplib.IMAP4_SSL")
@patch("app.core.imap.imaplib.IMAP4")
def test_open_imap_connection_starttls(mock_imap4, mock_imap4_ssl, mock_ssl_ctx):
    """Open plain IMAP4 connection and upgrade with STARTTLS."""
    conn = open_imap_connection("[::1]:1143", port=143, use_starttls=True, timeout=20)
    assert conn is mock_imap4.return_value
    mock_imap4.assert_called_once_with("::1", port=1143, timeout=20)
    mock_imap4.return_value.starttls.assert_called_once_with(
        ssl_context=mock_ssl_ctx.return_value
    )
    mock_imap4_ssl.assert_not_called()


@patch("app.core.imap.ssl.create_default_context")
@patch("app.core.imap.imaplib.IMAP4")
def test_open_imap_connection_starttls_failure_shuts_down_socket(
    mock_imap4, mock_ssl_ctx
):
    """Shut down the socket and re-raise when STARTTLS negotiation fails."""
    mock_imap4.return_value.starttls.side_effect = OSError("tls failed")
    with pytest.raises(OSError, match="tls failed"):
        open_imap_connection("127.0.0.1", port=1143, use_starttls=True)
    mock_imap4.return_value.shutdown.assert_called_once_with()


@patch("app.core.imap.open_imap_connection")
def test_imap_helpers_forward_port_and_starttls(mock_open):
    """Forward port and use_starttls through _test_imap_connection and get_folders."""
    mail = mock_open.return_value
    mail.login.return_value = ("OK", [b"logged in"])
    mail.list.return_value = ("OK", [b'(\\HasNoChildren) "/" "INBOX"'])
    mail.capabilities = ("IMAP4REV1",)
    mail.capability.return_value = ("OK", [b"IMAP4REV1"])

    ok, msg = _test_imap_connection(
        "127.0.0.1", "user", "secret", port=1143, use_starttls=True
    )
    assert ok is True
    assert msg == "Connection successful"
    mock_open.assert_called_with("127.0.0.1", port=1143, use_starttls=True, timeout=15)

    mock_open.reset_mock()
    folders = get_folders("127.0.0.1", "user", "secret", port=1143, use_starttls=True)
    assert folders == ["INBOX"]
    mock_open.assert_called_with("127.0.0.1", port=1143, use_starttls=True, timeout=15)


def test_advertises_capability_and_move():
    """Detect MOVE from cached capabilities, post-login refresh, or absence."""
    cached_mail = MagicMock()
    cached_mail.capabilities = ("IMAP4REV1", "move")
    assert advertises_move(cached_mail) is True
    cached_mail.capability.assert_not_called()

    refreshed_mail = MagicMock()
    refreshed_mail.capabilities = ("IMAP4REV1",)
    refreshed_mail.capability.return_value = ("OK", [b"IMAP4rev1 MOVE IDLE"])
    assert advertises_move(refreshed_mail) is True

    unsupported_mail = MagicMock()
    unsupported_mail.capabilities = ("IMAP4REV1",)
    unsupported_mail.capability.return_value = ("OK", [b"IMAP4rev1 IDLE"])
    assert advertises_move(unsupported_mail) is False

    failing_mail = MagicMock()
    failing_mail.capabilities = ()
    failing_mail.capability.side_effect = OSError("boom")
    assert advertises_capability(failing_mail, "MOVE") is False


def test_preview_extract_and_backfill_schema_bounds():
    """Enforce length and range bounds on PreviewExtractRequest and BackfillRequest."""
    assert len(PreviewExtractRequest(html="a" * 500_000).html) == 500_000
    with pytest.raises(ValidationError):
        PreviewExtractRequest(html="a" * 500_001)

    default_req = BackfillRequest()
    assert default_req.days == 7
    assert default_req.limit == 10
    assert BackfillRequest(days=1, limit=1).days == 1
    assert BackfillRequest(days=90, limit=50).limit == 50

    with pytest.raises(ValidationError):
        BackfillRequest(days=0)
    with pytest.raises(ValidationError):
        BackfillRequest(days=91)
    with pytest.raises(ValidationError):
        BackfillRequest(limit=0)
    with pytest.raises(ValidationError):
        BackfillRequest(limit=51)

    resp = BackfillResponse(checked=10, ingested=3, skipped_existing=7)
    assert resp.model_dump() == {
        "checked": 10,
        "ingested": 3,
        "skipped_existing": 7,
    }


def test_settings_imap_port_and_starttls_crud_and_validation(db_session: Session):
    """Persist, default, and validate imap_port and imap_use_starttls settings."""
    with pytest.raises(ValidationError):
        SettingsCreate(imap_server="imap.test.com", imap_username="u", imap_port=0)
    with pytest.raises(ValidationError):
        SettingsCreate(imap_server="imap.test.com", imap_username="u", imap_port=65536)

    created = create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="127.0.0.1",
            imap_username="bridge@local",
            imap_password="pw",
            imap_port=1143,
            imap_use_starttls=True,
        ),
    )
    assert created.imap_port == 1143
    assert created.imap_use_starttls is True

    db_row = db_session.query(SettingsModel).first()
    assert db_row is not None
    db_row.imap_port = None
    db_row.imap_use_starttls = None
    db_session.commit()

    fetched = get_settings(db_session)
    assert fetched.imap_port == 993
    assert fetched.imap_use_starttls is False


def test_advertises_capability_multiline_and_uidplus():
    """Detect capabilities across multi-line CAPABILITY responses and detect UIDPLUS."""
    multiline_mail = MagicMock()
    multiline_mail.capabilities = ("IMAP4REV1",)
    multiline_mail.capability.return_value = (
        "OK",
        [b"IMAP4rev1 IDLE", b"UIDPLUS MOVE"],
    )
    assert advertises_capability(multiline_mail, "MOVE") is True
    assert advertises_uidplus(multiline_mail) is True
    assert multiline_mail.capability.call_count == 1

    no_uidplus_mail = MagicMock()
    no_uidplus_mail.capabilities = ("IMAP4REV1",)
    no_uidplus_mail.capability.return_value = ("OK", [b"IMAP4rev1 IDLE"])
    assert advertises_uidplus(no_uidplus_mail) is False

    cached_uidplus_mail = MagicMock()
    cached_uidplus_mail.capabilities = ("IMAP4REV1", "uidplus")
    assert advertises_uidplus(cached_uidplus_mail) is True
    cached_uidplus_mail.capability.assert_not_called()

    empty_reply_mail = MagicMock()
    empty_reply_mail.capabilities = ("IMAP4REV1",)
    empty_reply_mail.capability.return_value = ("OK", [None])
    assert advertises_capability(empty_reply_mail, "MOVE") is False
    assert empty_reply_mail.capabilities == ("IMAP4REV1",)
