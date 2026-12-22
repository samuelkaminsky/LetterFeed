import secrets
import threading
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from nanoid import generate
from sqlalchemy import text
from sqlalchemy.orm import Session, joinedload

from app.core.config import settings
from app.core.logging import get_logger
from app.core.sanitization import sanitize_html
from app.models.entries import Entry
from app.models.settings import Settings as SettingsModel
from app.schemas.entries import EntryCreate

logger = get_logger(__name__)


def _retention_cutoff(retention_days: int) -> datetime:
    """Return the naive-UTC cutoff before which entries are excluded from feeds."""
    return datetime.now(UTC).replace(tzinfo=None) - timedelta(days=retention_days)


def get_all_entries(
    db: Session, skip: int = 0, limit: int | None = None
) -> list[Entry]:
    """Retrieve all entries from all newsletters, sorted by received date."""
    logger.debug(f"Querying all entries with skip={skip}, limit={limit}")
    query = (
        db.query(Entry)
        .options(joinedload(Entry.newsletter))
        .order_by(Entry.received_at.desc())
    )

    if settings.feed_retention_days is not None:
        query = query.filter(
            Entry.received_at >= _retention_cutoff(settings.feed_retention_days)
        )

    query = query.offset(skip)

    if limit is not None:
        query = query.limit(limit)
    return query.all()


def get_entries_by_newsletter(
    db: Session, newsletter_id: str, skip: int = 0, limit: int | None = None
) -> list[Entry]:
    """Retrieve entries for a specific newsletter."""
    logger.debug(
        f"Querying entries for newsletter_id={newsletter_id}, skip={skip}, limit={limit}"
    )
    query = (
        db.query(Entry)
        .order_by(Entry.received_at.desc())
        .filter(Entry.newsletter_id == newsletter_id)
    )

    if settings.feed_retention_days is not None:
        query = query.filter(
            Entry.received_at >= _retention_cutoff(settings.feed_retention_days)
        )

    query = query.offset(skip)

    if limit is not None:
        query = query.limit(limit)

    return query.all()


def get_entries_by_newsletters(
    db: Session,
    newsletter_ids: Sequence[str],
    skip: int = 0,
    limit: int | None = None,
) -> list[Entry]:
    """Retrieve entries across a set of newsletters, sorted newest first."""
    if not newsletter_ids:
        return []
    logger.debug(
        f"Querying entries for {len(newsletter_ids)} newsletters, skip={skip}, limit={limit}"
    )
    query = (
        db.query(Entry)
        .options(joinedload(Entry.newsletter))
        .filter(Entry.newsletter_id.in_(newsletter_ids))
        .order_by(Entry.received_at.desc())
    )

    if settings.feed_retention_days is not None:
        query = query.filter(
            Entry.received_at >= _retention_cutoff(settings.feed_retention_days)
        )

    query = query.offset(skip)

    if limit is not None:
        query = query.limit(limit)

    return query.all()


def get_entry_by_message_id(
    db: Session, message_id: str, newsletter_id: str
) -> Entry | None:
    """Retrieve an entry by its message_id and newsletter_id."""
    logger.debug(
        f"Querying for entry with message_id={message_id} and newsletter_id={newsletter_id}"
    )
    return (
        db.query(Entry)
        .filter(Entry.message_id == message_id, Entry.newsletter_id == newsletter_id)
        .first()
    )


# In-memory cache for the latest entry timestamps: feed_id, "master", or "tag:<tag>" -> datetime | None
_latest_timestamp_cache: dict[str, datetime | None] = {}
_latest_timestamp_cache_lock = threading.Lock()


def get_latest_entry_timestamp(
    db: Session, newsletter_id: str | None = None
) -> datetime | None:
    """Retrieve the timestamp of the latest entry."""
    query = db.query(Entry.received_at).order_by(Entry.received_at.desc())
    if newsletter_id:
        query = query.filter(Entry.newsletter_id == newsletter_id)
    result = query.first()
    return result[0] if result else None


def get_latest_entry_timestamp_for_newsletters(
    db: Session, newsletter_ids: Sequence[str]
) -> datetime | None:
    """Retrieve the timestamp of the latest entry across a set of newsletters."""
    if not newsletter_ids:
        return None
    result = (
        db.query(Entry.received_at)
        .filter(Entry.newsletter_id.in_(newsletter_ids))
        .order_by(Entry.received_at.desc())
        .first()
    )
    return result[0] if result else None


