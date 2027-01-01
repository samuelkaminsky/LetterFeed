from datetime import datetime

from pydantic import BaseModel, Field


class PasskeySummary(BaseModel):
    """Public metadata for a registered WebAuthn passkey."""

    id: str
    name: str
    provider_name: str | None = None
    aaguid: str
    device_type: str
    backed_up: bool
    transports: list[str]
    created_at: datetime
    last_used_at: datetime | None = None


class PasskeyListResponse(BaseModel):
    """List of registered passkeys along with server WebAuthn identifiers."""

    rp_id: str
    user_id: str
    username: str | None = None
    passkeys: list[PasskeySummary]


class PasskeyOptionsResponse(BaseModel):
    """WebAuthn creation or assertion options bundled with a challenge ID."""

    challenge_id: str
    options: dict[str, object]


class PasskeyRegisterVerifyRequest(BaseModel):
    """Request body for verifying a newly created passkey."""

    challenge_id: str = Field(min_length=1, max_length=128)
    credential: dict[str, object]
    name: str | None = Field(default=None, max_length=100)


class PasskeyLoginVerifyRequest(BaseModel):
    """Request body for verifying a passkey authentication assertion."""

    challenge_id: str = Field(min_length=1, max_length=128)
    credential: dict[str, object]
    remember_me: bool = False


class PasskeyRenameRequest(BaseModel):
    """Request body for updating a passkey's display name."""

    name: str = Field(min_length=1, max_length=100)


class PasskeyDeleteResponse(BaseModel):
    """Response confirming passkey deletion."""

    deleted: bool
