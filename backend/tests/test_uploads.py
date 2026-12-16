import asyncio
import io
import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

import asyncpg  # type: ignore[import-untyped]
import httpx
import httpx2
import pypdf
import pytest
from fastapi.testclient import TestClient

from app.services.extraction import (
    ExtractedContact,
    ExtractionError,
    FieldEvidence,
    get_contact_extractor,
)
from app.services.extraction.sample import SAMPLE_HANDWRITTEN
from app.services.hubspot.contacts import HubSpotContactsClient, get_hubspot_contacts
from app.services.hubspot.notes import HubSpotNotesClient, get_hubspot_notes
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
    "source_kind": "business_card",
    "notes": None,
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


NOTES_PATH = "/crm/v3/objects/notes"


def note_created(_: httpx.Request) -> httpx.Response:
    return httpx.Response(201, json={"id": "n1", "properties": {}})


def use_contacts(
    client: TestClient,
    handler: Handler,
    seen: list[httpx.Request],
    *,
    notes: Handler = note_created,
) -> None:
    """Contacts AND notes on one mock transport; `seen` records both, in order."""

    def recording(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == NOTES_PATH:
            return notes(request)
        return handler(request)

    http = httpx.AsyncClient(
        base_url="https://api.hubapi.test", transport=httpx.MockTransport(recording)
    )
    fake = HubSpotContactsClient(http, token="test-token")  # noqa: S106
    fake_notes = HubSpotNotesClient(http, token="test-token")  # noqa: S106
    client.app.dependency_overrides[get_hubspot_contacts] = lambda: fake  # type: ignore[attr-defined]
    client.app.dependency_overrides[get_hubspot_notes] = lambda: fake_notes  # type: ignore[attr-defined]


def contact_calls(seen: list[httpx.Request]) -> list[httpx.Request]:
    return [r for r in seen if r.url.path != NOTES_PATH]


def note_calls(seen: list[httpx.Request]) -> list[httpx.Request]:
    return [r for r in seen if r.url.path == NOTES_PATH]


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
    source_kind="business_card",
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
    assert body["save"]["note_id"] == "n1"
    # Step 4 lookup, fresh lookup before the write, the create, then the note.
    assert [(r.method, r.url.path) for r in seen][2:] == [
        ("POST", "/crm/v3/objects/contacts"),
        ("POST", NOTES_PATH),
    ]
    assert [r.method for r in seen[:2]] == ["GET", "GET"]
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
    assert all(r.method == "GET" for r in contact_calls(seen))
    assert len(note_calls(seen)) == 1  # the upload still goes on the timeline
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
    patch = contact_calls(seen)[-1]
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
    assert all(r.method == "GET" for r in contact_calls(seen))  # conflicts are never written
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
    use_extractor(
        db_client, ExtractedContact(first_name="Grace", email=None, source_kind="business_card")
    )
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
        if request.method == "POST":  # the contact create (notes go to their own handler)
            statuses_during_create.append(read_statuses())
            return httpx.Response(201, json={"id": "77", "properties": {"email": "x"}})
        return hubspot_contact_not_found()

    use_extractor(db_client, CLEAR_CARD)
    use_contacts(db_client, handler, [])
    body = post_file(db_client, JPEG).json()

    assert statuses_during_create == [["pending"]]
    assert body["save"]["status"] == "created"
    assert fetch_save(clean_db, body["id"])["status"] == "created"


# --- Step 5c: notes, duplicate photos, handwritten review -------------------------------------

NOTES_PHOTO = FIXTURES.joinpath("notes_handwritten.png").read_bytes()

REVIEWED = {
    "first_name": "Grace",
    "last_name": "Hopper",
    "email": "grace.hopper@example.com",
    "phone": "555-010-2000",  # corrected: the photo's phone was smudged
    "job_title": "",
    "website": None,
    "notes": "- Met at the compilers meetup\n- Wants a demo <b>in</b> January",
}


def create_flow(request: httpx.Request) -> httpx.Response:
    """No match on lookup, then a successful create."""
    if request.method == "GET":
        return hubspot_contact_not_found()
    return httpx.Response(201, json={"id": "77", "properties": {"email": "x"}})


def upload_handwritten(client: TestClient, seen: list[httpx.Request]) -> dict[str, Any]:
    client.app.state.hubspot_account_verified = True  # type: ignore[attr-defined]
    use_extractor(client, SAMPLE_HANDWRITTEN)
    use_contacts(client, create_flow, seen)
    body: dict[str, Any] = post_file(client, NOTES_PHOTO, "notes_handwritten.png").json()
    return body


def test_note_body_links_the_uploaded_photo(db_client: TestClient) -> None:
    db_client.app.state.hubspot_account_verified = True  # type: ignore[attr-defined]
    use_extractor(db_client, CLEAR_CARD)
    use_hubspot(
        db_client,
        lambda _: httpx.Response(200, json={"id": "987", "url": "https://files.example/987"}),
        [],
    )
    seen: list[httpx.Request] = []
    use_contacts(db_client, create_flow, seen)

    body = post_file(db_client, JPEG).json()

    assert body["save"]["note_id"] == "n1"
    (note,) = note_calls(seen)
    html = json.loads(note.content)["properties"]["hs_note_body"]
    assert html.startswith("<p>Business card upload</p>")
    assert '<a href="https://files.example/987">' in html


def test_same_photo_twice_gives_same_contact_and_one_note(
    db_client: TestClient, clean_db: str
) -> None:
    db_client.app.state.hubspot_account_verified = True  # type: ignore[attr-defined]
    use_extractor(db_client, CLEAR_CARD)
    created = {"done": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            created["done"] = True
            return httpx.Response(201, json={"id": "77", "properties": {"email": "x"}})
        if not created["done"]:
            return hubspot_contact_not_found()
        return httpx.Response(
            200,
            json={
                "id": "77",
                "properties": {
                    "email": SAMPLE_VALUES["email"],
                    "firstname": "Ada",
                    "lastname": "Lovelace",
                    "phone": SAMPLE_VALUES["phone"],
                    "jobtitle": SAMPLE_VALUES["job_title"],
                    "website": SAMPLE_VALUES["website"],
                },
            },
        )

    seen: list[httpx.Request] = []
    use_contacts(db_client, handler, seen)

    first = post_file(db_client, JPEG).json()["save"]
    second = post_file(db_client, JPEG).json()["save"]

    assert (first["status"], first["contact_id"], first["note_id"]) == ("created", "77", "n1")
    assert (second["status"], second["contact_id"], second["note_id"]) == ("unchanged", "77", "n1")
    assert len(note_calls(seen)) == 1


def test_note_failure_keeps_created_and_records_it(db_client: TestClient, clean_db: str) -> None:
    db_client.app.state.hubspot_account_verified = True  # type: ignore[attr-defined]
    use_extractor(db_client, CLEAR_CARD)
    use_contacts(db_client, create_flow, [], notes=lambda _: httpx.Response(403, json={}))

    body = post_file(db_client, JPEG).json()

    assert body["save"]["status"] == "created"
    assert body["save"]["note_id"] is None
    assert body["save"]["reason"].startswith("note not saved")
    row = fetch_save(clean_db, body["id"])
    assert (row["status"], row["hubspot_note_id"]) == ("created", None)


def test_handwritten_upload_waits_for_review(db_client: TestClient, clean_db: str) -> None:
    seen: list[httpx.Request] = []
    body = upload_handwritten(db_client, seen)

    assert body["save"]["status"] == "needs_review"
    assert body["save"]["reason"].startswith("handwritten notes are reviewed before saving")
    assert all(r.method == "GET" for r in seen)  # the Step 4 lookup only: nothing written
    assert body["contact"]["source_kind"] == "handwritten_notes"
    assert body["contact"]["notes"] == SAMPLE_HANDWRITTEN.notes
    assert body["contact"]["evidence"]["phone"]["source_text"] == "555-01?-2000"
    row = fetch_extraction(clean_db, body["id"])
    assert (row["source_kind"], row["notes"]) == ("handwritten_notes", SAMPLE_HANDWRITTEN.notes)


def test_photo_endpoint_streams_the_bytes(db_client: TestClient) -> None:
    body = upload_handwritten(db_client, [])

    res = db_client.get(f"/api/uploads/{body['id']}/photo")

    assert res.status_code == 200
    assert res.content == NOTES_PHOTO
    assert res.headers["content-type"] == "image/png"
    assert res.headers["cache-control"] == "private, no-store"
    assert res.headers["x-content-type-options"] == "nosniff"


def test_photo_of_unknown_upload_404(db_client: TestClient) -> None:
    res = db_client.get("/api/uploads/00000000-0000-0000-0000-000000000000/photo")
    assert res.status_code == 404


@pytest.mark.parametrize(
    ("changes", "field", "message"),
    [
        ({"email": "grace.hopper@"}, "email", "valid email"),
        ({"email": "  "}, "email", "Enter the email"),
        ({"phone": "555-01"}, "phone", "too few digits"),
        ({"phone": "555010 x204"}, "phone", "too few digits"),
        ({"phone": "5550100 ext. 1234567"}, "phone", "unexpected characters"),
        ({"phone": None}, "phone", "Enter the phone"),
        ({"phone": "call me"}, "phone", "unexpected characters"),
        ({"job_title": "x" * 256}, "job_title", "under 255"),
        ({"website": "javascript:alert(1)"}, "website", "website like"),
        ({"first_name": "Gr\x00ace"}, "first_name", "control characters"),
    ],
)
def test_review_save_rejects_bad_values(
    db_client: TestClient, changes: dict[str, Any], field: str, message: str
) -> None:
    seen: list[httpx.Request] = []
    body = upload_handwritten(db_client, seen)
    seen.clear()

    res = db_client.post(f"/api/uploads/{body['id']}/save", json={**REVIEWED, **changes})

    assert res.status_code == 422
    error = res.json()["error"]
    assert error["code"] == "invalid_review"
    assert message in error["details"]["fields"][field]
    assert seen == []
    assert db_client.get(f"/api/uploads/{body['id']}").json()["save"]["status"] == "needs_review"


def test_review_save_needs_the_test_account(db_client: TestClient) -> None:
    body = upload_handwritten(db_client, [])
    db_client.app.state.hubspot_account_verified = False  # type: ignore[attr-defined]

    res = db_client.post(f"/api/uploads/{body['id']}/save", json=REVIEWED)

    assert res.status_code == 503
    assert res.json()["error"]["code"] == "hubspot_unverified"


@pytest.mark.parametrize("phone", ["555-010-2000", "555-010-2000 x204", "5550102000 ext. 12"])
def test_review_save_creates_contact_with_note_and_corrections(
    db_client: TestClient, clean_db: str, phone: str
) -> None:
    seen: list[httpx.Request] = []
    body = upload_handwritten(db_client, seen)
    seen.clear()

    res = db_client.post(f"/api/uploads/{body['id']}/save", json={**REVIEWED, "phone": phone})

    assert res.status_code == 200
    save = res.json()["save"]
    assert (save["status"], save["contact_id"], save["note_id"]) == ("created", "77", "n1")
    assert save["corrections"] == {
        "phone": {"extracted": None, "confirmed": phone},
        "notes": {
            "extracted": SAMPLE_HANDWRITTEN.notes,
            "confirmed": "Met at the compilers meetup\nWants a demo <b>in</b> January",
        },
    }
    lookup, create, note = seen
    assert (lookup.method, create.method) == ("GET", "POST")
    assert json.loads(create.content)["properties"] == {
        "firstname": "Grace",
        "lastname": "Hopper",
        "email": "grace.hopper@example.com",
        "phone": phone,
    }
    html = json.loads(note.content)["properties"]["hs_note_body"]
    assert html.startswith("<p>Handwritten notes upload</p>")
    assert "<li>Met at the compilers meetup</li>" in html
    assert "<li>Wants a demo &lt;b&gt;in&lt;/b&gt; January</li>" in html

    row = fetch_save(clean_db, body["id"])
    assert row["status"] == "created"
    assert set(json.loads(row["corrections"])) == {"phone", "notes"}
    assert db_client.get(f"/api/uploads/{body['id']}").json()["save"] == save


def test_second_review_save_returns_the_first_result(db_client: TestClient) -> None:
    seen: list[httpx.Request] = []
    body = upload_handwritten(db_client, seen)
    first = db_client.post(f"/api/uploads/{body['id']}/save", json=REVIEWED).json()
    seen.clear()

    again = db_client.post(
        f"/api/uploads/{body['id']}/save", json={**REVIEWED, "first_name": "Someone else"}
    )

    assert again.status_code == 200
    assert again.json()["save"] == first["save"]
    assert seen == []  # no second write, no second note


def test_discard_marks_skipped_and_writes_nothing(db_client: TestClient, clean_db: str) -> None:
    seen: list[httpx.Request] = []
    body = upload_handwritten(db_client, seen)
    seen.clear()

    res = db_client.post(f"/api/uploads/{body['id']}/discard")

    assert res.status_code == 200
    assert res.json()["save"]["status"] == "skipped"
    assert fetch_save(clean_db, body["id"])["status"] == "skipped"
    # A save after a discard returns the skipped result and writes nothing.
    after = db_client.post(f"/api/uploads/{body['id']}/save", json=REVIEWED)
    assert after.json()["save"]["status"] == "skipped"
    assert seen == []


def test_discard_does_not_undo_a_saved_contact(db_client: TestClient) -> None:
    db_client.app.state.hubspot_account_verified = True  # type: ignore[attr-defined]
    use_extractor(db_client, CLEAR_CARD)
    use_contacts(db_client, create_flow, [])
    body = post_file(db_client, JPEG).json()

    res = db_client.post(f"/api/uploads/{body['id']}/discard")

    assert res.json()["save"]["status"] == "created"


# --- 5c review fixes ---------------------------------------------------------------------


def _heic_photo() -> bytes:
    """A tiny real HEIC (the iPhone default), encoded on the fly."""
    import io

    import pillow_heif
    from PIL import Image

    pillow_heif.register_heif_opener()
    out = io.BytesIO()
    Image.new("RGB", (40, 30), "red").save(out, format="HEIF")
    return out.getvalue()


def test_heic_photo_is_shown_as_jpeg(db_client: TestClient) -> None:
    """5c review #1: browsers other than Safari can't show HEIC, so /photo converts it."""
    import io

    from PIL import Image

    db_client.app.state.hubspot_account_verified = True  # type: ignore[attr-defined]
    use_extractor(db_client, SAMPLE_HANDWRITTEN)
    use_contacts(db_client, create_flow, [])
    body = post_file(db_client, _heic_photo(), "IMG_0001.HEIC").json()
    assert body["content_type"] == "image/heic"  # the original is stored as uploaded

    res = db_client.get(f"/api/uploads/{body['id']}/photo")

    assert res.status_code == 200
    assert res.headers["content-type"] == "image/jpeg"
    assert res.headers["cache-control"] == "private, no-store"
    with Image.open(io.BytesIO(res.content)) as shown:
        assert (shown.format, shown.size) == ("JPEG", (40, 30))


def test_failed_review_save_can_be_tried_again(db_client: TestClient, clean_db: str) -> None:
    """5c review #2: a HubSpot error on the review save doesn't cost the person their typing."""
    seen: list[httpx.Request] = []
    body = upload_handwritten(db_client, seen)
    attempts = {"create": 0}

    def flaky_create(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return hubspot_contact_not_found()
        attempts["create"] += 1
        if attempts["create"] == 1:
            return httpx.Response(503, json={"message": "try later"})
        return httpx.Response(201, json={"id": "77", "properties": {"email": "x"}})

    use_contacts(db_client, flaky_create, seen)
    seen.clear()

    failed = db_client.post(f"/api/uploads/{body['id']}/save", json=REVIEWED).json()["save"]
    assert failed["status"] == "failed"
    assert note_calls(seen) == []  # no note for a contact that wasn't written

    # Discard must not relabel a failed save: Step 8 finds possible half-done writes by status.
    discarded = db_client.post(f"/api/uploads/{body['id']}/discard").json()["save"]
    assert discarded["status"] == "failed"

    retried = db_client.post(f"/api/uploads/{body['id']}/save", json=REVIEWED).json()["save"]
    assert (retried["status"], retried["contact_id"], retried["note_id"]) == ("created", "77", "n1")
    assert attempts["create"] == 2
    assert len(note_calls(seen)) == 1
    assert fetch_save(clean_db, body["id"])["status"] == "created"

    # And once it has saved, a further POST writes nothing.
    seen.clear()
    again = db_client.post(f"/api/uploads/{body['id']}/save", json=REVIEWED).json()["save"]
    assert again == retried
    assert seen == []


def test_retry_keeps_corrected_email_after_timeout(db_client: TestClient) -> None:
    seen: list[httpx.Request] = []
    body = upload_handwritten(db_client, seen)
    url = f"/api/uploads/{body['id']}/save"
    corrected = {**REVIEWED, "email": "corrected@example.com"}

    def timeout(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return hubspot_contact_not_found()
        raise httpx.ReadTimeout("lost response", request=request)

    use_contacts(db_client, timeout, seen)
    failed = db_client.post(url, json=corrected).json()["save"]
    assert failed["status"] == "failed"
    seen.clear()
    assert db_client.post(url, json=REVIEWED).status_code == 422
    assert seen == []
    assert db_client.get(f"/api/uploads/{body['id']}").json()["save"] == failed


def test_failed_business_card_save_is_not_reopened_for_review(db_client: TestClient) -> None:
    """Only handwritten uploads go through the review page in 5c (Step 7 adds the rest)."""
    db_client.app.state.hubspot_account_verified = True  # type: ignore[attr-defined]
    use_extractor(db_client, CLEAR_CARD)
    seen: list[httpx.Request] = []
    use_contacts(db_client, lambda _: httpx.Response(503, json={}), seen)
    body = post_file(db_client, JPEG).json()
    assert body["save"]["status"] == "failed"
    seen.clear()

    res = db_client.post(f"/api/uploads/{body['id']}/save", json=REVIEWED)

    assert res.json()["save"]["status"] == "failed"
    assert seen == []


def test_repeat_upload_says_its_note_was_reused(db_client: TestClient, clean_db: str) -> None:
    """5c review #3: the second upload of a photo points at the first note; it adds none."""
    db_client.app.state.hubspot_account_verified = True  # type: ignore[attr-defined]
    use_extractor(db_client, CLEAR_CARD)
    created = {"done": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            created["done"] = True
            return httpx.Response(201, json={"id": "77", "properties": {"email": "x"}})
        if not created["done"]:
            return hubspot_contact_not_found()
        props = {
            "email": SAMPLE_VALUES["email"],
            "firstname": "Ada",
            "lastname": "Lovelace",
            "phone": SAMPLE_VALUES["phone"],
            "jobtitle": SAMPLE_VALUES["job_title"],
            "website": SAMPLE_VALUES["website"],
        }
        return httpx.Response(200, json={"id": "77", "properties": props})

    use_contacts(db_client, handler, [])

    first = post_file(db_client, JPEG).json()
    second = post_file(db_client, JPEG).json()

    assert (first["save"]["note_id"], first["save"]["note_reused"]) == ("n1", False)
    assert (second["save"]["note_id"], second["save"]["note_reused"]) == ("n1", True)
    assert fetch_save(clean_db, second["id"])["note_reused"] is True
    assert db_client.get(f"/api/uploads/{second['id']}").json()["save"] == second["save"]


def test_review_note_is_dated_with_the_upload_time(db_client: TestClient, clean_db: str) -> None:
    """5c review #3: "Uploaded …" is when the photo came in, not when it was reviewed."""
    seen: list[httpx.Request] = []
    body = upload_handwritten(db_client, seen)
    # Pretend the photo was uploaded days before the review.
    _execute(
        clean_db,
        "UPDATE uploads SET created_at = '2026-12-01 09:30:00+00' WHERE id = $1::uuid",
        body["id"],
    )
    seen.clear()

    db_client.post(f"/api/uploads/{body['id']}/save", json=REVIEWED)

    (note,) = note_calls(seen)
    props = json.loads(note.content)["properties"]
    assert "<p>Uploaded 2026-12-01 09:30 UTC</p>" in props["hs_note_body"]
    assert not props["hs_timestamp"].startswith("2026-12-01")  # the timeline entry is the save


def _execute(database_url: str, sql: str, upload_id: str) -> None:
    async def _q() -> None:
        conn = await asyncpg.connect(asyncpg_dsn(database_url))
        try:
            await conn.execute(sql, upload_id)
        finally:
            await conn.close()

    asyncio.run(_q())


# --- Step 6b: PDF summary download ------------------------------------------------------------


def pdf_text(client: TestClient, upload_id: str) -> tuple[httpx2.Response, str]:
    res: httpx2.Response = client.get(f"/api/uploads/{upload_id}/summary.pdf")
    assert res.status_code == 200, res.text
    reader = pypdf.PdfReader(io.BytesIO(res.content))
    return res, "\n".join(page.extract_text() for page in reader.pages)


def pdf_links(content: bytes) -> list[str]:
    reader = pypdf.PdfReader(io.BytesIO(content))
    return [
        str(annot.get_object()["/A"]["/URI"])
        for page in reader.pages
        for annot in page.get("/Annots") or []
        if "/URI" in (annot.get_object().get("/A") or {})
    ]


def test_summary_pdf_headers_and_content(make_client: ClientFactory, clean_db: str) -> None:
    client = make_client(database_url=clean_db, hubspot_portal_id="123")
    client.app.state.hubspot_account_verified = True  # type: ignore[attr-defined]
    use_extractor(client, CLEAR_CARD)
    use_contacts(client, create_flow, [])
    body = post_file(client, JPEG).json()
    page = client.get(f"/api/uploads/{body['id']}").json()

    res, text = pdf_text(client, body["id"])

    assert res.headers["content-type"] == "application/pdf"
    assert res.headers["cache-control"] == "private, no-store"
    assert res.headers["x-content-type-options"] == "nosniff"
    day = page["uploaded_at"][:10]
    assert res.headers["content-disposition"] == (
        f'attachment; filename="contact-summary-lovelace-{day}.pdf"'
    )
    # Same data as the page.
    assert "Created contact #77" in text
    assert SAMPLE_VALUES["email"] in text
    assert "Business card upload" in text
    assert pdf_links(res.content) == [page["save"]["record_url"]]
    assert page["save"]["note_text"].startswith("Business card upload\nUploaded ")


def test_summary_pdf_unknown_upload_404(db_client: TestClient) -> None:
    res = db_client.get("/api/uploads/00000000-0000-0000-0000-000000000000/summary.pdf")
    assert res.status_code == 404
    assert res.json()["error"]["code"] == "upload_not_found"


def test_summary_pdf_filename_is_safe(db_client: TestClient) -> None:
    contact = replace(CLEAR_CARD, last_name='Ødegård/../x"\r\n')
    use_extractor(db_client, contact)
    body = post_file(db_client, JPEG).json()
    res = db_client.get(f"/api/uploads/{body['id']}/summary.pdf")
    assert 'filename="contact-summary-odegard-x-' in res.headers["content-disposition"]


def test_summary_pdf_held_conflict_shows_upload_value_only(db_client: TestClient) -> None:
    db_client.app.state.hubspot_account_verified = True  # type: ignore[attr-defined]
    use_extractor(db_client, CLEAR_CARD)
    use_contacts(
        db_client,
        lambda _: existing_contact(
            firstname="Ada",
            lastname="Lovelace",
            phone="+1 555 9999",
            jobtitle="CTO",
            website="www.example.com",
        ),
        [],
    )
    body = post_file(db_client, JPEG).json()

    _, text = pdf_text(db_client, body["id"])

    assert "Not changed (#42)" in text
    assert "Conflicts (not changed in HubSpot)" in text
    assert SAMPLE_VALUES["job_title"] in text
    assert "CTO" not in text and "+1 555 9999" not in text  # HubSpot's values stay private


def test_summary_pdf_after_review_save_shows_corrections_and_notes(
    db_client: TestClient,
) -> None:
    body = upload_handwritten(db_client, [])
    _, before = pdf_text(db_client, body["id"])
    assert "Needs review" in before

    db_client.post(f"/api/uploads/{body['id']}/save", json=REVIEWED)
    _, after = pdf_text(db_client, body["id"])  # built on request: reflects the save at once

    assert "Created contact #77" in after
    assert "Review corrections" in after
    assert "(blank) → 555-010-2000" in after
    assert "Edited on the review page (see Timeline note)" in after
    assert "Handwritten notes upload" in after
    assert "- Wants a demo <b>in</b> January" in after


def test_summary_pdf_for_failed_extraction(db_client: TestClient) -> None:
    class Failing:
        name = "fake"

        async def extract(self, image: ValidatedImage) -> ExtractedContact:
            raise ExtractionError("OpenAI timed out reading the photo.", code="openai_timeout")

    db_client.app.dependency_overrides[get_contact_extractor] = Failing  # type: ignore[attr-defined]
    body = post_file(db_client, JPEG).json()

    _, text = pdf_text(db_client, body["id"])

    assert "Contact extraction failed: OpenAI timed out reading the photo." in text
    assert "No HubSpot record yet." in text


def test_reused_note_copies_its_stored_text(db_client: TestClient, clean_db: str) -> None:
    db_client.app.state.hubspot_account_verified = True  # type: ignore[attr-defined]
    use_extractor(db_client, CLEAR_CARD)
    created = {"done": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            created["done"] = True
            return httpx.Response(201, json={"id": "77", "properties": {"email": "x"}})
        if not created["done"]:
            return hubspot_contact_not_found()
        # Same contact both times (id 77): reuse is keyed by contact ID (6b/6c review #2).
        return httpx.Response(
            200,
            json={
                "id": "77",
                "properties": {
                    "email": SAMPLE_VALUES["email"],
                    "firstname": "Ada",
                    "lastname": "Lovelace",
                    "phone": SAMPLE_VALUES["phone"],
                    "jobtitle": SAMPLE_VALUES["job_title"],
                    "website": SAMPLE_VALUES["website"],
                },
            },
        )

    use_contacts(db_client, handler, [])
    first = post_file(db_client, JPEG).json()["save"]
    second = post_file(db_client, JPEG).json()["save"]

    assert (second["contact_id"], second["note_id"]) == ("77", first["note_id"])
    assert second["note_reused"] is True  # precondition for the behaviour below
    assert first["note_text"] is not None
    assert second["note_text"] == first["note_text"]
