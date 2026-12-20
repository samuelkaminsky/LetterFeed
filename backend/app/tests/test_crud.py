import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.crud.entries import create_entry, get_all_entries, get_entries_by_newsletter
from app.crud.newsletters import (
    create_newsletter,
    get_newsletter_by_identifier,
    get_newsletters,
    update_newsletter,
)
from app.crud.settings import create_or_update_settings, get_settings
from app.models.entries import Entry
from app.models.newsletters import Sender
from app.models.settings import Settings as SettingsModel
from app.schemas.entries import EntryCreate
from app.schemas.newsletters import NewsletterCreate, NewsletterUpdate
from app.schemas.settings import SettingsCreate


def test_create_or_update_settings(db_session: Session):
    """Test creating or updating settings."""
    settings_data = SettingsCreate(
        imap_server="imap.test.com",
        imap_username="test@test.com",
        imap_password="password",
        search_folder="INBOX",
        move_to_folder="Archive",
        mark_as_read=True,
        auth_username="user",
        auth_password="password",
    )
    settings = create_or_update_settings(db_session, settings_data)
    assert settings.imap_server == "imap.test.com"
    assert settings.mark_as_read
    assert settings.auth_username == "user"

    # check password hash
    from app.models.settings import Settings as SettingsModel

    db_settings = db_session.query(SettingsModel).first()
    assert db_settings.auth_password_hash is not None

    updated_settings_data = SettingsCreate(
        imap_server="imap.updated.com",
        imap_username="updated@test.com",
        imap_password="new_password",
        search_folder="Inbox",
        move_to_folder=None,
        mark_as_read=False,
        auth_username="new_user",
    )
    updated_settings = create_or_update_settings(db_session, updated_settings_data)
    assert updated_settings.imap_server == "imap.updated.com"
    assert not updated_settings.mark_as_read
    assert updated_settings.move_to_folder is None
    assert updated_settings.auth_username == "new_user"


def test_get_settings(db_session: Session):
    """Test getting settings."""
    settings_data = SettingsCreate(
        imap_server="imap.get.com",
        imap_username="get@test.com",
        imap_password="get_password",
        search_folder="INBOX",
        move_to_folder=None,
        mark_as_read=False,
    )
    create_or_update_settings(db_session, settings_data)
    settings = get_settings(db_session)
    assert settings.imap_server == "imap.get.com"


def test_get_settings_with_env_override(db_session: Session):
    """Test getting settings with environment variable override."""
    # 1. Create initial settings in the database
    db_settings_data = SettingsCreate(
        imap_server="db.imap.com",
        imap_username="db_user",
        imap_password="db_pass",
        email_check_interval=15,
        auth_username="db_user",
        auth_password="db_password",
    )
    create_or_update_settings(db_session, db_settings_data)

    # 2. Patch the env_settings to simulate environment variables
    with patch("app.crud.settings.env_settings") as mock_env_settings:
        mock_env_settings.model_dump.return_value = {
            "imap_server": "env.imap.com",
            "imap_username": "env_user",
            "imap_password": "env_pass",
            "email_check_interval": 30,
            "auth_username": "env_auth_user",
            "auth_password": "env_auth_password",
        }
        mock_env_settings.imap_password = "env_pass"
        mock_env_settings.auth_password = "env_auth_password"

        # 3. Call get_settings and assert the override
        settings = get_settings(db_session, with_password=True)
        assert settings.imap_server == "env.imap.com"
        assert settings.imap_username == "env_user"
        assert settings.imap_password == "env_pass"
        assert settings.email_check_interval == 30
        assert settings.auth_username == "env_auth_user"
        assert "imap_server" in settings.locked_fields
        assert "imap_username" in settings.locked_fields
        assert "auth_username" in settings.locked_fields

        # 4. Call create_or_update_settings and assert that locked fields are not updated
        update_data = SettingsCreate(
            imap_server="new.imap.com",
            imap_username="new_user",
            imap_password="new_pass",
            email_check_interval=45,
            auth_username="new_auth_user",
            auth_password="new_auth_password",
        )
        updated_settings = create_or_update_settings(db_session, update_data)
        assert updated_settings.imap_server == "env.imap.com"  # Should not change
        assert updated_settings.imap_username == "env_user"  # Should not change
        assert updated_settings.email_check_interval == 30  # Should not change
        assert updated_settings.auth_username == "env_auth_user"  # Should not change


