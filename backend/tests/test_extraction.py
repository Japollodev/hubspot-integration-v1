"""Step 3: OpenAI extraction, blank rules, image prep, and bring-your-own-key wiring.

OpenAI is never called for real here: the SDK's HTTP client is swapped for an
httpx2.MockTransport. The opt-in live test is tests/test_extraction_live.py.
"""

import asyncio
import io
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import asyncpg  # type: ignore[import-untyped]
import httpx2
import openai
import pillow_heif
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.services.extraction import ExtractionError, OpenAIKeyError, get_contact_extractor
from app.services.extraction.base import ExtractedContact
from app.services.extraction.image_prep import prepare_for_display, prepare_for_vision
from app.services.extraction.openai_extractor import (
    SYSTEM_PROMPT,
    USER_PROMPT,
    CardExtraction,
    OpenAIContactExtractor,
    apply_blank_rules,
    clean_notes,
)
from app.services.uploads import ValidatedImage
from tests.conftest import ClientFactory, asyncpg_dsn

FIXTURES = Path(__file__).parent / "fixtures"
CLEAR_CARD = (FIXTURES / "card_clear.png").read_bytes()
USER_KEY = "sk-user-test-key-1234"
OpenAIHandler = Callable[[httpx2.Request], httpx2.Response]


# ---------------------------------------------------------------- helpers


def card_field(value: str | None, legibility: str = "clear", **kw: Any) -> dict[str, Any]:
    return {
        "value": value,
        "source_text": kw.get("source_text", value),
        "legibility": legibility,
        "note": kw.get("note"),
    }


def no_notes() -> dict[str, Any]:
    return {"text": None, "legibility": "absent", "note": None}


def card(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "source_kind": "business_card",
        "first_name": card_field("Ada"),
        "last_name": card_field("Lovelace"),
        "email": card_field("ada.lovelace@example.com"),
        "phone": card_field("+1 555 0100"),
        "job_title": card_field("Head of Engineering"),
        "website": card_field("www.example.com"),
        "notes": no_notes(),
    }
    return {**base, **overrides}


def responses_api_body(payload: dict[str, Any]) -> dict[str, Any]:
    """Minimal OpenAI Responses API body whose output text is `payload` as JSON."""
    return {
        "id": "resp_test",
        "object": "response",
        "created_at": 0,
        "status": "completed",
        "model": "gpt-4o-mini",
        "output": [
            {
                "type": "message",
                "id": "msg_test",
                "status": "completed",
                "role": "assistant",
                "content": [
                    {"type": "output_text", "text": json.dumps(payload), "annotations": []}
                ],
            }
        ],
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
    }


def image_of(data: bytes, content_type: str = "image/png") -> ValidatedImage:
    return ValidatedImage(filename="card", content_type=content_type, data=data, sha256="x")


def extractor_with(handler: OpenAIHandler) -> OpenAIContactExtractor:
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    client = openai.AsyncOpenAI(api_key=USER_KEY, http_client=http, max_retries=0)
    return OpenAIContactExtractor(client, model="gpt-4o-mini", max_px=2048)


OPENROUTER_KEY = "sk-or-v1-user-test-key-5678"


def chat_completion_body(payload: dict[str, Any]) -> dict[str, Any]:
    """Minimal Chat Completions body (what OpenRouter returns) whose message is `payload`."""
    return {
        "id": "gen_test",
        "object": "chat.completion",
        "created": 0,
        "model": "openai/gpt-4o-mini",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": json.dumps(payload)},
            }
        ],
    }


def openrouter_extractor_with(handler: OpenAIHandler) -> OpenAIContactExtractor:
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    client = openai.AsyncOpenAI(
        api_key=OPENROUTER_KEY,
        base_url="https://openrouter.ai/api/v1",
        http_client=http,
        max_retries=0,
    )
    return OpenAIContactExtractor(
        client, model="openai/gpt-4o-mini", max_px=2048, provider="openrouter"
    )


