import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from alembic import command
from app.core.config import settings as app_settings
from app.core.database import engine as test_engine
from app.core.database import get_db
from app.crud.entries import create_entry, delete_entry, purge_old_entries
from app.crud.newsletters import (
    create_newsletter,
    delete_newsletter,
    get_newsletter_by_identifier,
    rotate_newsletter_id,
    update_newsletter,
)
from app.crud.search import (
    drop_entries_fts,
    init_entries_fts,
    rebuild_entries_fts,
    sanitize_fts_query,
    search_entries,
)
from app.models.entries import Entry
from app.models.newsletters import Newsletter as NewsletterModel
from app.routers.search import router as search_router
from app.schemas.entries import EntryCreate, EntrySearchResponse
from app.schemas.newsletters import (
    Newsletter as NewsletterSchema,
)
from app.schemas.newsletters import (
    NewsletterBase,
    NewsletterConfigItem,
    NewsletterCreate,
    NewsletterExportPayload,
    NewsletterUpdate,
    PreviewExtractRequest,
)


def _create_sample_newsletter(
    db: Session,
    name: str,
    email: str,
    *,
    slug: str | None = None,
    strip_before_text: str | None = None,
) -> NewsletterModel:
    nl = create_newsletter(
        db,
        NewsletterCreate(
            name=name,
            slug=slug,
            sender_emails=[email],
            strip_before_text=strip_before_text,
        ),
    )
    assert nl is not None
    return nl


def test_strip_before_text_and_unsubscribe_url_schemas() -> None:
    """Validate strip_before_text normalization/bounds and read-only unsubscribe_url."""
    default_nl = NewsletterBase(name="Default")
    assert default_nl.strip_before_text is None
    assert "unsubscribe_url" not in NewsletterBase.model_fields
    assert "unsubscribe_url" not in NewsletterCreate.model_fields
    assert "unsubscribe_url" not in NewsletterUpdate.model_fields
    assert "unsubscribe_url" not in NewsletterConfigItem.model_fields
    assert "unsubscribe_url" in NewsletterSchema.model_fields

    for blank in [None, "", "   ", "\t\n  "]:
        created = NewsletterCreate(
            name="Blank",
            sender_emails=["blank@example.com"],
            strip_before_text=blank,
        )
        assert created.strip_before_text is None
        preview = PreviewExtractRequest(html="<p>Hi</p>", strip_before_text=blank)
        assert preview.strip_before_text is None

    trimmed_update = NewsletterUpdate(
        name="Trimmed",
        sender_emails=["trim@example.com"],
        strip_before_text="  Top Stories  ",
    )
    assert trimmed_update.strip_before_text == "Top Stories"

    trimmed_preview = PreviewExtractRequest(
        html="<p>Hi</p>", strip_before_text="  Read online  "
    )
    assert trimmed_preview.strip_before_text == "Read online"

    max_marker = "m" * 200
    boundary = NewsletterConfigItem(
        name="Boundary",
        sender_emails=["bound@example.com"],
        strip_before_text=f"  {max_marker}  ",
    )
    assert boundary.strip_before_text == max_marker
    assert (
        PreviewExtractRequest(
            html="<p>Hi</p>", strip_before_text=f"  {max_marker}  "
        ).strip_before_text
        == max_marker
    )

    with pytest.raises(ValidationError):
        NewsletterBase(name="TooLong", strip_before_text="m" * 201)
    with pytest.raises(ValidationError):
        NewsletterUpdate(
            name="TooLong",
            sender_emails=["too@example.com"],
            strip_before_text="m" * 201,
        )
    with pytest.raises(ValidationError):
        NewsletterConfigItem(
            name="TooLong",
            sender_emails=["too@example.com"],
            strip_before_text="m" * 201,
        )
    with pytest.raises(ValidationError):
        PreviewExtractRequest(html="<p>Hi</p>", strip_before_text="m" * 201)

    payload = NewsletterExportPayload(
        exported_at=datetime(2026, 12, 22, 12, 0, 0, tzinfo=UTC),
        newsletters=[
            NewsletterConfigItem(
                name="Exported",
                sender_emails=["exp@example.com"],
                strip_before_text="Start reading",
            )
        ],
    )
    exported = json.loads(payload.model_dump_json())
    assert exported["newsletters"][0]["strip_before_text"] == "Start reading"
    assert "unsubscribe_url" not in exported["newsletters"][0]


