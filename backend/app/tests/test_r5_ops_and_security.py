"""Tests for R5 ops & security hardening: healthcheck DB probe, backup integrity, and CSP."""

import logging
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.core.config import settings
from app.core.database import get_db
from app.core.security import SECURITY_HEADERS, SecurityHeadersMiddleware
from app.main import app

REPO_ROOT = Path(__file__).resolve().parents[3]
STARTUP_SH = REPO_ROOT / "startup.sh"
NEXT_CONFIG_TS = REPO_ROOT / "frontend" / "next.config.ts"

EXPECTED_API_CSP = "default-src 'none'; frame-ancestors 'none'"


# ---------------------------------------------------------------------------
# 1. Healthcheck DB verification & quiet logging
# ---------------------------------------------------------------------------


def test_health_check_ok_returns_database_ok_and_logs_debug_only(
    client: TestClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Healthy /health probes the DB, returns database=ok, and avoids INFO log spam."""
    with caplog.at_level(logging.DEBUG, logger="app.routers.health"):
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "version": settings.git_sha,
        "database": "ok",
    }
    assert response.headers["Content-Security-Policy"] == EXPECTED_API_CSP

    health_records = [r for r in caplog.records if r.name == "app.routers.health"]
    assert any(r.levelno == logging.DEBUG for r in health_records)
    assert not any(r.levelno >= logging.INFO for r in health_records)


def test_health_check_db_failure_returns_503_and_logs_error(
    client: TestClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """When SELECT 1 fails, /health logs an error and returns HTTP 503 with database=error."""
    broken_db = MagicMock()
    broken_db.execute.side_effect = OperationalError(
        "SELECT 1", {}, Exception("database is locked")
    )

    def override_broken_db():
        yield broken_db

    previous_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_broken_db
    try:
        with caplog.at_level(logging.ERROR, logger="app.routers.health"):
            response = client.get("/health")
    finally:
        if previous_override is not None:
            app.dependency_overrides[get_db] = previous_override
        else:
            app.dependency_overrides.pop(get_db, None)

    assert response.status_code == 503
    assert response.json() == {
        "status": "error",
        "version": settings.git_sha,
        "database": "error",
    }
    for header, value in SECURITY_HEADERS.items():
        assert response.headers[header] == value

    error_records = [
        r
        for r in caplog.records
        if r.name == "app.routers.health" and r.levelno >= logging.ERROR
    ]
    assert len(error_records) == 1
    assert "database probe failed" in error_records[0].getMessage().lower()


# ---------------------------------------------------------------------------
# 2. SQLite backup integrity verification (startup.sh)
# ---------------------------------------------------------------------------


def _extract_embedded_backup_script() -> str:
    content = STARTUP_SH.read_text(encoding="utf-8")
    match = re.search(
        r"cat > /usr/local/bin/letterfeed-backup\.sh <<'EOF'\n(.*?)\nEOF",
        content,
        re.DOTALL,
    )
    assert match is not None, (
        "Could not locate embedded letterfeed-backup.sh in startup.sh"
    )
    return match.group(1)


def _extract_backup_python_snippet(backup_script: str) -> str:
    match = re.search(
        r'docker exec "\$CONTAINER_ID" python3 -c \'\n(.*?)\n\' "\$CONTAINER_TMP"',
        backup_script,
        re.DOTALL,
    )
    assert match is not None, (
        "Could not locate Python backup snippet in letterfeed-backup.sh"
    )
    return match.group(1)


def test_startup_and_embedded_backup_script_pass_bash_syntax_check(
    tmp_path: Path,
) -> None:
    """Both startup.sh and its embedded letterfeed-backup.sh must pass bash -n."""
    res_startup = subprocess.run(
        ["bash", "-n", str(STARTUP_SH)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_startup.returncode == 0, res_startup.stderr

    backup_script = _extract_embedded_backup_script()
    backup_file = tmp_path / "letterfeed-backup.sh"
    backup_file.write_text(backup_script, encoding="utf-8")

    res_backup = subprocess.run(
        ["bash", "-n", str(backup_file)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_backup.returncode == 0, res_backup.stderr


def test_backup_python_snippet_succeeds_for_healthy_sqlite_db(tmp_path: Path) -> None:
    """Embedded backup snippet streams valid SQLite bytes after PRAGMA quick_check passes."""
    backup_script = _extract_embedded_backup_script()
    snippet = _extract_backup_python_snippet(backup_script)
    assert "PRAGMA quick_check;" in snippet

    src_db = tmp_path / "source.db"
    dst_tmp = tmp_path / "copied.db"
    with sqlite3.connect(src_db) as conn:
        conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, body TEXT)")
        conn.executemany(
            "INSERT INTO items (body) VALUES (?)",
            [(f"row-{i}-" + ("x" * 200),) for i in range(50)],
        )
        conn.commit()

    adapted_snippet = snippet.replace(
        "file:/data/letterfeed.db?mode=ro",
        f"file:{src_db}?mode=ro",
    )
    proc = subprocess.run(
        [sys.executable, "-c", adapted_snippet, str(dst_tmp)],
        capture_output=True,
        check=False,
    )

    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    assert len(proc.stdout) > 0

    streamed_db = tmp_path / "streamed.db"
    streamed_db.write_bytes(proc.stdout)
    with sqlite3.connect(streamed_db) as verify_conn:
        assert verify_conn.execute("PRAGMA quick_check;").fetchall() == [("ok",)]
        assert verify_conn.execute("SELECT COUNT(*) FROM items").fetchone() == (50,)


def test_backup_python_snippet_fails_loudly_on_corrupted_sqlite_db(
    tmp_path: Path,
) -> None:
    """A corrupted SQLite DB must fail PRAGMA quick_check with non-zero exit and zero output."""
    backup_script = _extract_embedded_backup_script()
    snippet = _extract_backup_python_snippet(backup_script)

    src_db = tmp_path / "corrupt.db"
    dst_tmp = tmp_path / "copied.db"
    with sqlite3.connect(src_db) as conn:
        conn.execute("PRAGMA page_size = 4096;")
        conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, body TEXT)")
        conn.executemany(
            "INSERT INTO items (body) VALUES (?)",
            [(f"row-{i}-" + ("a" * 500),) for i in range(100)],
        )
        conn.commit()

    # Corrupt a non-header data page so sqlite3.backup copies it but PRAGMA quick_check fails.
    raw = bytearray(src_db.read_bytes())
    assert len(raw) >= 4096 * 3
    raw[4096 * 2 : 4096 * 2 + 512] = b"\xff" * 512
    src_db.write_bytes(raw)

    adapted_snippet = snippet.replace(
        "file:/data/letterfeed.db?mode=ro",
        f"file:{src_db}?mode=ro",
    )
    proc = subprocess.run(
        [sys.executable, "-c", adapted_snippet, str(dst_tmp)],
        capture_output=True,
        check=False,
    )

    assert proc.returncode != 0
    assert proc.stdout == b""
    stderr_text = proc.stderr.decode("utf-8", errors="replace")
    assert (
        "integrity check failed" in stderr_text.lower()
        or "database" in stderr_text.lower()
    )


# ---------------------------------------------------------------------------
# 3. Content-Security-Policy headers (backend & frontend)
# ---------------------------------------------------------------------------


def _build_csp_test_app() -> FastAPI:
    test_app = FastAPI()

    @test_app.get("/api/data")
    def api_data() -> dict[str, bool]:
        return {"ok": True}

    @test_app.get("/custom-csp")
    def custom_csp() -> JSONResponse:
        return JSONResponse(
            content={"ok": True},
            headers={"Content-Security-Policy": "default-src 'self'"},
        )

    test_app.add_middleware(SecurityHeadersMiddleware)
    return test_app


def test_backend_csp_applied_to_api_and_skipped_for_dev_docs() -> None:
    """Non-production omits strict CSP on /docs, /redoc, /openapi.json so Swagger UI works."""
    dev_settings = SimpleNamespace(production=False)
    with patch("app.core.security.env_settings", dev_settings):
        client = TestClient(_build_csp_test_app())

        api_res = client.get("/api/data")
        assert api_res.status_code == 200
        assert api_res.headers["Content-Security-Policy"] == EXPECTED_API_CSP

        custom_res = client.get("/custom-csp")
        assert custom_res.status_code == 200
        assert custom_res.headers["Content-Security-Policy"] == "default-src 'self'"

        for docs_path in ("/docs", "/redoc", "/openapi.json"):
            res = client.get(docs_path)
            assert res.status_code == 200
            assert "Content-Security-Policy" not in res.headers
            for header, value in SECURITY_HEADERS.items():
                if header != "Content-Security-Policy":
                    assert res.headers[header] == value


def test_backend_csp_enforced_on_all_paths_in_production() -> None:
    """In production, strict API CSP is enforced on every path including docs paths."""
    prod_settings = SimpleNamespace(production=True)
    with patch("app.core.security.env_settings", prod_settings):
        client = TestClient(_build_csp_test_app())

        for path in ("/api/data", "/docs", "/redoc", "/openapi.json"):
            res = client.get(path)
            assert res.headers["Content-Security-Policy"] == EXPECTED_API_CSP
            for header, value in SECURITY_HEADERS.items():
                assert res.headers[header] == value


def test_frontend_next_config_defines_strict_csp() -> None:
    """frontend/next.config.ts sets CSP supporting iframe srcDoc and dev-only unsafe-eval."""
    content = NEXT_CONFIG_TS.read_text(encoding="utf-8")

    assert "Content-Security-Policy" in content
    for directive in (
        "default-src 'self'",
        "script-src 'self' 'unsafe-inline'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob: https: http:",
        "font-src 'self' data:",
        "connect-src 'self'",
        "frame-src 'self'",
        "frame-ancestors 'none'",
        "base-uri 'self'",
        "form-action 'self'",
    ):
        assert directive in content

    # unsafe-eval must be gated on non-production NODE_ENV.
    assert 'process.env.NODE_ENV !== "production"' in content
    assert "'unsafe-eval'" in content
