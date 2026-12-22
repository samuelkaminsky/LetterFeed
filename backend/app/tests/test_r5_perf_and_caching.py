import json
import secrets
import uuid
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import Session

from alembic import command
from app.core.config import settings as app_settings
from app.core.database import engine as app_engine
from app.crud import entries as entries_crud
from app.crud import newsletters as newsletters_crud
from app.crud.entries import (
    _latest_timestamp_cache,
    bump_metadata_version,
    clear_latest_timestamp_cache,
    create_entry,
    get_latest_entry_timestamp_for_tag_cached,
    get_metadata_updated_at,
    init_metadata_version_from_db,
    purge_old_entries,
)
from app.crud.feed_cache import (
    _feed_gzip_cache,
    _feed_memory_cache,
    feed_cache_keys,
    prune_orphaned_feed_caches,
    set_cached_feed,
)
from app.crud.newsletters import (
    _tag_newsletter_ids_cache,
    clear_identity_cache,
    create_newsletter,
    get_newsletter_ids_by_tag_cached,
    update_newsletter,
)
from app.crud.settings import (
    create_initial_settings,
    create_or_update_settings,
    get_master_feed_token,
)
from app.models.entries import Entry
from app.models.feed_cache import FeedCache
from app.models.settings import Settings as SettingsModel
from app.schemas.entries import EntryCreate
from app.schemas.newsletters import NewsletterCreate, NewsletterUpdate
from app.schemas.settings import SettingsCreate
from app.services.feed_generator import generate_feed, generate_tag_feed