@pytest.fixture
def openai_mock(monkeypatch: pytest.MonkeyPatch) -> Callable[[OpenAIHandler], list[httpx2.Request]]:
    """Route the app's shared OpenAI pool to a handler. Call BEFORE make_client()."""

    def install(handler: OpenAIHandler) -> list[httpx2.Request]:
        seen: list[httpx2.Request] = []

        def recording(request: httpx2.Request) -> httpx2.Response:
            seen.append(request)
            return handler(request)

        def factory(**kwargs: Any) -> httpx2.AsyncClient:
            return httpx2.AsyncClient(transport=httpx2.MockTransport(recording), **kwargs)

        monkeypatch.setattr(openai, "DefaultAsyncHttpxClient", factory)
        return seen

    return install


def count_uploads(database_url: str) -> int:
    async def _q() -> int:
        conn = await asyncpg.connect(asyncpg_dsn(database_url))
        try:
            return int(await conn.fetchval("SELECT count(*) FROM uploads"))
        finally:
            await conn.close()

    return asyncio.run(_q())


def post_card(
    client: TestClient, *, key: str | None = USER_KEY, openrouter_key: str | None = None
) -> httpx2.Response:
    headers = {"X-OpenAI-Key": key} if key else {}
    if openrouter_key:
        headers["X-OpenRouter-Key"] = openrouter_key
    res: httpx2.Response = client.post(
        "/api/uploads", files={"file": ("card.png", CLEAR_CARD, "image/png")}, headers=headers
    )
    return res


# ---------------------------------------------------------------- 3.6 blank rules


def test_clear_fields_are_kept_with_evidence() -> None:
    result = apply_blank_rules(CardExtraction.model_validate(card()), model="m")
    assert result.values() == {
        "first_name": "Ada",
        "last_name": "Lovelace",
        "email": "ada.lovelace@example.com",
        "phone": "+1 555 0100",
        "job_title": "Head of Engineering",
        "website": "www.example.com",
    }
    assert result.model == "m"
    assert result.evidence["email"].legibility == "clear"


def test_partial_field_is_blanked_but_evidence_kept() -> None:
    raw = card(
        email=card_field(
            "ada.lovelace@example.com",  # model "guessed" a value despite rating it partial
            "partial",
            source_text="ada.lov???@exa???.com",
            note="blurred",
        )
    )
    result = apply_blank_rules(CardExtraction.model_validate(raw))
    assert result.email is None
    ev = result.evidence["email"]
    assert (ev.legibility, ev.source_text, ev.note) == (
        "partial",
        "ada.lov???@exa???.com",
        "blurred",
    )


@pytest.mark.parametrize("legibility", ["unreadable", "absent"])
def test_unreadable_or_absent_is_blank(legibility: str) -> None:
    raw = card(phone=card_field(None, legibility, source_text=None))
    assert apply_blank_rules(CardExtraction.model_validate(raw)).phone is None


@pytest.mark.parametrize(
    "bad", ["ada.lovelace@exarnple", "ada lovelace@example.com", "ada.example.com"]
)
def test_malformed_email_is_blanked(bad: str) -> None:
    result = apply_blank_rules(CardExtraction.model_validate(card(email=card_field(bad))))
    assert result.email is None
    assert result.evidence["email"].note == "not a valid email shape"
    assert result.evidence["email"].source_text == bad


def test_whitespace_trimmed_and_empty_clear_value_treated_as_unreadable() -> None:
    raw = card(job_title=card_field("  Head   of\nEngineering "), phone=card_field("   "))
    result = apply_blank_rules(CardExtraction.model_validate(raw))
    assert result.job_title == "Head of Engineering"
    assert result.phone is None
    assert result.evidence["phone"].legibility == "unreadable"


# ---------------------------------------------------------------- 3.4 image prep


def test_small_png_passes_through_untouched() -> None:
    assert prepare_for_vision(image_of(CLEAR_CARD), max_px=2048) == (CLEAR_CARD, "image/png")


def test_heic_is_converted_to_jpeg() -> None:
    out = io.BytesIO()
    Image.new("RGB", (64, 32), "white").save(out, format="HEIF")
    data, mime = prepare_for_vision(image_of(out.getvalue(), "image/heic"), max_px=2048)
    assert mime == "image/jpeg"
    assert data[:3] == b"\xff\xd8\xff"
    assert pillow_heif.is_supported(out.getvalue())


def test_display_copy_leaves_browser_formats_alone() -> None:
    """5c review #1: the review page shows JPEG/PNG/WebP exactly as stored."""
    assert prepare_for_display(CLEAR_CARD, "image/png") == (CLEAR_CARD, "image/png")


