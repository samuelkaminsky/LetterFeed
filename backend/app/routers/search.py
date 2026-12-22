from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.logging import get_logger
from app.crud.search import search_entries
from app.schemas.entries import EntrySearchResponse, EntrySearchResult

logger = get_logger(__name__)
router = APIRouter()


@router.get("/entries/search", response_model=EntrySearchResponse)
def search_entries_endpoint(
    q: str = Query(..., min_length=1, max_length=200),
    newsletter_id: str | None = Query(default=None),
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> EntrySearchResponse:
    """Search stored newsletter entries by full-text query."""
    cleaned_query = q.strip()
    if not cleaned_query:
        return EntrySearchResponse(
            query="",
            total=0,
            limit=limit,
            offset=offset,
            results=[],
        )

    logger.debug(
        f"Searching entries for q={cleaned_query!r}, newsletter_id={newsletter_id}, "
        f"limit={limit}, offset={offset}"
    )
    hits, total = search_entries(
        db,
        cleaned_query,
        newsletter_id=newsletter_id,
        limit=limit,
        offset=offset,
    )
    return EntrySearchResponse(
        query=cleaned_query,
        total=total,
        limit=limit,
        offset=offset,
        results=[EntrySearchResult.model_validate(hit) for hit in hits],
    )
