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
from app.core.logging import get_logger
from app.core.passkeys import (
    build_authentication_options,
    build_registration_options,
    check_passkey_options_rate_limit,
    consume_challenge,
    default_passkey_name,
    encode_base64url,
    extract_transports_from_credential,
    resolve_webauthn_origins,
    resolve_webauthn_rp_id,
    verify_authentication,
    verify_registration,
)
from app.crud.passkeys import (
    create_passkey,
    delete_passkey,
    ensure_webauthn_user_id,
    get_passkey_by_id,
    has_passkeys,
    list_passkeys,
    record_passkey_usage,
    rename_passkey,
    to_passkey_summary,
)
from app.schemas.auth import Token
from app.schemas.passkeys import (
    PasskeyDeleteResponse,
    PasskeyListResponse,
    PasskeyLoginVerifyRequest,
    PasskeyOptionsResponse,
    PasskeyRegisterVerifyRequest,
    PasskeyRenameRequest,
    PasskeySummary,
)

logger = get_logger(__name__)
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


@router.get("/auth/passkeys", response_model=PasskeyListResponse)
def get_passkeys(
    request: Request,
    _: str | None = Depends(protected_route),
    db: Session = Depends(get_db),
) -> PasskeyListResponse:
    """List registered passkeys along with server RP ID and user handle."""
    auth_creds = _get_auth_credentials(db)
    rp_id = resolve_webauthn_rp_id(request)
    user_id = ensure_webauthn_user_id(db)
    passkeys = [to_passkey_summary(pk) for pk in list_passkeys(db)]
    return PasskeyListResponse(
        rp_id=rp_id,
        user_id=user_id,
        username=auth_creds.get("username"),
        passkeys=passkeys,
    )


@router.post("/auth/passkeys/register/options", response_model=PasskeyOptionsResponse)
def create_passkey_registration_options(
    request: Request,
    _: str | None = Depends(protected_route),
    db: Session = Depends(get_db),
) -> PasskeyOptionsResponse:
    """Generate WebAuthn creation options for registering a new passkey."""
    auth_creds = _get_auth_credentials(db)
    username = auth_creds.get("username")
    if not username or not auth_creds.get("password_hash"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Configure a username and password before registering passkeys.",
        )

    rp_id = resolve_webauthn_rp_id(request)
    user_id = ensure_webauthn_user_id(db)
    existing = list_passkeys(db)
    challenge_id, options = build_registration_options(
        rp_id=rp_id,
        user_id_b64url=user_id,
        username=username,
        existing_passkeys=existing,
    )
    return PasskeyOptionsResponse(challenge_id=challenge_id, options=options)


@router.post("/auth/passkeys/register/verify", response_model=PasskeySummary)
def verify_passkey_registration(
    request: Request,
    body: PasskeyRegisterVerifyRequest,
    _: str | None = Depends(protected_route),
    db: Session = Depends(get_db),
) -> PasskeySummary:
    """Verify a client attestation response and store the new passkey."""
    auth_creds = _get_auth_credentials(db)
    if not auth_creds.get("username") or not auth_creds.get("password_hash"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Configure a username and password before registering passkeys.",
        )

    pending = consume_challenge(body.challenge_id, expected_kind="registration")
    if pending is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Passkey registration challenge expired or invalid. Please try again.",
        )

    expected_origins = resolve_webauthn_origins(request)
    try:
        verified = verify_registration(
            credential_payload=body.credential,
            pending=pending,
            expected_origins=expected_origins,
        )
    except Exception as exc:
        logger.warning("Passkey registration verification failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Passkey registration verification failed.",
        )

    credential_id = encode_base64url(verified.credential_id)
    if get_passkey_by_id(db, credential_id) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This passkey is already registered.",
        )

    custom_name = (body.name or "").strip()
    passkey_name = custom_name or default_passkey_name(verified.aaguid)
    transports = extract_transports_from_credential(body.credential)
    passkey = create_passkey(
        db,
        credential_id=credential_id,
        public_key=verified.credential_public_key,
        sign_count=verified.sign_count,
        aaguid=verified.aaguid,
        name=passkey_name,
        transports=transports,
        device_type=verified.credential_device_type.value,
        backed_up=verified.credential_backed_up,
    )
    return to_passkey_summary(passkey)


