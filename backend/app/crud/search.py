import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from bs4 import BeautifulSoup, Tag
from sqlalchemy import and_, case, or_, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, joinedload

from app.core.logging import get_logger
from app.core.sanitization import html_to_plain_summary
from app.models.entries import Entry

logger = get_logger(__name__)

_MAX_SEARCH_TOKENS = 20
_DEFAULT_SNIPPET_LENGTH = 240
_MAX_BODY_TEXT_SCAN_CHARS = 50_000
_CONTROL_AND_QUOTE_RE = re.compile(r'[\x00-\x1f\x7f"]+')
_WORD_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)

_FTS5_CREATE_TABLE_SQL = """
CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(
    subject,
    body,
    content='entries',
    content_rowid='rowid',
    tokenize='unicode61 remove_diacritics 2'
)
"""

_FTS5_TRIGGER_SQLS: tuple[str, ...] = (
    """
    CREATE TRIGGER IF NOT EXISTS entries_ai AFTER INSERT ON entries BEGIN
        INSERT INTO entries_fts(rowid, subject, body)
        VALUES (new.rowid, new.subject, new.body);
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS entries_ad AFTER DELETE ON entries BEGIN
        INSERT INTO entries_fts(entries_fts, rowid, subject, body)
        VALUES ('delete', old.rowid, old.subject, old.body);
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS entries_au AFTER UPDATE OF subject, body ON entries BEGIN
        INSERT INTO entries_fts(entries_fts, rowid, subject, body)
        VALUES ('delete', old.rowid, old.subject, old.body);
        INSERT INTO entries_fts(rowid, subject, body)
        VALUES (new.rowid, new.subject, new.body);
    END
    """,
)

_FTS5_DROP_SQLS: tuple[str, ...] = (
    "DROP TRIGGER IF EXISTS entries_au",
    "DROP TRIGGER IF EXISTS entries_ad",
    "DROP TRIGGER IF EXISTS entries_ai",
    "DROP TABLE IF EXISTS entries_fts",
)

_FTS5_OBJECTS_COUNT_SQL = """
SELECT COUNT(*) FROM sqlite_master
WHERE (type = 'table' AND name = 'entries_fts')
   OR (type = 'trigger' AND name IN ('entries_ai', 'entries_ad', 'entries_au'))
"""


@dataclass(frozen=True, slots=True)
class EntrySearchHit:
    """Single full-text search hit with newsletter metadata and plain-text snippet."""

    id: str
    newsletter_id: str
    newsletter_name: str
    subject: str
    body: str
    snippet: str
    received_at: datetime | None
    url: str | None = None


def rebuild_entries_fts(conn: Connection) -> None:
    """Rebuild the SQLite external-content FTS5 index from the entries table."""
    conn.execute(text("INSERT INTO entries_fts(entries_fts) VALUES('rebuild')"))


def init_entries_fts(engine: Engine) -> bool:
    """Idempotently initialize SQLite FTS5 virtual table and sync triggers for entries.

    Returns True when FTS5 is initialized and ready, or False on non-SQLite
    databases or SQLite builds without FTS5 support.
    """
    if engine.dialect.name != "sqlite":
        return False

    try:
        with engine.begin() as conn:
            entries_exists = (
                conn.execute(
                    text(
                        "SELECT 1 FROM sqlite_master "
                        "WHERE type = 'table' AND name = 'entries'"
                    )
                ).first()
                is not None
            )
            if not entries_exists:
                logger.warning(
                    "Skipping entries FTS5 initialization because 'entries' table does not exist."
                )
                return False

            existing_objects = int(
                conn.execute(text(_FTS5_OBJECTS_COUNT_SQL)).scalar() or 0
            )
            already_ready = existing_objects == 4

            conn.execute(text(_FTS5_CREATE_TABLE_SQL))
            for trigger_sql in _FTS5_TRIGGER_SQLS:
                conn.execute(text(trigger_sql))

            if not already_ready:
                rebuild_entries_fts(conn)
        return True
    except OperationalError as exc:
        logger.warning(f"SQLite FTS5 unavailable, falling back to LIKE search: {exc}")
        return False


