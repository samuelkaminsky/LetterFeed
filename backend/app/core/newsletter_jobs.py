"""Thread-safe, process-local registry for asynchronous newsletter background jobs."""

import secrets
import threading
from collections import OrderedDict
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer

NewsletterJobKind = Literal["backfill", "reprocess"]
NewsletterJobState = Literal["running", "completed", "failed"]

_MAX_JOBS = 50
_MAX_ERROR_LENGTH = 2000
_JOB_ID_BYTES = 6  # 12 lowercase hex characters

__all__ = [
    "NewsletterJobKind",
    "NewsletterJobState",
    "NewsletterJobStatus",
    "complete_newsletter_job",
    "create_newsletter_job",
    "fail_newsletter_job",
    "get_latest_newsletter_job",
    "get_newsletter_job",
    "reset_newsletter_jobs",
    "update_newsletter_job",
]


def _to_utc_iso(value: datetime | None) -> str | None:
    """Serialize a datetime as a UTC ISO-8601 string, treating naive values as UTC."""
    if value is None:
        return None
    utc_dt = (
        value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    )
    return utc_dt.isoformat()


class NewsletterJobStatus(BaseModel):
    """Immutable snapshot of a newsletter backfill or reprocess background job."""

    model_config = ConfigDict(frozen=True)

    job_id: str
    kind: NewsletterJobKind
    newsletter_id: str
    status: NewsletterJobState = "running"
    checked: int = 0
    updated: int = 0
    ingested: int = 0
    skipped_existing: int = 0
    folders_scanned: list[str] = Field(default_factory=list)
    current_folder: str | None = None
    error: str | None = None
    started_at: datetime
    finished_at: datetime | None = None

    @field_serializer("started_at", "finished_at", when_used="json")
    def serialize_timestamp(self, value: datetime | None) -> str | None:
        """Serialize job timestamps as UTC ISO-8601 strings in JSON output."""
        return _to_utc_iso(value)


_lock = threading.Lock()
_jobs: OrderedDict[str, NewsletterJobStatus] = OrderedDict()
_job_order: dict[str, int] = {}
_next_order = 0


def _generate_job_id_locked() -> str:
    """Generate a unique 12-character hex job ID while holding ``_lock``."""
    job_id = secrets.token_hex(_JOB_ID_BYTES)
    while job_id in _jobs:
        job_id = secrets.token_hex(_JOB_ID_BYTES)
    return job_id


def create_newsletter_job(
    kind: NewsletterJobKind, newsletter_id: str
) -> NewsletterJobStatus:
    """Create and register a new running newsletter background job."""
    global _next_order
    now = datetime.now(UTC)
    with _lock:
        job_id = _generate_job_id_locked()
        job = NewsletterJobStatus(
            job_id=job_id,
            kind=kind,
            newsletter_id=newsletter_id,
            started_at=now,
        )
        _jobs[job_id] = job
        _next_order += 1
        _job_order[job_id] = _next_order

        while len(_jobs) > _MAX_JOBS:
            evicted_id, _ = _jobs.popitem(last=False)
            _job_order.pop(evicted_id, None)

        return job


def update_newsletter_job(
    job_id: str,
    *,
    checked: int | None = None,
    updated: int | None = None,
    ingested: int | None = None,
    skipped_existing: int | None = None,
    folders_scanned: list[str] | None = None,
    current_folder: str | None = None,
) -> NewsletterJobStatus | None:
    """Update progress counters and folder status for a running job."""
    with _lock:
        existing = _jobs.get(job_id)
        if existing is None:
            return None

        _jobs.move_to_end(job_id)
        if existing.status != "running":
            return existing

        updates: dict[str, object] = {}
        if checked is not None:
            updates["checked"] = max(0, checked)
        if updated is not None:
            updates["updated"] = max(0, updated)
        if ingested is not None:
            updates["ingested"] = max(0, ingested)
        if skipped_existing is not None:
            updates["skipped_existing"] = max(0, skipped_existing)
        if folders_scanned is not None:
            updates["folders_scanned"] = list(folders_scanned)
        if current_folder is not None:
            updates["current_folder"] = current_folder

        if not updates:
            return existing

        updated_job = existing.model_copy(update=updates)
        _jobs[job_id] = updated_job
        return updated_job


def complete_newsletter_job(
    job_id: str,
    *,
    checked: int,
    updated: int = 0,
    ingested: int = 0,
    skipped_existing: int = 0,
    folders_scanned: list[str] | None = None,
) -> NewsletterJobStatus | None:
    """Mark a registered newsletter job as completed with final counts."""
    now = datetime.now(UTC)
    with _lock:
        existing = _jobs.get(job_id)
        if existing is None:
            return None

        _jobs.move_to_end(job_id)
        if existing.status != "running":
            return existing

        updates: dict[str, object] = {
            "status": "completed",
            "checked": max(0, checked),
            "updated": max(0, updated),
            "ingested": max(0, ingested),
            "skipped_existing": max(0, skipped_existing),
            "current_folder": None,
            "error": None,
            "finished_at": now,
        }
        if folders_scanned is not None:
            updates["folders_scanned"] = list(folders_scanned)

        completed = existing.model_copy(update=updates)
        _jobs[job_id] = completed
        return completed


def fail_newsletter_job(job_id: str, error: str) -> NewsletterJobStatus | None:
    """Mark a registered newsletter job as failed with a bounded error message."""
    now = datetime.now(UTC)
    truncated_error = error[:_MAX_ERROR_LENGTH]
    with _lock:
        existing = _jobs.get(job_id)
        if existing is None:
            return None

        _jobs.move_to_end(job_id)
        if existing.status != "running":
            return existing

        failed = existing.model_copy(
            update={
                "status": "failed",
                "error": truncated_error,
                "current_folder": None,
                "finished_at": now,
            }
        )
        _jobs[job_id] = failed
        return failed


def get_newsletter_job(job_id: str) -> NewsletterJobStatus | None:
    """Return a registered job snapshot by ID, refreshing its LRU position."""
    with _lock:
        job = _jobs.get(job_id)
        if job is None:
            return None
        _jobs.move_to_end(job_id)
        return job


def get_latest_newsletter_job(
    newsletter_id: str, kind: NewsletterJobKind | None = None
) -> NewsletterJobStatus | None:
    """Return the most recently created job for a newsletter and optional kind."""
    with _lock:
        latest: NewsletterJobStatus | None = None
        latest_order = -1
        for job in _jobs.values():
            if job.newsletter_id != newsletter_id:
                continue
            if kind is not None and job.kind != kind:
                continue
            order = _job_order.get(job.job_id, -1)
            if order > latest_order:
                latest = job
                latest_order = order

        if latest is not None:
            _jobs.move_to_end(latest.job_id)
        return latest


def reset_newsletter_jobs() -> None:
    """Clear all tracked newsletter jobs and ordering state."""
    global _next_order
    with _lock:
        _jobs.clear()
        _job_order.clear()
        _next_order = 0