def test_create_newsletter(db_session: Session):
    """Test creating a newsletter."""
    unique_email = f"sender_{uuid.uuid4()}@test.com"
    newsletter_data = NewsletterCreate(
        name="Test Newsletter 1", sender_emails=[unique_email]
    )
    newsletter = create_newsletter(db_session, newsletter_data)
    assert newsletter.name == "Test Newsletter 1"
    assert newsletter.is_active
    assert len(newsletter.senders) == 1
    assert newsletter.senders[0].email == unique_email


def test_create_newsletter_with_move_to_folder(db_session: Session):
    """Test creating a newsletter with the move_to_folder attribute."""
    unique_email = f"sender_{uuid.uuid4()}@test.com"
    newsletter_data = NewsletterCreate(
        name="Test Newsletter with Folder",
        sender_emails=[unique_email],
        move_to_folder="Archive/Test",
        extract_content=True,
    )
    newsletter = create_newsletter(db_session, newsletter_data)
    retrieved_newsletter = get_newsletter_by_identifier(db_session, newsletter.id)

    assert retrieved_newsletter.name == "Test Newsletter with Folder"
    assert retrieved_newsletter.move_to_folder == "Archive/Test"
    assert retrieved_newsletter.extract_content is True


def test_create_newsletter_with_search_folder(db_session: Session):
    """Test creating and updating a newsletter with the search_folder attribute."""
    unique_email = f"sender_{uuid.uuid4()}@test.com"
    newsletter_data = NewsletterCreate(
        name="Test Newsletter with Search Folder",
        sender_emails=[unique_email],
        search_folder="CustomInbox",
    )
    newsletter = create_newsletter(db_session, newsletter_data)
    retrieved_newsletter = get_newsletter_by_identifier(db_session, newsletter.id)

    assert retrieved_newsletter.name == "Test Newsletter with Search Folder"
    assert retrieved_newsletter.search_folder == "CustomInbox"

    # Test updating the search_folder
    from app.crud.newsletters import update_newsletter
    from app.schemas.newsletters import NewsletterUpdate

    update_data = NewsletterUpdate(
        name=newsletter.name,
        sender_emails=[unique_email],
        search_folder="UpdatedCustomInbox",
    )
    updated_newsletter = update_newsletter(db_session, newsletter.id, update_data)
    assert updated_newsletter.search_folder == "UpdatedCustomInbox"


def test_get_newsletter_by_identifier(db_session: Session):
    """Test getting a single newsletter."""
    unique_email = f"sender_{uuid.uuid4()}@test.com"
    newsletter_data = NewsletterCreate(
        name="Test Newsletter 2", sender_emails=[unique_email]
    )
    created_newsletter = create_newsletter(db_session, newsletter_data)
    newsletter = get_newsletter_by_identifier(db_session, created_newsletter.id)
    assert newsletter.name == "Test Newsletter 2"
    assert len(newsletter.senders) == 1
    assert newsletter.senders[0].email == unique_email


def test_get_newsletters(db_session: Session):
    """Test getting multiple newsletters."""
    create_newsletter(
        db_session,
        NewsletterCreate(
            name="Test Newsletter 3", sender_emails=[f"sender_{uuid.uuid4()}@test.com"]
        ),
    )
    create_newsletter(
        db_session,
        NewsletterCreate(
            name="Test Newsletter 4", sender_emails=[f"sender_{uuid.uuid4()}@test.com"]
        ),
    )
    newsletters = get_newsletters(db_session)
    assert len(newsletters) >= 2