def drop_entries_fts(engine: Engine) -> None:
    """Drop the SQLite FTS5 triggers and virtual table if present."""
    if engine.dialect.name != "sqlite":
        return
    with engine.begin() as conn:
        for drop_sql in _FTS5_DROP_SQLS:
            conn.execute(text(drop_sql))


def sanitize_fts_query(raw_query: str) -> str:
    """Convert arbitrary user text into safe quoted FTS5 prefix tokens.

    Strips control characters and double quotes, ignores pure-punctuation
    fragments, and quotes every remaining token so FTS5 operators (AND, OR, NOT,
    NEAR, column prefixes, -, *, ^) can never trigger FTS5 syntax errors.
    """
    if not raw_query:
        return ""
    cleaned = _CONTROL_AND_QUOTE_RE.sub(" ", raw_query)
    tokens: list[str] = []
    for raw_token in cleaned.split():
        if not any(ch.isalnum() for ch in raw_token):
            continue
        tokens.append(f'"{raw_token}"*')
        if len(tokens) >= _MAX_SEARCH_TOKENS:
            break
    return " ".join(tokens)


def _extract_word_tokens(raw_query: str) -> list[str]:
    """Extract normalized alphanumeric search terms for LIKE fallback and snippets."""
    cleaned = _CONTROL_AND_QUOTE_RE.sub(" ", raw_query)
    seen: set[str] = set()
    terms: list[str] = []
    for match in _WORD_TOKEN_RE.findall(cleaned):
        lowered = match.lower()
        if lowered not in seen:
            seen.add(lowered)
            terms.append(match)
            if len(terms) >= _MAX_SEARCH_TOKENS:
                break
    return terms


def _fold_diacritics(value: str) -> str:
    """Return a lowercase, diacritic-stripped string for accent-insensitive matching."""
    return "".join(
        ch.lower()
        for ch in unicodedata.normalize("NFD", value)
        if unicodedata.category(ch) != "Mn"
    )


def _find_match_index(text_value: str, terms: Sequence[str]) -> int | None:
    """Return the earliest character offset where any search term appears in text_value."""
    if not text_value or not terms:
        return None
    lowered = text_value.lower()
    best_idx: int | None = None
    for term in terms:
        needle = term.lower()
        if not needle:
            continue
        idx = lowered.find(needle)
        if idx != -1 and (best_idx is None or idx < best_idx):
            best_idx = idx
    if best_idx is not None:
        return best_idx

    folded_chars: list[str] = []
    orig_offsets: list[int] = []
    for orig_idx, ch in enumerate(text_value):
        for decomposed in unicodedata.normalize("NFD", ch):
            if unicodedata.category(decomposed) == "Mn":
                continue
            folded_chars.append(decomposed.lower())
            orig_offsets.append(orig_idx)
    folded_text = "".join(folded_chars)
    for term in terms:
        folded_term = _fold_diacritics(term)
        if not folded_term:
            continue
        idx = folded_text.find(folded_term)
        if idx != -1:
            mapped = orig_offsets[idx]
            if best_idx is None or mapped < best_idx:
                best_idx = mapped
    return best_idx


def _html_to_plain_text(html_content: str) -> str:
    """Extract collapsed plain text from HTML without leaving raw tags behind."""
    if not html_content:
        return ""
    soup = BeautifulSoup(html_content[:_MAX_BODY_TEXT_SCAN_CHARS], "html.parser")
    for tag in list(soup.find_all(("script", "style"))):
        if isinstance(tag, Tag) and not tag.decomposed:
            tag.decompose()
    return " ".join(soup.get_text(separator=" ", strip=True).split())


