import gzip
import hashlib
import threading
from collections import OrderedDict
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.crud.entries import get_metadata_version
from app.models.feed_cache import FeedCache
from app.models.newsletters import Newsletter

logger = get_logger(__name__)


def compute_feed_etag(identifier: str, timestamp: datetime | None) -> str:
    """Generate an ETag from the feed identity, latest entry timestamp, and metadata.

    The newsletter-metadata version is folded in so renames/sender edits/deletes
    and retention purges (which don't advance the latest timestamp) still change
    the ETag.
    """
    # isoformat is timezone-independent; .timestamp() on a naive datetime would
    # assume the server's local timezone and change the ETag across environments.
    ts_str = timestamp.isoformat() if timestamp else "empty"
    parts = [identifier, ts_str, get_metadata_version()]
    etag_raw = "-".join(parts)
    return f'"{hashlib.md5(etag_raw.encode()).hexdigest()}"'


# Bounded in-memory cache for feeds: feed_id -> (etag, content_str)
_FEED_MEMORY_CACHE_MAX = 64
_feed_memory_cache: OrderedDict[str, tuple[str, str]] = OrderedDict()
_feed_memory_cache_lock = threading.Lock()


def _store_in_memory_cache(feed_id: str, etag: str, content_str: str) -> None:
    """Store a feed entry in the bounded LRU memory cache under lock."""
    with _feed_memory_cache_lock:
        _feed_memory_cache[feed_id] = (etag, content_str)
        _feed_gzip_cache.pop(feed_id, None)
        _feed_memory_cache.move_to_end(feed_id)
        while len(_feed_memory_cache) > _FEED_MEMORY_CACHE_MAX:
            _feed_memory_cache.popitem(last=False)


# Pre-compressed feed bodies: feed_id -> (etag, gzip_bytes). Compressing once per
# ETag avoids re-gzipping a multi-MB feed (GZipMiddleware, level 9) on every full
# response. Bounded by the same LRU size as the content cache.
_feed_gzip_cache: OrderedDict[str, tuple[str, bytes]] = OrderedDict()


def get_gzipped_feed(feed_id: str, etag: str, content: bytes | str) -> bytes:
    """Return the gzip-compressed feed body, compressing at most once per ETag."""
    with _feed_memory_cache_lock:
        cached = _feed_gzip_cache.get(feed_id)
        if cached and cached[0] == etag:
            _feed_gzip_cache.move_to_end(feed_id)
            return cached[1]

    content_bytes = content.encode("utf-8") if isinstance(content, str) else content
    compressed = gzip.compress(content_bytes, compresslevel=6)
    with _feed_memory_cache_lock:
        _feed_gzip_cache[feed_id] = (etag, compressed)
        _feed_gzip_cache.move_to_end(feed_id)
        while len(_feed_gzip_cache) > _FEED_MEMORY_CACHE_MAX:
            _feed_gzip_cache.popitem(last=False)
    return compressed


def get_cached_feed(db: Session, feed_id: str, current_etag: str) -> str | None:
    """Retrieve cached feed content if the etag matches current_etag."""
    logger.debug(
        f"Checking cache for feed_id={feed_id} with current_etag={current_etag}"
    )

    # Check in-memory cache first
    with _feed_memory_cache_lock:
        if feed_id in _feed_memory_cache:
            cached_etag, cached_content = _feed_memory_cache[feed_id]
            if cached_etag == current_etag:
                logger.debug(
                    f"Memory cache hit for feed_id={feed_id} with etag={current_etag}"
                )
                _feed_memory_cache.move_to_end(feed_id)
                return cached_content

    # Fall back to DB cache outside the memory lock
    cache_entry = db.query(FeedCache).filter(FeedCache.feed_id == feed_id).first()
    if cache_entry and cache_entry.etag == current_etag:
        logger.debug(
            f"DB Cache hit for feed_id={feed_id} with etag={current_etag}. Updating memory cache."
        )
        _store_in_memory_cache(feed_id, current_etag, cache_entry.content)
        return cache_entry.content

    logger.debug(f"Cache miss for feed_id={feed_id}")
    return None


def set_cached_feed(db: Session, feed_id: str, etag: str, content: bytes | str) -> None:
    """Insert or update (upsert) feed content and etag in the cache."""
    logger.info(f"Caching feed_id={feed_id} with etag={etag}")
    content_str = content.decode("utf-8") if isinstance(content, bytes) else content

    # Update memory cache
    _store_in_memory_cache(feed_id, etag, content_str)

    # Update DB cache
    now = datetime.now(UTC)
    cache_entry = db.query(FeedCache).filter(FeedCache.feed_id == feed_id).first()
    if cache_entry:
        cache_entry.etag = etag
        cache_entry.content = content_str
        cache_entry.generated_at = now
    else:
        cache_entry = FeedCache(
            feed_id=feed_id,
            etag=etag,
            content=content_str,
            generated_at=now,
        )
        db.add(cache_entry)
    db.commit()


def feed_cache_keys(feed_id: str) -> tuple[str, str, str]:
    """Return the Atom, RSS, and JSON cache keys for a feed identifier."""
    return (feed_id, f"{feed_id}:rss", f"{feed_id}:json")


def delete_cached_feed(db: Session, feed_id: str) -> None:
    """Delete cached Atom, RSS, and JSON feed content for a feed_id."""
    logger.info(f"Invalidating cache for feed_id={feed_id}")
    keys = feed_cache_keys(feed_id)
    with _feed_memory_cache_lock:
        for key in keys:
            _feed_memory_cache.pop(key, None)
            _feed_gzip_cache.pop(key, None)
    db.query(FeedCache).filter(FeedCache.feed_id.in_(keys)).delete(
        synchronize_session=False
    )
    db.commit()


def prune_orphaned_feed_caches(db: Session) -> int:
    """Delete FeedCache rows no longer tied to master, an existing newsletter, or a live tag."""
    valid_keys: set[str] = set(feed_cache_keys("master"))
    for nl_id, raw_tags in db.query(Newsletter.id, Newsletter.tags).all():
        valid_keys.update(feed_cache_keys(nl_id))
        if raw_tags:
            for item in raw_tags.split(","):
                normalized_tag = item.strip().lower()
                if normalized_tag:
                    valid_keys.update(feed_cache_keys(f"tag:{normalized_tag}"))

    existing_keys = [row[0] for row in db.query(FeedCache.feed_id).all()]
    orphan_keys = [key for key in existing_keys if key not in valid_keys]
    if not orphan_keys:
        return 0

    with _feed_memory_cache_lock:
        for key in orphan_keys:
            _feed_memory_cache.pop(key, None)
            _feed_gzip_cache.pop(key, None)

    deleted = 0
    chunk_size = 500
    for start in range(0, len(orphan_keys), chunk_size):
        chunk = orphan_keys[start : start + chunk_size]
        deleted += (
            db.query(FeedCache)
            .filter(FeedCache.feed_id.in_(chunk))
            .delete(synchronize_session=False)
        )
    db.commit()
    return deleted
