import os
import secrets
import sqlite3
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import List

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.imap import _test_imap_connection, get_folders
from app.core.logging import get_logger
from app.core.scheduler import get_next_run_time, reschedule_email_job
from app.core.sync_status import SyncStatus, get_sync_status
from app.crud.entries import bump_metadata_version
from app.crud.settings import (
    clear_master_feed_token_cache,
    create_or_update_settings,
    get_settings,
)
from app.models.settings import Settings as SettingsModel
from app.schemas.settings import Settings, SettingsCreate
from app.services.email_processor import ProcessingInProgressError, process_emails

logger = get_logger(__name__)
router = APIRouter()


class ImapSyncStatus(SyncStatus):
    """Sync status response including the next scheduled run timestamp."""

    next_run_at: datetime | None = None


class MasterFeedTokenResponse(BaseModel):
    """Response payload containing the rotated master feed token."""

    master_feed_token: str


def _remove_file(path: str) -> None:
    """Remove a temporary file if it exists, logging unexpected failures."""
    try:
        os.remove(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        logger.warning(f"Failed to remove temporary backup file {path}: {exc}")


@router.get("/imap/settings", response_model=Settings)
def read_settings(db: Session = Depends(get_db)):
    """Retrieve IMAP settings."""
    logger.info("Request to read IMAP settings")
    db_settings = get_settings(db)
    if not db_settings:
        logger.warning("IMAP settings not found")
        raise HTTPException(status_code=404, detail="IMAP settings not found")
    return db_settings


@router.post("/imap/settings", response_model=Settings)
def update_settings(settings_data: SettingsCreate, db: Session = Depends(get_db)):
    """Update IMAP settings."""
    logger.info("Request to update IMAP settings")
    updated = create_or_update_settings(db=db, settings=settings_data)
    # Apply the (possibly changed) check interval to the running scheduler so it
    # takes effect without requiring a restart.
    reschedule_email_job(updated.email_check_interval)
    return updated


@router.post("/imap/test")
def test_connection(
    settings_data: SettingsCreate | None = None,
    db: Session = Depends(get_db),
):
    """Test the IMAP connection with current or provided settings."""
    logger.info("Request to test IMAP connection")

    if settings_data:
        # Use provided test settings
        server = settings_data.imap_server
        username = settings_data.imap_username

        # Only reuse the stored password when both server and username match
        # so changing the server cannot exfiltrate saved credentials.
        password: str | None
        if settings_data.imap_password:
            password = settings_data.imap_password
        else:
            db_settings = get_settings(db, with_password=True)
            saved_server = (
                (db_settings.imap_server or "").strip().lower() if db_settings else ""
            )
            saved_user = (
                (db_settings.imap_username or "").strip().lower() if db_settings else ""
            )
            if (
                db_settings
                and saved_server
                and saved_user
                and saved_server == server.strip().lower()
                and saved_user == username.strip().lower()
            ):
                password = db_settings.imap_password
            else:
                password = ""
    else:
        # Use saved settings
        db_settings = get_settings(db, with_password=True)
        if not db_settings:
            logger.error("IMAP settings not found, cannot test connection")
            raise HTTPException(status_code=404, detail="IMAP settings not found")
        server = db_settings.imap_server
        username = db_settings.imap_username
        password = db_settings.imap_password

    is_successful, message = _test_imap_connection(
        server=server,
        username=username,
        password=password,
    )

    if not is_successful:
        logger.warning(f"IMAP connection test failed: {message}")
        raise HTTPException(status_code=400, detail=message)

    logger.info("IMAP connection test successful")
    return {"message": message}


@router.get("/imap/folders", response_model=List[str])
def read_folders(db: Session = Depends(get_db)):
    """Retrieve a list of IMAP folders from the configured server."""
    logger.info("Request to fetch IMAP folders")
    db_settings = get_settings(db, with_password=True)
    if not db_settings:
        logger.error("IMAP settings not found, cannot fetch folders")
        raise HTTPException(status_code=404, detail="IMAP settings not found")

    folders = get_folders(
        server=db_settings.imap_server,
        username=db_settings.imap_username,
        password=db_settings.imap_password,
    )

    logger.info(f"Found {len(folders)} IMAP folders")
    return folders


@router.post("/imap/process")
def trigger_email_processing(db: Session = Depends(get_db)):
    """Trigger the email processing manually."""
    logger.info("Request to manually trigger email processing")
    try:
        process_emails(db)
        return {"message": "Email processing triggered successfully."}
    except ProcessingInProgressError as e:
        logger.warning("Manual email processing triggered but already in progress.")
        raise HTTPException(status_code=409, detail=str(e))
    except Exception as e:
        logger.error(f"Error triggering email processing: {e}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="Internal server error during email processing.",
        )


@router.get("/imap/status", response_model=ImapSyncStatus)
def read_sync_status() -> ImapSyncStatus:
    """Retrieve email synchronization status and next scheduled run time."""
    status_snapshot = get_sync_status()
    return ImapSyncStatus(
        **status_snapshot.model_dump(),
        next_run_at=get_next_run_time(),
    )


@router.get("/imap/backup")
def download_database_backup(background_tasks: BackgroundTasks) -> FileResponse:
    """Create and stream an online backup of the SQLite database."""
    try:
        url = make_url(settings.database_url)
    except Exception as exc:
        logger.error(f"Invalid DATABASE_URL for backup: {exc}")
        raise HTTPException(status_code=400, detail="Invalid database URL.")

    if url.get_backend_name() != "sqlite":
        raise HTTPException(
            status_code=400,
            detail="Database backup is only supported for SQLite databases.",
        )

    db_path = url.database
    if not db_path or db_path == ":memory:" or url.query.get("mode") == "memory":
        raise HTTPException(
            status_code=400,
            detail="Cannot back up an in-memory SQLite database.",
        )

    resolved_path = Path(db_path).resolve()
    if not resolved_path.is_file():
        raise HTTPException(status_code=404, detail="SQLite database file not found.")

    tmp_file = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
    temp_path = tmp_file.name
    tmp_file.close()

    src_conn: sqlite3.Connection | None = None
    dst_conn: sqlite3.Connection | None = None
    backup_succeeded = False
    try:
        source_uri = f"{resolved_path.as_uri()}?mode=ro"
        src_conn = sqlite3.connect(source_uri, uri=True, timeout=10.0)
        dst_conn = sqlite3.connect(temp_path)
        src_conn.backup(dst_conn)
        backup_succeeded = True
    except Exception as exc:
        logger.error(f"Failed to create SQLite backup: {exc}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to create database backup.")
    finally:
        try:
            try:
                if dst_conn is not None:
                    dst_conn.close()
            finally:
                if src_conn is not None:
                    src_conn.close()
        finally:
            if not backup_succeeded:
                _remove_file(temp_path)

    timestamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    filename = f"letterfeed-backup-{timestamp}.db"
    background_tasks.add_task(_remove_file, temp_path)
    return FileResponse(
        path=temp_path,
        media_type="application/x-sqlite3",
        filename=filename,
        background=background_tasks,
    )


@router.post("/imap/master-feed-token/rotate", response_model=MasterFeedTokenResponse)
def rotate_master_feed_token(db: Session = Depends(get_db)) -> MasterFeedTokenResponse:
    """Rotate the master feed token and invalidate related caches."""
    logger.info("Request to rotate master feed token")
    db_settings = db.query(SettingsModel).first()
    if not db_settings:
        logger.warning("Cannot rotate master feed token: settings not found")
        raise HTTPException(status_code=404, detail="IMAP settings not found")

    new_token = secrets.token_hex(16)
    db_settings.master_feed_token = new_token
    db.commit()
    clear_master_feed_token_cache()
    bump_metadata_version()
    return MasterFeedTokenResponse(master_feed_token=new_token)