@contextmanager
def _count_queries():
    """Collect SQL statements executed against the app engine within the block."""
    statements: list[str] = []

    def _on_execute(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(app_engine, "before_cursor_execute", _on_execute)
    try:
        yield statements
    finally:
        event.remove(app_engine, "before_cursor_execute", _on_execute)


# ---------------------------------------------------------------------------
# Task 1: Precomputed Entry.summary and Entry.lead_image_url
# ---------------------------------------------------------------------------


def test_entry_mapper_events_populate_summary_and_lead_image_on_insert_and_update(
    db_session: Session,
) -> None:
    """SQLAlchemy mapper events populate and update summary/lead_image_url automatically."""
    nl = create_newsletter(
        db_session,
        NewsletterCreate(name="Derived Fields NL", sender_emails=["df@example.com"]),
    )
    assert nl is not None

    # 1. Insert with text + tracking pixel + hero image with UTM params.
    hero_entry = create_entry(
        db_session,
        EntryCreate(
            subject="Hero Issue",
            body=(
                '<p><img src="https://track.example.com/px.gif" width="1" height="1">'
                '<img src="https://cdn.example.com/hero.png?utm_source=nl&w=900" width="900">'
                "Lead <strong>story</strong> summary.</p>"
            ),
            message_id=f"<hero-{uuid.uuid4()}@example.com>",
        ),
        nl.id,
        sanitize=False,
    )
    assert hero_entry.summary == "Lead story summary."
    assert hero_entry.lead_image_url == "https://cdn.example.com/hero.png?w=900"

    # 2. Insert with text only (no image).
    text_only = create_entry(
        db_session,
        EntryCreate(
            subject="Text Only",
            body="<p>Plain paragraph without any images.</p>",
            message_id=f"<text-{uuid.uuid4()}@example.com>",
        ),
        nl.id,
        sanitize=False,
    )
    assert text_only.summary == "Plain paragraph without any images."
    assert text_only.lead_image_url is None

    # 3. Insert with image-only HTML (summary is empty string "", not None).
    image_only = create_entry(
        db_session,
        EntryCreate(
            subject="Image Only",
            body='<p><img src="https://cdn.example.com/poster.webp" width="600"></p>',
            message_id=f"<img-{uuid.uuid4()}@example.com>",
        ),
        nl.id,
        sanitize=False,
    )
    assert image_only.summary == ""
    assert image_only.lead_image_url == "https://cdn.example.com/poster.webp"

    # 4. Insert with empty body sets both derived fields to None.
    empty_entry = create_entry(
        db_session,
        EntryCreate(
            subject="Empty Body",
            body="",
            message_id=f"<empty-{uuid.uuid4()}@example.com>",
        ),
        nl.id,
        sanitize=False,
    )
    assert empty_entry.summary is None
    assert empty_entry.lead_image_url is None

    # 5. Updating body (like email_processor reprocess/reextract) recomputes both fields.
    hero_entry.body = (
        '<p>Updated text <img src="https://cdn.example.com/new.jpg" width="800"></p>'
    )
    db_session.commit()
    db_session.refresh(hero_entry)
    assert hero_entry.summary == "Updated text"
    assert hero_entry.lead_image_url == "https://cdn.example.com/new.jpg"

    # 6. Clearing body clears derived fields to None.
    hero_entry.body = ""
    db_session.commit()
    db_session.refresh(hero_entry)
    assert hero_entry.summary is None
    assert hero_entry.lead_image_url is None

    # 7. Updating an unrelated attribute does not re-parse body.
    with (
        patch(
            "app.models.entries.html_to_plain_summary",
            side_effect=AssertionError("should not re-parse"),
        ),
        patch(
            "app.models.entries.extract_lead_image_url",
            side_effect=AssertionError("should not re-parse"),
        ),
    ):
        text_only.subject = "Renamed Subject"
        db_session.commit()
        db_session.refresh(text_only)
    assert text_only.subject == "Renamed Subject"
    assert text_only.summary == "Plain paragraph without any images."


def test_feed_generator_reuses_precomputed_fields_without_reparsing(
    db_session: Session,
) -> None:
    """Atom, RSS, and JSON Feed rendering reuse stored summary/lead_image_url without BS4."""
    nl = create_newsletter(
        db_session,
        NewsletterCreate(name="Fast Render NL", sender_emails=["fast@example.com"]),
    )
    assert nl is not None

    base_time = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    create_entry(
        db_session,
        EntryCreate(
            subject="With Image",
            body=(
                '<p><img src="https://cdn.example.com/banner.png" width="800">'
                "Summary with image.</p>"
            ),
            message_id=f"<e1-{uuid.uuid4()}@example.com>",
            received_at=base_time + timedelta(minutes=3),
        ),
        nl.id,
        sanitize=False,
    )
    create_entry(
        db_session,
        EntryCreate(
            subject="No Image",
            body="<p>Summary with no image.</p>",
            message_id=f"<e2-{uuid.uuid4()}@example.com>",
            received_at=base_time + timedelta(minutes=2),
        ),
        nl.id,
        sanitize=False,
    )
    create_entry(
        db_session,
        EntryCreate(
            subject="Image Only Subject",
            body='<p><img src="https://cdn.example.com/only.webp" width="600"></p>',
            message_id=f"<e3-{uuid.uuid4()}@example.com>",
            received_at=base_time + timedelta(minutes=1),
        ),
        nl.id,
        sanitize=False,
    )
    create_entry(
        db_session,
        EntryCreate(
            subject="Empty Body Subject",
            body="",
            message_id=f"<e4-{uuid.uuid4()}@example.com>",
            received_at=base_time,
        ),
        nl.id,
        sanitize=False,
    )

    with (
        patch(
            "app.services.feed_generator.html_to_plain_summary",
            side_effect=AssertionError("html_to_plain_summary must not be called"),
        ),
        patch(
            "app.services.feed_generator.extract_lead_image_url",
            side_effect=AssertionError("extract_lead_image_url must not be called"),
        ),
    ):
        atom_bytes = generate_feed(
            db_session, nl.id, base_url="https://feeds.example.com", feed_format="atom"
        )
        rss_bytes = generate_feed(
            db_session, nl.id, base_url="https://feeds.example.com", feed_format="rss"
        )
        json_bytes = generate_feed(
            db_session, nl.id, base_url="https://feeds.example.com", feed_format="json"
        )

    assert atom_bytes is not None
    assert rss_bytes is not None
    assert json_bytes is not None

    json_items = json.loads(json_bytes.decode("utf-8"))["items"]
    by_title = {item["title"]: item for item in json_items}
    assert by_title["With Image"]["summary"] == "Summary with image."
    assert by_title["With Image"]["image"] == "https://cdn.example.com/banner.png"
    assert by_title["No Image"]["summary"] == "Summary with no image."
    assert "image" not in by_title["No Image"]
    assert by_title["Image Only Subject"]["summary"] == "Image Only Subject"
    assert (
        by_title["Image Only Subject"]["image"] == "https://cdn.example.com/only.webp"
    )
    assert by_title["Empty Body Subject"]["summary"] == "Empty Body Subject"
    assert "image" not in by_title["Empty Body Subject"]

    rss_root = ET.fromstring(rss_bytes)
    rss_items = {
        item.findtext("title"): item for item in rss_root.findall("channel/item")
    }
    assert rss_items["With Image"].findtext("description") == "Summary with image."
    enclosure = rss_items["With Image"].find("enclosure")
    assert enclosure is not None
    assert enclosure.get("url") == "https://cdn.example.com/banner.png"
    assert rss_items["No Image"].find("enclosure") is None


def test_feed_generator_falls_back_lazily_for_legacy_rows(db_session: Session) -> None:
    """Legacy pre-migration rows with NULL summary/lead_image_url still render lazily."""
    nl = create_newsletter(
        db_session,
        NewsletterCreate(name="Legacy NL", sender_emails=["legacy@example.com"]),
    )
    assert nl is not None

    entry = create_entry(
        db_session,
        EntryCreate(
            subject="Legacy Issue",
            body=(
                '<p><img src="https://cdn.example.com/legacy.jpg" width="640">'
                "Legacy body copy.</p>"
            ),
            message_id=f"<legacy-{uuid.uuid4()}@example.com>",
        ),
        nl.id,
        sanitize=False,
    )

    # Simulate a pre-migration row where summary & lead_image_url were never populated.
    db_session.execute(
        text(
            "UPDATE entries SET summary = NULL, lead_image_url = NULL WHERE id = :eid"
        ),
        {"eid": entry.id},
    )
    db_session.commit()
    db_session.expire_all()

    reloaded = db_session.query(Entry).filter(Entry.id == entry.id).one()
    assert reloaded.summary is None
    assert reloaded.lead_image_url is None

    json_bytes = generate_feed(
        db_session, nl.id, base_url="https://feeds.example.com", feed_format="json"
    )
    assert json_bytes is not None
    item = json.loads(json_bytes.decode("utf-8"))["items"][0]
    assert item["summary"] == "Legacy body copy."
    assert item["image"] == "https://cdn.example.com/legacy.jpg"

    rss_bytes = generate_feed(
        db_session, nl.id, base_url="https://feeds.example.com", feed_format="rss"
    )
    assert rss_bytes is not None
    rss_item = ET.fromstring(rss_bytes).find("channel/item")
    assert rss_item is not None
    assert rss_item.findtext("description") == "Legacy body copy."
    enclosure = rss_item.find("enclosure")
    assert enclosure is not None
    assert enclosure.get("url") == "https://cdn.example.com/legacy.jpg"


# ---------------------------------------------------------------------------
# Task 2: Persisted Settings.metadata_updated_at
# ---------------------------------------------------------------------------


def test_metadata_updated_at_persists_and_hydrates_across_restarts(
    client: TestClient, db_session: Session
) -> None:
    """metadata_updated_at survives process restarts and prevents false IMS 304s."""
    create_initial_settings(db_session)
    nl = create_newsletter(
        db_session,
        NewsletterCreate(name="Meta Restart NL", sender_emails=["meta@example.com"]),
    )
    assert nl is not None

    old_entry_time = datetime.now(UTC) - timedelta(hours=2)
    create_entry(
        db_session,
        EntryCreate(
            subject="Old Entry",
            body="<p>Content</p>",
            message_id=f"<meta-{uuid.uuid4()}@example.com>",
            received_at=old_entry_time,
        ),
        nl.id,
    )

    bump_metadata_version(db_session)
    bumped_at = get_metadata_updated_at()
    assert bumped_at is not None
    assert bumped_at.tzinfo == UTC

    db_settings = db_session.query(SettingsModel).first()
    assert db_settings is not None
    assert db_settings.metadata_updated_at is not None

    # Simulate process restart: wipe in-memory version, timestamp, and caches.
    _feed_memory_cache.clear()
    _feed_gzip_cache.clear()
    clear_latest_timestamp_cache()
    clear_identity_cache()
    entries_crud._metadata_version = secrets.token_hex(8)
    entries_crud._metadata_updated_at = None

    init_metadata_version_from_db(db_session)
    hydrated = get_metadata_updated_at()
    assert hydrated is not None
    assert hydrated.tzinfo == UTC
    assert hydrated == bumped_at

    # An IMS-only client holding the older entry timestamp must get 200 after restart.
    old_ims = format_datetime(old_entry_time, usegmt=True)
    res_200 = client.get(f"/feeds/{nl.id}", headers={"If-Modified-Since": old_ims})
    assert res_200.status_code == 200
    last_modified = res_200.headers["Last-Modified"]

    # Now a warm IMS-only request with the hydrated Last-Modified returns 304 with 0 DB queries.
    nl_id = nl.id
    with _count_queries() as statements:
        res_304 = client.get(
            f"/feeds/{nl_id}", headers={"If-Modified-Since": last_modified}
        )
    assert res_304.status_code == 304
    assert statements == [], f"IMS 304 issued DB queries: {statements}"


def test_init_metadata_version_normalizes_naive_and_none_updated_at(
    db_session: Session,
) -> None:
    """init_metadata_version_from_db handles NULL and naive UTC values safely."""
    create_initial_settings(db_session)
    db_settings = db_session.query(SettingsModel).first()
    assert db_settings is not None

    # NULL metadata_updated_at resets in-memory timestamp to None.
    bump_metadata_version()
    assert get_metadata_updated_at() is not None
    db_settings.metadata_updated_at = None
    db_session.commit()

    init_metadata_version_from_db(db_session)
    assert get_metadata_updated_at() is None

    # Naive UTC timestamp stored in SQLite hydrates as aware UTC.
    naive_ts = datetime(2026, 12, 21, 9, 30, 15, 123456)
    db_settings.metadata_updated_at = naive_ts
    db_session.commit()

    init_metadata_version_from_db(db_session)
    hydrated = get_metadata_updated_at()
    assert hydrated == naive_ts.replace(tzinfo=UTC)
    assert hydrated is not None and hydrated.tzinfo == UTC


# ---------------------------------------------------------------------------
# Task 3: Zero-DB-query 304 hot path for tag feeds
# ---------------------------------------------------------------------------


def test_tag_feed_304_makes_no_db_queries_and_caches_negative_tags(
    client: TestClient, db_session: Session
) -> None:
    """Warm tag feed 304s (including secured) and repeated missing-tag 404s hit 0 DB queries."""
    nl = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Tag Perf NL",
            sender_emails=[f"tagperf_{uuid.uuid4()}@example.com"],
            tags=["Tech", "AI"],
        ),
    )
    assert nl is not None
    create_entry(
        db_session,
        EntryCreate(
            subject="Tagged Entry",
            body="<p>Tagged content</p>",
            message_id=f"<tag-{uuid.uuid4()}@example.com>",
        ),
        nl.id,
    )

    # First fetch warms tag-membership, tag-timestamp, and feed caches.
    warm = client.get("/feeds/tag/Tech")
    assert warm.status_code == 200
    etag = warm.headers["ETag"]
    last_modified = warm.headers["Last-Modified"]
    assert "tech" in _tag_newsletter_ids_cache
    assert "tag:tech" in _latest_timestamp_cache

    # Warm ETag 304 hits zero DB queries.
    with _count_queries() as statements:
        res_etag = client.get("/feeds/tag/tech", headers={"If-None-Match": etag})
    assert res_etag.status_code == 304
    assert statements == [], f"tag 304 (ETag) issued DB queries: {statements}"

    # Warm IMS 304 hits zero DB queries.
    with _count_queries() as statements:
        res_ims = client.get(
            "/feeds/tag/TECH", headers={"If-Modified-Since": last_modified}
        )
    assert res_ims.status_code == 304
    assert statements == [], f"tag 304 (IMS) issued DB queries: {statements}"

    # Missing tag is negatively cached so repeated 404s hit zero DB queries.
    missing_tag = f"missing-{uuid.uuid4().hex[:8]}"
    assert client.get(f"/feeds/tag/{missing_tag}").status_code == 404
    with _count_queries() as statements:
        res_404 = client.get(f"/feeds/tag/{missing_tag}")
    assert res_404.status_code == 404
    assert statements == [], f"repeated missing tag issued DB queries: {statements}"

    # Enable auth and verify secured tag feed warm 304 also hits zero DB queries.
    create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.test.com",
            imap_username="user",
            imap_password="secret",
            auth_username="admin",
            auth_password="password",
        ),
    )
    token = get_master_feed_token(db_session)
    assert token

    warm_sec = client.get(f"/feeds/tag/tech?token={token}&format=json")
    assert warm_sec.status_code == 200
    sec_etag = warm_sec.headers["ETag"]

    with _count_queries() as statements:
        res_sec = client.get(
            f"/feeds/tag/tech?token={token}&format=json",
            headers={"If-None-Match": sec_etag},
        )
    assert res_sec.status_code == 304
    assert statements == [], f"secured tag 304 issued DB queries: {statements}"


