from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.logging import get_logger

logger = get_logger(__name__)
router = APIRouter()


@router.get("/health", response_model=None)
def health_check(db: Session = Depends(get_db)) -> dict[str, str] | JSONResponse:
    """Perform a health check of the API and database connectivity.

    Includes the deployed git SHA (or "unknown" for local/dev builds) so a
    deploy can be verified with a single request to /health.
    """
    logger.debug("Health check endpoint called")
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        logger.exception("Health check database probe failed")
        return JSONResponse(
            status_code=503,
            content={
                "status": "error",
                "version": settings.git_sha,
                "database": "error",
            },
        )
    return {
        "status": "ok",
        "version": settings.git_sha,
        "database": "ok",
    }
