from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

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

    newsletter: Mapped["Newsletter"] = relationship(
        "Newsletter", back_populates="entries"
    )

    __table_args__ = (
        UniqueConstraint(
            "message_id", "newsletter_id", name="uq_entry_message_newsletter"
        ),
        Index("ix_entries_newsletter_id_received_at", "newsletter_id", "received_at"),
    )