def test_tag_feed_cache_miss_skips_redundant_get_newsletters_by_tag(
    client: TestClient, db_session: Session
) -> None:
    """Tag feed router passes cached newsletter_ids to generate_tag_feed on cache misses."""
    nl = create_newsletter(
        db_session,
        NewsletterCreate(
            name="No Requery NL",
            sender_emails=[f"noreq_{uuid.uuid4()}@example.com"],
            tags=["systems"],
        ),
    )
    assert nl is not None
    create_entry(
        db_session,
        EntryCreate(
            subject="Systems Entry",
            body="<p>Systems body</p>",
            message_id=f"<sys-{uuid.uuid4()}@example.com>",
        ),
        nl.id,
    )

    with patch(
        "app.services.feed_generator.get_newsletters_by_tag",
        side_effect=AssertionError("should not re-query newsletters by tag"),
    ):
        resp = client.get("/feeds/tag/systems?format=json")
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["title"] == "LetterFeed: #systems"
    assert len(payload["items"]) == 1

    # Direct call without newsletter_ids still resolves newsletters cleanly.
    direct = generate_tag_feed(
        db_session, "systems", base_url="https://feeds.example.com", feed_format="json"
    )
    assert direct is not None
    assert len(json.loads(direct.decode("utf-8"))["items"]) == 1


