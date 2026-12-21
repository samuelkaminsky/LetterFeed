import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from alembic.config import Config
from pydantic import ValidationError
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session

from alembic import command
from app.core.config import Settings as ConfigSettings
from app.core.config import settings as app_settings
from app.crud.newsletters import (
    create_newsletter,
    get_newsletter_by_identifier,
    rotate_newsletter_id,
    update_newsletter,
)
from app.crud.settings import (
    create_initial_settings,
    create_or_update_settings,
    get_settings,
)
from app.models.settings import Settings as SettingsModel
from app.schemas.newsletters import (
    Newsletter as NewsletterSchema,
)
from app.schemas.newsletters import (
    NewsletterBase,
    NewsletterConfigItem,
    NewsletterCreate,
    NewsletterExportPayload,
    NewsletterImportRequest,
    NewsletterUpdate,
)
from app.schemas.settings import SettingsBase, SettingsCreate


def test_newsletter_icon_url_validation() -> None:
    """Validate icon_url normalization, scheme, host, whitespace, and length checks."""
    default_nl = NewsletterBase(name="Default")
    assert default_nl.icon_url is None

    for blank in [None, "", "   ", "\t\n"]:
        nl = NewsletterBase(name="Blank", icon_url=blank)
        assert nl.icon_url is None

    trimmed = NewsletterBase(
        name="Trimmed", icon_url="  https://cdn.example.com/icons/logo.png?v=2  "
    )
    assert trimmed.icon_url == "https://cdn.example.com/icons/logo.png?v=2"

    http_nl = NewsletterBase(
        name="HTTP", icon_url="http://localhost:8080/static/icon.svg"
    )
    assert http_nl.icon_url == "http://localhost:8080/static/icon.svg"

    ipv6_nl = NewsletterBase(name="IPv6", icon_url="http://[::1]:8000/icon.png")
    assert ipv6_nl.icon_url == "http://[::1]:8000/icon.png"

    max_url = "https://example.com/" + "a" * (500 - len("https://example.com/"))
    assert len(max_url) == 500
    assert NewsletterBase(name="Exact", icon_url=f"  {max_url}  ").icon_url == max_url

    invalid_urls = [
        "ftp://example.com/icon.png",
        "javascript:alert(1)",
        "data:image/png;base64,AAAA",
        "mailto:test@example.com",
        "/relative/icon.png",
        "example.com/icon.png",
        "HTTP://example.com/icon.png",
        "HTTPS://example.com/icon.png",
        "https://",
        "http://",
        "https://:80/icon.png",
        "https://user@/icon.png",
        "https://example.com/my icon.png",
        "https://example.com/icon.png\nnewline",
        max_url + "x",
    ]
    for bad_url in invalid_urls:
        with pytest.raises(ValidationError):
            NewsletterCreate(
                name="Bad",
                sender_emails=["bad@example.com"],
                icon_url=bad_url,
            )
        with pytest.raises(ValidationError):
            NewsletterUpdate(
                name="Bad",
                sender_emails=["bad@example.com"],
                icon_url=bad_url,
            )
        with pytest.raises(ValidationError):
            NewsletterConfigItem(
                name="Bad",
                sender_emails=["bad@example.com"],
                icon_url=bad_url,
            )