def test_strip_before_text_and_unsubscribe_url_crud_and_rotate(
    db_session: Session,
) -> None:
    """Persist strip_before_text in CRUD and preserve both new columns across ID rotation."""
    created = _create_sample_newsletter(
        db_session,
        "Morning Brief",
        "brief@example.com",
        slug="morning-brief",
        strip_before_text="  Today's Edition  ",
    )
    assert created.strip_before_text == "Today's Edition"
    assert created.unsubscribe_url is None

    # Simulate mail-header capture of unsubscribe_url.
    unsub_url = "https://brief.example.com/unsubscribe?token=abc123"
    created.unsubscribe_url = unsub_url
    db_session.commit()

    updated = update_newsletter(
        db_session,
        created.id,
        NewsletterUpdate(
            name="Morning Brief",
            slug="morning-brief",
            sender_emails=["brief@example.com"],
            strip_before_text="  Top Headlines  ",
        ),
    )
    assert updated is not None
    assert updated.strip_before_text == "Top Headlines"
    assert updated.unsubscribe_url == unsub_url

    serialized = NewsletterSchema.model_validate(updated)
    assert serialized.strip_before_text == "Top Headlines"
    assert serialized.unsubscribe_url == unsub_url

    old_id = updated.id
    rotated = rotate_newsletter_id(db_session, old_id)
    assert rotated is not None
    assert rotated.id != old_id
    assert rotated.slug == "morning-brief"
    assert rotated.strip_before_text == "Top Headlines"
    assert rotated.unsubscribe_url == unsub_url

    refetched = get_newsletter_by_identifier(db_session, rotated.id)
    assert refetched is not None
    assert refetched.strip_before_text == "Top Headlines"
    assert refetched.unsubscribe_url == unsub_url