def get_latest_entry_timestamp_cached(
    db: Session, newsletter_id: str | None = None
) -> datetime | None:
    """Retrieve the timestamp of the latest entry, cached in memory."""
    cache_key = newsletter_id or "master"
    with _latest_timestamp_cache_lock:
        if cache_key in _latest_timestamp_cache:
            return _latest_timestamp_cache[cache_key]

    val = get_latest_entry_timestamp(db, newsletter_id)
    with _latest_timestamp_cache_lock:
        _latest_timestamp_cache[cache_key] = val
    return val


def get_latest_entry_timestamp_for_tag_cached(
    db: Session, tag: str, newsletter_ids: Sequence[str]
) -> datetime | None:
    """Retrieve the latest entry timestamp for a tag feed, cached in memory."""
    normalized_tag = tag.strip().lower()
    if not normalized_tag or not newsletter_ids:
        return None
    cache_key = f"tag:{normalized_tag}"
    with _latest_timestamp_cache_lock:
        if cache_key in _latest_timestamp_cache:
            return _latest_timestamp_cache[cache_key]

    val = get_latest_entry_timestamp_for_newsletters(db, newsletter_ids)
    with _latest_timestamp_cache_lock:
        _latest_timestamp_cache[cache_key] = val
    return val


def clear_latest_timestamp_cache() -> None:
    """Clear the in-memory cache of the latest entry timestamps."""
    with _latest_timestamp_cache_lock:
        _latest_timestamp_cache.clear()


# Opaque token that changes whenever newsletter *metadata* (name, senders,
# membership) changes. It is folded into feed ETags so that changes which do not
# advance the latest-entry timestamp — renames, sender edits, create/delete —
# still produce a fresh ETag and bust cached feeds. Like the caches above, this
# is process-local and assumes a single worker (see clear_latest_timestamp_cache).
_metadata_version = secrets.token_hex(8)
_metadata_updated_at: datetime | None = None
_metadata_version_lock = threading.Lock()
_metadata_persist_lock = threading.Lock()


def _to_aware_utc(dt: datetime | None) -> datetime | None:
    """Normalize a naive or timezone-aware datetime to timezone-aware UTC."""
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def get_metadata_version() -> str:
    """Return the current newsletter-metadata version token."""
    with _metadata_version_lock:
        return _metadata_version


def get_metadata_updated_at() -> datetime | None:
    """Return the UTC timestamp of the last metadata/reprocess bump, if any."""
    with _metadata_version_lock:
        return _metadata_updated_at


def init_metadata_version_from_db(db: Session) -> str:
    """Load persisted metadata version and update timestamp from settings, generating a version if absent."""
    global _metadata_version, _metadata_updated_at
    with _metadata_persist_lock:
        db_settings = db.query(SettingsModel).first()
        updated_at: datetime | None = None
        if db_settings and db_settings.metadata_version:
            version = db_settings.metadata_version
            updated_at = _to_aware_utc(db_settings.metadata_updated_at)
        else:
            version = secrets.token_hex(8)
            if db_settings is not None:
                updated_at = _to_aware_utc(db_settings.metadata_updated_at)
                try:
                    db_settings.metadata_version = version
                    db.commit()
                except Exception as e:
                    db.rollback()
                    logger.warning(f"Failed to persist initial metadata_version: {e}")
        with _metadata_version_lock:
            _metadata_version = version
            _metadata_updated_at = updated_at
        return version


def bump_metadata_version(db: Session | None = None) -> str:
    """Invalidate feed ETags and persist metadata update timestamp after a metadata change."""
    global _metadata_version, _metadata_updated_at
    with _metadata_persist_lock:
        new_version = secrets.token_hex(8)
        now = datetime.now(UTC)
        with _metadata_version_lock:
            _metadata_version = new_version
            _metadata_updated_at = now
        if db is not None:
            try:
                db_settings = db.query(SettingsModel).first()
                if db_settings is not None:
                    db_settings.metadata_version = new_version
                    db_settings.metadata_updated_at = _normalize_received_at(now)
                    db.commit()
            except Exception as e:
                db.rollback()
                logger.warning(f"Failed to persist metadata_version: {e}")
        return new_version


def _normalize_received_at(received_at: datetime | None) -> datetime | None:
    """Convert timezone-aware datetimes to naive UTC for consistent SQLite storage."""
    if received_at is None or received_at.tzinfo is None:
        return received_at
    return received_at.astimezone(UTC).replace(tzinfo=None)


