from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    event,
)
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Mapped, Mapper, mapped_column, relationship

from app.core.database import Base
from app.core.sanitization import extract_lead_image_url, html_to_plain_summary

if TYPE_CHECKING:
    from app.models.newsletters import Newsletter


class Entry(Base):
    """Represents an entry (e.g., an email) associated with a newsletter."""

    __tablename__ = "entries"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    newsletter_id: Mapped[str | None] = mapped_column(
        String, ForeignKey("newsletters.id", ondelete="CASCADE"), nullable=True
    )
    subject: Mapped[str] = mapped_column(String, nullable=True)
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    received_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        index=True,
        nullable=True,
    )
    message_id: Mapped[str] = mapped_column(String, index=True, nullable=False)
    url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    summary: Mapped[str | None] = mapped_column(String(512), nullable=True)
    lead_image_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)

    newsletter: Mapped["Newsletter"] = relationship(
        "Newsletter", back_populates="entries"
    )

    __table_args__ = (
        UniqueConstraint(
            "message_id", "newsletter_id", name="uq_entry_message_newsletter"
        ),
        Index("ix_entries_newsletter_id_received_at", "newsletter_id", "received_at"),
    )


def _populate_entry_derived_fields(target: Entry) -> None:
    """Populate precomputed plain-text summary and lead image URL from body HTML."""
    if target.body:
        target.summary = html_to_plain_summary(target.body)
        target.lead_image_url = extract_lead_image_url(target.body)
    else:
        target.summary = None
        target.lead_image_url = None


@event.listens_for(Entry, "before_insert")
def _entry_before_insert(
    _mapper: Mapper[Entry], _connection: Connection, target: Entry
) -> None:
    """Precompute summary and lead image URL before inserting an Entry row."""
    _populate_entry_derived_fields(target)


@event.listens_for(Entry, "before_update")
def _entry_before_update(
    _mapper: Mapper[Entry], _connection: Connection, target: Entry
) -> None:
    """Recompute summary and lead image URL when an Entry's body changes on update."""
    if sa_inspect(target).attrs.body.history.has_changes():
        _populate_entry_derived_fields(target)
