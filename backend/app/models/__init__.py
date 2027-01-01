"""SQLAlchemy models for the database."""

from app.models.passkeys import Passkey
from app.models.sync_runs import SyncRun

__all__ = ["Passkey", "SyncRun"]