def test_display_copy_turns_large_heic_into_smaller_jpeg() -> None:
    # (HEIC rotation lives in the container and pillow_heif applies it while decoding.)
    out = io.BytesIO()
    Image.new("RGB", (3000, 1000), "white").save(out, format="HEIF")
    data, mime = prepare_for_display(out.getvalue(), "image/heic")
    assert mime == "image/jpeg"
    with Image.open(io.BytesIO(data)) as img:
        assert img.size == (2048, 683)  # long edge capped at DISPLAY_MAX_PX


def test_display_copy_of_undecodable_heic_raises_value_error() -> None:
    with pytest.raises(ValueError):
        prepare_for_display(b"\x00\x00\x00\x18ftypheic" + b"junk", "image/heic")


def test_large_image_is_downscaled() -> None:
    data, mime = prepare_for_vision(image_of(CLEAR_CARD), max_px=500)
    assert mime == "image/png"
    with Image.open(io.BytesIO(data)) as img:
        assert max(img.size) == 500


def test_exif_rotation_is_applied() -> None:
    exif = Image.Exif()
    exif[0x0112] = 6  # "rotate 90° CW to display"
    out = io.BytesIO()
    Image.new("RGB", (200, 100), "white").save(out, format="JPEG", exif=exif)
    data, mime = prepare_for_vision(image_of(out.getvalue(), "image/jpeg"), max_px=2048)
    assert mime == "image/jpeg"
    with Image.open(io.BytesIO(data)) as img:
        assert img.size == (100, 200)


def test_undecodable_image_raises_extraction_error() -> None:
    with pytest.raises(ExtractionError) as exc:
        prepare_for_vision(image_of(b"\x89PNG\r\n\x1a\n" + b"junk"), max_px=2048)
    assert exc.value.code == "image_unreadable"


# ---------------------------------------------------------------- 3.5 extractor


def test_extractor_sends_image_and_strict_schema_with_user_key() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=responses_api_body(card()))

    result = asyncio.run(extractor_with(handler).extract(image_of(CLEAR_CARD)))

    assert result.email == "ada.lovelace@example.com"
    (req,) = seen
    assert req.url.path.endswith("/responses")
    assert req.headers["authorization"] == f"Bearer {USER_KEY}"
    body = json.loads(req.content)
    assert body["model"] == "gpt-4o-mini"
    assert body["temperature"] == 0
    assert body["store"] is False
    assert body["text"]["format"]["type"] == "json_schema"
    assert body["text"]["format"]["strict"] is True
    image_part = body["input"][0]["content"][1]
    assert image_part["type"] == "input_image"
    assert image_part["image_url"].startswith("data:image/png;base64,")
    assert "never infer" in body["instructions"].lower()


def test_extractor_401_means_invalid_key() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(401, json={"error": {"message": "Incorrect API key"}})

    with pytest.raises(OpenAIKeyError) as exc:
        asyncio.run(extractor_with(handler).extract(image_of(CLEAR_CARD)))
    assert exc.value.code == "openai_key_invalid"


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (429, "openai_rate_limited"),
        (403, "openai_model_unavailable"),
        (404, "openai_model_unavailable"),
        (500, "openai_error"),
    ],
)
def test_extractor_maps_api_errors(status: int, code: str) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, json={"error": {"message": "nope"}})

    with pytest.raises(ExtractionError) as exc:
        asyncio.run(extractor_with(handler).extract(image_of(CLEAR_CARD)))
    assert exc.value.code == code
    assert USER_KEY not in str(exc.value)


def test_extractor_timeout_is_extraction_error() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("slow", request=request)

    with pytest.raises(ExtractionError) as exc:
        asyncio.run(extractor_with(handler).extract(image_of(CLEAR_CARD)))
    assert exc.value.code == "openai_timeout"


# ---------------------------------------------------------------- OpenRouter extractor


