import secrets
import threading

from sqlalchemy.orm import Session

from app.core.config import settings as env_settings
from app.core.encryption import ENCRYPTION_PREFIX, decrypt_string, encrypt_string
from app.core.hashing import get_password_hash
from app.core.logging import get_logger
from app.crud.entries import bump_metadata_version
from app.models.settings import Settings as SettingsModel
from app.schemas.settings import Settings as SettingsSchema
from app.schemas.settings import SettingsCreate

logger = get_logger(__name__)


def create_initial_settings(db: Session) -> None:
    """Create initial settings in the database if they don't exist."""
    logger.debug("Checking for initial settings.")
    db_settings = db.query(SettingsModel).first()
    if not db_settings:
        logger.info(
            "No settings found in the database, creating new default settings from environment variables."
        )

        # Get env settings, but only for fields that exist in the DB model
        model_fields = {c.name for c in SettingsModel.__table__.columns}
        env_data_for_db: dict[str, object] = {
            k: v for k, v in env_settings.model_dump().items() if k in model_fields
        }

        if env_settings.auth_password:
            env_data_for_db["auth_password_hash"] = get_password_hash(
                env_settings.auth_password
            )
        if "auth_password" in env_data_for_db:
            del env_data_for_db["auth_password"]

        # Encrypt the initial IMAP password if provided via environment
        raw_imap_password = env_data_for_db.get("imap_password")
        if isinstance(raw_imap_password, str) and raw_imap_password:
            env_data_for_db["imap_password"] = encrypt_string(raw_imap_password)

        env_data_for_db["master_feed_token"] = secrets.token_hex(16)
        env_data_for_db["metadata_version"] = secrets.token_hex(8)
        env_data_for_db["webauthn_user_id"] = secrets.token_urlsafe(32)

        db_settings = SettingsModel(**env_data_for_db)
        db.add(db_settings)
        db.commit()
        db.refresh(db_settings)
        logger.info("Default settings created from environment variables.")


def _ensure_master_feed_token(db: Session, db_settings: SettingsModel) -> str | None:
    """Return the settings row's master feed token, generating one if absent.

    Single source of truth for token generation (legacy databases created before
    the token column had a value). New rows get a token at creation time
    (create_initial_settings at startup, or the get_settings call at the end of
    create_or_update_settings), so this lazy path only fires for old databases.
    """
    if db_settings.master_feed_token:
        return db_settings.master_feed_token
    try:
        db_settings.master_feed_token = secrets.token_hex(16)
        db.commit()
        db.refresh(db_settings)
        logger.info("Generated master_feed_token for legacy database.")
    except Exception as e:
        db.rollback()
        logger.error(f"Failed to generate master_feed_token: {e}")
    return db_settings.master_feed_token


def _ensure_metadata_version(db: Session, db_settings: SettingsModel) -> str | None:
    """Return the settings row's metadata version token, generating one if absent."""
    if db_settings.metadata_version:
        return db_settings.metadata_version
    try:
        db_settings.metadata_version = secrets.token_hex(8)
        db.commit()
        db.refresh(db_settings)
        logger.info("Generated metadata_version for legacy database.")
    except Exception as e:
        db.rollback()
        logger.error(f"Failed to generate metadata_version: {e}")
    return db_settings.metadata_version


