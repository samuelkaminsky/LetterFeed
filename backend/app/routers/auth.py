import secrets

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session

from app.core.auth import (
    _decode_verified_payload,
    _get_auth_credentials,
    check_login_rate_limit,
    clear_failed_logins,
    create_access_token,
    get_auth_status,
    get_client_ip,
    get_session_duration,
    oauth2_scheme,
    protected_route,
    record_failed_login,
    set_auth_cookie,
)
from app.core.config import settings
from app.core.database import get_db
from app.core.hashing import verify_password
from app.schemas.auth import Token

router = APIRouter()


@router.get("/auth/status")
def auth_status(
    request: Request,
    token: str | None = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
) -> dict[str, bool]:
    """Check if authentication is enabled and whether the request is authenticated."""
    return get_auth_status(request, token, db)


@router.post("/auth/login", response_model=Token)
def login_for_access_token(
    request: Request,
    response: Response,
    form_data: OAuth2PasswordRequestForm = Depends(),
    remember_me: bool = Form(default=False),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Verify username and password and return an access token."""
    client_ip = get_client_ip(request)
    check_login_rate_limit(client_ip)

    auth_creds = _get_auth_credentials(db)
    if not auth_creds.get("username") or not auth_creds.get("password_hash"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication is not configured on the server",
        )

    correct_username = secrets.compare_digest(
        form_data.username, auth_creds["username"]
    )
    correct_password = verify_password(form_data.password, auth_creds["password_hash"])

    if not (correct_username and correct_password):
        record_failed_login(client_ip)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    clear_failed_logins(client_ip)

    access_token_expires = get_session_duration(remember_me)
    try:
        access_token = create_access_token(
            data={"sub": form_data.username, "rem": remember_me},
            expires_delta=access_token_expires,
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )

    set_auth_cookie(response, access_token, int(access_token_expires.total_seconds()))

    return {"access_token": access_token, "token_type": "bearer"}


@router.post("/auth/refresh", response_model=Token)
def refresh_access_token(
    request: Request,
    response: Response,
    token: str | None = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Issue a fresh access token and cookie from a valid cookie or Bearer token."""
    auth_creds = _get_auth_credentials(db)
    if not auth_creds.get("username") or not auth_creds.get("password_hash"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication is not configured on the server",
            headers={"WWW-Authenticate": "Bearer"},
        )

    effective_token = token if token is not None else request.cookies.get("authToken")
    if effective_token is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not (settings.secret_key or "").strip():
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="SECRET_KEY is not configured on the server.",
        )

    payload = _decode_verified_payload(effective_token, auth_creds)
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )

    username = payload.get("sub")
    if not isinstance(username, str) or not username:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )

    remember_me = bool(payload.get("rem", False))
    access_token_expires = get_session_duration(remember_me)
    try:
        access_token = create_access_token(
            data={"sub": username, "rem": remember_me},
            expires_delta=access_token_expires,
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )

    set_auth_cookie(response, access_token, int(access_token_expires.total_seconds()))

    return {"access_token": access_token, "token_type": "bearer"}


@router.post("/auth/logout")
def logout(response: Response):
    """Clear the authToken cookie."""
    response.delete_cookie(
        key="authToken",
        path="/",
        httponly=True,
        secure=settings.production,
        samesite="lax",
    )
    return {"message": "Successfully logged out"}


@router.get("/auth/verify")
def verify_auth(username: str | None = Depends(protected_route)):
    """Verify if the user is authenticated."""
    return {"authenticated": True, "username": username}
