"""CRUD operations for WebAuthn passkeys and the stable user handle."""

import secrets
import threading
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.core.passkeys import (
    encode_base64url,
    parse_transports,
    resolve_provider_name,
    serialize_transports,
)
from app.models.passkeys import Passkey
from app.models.settings import Settings as SettingsModel
from app.schemas.passkeys import PasskeySummary

_user_id_lock = threading.Lock()


def ensure_webauthn_user_id(db: Session) -> str:
    """Return the persistent Base64URL WebAuthn user handle, creating it atomically if absent."""
    db_settings = db.query(SettingsModel).first()
    if db_settings and db_settings.webauthn_user_id:
        return db_settings.webauthn_user_id

    with _user_id_lock:
        db.expire_all()
        db_settings = db.query(SettingsModel).first()
        if db_settings and db_settings.webauthn_user_id:
            return db_settings.webauthn_user_id

        candidate = encode_base64url(secrets.token_bytes(32))
        if db_settings is None:
            db_settings = SettingsModel(webauthn_user_id=candidate)
            db.add(db_settings)
            db.commit()
            db.refresh(db_settings)
            return candidate

        db.query(SettingsModel).filter(
            SettingsModel.id == db_settings.id,
            SettingsModel.webauthn_user_id.is_(None),
        ).update({"webauthn_user_id": candidate}, synchronize_session=False)
        db.commit()
        db.refresh(db_settings)
        return db_settings.webauthn_user_id or candidate


def has_passkeys(db: Session) -> bool:
    """Return True if at least one passkey is registered."""
    return db.query(Passkey.id).first() is not None


def list_passkeys(db: Session) -> list[Passkey]:
    """Return all registered passkeys ordered newest first."""
    return db.query(Passkey).order_by(Passkey.created_at.desc()).all()


def get_passkey_by_id(db: Session, credential_id: str) -> Passkey | None:
    """Look up a passkey by its Base64URL credential ID."""
    return db.query(Passkey).filter(Passkey.id == credential_id).first()


def create_passkey(
    db: Session,
    *,
    credential_id: str,
    public_key: bytes,
    sign_count: int,
    aaguid: str,
    name: str,
    transports: list[str],
    device_type: str,
    backed_up: bool,
) -> Passkey:
    """Persist a newly verified passkey credential."""
    passkey = Passkey(
        id=credential_id,
        public_key=public_key,
        sign_count=sign_count,
        aaguid=aaguid,
        name=name,
        transports=serialize_transports(transports),
        device_type=device_type,
        backed_up=backed_up,
        created_at=datetime.now(UTC),
    )
    db.add(passkey)
    db.commit()
    db.refresh(passkey)
    return passkey


def rename_passkey(db: Session, credential_id: str, name: str) -> Passkey | None:
    """Update a passkey's display name and return it, or None if not found."""
    passkey = get_passkey_by_id(db, credential_id)
    if passkey is None:
        return None
    passkey.name = name
    db.commit()
    db.refresh(passkey)
    return passkey


def delete_passkey(db: Session, credential_id: str) -> bool:
    """Delete a passkey by credential ID, returning True if a row was removed."""
    passkey = get_passkey_by_id(db, credential_id)
    if passkey is None:
        return False
    db.delete(passkey)
    db.commit()
    return True


def record_passkey_usage(
    db: Session,
    passkey: Passkey,
    *,
    new_sign_count: int,
    backed_up: bool,
    device_type: str,
) -> Passkey:
    """Update sign count, backup metadata, and last_used_at after successful login."""
    passkey.sign_count = new_sign_count
    passkey.backed_up = backed_up
    passkey.device_type = device_type
    passkey.last_used_at = datetime.now(UTC)
    db.commit()
    db.refresh(passkey)
    return passkey


def to_passkey_summary(passkey: Passkey) -> PasskeySummary:
    """Convert a Passkey ORM model into its public API schema."""
    return PasskeySummary(
        id=passkey.id,
        name=passkey.name,
        provider_name=resolve_provider_name(passkey.aaguid),
        aaguid=passkey.aaguid,
        device_type=passkey.device_type,
        backed_up=passkey.backed_up,
        transports=parse_transports(passkey.transports),
        created_at=passkey.created_at,
        last_used_at=passkey.last_used_at,
    )
