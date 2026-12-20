from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session
from starlette.requests import Request

from app.core.auth import clear_auth_credentials_cache, get_client_ip
from app.core.encryption import encrypt_string
from app.crud.settings import create_or_update_settings
from app.schemas.settings import SettingsCreate


def test_auth_status_disabled(client: TestClient):
    """Test auth status when auth is disabled."""
    response = client.get("/auth/status")
    assert response.status_code == 200
    assert response.json() == {"auth_enabled": False, "authenticated": True}


def test_auth_status_enabled(client: TestClient, db_session: Session):
    """Test auth status when auth is enabled."""
    settings_data = SettingsCreate(
        imap_server="test.com",
        imap_username="test",
        imap_password="password",
        auth_username="admin",
        auth_password="password",
    )
    create_or_update_settings(db_session, settings_data)

    response = client.get("/auth/status")
    assert response.status_code == 200
    assert response.json() == {"auth_enabled": True, "authenticated": False}


def test_login_endpoint(client: TestClient, db_session: Session):
    """Test the /auth/login endpoint directly."""
    # Setup auth credentials in the database
    settings_data = SettingsCreate(
        imap_server="test.com",
        imap_username="test",
        imap_password="password",
        auth_username="admin",
        auth_password="password",
    )
    create_or_update_settings(db_session, settings_data)

    # Test with correct credentials
    login_data = {"username": "admin", "password": "password"}
    response = client.post("/auth/login", data=login_data)
    assert response.status_code == 200
    json_response = response.json()
    assert "access_token" in json_response
    assert json_response["token_type"] == "bearer"

    # Test with incorrect password
    login_data["password"] = "wrongpassword"
    response = client.post("/auth/login", data=login_data)
    assert response.status_code == 401

    # Test with incorrect username
    login_data["username"] = "wronguser"
    login_data["password"] = "password"
    response = client.post("/auth/login", data=login_data)
    assert response.status_code == 401

    # Test with no credentials
    response = client.post("/auth/login")
    assert response.status_code == 422  # FastAPI validation error for missing form data


def test_protected_route_no_auth(client: TestClient, db_session: Session):
    """Test accessing a protected route without auth enabled."""
    # Health is not protected, newsletters is.
    response = client.get("/newsletters")
    assert response.status_code == 200


def test_protected_route_fails_closed_in_production(
    client: TestClient, db_session: Session
):
    """In production with no auth configured, protected routes fail closed (503)."""
    with patch("app.core.auth.env_settings") as mock_env:
        # No auth configured via env, and no settings row exists in the DB.
        mock_env.auth_username = None
        mock_env.auth_password = None
        mock_env.production = True

        response = client.get("/newsletters")
        assert response.status_code == 503


def test_protected_route_with_auth_fail(client: TestClient, db_session: Session):
    """Test accessing a protected route with auth enabled but wrong credentials."""
    settings_data = SettingsCreate(
        imap_server="test.com",
        imap_username="test",
        imap_password="password",
        auth_username="admin",
        auth_password="password",
    )
    create_or_update_settings(db_session, settings_data)

    response = client.get("/newsletters")
    assert response.status_code == 401

    response = client.get(
        "/newsletters", headers={"Authorization": "Bearer wrongtoken"}
    )
    assert response.status_code == 401


def test_protected_route_with_auth_success(client: TestClient, db_session: Session):
    """Test accessing a protected route with auth enabled and correct credentials."""
    settings_data = SettingsCreate(
        imap_server="test.com",
        imap_username="test",
        imap_password="password",
        auth_username="admin",
        auth_password="password",
    )
    create_or_update_settings(db_session, settings_data)

    # First, log in to get a token
    login_data = {"username": "admin", "password": "password"}
    response = client.post("/auth/login", data=login_data)
    token = response.json()["access_token"]

    # Then, use the token to access the protected route
    headers = {"Authorization": f"Bearer {token}"}
    response = client.get("/newsletters", headers=headers)
    assert response.status_code == 200


def test_unprotected_route_with_auth(client: TestClient, db_session: Session):
    """Test that feed endpoint is not protected."""
    settings_data = SettingsCreate(
        imap_server="test.com",
        imap_username="test",
        imap_password="password",
        auth_username="admin",
        auth_password="password",
    )
    create_or_update_settings(db_session, settings_data)

    # Log in to get a token
    login_data = {"username": "admin", "password": "password"}
    login_response = client.post("/auth/login", data=login_data)
    token = login_response.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Create a newsletter to get a feed from
    newsletter_data = {"name": "Test Newsletter", "sender_emails": ["test@test.com"]}
    create_response = client.post("/newsletters", json=newsletter_data, headers=headers)
    newsletter_id = create_response.json()["id"]

    response = client.get(f"/feeds/{newsletter_id}")
    assert response.status_code == 200