def test_alembic_r6_migration_upgrade_downgrade_reupgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify r6 migration upgrades cleanly, rebuilds FTS5, downgrades, and re-upgrades."""
    db_file = tmp_path / "r6_migration.db"
    db_url = f"sqlite:///{db_file}"
    backend_dir = Path(__file__).resolve().parents[2]
    alembic_cfg = Config()
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))

    monkeypatch.setitem(app_settings.__dict__, "database_url", db_url)

    # Upgrade to the revision just before r6 and seed pre-existing rows.
    command.upgrade(alembic_cfg, "6c7c31c080ae")
    engine = create_engine(db_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text("INSERT INTO newsletters (id, name) VALUES ('nl-pre', 'Pre R6')")
            )
            conn.execute(
                text(
                    "INSERT INTO entries (id, newsletter_id, subject, body, message_id) "
                    "VALUES ('e-pre', 'nl-pre', 'Preexisting Quantum Issue', "
                    "'<p>Stored before FTS5 migration</p>', '<pre@example.com>')"
                )
            )
    finally:
        engine.dispose()

    # Upgrade to head (r6) and verify columns, FTS5 table, triggers, and rebuild.
    command.upgrade(alembic_cfg, "head")
    engine = create_engine(db_url)
    try:
        inspector = inspect(engine)
        nl_cols = {col["name"]: col for col in inspector.get_columns("newsletters")}
        assert "strip_before_text" in nl_cols
        assert nl_cols["strip_before_text"]["nullable"] is True
        assert "unsubscribe_url" in nl_cols
        assert nl_cols["unsubscribe_url"]["nullable"] is True

        with engine.connect() as conn:
            triggers = {
                row[0]
                for row in conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type = 'trigger'")
                ).fetchall()
            }
            assert {"entries_ai", "entries_ad", "entries_au"}.issubset(triggers)

            fts_exists = conn.execute(
                text(
                    "SELECT 1 FROM sqlite_master "
                    "WHERE type = 'table' AND name = 'entries_fts'"
                )
            ).first()
            assert fts_exists is not None

            matched = conn.execute(
                text(
                    "SELECT e.id FROM entries_fts "
                    "JOIN entries e ON e.rowid = entries_fts.rowid "
                    "WHERE entries_fts MATCH '\"quantum\"*'"
                )
            ).fetchall()
            assert [row[0] for row in matched] == ["e-pre"]
    finally:
        engine.dispose()

    # Downgrade to 6c7c31c080ae and verify clean removal.
    command.downgrade(alembic_cfg, "6c7c31c080ae")
    engine = create_engine(db_url)
    try:
        inspector = inspect(engine)
        nl_col_names = {col["name"] for col in inspector.get_columns("newsletters")}
        assert "strip_before_text" not in nl_col_names
        assert "unsubscribe_url" not in nl_col_names

        with engine.connect() as conn:
            triggers = {
                row[0]
                for row in conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type = 'trigger'")
                ).fetchall()
            }
            assert triggers.isdisjoint({"entries_ai", "entries_ad", "entries_au"})
            fts_exists = conn.execute(
                text(
                    "SELECT 1 FROM sqlite_master "
                    "WHERE type = 'table' AND name = 'entries_fts'"
                )
            ).first()
            assert fts_exists is None
    finally:
        engine.dispose()

    # Re-upgrade to head and verify everything is restored and indexed again.
    command.upgrade(alembic_cfg, "head")
    engine = create_engine(db_url)
    try:
        inspector = inspect(engine)
        nl_col_names = {col["name"] for col in inspector.get_columns("newsletters")}
        assert {"strip_before_text", "unsubscribe_url"}.issubset(nl_col_names)
        with engine.connect() as conn:
            matched = conn.execute(
                text(
                    "SELECT e.id FROM entries_fts "
                    "JOIN entries e ON e.rowid = entries_fts.rowid "
                    "WHERE entries_fts MATCH '\"quantum\"*'"
                )
            ).fetchall()
            assert [row[0] for row in matched] == ["e-pre"]
    finally:
        engine.dispose()


def test_fts5_trigger_sync_insert_update_delete_purge_and_cascade(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify FTS5 triggers stay synced across insert, update, delete, purge, and cascade."""
    assert init_entries_fts(test_engine) is True
    # Idempotent second call succeeds without error.
    assert init_entries_fts(test_engine) is True

    nl1 = _create_sample_newsletter(db_session, "Alpha Tech", "alpha@example.com")
    nl2 = _create_sample_newsletter(db_session, "Beta Science", "beta@example.com")

    now = datetime.now(UTC)
    e1 = create_entry(
        db_session,
        EntryCreate(
            subject="Initial Rust Release",
            body="<p>Memory safety without garbage collection.</p>",
            message_id="<m1@example.com>",
            received_at=now,
        ),
        newsletter_id=nl1.id,
    )
    e_old = create_entry(
        db_session,
        EntryCreate(
            subject="Ancient Cobol Dispatch",
            body="<p>Mainframe batch processing notes.</p>",
            message_id="<m-old@example.com>",
            received_at=now - timedelta(days=45),
        ),
        newsletter_id=nl1.id,
    )
    e_cascade = create_entry(
        db_session,
        EntryCreate(
            subject="Cascade Photon Report",
            body="<p>Optics and lasers overview.</p>",
            message_id="<m-cas@example.com>",
            received_at=now,
        ),
        newsletter_id=nl2.id,
    )

    e1_id = e1.id
    e_old_id = e_old.id
    e_cascade_id = e_cascade.id

    # 1. Insert trigger indexed all three entries.
    hits, total = search_entries(db_session, "rust")
    assert total == 1
    assert hits[0].id == e1_id

    # 2. Update trigger syncs modified subject & body (as during reprocess/reextract).
    row = db_session.query(Entry).filter(Entry.id == e1_id).one()
    row.subject = "Updated Zig Compilers"
    row.body = "<p>Comptime metaprogramming details.</p>"
    db_session.commit()

    old_hits, old_total = search_entries(db_session, "rust")
    assert old_total == 0
    assert old_hits == []

    new_hits, new_total = search_entries(db_session, "comptime")
    assert new_total == 1
    assert new_hits[0].id == e1_id

    # 3. Bulk delete via purge_old_entries fires AFTER DELETE trigger.
    monkeypatch.setitem(app_settings.__dict__, "feed_retention_days", 30)
    purged = purge_old_entries(db_session)
    assert purged == 1
    assert search_entries(db_session, "cobol") == ([], 0)
    assert e_old_id not in {h.id for h in search_entries(db_session, "mainframe")[0]}

    # 4. Single entry deletion via delete_entry fires AFTER DELETE trigger.
    assert delete_entry(db_session, nl1.id, e1_id) is True
    assert search_entries(db_session, "comptime") == ([], 0)

    # 5. Deleting a newsletter cascades to entries and triggers entries_ad.
    assert search_entries(db_session, "photon")[1] == 1
    assert delete_newsletter(db_session, nl2.id) is not None
    assert search_entries(db_session, "photon") == ([], 0)
    assert search_entries(db_session, "lasers") == ([], 0)
    assert e_cascade_id not in {h.id for h in search_entries(db_session, "optics")[0]}

    # 6. Verify SQLite FTS5 internal integrity check passes cleanly.
    with test_engine.begin() as conn:
        conn.execute(
            text("INSERT INTO entries_fts(entries_fts) VALUES('integrity-check')")
        )
        rebuild_entries_fts(conn)


