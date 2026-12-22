import re
from datetime import UTC, datetime
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    TypeAdapter,
    ValidationError,
    field_serializer,
    field_validator,
)

from app.core.slug import sanitize_slug

_EMAIL_ADAPTER: TypeAdapter[EmailStr] = TypeAdapter(EmailStr)
_INVALID_EMAIL_MSG = "value is not a valid email address"
_TAG_PATTERN = re.compile(r"^[a-z0-9 _-]+$")
_MAX_TAGS = 20
_MAX_TAG_LENGTH = 40
_MAX_ICON_URL_LENGTH = 500
_MAX_STRIP_BEFORE_TEXT_LENGTH = 200
_MAX_STRIP_AFTER_TEXT_LENGTH = 200
_MAX_SUBJECT_STRIP_PREFIX_LENGTH = 120
_MAX_UNSUBSCRIBE_URL_LENGTH = 2048


def _validate_sender_email(value: str) -> str:
    """Validate and normalize an exact email address or local-part wildcard pattern."""
    if not isinstance(value, str) or not value or any(ch.isspace() for ch in value):
        raise ValueError(_INVALID_EMAIL_MSG)
    if "*" in value:
        parts = value.split("@")
        if len(parts) != 2:
            raise ValueError(_INVALID_EMAIL_MSG)
        local_part, domain = parts
        if not local_part or not domain or "*" in domain:
            raise ValueError(_INVALID_EMAIL_MSG)
        try:
            _EMAIL_ADAPTER.validate_python(f"placeholder@{domain}")
        except ValidationError as exc:
            raise ValueError(_INVALID_EMAIL_MSG) from exc
        return value.lower()
    try:
        validated = _EMAIL_ADAPTER.validate_python(value)
    except ValidationError as exc:
        raise ValueError(_INVALID_EMAIL_MSG) from exc
    return str(validated).lower()


SenderEmail = Annotated[str, AfterValidator(_validate_sender_email)]


def _normalize_sender_emails(emails: list[SenderEmail]) -> list[str]:
    """Lowercase and deduplicate sender email addresses while preserving order."""
    seen: set[str] = set()
    normalized: list[str] = []
    for raw_email in emails:
        lowered = raw_email.lower()
        if lowered not in seen:
            seen.add(lowered)
            normalized.append(lowered)
    return normalized


NormalizedSenderEmails = Annotated[
    list[SenderEmail], AfterValidator(_normalize_sender_emails)
]


class SenderBase(BaseModel):
    """Base schema for a sender."""

    email: SenderEmail


class Sender(SenderBase):
    """Schema for retrieving a sender with its ID and newsletter ID."""

    id: str
    newsletter_id: str

    model_config = ConfigDict(from_attributes=True)


