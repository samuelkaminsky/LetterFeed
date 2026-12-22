from datetime import UTC, datetime
from typing import List

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from readability import Document
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.logging import get_logger
from app.core.newsletter_jobs import (
    NewsletterJobKind,
    NewsletterJobStatus,
    get_latest_newsletter_job,
    get_newsletter_job,
)
from app.core.sanitization import (
    sanitize_html,
    strip_after_marker,
    strip_before_marker,
    strip_control_chars,
)
from app.crud.entries import create_entry, delete_entry, get_entries_by_newsletter
from app.crud.feed_cache import delete_cached_feed
from app.crud.newsletters import (
    SlugConflictError,
    create_newsletter,
    delete_newsletter,
    get_all_newsletters_for_processing,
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
    NewsletterConfigItem,
    NewsletterCreate,
    NewsletterExportPayload,
    NewsletterImportRequest,
    NewsletterImportResponse,
    NewsletterUpdate,
    PreviewExtractRequest,
    PreviewExtractResponse,
    ReextractResponse,
    ReprocessRequest,
    ReprocessResponse,
)
from app.services.email_processor import (
    ProcessingInProgressError,
    backfill_newsletter_emails,
    reextract_newsletter_entries,
    reprocess_newsletter_emails,
    start_background_backfill,
    start_background_reprocess,
)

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

    if payload.strip_before_text and payload.strip_before_text.strip():
        raw_sanitized = strip_before_marker(raw_sanitized, payload.strip_before_text)
        extracted = strip_before_marker(extracted, payload.strip_before_text)

    if payload.strip_after_text and payload.strip_after_text.strip():
        raw_sanitized = strip_after_marker(raw_sanitized, payload.strip_after_text)
        extracted = strip_after_marker(extracted, payload.strip_after_text)

    return PreviewExtractResponse(raw_sanitized=raw_sanitized, extracted=extracted)


def _parse_tags_list(raw_tags: str | None) -> list[str]:
    """Split a comma-separated tag string into a list of non-empty tag names."""
    if not raw_tags:
        return []
    return [tag.strip() for tag in raw_tags.split(",") if tag.strip()]


@router.get("/newsletters/export", response_model=NewsletterExportPayload)
def export_newsletters(db: Session = Depends(get_db)) -> NewsletterExportPayload:
    """Export all newsletter configurations without IDs, credentials, or entries."""
    logger.info("Request to export newsletter configurations")
    newsletters = get_newsletters(db)
    items = [
        NewsletterConfigItem(
            name=nl.name,
            slug=nl.slug,
            sender_emails=[sender.email for sender in nl.senders],
            search_folder=nl.search_folder,
            move_to_folder=nl.move_to_folder,
            is_active=True if nl.is_active is None else nl.is_active,
            extract_content=bool(nl.extract_content),
            tags=_parse_tags_list(nl.tags),
            subject_filter=nl.subject_filter,
            list_id_filter=nl.list_id_filter,
            mark_as_read=nl.mark_as_read,
            keep_in_folder=bool(nl.keep_in_folder),
            icon_url=nl.icon_url,
            strip_before_text=nl.strip_before_text,
            strip_after_text=nl.strip_after_text,
            subject_strip_prefix=nl.subject_strip_prefix,
        )
        for nl in newsletters
    ]
    return NewsletterExportPayload(
        version=1,
        exported_at=datetime.now(UTC),
        newsletters=items,
    )


@router.post("/newsletters/import", response_model=NewsletterImportResponse)
def import_newsletters(
    payload: NewsletterImportRequest,
    db: Session = Depends(get_db),
) -> NewsletterImportResponse:
    """Import newsletter configurations, optionally skipping existing matches."""
    logger.info(
        f"Request to import {len(payload.newsletters)} newsletter configuration(s) "
        f"(skip_existing={payload.skip_existing})"
    )
    existing = get_all_newsletters_for_processing(db)
    existing_slugs: set[str] = {nl.slug for nl in existing if nl.slug}
    existing_sender_sets: set[frozenset[str]] = {
        frozenset(sender.email.lower() for sender in nl.senders)
        for nl in existing
        if nl.senders
    }
    registered_senders: set[str] = {
        sender.email.lower() for nl in existing for sender in nl.senders
    }

    created = 0
    skipped = 0
    errors: list[str] = []

    for item in payload.newsletters:
        item_sender_set = frozenset(email.lower() for email in item.sender_emails)
        slug_matches = bool(item.slug and item.slug in existing_slugs)
        senders_match = bool(
            item_sender_set
            and (
                item_sender_set in existing_sender_sets
                or item_sender_set.issubset(registered_senders)
            )
        )

        if payload.skip_existing and (slug_matches or senders_match):
            skipped += 1
            continue

        try:
            db_newsletter = create_newsletter(db=db, newsletter=item)
            if db_newsletter is None:
                errors.append(
                    f"Failed to import '{item.name}': slug '{item.slug}' is already in use."
                )
                continue
        except (IntegrityError, SlugConflictError, ValueError) as exc:
            db.rollback()
            logger.warning(f"Failed to import newsletter '{item.name}': {exc}")
            errors.append(f"Failed to import '{item.name}': {exc}")
            continue
        except Exception as exc:
            db.rollback()
            logger.error(
                f"Unexpected error importing newsletter '{item.name}': {exc}",
                exc_info=True,
            )
            errors.append(f"Failed to import '{item.name}': {exc}")
            continue

        created += 1
        if db_newsletter.slug:
            existing_slugs.add(db_newsletter.slug)
        if item_sender_set:
            existing_sender_sets.add(item_sender_set)
            registered_senders.update(item_sender_set)

    return NewsletterImportResponse(created=created, skipped=skipped, errors=errors)