def test_openrouter_extractor_uses_chat_completions_with_strict_schema() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=chat_completion_body(card()))

    extractor = openrouter_extractor_with(handler)
    result = asyncio.run(extractor.extract(image_of(CLEAR_CARD)))

    assert extractor.name == "openrouter"
    assert result.email == "ada.lovelace@example.com"
    assert result.model == "openai/gpt-4o-mini"
    (req,) = seen
    assert req.url.host == "openrouter.ai"
    assert req.url.path == "/api/v1/chat/completions"
    assert req.headers["authorization"] == f"Bearer {OPENROUTER_KEY}"
    body = json.loads(req.content)
    assert body["model"] == "openai/gpt-4o-mini"
    assert body["temperature"] == 0
    assert body["provider"] == {"require_parameters": True}
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["strict"] is True
    system, user = body["messages"]
    assert "never infer" in system["content"].lower()
    image_part = user["content"][1]
    assert image_part["type"] == "image_url"
    assert image_part["image_url"]["url"].startswith("data:image/png;base64,")


def test_openrouter_blank_rules_still_apply() -> None:
    blurry = card_field(None, "unreadable", source_text="???@???", note="blurred")
    result = asyncio.run(
        openrouter_extractor_with(
            lambda _: httpx2.Response(200, json=chat_completion_body(card(email=blurry)))
        ).extract(image_of(CLEAR_CARD))
    )
    assert result.email is None
    assert result.evidence["email"].note == "blurred"


def test_openrouter_401_means_invalid_key_and_names_openrouter() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(401, json={"error": {"message": "User not found.", "code": 401}})

    with pytest.raises(OpenAIKeyError) as exc:
        asyncio.run(openrouter_extractor_with(handler).extract(image_of(CLEAR_CARD)))
    assert exc.value.code == "openai_key_invalid"
    assert "OpenRouter rejected" in str(exc.value)


@pytest.mark.parametrize(
    ("status", "code", "message_part"),
    [
        (402, "openai_rate_limited", "out of credits"),
        (429, "openai_rate_limited", "OpenRouter account"),
        (404, "openai_model_unavailable", "openai/gpt-4o-mini"),
        (500, "openai_error", "OpenRouter returned an error"),
    ],
)
def test_openrouter_maps_api_errors(status: int, code: str, message_part: str) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, json={"error": {"message": "nope", "code": status}})

    with pytest.raises(ExtractionError) as exc:
        asyncio.run(openrouter_extractor_with(handler).extract(image_of(CLEAR_CARD)))
    assert exc.value.code == code
    assert message_part in str(exc.value)
    assert OPENROUTER_KEY not in str(exc.value)


# ---------------------------------------------------------------- 3.7/3.8 BYOK through the API


@pytest.fixture
def real_client(make_client: ClientFactory, clean_db: str) -> TestClient:
    return make_client(database_url=clean_db, fake_extractor=False)


def test_upload_without_key_is_rejected_before_storing(
    real_client: TestClient, clean_db: str
) -> None:
    res = post_card(real_client, key=None)
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "openai_key_missing"
    assert count_uploads(clean_db) == 0


def test_upload_with_user_key_extracts_and_stores_evidence(
    openai_mock: Callable[[OpenAIHandler], list[httpx2.Request]],
    make_client: ClientFactory,
    clean_db: str,
) -> None:
    blurry_email = card_field(None, "unreadable", source_text="???@???", note="blurred")
    seen = openai_mock(
        lambda _: httpx2.Response(200, json=responses_api_body(card(email=blurry_email)))
    )
    client = make_client(database_url=clean_db, fake_extractor=False)

    res = post_card(client)

    assert res.status_code == 200
    contact = res.json()["contact"]
    assert contact["extractor"] == "openai"
    assert contact["status"] == "succeeded"
    assert contact["model"] == "gpt-4o-mini"
    assert contact["first_name"] == "Ada"
    assert contact["email"] is None
    assert contact["evidence"]["email"] == {
        "legibility": "unreadable",
        "source_text": "???@???",
        "note": "blurred",
    }
    assert seen[0].headers["authorization"] == f"Bearer {USER_KEY}"

    # Evidence round-trips through Postgres.
    again = client.get(f"/api/uploads/{res.json()['id']}").json()
    assert again["contact"] == contact


