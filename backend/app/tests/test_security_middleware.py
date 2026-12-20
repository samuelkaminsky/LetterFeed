from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from starlette.datastructures import Headers
from starlette.types import Message, Receive, Scope, Send

from app.core.security import (
    SECURITY_HEADERS,
    CSRFProtectionMiddleware,
    SecurityHeadersMiddleware,
    get_allowed_csrf_origins,
    is_csrf_request_allowed,
    normalize_origin,
)


def _build_test_app() -> FastAPI:
    app = FastAPI()

    @app.get("/ping")
    def ping() -> dict[str, bool]:
        return {"ok": True}

    @app.head("/ping")
    def ping_head() -> None:
        return None

    @app.options("/ping")
    def ping_options() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/mutate")
    def mutate() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/custom-headers")
    def custom_headers() -> JSONResponse:
        return JSONResponse(
            content={"ok": True},
            headers={
                "X-Frame-Options": "SAMEORIGIN",
                "Referrer-Policy": "strict-origin",
            },
        )

    app.add_middleware(CSRFProtectionMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    return app


def _make_mock_settings(
    *,
    production: bool = False,
    cors_origins_list: list[str] | None = None,
    app_base_url: str = "http://backend:8000",
) -> SimpleNamespace:
    return SimpleNamespace(
        production=production,
        cors_origins_list=(
            cors_origins_list
            if cors_origins_list is not None
            else ["http://localhost:5173", "https://app.example.com"]
        ),
        app_base_url=app_base_url,
    )


def test_security_headers_added_and_existing_preserved():
    client = TestClient(_build_test_app())

    res = client.get("/ping")
    assert res.status_code == 200
    for header, value in SECURITY_HEADERS.items():
        assert res.headers[header] == value

    custom = client.get("/custom-headers")
    assert custom.status_code == 200
    assert custom.headers["X-Frame-Options"] == "SAMEORIGIN"
    assert custom.headers["Referrer-Policy"] == "strict-origin"
    assert custom.headers["X-Content-Type-Options"] == "nosniff"
    assert (
        custom.headers["Permissions-Policy"]
        == "camera=(), microphone=(), geolocation=()"
    )


def test_security_headers_present_on_csrf_rejection():
    mock_settings = _make_mock_settings()
    with patch("app.core.security.env_settings", mock_settings):
        client = TestClient(_build_test_app())
        client.cookies.set("authToken", "session-token")
        res = client.post("/mutate", headers={"Origin": "https://evil.example"})
        assert res.status_code == 403
        assert res.json() == {"detail": "CSRF validation failed"}
        for header, value in SECURITY_HEADERS.items():
            assert res.headers[header] == value


@pytest.mark.anyio
async def test_middleware_passes_through_non_http_scopes():
    called_with: list[str] = []

    async def dummy_app(scope: Scope, receive: Receive, send: Send) -> None:
        called_with.append(str(scope["type"]))

    async def dummy_receive() -> Message:
        return {"type": "websocket.disconnect"}

    async def dummy_send(message: Message) -> None:
        return None

    wrapped = SecurityHeadersMiddleware(CSRFProtectionMiddleware(dummy_app))
    scope: Scope = {"type": "websocket"}
    await wrapped(scope, dummy_receive, dummy_send)
    assert called_with == ["websocket"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://Example.COM/path?q=1#frag", "https://example.com"),
        ("https://example.com:443/", "https://example.com"),
        ("http://example.com:80/foo", "http://example.com"),
        ("http://localhost:5173", "http://localhost:5173"),
        ("http://[::1]:5173/bar", "http://[::1]:5173"),
        ("  https://app.example.com:8443  ", "https://app.example.com:8443"),
        ("", None),
        ("null", None),
        ("NULL", None),
        ("ftp://example.com", None),
        ("javascript:alert(1)", None),
        ("not-a-url", None),
        ("https://example.com:bad", None),
        ("https://user:pass@example.com", None),
    ],
)
def test_normalize_origin(raw: str, expected: str | None):
    assert normalize_origin(raw) == expected


