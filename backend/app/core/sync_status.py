"""Thread-safe tracking and persistence for background email synchronization status."""

import threading
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.models.sync_runs import SyncRun

logger = get_logger(__name__)

SyncState = Literal["idle", "running", "success", "error"]
SyncRunOutcome = Literal["success", "error"]

SYNC_HISTORY_LIMIT = 20
_MAX_ERROR_LENGTH = 2000


def _to_utc_iso(value: datetime | None) -> str | None:
    """Serialize a datetime as a UTC ISO-8601 string, treating naive values as UTC."""
    if value is None:
        return None
    utc_dt = (
        value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    )
    return utc_dt.isoformat()


def _ensure_aware_utc(value: datetime) -> datetime:
    """Normalize a datetime to timezone-aware UTC, treating naive values as UTC."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _to_naive_utc(value: datetime) -> datetime:
    """Normalize a datetime to naive UTC for database persistence."""
    return _ensure_aware_utc(value).replace(tzinfo=None)


class SyncRunSummary(BaseModel):
    """Summary of a single completed email synchronization run."""

    model_config = ConfigDict(frozen=True)

    id: int | None = None
    started_at: datetime
    finished_at: datetime | None = None
    status: SyncRunOutcome
    emails_processed: int = 0
    error: str | None = None

    @field_serializer("started_at", "finished_at", when_used="json")
    def serialize_timestamp(self, value: datetime | None) -> str | None:
        """Serialize run timestamps as UTC ISO-8601 strings in JSON output."""
        return _to_utc_iso(value)


class SyncStatus(BaseModel):
    """Snapshot of the most recent email synchronization run and recent history."""

    model_config = ConfigDict(frozen=True)

    is_running: bool = False
    last_run_at: datetime | None = None
    last_success_at: datetime | None = None
    last_status: SyncState = "idle"
    last_error: str | None = None
    last_emails_processed: int = 0
    consecutive_failures: int = 0
    recent_runs: list[SyncRunSummary] = Field(default_factory=list)

    @field_serializer("last_run_at", "last_success_at", when_used="json")
    def serialize_timestamp(self, value: datetime | None) -> str | None:
        """Serialize status timestamps as UTC ISO-8601 strings in JSON output."""
        return _to_utc_iso(value)


_lock = threading.Lock()
_status = SyncStatus()


def _persist_sync_run(
    db: Session,
    *,
    started_at: datetime,
    finished_at: datetime,
    status: SyncRunOutcome,
    emails_processed: int,
    error: str | None,
) -> int | None:
    """Persist a sync run row and prune older rows beyond SYNC_HISTORY_LIMIT."""
    try:
        run = SyncRun(
            started_at=_to_naive_utc(started_at),
            finished_at=_to_naive_utc(finished_at),
            status=status,
            emails_processed=emails_processed,
            error=error,
        )
        db.add(run)
        db.flush()
        run_id = run.id

        stale_ids = (
            db.execute(
                select(SyncRun.id)
                .order_by(SyncRun.id.desc())
                .offset(SYNC_HISTORY_LIMIT)
            )
            .scalars()
            .all()
        )
        if stale_ids:
            db.execute(delete(SyncRun).where(SyncRun.id.in_(stale_ids)))

        db.commit()
        return run_id
    except Exception as exc:
        db.rollback()
        logger.warning(f"Failed to persist sync run history: {exc}")
        return None


def record_sync_start() -> None:
    """Mark an email synchronization run as started."""
    global _status
    now = datetime.now(UTC)
    with _lock:
        _status = _status.model_copy(
            update={
                "is_running": True,
                "last_run_at": now,
                "last_status": "running",
                "last_error": None,
            }
        )


def record_sync_success(emails_processed: int, db: Session | None = None) -> None:
    """Record a successful email synchronization run and optionally persist history."""
    global _status
    now = datetime.now(UTC)
    processed = max(0, emails_processed)
    with _lock:
        started_at = (_status.last_run_at if _status.is_running else None) or now

    run_id = (
        _persist_sync_run(
            db,
            started_at=started_at,
            finished_at=now,
            status="success",
            emails_processed=processed,
            error=None,
        )
        if db is not None
        else None
    )

    summary = SyncRunSummary(
        id=run_id,
        started_at=started_at,
        finished_at=now,
        status="success",
        emails_processed=processed,
        error=None,
    )
    with _lock:
        recent_runs = [summary, *_status.recent_runs][:SYNC_HISTORY_LIMIT]
        _status = _status.model_copy(
            update={
                "is_running": False,
                "last_run_at": started_at,
                "last_success_at": now,
                "last_status": "success",
                "last_error": None,
                "last_emails_processed": processed,
                "consecutive_failures": 0,
                "recent_runs": recent_runs,
            }
        )


def record_sync_error(
    error: str, db: Session | None = None, emails_processed: int = 0
) -> int:
    """Record a failed email synchronization run and return consecutive failures."""
    global _status
    now = datetime.now(UTC)
    processed = max(0, emails_processed)
    truncated_error = error[:_MAX_ERROR_LENGTH]
    with _lock:
        started_at = (_status.last_run_at if _status.is_running else None) or now

    run_id = (
        _persist_sync_run(
            db,
            started_at=started_at,
            finished_at=now,
            status="error",
            emails_processed=processed,
            error=truncated_error,
        )
        if db is not None
        else None
    )

    summary = SyncRunSummary(
        id=run_id,
        started_at=started_at,
        finished_at=now,
        status="error",
        emails_processed=processed,
        error=truncated_error,
    )
    with _lock:
        consecutive_failures = _status.consecutive_failures + 1
        recent_runs = [summary, *_status.recent_runs][:SYNC_HISTORY_LIMIT]
        _status = _status.model_copy(
            update={
                "is_running": False,
                "last_run_at": started_at,
                "last_status": "error",
                "last_error": truncated_error,
                "last_emails_processed": processed,
                "consecutive_failures": consecutive_failures,
                "recent_runs": recent_runs,
            }
        )
        return consecutive_failures


def init_sync_status_from_db(db: Session) -> None:
    """Hydrate in-memory sync status and history from the newest persisted runs."""
    global _status
    rows = (
        db.execute(
            select(SyncRun).order_by(SyncRun.id.desc()).limit(SYNC_HISTORY_LIMIT)
        )
        .scalars()
        .all()
    )
    if not rows:
        with _lock:
            _status = SyncStatus()
        return

    recent_runs = [
        SyncRunSummary(
            id=row.id,
            started_at=_ensure_aware_utc(row.started_at),
            finished_at=_ensure_aware_utc(row.finished_at)
            if row.finished_at is not None
            else None,
            status="success" if row.status == "success" else "error",
            emails_processed=max(0, row.emails_processed),
            error=row.error,
        )
        for row in rows
    ]

    latest = recent_runs[0]
    last_success_at = next(
        (
            run.finished_at or run.started_at
            for run in recent_runs
            if run.status == "success"
        ),
        None,
    )
    consecutive_failures = 0
    for run in recent_runs:
        if run.status == "error":
            consecutive_failures += 1
        else:
            break

    with _lock:
        _status = SyncStatus(
            is_running=False,
            last_run_at=latest.started_at,
            last_success_at=last_success_at,
            last_status=latest.status,
            last_error=latest.error if latest.status == "error" else None,
            last_emails_processed=latest.emails_processed,
            consecutive_failures=consecutive_failures,
            recent_runs=recent_runs,
        )


def get_sync_status() -> SyncStatus:
    """Return the current email synchronization status snapshot."""
    with _lock:
        return _status


def reset_sync_status() -> None:
    """Reset email synchronization status back to its initial idle state."""
    global _status
    with _lock:
        _status = SyncStatus()
