import asyncio
import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import asyncpg  # type: ignore[import-untyped]
import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient

from app.services.extraction import ExtractedContact, FieldEvidence, get_contact_extractor
from app.services.hubspot.contacts import HubSpotContactsClient, get_hubspot_contacts
from app.services.hubspot_files import HubSpotFilesClient, get_hubspot_files
from app.services.uploads import ValidatedImage, detect_image_type, sanitize_filename
from tests.conftest import ClientFactory, asyncpg_dsn, hubspot_contact_not_found

FIXTURES = Path(__file__).parent / "fixtures"

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 1020  # 1 KiB, valid JPEG signature
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100

SAMPLE_VALUES = {
    "extractor": "sample",
    "first_name": "Ada",
    "last_name": "Lovelace",
    "email": "ada.lovelace@example.com",
    "phone": "+1 555 0100",
    "job_title": "Head of Engineering",
    "website": "www.example.com",
}
SAMPLE_CONTACT_JSON: dict[str, Any] = {
    **SAMPLE_VALUES,
    "status": "succeeded",
    "model": None,
    "error_code": None,
    "error": None,
    "evidence": {},
}

Handler = Callable[[httpx.Request], httpx.Response]


def _fetch_row(database_url: str, sql: str, upload_id: str) -> dict[str, Any]:
    async def _q() -> dict[str, Any]:
        conn = await asyncpg.connect(asyncpg_dsn(database_url))
        try:
            row = await conn.fetchrow(sql, upload_id)
            assert row is not None
            return dict(row)
        finally:
            await conn.close()

    return asyncio.run(_q())


def fetch_upload(database_url: str, upload_id: str) -> dict[str, Any]:
    return _fetch_row(database_url, "SELECT * FROM uploads WHERE id = $1::uuid", upload_id)


def fetch_extraction(database_url: str, upload_id: str) -> dict[str, Any]:
    return _fetch_row(
        database_url, "SELECT * FROM contact_extractions WHERE upload_id = $1::uuid", upload_id
    )


@pytest.fixture
def db_client(make_client: ClientFactory, clean_db: str) -> TestClient:
    return make_client(database_url=clean_db)


