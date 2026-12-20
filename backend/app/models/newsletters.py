from sqlalchemy import Boolean, Column, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import relationship

from app.core.database import Base


class Newsletter(Base):
    """Represents a newsletter, which can have multiple senders and entries."""

    __tablename__ = "newsletters"

    id = Column(String, primary_key=True)
    slug = Column(String, unique=True, index=True, nullable=True)
    name = Column(String)
    search_folder = Column(String, nullable=True)
    move_to_folder = Column(String, nullable=True)
    is_active = Column(Boolean, default=True)
    extract_content = Column(Boolean, default=False)
    tags = Column(String, nullable=True)
    subject_filter = Column(String, nullable=True)
    list_id_filter = Column(String, nullable=True)

    senders = relationship(
        "Sender",
        back_populates="newsletter",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    entries = relationship(
        "Entry",
        back_populates="newsletter",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class Sender(Base):
    """Represents an email sender associated with a newsletter."""

    __tablename__ = "senders"

    id = Column(String, primary_key=True)
    email = Column(String, index=True, nullable=False)
    newsletter_id = Column(
        String, ForeignKey("newsletters.id", ondelete="CASCADE"), nullable=False
    )

    newsletter = relationship("Newsletter", back_populates="senders")

    __table_args__ = (
        UniqueConstraint("email", "newsletter_id", name="uq_sender_email_newsletter"),
    )
