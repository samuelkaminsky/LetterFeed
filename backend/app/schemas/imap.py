"""Pydantic schemas for IMAP sender discovery and database statistics."""

from datetime import UTC, datetime

from pydantic import BaseModel, field_serializer


def _to_utc_isoformat(value: datetime) -> str:
    """Format a datetime as a UTC ISO-8601 string."""
    utc_dt = (
        value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    )
    return utc_dt.isoformat()


class DiscoveredSender(BaseModel):
    """Candidate newsletter sender discovered in an IMAP folder."""

    email: str
    name: str
    count: int
    latest_subject: str
    latest_date: datetime | None = None
    list_id: str | None = None
    has_unsubscribe: bool = False

    @field_serializer("latest_date", when_used="json")
    def serialize_latest_date(self, value: datetime | None) -> str | None:
        """Serialize latest_date as a UTC ISO-8601 string in JSON output."""
        if value is None:
            return None
        return _to_utc_isoformat(value)


class DiscoverSendersResponse(BaseModel):
    """Response body summarizing candidate senders discovered in an IMAP folder."""

    folder: str
    scanned_messages: int
    candidates: list[DiscoveredSender]


class DatabaseStats(BaseModel):
    """Aggregate database size and record counts for maintenance diagnostics."""

    database_size_bytes: int | None
    total_newsletters: int
    active_newsletters: int
    paused_newsletters: int
    total_entries: int
    oldest_entry_at: datetime | None = None
    newest_entry_at: datetime | None = None
    feed_retention_days: int | None

    @field_serializer("oldest_entry_at", "newest_entry_at", when_used="json")
    def serialize_entry_timestamp(self, value: datetime | None) -> str | None:
        """Serialize entry timestamps as UTC ISO-8601 strings in JSON output."""
        if value is None:
            return None
        return _to_utc_isoformat(value)