def use_hubspot(client: TestClient, handler: Handler, seen: list[httpx.Request]) -> None:
    def recording(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    http = httpx.AsyncClient(
        base_url="https://api.hubapi.test", transport=httpx.MockTransport(recording)
    )
    fake = HubSpotFilesClient(http, token="test-token", folder_path="/test-folder")  # noqa: S106
    client.app.dependency_overrides[get_hubspot_files] = lambda: fake  # type: ignore[attr-defined]


def use_contacts(client: TestClient, handler: Handler, seen: list[httpx.Request]) -> None:
    def recording(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    http = httpx.AsyncClient(
        base_url="https://api.hubapi.test", transport=httpx.MockTransport(recording)
    )
    fake = HubSpotContactsClient(http, token="test-token")  # noqa: S106
    client.app.dependency_overrides[get_hubspot_contacts] = lambda: fake  # type: ignore[attr-defined]


def post_file(client: TestClient, data: bytes, name: str = "card.jpg") -> httpx2.Response:
    res: httpx2.Response = client.post("/api/uploads", files={"file": (name, data, "image/jpeg")})
    return res


def test_upload_stores_in_postgres_and_hubspot(db_client: TestClient, clean_db: str) -> None:
    seen: list[httpx.Request] = []
    use_hubspot(
        db_client,
        lambda _: httpx.Response(200, json={"id": "987", "url": "https://files.example/987"}),
        seen,
    )

    res = post_file(db_client, JPEG)

    assert res.status_code == 200
    body = res.json()
    assert body["filename"] == "card.jpg"
    assert body["size_bytes"] == len(JPEG)
    assert body["content_type"] == "image/jpeg"
    assert body["hubspot"] == {
        "status": "uploaded",
        "file_id": "987",
        "url": "https://files.example/987",
        "error": None,
    }

    assert body["contact"] == SAMPLE_CONTACT_JSON

    row = fetch_upload(clean_db, body["id"])
    assert row["data"] == JPEG
    assert row["hubspot_status"] == "uploaded"
    assert row["hubspot_file_id"] == "987"

    extraction = fetch_extraction(clean_db, body["id"])
    assert {k: extraction[k] for k in SAMPLE_VALUES} == SAMPLE_VALUES
    assert extraction["status"] == "succeeded"

    (req,) = seen
    assert req.url.path == "/files/v3/files"
    assert req.headers["authorization"] == "Bearer test-token"
    assert b'name="folderPath"\r\n\r\n/test-folder' in req.content
    assert json.dumps({"access": "PRIVATE"})[1:-1].encode() in req.content


def test_hubspot_failure_still_returns_200_and_keeps_row(
    db_client: TestClient, clean_db: str
) -> None:
    use_hubspot(db_client, lambda _: httpx.Response(500, json={"message": "boom"}), [])

    res = post_file(db_client, JPEG)

    assert res.status_code == 200
    hubspot = res.json()["hubspot"]
    assert hubspot["status"] == "failed"
    assert "500" in hubspot["error"]
    assert fetch_upload(clean_db, res.json()["id"])["data"] == JPEG


def test_hubspot_unreachable_is_recorded(db_client: TestClient) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    use_hubspot(db_client, down, [])
    res = post_file(db_client, JPEG)
    assert res.status_code == 200
    assert res.json()["hubspot"]["status"] == "failed"


def test_no_token_skips_hubspot(db_client: TestClient, clean_db: str) -> None:
    res = post_file(db_client, PNG, name="card.png")
    assert res.status_code == 200
    assert res.json()["hubspot"]["status"] == "skipped"
    assert res.json()["crm"]["status"] == "not_checked"
    assert res.json()["crm"]["reason"] == "no HubSpot token"
    assert res.json()["content_type"] == "image/png"
    assert fetch_upload(clean_db, res.json()["id"])["hubspot_status"] == "skipped"


def test_get_upload_reads_back_from_postgres(db_client: TestClient) -> None:
    created = post_file(db_client, JPEG).json()

    res = db_client.get(f"/api/uploads/{created['id']}")

    assert res.status_code == 200
    assert res.json() == created
    assert res.json()["contact"] == SAMPLE_CONTACT_JSON


def test_get_unknown_upload_404(db_client: TestClient) -> None:
    res = db_client.get("/api/uploads/00000000-0000-0000-0000-000000000000")
    assert res.status_code == 404
    assert res.json()["error"]["code"] == "upload_not_found"


def test_extractor_is_injectable_and_blanks_stay_blank(
    db_client: TestClient, clean_db: str
) -> None:
    class UnreadableEmail:
        name = "fake"

        async def extract(self, image: ValidatedImage) -> ExtractedContact:
            return ExtractedContact(first_name="Grace", last_name="Hopper", email=None)

    db_client.app.dependency_overrides[get_contact_extractor] = UnreadableEmail  # type: ignore[attr-defined]

    seen: list[httpx.Request] = []
    use_contacts(db_client, lambda _: httpx.Response(500), seen)
    photo = FIXTURES.joinpath("card_blurry_email.png").read_bytes()
    body = post_file(db_client, photo, "card_blurry_email.png").json()

    assert body["crm"]["status"] == "not_checked"
    assert body["crm"]["reason"] == "email missing or invalid"
    assert seen == []
    assert body["contact"]["extractor"] == "fake"
    assert body["contact"]["first_name"] == "Grace"
    assert body["contact"]["email"] is None
    assert fetch_extraction(clean_db, body["id"])["email"] is None


def test_content_type_comes_from_bytes_not_client(db_client: TestClient) -> None:
    res = db_client.post("/api/uploads", files={"file": ("x.jpg", PNG, "image/jpeg")})
    assert res.json()["content_type"] == "image/png"


def test_filename_is_sanitized(db_client: TestClient) -> None:
    res = post_file(db_client, JPEG, name="../../etc/passwd.jpg")
    assert res.json()["filename"] == "passwd.jpg"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("card.jpg", "card.jpg"),
        ("C:\\Users\\me\\card.jpg", "card.jpg"),
        ("../../x\x00y.jpg", "xy.jpg"),
        ("..", "upload"),
        ("", "upload"),
        (None, "upload"),
        ("a" * 300 + ".jpeg", "a" * 250 + ".jpeg"),
    ],
)
def test_sanitize_filename(raw: str | None, expected: str) -> None:
    assert sanitize_filename(raw) == expected