class NewsletterBase(BaseModel):
    """Base schema for a newsletter."""

    name: str
    slug: str | None = None
    search_folder: str | None = None
    move_to_folder: str | None = None
    is_active: bool = True
    extract_content: bool = False
    tags: list[str] = Field(default_factory=list)
    subject_filter: str | None = None
    list_id_filter: str | None = None
    mark_as_read: bool | None = None
    keep_in_folder: bool = False
    icon_url: str | None = None
    strip_before_text: str | None = Field(
        default=None, max_length=_MAX_STRIP_BEFORE_TEXT_LENGTH
    )
    strip_after_text: str | None = None
    subject_strip_prefix: str | None = None

    @field_validator("slug")
    @classmethod
    def sanitize_slug_field(cls, v: str | None) -> str | None:
        """Sanitize slug and reject reserved identifiers."""
        sanitized = sanitize_slug(v)
        if sanitized == "all":
            raise ValueError("Slug 'all' is reserved")
        return sanitized

    @field_validator("keep_in_folder", mode="before")
    @classmethod
    def normalize_keep_in_folder(cls, v: object) -> object:
        """Normalize legacy NULL keep_in_folder values to False."""
        if v is None:
            return False
        return v

    @field_validator("tags", mode="before")
    @classmethod
    def normalize_tags(cls, v: object) -> list[str]:
        """Normalize tags from None, a comma-separated string, or a list of strings."""
        if v is None:
            return []
        if isinstance(v, str):
            raw_items: list[object] = list(v.split(","))
        elif isinstance(v, list):
            raw_items = v
        else:
            raise ValueError("Tags must be a list of strings or comma-separated string")

        seen: set[str] = set()
        normalized: list[str] = []
        for item in raw_items:
            if not isinstance(item, str):
                raise ValueError("Each tag must be a string")
            tag = item.strip().lower()
            if not tag:
                continue
            if len(tag) > _MAX_TAG_LENGTH:
                raise ValueError(f"Tag must be at most {_MAX_TAG_LENGTH} characters")
            if not _TAG_PATTERN.match(tag):
                raise ValueError(
                    f"Invalid tag '{tag}': only letters, numbers, spaces, underscores, and hyphens are allowed"
                )
            if tag not in seen:
                seen.add(tag)
                normalized.append(tag)
        if len(normalized) > _MAX_TAGS:
            raise ValueError(f"At most {_MAX_TAGS} tags are allowed")
        return normalized

    @field_validator("subject_filter", "list_id_filter")
    @classmethod
    def normalize_optional_filter(cls, v: str | None) -> str | None:
        """Trim optional filter strings and normalize blank values to None."""
        if v is None:
            return None
        stripped = v.strip()
        return stripped or None

    @field_validator("icon_url")
    @classmethod
    def validate_icon_url(cls, v: str | None) -> str | None:
        """Trim optional icon URLs, blanking empties and requiring http(s) <= 500 chars."""
        if v is None:
            return None
        stripped = v.strip()
        if not stripped:
            return None
        if len(stripped) > _MAX_ICON_URL_LENGTH:
            raise ValueError(
                f"Icon URL must be at most {_MAX_ICON_URL_LENGTH} characters"
            )
        if any(ch.isspace() for ch in stripped):
            raise ValueError("Icon URL must not contain whitespace")
        if not stripped.startswith(("http://", "https://")):
            raise ValueError("Icon URL must start with http:// or https://")
        parsed = urlsplit(stripped)
        if not parsed.netloc or not parsed.hostname:
            raise ValueError("Icon URL must include a valid host")
        return stripped

    @field_validator("strip_before_text", mode="before")
    @classmethod
    def validate_strip_before_text(cls, v: object) -> object:
        """Trim strip_before_text and normalize blank strings to None before length checks."""
        if v is None:
            return None
        if not isinstance(v, str):
            return v
        stripped = v.strip()
        if not stripped:
            return None
        return stripped

    @field_validator("strip_after_text")
    @classmethod
    def validate_strip_after_text(cls, v: str | None) -> str | None:
        """Trim strip_after_text, normalize blanks to None, and enforce max length."""
        if v is None:
            return None
        stripped = v.strip()
        if not stripped:
            return None
        if len(stripped) > _MAX_STRIP_AFTER_TEXT_LENGTH:
            raise ValueError(
                f"strip_after_text must be at most {_MAX_STRIP_AFTER_TEXT_LENGTH} characters"
            )
        return stripped

    @field_validator("subject_strip_prefix")
    @classmethod
    def validate_subject_strip_prefix(cls, v: str | None) -> str | None:
        """Trim subject_strip_prefix, normalize blanks to None, and enforce max length."""
        if v is None:
            return None
        stripped = v.strip()
        if not stripped:
            return None
        if len(stripped) > _MAX_SUBJECT_STRIP_PREFIX_LENGTH:
            raise ValueError(
                f"subject_strip_prefix must be at most {_MAX_SUBJECT_STRIP_PREFIX_LENGTH} characters"
            )
        return stripped