def test_newsletter_strip_after_text_and_subject_strip_prefix_validation() -> None:
    """Validate trimming, blank normalization, and max lengths on cleanup fields."""
    default_nl = NewsletterBase(name="Default")
    assert default_nl.strip_after_text is None
    assert default_nl.subject_strip_prefix is None

    for blank in [None, "", "   ", "\t\n  "]:
        nl = NewsletterCreate(
            name="Blank",
            sender_emails=["blank@example.com"],
            strip_after_text=blank,
            subject_strip_prefix=blank,
        )
        assert nl.strip_after_text is None
        assert nl.subject_strip_prefix is None

    trimmed = NewsletterUpdate(
        name="Trimmed",
        sender_emails=["trim@example.com"],
        strip_after_text="  Manage your preferences  ",
        subject_strip_prefix="  [Weekly Digest]  ",
    )
    assert trimmed.strip_after_text == "Manage your preferences"
    assert trimmed.subject_strip_prefix == "[Weekly Digest]"

    max_strip_after = "s" * 200
    max_prefix = "p" * 120
    boundary = NewsletterConfigItem(
        name="Boundary",
        sender_emails=["bound@example.com"],
        strip_after_text=f"  {max_strip_after}  ",
        subject_strip_prefix=f"  {max_prefix}  ",
    )
    assert boundary.strip_after_text == max_strip_after
    assert boundary.subject_strip_prefix == max_prefix

    with pytest.raises(ValidationError):
        NewsletterBase(name="TooLongStrip", strip_after_text="s" * 201)

    with pytest.raises(ValidationError):
        NewsletterBase(name="TooLongPrefix", subject_strip_prefix="p" * 121)

    payload = NewsletterExportPayload(
        exported_at=datetime(2026, 12, 21, 5, 0, 0, tzinfo=UTC),
        newsletters=[
            NewsletterConfigItem(
                name="Exported",
                sender_emails=["exp@example.com"],
                icon_url="https://example.com/logo.png",
                strip_after_text="Unsubscribe",
                subject_strip_prefix="[News]",
            )
        ],
    )
    exported = json.loads(payload.model_dump_json())
    assert exported["newsletters"][0]["icon_url"] == "https://example.com/logo.png"
    assert exported["newsletters"][0]["strip_after_text"] == "Unsubscribe"
    assert exported["newsletters"][0]["subject_strip_prefix"] == "[News]"

    import_req = NewsletterImportRequest.model_validate(
        {"newsletters": exported["newsletters"]}
    )
    assert import_req.newsletters[0].icon_url == "https://example.com/logo.png"
    assert import_req.newsletters[0].strip_after_text == "Unsubscribe"
    assert import_req.newsletters[0].subject_strip_prefix == "[News]"


def test_newsletter_v4_fields_crud_and_rotate_roundtrip(db_session: Session) -> None:
    """Persist, update, clear, and rotate icon_url and cleanup fields on newsletters."""
    default_nl = create_newsletter(
        db_session,
        NewsletterCreate(name="Defaults", sender_emails=["def@example.com"]),
    )
    assert default_nl is not None
    assert default_nl.icon_url is None
    assert default_nl.strip_after_text is None
    assert default_nl.subject_strip_prefix is None

    created = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Styled Newsletter",
            slug="styled-nl",
            sender_emails=["styled@example.com"],
            icon_url="  https://example.com/favicon.png  ",
            strip_after_text="  Unsubscribe from this list  ",
            subject_strip_prefix="  [Morning Brew]  ",
        ),
    )
    assert created is not None
    assert created.icon_url == "https://example.com/favicon.png"
    assert created.strip_after_text == "Unsubscribe from this list"
    assert created.subject_strip_prefix == "[Morning Brew]"

    fetched = get_newsletter_by_identifier(db_session, created.id)
    assert fetched is not None
    serialized = NewsletterSchema.model_validate(fetched)
    assert serialized.icon_url == "https://example.com/favicon.png"
    assert serialized.strip_after_text == "Unsubscribe from this list"
    assert serialized.subject_strip_prefix == "[Morning Brew]"

    # Omitting optional v4 fields on NewsletterUpdate preserves existing values.
    preserved = update_newsletter(
        db_session,
        created.id,
        NewsletterUpdate(
            name="Styled Newsletter Renamed",
            slug="styled-nl",
            sender_emails=["styled@example.com"],
        ),
    )
    assert preserved is not None
    assert preserved.name == "Styled Newsletter Renamed"
    assert preserved.icon_url == "https://example.com/favicon.png"
    assert preserved.strip_after_text == "Unsubscribe from this list"
    assert preserved.subject_strip_prefix == "[Morning Brew]"

    # Explicitly updating values persists the new normalized strings.
    updated = update_newsletter(
        db_session,
        created.id,
        NewsletterUpdate(
            name="Styled Newsletter Renamed",
            slug="styled-nl",
            sender_emails=["styled@example.com"],
            icon_url="http://assets.example.org/icon.webp",
            strip_after_text="You received this email because",
            subject_strip_prefix="Newsletter:",
        ),
    )
    assert updated is not None
    assert updated.icon_url == "http://assets.example.org/icon.webp"
    assert updated.strip_after_text == "You received this email because"
    assert updated.subject_strip_prefix == "Newsletter:"

    # Rotating newsletter ID preserves all three fields.
    rotated = rotate_newsletter_id(db_session, updated.id)
    assert rotated is not None
    assert rotated.id != updated.id
    assert rotated.icon_url == "http://assets.example.org/icon.webp"
    assert rotated.strip_after_text == "You received this email because"
    assert rotated.subject_strip_prefix == "Newsletter:"

    # Explicitly passing blank/None clears all three fields to None.
    cleared = update_newsletter(
        db_session,
        rotated.id,
        NewsletterUpdate(
            name="Styled Newsletter Renamed",
            slug="styled-nl",
            sender_emails=["styled@example.com"],
            icon_url="   ",
            strip_after_text="",
            subject_strip_prefix=None,
        ),
    )
    assert cleared is not None
    assert cleared.icon_url is None
    assert cleared.strip_after_text is None
    assert cleared.subject_strip_prefix is None