@pytest.mark.parametrize(
    ("head", "expected"),
    [
        (JPEG[:16], "image/jpeg"),
        (PNG[:16], "image/png"),
        (b"RIFF\x00\x00\x00\x00WEBPVP8 ", "image/webp"),
        (b"\x00\x00\x00\x18ftypheic\x00\x00", "image/heic"),
        (b"%PDF-1.7", None),
        (b"GIF89a", None),
    ],
)
def test_detect_image_type(head: bytes, expected: str | None) -> None:
    assert detect_image_type(head) == expected


def test_unsupported_type_rejected(client: TestClient) -> None:
    res = post_file(client, b"just some text pretending to be a jpeg", name="fake.jpg")
    assert res.status_code == 415
    assert res.json()["error"]["code"] == "unsupported_type"


def test_empty_file_rejected(client: TestClient) -> None:
    res = post_file(client, b"")
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "empty_file"


def test_missing_file_field_rejected(client: TestClient) -> None:
    res = client.post("/api/uploads", data={"nope": "x"})
    assert res.status_code == 422


def test_file_just_over_limit_rejected_by_validator(make_client: ClientFactory) -> None:
    client = make_client(max_upload_mb=1)
    res = post_file(client, JPEG[:4] + b"\x00" * (1024 * 1024 - 3))
    assert res.status_code == 413
    assert res.json()["error"]["code"] == "file_too_large"


def test_huge_request_rejected_by_content_length(make_client: ClientFactory) -> None:
    client = make_client(max_upload_mb=1)
    res = post_file(client, JPEG[:4] + b"\x00" * (2 * 1024 * 1024))
    assert res.status_code == 413
    assert res.json()["error"]["code"] == "file_too_large"


@pytest.mark.parametrize(
    ("hubspot_code", "status", "contact_id"),
    [(200, "matched", "42"), (404, "no_match", None), (500, "failed", None)],
)
def test_upload_persists_crm_lookup(
    db_client: TestClient, clean_db: str, hubspot_code: int, status: str, contact_id: str | None
) -> None:
    seen: list[httpx.Request] = []
    use_contacts(
        db_client,
        lambda _: (
            hubspot_contact_not_found()
            if hubspot_code == 404
            else httpx.Response(
                hubspot_code, json={"id": "42", "properties": {"email": SAMPLE_VALUES["email"]}}
            )
        ),
        seen,
    )
    photo = FIXTURES.joinpath("card_clear.png").read_bytes()
    response = post_file(db_client, photo, "card_clear.png")
    assert response.status_code == 200
    body = response.json()
    assert body["crm"]["status"] == status
    assert body["crm"]["contact_id"] == contact_id
    assert body["crm"]["email"] == SAMPLE_VALUES["email"]
    assert len(seen) == 1
    row = fetch_extraction(clean_db, body["id"])
    assert row["hubspot_lookup_status"] == status
    assert row["hubspot_contact_id"] == contact_id
    assert row["hubspot_lookup_error"] == body["crm"]["reason"]
    assert db_client.get(f"/api/uploads/{body['id']}").json()["crm"] == body["crm"]


def test_legacy_upload_has_no_crm_result(db_client: TestClient, clean_db: str) -> None:
    body = post_file(db_client, JPEG).json()

    async def clear_lookup() -> None:
        conn = await asyncpg.connect(asyncpg_dsn(clean_db))
        try:
            await conn.execute(
                "UPDATE contact_extractions SET hubspot_lookup_status = NULL "
                "WHERE upload_id = $1::uuid",
                body["id"],
            )
        finally:
            await conn.close()

    asyncio.run(clear_lookup())
    assert db_client.get(f"/api/uploads/{body['id']}").json()["crm"] is None


def fetch_save(database_url: str, upload_id: str) -> dict[str, Any]:
    return _fetch_row(
        database_url, "SELECT * FROM contact_saves WHERE upload_id = $1::uuid", upload_id
    )


