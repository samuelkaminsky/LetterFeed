"""Thread-safe tracking for background email synchronization status."""

import threading
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

SyncState = Literal["idle", "running", "success", "error"]


class SyncStatus(BaseModel):
    """Snapshot of the most recent email synchronization run."""

    model_config = ConfigDict(frozen=True)

    is_running: bool = False
    last_run_at: datetime | None = None
    last_success_at: datetime | None = None
    last_status: SyncState = "idle"
    last_error: str | None = None
    last_emails_processed: int = 0


_lock = threading.Lock()
_status = SyncStatus()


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


def record_sync_success(emails_processed: int) -> None:
    """Record a successful email synchronization run."""
    global _status
    now = datetime.now(UTC)
    with _lock:
        _status = _status.model_copy(
            update={
                "is_running": False,
                "last_run_at": _status.last_run_at or now,
                "last_success_at": now,
                "last_status": "success",
                "last_error": None,
                "last_emails_processed": max(0, emails_processed),
            }
        )


def record_sync_error(error: str) -> None:
    """Record a failed email synchronization run."""
    global _status
    now = datetime.now(UTC)
    with _lock:
        _status = _status.model_copy(
            update={
                "is_running": False,
                "last_run_at": _status.last_run_at or now,
                "last_status": "error",
                "last_error": error,
            }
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
