"""Typed application settings loaded from environment variables / .env."""

from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(REPO_ROOT / ".env", BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "HubSpot CRM Importer"
    environment: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    log_json: bool = True

    # Directory containing the built React app (index.html + assets/).
    frontend_dist: Path = REPO_ROOT / "frontend" / "dist"
    # Extra CORS origins; only needed if the frontend is served from another origin.
    cors_origins: list[str] = Field(default_factory=list)

    # Upload limits (used from Step 1).
    max_upload_mb: int = 10

    # Postgres. Local Docker in dev/CI; Neon / RDS / Cloud SQL in production.
    # Accepts postgres://, postgresql:// or postgresql+asyncpg:// URLs (sslmode= is honoured).
    database_url: SecretStr = SecretStr(
        "postgresql+asyncpg://importer:importer@localhost:5432/importer"
    )
    # Direct (non-pooled) URL for Alembic migrations; falls back to database_url.
    database_url_direct: SecretStr | None = None
    # True when database_url goes through PgBouncer/Neon pooler. None = auto-detect "-pooler".
    db_pooled: bool | None = None
    db_pool_size: int = 5
    db_max_overflow: int = 5

    # Integrations.
    # OpenAI (Step 3). Users bring their own key (X-OpenAI-Key header from the browser).
    # openai_api_key is a DEV-ONLY fallback, ignored when environment == "production".
    openai_api_key: SecretStr | None = None
    openai_model: str = "gpt-4o-mini"  # must support vision + structured outputs
    openai_api_base: str = "https://api.openai.com/v1"
    openai_timeout_s: float = 60.0
    openai_max_image_px: int = 2048  # long-edge cap for the copy sent to OpenAI (or OpenRouter)
    # OpenRouter: an OpenAI-compatible alternative. Users may bring an OpenRouter key instead
    # (X-OpenRouter-Key header). openrouter_api_key is a DEV-ONLY fallback, like openai_api_key.
    openrouter_api_key: SecretStr | None = None
    # "author/slug" (https://openrouter.ai/models). Must accept images + structured outputs.
    openrouter_model: str = "openai/gpt-4o-mini"
    openrouter_api_base: str = "https://openrouter.ai/api/v1"
    # Optional attribution headers (HTTP-Referer / X-OpenRouter-Title) for openrouter.ai rankings.
    openrouter_site_url: str | None = None
    openrouter_app_title: str | None = "HubSpot CRM Importer"
    # HubSpot private-app token (test account).
    # Scopes: `files`, `crm.objects.contacts.read`, `crm.objects.contacts.write`. The write scope
    # also allows creating the Step 5c timeline notes (POST /crm/v3/objects/notes).
    hubspot_access_token: SecretStr | None = None
    hubspot_portal_id: str | None = None
    # Base of HubSpot record links (Step 6 PDF and the page). EU-hosted accounts use
    # https://app-eu1.hubspot.com. Must be https: it becomes a clickable link.
    hubspot_app_base: str = "https://app.hubspot.com"
    hubspot_api_base: str = "https://api.hubapi.com"
    hubspot_files_folder: str = "/crm-importer/uploads"
    hubspot_timeout_s: float = 30.0
    # Contact lookups run inline on every upload, so they fail fast instead of stalling it.
    hubspot_lookup_timeout_s: float = 8.0

    @field_validator("hubspot_app_base")
    @classmethod
    def _https_app_base(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme != "https" or not parts.netloc or parts.path not in ("", "/"):
            raise ValueError(
                "HUBSPOT_APP_BASE must be an https origin, e.g. https://app.hubspot.com"
            )
        return f"https://{parts.netloc}"

    @property
    def server_openai_key(self) -> str | None:
        """The .env key, only outside production (prod must never use a developer key)."""
        if self.environment == "production" or self.openai_api_key is None:
            return None
        return self.openai_api_key.get_secret_value() or None

    @property
    def server_openrouter_key(self) -> str | None:
        """The .env OpenRouter key, only outside production (same rule as server_openai_key)."""
        if self.environment == "production" or self.openrouter_api_key is None:
            return None
        return self.openrouter_api_key.get_secret_value() or None

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
