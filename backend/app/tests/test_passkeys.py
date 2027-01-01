"""End-to-end cryptographic and API tests for WebAuthn passkeys."""

import hashlib
import json
import secrets
import struct
import uuid
from unittest.mock import patch

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.passkeys import (
    _pending_authentication_challenges,
    _pending_registration_challenges,
    encode_base64url,
)
from app.crud.passkeys import ensure_webauthn_user_id
from app.crud.settings import create_or_update_settings
from app.models.settings import Settings as SettingsModel
from app.schemas.settings import SettingsCreate

TEST_ORIGIN = "http://localhost:3000"
TEST_RP_ID = "localhost"
ICLOUD_AAGUID = "fbfc3007-154e-4ecc-8c0b-6e020557d7bd"


def _enable_auth(db_session: Session, client: TestClient) -> dict[str, str]:
    """Configure admin credentials and return Bearer Authorization headers."""
    create_or_update_settings(
        db_session,
        SettingsCreate(
            imap_server="imap.example.com",
            imap_username="user@example.com",
            imap_password="secret",
            auth_username="admin",
            auth_password="password123",
        ),
    )
    res = client.post(
        "/auth/login",
        data={"username": "admin", "password": "password123"},
    )
    assert res.status_code == 200
    token = res.json()["access_token"]
    client.cookies.clear()
    return {"Authorization": f"Bearer {token}", "Origin": TEST_ORIGIN}


def _cose_es256_public_key(private_key: ec.EllipticCurvePrivateKey) -> bytes:
    """Encode an EC P-256 public key as a COSE_Key CBOR map."""
    numbers = private_key.public_key().public_numbers()
    cose_key = {
        1: 2,  # kty: EC2
        3: -7,  # alg: ES256
        -1: 1,  # crv: P-256
        -2: numbers.x.to_bytes(32, "big"),
        -3: numbers.y.to_bytes(32, "big"),
    }
    return cbor2.dumps(cose_key)


def _make_registration_credential(
    *,
    challenge_b64url: str,
    rp_id: str = TEST_RP_ID,
    origin: str = TEST_ORIGIN,
    aaguid_str: str = ICLOUD_AAGUID,
    sign_count: int = 0,
    transports: list[str] | None = None,
    flags: int = 0x41 | 0x04 | 0x18,  # UP | UV | BE | BS | AT
) -> tuple[dict[str, object], ec.EllipticCurvePrivateKey, bytes]:
    """Construct a cryptographically valid WebAuthn registration response payload."""
    private_key = ec.generate_private_key(ec.SECP256R1())
    credential_id = secrets.token_bytes(32)
    cose_pub_key = _cose_es256_public_key(private_key)

    rp_id_hash = hashlib.sha256(rp_id.encode("utf-8")).digest()
    aaguid_bytes = uuid.UUID(aaguid_str).bytes
    attested_cred_data = (
        aaguid_bytes
        + struct.pack("!H", len(credential_id))
        + credential_id
        + cose_pub_key
    )
    auth_data = (
        rp_id_hash + bytes([flags]) + struct.pack("!I", sign_count) + attested_cred_data
    )
    attestation_object = cbor2.dumps(
        {"fmt": "none", "attStmt": {}, "authData": auth_data}
    )
    client_data_json = json.dumps(
        {
            "type": "webauthn.create",
            "challenge": challenge_b64url,
            "origin": origin,
            "crossOrigin": False,
        }
    ).encode("utf-8")

    cred_id_b64 = encode_base64url(credential_id)
    payload: dict[str, object] = {
        "id": cred_id_b64,
        "rawId": cred_id_b64,
        "type": "public-key",
        "response": {
            "clientDataJSON": encode_base64url(client_data_json),
            "attestationObject": encode_base64url(attestation_object),
            "transports": transports
            if transports is not None
            else ["internal", "hybrid"],
        },
        "clientExtensionResults": {},
    }
    return payload, private_key, credential_id


