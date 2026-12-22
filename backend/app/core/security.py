"""Security headers and CSRF protection ASGI middleware."""

import ipaddress
from collections.abc import Mapping
from typing import Final
from urllib.parse import urlsplit

from fastapi.responses import JSONResponse
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import settings as env_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

SECURITY_HEADERS: Final[dict[str, str]] = {
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}

_DEV_DOCS_PATHS: Final[frozenset[str]] = frozenset({"/docs", "/redoc", "/openapi.json"})
_SAFE_METHODS: Final[frozenset[str]] = frozenset({"GET", "HEAD", "OPTIONS"})
_ALLOWED_FETCH_SITES: Final[frozenset[str]] = frozenset({"same-origin", "none"})


def _is_trusted_proxy(client_host: str | None) -> bool:
    """Return whether the direct peer IP is loopback or private."""
    if not client_host:
        return False
    host = client_host.strip()
    if not host:
        return False
    try:
        peer_ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return peer_ip.is_loopback or peer_ip.is_private


def normalize_origin(url: str) -> str | None:
    """Normalize an HTTP(S) URL to scheme://host[:port], or return None if invalid."""
    cleaned = url.strip()
    if not cleaned or cleaned.lower() == "null":
        return None
    parsed = urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    hostname = parsed.hostname
    if not hostname:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    host_part = f"[{hostname}]" if ":" in hostname else hostname
    if (
        port is None
        or (scheme == "http" and port == 80)
        or (scheme == "https" and port == 443)
    ):
        return f"{scheme}://{host_part}"
    return f"{scheme}://{host_part}:{port}"


def get_allowed_csrf_origins(headers: Headers, client_host: str | None) -> set[str]:
    """Compute allowed CSRF origins from config, Host, and trusted proxy headers."""
    allowed: set[str] = set()

    for candidate in (*env_settings.cors_origins_list, env_settings.app_base_url):
        normalized = normalize_origin(candidate)
        if normalized is not None:
            allowed.add(normalized)

    host = headers.get("host", "").strip()
    if host:
        for proto in ("http", "https"):
            normalized = normalize_origin(f"{proto}://{host}")
            if normalized is not None:
                allowed.add(normalized)

    if _is_trusted_proxy(client_host):
        forwarded_host = headers.get("x-forwarded-host", "").split(",", 1)[0].strip()
        forwarded_proto = (
            headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower()
        )
        if forwarded_host:
            if forwarded_proto in {"http", "https"}:
                protos: tuple[str, ...] = (forwarded_proto,)
            elif not forwarded_proto:
                protos = ("http", "https")
            else:
                protos = ()
            for proto in protos:
                normalized = normalize_origin(f"{proto}://{forwarded_host}")
                if normalized is not None:
                    allowed.add(normalized)

    return allowed


def is_csrf_request_allowed(
    method: str,
    headers: Headers,
    cookies: Mapping[str, str],
    client_host: str | None,
) -> tuple[bool, str]:
    """Evaluate whether a request passes CSRF origin and Fetch Metadata checks."""
    if method.upper() in _SAFE_METHODS:
        return True, "safe method"

    if not cookies.get("authToken") or headers.get("authorization", "").strip():
        return True, "no cookie auth or bearer authorization present"

    sec_fetch_site = headers.get("sec-fetch-site", "").strip().lower()
    if sec_fetch_site and sec_fetch_site not in _ALLOWED_FETCH_SITES:
        return False, f"disallowed Sec-Fetch-Site: {sec_fetch_site}"

    allowed_origins = get_allowed_csrf_origins(headers, client_host)

    if "origin" in headers:
        raw_origin = headers.get("origin", "").strip()
        if not raw_origin or raw_origin.lower() == "null":
            return False, "missing or null Origin header"
        origin = normalize_origin(raw_origin)
        if origin is None or origin not in allowed_origins:
            return False, "disallowed Origin header"
        return True, "allowed Origin header"

    if "referer" in headers:
        referer_origin = normalize_origin(headers.get("referer", ""))
        if referer_origin is None or referer_origin not in allowed_origins:
            return False, "disallowed Referer header"
        return True, "allowed Referer header"

    if env_settings.production and sec_fetch_site != "same-origin":
        return False, "missing Origin and Referer in production"

    return True, "missing Origin and Referer allowed outside production"


class SecurityHeadersMiddleware:
    """Pure ASGI middleware that adds default security headers if missing."""

    def __init__(self, app: ASGIApp) -> None:
        """Initialize middleware with the wrapped ASGI application."""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Attach missing security headers to HTTP responses."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path_obj = scope.get("path", "")
        path = path_obj if isinstance(path_obj, str) else ""
        skip_csp = not env_settings.production and path in _DEV_DOCS_PATHS

        async def send_with_security_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    if skip_csp and name == "Content-Security-Policy":
                        continue
                    if name not in headers:
                        headers[name] = value
            await send(message)

        await self.app(scope, receive, send_with_security_headers)


class CSRFProtectionMiddleware:
    """Pure ASGI middleware enforcing origin/referer CSRF checks for cookie auth."""

    def __init__(self, app: ASGIApp) -> None:
        """Initialize middleware with the wrapped ASGI application."""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Reject cross-site state-changing cookie-authenticated HTTP requests."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method_obj = scope.get("method", "")
        method = method_obj if isinstance(method_obj, str) else ""
        headers = Headers(scope=scope)
        cookies = Request(scope).cookies
        client = scope.get("client")
        client_host = client[0] if isinstance(client, tuple) and client else None

        allowed, reason = is_csrf_request_allowed(method, headers, cookies, client_host)
        if not allowed:
            logger.warning(
                "Blocked request by CSRF middleware: method=%s path=%s reason=%s",
                method,
                scope.get("path", ""),
                reason,
            )
            response = JSONResponse(
                status_code=403,
                content={"detail": "CSRF validation failed"},
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)
