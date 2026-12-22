from typing import TYPE_CHECKING

from sqlalchemy import Boolean, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base

if TYPE_CHECKING:
    from app.models.entries import Entry


class Newsletter(Base):
    """Represents a newsletter, which can have multiple senders and entries."""

    __tablename__ = "newsletters"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    slug: Mapped[str | None] = mapped_column(
        String, unique=True, index=True, nullable=True
    )
    name: Mapped[str] = mapped_column(String, nullable=True)
    search_folder: Mapped[str | None] = mapped_column(String, nullable=True)
    move_to_folder: Mapped[str | None] = mapped_column(String, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=True)
    extract_content: Mapped[bool] = mapped_column(Boolean, default=False, nullable=True)
    tags: Mapped[str | None] = mapped_column(String, nullable=True)
    subject_filter: Mapped[str | None] = mapped_column(String, nullable=True)
    list_id_filter: Mapped[str | None] = mapped_column(String, nullable=True)
    mark_as_read: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, default=None
    )
    keep_in_folder: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, default=False
    )
    icon_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    strip_before_text: Mapped[str | None] = mapped_column(String(200), nullable=True)
    strip_after_text: Mapped[str | None] = mapped_column(String(200), nullable=True)
    subject_strip_prefix: Mapped[str | None] = mapped_column(String(120), nullable=True)
    unsubscribe_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)

    senders: Mapped[list["Sender"]] = relationship(
        "Sender",
        back_populates="newsletter",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    entries: Mapped[list["Entry"]] = relationship(
        "Entry",
        back_populates="newsletter",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class Sender(Base):
    """Represents an email sender associated with a newsletter."""

    __tablename__ = "senders"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    email: Mapped[str] = mapped_column(String, index=True, nullable=False)
    newsletter_id: Mapped[str] = mapped_column(
        String, ForeignKey("newsletters.id", ondelete="CASCADE"), nullable=False
    )

    newsletter: Mapped["Newsletter"] = relationship(
        "Newsletter", back_populates="senders"
    )

    __table_args__ = (
        UniqueConstraint("email", "newsletter_id", name="uq_sender_email_newsletter"),
    )