def _make_authentication_credential(
    *,
    challenge_b64url: str,
    private_key: ec.EllipticCurvePrivateKey,
    credential_id: bytes,
    rp_id: str = TEST_RP_ID,
    origin: str = TEST_ORIGIN,
    sign_count: int = 1,
    flags: int = 0x01 | 0x04 | 0x18,  # UP | UV | BE | BS
    tamper_signature: bool = False,
) -> dict[str, object]:
    """Construct a cryptographically valid WebAuthn authentication assertion payload."""
    rp_id_hash = hashlib.sha256(rp_id.encode("utf-8")).digest()
    auth_data = rp_id_hash + bytes([flags]) + struct.pack("!I", sign_count)
    client_data_json = json.dumps(
        {
            "type": "webauthn.get",
            "challenge": challenge_b64url,
            "origin": origin,
            "crossOrigin": False,
        }
    ).encode("utf-8")
    client_data_hash = hashlib.sha256(client_data_json).digest()
    signature = private_key.sign(
        auth_data + client_data_hash, ec.ECDSA(hashes.SHA256())
    )
    if tamper_signature:
        signature = bytes([signature[0] ^ 0xFF]) + signature[1:]

    cred_id_b64 = encode_base64url(credential_id)
    return {
        "id": cred_id_b64,
        "rawId": cred_id_b64,
        "type": "public-key",
        "response": {
            "clientDataJSON": encode_base64url(client_data_json),
            "authenticatorData": encode_base64url(auth_data),
            "signature": encode_base64url(signature),
        },
        "clientExtensionResults": {},
    }


def _register_passkey(
    client: TestClient,
    headers: dict[str, str],
    *,
    name: str | None = None,
    aaguid_str: str = ICLOUD_AAGUID,
) -> tuple[dict[str, object], ec.EllipticCurvePrivateKey, bytes]:
    """Run the full registration options + verify flow and return summary + key."""
    opts_res = client.post("/auth/passkeys/register/options", headers=headers)
    assert opts_res.status_code == 200
    opts_body = opts_res.json()
    challenge_id = opts_body["challenge_id"]
    challenge = opts_body["options"]["challenge"]

    cred_payload, private_key, credential_id = _make_registration_credential(
        challenge_b64url=challenge,
        aaguid_str=aaguid_str,
    )
    verify_body: dict[str, object] = {
        "challenge_id": challenge_id,
        "credential": cred_payload,
    }
    if name is not None:
        verify_body["name"] = name
    verify_res = client.post(
        "/auth/passkeys/register/verify",
        json=verify_body,
        headers=headers,
    )
    assert verify_res.status_code == 200
    return verify_res.json(), private_key, credential_id


