from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import jwt
import pytest
from fastapi import Response
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.orm import Session
from starlette.requests import Request

from app.core.auth import (
    clear_auth_credentials_cache,
    get_client_ip,
    maybe_refresh_auth_cookie,
)
from app.core.config import Settings
from app.core.config import settings as env_settings
from app.core.encryption import encrypt_string
from app.crud.settings import create_or_update_settings
from app.schemas.settings import SettingsCreate


def test_auth_status_disabled(client: TestClient):
    """Test auth status when auth is disabled."""
    response = client.get("/auth/status")
    assert response.status_code == 200
    assert response.json() == {
        "auth_enabled": False,
        "authenticated": True,
        "passkeys_enabled": False,
    }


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
    assert response.json() == {
        "auth_enabled": True,
        "authenticated": False,
        "passkeys_enabled": False,
    }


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
        mock_env_settings.remember_me_expire_days = 7
        mock_env_settings.production = False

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
        assert response.json() == {
            "auth_enabled": True,
            "authenticated": True,
            "passkeys_enabled": False,
        }

        client.cookies.clear()
        response = client.get("/auth/status")
        assert response.status_code == 200
        assert response.json() == {
            "auth_enabled": True,
            "authenticated": False,
            "passkeys_enabled": False,
        }

        response = client.get("/auth/status", headers=headers)
        assert response.status_code == 200
        assert response.json() == {
            "auth_enabled": True,
            "authenticated": True,
            "passkeys_enabled": False,
        }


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
        "passkeys_enabled": False,
    }
    assert client.get(
        "/auth/status", headers={"Authorization": "Bearer invalid"}
    ).json() == {
        "auth_enabled": True,
        "authenticated": False,
        "passkeys_enabled": False,
    }

    login_res = client.post(
        "/auth/login", data={"username": "admin", "password": "password"}
    )
    assert login_res.status_code == 200
    token = login_res.json()["access_token"]

    # Cookie-authenticated check
    assert client.get("/auth/status").json() == {
        "auth_enabled": True,
        "authenticated": True,
        "passkeys_enabled": False,
    }

    # Clear cookies and authenticate solely via Bearer header
    client.cookies.clear()
    assert client.get("/auth/status").json() == {
        "auth_enabled": True,
        "authenticated": False,
        "passkeys_enabled": False,
    }
    assert client.get(
        "/auth/status", headers={"Authorization": f"Bearer {token}"}
    ).json() == {
        "auth_enabled": True,
        "authenticated": True,
        "passkeys_enabled": False,
    }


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
        assert response.json() == {
            "auth_enabled": False,
            "authenticated": False,
            "passkeys_enabled": False,
        }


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


def _setup_auth_user(db_session: Session) -> None:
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


def _decode_token(token: str) -> dict[str, object]:
    assert env_settings.secret_key
    decoded = jwt.decode(
        token, env_settings.secret_key, algorithms=[env_settings.algorithm]
    )
    return {str(k): v for k, v in decoded.items()}


def test_login_standard_vs_remember_me(client: TestClient, db_session: Session):
    """Standard login mints a 30-min token/cookie; remember_me mints 7 days."""
    _setup_auth_user(db_session)

    std_res = client.post(
        "/auth/login", data={"username": "admin", "password": "password"}
    )
    assert std_res.status_code == 200
    std_payload = _decode_token(std_res.json()["access_token"])
    assert std_payload["rem"] is False
    assert isinstance(std_payload["iat"], int)
    assert isinstance(std_payload["exp"], int)
    assert std_payload["exp"] - std_payload["iat"] == 30 * 60
    assert "max-age=1800" in std_res.headers["set-cookie"].lower()

    rem_res = client.post(
        "/auth/login",
        data={"username": "admin", "password": "password", "remember_me": "true"},
    )
    assert rem_res.status_code == 200
    rem_payload = _decode_token(rem_res.json()["access_token"])
    assert rem_payload["rem"] is True
    assert isinstance(rem_payload["iat"], int)
    assert isinstance(rem_payload["exp"], int)
    assert rem_payload["exp"] - rem_payload["iat"] == 7 * 86400
    assert "max-age=604800" in rem_res.headers["set-cookie"].lower()


def test_refresh_endpoint_cookie_bearer_and_errors(
    client: TestClient, db_session: Session
):
    """POST /auth/refresh validates auth, preserves rem, and rotates token/cookie."""
    # Unconfigured auth returns 401 rather than silently allowing access.
    assert client.post("/auth/refresh").status_code == 401

    _setup_auth_user(db_session)

    assert client.post("/auth/refresh").status_code == 401
    assert (
        client.post(
            "/auth/refresh", headers={"Authorization": "Bearer invalid"}
        ).status_code
        == 401
    )

    client.cookies.set("authToken", "invalid-cookie-token")
    assert client.post("/auth/refresh").status_code == 401
    client.cookies.clear()

    # Standard cookie session preserves rem=False.
    std_login = client.post(
        "/auth/login", data={"username": "admin", "password": "password"}
    )
    assert std_login.status_code == 200
    std_refresh = client.post("/auth/refresh")
    assert std_refresh.status_code == 200
    std_body = std_refresh.json()
    assert std_body["token_type"] == "bearer"
    std_payload = _decode_token(std_body["access_token"])
    assert std_payload["rem"] is False
    assert std_payload["exp"] - std_payload["iat"] == 30 * 60
    assert "max-age=1800" in std_refresh.headers["set-cookie"].lower()

    # Remember-me cookie session preserves rem=True.
    rem_login = client.post(
        "/auth/login",
        data={"username": "admin", "password": "password", "remember_me": "true"},
    )
    assert rem_login.status_code == 200
    rem_token = rem_login.json()["access_token"]
    rem_refresh = client.post("/auth/refresh")
    assert rem_refresh.status_code == 200
    rem_payload = _decode_token(rem_refresh.json()["access_token"])
    assert rem_payload["rem"] is True
    assert rem_payload["exp"] - rem_payload["iat"] == 7 * 86400
    assert "max-age=604800" in rem_refresh.headers["set-cookie"].lower()

    # Bearer remember-me token without cookie also refreshes and sets cookie.
    client.cookies.clear()
    bearer_refresh = client.post(
        "/auth/refresh", headers={"Authorization": f"Bearer {rem_token}"}
    )
    assert bearer_refresh.status_code == 200
    bearer_payload = _decode_token(bearer_refresh.json()["access_token"])
    assert bearer_payload["rem"] is True
    assert "max-age=604800" in bearer_refresh.headers["set-cookie"].lower()