def test_create_entry(db_session: Session):
    """Test creating a newsletter entry."""
    unique_email = f"sender_{uuid.uuid4()}@test.com"
    newsletter_data = NewsletterCreate(
        name="Test Newsletter 5", sender_emails=[unique_email]
    )
    newsletter = create_newsletter(db_session, newsletter_data)
    entry_data = EntryCreate(
        subject="Test Subject",
        body="Test Body",
        message_id=f"<{uuid.uuid4()}@test.com>",
    )
    entry = create_entry(db_session, entry_data, newsletter.id)
    assert entry.subject == "Test Subject"
    assert entry.newsletter_id == newsletter.id


def test_get_entries_by_newsletter(db_session: Session):
    """Test getting entries for a newsletter."""
    unique_email = f"sender_{uuid.uuid4()}@test.com"
    newsletter_data = NewsletterCreate(
        name="Test Newsletter 6", sender_emails=[unique_email]
    )
    newsletter = create_newsletter(db_session, newsletter_data)
    create_entry(
        db_session,
        EntryCreate(
            subject="Entry 1", body="Body 1", message_id=f"<{uuid.uuid4()}@test.com>"
        ),
        newsletter.id,
    )
    create_entry(
        db_session,
        EntryCreate(
            subject="Entry 2", body="Body 2", message_id=f"<{uuid.uuid4()}@test.com>"
        ),
        newsletter.id,
    )
    entries = get_entries_by_newsletter(db_session, newsletter.id)
    assert len(entries) == 2
    assert entries[0].subject == "Entry 2"


def test_update_newsletter(db_session: Session):
    """Test updating a newsletter."""
    unique_email = f"sender_{uuid.uuid4()}@test.com"
    newsletter_data = NewsletterCreate(
        name="Newsletter to Update",
        sender_emails=[unique_email],
        move_to_folder="OldFolder",
        extract_content=False,
    )
    newsletter = create_newsletter(db_session, newsletter_data)

    from app.schemas.newsletters import NewsletterUpdate

    updated_email = f"updated_sender_{uuid.uuid4()}@test.com"
    updated_newsletter_data = NewsletterUpdate(
        name="Updated Newsletter",
        sender_emails=[updated_email],
        move_to_folder="NewFolder",
        extract_content=True,
    )
    from app.crud.newsletters import update_newsletter

    updated_newsletter = update_newsletter(
        db_session, newsletter.id, updated_newsletter_data
    )

    assert updated_newsletter.name == "Updated Newsletter"
    assert len(updated_newsletter.senders) == 1
    assert updated_newsletter.senders[0].email == updated_email
    assert updated_newsletter.move_to_folder == "NewFolder"
    assert updated_newsletter.extract_content is True


def test_delete_newsletter(db_session: Session):
    """Test deleting a newsletter."""
    unique_email = f"sender_{uuid.uuid4()}@test.com"
    newsletter_data = NewsletterCreate(
        name="Newsletter to Delete", sender_emails=[unique_email]
    )
    newsletter = create_newsletter(db_session, newsletter_data)

    from app.crud.newsletters import delete_newsletter

    deleted_newsletter = delete_newsletter(db_session, newsletter.id)

    assert deleted_newsletter.id == newsletter.id
    assert deleted_newsletter.name == "Newsletter to Delete"

    # Verify it's actually deleted
    from app.crud.newsletters import get_newsletter_by_identifier

    assert get_newsletter_by_identifier(db_session, newsletter.id) is None


def test_create_multiple_entries_have_different_timestamps(db_session: Session):
    """Test that multiple entries for the same newsletter have different timestamps."""
    newsletter_data = NewsletterCreate(
        name="Timestamp Test Newsletter",
        sender_emails=[f"sender_{uuid.uuid4()}@test.com"],
    )
    newsletter = create_newsletter(db_session, newsletter_data)
    t1 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
    t2 = t1 + timedelta(seconds=1)
    entry_data_1 = EntryCreate(
        subject="Entry 1",
        body="Body 1",
        message_id=f"<{uuid.uuid4()}@test.com>",
        received_at=t1,
    )
    entry1 = create_entry(db_session, entry_data_1, newsletter.id)

    entry_data_2 = EntryCreate(
        subject="Entry 2",
        body="Body 2",
        message_id=f"<{uuid.uuid4()}@test.com>",
        received_at=t2,
    )
    entry2 = create_entry(db_session, entry_data_2, newsletter.id)

    assert entry1.received_at != entry2.received_at


