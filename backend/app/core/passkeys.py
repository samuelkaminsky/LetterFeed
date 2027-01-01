"""WebAuthn / Passkey challenge management, origin/RP resolution, and verification."""

import base64
import json
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Final, Literal
from urllib.parse import urlsplit

import webauthn
from fastapi import Request
from webauthn.authentication.verify_authentication_response import (
    VerifiedAuthentication,
)
from webauthn.helpers import options_to_json
from webauthn.helpers.cose import COSEAlgorithmIdentifier
from webauthn.helpers.structs import (
    AttestationConveyancePreference,
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)
from webauthn.registration.verify_registration_response import VerifiedRegistration

from app.core.config import settings as env_settings
from app.core.security import _is_trusted_proxy, normalize_origin
from app.models.passkeys import Passkey

ZERO_AAGUID: Final[str] = "00000000-0000-0000-0000-000000000000"

# UX-only provider hints from well-known AAGUIDs; never used for security decisions.
KNOWN_AAGUID_PROVIDERS: Final[dict[str, str]] = {
    "fbfc3007-154e-4ecc-8c0b-6e020557d7bd": "iCloud Keychain",
    "dd4ec289-e01d-41c9-bb89-70fa845d4bf2": "iCloud Keychain (Managed)",
    "ea9b8d66-4d01-1d21-3ce4-b6b48cb575d4": "Google Password Manager",
    "bada5566-a7aa-401f-bd96-45619a55120d": "1Password",
    "d548826e-79b4-db40-a3d8-11116f7e8349": "Bitwarden",
    "531126d6-e717-415c-9320-3d9aa6981239": "Dashlane",
    "adce0002-35bc-c60a-648b-0b25f1f05503": "Chrome on Mac",
    "08987058-cadc-4b81-b6e1-30de50dcbe96": "Windows Hello",
    "9ddd1817-af5a-4672-a2b9-3e3dd95000a9": "Windows Hello",
    "6028b017-b1d4-4c02-b4b3-afcdafc96bb2": "Windows Hello",
    "2fc0579f-8113-47ea-b116-bb5a8db9202a": "YubiKey 5 Series",
    "ee882879-721c-4913-9775-3dfcce97072a": "YubiKey 5 Series",
    "cb69481e-8ff7-4039-93ec-0a2729a154a8": "YubiKey 5 Series",
    "f8a011f3-8c0a-4d15-8006-17111f9edc7d": "YubiKey 5 Series",
    "b93fd961-f2e6-462f-b122-82002247de78": "YubiKey Bio",
    "d548826e-79b4-db40-a3d8-11116f7e8348": "Proton Pass",
    "53414d53-554e-4700-0000-000000000000": "Samsung Pass",
    "f3809540-7f14-49c1-a8b3-8f813b225541": "KeePassXC",
    "22210f4c-57b3-4027-aa59-277c258e9b51": "Enpass",
    "b5397666-4885-aa6b-cebf-e52262a439a2": "Chromium Browser",
}

# Keep options generation and verification allowlists strictly in sync.
SUPPORTED_PUB_KEY_ALGS: Final[list[COSEAlgorithmIdentifier]] = [
    COSEAlgorithmIdentifier.ECDSA_SHA_384,
    COSEAlgorithmIdentifier.EDDSA,
    COSEAlgorithmIdentifier.ECDSA_SHA_256,
    COSEAlgorithmIdentifier.RSASSA_PKCS1_v1_5_SHA_256,
]

_VALID_TRANSPORTS: Final[dict[str, AuthenticatorTransport]] = {
    t.value: t for t in AuthenticatorTransport
}

_CHALLENGE_TTL_SECONDS: Final[float] = 300.0
_MAX_REGISTRATION_CHALLENGES: Final[int] = 128
_MAX_AUTHENTICATION_CHALLENGES: Final[int] = 512
_OPTIONS_RATE_LIMIT_MAX_REQUESTS: Final[int] = 30
_OPTIONS_RATE_LIMIT_WINDOW_SECONDS: Final[float] = 300.0
_OPTIONS_RATE_LIMIT_MAX_IPS: Final[int] = 1024