def test_sanitize_fts_query_and_special_characters(db_session: Session) -> None:
    """Ensure arbitrary punctuation, quotes, and FTS5 operators never raise syntax errors."""
    assert init_entries_fts(test_engine) is True
    nl = _create_sample_newsletter(db_session, "Edge Cases", "edge@example.com")
    create_entry(
        db_session,
        EntryCreate(
            subject="Café O'Reilly C++ AND OR NOT",
            body="<p>Testing hello-world foo:bar subject:override 100% safe_search.</p>",
            message_id="<edge-1@example.com>",
        ),
        newsletter_id=nl.id,
    )

    assert sanitize_fts_query("") == ""
    assert sanitize_fts_query("   ") == ""
    assert sanitize_fts_query('--- *** ::: () ""') == ""
    assert sanitize_fts_query("python async") == '"python"* "async"*'
    assert sanitize_fts_query('"hello world"') == '"hello"* "world"*'
    assert sanitize_fts_query("foo\x00bar") == '"foo"* "bar"*'

    tricky_queries = [
        '""',
        '"unclosed quote',
        "subject:override",
        "nonexistent_col:foo",
        "-excluded",
        "AND OR NOT NEAR/5",
        "(hello OR world) AND -foo",
        "*wild* **",
        "^caret $dollar :colon:",
        "' OR 1=1; --",
        "hello-world",
        "foo:bar",
        "foo\x00bar",
        "--- *** :::",
    ]
    for raw in tricky_queries:
        hits, total = search_entries(db_session, raw)
        assert isinstance(hits, list)
        assert isinstance(total, int)

    # Diacritic-insensitive unicode61 match: 'cafe' matches 'Café'.
    cafe_hits, cafe_total = search_entries(db_session, "cafe")
    assert cafe_total == 1
    assert "Café" in cafe_hits[0].subject

    # Reserved FTS operators match literal text safely.
    op_hits, op_total = search_entries(db_session, "AND OR NOT")
    assert op_total == 1


