from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class Settings(Base):
    """Represents application settings."""

    __tablename__ = "settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    imap_server: Mapped[str | None] = mapped_column(String, nullable=True, default="")
    imap_port: Mapped[int | None] = mapped_column(Integer, default=993, nullable=True)
    imap_use_starttls: Mapped[bool | None] = mapped_column(
        Boolean, default=False, nullable=True
    )
    imap_idle_enabled: Mapped[bool | None] = mapped_column(
        Boolean, default=False, nullable=True
    )
    imap_username: Mapped[str | None] = mapped_column(String, nullable=True, default="")
    imap_password: Mapped[str | None] = mapped_column(String, nullable=True)
    search_folder: Mapped[str | None] = mapped_column(
        String, default="INBOX", nullable=True
    )
    move_to_folder: Mapped[str | None] = mapped_column(String, nullable=True)
    mark_as_read: Mapped[bool | None] = mapped_column(
        Boolean, default=False, nullable=True
    )
    email_check_interval: Mapped[int | None] = mapped_column(
        Integer, default=15, nullable=True
    )  # Interval in minutes
    auto_add_new_senders: Mapped[bool | None] = mapped_column(
        Boolean, default=False, nullable=True
    )
    auth_username: Mapped[str | None] = mapped_column(String, nullable=True)
    auth_password_hash: Mapped[str | None] = mapped_column(String, nullable=True)
    webauthn_user_id: Mapped[str | None] = mapped_column(String, nullable=True)
    master_feed_token: Mapped[str | None] = mapped_column(String, nullable=True)
    metadata_version: Mapped[str | None] = mapped_column(String, nullable=True)
    metadata_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