# The sample extractor keeps no evidence, so Step 5 never writes it automatically. Tests that
# expect a write use this card instead: same values, every field read "clear".
CLEAR_CARD = ExtractedContact(
    **{k: v for k, v in SAMPLE_VALUES.items() if k != "extractor"},
    evidence={
        name: FieldEvidence("clear", value)
        for name, value in SAMPLE_VALUES.items()
        if name != "extractor"
    },
)


def use_extractor(client: TestClient, contact: ExtractedContact) -> None:
    class Fake:
        name = "fake"

        async def extract(self, image: ValidatedImage) -> ExtractedContact:
            return contact

    client.app.dependency_overrides[get_contact_extractor] = Fake  # type: ignore[attr-defined]


def existing_contact(**props: str | None) -> httpx.Response:
    return httpx.Response(
        200, json={"id": "42", "properties": {"email": SAMPLE_VALUES["email"], **props}}
    )


def test_sample_without_evidence_needs_review(db_client: TestClient, clean_db: str) -> None:
    db_client.app.state.hubspot_account_verified = True  # type: ignore[attr-defined]
    seen: list[httpx.Request] = []
    use_contacts(db_client, lambda _: hubspot_contact_not_found(), seen)

    body = post_file(db_client, JPEG).json()

    assert body["save"]["status"] == "needs_review"
    assert "no legibility evidence" in body["save"]["reason"]
    assert [r.method for r in seen] == ["GET"]  # the Step 4 lookup only, no write


def test_save_is_blocked_until_test_account_confirmed(db_client: TestClient, clean_db: str) -> None:
    """Tests run with environment=test, so startup never confirms the account."""
    use_extractor(db_client, CLEAR_CARD)
    seen: list[httpx.Request] = []
    use_contacts(db_client, lambda _: hubspot_contact_not_found(), seen)

    body = post_file(db_client, JPEG).json()

    assert body["save"]["status"] == "blocked"
    assert "HUBSPOT_PORTAL_ID" in body["save"]["reason"]
    assert [r.method for r in seen] == ["GET"]  # the Step 4 lookup only, no write
    assert fetch_save(clean_db, body["id"])["status"] == "blocked"


def test_upload_creates_contact_when_no_match(db_client: TestClient, clean_db: str) -> None:
    db_client.app.state.hubspot_account_verified = True  # type: ignore[attr-defined]
    use_extractor(db_client, CLEAR_CARD)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return hubspot_contact_not_found()
        return httpx.Response(201, json={"id": "77", "properties": {"email": "x"}})

    use_contacts(db_client, handler, seen)
    body = post_file(db_client, JPEG).json()

    assert body["save"]["status"] == "created"
    assert body["save"]["contact_id"] == "77"
    # Step 4 lookup, fresh lookup before the write, then the create.
    assert [r.method for r in seen] == ["GET", "GET", "POST"]
    row = fetch_save(clean_db, body["id"])
    assert (row["status"], row["hubspot_contact_id"]) == ("created", "77")
    assert db_client.get(f"/api/uploads/{body['id']}").json()["save"] == body["save"]


def test_upload_match_with_same_values_is_unchanged(db_client: TestClient, clean_db: str) -> None:
    db_client.app.state.hubspot_account_verified = True  # type: ignore[attr-defined]
    use_extractor(db_client, CLEAR_CARD)
    seen: list[httpx.Request] = []
    same = existing_contact(
        firstname="ADA",
        lastname="lovelace ",
        phone="15550100",
        jobtitle="head of engineering",
        website="https://example.com/",
    )
    use_contacts(db_client, lambda _: same, seen)

    body = post_file(db_client, JPEG).json()

    assert body["save"]["status"] == "unchanged"
    assert body["save"]["contact_id"] == "42"
    assert body["save"]["filled_fields"] == []
    assert body["save"]["conflicts"] == {}
    assert all(r.method == "GET" for r in seen)
    assert fetch_save(clean_db, body["id"])["status"] == "unchanged"


