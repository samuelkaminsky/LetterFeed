from typing import List

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from readability import Document
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.logging import get_logger
from app.core.sanitization import sanitize_html, strip_control_chars
from app.crud.entries import create_entry, delete_entry, get_entries_by_newsletter
from app.crud.feed_cache import delete_cached_feed
from app.crud.newsletters import (
    SlugConflictError,
    create_newsletter,
    delete_newsletter,
    get_newsletter_by_identifier,
    get_newsletters,
    rotate_newsletter_id,
    update_newsletter,
)
from app.schemas.entries import Entry, EntryCreate
from app.schemas.newsletters import (
    BackfillRequest,
    BackfillResponse,
    DeleteEntryResponse,
    Newsletter,
    NewsletterCreate,
    NewsletterUpdate,
    PreviewExtractRequest,
    PreviewExtractResponse,
)
from app.services.email_processor import backfill_newsletter_emails

logger = get_logger(__name__)
router = APIRouter()


@router.post("/newsletters", response_model=Newsletter)
def create_new_newsletter(newsletter: NewsletterCreate, db: Session = Depends(get_db)):
    """Create a new newsletter."""
    logger.info(
        f"Request to create new newsletter for senders {newsletter.sender_emails}"
    )
    try:
        db_newsletter = create_newsletter(db=db, newsletter=newsletter)
        if db_newsletter is None:
            raise HTTPException(status_code=409, detail="Slug already in use")
        return db_newsletter
    except IntegrityError as e:
        logger.warning(f"Conflict error creating newsletter: {e}")
        raise HTTPException(
            status_code=409, detail="Slug or sender email already in use."
        )


@router.get("/newsletters", response_model=List[Newsletter])
def read_newsletters(
    skip: int = 0, limit: int | None = None, db: Session = Depends(get_db)
):
    """Retrieve a list of newsletters."""
    logger.info(f"Request to read newsletters with skip={skip}, limit={limit}")
    newsletters = get_newsletters(db, skip=skip, limit=limit)
    return newsletters


@router.post("/newsletters/preview-extract", response_model=PreviewExtractResponse)
def preview_extract_html(payload: PreviewExtractRequest) -> PreviewExtractResponse:
    """Preview sanitized raw HTML alongside readability-extracted HTML."""
    clean_html = strip_control_chars(payload.html)
    raw_sanitized = sanitize_html(clean_html)
    if not clean_html.strip():
        return PreviewExtractResponse(
            raw_sanitized=raw_sanitized, extracted=raw_sanitized
        )
    try:
        doc = Document(clean_html)
        extracted = sanitize_html(doc.summary(html_partial=True))
        if not extracted.strip():
            extracted = raw_sanitized
    except Exception as e:
        logger.warning(f"Readability extraction failed during preview: {e}")
        extracted = raw_sanitized
    return PreviewExtractResponse(raw_sanitized=raw_sanitized, extracted=extracted)


@router.get("/newsletters/{newsletter_id}", response_model=Newsletter)
def read_newsletter(newsletter_id: str, db: Session = Depends(get_db)):
    """Retrieve a single newsletter by its ID."""
    logger.info(f"Request to read newsletter with id={newsletter_id}")
    db_newsletter = get_newsletter_by_identifier(db, identifier=newsletter_id)
    if db_newsletter is None:
        logger.warning(f"Newsletter with id={newsletter_id} not found")
        raise HTTPException(status_code=404, detail="Newsletter not found")
    return db_newsletter


@router.put("/newsletters/{newsletter_id}", response_model=Newsletter)
def update_existing_newsletter(
    newsletter_id: str, newsletter: NewsletterUpdate, db: Session = Depends(get_db)
):
    """Update an existing newsletter."""
    logger.info(f"Request to update newsletter with id={newsletter_id}")
    try:
        db_newsletter = update_newsletter(
            db, newsletter_id=newsletter_id, newsletter_update=newsletter
        )
        if db_newsletter is None:
            logger.warning(
                f"Newsletter with id={newsletter_id} not found, cannot update"
            )
            raise HTTPException(status_code=404, detail="Newsletter not found")
        return db_newsletter
    except SlugConflictError:
        raise HTTPException(status_code=409, detail="Slug already in use")
    except IntegrityError as e:
        logger.warning(f"Conflict error updating newsletter: {e}")
        raise HTTPException(
            status_code=409, detail="Slug or sender email already in use."
        )


