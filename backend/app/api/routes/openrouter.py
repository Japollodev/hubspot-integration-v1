"""BYOK helper for OpenRouter keys: check a user's key before they upload."""

from typing import Annotated, Any

import openai
from fastapi import APIRouter, Depends, Request

from app.api.routes.openai import VerifyResult, _settings
from app.core.config import Settings
from app.core.errors import AppError
from app.services.extraction.keys import header_key, make_ai_client, missing_key_error

router = APIRouter(prefix="/openrouter", tags=["openrouter"])


@router.post("/verify")
async def verify_openrouter_key(
    request: Request, settings: Annotated[Settings, Depends(_settings)]
) -> VerifyResult:
    """Check the X-OpenRouter-Key header is a working key AND the configured model can read cards.

    Two free calls, no tokens billed: GET /key authenticates the key, and
    GET /models/{model}/endpoints confirms the model exists and accepts image input.
    """
    key = header_key(request, "openrouter")
    if key is None:
        raise missing_key_error()
    model = settings.openrouter_model
    client = make_ai_client(request, "openrouter", key, max_retries=0)
    try:
        await client.get("/key", cast_to=object)
        endpoints: Any = await client.get(f"/models/{model}/endpoints", cast_to=object)
    except openai.AuthenticationError:
        return VerifyResult(valid=False, message="OpenRouter rejected this API key.")
    except openai.NotFoundError:
        return VerifyResult(valid=False, message=f"OpenRouter has no model named '{model}'.")
    except openai.APIError as exc:
        raise AppError(
            "Could not reach OpenRouter to check the key. Try again.",
            code="openai_unreachable",
            status_code=502,
        ) from exc
    if not _accepts_images(endpoints):
        return VerifyResult(
            valid=False, message=f"The OpenRouter model '{model}' can't read images."
        )
    return VerifyResult(valid=True)


def _accepts_images(endpoints: Any) -> bool:
    """True unless OpenRouter's model info says the model has no image input."""
    data = endpoints.get("data") if isinstance(endpoints, dict) else None
    arch = data.get("architecture") if isinstance(data, dict) else None
    modalities = arch.get("input_modalities") if isinstance(arch, dict) else None
    return not isinstance(modalities, list) or "image" in modalities
