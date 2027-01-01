"""Configuration settings for the Letterfeed application."""

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings, loaded from environment variables or .env file."""

    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", env_prefix="LETTERFEED_", frozen=True
    )

    @model_validator(mode="after")
    def validate_production_settings(self) -> "Settings":
        """Validate security-critical settings when running in production."""
        if self.production and not self.cors_origins.strip():
            raise ValueError(
                "CORS_ORIGINS (LETTERFEED_CORS_ORIGINS) must be set when running in PRODUCTION mode for security."
            )
        return self

    production: bool = Field(
        default=False,
        validation_alias=AliasChoices("PRODUCTION", "LETTERFEED_PRODUCTION"),
    )
    git_sha: str = Field(
        default="unknown",
        validation_alias=AliasChoices("GIT_SHA", "LETTERFEED_GIT_SHA"),
    )

    database_url: str = Field(
        default="sqlite:////data/letterfeed.db",
        validation_alias=AliasChoices("DATABASE_URL", "LETTERFEED_DATABASE_URL"),
    )
    app_base_url: str = Field(
        default="http://backend:8000",
        validation_alias=AliasChoices("APP_BASE_URL", "LETTERFEED_APP_BASE_URL"),
    )
    imap_server: str = ""
    imap_username: str = ""
    imap_password: str = ""
    imap_port: int = Field(default=993, ge=1, le=65535)
    imap_use_starttls: bool = False
    imap_idle_enabled: bool = False
    search_folder: str = "INBOX"
    move_to_folder: str | None = None
    mark_as_read: bool = False
    email_check_interval: int = 15
    auto_add_new_senders: bool = False
    auth_username: str | None = None
    auth_password: str | None = None
    secret_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("SECRET_KEY", "LETTERFEED_SECRET_KEY"),
    )
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    remember_me_expire_days: int = Field(
        default=7,
        ge=1,
        validation_alias=AliasChoices(
            "REMEMBER_ME_EXPIRE_DAYS", "LETTERFEED_REMEMBER_ME_EXPIRE_DAYS"
        ),
    )
    master_feed_limit: int = Field(
        default=100,
        validation_alias=AliasChoices(
            "MASTER_FEED_LIMIT", "LETTERFEED_MASTER_FEED_LIMIT"
        ),
    )
    newsletter_feed_limit: int = Field(
        default=50,
        validation_alias=AliasChoices(
            "NEWSLETTER_FEED_LIMIT", "LETTERFEED_NEWSLETTER_FEED_LIMIT"
        ),
    )
    feed_retention_days: int | None = Field(
        default=60,
        validation_alias=AliasChoices(
            "FEED_RETENTION_DAYS", "LETTERFEED_FEED_RETENTION_DAYS"
        ),
    )
    smtp_server: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    notification_email_to: str | None = None
    alert_webhook_url: str | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "ALERT_WEBHOOK_URL", "LETTERFEED_ALERT_WEBHOOK_URL"
        ),
    )
    sync_failure_alert_threshold: int = Field(default=3, ge=1)
    sync_failure_alert_cooldown_minutes: int = Field(default=360, ge=1)
    cors_origins: str = Field(
        default="",
        validation_alias=AliasChoices("CORS_ORIGINS", "LETTERFEED_CORS_ORIGINS"),
    )
    webauthn_rp_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("WEBAUTHN_RP_ID", "LETTERFEED_WEBAUTHN_RP_ID"),
    )
    webauthn_rp_name: str = Field(
        default="LetterFeed",
        validation_alias=AliasChoices(
            "WEBAUTHN_RP_NAME", "LETTERFEED_WEBAUTHN_RP_NAME"
        ),
    )
    webauthn_origins: str = Field(
        default="",
        validation_alias=AliasChoices(
            "WEBAUTHN_ORIGINS", "LETTERFEED_WEBAUTHN_ORIGINS"
        ),
    )

    @property
    def cors_origins_list(self) -> list[str]:
        """Allowed CORS origins; comma-separated env value, or dev defaults."""
        if self.cors_origins.strip():
            return [o.strip() for o in self.cors_origins.split(",") if o.strip()]
        return [
            "http://localhost:5173",
            "http://localhost:3000",
            "http://127.0.0.1:5173",
        ]

    @property
    def webauthn_origins_list(self) -> list[str]:
        """Allowed WebAuthn origins; falls back to CORS origins when unset."""
        if self.webauthn_origins.strip():
            return [o.strip() for o in self.webauthn_origins.split(",") if o.strip()]
        return self.cors_origins_list


settings = Settings()