def get_settings(db: Session, with_password: bool = False) -> SettingsSchema:
    """Retrieve application settings, prioritizing environment variables over database."""
    logger.debug("Querying for settings")
    db_settings = db.query(SettingsModel).first()

    if not db_settings:
        # This should not happen if create_initial_settings is called at startup.
        raise RuntimeError("Settings not initialized.")

    # Ensure master_feed_token and metadata_version exist for legacy databases.
    _ensure_master_feed_token(db, db_settings)
    _ensure_metadata_version(db, db_settings)

    # Build dictionary from DB model attributes, handling possible None values
    db_data = {
        "id": db_settings.id,
        "imap_server": db_settings.imap_server or "",
        "imap_port": db_settings.imap_port
        if db_settings.imap_port is not None
        else 993,
        "imap_use_starttls": bool(db_settings.imap_use_starttls),
        "imap_idle_enabled": bool(db_settings.imap_idle_enabled),
        "imap_username": db_settings.imap_username or "",
        "search_folder": db_settings.search_folder,
        "move_to_folder": db_settings.move_to_folder,
        "mark_as_read": db_settings.mark_as_read,
        "email_check_interval": db_settings.email_check_interval,
        "auto_add_new_senders": db_settings.auto_add_new_senders,
        "auth_username": db_settings.auth_username,
        "master_feed_token": db_settings.master_feed_token,
    }

    # Get all environment settings that were explicitly set.
    env_data = env_settings.model_dump(exclude_unset=True)

    # Merge them. env_data takes precedence.
    merged_data = {**db_data, **env_data}

    # The fields that came from env are the "locked" ones.
    locked_fields = list(env_data.keys())
    logger.debug(f"Locked fields from environment variables: {locked_fields}")

    # Handle password separately for security
    if with_password:
        logger.debug("Including IMAP password in settings data")
        if "imap_password" in locked_fields:
            merged_data["imap_password"] = env_settings.imap_password
        else:
            raw_password = db_settings.imap_password
            decrypted_password = decrypt_string(raw_password)
            merged_data["imap_password"] = decrypted_password

            # Transparent Auto-Migration: If legacy password is not encrypted, encrypt it in the DB now.
            if raw_password and not raw_password.startswith(ENCRYPTION_PREFIX):
                try:
                    db_settings.imap_password = encrypt_string(raw_password)
                    db.commit()
                    db.refresh(db_settings)
                    logger.info(
                        "Auto-migrated legacy plaintext IMAP password to encrypted format."
                    )
                except Exception as e:
                    db.rollback()
                    logger.error(f"Failed to auto-migrate legacy IMAP password: {e}")
    elif "imap_password" in merged_data:
        # Ensure password is not in the data if not requested
        del merged_data["imap_password"]

    # Create the final schema object
    settings_schema = SettingsSchema.model_validate(merged_data)
    settings_schema.locked_fields = locked_fields

    return settings_schema


# In-memory cache of the master feed token. It is set once and effectively never
# changes, but caching it keeps the secured master-feed 304 path free of DB
# queries. Cleared on settings writes. Process-local; assumes a single worker.
_master_feed_token_cache: dict[str, str | None] = {}
_master_feed_token_cache_lock = threading.Lock()


def get_master_feed_token(db: Session) -> str | None:
    """Return the master feed token, cached in memory."""
    with _master_feed_token_cache_lock:
        if "token" in _master_feed_token_cache:
            return _master_feed_token_cache["token"]

    db_settings = db.query(SettingsModel).first()
    token = _ensure_master_feed_token(db, db_settings) if db_settings else None

    with _master_feed_token_cache_lock:
        _master_feed_token_cache["token"] = token
    return token


def clear_master_feed_token_cache() -> None:
    """Invalidate the cached master feed token (call after a settings change)."""
    with _master_feed_token_cache_lock:
        _master_feed_token_cache.clear()


def rotate_master_feed_token(db: Session) -> str | None:
    """Rotate and persist the master feed token, invalidating related caches."""
    db_settings = db.query(SettingsModel).first()
    if not db_settings:
        return None
    new_token = secrets.token_hex(16)
    db_settings.master_feed_token = new_token
    db.commit()
    clear_master_feed_token_cache()
    bump_metadata_version(db)
    return new_token


def create_or_update_settings(db: Session, settings: SettingsCreate) -> SettingsSchema:
    """Create or update application settings."""
    logger.info("Creating or updating settings")
    db_settings = db.query(SettingsModel).first()
    if not db_settings:
        logger.info("No existing settings found, creating new ones.")
        db_settings = SettingsModel()
        db.add(db_settings)

    update_data = settings.model_dump(exclude_unset=True)

    # Do not update fields that are set by environment variables
    locked_fields = list(env_settings.model_dump(exclude_unset=True).keys())
    logger.debug(f"Fields locked by environment variables: {locked_fields}")

    clearing_auth_username = (
        "auth_username" in update_data
        and "auth_username" not in locked_fields
        and not update_data["auth_username"]
    )

    for key, value in update_data.items():
        if key in locked_fields:
            continue

        if key == "auth_username":
            if not value:
                db_settings.auth_username = None
                db_settings.auth_password_hash = None
            else:
                db_settings.auth_username = value
        elif key == "auth_password":
            # Only update the stored hash when a non-empty password is supplied;
            # an empty/None auth_password preserves the existing password while
            # auth_username remains set.
            if value and not clearing_auth_username:
                db_settings.auth_password_hash = get_password_hash(value)
        elif key == "imap_password":
            if value:  # Only update password if a new one is provided
                setattr(db_settings, key, encrypt_string(value))
        elif hasattr(db_settings, key):
            setattr(db_settings, key, value)

    db.commit()
    db.refresh(db_settings)
    logger.info("Successfully updated settings.")

    # Auth username/password may have changed; drop cached credentials and bust feed ETags.
    from app.core.auth import clear_auth_credentials_cache

    clear_auth_credentials_cache()
    clear_master_feed_token_cache()
    bump_metadata_version(db)

    # Return the updated settings including locked fields for a complete view
    return get_settings(db)