def test_get_all_entries(db_session: Session):
    """Test getting all entries from all newsletters."""
    # Create two newsletters
    newsletter1 = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Newsletter One", sender_emails=[f"one_{uuid.uuid4()}@test.com"]
        ),
    )
    newsletter2 = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Newsletter Two", sender_emails=[f"two_{uuid.uuid4()}@test.com"]
        ),
    )

    base_time = datetime.now(UTC) - timedelta(seconds=10)
    # Create entries for both with explicit chronological timestamps
    entry1 = create_entry(
        db_session,
        EntryCreate(
            subject="Entry 1",
            body="Body 1",
            message_id=f"<{uuid.uuid4()}@test.com>",
            received_at=base_time,
        ),
        newsletter1.id,
    )
    entry2 = create_entry(
        db_session,
        EntryCreate(
            subject="Entry 2",
            body="Body 2",
            message_id=f"<{uuid.uuid4()}@test.com>",
            received_at=base_time + timedelta(seconds=1),
        ),
        newsletter2.id,
    )
    entry3 = create_entry(
        db_session,
        EntryCreate(
            subject="Entry 3",
            body="Body 3",
            message_id=f"<{uuid.uuid4()}@test.com>",
            received_at=base_time + timedelta(seconds=2),
        ),
        newsletter1.id,
    )

    # Get all entries
    all_entries = get_all_entries(db_session, limit=10)

    # Assertions
    assert len(all_entries) == 3
    # Check for descending order by received_at
    assert all_entries[0].id == entry3.id
    assert all_entries[1].id == entry2.id
    assert all_entries[2].id == entry1.id
    # Check that newsletter relationship is loaded
    assert all_entries[0].newsletter.name == "Newsletter One"
    assert all_entries[1].newsletter.name == "Newsletter Two"


def test_update_settings_preserves_and_clears_auth_password_hash(db_session: Session):
    """Updating settings with empty/None password keeps hash; clearing username wipes both."""
    create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.test.com",
            imap_username="test@test.com",
            imap_password="secret",
            auth_username="admin",
            auth_password="initial-password",
        ),
    )
    db_settings = db_session.query(SettingsModel).first()
    assert db_settings is not None
    original_hash = db_settings.auth_password_hash
    assert original_hash is not None

    create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.test.com",
            imap_username="test@test.com",
            imap_password="secret",
            auth_username="admin",
            auth_password="",
        ),
    )
    db_session.refresh(db_settings)
    assert db_settings.auth_username == "admin"
    assert db_settings.auth_password_hash == original_hash

    create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.test.com",
            imap_username="test@test.com",
            imap_password="secret",
            auth_username="admin",
            auth_password=None,
        ),
    )
    db_session.refresh(db_settings)
    assert db_settings.auth_username == "admin"
    assert db_settings.auth_password_hash == original_hash

    create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.test.com",
            imap_username="test@test.com",
            imap_password="secret",
            auth_username="",
            auth_password="ignored-when-clearing-username",
        ),
    )
    db_session.refresh(db_settings)
    assert db_settings.auth_username is None
    assert db_settings.auth_password_hash is None


def test_sqlite_cascade_delete_newsletter(db_session: Session):
    """Raw SQL DELETE on newsletters cascades to entries and senders via foreign_keys=ON."""
    newsletter = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Cascade NL",
            sender_emails=[f"cascade_{uuid.uuid4()}@test.com"],
        ),
    )
    create_entry(
        db_session,
        EntryCreate(
            subject="Cascade Entry",
            body="<p>Body</p>",
            message_id=f"<{uuid.uuid4()}@test.com>",
        ),
        newsletter.id,
    )

    nl_id = newsletter.id
    assert db_session.query(Entry).filter(Entry.newsletter_id == nl_id).count() == 1
    assert db_session.query(Sender).filter(Sender.newsletter_id == nl_id).count() == 1

    db_session.execute(text("DELETE FROM newsletters WHERE id = :id"), {"id": nl_id})
    db_session.commit()

    assert db_session.query(Entry).filter(Entry.newsletter_id == nl_id).count() == 0
    assert db_session.query(Sender).filter(Sender.newsletter_id == nl_id).count() == 0