def test_tag_feed_invalidation_on_entry_add_and_tag_edit(
    client: TestClient, db_session: Session
) -> None:
    """Adding entries or editing newsletter tags invalidates tag membership and timestamp caches."""
    nl1 = create_newsletter(
        db_session,
        NewsletterCreate(
            name="NL 1",
            sender_emails=[f"t1_{uuid.uuid4()}@example.com"],
            tags=["science"],
        ),
    )
    nl2 = create_newsletter(
        db_session,
        NewsletterCreate(
            name="NL 2",
            sender_emails=[f"t2_{uuid.uuid4()}@example.com"],
            tags=["other"],
        ),
    )
    assert nl1 is not None and nl2 is not None

    t1 = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)
    t2 = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)
    create_entry(
        db_session,
        EntryCreate(
            subject="Science One",
            body="<p>One</p>",
            message_id=f"<s1-{uuid.uuid4()}@example.com>",
            received_at=t1,
        ),
        nl1.id,
    )
    create_entry(
        db_session,
        EntryCreate(
            subject="Science Two",
            body="<p>Two</p>",
            message_id=f"<s2-{uuid.uuid4()}@example.com>",
            received_at=t2,
        ),
        nl2.id,
    )

    resp1 = client.get("/feeds/tag/science?format=json")
    assert resp1.status_code == 200
    etag1 = resp1.headers["ETag"]
    assert len(resp1.json()["items"]) == 1
    assert get_latest_entry_timestamp_for_tag_cached(
        db_session, "science", (nl1.id,)
    ) == t1.replace(tzinfo=None)

    # Tag nl2 with "science" -> invalidates both identity and timestamp caches.
    update_newsletter(
        db_session,
        nl2.id,
        NewsletterUpdate(
            name="NL 2",
            sender_emails=[nl2.senders[0].email],
            tags=["other", "science"],
        ),
    )
    assert "science" not in _tag_newsletter_ids_cache
    assert "tag:science" not in _latest_timestamp_cache

    resp2 = client.get(
        "/feeds/tag/science?format=json", headers={"If-None-Match": etag1}
    )
    assert resp2.status_code == 200
    assert resp2.headers["ETag"] != etag1
    assert len(resp2.json()["items"]) == 2
    assert _latest_timestamp_cache["tag:science"] == t2.replace(tzinfo=None)

    # Remove "science" from both newsletters -> tag feed returns 404.
    update_newsletter(
        db_session,
        nl1.id,
        NewsletterUpdate(name="NL 1", sender_emails=[nl1.senders[0].email], tags=[]),
    )
    update_newsletter(
        db_session,
        nl2.id,
        NewsletterUpdate(
            name="NL 2", sender_emails=[nl2.senders[0].email], tags=["other"]
        ),
    )
    assert client.get("/feeds/tag/science").status_code == 404