def test_get_allowed_csrf_origins_trusted_vs_untrusted_proxy():
    mock_settings = _make_mock_settings(
        cors_origins_list=["https://cors.example.com:443/app"],
        app_base_url="https://base.example.com/api",
    )
    headers = Headers(
        {
            "host": "internal.local:8000",
            "x-forwarded-host": "proxy.example.com, upstream.local",
            "x-forwarded-proto": "https, http",
        }
    )

    with patch("app.core.security.env_settings", mock_settings):
        trusted = get_allowed_csrf_origins(headers, "172.18.0.5")
        assert trusted == {
            "https://cors.example.com",
            "https://base.example.com",
            "http://internal.local:8000",
            "https://internal.local:8000",
            "https://proxy.example.com",
        }

        loopback = get_allowed_csrf_origins(headers, "::1")
        assert "https://proxy.example.com" in loopback

        for untrusted_host in ("93.184.216.34", "testclient", None):
            untrusted = get_allowed_csrf_origins(headers, untrusted_host)
            assert "https://proxy.example.com" not in untrusted
            assert "https://internal.local:8000" in untrusted

        no_proto_headers = Headers({"x-forwarded-host": "proxy.example.com"})
        no_proto = get_allowed_csrf_origins(no_proto_headers, "127.0.0.1")
        assert "http://proxy.example.com" in no_proto
        assert "https://proxy.example.com" in no_proto

        bad_proto_headers = Headers(
            {"x-forwarded-host": "proxy.example.com", "x-forwarded-proto": "ftp"}
        )
        bad_proto = get_allowed_csrf_origins(bad_proto_headers, "127.0.0.1")
        assert "http://proxy.example.com" not in bad_proto
        assert "https://proxy.example.com" not in bad_proto


def test_csrf_safe_methods_and_auth_exemptions():
    mock_settings = _make_mock_settings(production=True)
    with patch("app.core.security.env_settings", mock_settings):
        client = TestClient(_build_test_app())
        client.cookies.set("authToken", "session-token")
        evil_headers = {
            "Origin": "https://evil.example",
            "Sec-Fetch-Site": "cross-site",
        }

        assert client.get("/ping", headers=evil_headers).status_code == 200
        assert client.head("/ping", headers=evil_headers).status_code == 200
        assert client.options("/ping", headers=evil_headers).status_code == 200

        # Bearer token bypasses CSRF even with cookie and evil Origin.
        assert (
            client.post(
                "/mutate",
                headers={**evil_headers, "Authorization": "Bearer api-token"},
            ).status_code
            == 200
        )

        # Whitespace-only Authorization header must not bypass CSRF.
        assert (
            client.post(
                "/mutate",
                headers={**evil_headers, "Authorization": "   "},
            ).status_code
            == 403
        )

        # Missing or empty authToken cookie bypasses CSRF.
        client.cookies.clear()
        assert client.post("/mutate", headers=evil_headers).status_code == 200
        client.cookies.set("authToken", "")
        assert client.post("/mutate", headers=evil_headers).status_code == 200