def test_search_ranking_filter_pagination_and_plain_snippets(
    db_session: Session,
) -> None:
    """Verify subject>body BM25 ranking, newsletter filter, pagination, and clean snippets."""
    assert init_entries_fts(test_engine) is True
    nl_a = _create_sample_newsletter(db_session, "Tech Weekly", "tech@example.com")
    nl_b = _create_sample_newsletter(db_session, "Design Daily", "design@example.com")

    base_time = datetime(2026, 12, 22, 12, 0, 0, tzinfo=UTC)
    long_filler = " ".join(f"intro{i}" for i in range(120))

    # Newer entry matches only in body (deep inside HTML).
    body_only = create_entry(
        db_session,
        EntryCreate(
            subject="General Roundup",
            body=(
                f"<div><p>{long_filler}</p>"
                "<p>Deep inside we discuss <strong>WebAssembly</strong> "
                "and <a href='https://example.com'>sandboxing</a> for plugins.</p></div>"
            ),
            message_id="<rank-body@example.com>",
            received_at=base_time,
            url="https://tech.example.com/roundup",
        ),
        newsletter_id=nl_a.id,
    )
    # Older entry matches in subject — should rank ABOVE body_only via 5x weight.
    subject_match = create_entry(
        db_session,
        EntryCreate(
            subject="WebAssembly in Production",
            body="<p><b>Clean summary</b> with zero mention of the keyword.</p>",
            message_id="<rank-subj@example.com>",
            received_at=base_time - timedelta(days=2),
            url="https://tech.example.com/wasm",
        ),
        newsletter_id=nl_a.id,
    )
    # Another newsletter matching the same term.
    other_nl_entry = create_entry(
        db_session,
        EntryCreate(
            subject="WebAssembly UI Tools",
            body="<p>Building fast canvas editors.</p>",
            message_id="<rank-other@example.com>",
            received_at=base_time - timedelta(days=1),
        ),
        newsletter_id=nl_b.id,
    )

    hits, total = search_entries(db_session, "WebAssembly")
    assert total == 3
    # Both subject matches must outrank the body-only match even though body_only is newest.
    assert hits[-1].id == body_only.id
    assert {hits[0].id, hits[1].id} == {subject_match.id, other_nl_entry.id}

    # Verify plain-text snippets never leak raw HTML and include deep-body excerpt.
    by_id = {hit.id: hit for hit in hits}
    assert "<" not in by_id[body_only.id].snippet
    assert ">" not in by_id[body_only.id].snippet
    assert "WebAssembly" in by_id[body_only.id].snippet
    assert by_id[body_only.id].snippet.startswith("...")
    assert by_id[body_only.id].newsletter_name == "Tech Weekly"
    assert by_id[body_only.id].url == "https://tech.example.com/roundup"

    assert "<" not in by_id[subject_match.id].snippet
    assert "Clean summary" in by_id[subject_match.id].snippet

    # Filter by newsletter_id.
    nl_a_hits, nl_a_total = search_entries(
        db_session, "WebAssembly", newsletter_id=nl_a.id
    )
    assert nl_a_total == 2
    assert [h.id for h in nl_a_hits] == [subject_match.id, body_only.id]

    # Pagination preserves total and returns non-overlapping slices.
    page1, total1 = search_entries(db_session, "WebAssembly", limit=1, offset=0)
    page2, total2 = search_entries(db_session, "WebAssembly", limit=1, offset=1)
    page3, total3 = search_entries(db_session, "WebAssembly", limit=1, offset=2)
    assert total1 == total2 == total3 == 3
    assert [page1[0].id, page2[0].id, page3[0].id] == [h.id for h in hits]


