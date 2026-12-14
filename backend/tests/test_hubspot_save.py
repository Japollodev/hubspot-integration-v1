import asyncio
import json
from collections.abc import Callable

import httpx
import pytest

from app.db.models import ContactSaveStatus
from app.services.extraction import ExtractedContact, FieldEvidence
from app.services.hubspot.contacts import HubSpotContactsClient
from app.services.hubspot.save import (
    SaveOutcome,
    contact_properties,
    review_reasons,
    save_contact,
)
from tests.conftest import hubspot_contact_not_found

Handler = Callable[[httpx.Request], httpx.Response]

ADA = ExtractedContact(
    first_name="Ada",
    last_name="Lovelace",
    email=" Ada.Lovelace@Example.com ",
    phone="+1 555 0100",
    job_title=None,
    evidence={
        "first_name": FieldEvidence("clear", "Ada"),
        "email": FieldEvidence("clear", "Ada.Lovelace@Example.com"),
        "job_title": FieldEvidence("absent"),
    },
)


def contact_json(contact_id: str = "42", **props: str) -> dict[str, object]:
    return {"id": contact_id, "properties": {"email": "ada.lovelace@example.com", **props}}


def run_save(
    handler: Handler | None, contact: ExtractedContact = ADA, *, verified: bool = True
) -> tuple[SaveOutcome, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def recording(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert handler is not None
        return handler(request)

    async def run() -> SaveOutcome:
        async with httpx.AsyncClient(
            base_url="https://api.hubapi.test", transport=httpx.MockTransport(recording)
        ) as http:
            client = None if handler is None else HubSpotContactsClient(http, token="t")  # noqa: S106
            return await save_contact(client, contact, verified=verified)

    return asyncio.run(run()), seen


# --- clear-case gate -------------------------------------------------------------------------


def test_clear_card_has_no_review_reasons() -> None:
    assert review_reasons(ADA) == []


@pytest.mark.parametrize(
    ("contact", "reason"),
    [
        (ExtractedContact(first_name="Ada"), "email missing or invalid"),
        (ExtractedContact(email="not-an-email"), "email missing or invalid"),
        (
            ExtractedContact(
                email="ada@example.com",
                evidence={"phone": FieldEvidence("partial", "555-01?-2000")},
            ),
            "phone is partial",
        ),
        (
            ExtractedContact(
                email="ada@example.com",
                evidence={"job_title": FieldEvidence("unreadable")},
            ),
            "job title is unreadable",
        ),
    ],
)
def test_uncertain_extractions_need_review(contact: ExtractedContact, reason: str) -> None:
    assert reason in review_reasons(contact)
    outcome, seen = run_save(lambda _: httpx.Response(500), contact)
    assert outcome.status == ContactSaveStatus.NEEDS_REVIEW
    assert reason in (outcome.reason or "")
    assert seen == []  # never touches HubSpot


def test_contact_properties_maps_fields_and_skips_blanks() -> None:
    assert contact_properties(ADA) == {
        "firstname": "Ada",
        "lastname": "Lovelace",
        "email": "ada.lovelace@example.com",
        "phone": "+1 555 0100",
    }


# --- write gate --------------------------------------------------------------------------------


def test_no_token_is_blocked() -> None:
    outcome, _ = run_save(None)
    assert outcome == SaveOutcome(ContactSaveStatus.BLOCKED, reason="no HubSpot token")


def test_unconfirmed_account_is_blocked_without_any_call() -> None:
    outcome, seen = run_save(lambda _: httpx.Response(200, json=contact_json()), verified=False)
    assert outcome.status == ContactSaveStatus.BLOCKED
    assert "HUBSPOT_PORTAL_ID" in (outcome.reason or "")
    assert seen == []


# --- create / match --------------------------------------------------------------------------


def test_no_match_creates_contact() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return hubspot_contact_not_found()
        return httpx.Response(201, json=contact_json("77"))

    outcome, seen = run_save(handler)

    assert outcome == SaveOutcome(ContactSaveStatus.CREATED, contact_id="77")
    lookup, create = seen
    assert lookup.method == "GET"  # fresh lookup right before the write
    assert create.method == "POST"
    assert create.url.path == "/crm/v3/objects/contacts"
    assert json.loads(create.content) == {"properties": contact_properties(ADA)}


def test_match_does_not_write() -> None:
    outcome, seen = run_save(lambda _: httpx.Response(200, json=contact_json("42")))
    assert outcome == SaveOutcome(ContactSaveStatus.UNCHANGED, contact_id="42")
    assert [r.method for r in seen] == ["GET"]


def test_409_returns_existing_contact_not_a_duplicate() -> None:
    lookups = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal lookups
        if request.method == "GET":
            lookups += 1
            # First lookup: not there yet. After the 409: someone else created it.
            if lookups == 1:
                return hubspot_contact_not_found()
            return httpx.Response(200, json=contact_json("99"))
        return httpx.Response(409, json={"message": "Contact already exists. Existing ID: 99"})

    outcome, seen = run_save(handler)

    assert outcome == SaveOutcome(ContactSaveStatus.UNCHANGED, contact_id="99")
    assert [r.method for r in seen] == ["GET", "POST", "GET"]


@pytest.mark.parametrize(
    ("handler", "message"),
    [
        (lambda _: httpx.Response(500), "500"),
        (
            lambda r: (
                hubspot_contact_not_found() if r.method == "GET" else httpx.Response(403, json={})
            ),
            "crm.objects.contacts.write",
        ),
        (
            lambda r: (
                hubspot_contact_not_found()
                if r.method == "GET"
                else httpx.Response(400, json={"message": "Property values were not valid"})
            ),
            "Property values were not valid",
        ),
    ],
)
def test_hubspot_errors_are_failed_not_raised(handler: Handler, message: str) -> None:
    outcome, _ = run_save(handler)
    assert outcome.status == ContactSaveStatus.FAILED
    assert message in (outcome.reason or "")


def test_transport_error_during_create_is_failed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return hubspot_contact_not_found()
        raise httpx.ReadTimeout("slow", request=request)

    outcome, _ = run_save(handler)
    assert outcome.status == ContactSaveStatus.FAILED
    assert "ReadTimeout" in (outcome.reason or "")


def test_unclear_website_is_left_blank_not_held_for_review() -> None:
    contact = ExtractedContact(
        email="ada@example.com",
        website=None,
        evidence={"website": FieldEvidence("partial", "www.exa?ple.com")},
    )
    assert review_reasons(contact) == []


def test_website_is_written_when_present() -> None:
    contact = ExtractedContact(email="ada@example.com", website="www.example.com")
    assert contact_properties(contact)["website"] == "www.example.com"