def test_auth_with_env_vars(client: TestClient):
    """Test authentication using environment variables."""
    with patch("app.core.auth.env_settings") as mock_env_settings:
        mock_env_settings.auth_username = "env_admin"
        mock_env_settings.auth_password = "env_password"
        mock_env_settings.secret_key = "test-secret"
        mock_env_settings.algorithm = "HS256"
        mock_env_settings.access_token_expire_minutes = 30

        # Log in to get a token
        login_data = {"username": "env_admin", "password": "env_password"}
        login_response = client.post("/auth/login", data=login_data)
        assert login_response.status_code == 200
        token = login_response.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        response = client.get("/newsletters", headers=headers)
        assert response.status_code == 200

        response = client.get(
            "/newsletters", headers={"Authorization": "Bearer wrongtoken"}
        )
        assert response.status_code == 401

        response = client.get("/auth/status")
        assert response.status_code == 200
        assert response.json() == {"auth_enabled": True, "authenticated": True}

        client.cookies.clear()
        response = client.get("/auth/status")
        assert response.status_code == 200
        assert response.json() == {"auth_enabled": True, "authenticated": False}

        response = client.get("/auth/status", headers=headers)
        assert response.status_code == 200
        assert response.json() == {"auth_enabled": True, "authenticated": True}


def test_login_sets_cookie(client: TestClient, db_session: Session):
    """Test that /auth/login sets the authToken cookie."""
    settings_data = SettingsCreate(
        imap_server="test.com",
        imap_username="test",
        imap_password="password",
        auth_username="admin",
        auth_password="password",
    )
    create_or_update_settings(db_session, settings_data)

    login_data = {"username": "admin", "password": "password"}
    response = client.post("/auth/login", data=login_data)
    assert response.status_code == 200
    assert "authToken" in response.cookies


def test_protected_route_with_cookie_success(client: TestClient, db_session: Session):
    """Test accessing a protected route using only the authToken cookie."""
    settings_data = SettingsCreate(
        imap_server="test.com",
        imap_username="test",
        imap_password="password",
        auth_username="admin",
        auth_password="password",
    )
    create_or_update_settings(db_session, settings_data)

    # First, log in to get a token and set cookie
    login_data = {"username": "admin", "password": "password"}
    response = client.post("/auth/login", data=login_data)
    assert "authToken" in response.cookies

    # Then access the protected route without authorization headers, relying on cookies
    response = client.get("/newsletters")
    assert response.status_code == 200


def test_logout_endpoint(client: TestClient, db_session: Session):
    """Test that /auth/logout deletes the authToken cookie."""
    settings_data = SettingsCreate(
        imap_server="test.com",
        imap_username="test",
        imap_password="password",
        auth_username="admin",
        auth_password="password",
    )
    create_or_update_settings(db_session, settings_data)

    # First, log in
    login_data = {"username": "admin", "password": "password"}
    response = client.post("/auth/login", data=login_data)
    assert "authToken" in response.cookies

    # Log out
    response = client.post("/auth/logout")
    assert response.status_code == 200
    # The cookie should either be deleted or set to an empty string with an expired age
    cookie = response.cookies.get("authToken")
    assert cookie is None or cookie == ""


def test_verify_auth_endpoint(client: TestClient, db_session: Session):
    """Test the /auth/verify endpoint behavior."""
    settings_data = SettingsCreate(
        imap_server="test.com",
        imap_username="test",
        imap_password="password",
        auth_username="admin",
        auth_password="password",
    )
    create_or_update_settings(db_session, settings_data)

    # Unauthenticated verify should fail (returns 401)
    response = client.get("/auth/verify")
    assert response.status_code == 401

    # Authenticated verify should succeed
    login_data = {"username": "admin", "password": "password"}
    client.post("/auth/login", data=login_data)
    response = client.get("/auth/verify")
    assert response.status_code == 200
    assert response.json()["authenticated"] is True
    assert response.json()["username"] == "admin"


def test_auth_status_authenticated_with_bearer_and_cookie(
    client: TestClient, db_session: Session
):
    """Test /auth/status reflects valid Bearer header, valid cookie, and invalid token."""
    create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="test.com",
            imap_username="test",
            imap_password="password",
            auth_username="admin",
            auth_password="password",
        ),
    )

    assert client.get("/auth/status").json() == {
        "auth_enabled": True,
        "authenticated": False,
    }
    assert client.get(
        "/auth/status", headers={"Authorization": "Bearer invalid"}
    ).json() == {"auth_enabled": True, "authenticated": False}

    login_res = client.post(
        "/auth/login", data={"username": "admin", "password": "password"}
    )
    assert login_res.status_code == 200
    token = login_res.json()["access_token"]

    # Cookie-authenticated check
    assert client.get("/auth/status").json() == {
        "auth_enabled": True,
        "authenticated": True,
    }

    # Clear cookies and authenticate solely via Bearer header
    client.cookies.clear()
    assert client.get("/auth/status").json() == {
        "auth_enabled": True,
        "authenticated": False,
    }
    assert client.get(
        "/auth/status", headers={"Authorization": f"Bearer {token}"}
    ).json() == {"auth_enabled": True, "authenticated": True}


