import os

os.environ["LETTERFEED_DATABASE_URL"] = "sqlite:///./test.db"
os.environ["LETTERFEED_SECRET_KEY"] = "testsecret"

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.core.database import Base, engine, get_db
from app.main import app

TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


@pytest.fixture(scope="function", autouse=True)
def setup_and_teardown_db():
    """Set up and tear down the database for each test.

    This fixture is automatically used for all tests. It creates all tables
    before a test and drops them afterwards. This ensures a clean database for
    every test.
    """
    from app.core.auth import clear_auth_credentials_cache
    from app.core.newsletter_jobs import reset_newsletter_jobs
    from app.core.passkeys import clear_webauthn_challenges
    from app.core.sync_status import reset_sync_status
    from app.crud.entries import _latest_timestamp_cache, bump_metadata_version
    from app.crud.feed_cache import _feed_gzip_cache, _feed_memory_cache
    from app.crud.newsletters import clear_identity_cache
    from app.crud.search import drop_entries_fts, init_entries_fts
    from app.crud.settings import clear_master_feed_token_cache
    from app.services.email_processor import reset_failure_alert_state

    def _clear_caches():
        _feed_memory_cache.clear()
        _feed_gzip_cache.clear()
        _latest_timestamp_cache.clear()
        clear_identity_cache()
        clear_auth_credentials_cache()
        clear_webauthn_challenges()
        clear_master_feed_token_cache()
        reset_sync_status()
        reset_failure_alert_state()
        reset_newsletter_jobs()
        bump_metadata_version()

    _clear_caches()

    Base.metadata.create_all(bind=engine)
    init_entries_fts(engine)
    yield
    drop_entries_fts(engine)
    Base.metadata.drop_all(bind=engine)

    _clear_caches()


@pytest.fixture(name="db_session")
def db_session_fixture():
    """Yield a database session for a test."""
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(name="client")
def client_fixture(db_session):
    """Yield a TestClient for a test."""

    def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    with patch("app.main.start_scheduler_with_interval"), TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


@pytest.fixture(scope="session", autouse=True)
def cleanup_test_db(request):
    """Clean up the test database after the test session.

    This fixture is automatically used once per test session. It registers a
    finalizer to remove the test database file after all tests have run.
    """

    def remove_test_db():
        # The path is relative to the backend directory where pytest is run
        db_file = "test.db"
        if os.path.exists(db_file):
            os.remove(db_file)

    request.addfinalizer(remove_test_db)
