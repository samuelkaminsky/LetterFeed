from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from sqlalchemy.engine import make_url

from app.core.auth import protected_route
from app.core.config import settings
from app.core.database import Base, SessionLocal, engine
from app.core.imap_idle import start_imap_idle_watcher, stop_imap_idle_watcher
from app.core.logging import get_logger, setup_logging
from app.core.scheduler import scheduler, start_scheduler_with_interval
from app.core.security import CSRFProtectionMiddleware, SecurityHeadersMiddleware
from app.core.sync_status import init_sync_status_from_db
from app.crud.entries import init_metadata_version_from_db
from app.crud.passkeys import ensure_webauthn_user_id
from app.crud.search import init_entries_fts
from app.crud.settings import create_initial_settings
from app.models.passkeys import Passkey  # noqa: F401
from app.models.sync_runs import SyncRun  # noqa: F401
from app.routers import auth, feeds, health, imap, newsletters, search


def _safe_database_url(database_url: str) -> str:
    """Return a database URL string with any password credentials redacted."""
    try:
        return make_url(database_url).render_as_string(hide_password=True)
    except Exception:
        return "<invalid database URL>"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Handle application startup and shutdown events."""
    setup_logging()
    logger = get_logger(__name__)

    logger.info(f"DATABASE_URL used: {_safe_database_url(settings.database_url)}")
    logger.info("Starting up Letterfeed backend...")
    logger.warning(
        "Letterfeed uses process-local memory caches for performance. Running multiple uvicorn "
        "worker processes is not supported and will result in stale/inconsistent cache state."
    )

    if settings.production and not (
        settings.secret_key and settings.secret_key.strip()
    ):
        logger.warning(
            "SECRET_KEY is not set in production! Login tokens cannot be issued and "
            "stored credentials fall back to an insecure default encryption key. "
            "Set LETTERFEED_SECRET_KEY (e.g. `openssl rand -hex 32`)."
        )

    Base.metadata.create_all(bind=engine)
    init_entries_fts(engine)

    with SessionLocal() as db:
        create_initial_settings(db)
        ensure_webauthn_user_id(db)
        init_metadata_version_from_db(db)
        init_sync_status_from_db(db)

    start_scheduler_with_interval()
    start_imap_idle_watcher()
    yield
    stop_imap_idle_watcher()
    if scheduler.running:
        logger.info("Shutting down scheduler...")
        scheduler.shutdown(wait=True)
    logger.info("...Letterfeed backend shut down.")


# Disable docs in production
app = FastAPI(
    lifespan=lifespan,
    docs_url=None if settings.production else "/docs",
    redoc_url=None if settings.production else "/redoc",
    openapi_url=None if settings.production else "/openapi.json",
)

# Middleware executes in reverse registration order (last added is outermost).
app.add_middleware(GZipMiddleware, minimum_size=1000)
app.add_middleware(CSRFProtectionMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(SecurityHeadersMiddleware)

app.include_router(health.router)
app.include_router(auth.router)
app.include_router(imap.router, dependencies=[Depends(protected_route)])
app.include_router(newsletters.router, dependencies=[Depends(protected_route)])
app.include_router(search.router, dependencies=[Depends(protected_route)])
app.include_router(feeds.router)