def test_upload_match_fills_blank_phone(db_client: TestClient, clean_db: str) -> None:
    db_client.app.state.hubspot_account_verified = True  # type: ignore[attr-defined]
    use_extractor(db_client, CLEAR_CARD)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "PATCH":
            return existing_contact(phone=SAMPLE_VALUES["phone"])
        return existing_contact(
            firstname="Ada",
            lastname="Lovelace",
            phone=None,
            jobtitle="Head of Engineering",
            website="www.example.com",
        )

    use_contacts(db_client, handler, seen)
    body = post_file(db_client, JPEG).json()

    assert body["save"]["status"] == "updated"
    assert body["save"]["filled_fields"] == ["phone"]
    patch = seen[-1]
    assert patch.method == "PATCH"
    assert json.loads(patch.content) == {"properties": {"phone": SAMPLE_VALUES["phone"]}}
    row = fetch_save(clean_db, body["id"])
    assert (row["status"], json.loads(row["filled_fields"])) == ("updated", ["phone"])
    assert db_client.get(f"/api/uploads/{body['id']}").json()["save"] == body["save"]


def test_upload_match_holds_conflicts(db_client: TestClient, clean_db: str) -> None:
    db_client.app.state.hubspot_account_verified = True  # type: ignore[attr-defined]
    use_extractor(db_client, CLEAR_CARD)
    seen: list[httpx.Request] = []
    use_contacts(
        db_client,
        lambda _: existing_contact(
            firstname="Ada",
            lastname="Lovelace",
            phone="+1 555 9999",
            jobtitle="CTO",
            website="www.example.com",
        ),
        seen,
    )

    body = post_file(db_client, JPEG).json()

    save = body["save"]
    assert save["status"] == "unchanged"
    # Only the uploaded value goes to the browser (no auth yet: 5b review #1).
    assert save["conflicts"] == {
        "phone": {"extracted": SAMPLE_VALUES["phone"]},
        "job_title": {"extracted": SAMPLE_VALUES["job_title"]},
    }
    assert "not changed: job title, phone" in save["reason"]
    assert all(r.method == "GET" for r in seen)  # conflicts are never written
    row = fetch_save(clean_db, body["id"])
    # HubSpot's values stay in the database for Step 7's review page.
    assert json.loads(row["conflicts"])["job_title"] == {
        "hubspot": "CTO",
        "extracted": SAMPLE_VALUES["job_title"],
    }
    assert db_client.get(f"/api/uploads/{body['id']}").json()["save"] == save


def test_unreadable_email_needs_review_and_writes_nothing(
    db_client: TestClient, clean_db: str
) -> None:
    db_client.app.state.hubspot_account_verified = True  # type: ignore[attr-defined]
    use_extractor(db_client, ExtractedContact(first_name="Grace", email=None))
    seen: list[httpx.Request] = []
    use_contacts(db_client, lambda _: httpx.Response(500), seen)

    body = post_file(db_client, JPEG).json()

    assert body["save"]["status"] == "needs_review"
    assert body["save"]["reason"].startswith("email missing or invalid")
    assert seen == []


def test_pending_row_is_committed_before_hubspot_is_written(
    db_client: TestClient, clean_db: str
) -> None:
    """5b review #2: the intent row must exist before the HubSpot write, not after."""
    db_client.app.state.hubspot_account_verified = True  # type: ignore[attr-defined]
    statuses_during_create: list[list[str]] = []

    def read_statuses() -> list[str]:
        async def q() -> list[str]:
            conn = await asyncpg.connect(asyncpg_dsn(clean_db))
            try:
                return [r["status"] for r in await conn.fetch("SELECT status FROM contact_saves")]
            finally:
                await conn.close()

        # The handler runs inside the app's event loop, so query from another thread.
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, q()).result()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            statuses_during_create.append(read_statuses())
            return httpx.Response(201, json={"id": "77", "properties": {"email": "x"}})
        return hubspot_contact_not_found()

    use_extractor(db_client, CLEAR_CARD)
    use_contacts(db_client, handler, [])
    body = post_file(db_client, JPEG).json()

    assert statuses_during_create == [["pending"]]
    assert body["save"]["status"] == "created"
    assert fetch_save(clean_db, body["id"])["status"] == "created"