def test_get_newsletters_no_silent_100_truncation(db_session: Session):
    """get_newsletters returns all rows by default without truncating at 100."""
    for i in range(105):
        create_newsletter(
            db_session,
            NewsletterCreate(
                name=f"Bulk NL {i}",
                sender_emails=[f"bulk_{i}_{uuid.uuid4()}@test.com"],
            ),
        )

    assert len(get_newsletters(db_session)) == 105
    assert len(get_newsletters(db_session, limit=10)) == 10


def test_sender_email_normalization_and_case_insensitive_update(db_session: Session):
    """Sender emails are lowercased/deduplicated and matched case-insensitively on update."""
    newsletter = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Case NL",
            sender_emails=[
                "Upper@Example.COM",
                "upper@example.com",
                "Second@Example.COM",
            ],
        ),
    )
    assert newsletter is not None
    assert [s.email for s in newsletter.senders] == [
        "upper@example.com",
        "second@example.com",
    ]

    updated = update_newsletter(
        db_session,
        newsletter.id,
        NewsletterUpdate(
            name="Case NL Updated",
            sender_emails=["SECOND@example.com", "Third@Example.COM"],
            is_active=False,
        ),
    )
    assert updated is not None
    assert updated.is_active is False
    assert {s.email for s in updated.senders} == {
        "second@example.com",
        "third@example.com",
    }


def test_update_newsletter_slug_conflict_raises(db_session: Session):
    """Updating a newsletter to an existing slug raises SlugConflictError."""
    import pytest

    from app.crud.newsletters import SlugConflictError

    first = create_newsletter(
        db_session,
        NewsletterCreate(
            name="First NL", slug="first-slug", sender_emails=["one@example.com"]
        ),
    )
    create_newsletter(
        db_session,
        NewsletterCreate(
            name="Second NL", slug="second-slug", sender_emails=["two@example.com"]
        ),
    )
    assert first is not None

    with pytest.raises(SlugConflictError):
        update_newsletter(
            db_session,
            first.id,
            NewsletterUpdate(
                name="First NL",
                slug="second-slug",
                sender_emails=["one@example.com"],
            ),
        )


def test_newsletter_tags_filters_and_last_received_at(db_session: Session):
    """Tags serialize to comma-separated text, blank filters become None, and last_received_at tracks latest entry."""
    nl = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Tagged NL",
            sender_emails=["tagged@example.com"],
            tags=[" Tech ", "ai", "TECH", "", "daily_digest"],
            subject_filter="  Weekly Issue  ",
            list_id_filter="   ",
        ),
    )
    assert nl is not None
    assert nl.tags == "tech,ai,daily_digest"
    assert nl.subject_filter == "Weekly Issue"
    assert nl.list_id_filter is None
    assert nl.last_received_at is None

    from app.schemas.newsletters import Newsletter as NewsletterSchema

    serialized = NewsletterSchema.model_validate(nl)
    assert serialized.tags == ["tech", "ai", "daily_digest"]
    assert serialized.last_received_at is None

    t1 = datetime(2026, 2, 1, 10, 0, 0, tzinfo=UTC)
    t2 = datetime(2026, 2, 2, 12, 30, 0, tzinfo=UTC)
    create_entry(
        db_session,
        EntryCreate(
            subject="Old",
            body="<p>1</p>",
            message_id=f"<{uuid.uuid4()}@test.com>",
            received_at=t1,
        ),
        nl.id,
    )
    create_entry(
        db_session,
        EntryCreate(
            subject="New",
            body="<p>2</p>",
            message_id=f"<{uuid.uuid4()}@test.com>",
            received_at=t2,
        ),
        nl.id,
    )

    fetched = get_newsletter_by_identifier(db_session, nl.id)
    assert fetched is not None
    assert fetched.entries_count == 2
    assert fetched.last_received_at == t2.replace(tzinfo=None)

    updated = update_newsletter(
        db_session,
        nl.id,
        NewsletterUpdate(
            name="Tagged NL",
            sender_emails=["tagged@example.com"],
            tags=[],
            subject_filter="",
            list_id_filter="<list.example.com>",
        ),
    )
    assert updated is not None
    assert updated.tags is None
    assert updated.subject_filter is None
    assert updated.list_id_filter == "<list.example.com>"


