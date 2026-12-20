import datetime

from pydantic import BaseModel, ConfigDict, field_serializer


class EntryBase(BaseModel):
    """Base schema for an entry."""

    subject: str
    body: str
    message_id: str
    received_at: datetime.datetime | None = None


class EntryCreate(EntryBase):
    """Schema for creating a new entry."""

    pass


class Entry(EntryBase):
    """Schema for retrieving an entry with its ID and newsletter ID."""

    id: str
    newsletter_id: str
    received_at: datetime.datetime

    model_config = ConfigDict(from_attributes=True)

    @field_serializer("received_at", when_used="json")
    def serialize_received_at(self, value: datetime.datetime) -> str:
        """Serialize received_at as a UTC ISO-8601 string in JSON output."""
        utc_dt = (
            value.replace(tzinfo=datetime.UTC)
            if value.tzinfo is None
            else value.astimezone(datetime.UTC)
        )
        return utc_dt.isoformat()