def test_sliding_session_refresh_cookie_and_bearer(
    client: TestClient, db_session: Session
):
    """Cookie auth slides forward below 50% TTL; Bearer and fresh cookies do not."""
    _setup_auth_user(db_session)
    assert env_settings.secret_key
    now = datetime.now(UTC)

    # Fresh standard cookie (> 50% remaining: 20m left of 30m) does NOT refresh.
    fresh_token = jwt.encode(
        {
            "sub": "admin",
            "rem": False,
            "iat": now - timedelta(minutes=10),
            "exp": now + timedelta(minutes=20),
        },
        env_settings.secret_key,
        algorithm=env_settings.algorithm,
    )
    client.cookies.clear()
    client.cookies.set("authToken", fresh_token)
    fresh_res = client.get("/auth/verify")
    assert fresh_res.status_code == 200
    assert "set-cookie" not in fresh_res.headers

    # Aging standard cookie (< 50% remaining: 10m left of 30m) DOES refresh.
    aging_token = jwt.encode(
        {
            "sub": "admin",
            "rem": False,
            "iat": now - timedelta(minutes=20),
            "exp": now + timedelta(minutes=10),
        },
        env_settings.secret_key,
        algorithm=env_settings.algorithm,
    )
    client.cookies.clear()
    client.cookies.set("authToken", aging_token)
    aging_res = client.get("/auth/verify")
    assert aging_res.status_code == 200
    assert "max-age=1800" in aging_res.headers["set-cookie"].lower()
    renewed_std = _decode_token(aging_res.cookies["authToken"])
    assert renewed_std["rem"] is False
    assert renewed_std["exp"] - renewed_std["iat"] == 30 * 60

    # Aging remember-me cookie (< 50% remaining: 2d left of 7d) DOES refresh with 7d TTL.
    aging_rem_token = jwt.encode(
        {
            "sub": "admin",
            "rem": True,
            "iat": now - timedelta(days=5),
            "exp": now + timedelta(days=2),
        },
        env_settings.secret_key,
        algorithm=env_settings.algorithm,
    )
    client.cookies.clear()
    client.cookies.set("authToken", aging_rem_token)
    aging_rem_res = client.get("/auth/verify")
    assert aging_rem_res.status_code == 200
    assert "max-age=604800" in aging_rem_res.headers["set-cookie"].lower()
    renewed_rem = _decode_token(aging_rem_res.cookies["authToken"])
    assert renewed_rem["rem"] is True
    assert renewed_rem["exp"] - renewed_rem["iat"] == 7 * 86400

    # Legacy cookie without iat falls back to configured session duration.
    legacy_token = jwt.encode(
        {"sub": "admin", "exp": now + timedelta(minutes=5)},
        env_settings.secret_key,
        algorithm=env_settings.algorithm,
    )
    client.cookies.clear()
    client.cookies.set("authToken", legacy_token)
    legacy_res = client.get("/auth/verify")
    assert legacy_res.status_code == 200
    assert "max-age=1800" in legacy_res.headers["set-cookie"].lower()

    # Bearer header must NOT trigger cookie renewal even if aging cookie is also present.
    client.cookies.clear()
    client.cookies.set("authToken", aging_token)
    bearer_res = client.get(
        "/auth/verify", headers={"Authorization": f"Bearer {aging_token}"}
    )
    assert bearer_res.status_code == 200
    assert "set-cookie" not in bearer_res.headers


def test_maybe_refresh_auth_cookie_edge_cases():
    """maybe_refresh_auth_cookie ignores invalid exp claims and refreshes below half TTL."""
    response = Response()
    assert maybe_refresh_auth_cookie(response, {}, "admin") is False
    assert maybe_refresh_auth_cookie(response, {"exp": "bad"}, "admin") is False
    assert maybe_refresh_auth_cookie(response, {"exp": True}, "admin") is False
    assert "set-cookie" not in response.headers


def test_config_new_settings_defaults_and_bounds():
    """Verify new IMAP, remember-me, and sync alert settings defaults and constraints."""
    cfg = Settings()
    assert cfg.imap_port == 993
    assert cfg.imap_use_starttls is False
    assert cfg.remember_me_expire_days == 7
    assert cfg.sync_failure_alert_threshold == 3
    assert cfg.sync_failure_alert_cooldown_minutes == 360

    with pytest.raises(ValidationError):
        Settings(imap_port=0)
    with pytest.raises(ValidationError):
        Settings(imap_port=65536)
    with pytest.raises(ValidationError):
        Settings(sync_failure_alert_threshold=0)
    with pytest.raises(ValidationError):
        Settings(sync_failure_alert_cooldown_minutes=0)
    with pytest.raises(ValidationError):
        Settings.model_validate({"REMEMBER_ME_EXPIRE_DAYS": 0})
    with pytest.raises(ValidationError):
        Settings.model_validate({"LETTERFEED_REMEMBER_ME_EXPIRE_DAYS": 0})