def _truncate_word_boundary(text_value: str, max_length: int) -> str:
    """Truncate plain text at a word boundary with trailing ellipsis if needed."""
    if len(text_value) <= max_length:
        return text_value
    if max_length <= 3:
        return text_value[:max_length]
    limit = max_length - 3
    candidate = text_value[: limit + 1]
    if candidate[-1].isspace():
        truncated = candidate[:-1].rstrip()
    else:
        last_space = candidate.rfind(" ")
        truncated = (
            candidate[:last_space].rstrip()
            if last_space > 0
            else text_value[:limit].rstrip()
        )
    return f"{truncated}..."


def _excerpt_around_index(text_value: str, match_idx: int, max_length: int) -> str:
    """Build a word-boundary plain-text excerpt centered around match_idx."""
    if len(text_value) <= max_length:
        return text_value

    lead_context = max_length // 3
    start = max(0, match_idx - lead_context)
    if start > 0:
        next_space = text_value.find(" ", start)
        if next_space != -1 and next_space < match_idx:
            start = next_space + 1

    budget = max_length - (3 if start > 0 else 0)
    end = min(len(text_value), start + budget)
    has_trailing = end < len(text_value)
    if has_trailing:
        adjusted_end = max(start + 1, end - 3)
        last_space = text_value.rfind(" ", start, adjusted_end + 1)
        if last_space > match_idx:
            end = last_space
        else:
            end = adjusted_end

    excerpt = text_value[start:end].strip()
    prefix = "..." if start > 0 else ""
    suffix = "..." if has_trailing else ""
    return f"{prefix}{excerpt}{suffix}"


def _build_plain_snippet(
    entry: Entry,
    query_terms: Sequence[str],
    max_length: int = _DEFAULT_SNIPPET_LENGTH,
) -> str:
    """Generate a clean plain-text search snippet from entry summary or body."""
    summary = " ".join(entry.summary.split()) if entry.summary else ""
    if summary:
        summary_match = _find_match_index(summary, query_terms)
        if summary_match is not None:
            return _excerpt_around_index(summary, summary_match, max_length)

    if entry.body:
        plain_body = _html_to_plain_text(entry.body)
        if plain_body:
            body_match = _find_match_index(plain_body, query_terms)
            if body_match is not None:
                return _excerpt_around_index(plain_body, body_match, max_length)
            if summary:
                return _truncate_word_boundary(summary, max_length)
            return _truncate_word_boundary(plain_body, max_length)

    if summary:
        return _truncate_word_boundary(summary, max_length)
    if entry.body:
        return html_to_plain_summary(entry.body, max_length=max_length)
    return ""


def _build_search_hit(entry: Entry, query_terms: Sequence[str]) -> EntrySearchHit:
    """Construct an EntrySearchHit from an ORM Entry with newsletter loaded."""
    newsletter_name = (
        entry.newsletter.name if entry.newsletter and entry.newsletter.name else ""
    )
    return EntrySearchHit(
        id=entry.id,
        newsletter_id=entry.newsletter_id or "",
        newsletter_name=newsletter_name,
        subject=entry.subject or "",
        body=entry.body or "",
        snippet=_build_plain_snippet(entry, query_terms),
        received_at=entry.received_at,
        url=entry.url,
    )


def _is_fts5_ready(db: Session) -> bool:
    """Return True if the session uses SQLite and entries_fts + all 3 triggers exist."""
    bind = db.get_bind()
    if bind.dialect.name != "sqlite":
        return False
    count = int(db.execute(text(_FTS5_OBJECTS_COUNT_SQL)).scalar() or 0)
    return count == 4