def create_entry(
    db: Session,
    entry: EntryCreate,
    newsletter_id: str,
    *,
    sanitize: bool = True,
) -> Entry:
    """Create a new entry for a newsletter."""
    logger.info(
        f"Creating new entry for newsletter_id={newsletter_id} with subject '{entry.subject}'"
    )

    entry_data = entry.model_dump()
    if entry_data.get("received_at") is not None:
        entry_data["received_at"] = _normalize_received_at(entry_data["received_at"])
    if sanitize:
        entry_data["body"] = sanitize_html(entry_data.get("body", ""))

    try:
        db_entry = Entry(id=generate(), **entry_data, newsletter_id=newsletter_id)
        db.add(db_entry)
        db.commit()
        db.refresh(db_entry)

        # Invalidate cache since a new entry is added
        clear_latest_timestamp_cache()

        logger.info(f"Successfully created entry with id={db_entry.id}")
        return db_entry
    except Exception as e:
        db.rollback()
        logger.error(f"Failed to create entry: {e}", exc_info=True)
        raise


def delete_entry(db: Session, newsletter_id: str, entry_id: str) -> bool:
    """Delete a single entry belonging to a newsletter."""
    db_entry = (
        db.query(Entry)
        .filter(Entry.id == entry_id, Entry.newsletter_id == newsletter_id)
        .first()
    )
    if db_entry is None:
        return False

    try:
        db.delete(db_entry)
        db.commit()
    except Exception as e:
        db.rollback()
        logger.error(f"Failed to delete entry id={entry_id}: {e}", exc_info=True)
        raise

    clear_latest_timestamp_cache()
    bump_metadata_version(db)
    logger.info(f"Deleted entry id={entry_id} from newsletter_id={newsletter_id}")
    return True


def _run_sqlite_post_purge_maintenance(db: Session) -> None:
    """Prune orphaned feed caches, then optimize, checkpoint WAL, and conditionally vacuum SQLite."""
    from app.crud.feed_cache import prune_orphaned_feed_caches

    try:
        pruned = prune_orphaned_feed_caches(db)
        if pruned > 0:
            logger.info(f"Pruned {pruned} orphaned feed_cache rows.")
    except Exception as e:
        db.rollback()
        logger.warning(f"Failed to prune orphaned feed caches: {e}")

    bind = db.get_bind()
    if bind.dialect.name != "sqlite":
        return
    try:
        db.execute(text("PRAGMA optimize"))
        db.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))
        freelist_count = int(db.execute(text("PRAGMA freelist_count")).scalar() or 0)
        page_count = int(db.execute(text("PRAGMA page_count")).scalar() or 0)
        # Release any implicit read transaction before opening an autocommit connection.
        db.commit()

        engine = bind.engine
        db_path = str(engine.url.database or "")
        should_vacuum = (
            db_path not in ("", ":memory:")
            and freelist_count > 0
            and (
                freelist_count >= 100
                or (page_count > 0 and freelist_count / page_count >= 0.25)
            )
        )
        if should_vacuum:
            logger.info(
                f"Vacuuming SQLite database ({freelist_count}/{page_count} free pages)"
            )
            with engine.connect().execution_options(
                isolation_level="AUTOCOMMIT"
            ) as conn:
                conn.execute(text("VACUUM"))
    except Exception as e:
        logger.warning(f"SQLite post-purge maintenance failed: {e}")


def get_all_entries_for_newsletter(db: Session, newsletter_id: str) -> list[Entry]:
    """Retrieve all stored entries for a newsletter newest first without retention filtering."""
    return (
        db.query(Entry)
        .filter(Entry.newsletter_id == newsletter_id)
        .order_by(Entry.received_at.desc())
        .all()
    )


def purge_old_entries(db: Session) -> int:
    """Delete entries older than the retention limit from the database.

    Returns the number of deleted entries.
    """
    if settings.feed_retention_days is None:
        return 0

    cutoff = _retention_cutoff(settings.feed_retention_days)
    logger.info(f"Purging database entries older than {cutoff}")
    try:
        deleted_count = (
            db.query(Entry)
            .filter(Entry.received_at < cutoff)
            .delete(synchronize_session=False)
        )
        db.commit()
        if deleted_count > 0:
            logger.info(f"Purged {deleted_count} old entries from the database.")
            clear_latest_timestamp_cache()
            # Purging never advances the latest-entry timestamp, so the ETag
            # must be invalidated explicitly or cached feeds keep serving the
            # aged-out entries.
            bump_metadata_version(db)
            _run_sqlite_post_purge_maintenance(db)
        return deleted_count
    except Exception as e:
        db.rollback()
        logger.error(f"Failed to purge old entries: {e}", exc_info=True)
        return 0