def test_newsletter_tag_validation_rejects_invalid_values():
    """Tag validator rejects invalid characters, overly long tags, and >20 tags."""
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        NewsletterCreate(
            name="Bad Char",
            sender_emails=["a@example.com"],
            tags=["bad!tag"],
        )

    with pytest.raises(ValidationError):
        NewsletterCreate(
            name="Too Long",
            sender_emails=["a@example.com"],
            tags=["a" * 41],
        )

    with pytest.raises(ValidationError):
        NewsletterCreate(
            name="Too Many",
            sender_emails=["a@example.com"],
            tags=[f"tag-{i}" for i in range(21)],
        )


def test_get_newsletters_deterministic_sorting_and_tag_lookup(db_session: Session):
    """get_newsletters sorts case-insensitively by name then ID; tag lookup matches exact tokens."""
    from app.crud.newsletters import get_newsletters_by_tag

    nl_b = create_newsletter(
        db_session,
        NewsletterCreate(
            name="beta",
            sender_emails=["b@example.com"],
            tags=["email", "daily"],
        ),
    )
    nl_a1 = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Alpha",
            sender_emails=["a1@example.com"],
            tags=["AI", "news"],
        ),
    )
    nl_a2 = create_newsletter(
        db_session,
        NewsletterCreate(
            name="alpha",
            sender_emails=["a2@example.com"],
            tags=["tech"],
        ),
    )
    assert nl_a1 and nl_a2 and nl_b

    listed = get_newsletters(db_session)
    expected_alpha_ids = sorted([nl_a1.id, nl_a2.id])
    assert [n.id for n in listed] == [*expected_alpha_ids, nl_b.id]

    ai_matches = get_newsletters_by_tag(db_session, " ai ")
    assert [n.id for n in ai_matches] == [nl_a1.id]
    assert get_newsletters_by_tag(db_session, "   ") == []


def test_create_entry_normalizes_received_at_to_utc(db_session: Session):
    """Timezone-aware received_at values are normalized to naive UTC before storage."""
    from datetime import timezone

    nl = create_newsletter(
        db_session,
        NewsletterCreate(name="TZ NL", sender_emails=["tz@example.com"]),
    )
    assert nl is not None

    ist = timezone(timedelta(hours=5, minutes=30))
    aware_dt = datetime(2026, 3, 10, 18, 0, 0, tzinfo=ist)
    entry_aware = create_entry(
        db_session,
        EntryCreate(
            subject="Aware",
            body="<p>Body</p>",
            message_id=f"<{uuid.uuid4()}@test.com>",
            received_at=aware_dt,
        ),
        nl.id,
    )
    assert entry_aware.received_at == datetime(2026, 3, 10, 12, 30, 0)

    naive_dt = datetime(2026, 3, 10, 9, 15, 0)
    entry_naive = create_entry(
        db_session,
        EntryCreate(
            subject="Naive",
            body="<p>Body</p>",
            message_id=f"<{uuid.uuid4()}@test.com>",
            received_at=naive_dt,
        ),
        nl.id,
    )
    assert entry_naive.received_at == naive_dt


