"""Bring-your-own-key: resolve which provider + key a request uses, and build a client for it.

The user picks OpenAI or OpenRouter in the browser; the key arrives in X-OpenAI-Key or
X-OpenRouter-Key. It is used for this one request, held only in memory, and never persisted or
logged. Outside production, OPENAI_API_KEY / OPENROUTER_API_KEY in .env are a convenience
fallback for local dev and the live tests.

OpenRouter speaks the OpenAI API, so both providers use the same SDK client, just a different
base URL (https://openrouter.ai/docs/quickstart).
"""

from dataclasses import dataclass

from fastapi import Request
from openai import AsyncOpenAI

from app.core.config import Settings
from app.core.errors import AppError
from app.services.extraction.base import AIProvider, OpenAIKeyError

OPENAI_KEY_HEADER = "X-OpenAI-Key"
OPENROUTER_KEY_HEADER = "X-OpenRouter-Key"
KEY_HEADERS: dict[AIProvider, str] = {
    "openai": OPENAI_KEY_HEADER,
    "openrouter": OPENROUTER_KEY_HEADER,
}


@dataclass(frozen=True)
class ProviderKey:
    provider: AIProvider
    key: str

    def __repr__(self) -> str:  # never let the key reach a log or traceback
        return f"ProviderKey(provider={self.provider!r}, key='***')"


def header_key(request: Request, provider: AIProvider) -> str | None:
    """The user's key for `provider` from its request header, or None."""
    key = request.headers.get(KEY_HEADERS[provider], "").strip()
    return key or None


def header_openai_key(request: Request) -> str | None:
    return header_key(request, "openai")


def missing_key_error() -> AppError:
    err = OpenAIKeyError("missing")
    return AppError(str(err), code=err.code, status_code=400)


def resolve_provider_key(request: Request) -> ProviderKey:
    """FastAPI dependency: the user's key (OpenRouter, then OpenAI), else a dev-only .env key
    (OpenAI, then OpenRouter), else 400 openai_key_missing.

    Runs before the route body, so a missing key fails before anything is stored.
    """
    settings: Settings = request.app.state.settings
    candidates: list[tuple[AIProvider, str | None]] = [
        ("openrouter", header_key(request, "openrouter")),
        ("openai", header_key(request, "openai")),
        ("openai", settings.server_openai_key),
        ("openrouter", settings.server_openrouter_key),
    ]
    for provider, key in candidates:
        if key:
            return ProviderKey(provider, key)
    raise missing_key_error()


def model_for(settings: Settings, provider: AIProvider) -> str:
    return settings.openrouter_model if provider == "openrouter" else settings.openai_model


def make_ai_client(
    request: Request, provider: AIProvider, key: str, *, max_retries: int = 2
) -> AsyncOpenAI:
    """A per-request client for `provider` carrying `key`, sharing the app-wide connection pool."""
    settings: Settings = request.app.state.settings
    headers: dict[str, str] = {}
    if provider == "openrouter":
        # Optional attribution headers (https://openrouter.ai/docs/quickstart).
        if settings.openrouter_site_url:
            headers["HTTP-Referer"] = settings.openrouter_site_url
        if settings.openrouter_app_title:
            headers["X-OpenRouter-Title"] = settings.openrouter_app_title
    return AsyncOpenAI(
        api_key=key,
        base_url=(
            settings.openrouter_api_base if provider == "openrouter" else settings.openai_api_base
        ),
        http_client=request.app.state.openai_http,
        timeout=settings.openai_timeout_s,
        max_retries=max_retries,
        default_headers=headers or None,
    )


def make_openai_client(request: Request, key: str, *, max_retries: int = 2) -> AsyncOpenAI:
    return make_ai_client(request, "openai", key, max_retries=max_retries)