def test_passkey_full_registration_login_and_management_lifecycle(
    client: TestClient, db_session: Session
):
    """End-to-end test: register passkey, authenticate with it, rename, and delete."""
    headers = _enable_auth(db_session, client)

    # Initially no passkeys registered
    status_res = client.get("/auth/status")
    assert status_res.status_code == 200
    assert status_res.json()["passkeys_enabled"] is False

    # Register a passkey without custom name -> defaults to AAGUID provider name
    summary, private_key, credential_id = _register_passkey(client, headers)
    cred_id_b64 = encode_base64url(credential_id)
    assert summary["id"] == cred_id_b64
    assert summary["name"] == "iCloud Keychain"
    assert summary["provider_name"] == "iCloud Keychain"
    assert summary["transports"] == ["internal", "hybrid"]
    assert summary["backed_up"] is True
    assert summary["last_used_at"] is None

    # /auth/status now reports passkeys_enabled=True
    assert client.get("/auth/status").json()["passkeys_enabled"] is True

    # Subsequent registration options exclude already-registered credentials
    next_opts = client.post("/auth/passkeys/register/options", headers=headers).json()
    excluded_ids = [c["id"] for c in next_opts["options"]["excludeCredentials"]]
    assert cred_id_b64 in excluded_ids

    # List passkeys returns valid unpadded Base64URL user_id and rp_id
    list_res = client.get("/auth/passkeys", headers=headers)
    assert list_res.status_code == 200
    list_body = list_res.json()
    assert list_body["rp_id"] == TEST_RP_ID
    assert "=" not in list_body["user_id"]
    assert len(list_body["user_id"]) % 4 != 1
    assert list_body["username"] == "admin"
    assert len(list_body["passkeys"]) == 1

    # Authenticate using the registered passkey with remember_me=True
    login_opts_res = client.post(
        "/auth/passkeys/login/options", headers={"Origin": TEST_ORIGIN}
    )
    assert login_opts_res.status_code == 200
    login_opts = login_opts_res.json()
    assert login_opts["options"]["rpId"] == TEST_RP_ID
    assert login_opts["options"].get("allowCredentials", []) == []

    assertion = _make_authentication_credential(
        challenge_b64url=login_opts["options"]["challenge"],
        private_key=private_key,
        credential_id=credential_id,
        sign_count=5,
    )
    verify_login_res = client.post(
        "/auth/passkeys/login/verify",
        json={
            "challenge_id": login_opts["challenge_id"],
            "credential": assertion,
            "remember_me": True,
        },
        headers={"Origin": TEST_ORIGIN},
    )
    assert verify_login_res.status_code == 200
    login_data = verify_login_res.json()
    assert login_data["token_type"] == "bearer"
    assert "access_token" in login_data
    assert "authToken" in verify_login_res.cookies

    # The issued auth cookie works on protected routes
    verify_res = client.get("/auth/verify")
    assert verify_res.status_code == 200
    assert verify_res.json() == {"authenticated": True, "username": "admin"}

    # last_used_at is populated after authentication
    after_list = client.get("/auth/passkeys", headers=headers).json()
    assert after_list["passkeys"][0]["last_used_at"] is not None

    # Rename passkey
    rename_res = client.patch(
        f"/auth/passkeys/{cred_id_b64}",
        json={"name": "MacBook Touch ID"},
        headers=headers,
    )
    assert rename_res.status_code == 200
    assert rename_res.json()["name"] == "MacBook Touch ID"

    # Empty whitespace rename rejected
    bad_rename = client.patch(
        f"/auth/passkeys/{cred_id_b64}",
        json={"name": "   "},
        headers=headers,
    )
    assert bad_rename.status_code == 400

    # Delete passkey
    del_res = client.delete(f"/auth/passkeys/{cred_id_b64}", headers=headers)
    assert del_res.status_code == 200
    assert del_res.json() == {"deleted": True}
    assert client.get("/auth/status").json()["passkeys_enabled"] is False

    # Deleting again returns 404
    assert (
        client.delete(f"/auth/passkeys/{cred_id_b64}", headers=headers).status_code
        == 404
    )


def test_passkey_unknown_credential_returns_404_for_signal_api(
    client: TestClient, db_session: Session
):
    """Unknown credential ID on login returns explicit HTTP 404 for Signal API sync."""
    headers = _enable_auth(db_session, client)
    _register_passkey(client, headers, name="Known Key")

    login_opts = client.post(
        "/auth/passkeys/login/options", headers={"Origin": TEST_ORIGIN}
    ).json()
    other_key = ec.generate_private_key(ec.SECP256R1())
    unknown_cred = _make_authentication_credential(
        challenge_b64url=login_opts["options"]["challenge"],
        private_key=other_key,
        credential_id=secrets.token_bytes(32),
    )
    res = client.post(
        "/auth/passkeys/login/verify",
        json={"challenge_id": login_opts["challenge_id"], "credential": unknown_cred},
        headers={"Origin": TEST_ORIGIN},
    )
    assert res.status_code == 404


