import datetime
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, field_serializer, field_validator

_MAX_ENTRY_URL_LENGTH = 2048


class EntryBase(BaseModel):
    """Base schema for an entry."""

    subject: str
    body: str
    message_id: str
    received_at: datetime.datetime | None = None
    url: str | None = None

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str | None) -> str | None:
        """Trim optional URLs, blanking empties and requiring http(s) <= 2048 chars."""
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            return None
        if len(stripped) > _MAX_ENTRY_URL_LENGTH:
            raise ValueError(f"URL must be at most {_MAX_ENTRY_URL_LENGTH} characters")
        if not stripped.startswith(("http://", "https://")):
            raise ValueError("URL must start with http:// or https://")
        parsed = urlsplit(stripped)
        if not parsed.netloc:
            raise ValueError("URL must include a valid host")
        return stripped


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


class EntrySearchResult(BaseModel):
    """Schema for a single full-text search entry result."""

    id: str
    newsletter_id: str
    newsletter_name: str
    subject: str
    body: str
    snippet: str
    received_at: datetime.datetime | None = None
    url: str | None = None

    model_config = ConfigDict(from_attributes=True)

    @field_serializer("received_at", when_used="json")
    def serialize_received_at(self, value: datetime.datetime | None) -> str | None:
        """Serialize received_at as a UTC ISO-8601 string in JSON output."""
        if value is None:
            return None
        utc_dt = (
            value.replace(tzinfo=datetime.UTC)
            if value.tzinfo is None
            else value.astimezone(datetime.UTC)
        )
        return utc_dt.isoformat()


class EntrySearchResponse(BaseModel):
    """Paginated response schema for full-text entry search."""

    query: str
    total: int
    limit: int
    offset: int
    results: list[EntrySearchResult]