ChallengeKind = Literal["registration", "authentication"]


@dataclass(frozen=True)
class PendingWebAuthnChallenge:
    """In-memory single-use WebAuthn challenge bound to RP ID and UV setting."""

    challenge: bytes
    kind: ChallengeKind
    rp_id: str
    user_verification: str
    expires_at: float


_challenge_lock = threading.Lock()
_pending_registration_challenges: OrderedDict[str, PendingWebAuthnChallenge] = (
    OrderedDict()
)
_pending_authentication_challenges: OrderedDict[str, PendingWebAuthnChallenge] = (
    OrderedDict()
)
_options_rate_lock = threading.Lock()
_options_rate_requests: OrderedDict[str, list[float]] = OrderedDict()


def _store_for_kind(
    kind: ChallengeKind,
) -> tuple[OrderedDict[str, PendingWebAuthnChallenge], int]:
    """Return the bounded challenge store and max capacity for a challenge kind."""
    if kind == "registration":
        return _pending_registration_challenges, _MAX_REGISTRATION_CHALLENGES
    return _pending_authentication_challenges, _MAX_AUTHENTICATION_CHALLENGES


def encode_base64url(data: bytes) -> str:
    """Encode bytes as an unpadded Base64URL ASCII string."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def decode_base64url(value: str) -> bytes:
    """Decode an unpadded or padded Base64URL string into bytes."""
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(f"{value}{padding}")


def resolve_provider_name(aaguid: str) -> str | None:
    """Return a UX-only provider name for a non-zero known AAGUID, or None."""
    normalized = aaguid.strip().lower()
    if not normalized or normalized == ZERO_AAGUID:
        return None
    return KNOWN_AAGUID_PROVIDERS.get(normalized)


def default_passkey_name(aaguid: str) -> str:
    """Return a human-friendly default label for a newly registered passkey."""
    return resolve_provider_name(aaguid) or "Passkey"


def parse_transports(raw: str | None) -> list[str]:
    """Parse JSON-serialized transport names into a sanitized list."""
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [
        item for item in parsed if isinstance(item, str) and item in _VALID_TRANSPORTS
    ]


def serialize_transports(transports: list[str] | None) -> str | None:
    """Serialize valid authenticator transport names as JSON."""
    if not transports:
        return None
    cleaned = [t for t in transports if t in _VALID_TRANSPORTS]
    if not cleaned:
        return None
    return json.dumps(cleaned)


def extract_transports_from_credential(
    credential_payload: dict[str, object],
) -> list[str]:
    """Extract valid transport names from a client WebAuthn credential JSON payload."""
    response_obj = credential_payload.get("response")
    if not isinstance(response_obj, dict):
        return []
    raw_transports = response_obj.get("transports")
    if not isinstance(raw_transports, list):
        return []
    return [t for t in raw_transports if isinstance(t, str) and t in _VALID_TRANSPORTS]


def _hostname_from_origin(origin: str) -> str | None:
    """Extract a lowercased hostname from a normalized HTTP(S) origin."""
    parsed = urlsplit(origin)
    if not parsed.hostname:
        return None
    return parsed.hostname.lower()


def resolve_webauthn_origins(request: Request) -> list[str]:
    """Compute allowed WebAuthn origins for the current request and environment."""
    origins: list[str] = []
    seen: set[str] = set()

    def _add(candidate: str | None) -> None:
        if not candidate:
            return
        normalized = normalize_origin(candidate)
        if normalized and normalized not in seen:
            seen.add(normalized)
            origins.append(normalized)

    for configured in env_settings.webauthn_origins_list:
        _add(configured)

    # In development without explicit WEBAUTHN_ORIGINS, allow any localhost/127.0.0.1
    # port from the incoming Origin header so custom dev ports work seamlessly.
    if not env_settings.production and not env_settings.webauthn_origins.strip():
        request_origin = normalize_origin(request.headers.get("origin", ""))
        if request_origin:
            hostname = _hostname_from_origin(request_origin)
            if hostname in {"localhost", "127.0.0.1"}:
                _add(request_origin)

    return origins


def resolve_webauthn_rp_id(request: Request) -> str:
    """Determine the WebAuthn Relying Party ID (domain) for the request."""
    if env_settings.webauthn_rp_id and env_settings.webauthn_rp_id.strip():
        return env_settings.webauthn_rp_id.strip().lower()

    allowed_origins = resolve_webauthn_origins(request)

    request_origin = normalize_origin(request.headers.get("origin", ""))
    if request_origin and request_origin in allowed_origins:
        hostname = _hostname_from_origin(request_origin)
        if hostname:
            return hostname

    if env_settings.webauthn_origins.strip() or env_settings.cors_origins.strip():
        for origin in allowed_origins:
            hostname = _hostname_from_origin(origin)
            if hostname:
                return hostname

    client_host = request.client.host if request.client else None
    if _is_trusted_proxy(client_host):
        forwarded_host = (
            request.headers.get("x-forwarded-host", "").split(",", 1)[0].strip()
        )
        if forwarded_host:
            normalized = normalize_origin(f"https://{forwarded_host}")
            if normalized:
                hostname = _hostname_from_origin(normalized)
                if hostname:
                    return hostname

    host_header = request.headers.get("host", "").strip()
    if host_header:
        normalized = normalize_origin(f"http://{host_header}")
        if normalized:
            hostname = _hostname_from_origin(normalized)
            if hostname:
                return hostname

    return "localhost"


def _prune_expired_challenges(
    store: OrderedDict[str, PendingWebAuthnChallenge], now: float
) -> None:
    """Remove expired entries from a pending challenge store (caller holds lock)."""
    expired_keys = [key for key, item in store.items() if item.expires_at <= now]
    for key in expired_keys:
        store.pop(key, None)


def check_passkey_options_rate_limit(client_ip: str) -> None:
    """Enforce a per-IP request cap on public passkey login options generation."""
    from fastapi import HTTPException, status

    now = time.monotonic()
    cutoff = now - _OPTIONS_RATE_LIMIT_WINDOW_SECONDS
    with _options_rate_lock:
        recent = [ts for ts in _options_rate_requests.get(client_ip, []) if ts > cutoff]
        if len(recent) >= _OPTIONS_RATE_LIMIT_MAX_REQUESTS:
            retry_after = max(
                1, int(recent[0] + _OPTIONS_RATE_LIMIT_WINDOW_SECONDS - now) + 1
            )
            _options_rate_requests[client_ip] = recent
            _options_rate_requests.move_to_end(client_ip)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many passkey sign-in requests. Please try again later.",
                headers={"Retry-After": str(retry_after)},
            )
        recent.append(now)
        _options_rate_requests[client_ip] = recent
        _options_rate_requests.move_to_end(client_ip)
        while len(_options_rate_requests) > _OPTIONS_RATE_LIMIT_MAX_IPS:
            _options_rate_requests.popitem(last=False)


def issue_challenge(
    kind: ChallengeKind,
    rp_id: str,
    user_verification: str = UserVerificationRequirement.PREFERRED.value,
) -> tuple[str, bytes]:
    """Create and store a single-use cryptographic challenge with a bounded TTL."""
    challenge_id = secrets.token_urlsafe(24)
    challenge_bytes = secrets.token_bytes(32)
    now = time.monotonic()
    record = PendingWebAuthnChallenge(
        challenge=challenge_bytes,
        kind=kind,
        rp_id=rp_id,
        user_verification=user_verification,
        expires_at=now + _CHALLENGE_TTL_SECONDS,
    )
    store, max_entries = _store_for_kind(kind)
    with _challenge_lock:
        _prune_expired_challenges(store, now)
        store[challenge_id] = record
        store.move_to_end(challenge_id)
        while len(store) > max_entries:
            store.popitem(last=False)
    return challenge_id, challenge_bytes


def consume_challenge(
    challenge_id: str, expected_kind: ChallengeKind
) -> PendingWebAuthnChallenge | None:
    """Atomically pop and return a valid, unexpired pending challenge, or None."""
    now = time.monotonic()
    store, _ = _store_for_kind(expected_kind)
    with _challenge_lock:
        _prune_expired_challenges(store, now)
        record = store.pop(challenge_id, None)
    if record is None or record.kind != expected_kind or record.expires_at <= now:
        return None
    return record


def clear_webauthn_challenges() -> None:
    """Clear all in-memory WebAuthn challenges and options rate limits."""
    with _challenge_lock:
        _pending_registration_challenges.clear()
        _pending_authentication_challenges.clear()
    with _options_rate_lock:
        _options_rate_requests.clear()


def build_registration_options(
    *,
    rp_id: str,
    user_id_b64url: str,
    username: str,
    existing_passkeys: list[Passkey],
) -> tuple[str, dict[str, object]]:
    """Generate WebAuthn creation options and persist a single-use registration challenge."""
    challenge_id, challenge_bytes = issue_challenge(
        kind="registration",
        rp_id=rp_id,
        user_verification=UserVerificationRequirement.PREFERRED.value,
    )
    exclude_credentials = [
        PublicKeyCredentialDescriptor(
            id=decode_base64url(pk.id),
            transports=[
                _VALID_TRANSPORTS[t]
                for t in parse_transports(pk.transports)
                if t in _VALID_TRANSPORTS
            ]
            or None,
        )
        for pk in existing_passkeys
    ]
    options = webauthn.generate_registration_options(
        rp_id=rp_id,
        rp_name=env_settings.webauthn_rp_name,
        user_id=decode_base64url(user_id_b64url),
        user_name=username,
        user_display_name=username,
        challenge=challenge_bytes,
        attestation=AttestationConveyancePreference.NONE,
        exclude_credentials=exclude_credentials,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            require_resident_key=True,
            user_verification=UserVerificationRequirement.PREFERRED,
        ),
        supported_pub_key_algs=SUPPORTED_PUB_KEY_ALGS,
    )
    options_dict: dict[str, object] = json.loads(options_to_json(options))
    return challenge_id, options_dict


def verify_registration(
    *,
    credential_payload: dict[str, object],
    pending: PendingWebAuthnChallenge,
    expected_origins: list[str],
) -> VerifiedRegistration:
    """Verify a client WebAuthn registration response against the issued challenge."""
    return webauthn.verify_registration_response(
        credential=json.dumps(credential_payload),
        expected_challenge=pending.challenge,
        expected_rp_id=pending.rp_id,
        expected_origin=expected_origins,
        require_user_presence=True,
        require_user_verification=(
            pending.user_verification == UserVerificationRequirement.REQUIRED.value
        ),
        supported_pub_key_algs=SUPPORTED_PUB_KEY_ALGS,
    )


def build_authentication_options(*, rp_id: str) -> tuple[str, dict[str, object]]:
    """Generate discoverable WebAuthn request options and persist a login challenge."""
    challenge_id, challenge_bytes = issue_challenge(
        kind="authentication",
        rp_id=rp_id,
        user_verification=UserVerificationRequirement.PREFERRED.value,
    )
    options = webauthn.generate_authentication_options(
        rp_id=rp_id,
        challenge=challenge_bytes,
        allow_credentials=[],
        user_verification=UserVerificationRequirement.PREFERRED,
    )
    options_dict: dict[str, object] = json.loads(options_to_json(options))
    return challenge_id, options_dict


def verify_authentication(
    *,
    credential_payload: dict[str, object],
    passkey: Passkey,
    pending: PendingWebAuthnChallenge,
    expected_origins: list[str],
) -> VerifiedAuthentication:
    """Verify a client WebAuthn authentication assertion against a stored passkey."""
    return webauthn.verify_authentication_response(
        credential=json.dumps(credential_payload),
        expected_challenge=pending.challenge,
        expected_rp_id=pending.rp_id,
        expected_origin=expected_origins,
        credential_public_key=passkey.public_key,
        credential_current_sign_count=passkey.sign_count,
        require_user_verification=(
            pending.user_verification == UserVerificationRequirement.REQUIRED.value
        ),
    )