def test_invalid_key_returns_401_but_keeps_upload(
    openai_mock: Callable[[OpenAIHandler], list[httpx2.Request]],
    make_client: ClientFactory,
    clean_db: str,
) -> None:
    openai_mock(lambda _: httpx2.Response(401, json={"error": {"message": "bad key"}}))
    client = make_client(database_url=clean_db, fake_extractor=False)

    res = post_card(client, key="sk-wrong")

    assert res.status_code == 401
    err = res.json()["error"]
    assert err["code"] == "openai_key_invalid"
    stored = client.get(f"/api/uploads/{err['details']['upload_id']}").json()
    assert stored["contact"]["status"] == "failed"
    assert stored["contact"]["error_code"] == "openai_key_invalid"
    assert count_uploads(clean_db) == 1


def test_extraction_failure_is_recorded_and_returns_200(
    make_client: ClientFactory, clean_db: str
) -> None:
    class Broken:
        name = "openai"

        async def extract(self, image: ValidatedImage) -> ExtractedContact:
            raise ExtractionError("OpenAI timed out reading the photo.", code="openai_timeout")

    client = make_client(database_url=clean_db)
    client.app.dependency_overrides[get_contact_extractor] = Broken  # type: ignore[attr-defined]

    res = post_card(client)

    assert res.status_code == 200
    contact = res.json()["contact"]
    assert contact["status"] == "failed"
    assert contact["error_code"] == "openai_timeout"
    assert contact["email"] is None


def test_dev_env_key_is_used_when_no_header(
    openai_mock: Callable[[OpenAIHandler], list[httpx2.Request]],
    make_client: ClientFactory,
    clean_db: str,
) -> None:
    seen = openai_mock(lambda _: httpx2.Response(200, json=responses_api_body(card())))
    client = make_client(database_url=clean_db, fake_extractor=False, openai_api_key="sk-dev-env")
    assert post_card(client, key=None).status_code == 200
    assert seen[0].headers["authorization"] == "Bearer sk-dev-env"


def test_header_key_wins_over_env_key(
    openai_mock: Callable[[OpenAIHandler], list[httpx2.Request]],
    make_client: ClientFactory,
    clean_db: str,
) -> None:
    seen = openai_mock(lambda _: httpx2.Response(200, json=responses_api_body(card())))
    client = make_client(database_url=clean_db, fake_extractor=False, openai_api_key="sk-dev")
    post_card(client)
    assert seen[0].headers["authorization"] == f"Bearer {USER_KEY}"


def test_production_ignores_env_key(make_client: ClientFactory, clean_db: str) -> None:
    client = make_client(
        database_url=clean_db,
        fake_extractor=False,
        environment="production",
        openai_api_key="sk-developer",
    )
    res = post_card(client, key=None)
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "openai_key_missing"


# ---------------------------------------------------------------- verify / status endpoints


def test_status_reports_server_key_mode(make_client: ClientFactory) -> None:
    assert make_client().get("/api/openai/status").json() == {
        "server_key_available": False,
        "model": "gpt-4o-mini",
        "openrouter_model": "openai/gpt-4o-mini",
    }
    assert (
        make_client(openrouter_api_key="sk-or-dev")
        .get("/api/openai/status")
        .json()["server_key_available"]
    )
    assert (
        make_client(openai_api_key="sk-dev")
        .get("/api/openai/status")
        .json()["server_key_available"]
    )
    prod = make_client(openai_api_key="sk-dev", environment="production")
    assert not prod.get("/api/openai/status").json()["server_key_available"]


@pytest.mark.parametrize(
    ("status", "valid", "message_part"),
    [(200, True, None), (401, False, "rejected"), (404, False, "can't use the model")],
)
def test_verify_key(
    openai_mock: Callable[[OpenAIHandler], list[httpx2.Request]],
    make_client: ClientFactory,
    status: int,
    valid: bool,
    message_part: str | None,
) -> None:
    seen = openai_mock(
        lambda _: httpx2.Response(status, json={"id": "gpt-4o-mini", "object": "model"})
    )
    res = make_client().post("/api/openai/verify", headers={"X-OpenAI-Key": USER_KEY})
    assert res.status_code == 200
    body = res.json()
    assert body["valid"] is valid
    if message_part:
        assert message_part in body["message"]
    assert seen[0].url.path.endswith("/models/gpt-4o-mini")
    assert seen[0].headers["authorization"] == f"Bearer {USER_KEY}"


def test_verify_without_key_is_400(make_client: ClientFactory) -> None:
    res = make_client(openai_api_key="sk-dev").post("/api/openai/verify")
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "openai_key_missing"