def test_tag_newsletter_ids_cache_is_lru_bounded(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tag membership cache evicts least-recently-used entries at its configured cap."""
    monkeypatch.setattr(newsletters_crud, "_TAG_NEWSLETTER_IDS_CACHE_MAX", 2)
    clear_identity_cache()

    assert get_newsletter_ids_by_tag_cached(db_session, "   ") == ()
    assert len(_tag_newsletter_ids_cache) == 0

    get_newsletter_ids_by_tag_cached(db_session, "alpha")
    get_newsletter_ids_by_tag_cached(db_session, "beta")
    # Touch alpha so beta becomes least-recently used.
    get_newsletter_ids_by_tag_cached(db_session, "alpha")
    get_newsletter_ids_by_tag_cached(db_session, "gamma")

    assert list(_tag_newsletter_ids_cache.keys()) == ["alpha", "gamma"]


# ---------------------------------------------------------------------------
# Task 4: Prune orphaned feed_cache rows
# ---------------------------------------------------------------------------


def test_prune_orphaned_feed_caches_keeps_live_and_removes_stale(
    db_session: Session,
) -> None:
    """prune_orphaned_feed_caches removes deleted newsletter/tag rows across all formats."""
    active_nl = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Active NL",
            sender_emails=[f"act_{uuid.uuid4()}@example.com"],
            tags=["Tech", "AI"],
            is_active=True,
        ),
    )
    paused_nl = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Paused NL",
            sender_emails=[f"pau_{uuid.uuid4()}@example.com"],
            tags=["Digest"],
            is_active=False,
        ),
    )
    assert active_nl is not None and paused_nl is not None

    valid_keys = [
        *feed_cache_keys("master"),
        *feed_cache_keys(active_nl.id),
        *feed_cache_keys(paused_nl.id),
        *feed_cache_keys("tag:tech"),
        *feed_cache_keys("tag:ai"),
        *feed_cache_keys("tag:digest"),
    ]
    orphan_keys = [
        *feed_cache_keys("deleted_nl_123"),
        *feed_cache_keys("tag:retired"),
        "stray_unknown_key",
    ]

    for key in [*valid_keys, *orphan_keys]:
        set_cached_feed(db_session, key, '"etag"', f"<feed id='{key}'/>")
        _feed_gzip_cache[key] = ('"etag"', b"gz")

    pruned = prune_orphaned_feed_caches(db_session)
    assert pruned == len(orphan_keys)

    remaining = {row[0] for row in db_session.query(FeedCache.feed_id).all()}
    assert remaining == set(valid_keys)

    for key in orphan_keys:
        assert key not in _feed_memory_cache
        assert key not in _feed_gzip_cache
    for key in valid_keys:
        assert key in _feed_memory_cache
        assert key in _feed_gzip_cache

    # Second call is a no-op.
    assert prune_orphaned_feed_caches(db_session) == 0


def test_purge_old_entries_prunes_orphaned_feed_caches(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Post-purge maintenance prunes orphaned FeedCache rows while retaining live caches."""
    create_initial_settings(db_session)
    nl = create_newsletter(
        db_session,
        NewsletterCreate(
            name="Purge Prune NL",
            sender_emails=[f"pp_{uuid.uuid4()}@example.com"],
            tags=["live"],
        ),
    )
    assert nl is not None

    create_entry(
        db_session,
        EntryCreate(
            subject="Expired Entry",
            body="<p>Old</p>",
            message_id=f"<exp-{uuid.uuid4()}@example.com>",
            received_at=datetime.now(UTC) - timedelta(days=30),
        ),
        nl.id,
    )

    live_keys = [
        *feed_cache_keys("master"),
        *feed_cache_keys(nl.id),
        *feed_cache_keys("tag:live"),
    ]
    orphan_keys = [
        *feed_cache_keys("ghost_nl"),
        *feed_cache_keys("tag:deadtag"),
    ]
    for key in [*live_keys, *orphan_keys]:
        set_cached_feed(db_session, key, '"etag"', "<feed/>")

    monkeypatch.setitem(app_settings.__dict__, "feed_retention_days", 7)
    assert purge_old_entries(db_session) == 1

    remaining = {row[0] for row in db_session.query(FeedCache.feed_id).all()}
    assert remaining == set(live_keys)


# ---------------------------------------------------------------------------
# Alembic migration upgrade / downgrade test (Config() without alembic.ini)
# ---------------------------------------------------------------------------


def test_alembic_r5_migration_upgrade_and_downgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Upgrade to head, verify new R5 columns, downgrade to c9e5a13d7f24, and re-upgrade."""
    db_file = tmp_path / "r5_migration.db"
    db_url = f"sqlite:///{db_file}"
    backend_dir = Path(__file__).resolve().parents[2]
    alembic_cfg = Config()
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))

    monkeypatch.setitem(app_settings.__dict__, "database_url", db_url)

    command.upgrade(alembic_cfg, "head")

    engine = create_engine(db_url)
    try:
        inspector = inspect(engine)
        entry_cols = {col["name"]: col for col in inspector.get_columns("entries")}
        assert "summary" in entry_cols
        assert entry_cols["summary"]["nullable"] is True
        assert "lead_image_url" in entry_cols
        assert entry_cols["lead_image_url"]["nullable"] is True

        settings_cols = {col["name"]: col for col in inspector.get_columns("settings")}
        assert "metadata_updated_at" in settings_cols
        assert settings_cols["metadata_updated_at"]["nullable"] is True

        with engine.begin() as conn:
            conn.execute(
                text("INSERT INTO newsletters (id, name) VALUES ('nl-r5', 'R5 NL')")
            )
            conn.execute(
                text(
                    "INSERT INTO entries "
                    "(id, newsletter_id, subject, body, message_id, summary, lead_image_url) "
                    "VALUES (:id, :nl_id, :subj, :body, :mid, :summary, :img)"
                ),
                {
                    "id": "entry-r5",
                    "nl_id": "nl-r5",
                    "subj": "R5 Subject",
                    "body": "<p>R5 Body</p>",
                    "mid": "<r5@example.com>",
                    "summary": "R5 Body",
                    "img": "https://cdn.example.com/r5.png",
                },
            )
            conn.execute(
                text(
                    "INSERT INTO settings (id, metadata_version, metadata_updated_at) "
                    "VALUES (1, 'abc123', '2026-12-22 06:00:00')"
                )
            )
    finally:
        engine.dispose()

    command.downgrade(alembic_cfg, "c9e5a13d7f24")

    engine = create_engine(db_url)
    try:
        inspector = inspect(engine)
        entry_col_names = {col["name"] for col in inspector.get_columns("entries")}
        assert "summary" not in entry_col_names
        assert "lead_image_url" not in entry_col_names

        settings_col_names = {col["name"] for col in inspector.get_columns("settings")}
        assert "metadata_updated_at" not in settings_col_names
    finally:
        engine.dispose()

    command.upgrade(alembic_cfg, "head")

    engine = create_engine(db_url)
    try:
        inspector = inspect(engine)
        entry_col_names = {col["name"] for col in inspector.get_columns("entries")}
        assert {"summary", "lead_image_url"}.issubset(entry_col_names)

        settings_col_names = {col["name"] for col in inspector.get_columns("settings")}
        assert "metadata_updated_at" in settings_col_names
    finally:
        engine.dispose()
