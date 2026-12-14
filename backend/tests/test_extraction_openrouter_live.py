"""Step 3 "Done when" via OpenRouter instead of OpenAI, against the REAL API. Opt-in; costs cents.

    OPENROUTER_API_KEY=sk-or-... make test-live-openrouter

Uses OPENROUTER_MODEL (default openai/gpt-4o-mini).
"""

import asyncio
import os
from pathlib import Path

import openai
import pytest

from app.core.config import Settings
from app.services.extraction.base import ExtractedContact
from app.services.extraction.openai_extractor import OpenAIContactExtractor
from app.services.uploads import ValidatedImage
from tests.test_extraction_live import EXPECTED

pytestmark = pytest.mark.live

FIXTURES = Path(__file__).parent / "fixtures"


def _key() -> str:
    key = os.environ.get("OPENROUTER_API_KEY") or (
        k.get_secret_value() if (k := Settings().openrouter_api_key) else None
    )
    if not key:
        pytest.skip("Set OPENROUTER_API_KEY to run live OpenRouter extraction tests")
    return key


def _extract(fixture: str) -> ExtractedContact:
    settings = Settings()
    data = (FIXTURES / fixture).read_bytes()
    image = ValidatedImage(filename=fixture, content_type="image/png", data=data, sha256="live")

    async def run() -> ExtractedContact:
        async with openai.AsyncOpenAI(
            api_key=_key(),
            base_url=settings.openrouter_api_base,
            timeout=settings.openai_timeout_s,
        ) as client:
            extractor = OpenAIContactExtractor(
                client,
                model=settings.openrouter_model,
                max_px=settings.openai_max_image_px,
                provider="openrouter",
            )
            return await extractor.extract(image)

    return asyncio.run(run())


def test_clear_card_yields_expected_fields() -> None:
    result = _extract("card_clear.png")
    assert result.values() == EXPECTED


def test_blurry_email_is_left_blank() -> None:
    result = _extract("card_blurry_email.png")
    assert result.email is None
    assert result.evidence["email"].legibility != "clear"
    assert result.first_name == "Ada"