class NewsletterCreate(NewsletterBase):
    """Schema for creating a new newsletter."""

    sender_emails: NormalizedSenderEmails


class NewsletterUpdate(NewsletterBase):
    """Schema for updating an existing newsletter."""

    sender_emails: NormalizedSenderEmails


class Newsletter(NewsletterBase):
    """Schema for retrieving a newsletter with its ID, active status, senders, and entries count."""

    id: str
    senders: list[Sender] = Field(default_factory=list)
    entries_count: int
    last_received_at: datetime | None = None
    unsubscribe_url: str | None = Field(
        default=None, max_length=_MAX_UNSUBSCRIBE_URL_LENGTH
    )

    model_config = ConfigDict(from_attributes=True)

    @field_serializer("last_received_at", when_used="json")
    def serialize_last_received_at(self, value: datetime | None) -> str | None:
        """Serialize last_received_at as a UTC ISO-8601 string in JSON output."""
        if value is None:
            return None
        utc_dt = (
            value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        )
        return utc_dt.isoformat()


class PreviewExtractRequest(BaseModel):
    """Request body for previewing HTML sanitization and readability extraction."""

    html: str = Field(..., max_length=500_000)
    strip_before_text: str | None = Field(
        default=None, max_length=_MAX_STRIP_BEFORE_TEXT_LENGTH
    )
    strip_after_text: str | None = Field(
        default=None, max_length=_MAX_STRIP_AFTER_TEXT_LENGTH
    )

    @field_validator("strip_before_text", mode="before")
    @classmethod
    def validate_strip_before_text(cls, v: object) -> object:
        """Trim strip_before_text and normalize blank strings to None."""
        if v is None:
            return None
        if not isinstance(v, str):
            return v
        stripped = v.strip()
        return stripped or None


class PreviewExtractResponse(BaseModel):
    """Response body containing sanitized raw HTML and extracted HTML."""

    raw_sanitized: str
    extracted: str


class BackfillRequest(BaseModel):
    """Request body for backfilling recent emails from IMAP."""

    days: int = Field(default=7, ge=1, le=90)
    limit: int = Field(default=10, ge=1, le=50)


class BackfillResponse(BaseModel):
    """Response body summarizing an IMAP email backfill run."""

    checked: int
    ingested: int
    skipped_existing: int


class DeleteEntryResponse(BaseModel):
    """Response body confirming deletion of a newsletter entry."""

    deleted: bool
    id: str


class NewsletterConfigItem(NewsletterCreate):
    """Serializable newsletter configuration item for export and import."""


class NewsletterExportPayload(BaseModel):
    """Payload containing exported newsletter configurations."""

    version: int = 1
    exported_at: datetime
    newsletters: list[NewsletterConfigItem]

    @field_serializer("exported_at", when_used="json")
    def serialize_exported_at(self, value: datetime) -> str:
        """Serialize exported_at as a UTC ISO-8601 string in JSON output."""
        utc_dt = (
            value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        )
        return utc_dt.isoformat()


class NewsletterImportRequest(BaseModel):
    """Request body for importing newsletter configurations."""

    newsletters: list[NewsletterConfigItem] = Field(..., max_length=200)
    skip_existing: bool = True


class NewsletterImportResponse(BaseModel):
    """Response body summarizing a newsletter configuration import."""

    created: int
    skipped: int
    errors: list[str]


class ReextractResponse(BaseModel):
    """Response body summarizing a newsletter entry re-extraction run."""

    processed: int
    updated: int
    failed: int


class ReprocessRequest(BaseModel):
    """Request body for reprocessing recent emails for a newsletter from IMAP."""

    days: int = Field(default=30, ge=1, le=90)
    limit: int = Field(default=25, ge=1, le=100)


class ReprocessResponse(BaseModel):
    """Response body summarizing an IMAP feed reprocess run."""

    checked: int
    updated: int
    ingested: int
    folders_scanned: list[str]