def test_search_like_fallback_and_init_error_handling(db_session: Session) -> None:
    """Verify LIKE fallback works when FTS5 is absent and init_entries_fts handles missing FTS5."""
    drop_entries_fts(test_engine)

    nl = _create_sample_newsletter(db_session, "Fallback Feed", "fb@example.com")
    base_time = datetime(2026, 12, 22, 10, 0, 0, tzinfo=UTC)
    e_body = create_entry(
        db_session,
        EntryCreate(
            subject="Daily Digest",
            body="<p>Exploring <em>sqlite</em> full-text fallback 100% safely.</p>",
            message_id="<fb-body@example.com>",
            received_at=base_time,
        ),
        newsletter_id=nl.id,
    )
    e_subj = create_entry(
        db_session,
        EntryCreate(
            subject="SQLite Fallback Architecture",
            body="<p>Design notes.</p>",
            message_id="<fb-subj@example.com>",
            received_at=base_time - timedelta(hours=2),
        ),
        newsletter_id=nl.id,
    )

    # Without FTS5 initialized, search_entries uses safe LIKE fallback.
    hits, total = search_entries(db_session, "sqlite")
    assert total == 2
    assert [h.id for h in hits] == [e_subj.id, e_body.id]
    assert "<" not in hits[1].snippet

    # Non-SQLite engine returns False from init_entries_fts.
    fake_pg_engine = MagicMock()
    fake_pg_engine.dialect.name = "postgresql"
    assert init_entries_fts(fake_pg_engine) is False

    # SQLite build missing FTS5 module returns False cleanly.
    fake_sqlite_engine = MagicMock()
    fake_sqlite_engine.dialect.name = "sqlite"
    fake_sqlite_engine.begin.side_effect = OperationalError(
        "CREATE VIRTUAL TABLE", {}, Exception("no such module: fts5")
    )
    assert init_entries_fts(fake_sqlite_engine) is False


def test_search_router_endpoint(db_session: Session) -> None:
    """Verify GET /entries/search router behavior, response schema, and parameter validation."""
    assert init_entries_fts(test_engine) is True
    nl = _create_sample_newsletter(db_session, "Router News", "router@example.com")
    entry = create_entry(
        db_session,
        EntryCreate(
            subject="FastAPI Search Endpoint",
            body="<p>Searching newsletters with sub-millisecond latency.</p>",
            message_id="<router-1@example.com>",
            received_at=datetime(2026, 12, 22, 15, 0, 0, tzinfo=UTC),
            url="https://router.example.com/post-1",
        ),
        newsletter_id=nl.id,
    )

    test_app = FastAPI()
    test_app.include_router(search_router)

    def override_get_db():
        yield db_session

    test_app.dependency_overrides[get_db] = override_get_db
    client = TestClient(test_app)

    resp = client.get(
        "/entries/search",
        params={"q": "FastAPI", "newsletter_id": nl.id, "limit": 10, "offset": 0},
    )
    assert resp.status_code == 200
    parsed = EntrySearchResponse.model_validate(resp.json())
    assert parsed.query == "FastAPI"
    assert parsed.total == 1
    assert parsed.limit == 10
    assert parsed.offset == 0
    assert len(parsed.results) == 1
    assert parsed.results[0].id == entry.id
    assert parsed.results[0].newsletter_name == "Router News"
    assert parsed.results[0].url == "https://router.example.com/post-1"
    assert "<" not in parsed.results[0].snippet

    # Whitespace-only query returns empty result set cleanly.
    blank_resp = client.get("/entries/search", params={"q": "   "})
    assert blank_resp.status_code == 200
    assert blank_resp.json()["total"] == 0
    assert blank_resp.json()["results"] == []

    # Validation checks on query parameters.
    assert client.get("/entries/search").status_code == 422
    assert client.get("/entries/search", params={"q": ""}).status_code == 422
    assert client.get("/entries/search", params={"q": "x" * 201}).status_code == 422
    assert (
        client.get("/entries/search", params={"q": "test", "limit": 0}).status_code
        == 422
    )
    assert (
        client.get("/entries/search", params={"q": "test", "limit": 101}).status_code
        == 422
    )
    assert (
        client.get("/entries/search", params={"q": "test", "offset": -1}).status_code
        == 422
    )
    with patch(
        "app.routers.search.search_entries", return_value=([], 0)
    ) as mock_search:
        client.get("/entries/search", params={"q": "  trimmed  "})
        mock_search.assert_called_once_with(
            db_session, "trimmed", newsletter_id=None, limit=25, offset=0
        )