def test_passkey_challenge_replay_and_expiry_rejected(
    client: TestClient, db_session: Session
):
    """Challenges are single-use and rejected when replayed or expired."""
    headers = _enable_auth(db_session, client)
    _, private_key, credential_id = _register_passkey(client, headers, name="My Key")

    # Replay check
    login_opts = client.post(
        "/auth/passkeys/login/options", headers={"Origin": TEST_ORIGIN}
    ).json()
    assertion = _make_authentication_credential(
        challenge_b64url=login_opts["options"]["challenge"],
        private_key=private_key,
        credential_id=credential_id,
        sign_count=1,
    )
    first = client.post(
        "/auth/passkeys/login/verify",
        json={"challenge_id": login_opts["challenge_id"], "credential": assertion},
        headers={"Origin": TEST_ORIGIN},
    )
    assert first.status_code == 200
    replay = client.post(
        "/auth/passkeys/login/verify",
        json={"challenge_id": login_opts["challenge_id"], "credential": assertion},
        headers={"Origin": TEST_ORIGIN},
    )
    assert replay.status_code == 401

    # Expired challenge check
    exp_opts = client.post(
        "/auth/passkeys/login/options", headers={"Origin": TEST_ORIGIN}
    ).json()
    cid = exp_opts["challenge_id"]
    record = _pending_authentication_challenges[cid]
    _pending_authentication_challenges[cid] = type(record)(
        challenge=record.challenge,
        kind=record.kind,
        rp_id=record.rp_id,
        user_verification=record.user_verification,
        expires_at=record.expires_at - 600.0,
    )
    exp_assertion = _make_authentication_credential(
        challenge_b64url=exp_opts["options"]["challenge"],
        private_key=private_key,
        credential_id=credential_id,
        sign_count=2,
    )
    exp_res = client.post(
        "/auth/passkeys/login/verify",
        json={"challenge_id": cid, "credential": exp_assertion},
        headers={"Origin": TEST_ORIGIN},
    )
    assert exp_res.status_code == 401


def test_passkey_tampered_signature_and_wrong_origin_rejected(
    client: TestClient, db_session: Session
):
    """Invalid signatures and mismatched origins are rejected with HTTP 401."""
    headers = _enable_auth(db_session, client)
    _, private_key, credential_id = _register_passkey(client, headers, name="Key")

    # Tampered signature
    opts1 = client.post(
        "/auth/passkeys/login/options", headers={"Origin": TEST_ORIGIN}
    ).json()
    bad_sig = _make_authentication_credential(
        challenge_b64url=opts1["options"]["challenge"],
        private_key=private_key,
        credential_id=credential_id,
        tamper_signature=True,
    )
    res1 = client.post(
        "/auth/passkeys/login/verify",
        json={"challenge_id": opts1["challenge_id"], "credential": bad_sig},
        headers={"Origin": TEST_ORIGIN},
    )
    assert res1.status_code == 401

    # Wrong origin embedded in clientDataJSON
    opts2 = client.post(
        "/auth/passkeys/login/options", headers={"Origin": TEST_ORIGIN}
    ).json()
    wrong_origin = _make_authentication_credential(
        challenge_b64url=opts2["options"]["challenge"],
        private_key=private_key,
        credential_id=credential_id,
        origin="https://evil.example.com",
    )
    res2 = client.post(
        "/auth/passkeys/login/verify",
        json={"challenge_id": opts2["challenge_id"], "credential": wrong_origin},
        headers={"Origin": TEST_ORIGIN},
    )
    assert res2.status_code == 401


def test_passkey_registration_requires_auth_and_configured_credentials(
    client: TestClient, db_session: Session
):
    """Passkey registration requires configured auth and rejects unauthenticated requests."""
    # Auth disabled in dev -> 400
    res = client.post("/auth/passkeys/register/options")
    assert res.status_code == 400

    # Login options when auth disabled -> 401
    assert client.post("/auth/passkeys/login/options").status_code == 401

    # Enable auth -> unauthenticated management calls rejected with 401
    headers = _enable_auth(db_session, client)
    assert client.get("/auth/passkeys").status_code == 401
    assert client.post("/auth/passkeys/register/options").status_code == 401
    assert client.delete("/auth/passkeys/abc").status_code == 401

    # Login options when no passkeys exist -> 404
    assert client.post("/auth/passkeys/login/options").status_code == 404

    # Zero AAGUID falls back to generic "Passkey" name
    summary, _, _ = _register_passkey(
        client,
        headers,
        aaguid_str="00000000-0000-0000-0000-000000000000",
    )
    assert summary["name"] == "Passkey"
    assert summary["provider_name"] is None