@router.delete("/newsletters/{newsletter_id}", response_model=Newsletter)
def delete_existing_newsletter(newsletter_id: str, db: Session = Depends(get_db)):
    """Delete a newsletter by its ID."""
    logger.info(f"Request to delete newsletter with id={newsletter_id}")
    db_newsletter = delete_newsletter(db, newsletter_id=newsletter_id)
    if db_newsletter is None:
        logger.warning(f"Newsletter with id={newsletter_id} not found, cannot delete")
        raise HTTPException(status_code=404, detail="Newsletter not found")

    # Invalidate feed cache for this newsletter using its resolved canonical ID
    try:
        delete_cached_feed(db, db_newsletter.id)
    except Exception as e:
        logger.error(
            f"Failed to delete feed cache for newsletter_id={db_newsletter.id}: {e}"
        )

    return db_newsletter


@router.post("/newsletters/{newsletter_id}/rotate-id", response_model=Newsletter)
def rotate_existing_newsletter_id(newsletter_id: str, db: Session = Depends(get_db)):
    """Rotate a newsletter's ID while preserving senders, entries, and slug."""
    logger.info(f"Request to rotate ID for newsletter with id={newsletter_id}")
    db_newsletter = rotate_newsletter_id(db, newsletter_id=newsletter_id)
    if db_newsletter is None:
        logger.warning(f"Newsletter with id={newsletter_id} not found, cannot rotate")
        raise HTTPException(status_code=404, detail="Newsletter not found")
    return db_newsletter


@router.post(
    "/newsletters/{newsletter_id}/backfill",
    response_model=BackfillResponse,
)
def backfill_newsletter(
    newsletter_id: str,
    payload: BackfillRequest = Body(default_factory=BackfillRequest),
    db: Session = Depends(get_db),
) -> BackfillResponse:
    """Backfill recent emails for a newsletter from IMAP in read-only mode."""
    logger.info(
        f"Request to backfill newsletter_id={newsletter_id} "
        f"(days={payload.days}, limit={payload.limit})"
    )
    try:
        return backfill_newsletter_emails(
            db, newsletter_id, days=payload.days, limit=payload.limit
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        logger.error(f"IMAP backfill failed for newsletter_id={newsletter_id}: {exc}")
        raise HTTPException(status_code=502, detail=str(exc))


@router.get("/newsletters/{newsletter_id}/entries", response_model=list[Entry])
def read_newsletter_entries(
    newsletter_id: str,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    """Retrieve paginated entries for a specific newsletter."""
    db_newsletter = get_newsletter_by_identifier(db, identifier=newsletter_id)
    if db_newsletter is None:
        raise HTTPException(status_code=404, detail="Newsletter not found")
    return get_entries_by_newsletter(
        db, newsletter_id=db_newsletter.id, skip=skip, limit=limit
    )


@router.post("/newsletters/{newsletter_id}/entries", response_model=Entry)
def create_newsletter_entry(
    newsletter_id: str, entry: EntryCreate, db: Session = Depends(get_db)
):
    """Create a new entry for a specific newsletter."""
    logger.info(f"Request to create entry for newsletter_id={newsletter_id}")
    db_newsletter = get_newsletter_by_identifier(db, identifier=newsletter_id)
    if db_newsletter is None:
        logger.warning(
            f"Newsletter with id={newsletter_id} not found, cannot create entry"
        )
        raise HTTPException(status_code=404, detail="Newsletter not found")
    return create_entry(db=db, entry=entry, newsletter_id=db_newsletter.id)


@router.delete(
    "/newsletters/{newsletter_id}/entries/{entry_id}",
    response_model=DeleteEntryResponse,
)
def delete_newsletter_entry(
    newsletter_id: str,
    entry_id: str,
    db: Session = Depends(get_db),
) -> DeleteEntryResponse:
    """Delete a single entry belonging to a specific newsletter."""
    db_newsletter = get_newsletter_by_identifier(db, identifier=newsletter_id)
    if db_newsletter is None:
        raise HTTPException(status_code=404, detail="Newsletter not found")
    if not delete_entry(db, newsletter_id=db_newsletter.id, entry_id=entry_id):
        raise HTTPException(status_code=404, detail="Entry not found")
    return DeleteEntryResponse(deleted=True, id=entry_id)