def test_delete_entry_and_purge_sqlite_maintenance(db_session: Session, monkeypatch):
    """delete_entry and purge_old_entries bump persisted metadata_version and run SQLite PRAGMAs."""
    from sqlalchemy import event

    from app.core.config import settings
    from app.core.database import engine
    from app.crud.entries import delete_entry, purge_old_entries
    from app.crud.settings import create_initial_settings

    create_initial_settings(db_session)
    db_settings = db_session.query(SettingsModel).first()
    assert db_settings is not None
    assert db_settings.metadata_version is not None
    v0 = db_settings.metadata_version

    nl = create_newsletter(
        db_session,
        NewsletterCreate(name="Entry Ops NL", sender_emails=["ops@example.com"]),
    )
    assert nl is not None
    entry = create_entry(
        db_session,
        EntryCreate(
            subject="Delete Me",
            body="<p>Body</p>",
            message_id=f"<{uuid.uuid4()}@test.com>",
        ),
        nl.id,
    )

    db_session.refresh(db_settings)
    v1 = db_settings.metadata_version
    assert v1 != v0

    assert delete_entry(db_session, nl.id, "missing-id") is False
    assert delete_entry(db_session, "wrong-nl", entry.id) is False
    assert delete_entry(db_session, nl.id, entry.id) is True

    db_session.refresh(db_settings)
    v2 = db_settings.metadata_version
    assert v2 != v1
    assert db_session.query(Entry).filter(Entry.id == entry.id).count() == 0

    old_entry = create_entry(
        db_session,
        EntryCreate(
            subject="Old Entry",
            body="<p>Old</p>",
            message_id=f"<{uuid.uuid4()}@test.com>",
            received_at=datetime.now(UTC) - timedelta(days=45),
        ),
        nl.id,
    )
    assert old_entry.id

    executed_sql: list[str] = []

    def _capture_sql(conn, cursor, statement, parameters, context, executemany):
        executed_sql.append(statement)

    monkeypatch.setitem(settings.__dict__, "feed_retention_days", 7)
    event.listen(engine, "before_cursor_execute", _capture_sql)
    try:
        assert purge_old_entries(db_session) == 1
    finally:
        event.remove(engine, "before_cursor_execute", _capture_sql)

    db_session.refresh(db_settings)
    assert db_settings.metadata_version != v2
    assert any("PRAGMA optimize" in sql for sql in executed_sql)
    assert any("PRAGMA wal_checkpoint(TRUNCATE)" in sql for sql in executed_sql)


def test_get_settings_backfills_missing_metadata_version(db_session: Session):
    """get_settings lazily generates metadata_version for legacy rows missing it."""
    from app.crud.settings import create_initial_settings

    create_initial_settings(db_session)
    db_settings = db_session.query(SettingsModel).first()
    assert db_settings is not None
    assert db_settings.metadata_version is not None

    db_settings.metadata_version = None
    db_session.commit()

    get_settings(db_session)
    db_session.refresh(db_settings)
    assert db_settings.metadata_version is not None