def test_passkey_production_rp_id_derived_from_cors_origins(
    client: TestClient, db_session: Session
):
    """Behind a reverse proxy in production, RP ID and origin derive from CORS_ORIGINS."""
    headers = _enable_auth(db_session, client)
    with patch("app.core.passkeys.env_settings") as mock_env:
        mock_env.production = True
        mock_env.webauthn_rp_id = None
        mock_env.webauthn_rp_name = "LetterFeed"
        mock_env.webauthn_origins = ""
        mock_env.cors_origins = "https://letterfeed.samkaminsky.com"
        mock_env.webauthn_origins_list = ["https://letterfeed.samkaminsky.com"]

        # GET /auth/passkeys without Origin header still resolves production RP ID
        res = client.get(
            "/auth/passkeys",
            headers={"Authorization": headers["Authorization"]},
        )
        assert res.status_code == 200
        assert res.json()["rp_id"] == "letterfeed.samkaminsky.com"


def test_passkey_sign_count_zero_allowed_and_rollback_rejected(
    client: TestClient, db_session: Session
):
    """Synced passkeys (0 -> 0) succeed, while sign_count rollback (5 -> 5/4) is rejected."""
    headers = _enable_auth(db_session, client)
    _, private_key, credential_id = _register_passkey(
        client, headers, name="Synced Key"
    )

    # Consecutive sign_count=0 logins (standard for synced passkeys) succeed
    for _ in range(2):
        opts = client.post(
            "/auth/passkeys/login/options", headers={"Origin": TEST_ORIGIN}
        ).json()
        assertion = _make_authentication_credential(
            challenge_b64url=opts["options"]["challenge"],
            private_key=private_key,
            credential_id=credential_id,
            sign_count=0,
        )
        res = client.post(
            "/auth/passkeys/login/verify",
            json={"challenge_id": opts["challenge_id"], "credential": assertion},
            headers={"Origin": TEST_ORIGIN},
        )
        assert res.status_code == 200

    # Advancing sign_count to 5 succeeds
    opts_advance = client.post(
        "/auth/passkeys/login/options", headers={"Origin": TEST_ORIGIN}
    ).json()
    assert (
        client.post(
            "/auth/passkeys/login/verify",
            json={
                "challenge_id": opts_advance["challenge_id"],
                "credential": _make_authentication_credential(
                    challenge_b64url=opts_advance["options"]["challenge"],
                    private_key=private_key,
                    credential_id=credential_id,
                    sign_count=5,
                ),
            },
            headers={"Origin": TEST_ORIGIN},
        ).status_code
        == 200
    )

    # Stale (5) or rolled-back (4) sign_count is rejected with 401
    for bad_count in (5, 4):
        opts_bad = client.post(
            "/auth/passkeys/login/options", headers={"Origin": TEST_ORIGIN}
        ).json()
        res_bad = client.post(
            "/auth/passkeys/login/verify",
            json={
                "challenge_id": opts_bad["challenge_id"],
                "credential": _make_authentication_credential(
                    challenge_b64url=opts_bad["options"]["challenge"],
                    private_key=private_key,
                    credential_id=credential_id,
                    sign_count=bad_count,
                ),
            },
            headers={"Origin": TEST_ORIGIN},
        )
        assert res_bad.status_code == 401