def test_settings_imap_idle_enabled_crud_and_null_normalization(
    db_session: Session,
) -> None:
    """Default, persist, update, and NULL-normalize imap_idle_enabled in settings."""
    schema_defaults = SettingsBase(imap_server="imap.example.com", imap_username="u")
    assert schema_defaults.imap_idle_enabled is False

    create_initial_settings(db_session)
    initial = get_settings(db_session)
    assert initial.imap_idle_enabled is False
    assert "imap_idle_enabled" not in initial.locked_fields

    enabled = create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.example.com",
            imap_username="u",
            imap_idle_enabled=True,
        ),
    )
    assert enabled.imap_idle_enabled is True

    db_row = db_session.query(SettingsModel).first()
    assert db_row is not None
    assert db_row.imap_idle_enabled is True

    # Simulate a legacy NULL value in the database.
    db_row.imap_idle_enabled = None
    db_session.commit()
    db_session.expire_all()

    fetched = get_settings(db_session)
    assert fetched.imap_idle_enabled is False


def test_settings_imap_idle_enabled_env_override_and_locked_fields(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lock imap_idle_enabled when LETTERFEED_IMAP_IDLE_ENABLED is set in the environment."""
    monkeypatch.delenv("LETTERFEED_IMAP_IDLE_ENABLED", raising=False)
    unset_cfg = ConfigSettings(_env_file=None)
    assert unset_cfg.imap_idle_enabled is False
    assert "imap_idle_enabled" not in unset_cfg.model_dump(exclude_unset=True)

    monkeypatch.setenv("LETTERFEED_IMAP_IDLE_ENABLED", "true")
    env_true_cfg = ConfigSettings(_env_file=None)
    assert env_true_cfg.imap_idle_enabled is True
    assert env_true_cfg.model_dump(exclude_unset=True)["imap_idle_enabled"] is True

    with patch("app.crud.settings.env_settings", env_true_cfg):
        create_initial_settings(db_session)
        fetched = get_settings(db_session)
        assert fetched.imap_idle_enabled is True
        assert "imap_idle_enabled" in fetched.locked_fields

        # Attempting to disable via update is ignored while locked by env.
        after_update = create_or_update_settings(
            db_session,
            SettingsCreate(
                imap_server="imap.example.com",
                imap_username="user",
                imap_idle_enabled=False,
            ),
        )
        assert after_update.imap_idle_enabled is True
        assert "imap_idle_enabled" in after_update.locked_fields

        db_row = db_session.query(SettingsModel).first()
        assert db_row is not None
        assert db_row.imap_idle_enabled is True

    # Also verify locking to False via env overrides a True DB value.
    monkeypatch.setenv("LETTERFEED_IMAP_IDLE_ENABLED", "false")
    env_false_cfg = ConfigSettings(_env_file=None)
    assert env_false_cfg.imap_idle_enabled is False
    assert env_false_cfg.model_dump(exclude_unset=True)["imap_idle_enabled"] is False

    with patch("app.crud.settings.env_settings", env_false_cfg):
        locked_false = get_settings(db_session)
        assert locked_false.imap_idle_enabled is False
        assert "imap_idle_enabled" in locked_false.locked_fields

        after_attempt = create_or_update_settings(
            db_session,
            SettingsCreate(
                imap_server="imap.example.com",
                imap_username="user",
                imap_idle_enabled=True,
            ),
        )
        assert after_attempt.imap_idle_enabled is False
        assert "imap_idle_enabled" in after_attempt.locked_fields


def test_alembic_v4_migration_upgrade_and_downgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run Alembic upgrade to head, downgrade to b8d4f02c5e13, and re-upgrade on temp SQLite DB."""
    db_file = tmp_path / "v4_migration.db"
    db_url = f"sqlite:///{db_file}"
    backend_dir = Path(__file__).resolve().parents[2]
    alembic_cfg = Config()
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))

    monkeypatch.setitem(app_settings.__dict__, "database_url", db_url)

    command.upgrade(alembic_cfg, "head")

    engine = create_engine(db_url)
    try:
        inspector = inspect(engine)
        nl_cols = {col["name"]: col for col in inspector.get_columns("newsletters")}
        assert "icon_url" in nl_cols
        assert nl_cols["icon_url"]["nullable"] is True
        assert "strip_after_text" in nl_cols
        assert nl_cols["strip_after_text"]["nullable"] is True
        assert "subject_strip_prefix" in nl_cols
        assert nl_cols["subject_strip_prefix"]["nullable"] is True

        settings_cols = {col["name"]: col for col in inspector.get_columns("settings")}
        assert "imap_idle_enabled" in settings_cols
        assert settings_cols["imap_idle_enabled"]["nullable"] is True

        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO newsletters "
                    "(id, name, icon_url, strip_after_text, subject_strip_prefix) "
                    "VALUES (:id, :name, :icon, :strip, :prefix)"
                ),
                {
                    "id": "nl-v4-test",
                    "name": "V4 Test",
                    "icon": "https://example.com/icon.png",
                    "strip": "Unsubscribe",
                    "prefix": "[V4]",
                },
            )
            conn.execute(
                text(
                    "INSERT INTO settings (id, imap_server, imap_username) "
                    "VALUES (1, 'imap.example.com', 'user')"
                )
            )
            idle_val = conn.execute(
                text("SELECT imap_idle_enabled FROM settings WHERE id = 1")
            ).scalar_one()
            assert idle_val in (0, False)
    finally:
        engine.dispose()

    command.downgrade(alembic_cfg, "b8d4f02c5e13")

    engine = create_engine(db_url)
    try:
        inspector = inspect(engine)
        nl_col_names = {col["name"] for col in inspector.get_columns("newsletters")}
        assert "icon_url" not in nl_col_names
        assert "strip_after_text" not in nl_col_names
        assert "subject_strip_prefix" not in nl_col_names

        settings_col_names = {col["name"] for col in inspector.get_columns("settings")}
        assert "imap_idle_enabled" not in settings_col_names
    finally:
        engine.dispose()

    command.upgrade(alembic_cfg, "head")

    engine = create_engine(db_url)
    try:
        inspector = inspect(engine)
        nl_col_names = {col["name"] for col in inspector.get_columns("newsletters")}
        assert {"icon_url", "strip_after_text", "subject_strip_prefix"}.issubset(
            nl_col_names
        )
        settings_col_names = {col["name"] for col in inspector.get_columns("settings")}
        assert "imap_idle_enabled" in settings_col_names
    finally:
        engine.dispose()