def test_rotate_newsletter_id_and_endpoints(client, db_session: Session):
    """rotate_newsletter_id preserves fields/senders/entries/slug and retires old caches."""
    from app.crud.feed_cache import _feed_gzip_cache, _feed_memory_cache
    from app.crud.newsletters import rotate_newsletter_id
    from app.crud.settings import create_initial_settings
    from app.models.feed_cache import FeedCache

    create_initial_settings(db_session)
    db_settings = db_session.query(SettingsModel).first()
    assert db_settings is not None

    assert rotate_newsletter_id(db_session, "nonexistent") is None
    assert client.post("/newsletters/nonexistent/rotate-id").status_code == 404

    create_res = client.post(
        "/newsletters",
        json={
            "name": "Rotate NL",
            "slug": "rotate-slug",
            "sender_emails": ["a@example.com", "*@example.org"],
            "tags": ["news", "tech"],
            "subject_filter": "Digest",
            "list_id_filter": "<digest.example.com>",
            "extract_content": True,
        },
    )
    assert create_res.status_code == 200
    old_id = create_res.json()["id"]

    base_time = datetime.now(UTC) - timedelta(minutes=10)
    entry_ids = []
    for i in range(3):
        entry_res = client.post(
            f"/newsletters/{old_id}/entries",
            json={
                "subject": f"Entry {i}",
                "body": f"<p>Body {i}</p>",
                "message_id": f"<rotate-{i}@test.com>",
                "received_at": (base_time + timedelta(minutes=i)).isoformat(),
            },
        )
        assert entry_res.status_code == 200
        entry_ids.append(entry_res.json()["id"])

    # Warm feed + gzip cache for old ID.
    warm_res = client.get(f"/feeds/{old_id}", headers={"Accept-Encoding": "gzip"})
    assert warm_res.status_code == 200
    assert db_session.query(FeedCache).filter(FeedCache.feed_id == old_id).count() == 1
    assert old_id in _feed_memory_cache

    v_before = db_settings.metadata_version

    # Rotate using slug.
    rotate_res = client.post("/newsletters/rotate-slug/rotate-id")
    assert rotate_res.status_code == 200
    rotated = rotate_res.json()
    new_id = rotated["id"]

    assert new_id != old_id
    assert rotated["slug"] == "rotate-slug"
    assert rotated["name"] == "Rotate NL"
    assert rotated["tags"] == ["news", "tech"]
    assert rotated["subject_filter"] == "Digest"
    assert rotated["list_id_filter"] == "<digest.example.com>"
    assert rotated["extract_content"] is True
    assert rotated["entries_count"] == 3
    assert {s["email"] for s in rotated["senders"]} == {
        "a@example.com",
        "*@example.org",
    }

    assert db_session.query(FeedCache).filter(FeedCache.feed_id == old_id).count() == 0
    assert old_id not in _feed_memory_cache
    assert old_id not in _feed_gzip_cache
    assert client.get(f"/feeds/{old_id}").status_code == 404
    assert client.get(f"/feeds/{new_id}").status_code == 200
    slug_feed = client.get("/feeds/rotate-slug")
    assert slug_feed.status_code == 200
    assert slug_feed.text.count("<entry>") == 3

    db_session.refresh(db_settings)
    assert db_settings.metadata_version != v_before

    # Paginated list entries endpoint.
    assert client.get("/newsletters/missing/entries").status_code == 404
    assert client.get(f"/newsletters/{new_id}/entries?limit=101").status_code == 422
    page = client.get(f"/newsletters/{new_id}/entries?skip=1&limit=1")
    assert page.status_code == 200
    assert [item["subject"] for item in page.json()] == ["Entry 1"]

    # Delete entry endpoint.
    assert (
        client.delete(f"/newsletters/missing/entries/{entry_ids[0]}").status_code == 404
    )
    assert client.delete(f"/newsletters/{new_id}/entries/missing").status_code == 404
    del_res = client.delete(f"/newsletters/{new_id}/entries/{entry_ids[0]}")
    assert del_res.status_code == 200
    assert del_res.json() == {"deleted": True, "id": entry_ids[0]}
    assert len(client.get(f"/newsletters/{new_id}/entries").json()) == 2


def test_preview_extract_endpoint(client):
    """preview-extract returns sanitized raw HTML and extracted HTML with safe fallback."""
    html = (
        "<html><body><script>alert(1)</script>"
        "<article><h1>Headline</h1><p>Main article body text "
        "with enough content for readability extraction to keep it.</p></article>"
        "</body></html>"
    )
    res = client.post("/newsletters/preview-extract", json={"html": html})
    assert res.status_code == 200
    data = res.json()
    assert "<script" not in data["raw_sanitized"]
    assert "<script" not in data["extracted"]
    assert "Main article body text" in data["raw_sanitized"]
    assert "Main article body text" in data["extracted"]

    # Fallback when readability raises an error.
    with patch("app.routers.newsletters.Document", side_effect=RuntimeError("boom")):
        fallback_res = client.post(
            "/newsletters/preview-extract", json={"html": "<p>Safe fallback</p>"}
        )
    assert fallback_res.status_code == 200
    fallback_data = fallback_res.json()
    assert fallback_data["extracted"] == fallback_data["raw_sanitized"]
    assert "Safe fallback" in fallback_data["extracted"]

    empty_res = client.post("/newsletters/preview-extract", json={"html": ""})
    assert empty_res.status_code == 200
    assert empty_res.json() == {"raw_sanitized": "", "extracted": ""}