@router.get("/newsletters/jobs/{job_id}", response_model=NewsletterJobStatus)
def read_newsletter_job(job_id: str) -> NewsletterJobStatus:
    """Retrieve the status snapshot for a background newsletter job."""
    job = get_newsletter_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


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
    except ProcessingInProgressError as exc:
        logger.warning(f"Backfill rejected for newsletter_id={newsletter_id}: {exc}")
        raise HTTPException(status_code=409, detail=str(exc))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        logger.error(f"IMAP backfill failed for newsletter_id={newsletter_id}: {exc}")
        raise HTTPException(status_code=502, detail=str(exc))


@router.post(
    "/newsletters/{newsletter_id}/reprocess",
    response_model=ReprocessResponse,
)
def reprocess_newsletter(
    newsletter_id: str,
    payload: ReprocessRequest = Body(default_factory=ReprocessRequest),
    db: Session = Depends(get_db),
) -> ReprocessResponse:
    """Re-fetch recent emails from IMAP to update existing entries and import missing ones."""
    logger.info(
        f"Request to reprocess newsletter_id={newsletter_id} "
        f"(days={payload.days}, limit={payload.limit})"
    )
    try:
        return reprocess_newsletter_emails(
            db, newsletter_id, days=payload.days, limit=payload.limit
        )
    except ProcessingInProgressError as exc:
        logger.warning(f"Reprocess rejected for newsletter_id={newsletter_id}: {exc}")
        raise HTTPException(status_code=409, detail=str(exc))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except RuntimeError as exc:
        logger.error(f"IMAP reprocess failed for newsletter_id={newsletter_id}: {exc}")
        raise HTTPException(status_code=502, detail=str(exc))


@router.get(
    "/newsletters/{newsletter_id}/jobs/latest",
    response_model=NewsletterJobStatus | None,
)
def read_latest_newsletter_job(
    newsletter_id: str,
    kind: NewsletterJobKind | None = Query(default=None),
    db: Session = Depends(get_db),
) -> NewsletterJobStatus | None:
    """Retrieve the most recent background job for a newsletter."""
    db_newsletter = get_newsletter_by_identifier(db, identifier=newsletter_id)
    if db_newsletter is None:
        raise HTTPException(status_code=404, detail="Newsletter not found")
    return get_latest_newsletter_job(db_newsletter.id, kind=kind)


@router.post(
    "/newsletters/{newsletter_id}/backfill/async",
    status_code=202,
    response_model=NewsletterJobStatus,
)
def backfill_newsletter_async(
    newsletter_id: str,
    payload: BackfillRequest = Body(default_factory=BackfillRequest),
    db: Session = Depends(get_db),
) -> NewsletterJobStatus:
    """Start an asynchronous read-only IMAP backfill job for a newsletter."""
    logger.info(
        f"Request to start async backfill for newsletter_id={newsletter_id} "
        f"(days={payload.days}, limit={payload.limit})"
    )
    try:
        return start_background_backfill(
            db, newsletter_id, days=payload.days, limit=payload.limit
        )
    except ProcessingInProgressError as exc:
        logger.warning(
            f"Async backfill rejected for newsletter_id={newsletter_id}: {exc}"
        )
        raise HTTPException(status_code=409, detail=str(exc))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post(
    "/newsletters/{newsletter_id}/reprocess/async",
    status_code=202,
    response_model=NewsletterJobStatus,
)
def reprocess_newsletter_async(
    newsletter_id: str,
    payload: ReprocessRequest = Body(default_factory=ReprocessRequest),
    db: Session = Depends(get_db),
) -> NewsletterJobStatus:
    """Start an asynchronous IMAP reprocess job for a newsletter."""
    logger.info(
        f"Request to start async reprocess for newsletter_id={newsletter_id} "
        f"(days={payload.days}, limit={payload.limit})"
    )
    try:
        return start_background_reprocess(
            db, newsletter_id, days=payload.days, limit=payload.limit
        )
    except ProcessingInProgressError as exc:
        logger.warning(
            f"Async reprocess rejected for newsletter_id={newsletter_id}: {exc}"
        )
        raise HTTPException(status_code=409, detail=str(exc))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post(
    "/newsletters/{newsletter_id}/reextract-entries",
    response_model=ReextractResponse,
)
def reextract_entries(
    newsletter_id: str,
    db: Session = Depends(get_db),
) -> ReextractResponse:
    """Re-extract and sanitize stored entry bodies for a newsletter."""
    logger.info(f"Request to re-extract entries for newsletter_id={newsletter_id}")
    try:
        return reextract_newsletter_entries(db, newsletter_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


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