@router.patch("/auth/passkeys/{credential_id}", response_model=PasskeySummary)
def update_passkey_name(
    credential_id: str,
    body: PasskeyRenameRequest,
    _: str | None = Depends(protected_route),
    db: Session = Depends(get_db),
) -> PasskeySummary:
    """Rename a registered passkey."""
    cleaned_name = body.name.strip()
    if not cleaned_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Passkey name cannot be empty.",
        )
    updated = rename_passkey(db, credential_id, cleaned_name)
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Passkey not found.",
        )
    return to_passkey_summary(updated)


@router.delete("/auth/passkeys/{credential_id}", response_model=PasskeyDeleteResponse)
def remove_passkey(
    credential_id: str,
    _: str | None = Depends(protected_route),
    db: Session = Depends(get_db),
) -> PasskeyDeleteResponse:
    """Delete a registered passkey."""
    deleted = delete_passkey(db, credential_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Passkey not found.",
        )
    return PasskeyDeleteResponse(deleted=True)


@router.post("/auth/passkeys/login/options", response_model=PasskeyOptionsResponse)
def create_passkey_login_options(
    request: Request,
    db: Session = Depends(get_db),
) -> PasskeyOptionsResponse:
    """Generate discoverable WebAuthn request options for passkey sign-in."""
    client_ip = get_client_ip(request)
    check_login_rate_limit(client_ip)
    check_passkey_options_rate_limit(client_ip)

    auth_creds = _get_auth_credentials(db)
    if not auth_creds.get("username") or not auth_creds.get("password_hash"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication is not configured on the server",
        )

    if not has_passkeys(db):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No passkeys are registered on this server.",
        )

    rp_id = resolve_webauthn_rp_id(request)
    challenge_id, options = build_authentication_options(rp_id=rp_id)
    return PasskeyOptionsResponse(challenge_id=challenge_id, options=options)


@router.post("/auth/passkeys/login/verify", response_model=Token)
def verify_passkey_login(
    request: Request,
    response: Response,
    body: PasskeyLoginVerifyRequest,
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Verify a passkey assertion and issue an access token and auth cookie."""
    client_ip = get_client_ip(request)
    check_login_rate_limit(client_ip)

    auth_creds = _get_auth_credentials(db)
    username = auth_creds.get("username")
    if not username or not auth_creds.get("password_hash"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication is not configured on the server",
        )

    pending = consume_challenge(body.challenge_id, expected_kind="authentication")
    if pending is None:
        record_failed_login(client_ip)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Passkey sign-in challenge expired or invalid. Please try again.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    credential_id = body.credential.get("id")
    if not isinstance(credential_id, str) or not credential_id.strip():
        record_failed_login(client_ip)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid passkey credential payload.",
        )

    passkey = get_passkey_by_id(db, credential_id)
    if passkey is None:
        record_failed_login(client_ip)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Passkey not recognized.",
        )

    expected_origins = resolve_webauthn_origins(request)
    try:
        verified = verify_authentication(
            credential_payload=body.credential,
            passkey=passkey,
            pending=pending,
            expected_origins=expected_origins,
        )
    except Exception as exc:
        logger.warning("Passkey authentication verification failed: %s", exc)
        record_failed_login(client_ip)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Passkey verification failed.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    record_passkey_usage(
        db,
        passkey,
        new_sign_count=verified.new_sign_count,
        backed_up=verified.credential_backed_up,
        device_type=verified.credential_device_type.value,
    )
    clear_failed_logins(client_ip)

    access_token_expires = get_session_duration(body.remember_me)
    try:
        access_token = create_access_token(
            data={"sub": username, "rem": body.remember_me},
            expires_delta=access_token_expires,
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e),
        )

    set_auth_cookie(response, access_token, int(access_token_expires.total_seconds()))

    return {"access_token": access_token, "token_type": "bearer"}