def test_passkey_duplicate_registration_returns_409_and_cross_kind_rejected(
    client: TestClient, db_session: Session
):
    """Duplicate credential ID returns 409 and cross-kind challenge IDs are rejected."""
    headers = _enable_auth(db_session, client)

    opts1 = client.post("/auth/passkeys/register/options", headers=headers).json()
    cred1, private_key, credential_id = _make_registration_credential(
        challenge_b64url=opts1["options"]["challenge"]
    )
    assert (
        client.post(
            "/auth/passkeys/register/verify",
            json={"challenge_id": opts1["challenge_id"], "credential": cred1},
            headers=headers,
        ).status_code
        == 200
    )

    # Re-registering the exact same credential_id against a fresh challenge returns 409
    opts2 = client.post("/auth/passkeys/register/options", headers=headers).json()
    rp_id_hash = hashlib.sha256(TEST_RP_ID.encode("utf-8")).digest()
    cose_pub = _cose_es256_public_key(private_key)
    auth_data = (
        rp_id_hash
        + bytes([0x41 | 0x04])
        + struct.pack("!I", 0)
        + uuid.UUID(ICLOUD_AAGUID).bytes
        + struct.pack("!H", len(credential_id))
        + credential_id
        + cose_pub
    )
    dup_cred = {
        "id": encode_base64url(credential_id),
        "rawId": encode_base64url(credential_id),
        "type": "public-key",
        "response": {
            "clientDataJSON": encode_base64url(
                json.dumps(
                    {
                        "type": "webauthn.create",
                        "challenge": opts2["options"]["challenge"],
                        "origin": TEST_ORIGIN,
                        "crossOrigin": False,
                    }
                ).encode("utf-8")
            ),
            "attestationObject": encode_base64url(
                cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
            ),
        },
        "clientExtensionResults": {},
    }
    dup_res = client.post(
        "/auth/passkeys/register/verify",
        json={"challenge_id": opts2["challenge_id"], "credential": dup_cred},
        headers=headers,
    )
    assert dup_res.status_code == 409

    # Cross-kind misuse: registration challenge submitted to login verify -> 401
    reg_opts = client.post("/auth/passkeys/register/options", headers=headers).json()
    assertion = _make_authentication_credential(
        challenge_b64url=reg_opts["options"]["challenge"],
        private_key=private_key,
        credential_id=credential_id,
        sign_count=1,
    )
    cross_res = client.post(
        "/auth/passkeys/login/verify",
        json={"challenge_id": reg_opts["challenge_id"], "credential": assertion},
        headers={"Origin": TEST_ORIGIN},
    )
    assert cross_res.status_code == 401
    # Registration challenge was untouched in its own separate store
    assert reg_opts["challenge_id"] in _pending_registration_challenges


def test_passkey_login_rate_limiting_and_options_isolation(
    client: TestClient, db_session: Session
):
    """Failed passkey verifications trigger 429 and options requests are bounded per IP."""
    from app.core.passkeys import clear_webauthn_challenges

    headers = _enable_auth(db_session, client)
    _register_passkey(client, headers, name="Rate Limit Key")

    # 30 /login/options requests succeed; the 31st from the same IP is rate-limited (429)
    for _ in range(30):
        opt_res = client.post(
            "/auth/passkeys/login/options",
            headers={"Origin": TEST_ORIGIN},
        )
        assert opt_res.status_code == 200
    throttled = client.post(
        "/auth/passkeys/login/options",
        headers={"Origin": TEST_ORIGIN},
    )
    assert throttled.status_code == 429

    # Reset options rate limiter and test failed login verification lockout (10 -> 429)
    clear_webauthn_challenges()
    for _ in range(10):
        res = client.post(
            "/auth/passkeys/login/verify",
            json={"challenge_id": "invalid-challenge", "credential": {"id": "abc"}},
            headers={"Origin": TEST_ORIGIN},
        )
        assert res.status_code == 401

    locked = client.post(
        "/auth/passkeys/login/verify",
        json={"challenge_id": "invalid-challenge", "credential": {"id": "abc"}},
        headers={"Origin": TEST_ORIGIN},
    )
    assert locked.status_code == 429


def test_ensure_webauthn_user_id_backfills_upgraded_settings_row(db_session: Session):
    """Upgraded settings rows with NULL webauthn_user_id receive one stable Base64URL ID."""
    row = SettingsModel(imap_server="imap.example.com", webauthn_user_id=None)
    db_session.add(row)
    db_session.commit()

    first = ensure_webauthn_user_id(db_session)
    second = ensure_webauthn_user_id(db_session)
    assert first == second
    assert "=" not in first
    assert len(first) % 4 != 1