def test_auth_status_production_without_auth_configured(client: TestClient):
    """In production with no auth configured, /auth/status reports unauthenticated."""
    with patch("app.core.auth.env_settings") as mock_env_settings:
        mock_env_settings.auth_username = None
        mock_env_settings.auth_password = None
        mock_env_settings.production = True
        mock_env_settings.secret_key = "testsecret"
        mock_env_settings.algorithm = "HS256"

        response = client.get("/auth/status")
        assert response.status_code == 200
        assert response.json() == {"auth_enabled": False, "authenticated": False}


def test_login_rate_limiting_and_reset(client: TestClient, db_session: Session):
    """After 10 failed login attempts, further attempts are rejected with HTTP 429."""
    create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="test.com",
            imap_username="test",
            imap_password="password",
            auth_username="admin",
            auth_password="password",
        ),
    )

    for _ in range(10):
        res = client.post(
            "/auth/login", data={"username": "admin", "password": "wrong"}
        )
        assert res.status_code == 401

    blocked = client.post(
        "/auth/login", data={"username": "admin", "password": "password"}
    )
    assert blocked.status_code == 429
    assert "Retry-After" in blocked.headers

    clear_auth_credentials_cache()
    recovered = client.post(
        "/auth/login", data={"username": "admin", "password": "password"}
    )
    assert recovered.status_code == 200


def test_encrypt_string_fails_closed_in_production_without_secret_key():
    """encrypt_string raises instead of returning plaintext when secret_key is missing in production."""
    with patch("app.core.encryption.settings") as mock_settings:
        mock_settings.production = True
        mock_settings.secret_key = ""
        with pytest.raises(ValueError):
            encrypt_string("super-secret-imap-password")


def _make_request(
    client_host: str | None, headers: dict[str, str] | None = None
) -> Request:
    raw_headers = [
        (k.lower().encode("latin-1"), v.encode("latin-1"))
        for k, v in (headers or {}).items()
    ]
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/auth/login",
        "headers": raw_headers,
        "client": (client_host, 12345) if client_host is not None else None,
    }
    return Request(scope)


def test_get_client_ip_trusts_proxy_headers_from_loopback_and_private():
    """Loopback and private peers may supply CF-Connecting-IP or X-Forwarded-For."""
    # CF-Connecting-IP wins over X-Forwarded-For from loopback IPv4.
    req = _make_request(
        "127.0.0.1",
        {
            "CF-Connecting-IP": " 203.0.113.10 , 198.51.100.1 ",
            "X-Forwarded-For": "198.51.100.2, 10.0.0.1",
        },
    )
    assert get_client_ip(req) == "203.0.113.10"

    # Loopback IPv6 falls back to first trimmed X-Forwarded-For entry.
    req = _make_request("::1", {"X-Forwarded-For": " 203.0.113.20 , 10.0.0.1"})
    assert get_client_ip(req) == "203.0.113.20"

    # Private Docker/RFC1918 proxy hops are trusted.
    for proxy_ip in ("10.0.0.2", "172.18.0.5", "192.168.1.1"):
        req = _make_request(proxy_ip, {"CF-Connecting-IP": "203.0.113.30"})
        assert get_client_ip(req) == "203.0.113.30"

    # Blank CF-Connecting-IP falls back to X-Forwarded-For, then peer host.
    req = _make_request(
        "172.18.0.5", {"CF-Connecting-IP": "   ", "X-Forwarded-For": "203.0.113.40"}
    )
    assert get_client_ip(req) == "203.0.113.40"

    req = _make_request("172.18.0.5", {"CF-Connecting-IP": " , 203.0.113.50"})
    assert get_client_ip(req) == "172.18.0.5"

    assert get_client_ip(_make_request(None)) == "unknown"


def test_get_client_ip_ignores_spoofed_headers_from_untrusted_peers():
    """Public IPs and unparseable hosts ignore forwarded IP headers."""
    spoofed = {
        "CF-Connecting-IP": "203.0.113.99",
        "X-Forwarded-For": "198.51.100.99",
    }
    for peer in ("93.184.216.34", "8.8.8.8", "testclient"):
        assert get_client_ip(_make_request(peer, spoofed)) == peer


def test_login_rate_limit_ignores_spoofed_headers_from_testclient(
    client: TestClient, db_session: Session
):
    """Untrusted clients cannot evade login rate limiting by rotating proxy headers."""
    create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="test.com",
            imap_username="test",
            imap_password="password",
            auth_username="admin",
            auth_password="password",
        ),
    )

    for attempt in range(10):
        res = client.post(
            "/auth/login",
            data={"username": "admin", "password": "wrong"},
            headers={
                "CF-Connecting-IP": f"203.0.113.{attempt}",
                "X-Forwarded-For": f"198.51.100.{attempt}",
            },
        )
        assert res.status_code == 401

    blocked = client.post(
        "/auth/login",
        data={"username": "admin", "password": "password"},
        headers={
            "CF-Connecting-IP": "203.0.113.200",
            "X-Forwarded-For": "198.51.100.200",
        },
    )
    assert blocked.status_code == 429