def test_verify_when_openai_unreachable_is_502(
    openai_mock: Callable[[OpenAIHandler], list[httpx2.Request]], make_client: ClientFactory
) -> None:
    def down(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no route", request=request)

    openai_mock(down)
    res = make_client().post("/api/openai/verify", headers={"X-OpenAI-Key": USER_KEY})
    assert res.status_code == 502
    assert res.json()["error"]["code"] == "openai_unreachable"


# ---------------------------------------------------------------- OpenRouter BYOK through the API


def test_upload_with_openrouter_key_uses_openrouter(
    openai_mock: Callable[[OpenAIHandler], list[httpx2.Request]],
    make_client: ClientFactory,
    clean_db: str,
) -> None:
    seen = openai_mock(lambda _: httpx2.Response(200, json=chat_completion_body(card())))
    client = make_client(database_url=clean_db, fake_extractor=False, openai_api_key="sk-dev")

    res = post_card(client, key=None, openrouter_key=OPENROUTER_KEY)

    assert res.status_code == 200
    contact = res.json()["contact"]
    assert contact["extractor"] == "openrouter"
    assert contact["model"] == "openai/gpt-4o-mini"
    assert contact["first_name"] == "Ada"
    (req,) = seen
    assert str(req.url) == "https://openrouter.ai/api/v1/chat/completions"
    assert req.headers["authorization"] == f"Bearer {OPENROUTER_KEY}"
    assert req.headers["x-openrouter-title"] == "HubSpot CRM Importer"
    assert "http-referer" not in req.headers


def test_dev_env_openrouter_key_is_used_when_it_is_the_only_key(
    openai_mock: Callable[[OpenAIHandler], list[httpx2.Request]],
    make_client: ClientFactory,
    clean_db: str,
) -> None:
    seen = openai_mock(lambda _: httpx2.Response(200, json=chat_completion_body(card())))
    client = make_client(
        database_url=clean_db, fake_extractor=False, openrouter_api_key="sk-or-dev-env"
    )
    assert post_card(client, key=None).status_code == 200
    assert seen[0].url.host == "openrouter.ai"
    assert seen[0].headers["authorization"] == "Bearer sk-or-dev-env"


def test_production_ignores_env_openrouter_key(make_client: ClientFactory, clean_db: str) -> None:
    client = make_client(
        database_url=clean_db,
        fake_extractor=False,
        environment="production",
        openrouter_api_key="sk-or-developer",
    )
    res = post_card(client, key=None)
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "openai_key_missing"


def openrouter_api(
    key: int = 200, model: int = 200, modalities: list[str] | None = None
) -> OpenAIHandler:
    """Fake OpenRouter GET /key and GET /models/{model}/endpoints."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/v1/key":
            return httpx2.Response(key, json={"data": {"label": "sk-or-v1-us...678"}})
        if request.url.path == "/api/v1/models/openai/gpt-4o-mini/endpoints":
            arch = {"input_modalities": modalities or ["text", "image"]}
            return httpx2.Response(model, json={"data": {"architecture": arch, "endpoints": []}})
        return httpx2.Response(500)

    return handler


@pytest.mark.parametrize(
    ("handler", "valid", "message_part"),
    [
        (openrouter_api(), True, None),
        (openrouter_api(key=401), False, "rejected"),
        (openrouter_api(model=404), False, "no model named 'openai/gpt-4o-mini'"),
        (openrouter_api(modalities=["text"]), False, "can't read images"),
    ],
)
def test_verify_openrouter_key(
    openai_mock: Callable[[OpenAIHandler], list[httpx2.Request]],
    make_client: ClientFactory,
    handler: OpenAIHandler,
    valid: bool,
    message_part: str | None,
) -> None:
    seen = openai_mock(handler)
    res = make_client().post("/api/openrouter/verify", headers={"X-OpenRouter-Key": OPENROUTER_KEY})
    assert res.status_code == 200
    body = res.json()
    assert body["valid"] is valid
    if message_part:
        assert message_part in body["message"]
    assert seen[0].url.host == "openrouter.ai"
    assert seen[0].headers["authorization"] == f"Bearer {OPENROUTER_KEY}"


def test_verify_openrouter_without_key_is_400(make_client: ClientFactory) -> None:
    res = make_client(openrouter_api_key="sk-or-dev").post("/api/openrouter/verify")
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "openai_key_missing"


def test_verify_openrouter_unreachable_is_502(
    openai_mock: Callable[[OpenAIHandler], list[httpx2.Request]], make_client: ClientFactory
) -> None:
    def down(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no route", request=request)

    openai_mock(down)
    res = make_client().post("/api/openrouter/verify", headers={"X-OpenRouter-Key": OPENROUTER_KEY})
    assert res.status_code == 502


@pytest.mark.parametrize(
    ("printed", "kept"),
    [
        ("www.example.com", "www.example.com"),
        ("https://example.co.uk/team", "https://example.co.uk/team"),
        ("example", None),
        ("www.exa mple.com", None),
    ],
)
def test_website_shape_check(printed: str, kept: str | None) -> None:
    result = apply_blank_rules(CardExtraction.model_validate(card(website=card_field(printed))))
    assert result.website == kept
    if kept is None:
        assert result.evidence["website"].legibility == "partial"


def test_absent_website_stays_blank() -> None:
    raw = card(website=card_field(None, legibility="absent", source_text=None))
    result = apply_blank_rules(CardExtraction.model_validate(raw))
    assert result.website is None
    assert result.evidence["website"].legibility == "absent"


# ---------------------------------------------------------------- 5c handwritten notes


def handwritten(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "source_kind": "handwritten_notes",
        "phone": card_field(None, "partial", source_text="555-01?-2000", note="smudged"),
        "job_title": card_field(None, "absent"),
        "website": card_field(None, "absent"),
        "notes": {
            "text": "- Met at the meetup\n- Wants a demo [illegible] January\n\n- Send pricing",
            "legibility": "partial",
            "note": "one word illegible",
        },
    }
    return card(**{**base, **overrides})


def test_handwritten_notes_are_kept_line_by_line() -> None:
    result = apply_blank_rules(CardExtraction.model_validate(handwritten()))
    assert result.source_kind == "handwritten_notes"
    assert result.notes == (
        "Met at the meetup\nWants a demo [illegible] January\nSend pricing"
    )  # one bad word does not drop the note
    assert result.evidence["notes"].legibility == "partial"
    assert result.evidence["notes"].note == "one word illegible"
    assert result.phone is None  # contact fields keep the normal blank rules


def test_business_card_never_has_notes() -> None:
    raw = card(notes={"text": "- stray text", "legibility": "clear", "note": None})
    result = apply_blank_rules(CardExtraction.model_validate(raw))
    assert result.source_kind == "business_card"
    assert result.notes is None
    assert "notes" not in result.evidence


@pytest.mark.parametrize(
    ("legibility", "text", "expected_legibility", "expected_notes"),
    [
        ("absent", None, "absent", None),
        ("unreadable", "  \n ", "unreadable", None),
        ("unreadable", "- [illegible] call back", "partial", "[illegible] call back"),
        ("clear", "- all good", "clear", "all good"),
    ],
)
def test_notes_legibility_matches_the_text(
    legibility: str, text: str | None, expected_legibility: str, expected_notes: str | None
) -> None:
    raw = handwritten(notes={"text": text, "legibility": legibility, "note": None})
    result = apply_blank_rules(CardExtraction.model_validate(raw))
    assert result.notes == expected_notes
    assert result.evidence["notes"].legibility == expected_legibility


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("- one\n* two\n• three\n1. four\n2) five", "one\ntwo\nthree\nfour\nfive"),
        ("  spaced   out  ", "spaced out"),
        ("bell\x07 char\x00", "bell char"),
        ("-5% discount", "-5% discount"),  # not a bullet: no space after the dash
        ("", None),
        (None, None),
    ],
)
def test_clean_notes(raw: str | None, expected: str | None) -> None:
    assert clean_notes(raw) == expected


def test_prompt_covers_both_upload_kinds() -> None:
    assert "business card" not in USER_PROMPT
    assert "handwritten notes" in SYSTEM_PROMPT
    assert "[illegible]" in SYSTEM_PROMPT
    assert "Never summarize" in SYSTEM_PROMPT


def test_schema_asks_for_source_kind_first() -> None:
    assert next(iter(CardExtraction.model_fields)) == "source_kind"