def _escape_like_term(term: str) -> str:
    """Escape SQL LIKE wildcard characters using backslash."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _search_entries_fts(
    db: Session,
    fts_query: str,
    query_terms: Sequence[str],
    *,
    newsletter_id: str | None,
    limit: int,
    offset: int,
) -> tuple[list[EntrySearchHit], int]:
    """Execute ranked full-text search via SQLite FTS5 external-content index."""
    where_clauses = ["entries_fts MATCH :fts_query"]
    params: dict[str, object] = {"fts_query": fts_query}
    if newsletter_id is not None:
        where_clauses.append("e.newsletter_id = :newsletter_id")
        params["newsletter_id"] = newsletter_id
    where_sql = " AND ".join(where_clauses)

    count_sql = f"""
        SELECT COUNT(*)
        FROM entries_fts
        JOIN entries e ON e.rowid = entries_fts.rowid
        LEFT JOIN newsletters n ON n.id = e.newsletter_id
        WHERE {where_sql}
    """
    total = int(db.execute(text(count_sql), params).scalar() or 0)
    if total == 0:
        return [], 0

    ids_sql = f"""
        SELECT e.id
        FROM entries_fts
        JOIN entries e ON e.rowid = entries_fts.rowid
        LEFT JOIN newsletters n ON n.id = e.newsletter_id
        WHERE {where_sql}
        ORDER BY bm25(entries_fts, 5.0, 1.0) ASC, e.received_at DESC, e.id ASC
        LIMIT :limit OFFSET :offset
    """
    matched_ids = [
        str(row[0])
        for row in db.execute(
            text(ids_sql), {**params, "limit": limit, "offset": offset}
        ).fetchall()
    ]
    if not matched_ids:
        return [], total

    entries_by_id = {
        entry.id: entry
        for entry in db.query(Entry)
        .options(joinedload(Entry.newsletter))
        .filter(Entry.id.in_(matched_ids))
        .all()
    }
    hits = [
        _build_search_hit(entries_by_id[entry_id], query_terms)
        for entry_id in matched_ids
        if entry_id in entries_by_id
    ]
    return hits, total


def _search_entries_like(
    db: Session,
    query_terms: Sequence[str],
    *,
    newsletter_id: str | None,
    limit: int,
    offset: int,
) -> tuple[list[EntrySearchHit], int]:
    """Execute safe case-insensitive LIKE fallback search when FTS5 is unavailable."""
    if not query_terms:
        return [], 0

    token_filters = []
    subject_match_clauses = []
    for term in query_terms:
        pattern = f"%{_escape_like_term(term)}%"
        subj_clause = Entry.subject.ilike(pattern, escape="\\")
        body_clause = Entry.body.ilike(pattern, escape="\\")
        token_filters.append(or_(subj_clause, body_clause))
        subject_match_clauses.append(subj_clause)

    base_query = db.query(Entry).filter(and_(*token_filters))
    if newsletter_id is not None:
        base_query = base_query.filter(Entry.newsletter_id == newsletter_id)

    total = int(base_query.count())
    if total == 0:
        return [], 0

    subject_priority = case((or_(*subject_match_clauses), 0), else_=1)
    entries = (
        base_query.options(joinedload(Entry.newsletter))
        .order_by(subject_priority.asc(), Entry.received_at.desc(), Entry.id.asc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return [_build_search_hit(entry, query_terms) for entry in entries], total


def search_entries(
    db: Session,
    query: str,
    *,
    newsletter_id: str | None = None,
    limit: int = 25,
    offset: int = 0,
) -> tuple[list[EntrySearchHit], int]:
    """Search newsletter entries using SQLite FTS5 (with safe LIKE fallback).

    Ranks subject matches higher than body matches, supports optional
    newsletter filtering and pagination, and returns clean plain-text snippets.
    """
    safe_limit = max(1, min(limit, 100))
    safe_offset = max(0, offset)
    normalized_newsletter_id = (
        newsletter_id.strip() or None if newsletter_id is not None else None
    )

    fts_query = sanitize_fts_query(query)
    query_terms = _extract_word_tokens(query)
    if not fts_query or not query_terms:
        return [], 0

    if _is_fts5_ready(db):
        return _search_entries_fts(
            db,
            fts_query,
            query_terms,
            newsletter_id=normalized_newsletter_id,
            limit=safe_limit,
            offset=safe_offset,
        )

    return _search_entries_like(
        db,
        query_terms,
        newsletter_id=normalized_newsletter_id,
        limit=safe_limit,
        offset=safe_offset,
    )