def test_csrf_origin_referer_and_fetch_metadata_rules():
    mock_settings = _make_mock_settings(production=False)
    with patch("app.core.security.env_settings", mock_settings):
        client = TestClient(_build_test_app())
        client.cookies.set("authToken", "session-token")

        assert (
            client.post(
                "/mutate",
                headers={"Origin": "https://app.example.com"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/mutate",
                headers={"Origin": "http://testserver"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/mutate",
                headers={"Origin": "https://evil.example"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/mutate",
                headers={"Origin": "null"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/mutate",
                headers={"Origin": ""},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/mutate",
                headers={"Referer": "https://app.example.com/settings"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/mutate",
                headers={"Referer": "https://evil.example/phish"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/mutate",
                headers={
                    "Origin": "https://app.example.com",
                    "Sec-Fetch-Site": "cross-site",
                },
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/mutate",
                headers={
                    "Origin": "https://app.example.com",
                    "Sec-Fetch-Site": "same-site",
                },
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/mutate",
                headers={
                    "Origin": "https://app.example.com",
                    "Sec-Fetch-Site": "none",
                },
            ).status_code
            == 200
        )
        # Missing Origin + Referer allowed in dev mode.
        assert client.post("/mutate").status_code == 200


def test_csrf_missing_origin_and_referer_in_production():
    mock_settings = _make_mock_settings(production=True)
    with patch("app.core.security.env_settings", mock_settings):
        allowed, _ = is_csrf_request_allowed(
            "POST",
            Headers({"host": "app.example.com"}),
            {"authToken": "session-token"},
            "93.184.216.34",
        )
        assert allowed is False

        allowed_none, _ = is_csrf_request_allowed(
            "POST",
            Headers({"host": "app.example.com", "sec-fetch-site": "none"}),
            {"authToken": "session-token"},
            "93.184.216.34",
        )
        assert allowed_none is False

        allowed_same_origin, _ = is_csrf_request_allowed(
            "POST",
            Headers({"host": "app.example.com", "sec-fetch-site": "same-origin"}),
            {"authToken": "session-token"},
            "93.184.216.34",
        )
        assert allowed_same_origin is True


def test_app_middleware_security_headers_and_cors_integration(client: TestClient):
    """Real app stamps security headers on 200/401/403/500 and CORS preflight responses."""
    from sqlalchemy.orm import Session

    from app.core.database import get_db
    from app.crud.settings import create_or_update_settings
    from app.schemas.settings import SettingsCreate

    # 200 OK
    health = client.get("/health")
    assert health.status_code == 200
    for header, value in SECURITY_HEADERS.items():
        assert health.headers[header] == value

    # CORS preflight OPTIONS (allowed even with authToken cookie and cross-site headers)
    client.cookies.set("authToken", "session-token")
    preflight = client.options(
        "/imap/process",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
            "Sec-Fetch-Site": "cross-site",
        },
    )
    assert preflight.status_code == 200
    assert (
        preflight.headers.get("access-control-allow-origin") == "http://localhost:5173"
    )
    for header, value in SECURITY_HEADERS.items():
        assert preflight.headers[header] == value

    # 403 CSRF rejection on cookie-authenticated cross-origin POST (still carries CORS + security headers)
    csrf_blocked = client.post(
        "/imap/process",
        headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
    )
    assert csrf_blocked.status_code == 403
    assert csrf_blocked.json() == {"detail": "CSRF validation failed"}
    for header, value in SECURITY_HEADERS.items():
        assert csrf_blocked.headers[header] == value

    # 500 HTTPException response
    with patch(
        "app.routers.imap.start_background_email_processing",
        side_effect=RuntimeError("boom"),
    ):
        err_500 = client.post(
            "/imap/process",
            headers={"Origin": "http://localhost:5173"},
        )
    assert err_500.status_code == 500
    assert err_500.headers.get("access-control-allow-origin") == "http://localhost:5173"
    for header, value in SECURITY_HEADERS.items():
        assert err_500.headers[header] == value

    # 401 unauthorized response when auth is enabled
    db_gen = client.app.dependency_overrides[get_db]()
    db: Session = next(db_gen)
    create_or_update_settings(
        db,
        SettingsCreate(
            imap_server="imap.example.com",
            imap_username="u@example.com",
            imap_password="pw",
            auth_username="admin",
            auth_password="password",
        ),
    )
    client.cookies.clear()
    unauth = client.get("/imap/status")
    assert unauth.status_code == 401
    for header, value in SECURITY_HEADERS.items():
        assert unauth.headers[header] == value

    # Same-origin cookie-authenticated POST passes CSRF and reaches auth/handler
    login = client.post(
        "/auth/login", data={"username": "admin", "password": "password"}
    )
    assert login.status_code == 200
    token = login.json()["access_token"]
    client.cookies.set("authToken", token)
    with patch("app.routers.imap.start_background_email_processing"):
        same_origin = client.post(
            "/imap/process",
            headers={
                "Origin": "http://localhost:5173",
                "Sec-Fetch-Site": "same-origin",
            },
        )
    assert same_origin.status_code == 202
    for header, value in SECURITY_HEADERS.items():
        assert same_origin.headers[header] == value

    # Bearer token bypasses CSRF even with cookie and evil Origin
    with patch("app.routers.imap.start_background_email_processing"):
        bearer = client.post(
            "/imap/process",
            headers={
                "Authorization": f"Bearer {token}",
                "Origin": "https://evil.example",
                "Sec-Fetch-Site": "cross-site",
            },
        )
    assert bearer.status_code == 202
    for header, value in SECURITY_HEADERS.items():
        assert bearer.headers[header] == value
