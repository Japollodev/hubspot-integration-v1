import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import pytest

from app.db.models import ContactSaveStatus
from app.services.extraction import ExtractedContact, FieldEvidence
from app.services.extraction.sample import SAMPLE_HANDWRITTEN
from app.services.hubspot.contacts import HubSpotContactsClient
from app.services.hubspot.notes import NOTES_PATH, HubSpotNotesClient
from app.services.hubspot.save import (
    NoteRequest,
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
    source_kind="business_card",
    evidence={
        "first_name": FieldEvidence("clear", "Ada"),
        "last_name": FieldEvidence("clear", "Lovelace"),
        "email": FieldEvidence("clear", "Ada.Lovelace@Example.com"),
        "phone": FieldEvidence("clear", "+1 555 0100"),
        "job_title": FieldEvidence("absent"),
    },
)


def clear(**values: str) -> ExtractedContact:
    """A business card where every given value was read clearly."""
    return ExtractedContact(
        **values,
        source_kind="business_card",
        evidence={name: FieldEvidence("clear", value) for name, value in values.items()},
    )


def contact_json(contact_id: str = "42", **props: str | None) -> dict[str, object]:
    return {"id": contact_id, "properties": {"email": "ada.lovelace@example.com", **props}}


def run_save(
    handler: Handler | None,
    contact: ExtractedContact = ADA,
    *,
    verified: bool = True,
    note: NoteRequest | None = None,
    reviewed: bool = False,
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
            notes = None if handler is None else HubSpotNotesClient(http, token="t")  # noqa: S106
            return await save_contact(
                client, contact, verified=verified, notes=notes, note=note, reviewed=reviewed
            )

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


def test_match_with_same_values_is_unchanged() -> None:
    same = contact_json("42", firstname="ADA", lastname="lovelace", phone="15550100")
    outcome, seen = run_save(lambda _: httpx.Response(200, json=same))
    assert outcome == SaveOutcome(ContactSaveStatus.UNCHANGED, contact_id="42")
    assert [r.method for r in seen] == ["GET"]


def test_match_fills_only_blank_fields() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "PATCH":
            return httpx.Response(200, json=contact_json("42", phone="+1 555 0100"))
        return httpx.Response(
            200, json=contact_json("42", firstname="Ada", lastname=None, phone="")
        )

    outcome, seen = run_save(handler)

    assert outcome == SaveOutcome(
        ContactSaveStatus.UPDATED, contact_id="42", filled_fields=["last_name", "phone"]
    )
    get, patch = seen
    assert get.method == "GET"
    assert patch.method == "PATCH"
    assert patch.url.path == "/crm/v3/objects/contacts/42"
    assert json.loads(patch.content) == {
        "properties": {"lastname": "Lovelace", "phone": "+1 555 0100"}
    }


def test_conflicts_are_recorded_and_never_sent() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "PATCH":
            return httpx.Response(200, json=contact_json("42"))
        return httpx.Response(
            200,
            json=contact_json("42", firstname="Augusta", lastname=None, phone="+1 555 9999"),
        )

    outcome, seen = run_save(handler)

    assert outcome.status == ContactSaveStatus.UPDATED  # the safe fill still goes through
    assert outcome.filled_fields == ["last_name"]
    assert outcome.conflicts == {
        "first_name": {"hubspot": "Augusta", "extracted": "Ada"},
        "phone": {"hubspot": "+1 555 9999", "extracted": "+1 555 0100"},
    }
    assert outcome.reason == "differs from HubSpot, not changed: first name, phone"
    patch = seen[-1]
    assert json.loads(patch.content) == {"properties": {"lastname": "Lovelace"}}


def test_only_conflicts_is_unchanged_with_no_write() -> None:
    existing = contact_json("42", firstname="Ada", lastname="King", phone="+1 555 0100")
    outcome, seen = run_save(lambda _: httpx.Response(200, json=existing))
    assert outcome.status == ContactSaveStatus.UNCHANGED
    assert outcome.conflicts == {"last_name": {"hubspot": "King", "extracted": "Lovelace"}}
    assert [r.method for r in seen] == ["GET"]


def test_update_failure_is_failed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "PATCH":
            return httpx.Response(403, json={})
        return httpx.Response(200, json=contact_json("42"))

    outcome, _ = run_save(handler)
    assert outcome.status == ContactSaveStatus.FAILED
    assert "crm.objects.contacts.write" in (outcome.reason or "")


def test_409_returns_existing_contact_not_a_duplicate() -> None:
    lookups = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal lookups
        if request.method == "GET":
            lookups += 1
            # First lookup: not there yet. After the 409: someone else created it.
            if lookups == 1:
                return hubspot_contact_not_found()
            return httpx.Response(
                200,
                json=contact_json("99", firstname="Ada", lastname="Lovelace", phone="+1 555 0100"),
            )
        return httpx.Response(409, json={"message": "Contact already exists. Existing ID: 99"})

    outcome, seen = run_save(handler)

    # The 409 contact is treated as a match: same ID, no second create, same merge rules.
    assert outcome == SaveOutcome(ContactSaveStatus.UNCHANGED, contact_id="99")
    assert [r.method for r in seen] == ["GET", "POST", "GET"]


def test_409_then_fills_blanks_on_the_existing_contact() -> None:
    lookups = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal lookups
        if request.method == "GET":
            lookups += 1
            if lookups == 1:
                return hubspot_contact_not_found()
            return httpx.Response(200, json=contact_json("99", firstname="Ada", lastname=None))
        if request.method == "POST":
            return httpx.Response(409, json={"message": "Contact already exists. Existing ID: 99"})
        return httpx.Response(200, json=contact_json("99"))

    outcome, seen = run_save(handler)

    assert outcome.status == ContactSaveStatus.UPDATED
    assert outcome.contact_id == "99"
    assert outcome.filled_fields == ["last_name", "phone"]
    assert [r.method for r in seen] == ["GET", "POST", "GET", "PATCH"]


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
        source_kind="business_card",
        email="ada@example.com",
        website=None,
        evidence={
            "email": FieldEvidence("clear", "ada@example.com"),
            "website": FieldEvidence("partial", "www.exa?ple.com"),
        },
    )
    assert review_reasons(contact) == []


def test_website_is_written_when_present() -> None:
    contact = ExtractedContact(email="ada@example.com", website="www.example.com")
    assert contact_properties(contact)["website"] == "www.example.com"


def test_unclear_website_value_is_held() -> None:
    contact = ExtractedContact(
        source_kind="business_card",
        email="ada@example.com",
        website="www.exa?ple.com",
        evidence={
            "email": FieldEvidence("clear", "ada@example.com"),
            "website": FieldEvidence("partial", "www.exa?ple.com"),
        },
    )
    assert review_reasons(contact) == ["website is partial"]


# --- 5A review: allowlist + value checks ------------------------------------------------------


def test_value_without_evidence_needs_review() -> None:
    """H3: missing evidence must block the write, not count as clear."""
    contact = ExtractedContact(email="ada@example.com", phone="+1 555 0100")
    reasons = review_reasons(contact)
    assert "email has no legibility evidence" in reasons
    assert "phone has no legibility evidence" in reasons
    outcome, seen = run_save(lambda _: httpx.Response(500), contact)
    assert outcome.status == ContactSaveStatus.NEEDS_REVIEW
    assert seen == []


def test_value_with_absent_evidence_needs_review() -> None:
    contact = ExtractedContact(
        source_kind="business_card",
        email="ada@example.com",
        phone="+1 555 0100",
        evidence={
            "email": FieldEvidence("clear"),
            "phone": FieldEvidence("absent"),
        },
    )
    assert review_reasons(contact) == ["phone is absent"]


def test_reason_is_not_repeated() -> None:
    contact = ExtractedContact(
        email="ada@example.com",
        phone="555-01?-2000",
        evidence={
            "email": FieldEvidence("clear"),
            "phone": FieldEvidence("partial", "555-01?-2000"),
        },
    )
    assert review_reasons(contact).count("phone is partial") == 1


@pytest.mark.parametrize(
    ("values", "reason"),
    [
        ({"job_title": "x" * 300}, "job title is too long"),
        ({"first_name": "Ada\x00"}, "first name contains control characters"),
        ({"phone": "call me maybe"}, "phone has unexpected characters"),
        ({"phone": "=1+2"}, "phone has unexpected characters"),
        ({"phone": "555-01"}, "phone has too few digits"),
    ],
)
def test_bad_values_need_review_without_any_call(values: dict[str, str], reason: str) -> None:
    """M1: card text is untrusted; odd values are held, never written."""
    contact = clear(email="ada@example.com", **values)
    assert reason in review_reasons(contact)
    outcome, seen = run_save(lambda _: httpx.Response(500), contact)
    assert outcome.status == ContactSaveStatus.NEEDS_REVIEW
    assert seen == []


def test_clear_helper_contact_is_a_clear_case() -> None:
    assert review_reasons(clear(email="ada@example.com", phone="+1 (555) 010-2000")) == []


def test_unexpected_error_is_failed_not_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    """M3: a bug past the HubSpot client still leaves a FAILED outcome, not a 500."""

    async def boom(self: HubSpotContactsClient, email: str) -> None:
        raise KeyError("surprise")

    monkeypatch.setattr(HubSpotContactsClient, "find_by_email", boom)
    outcome, _ = run_save(lambda _: httpx.Response(200, json=contact_json()))
    assert outcome == SaveOutcome(ContactSaveStatus.FAILED, reason="unexpected error while saving")


# --- 5c: notes and handwritten uploads ---------------------------------------------------------

NOTE = NoteRequest(
    body_html="<p>Business card upload</p>", timestamp=datetime(2026, 12, 14, tzinfo=UTC)
)


def create_then_note(request: httpx.Request) -> httpx.Response:
    if request.url.path == NOTES_PATH:
        return httpx.Response(201, json={"id": "n1"})
    if request.method == "GET":
        return hubspot_contact_not_found()
    return httpx.Response(201, json=contact_json("77"))


def test_note_is_added_after_create() -> None:
    outcome, seen = run_save(create_then_note, note=NOTE)
    assert outcome == SaveOutcome(ContactSaveStatus.CREATED, contact_id="77", note_id="n1")
    note_request = seen[-1]
    assert note_request.url.path == NOTES_PATH
    body = json.loads(note_request.content)
    assert body["associations"][0]["to"] == {"id": "77"}
    assert body["associations"][0]["types"][0]["associationTypeId"] == 202
    assert body["properties"]["hs_note_body"] == "<p>Business card upload</p>"


def test_note_is_added_when_unchanged() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == NOTES_PATH:
            return httpx.Response(201, json={"id": "n2"})
        return httpx.Response(
            200, json=contact_json(firstname="Ada", lastname="Lovelace", phone="+1 555 0100")
        )

    outcome, _ = run_save(handler, note=NOTE)
    assert (outcome.status, outcome.note_id) == (ContactSaveStatus.UNCHANGED, "n2")


def test_same_photo_reuses_its_note() -> None:
    """A repeat upload of the same bytes: same contact, no second note."""
    repeat = NoteRequest(NOTE.body_html, NOTE.timestamp, existing={"42": "n-first"})

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path != NOTES_PATH, "must not add a second note"
        return httpx.Response(
            200, json=contact_json(firstname="Ada", lastname="Lovelace", phone="+1 555 0100")
        )

    outcome, _ = run_save(handler, note=repeat)
    assert (outcome.status, outcome.contact_id, outcome.note_id) == (
        ContactSaveStatus.UNCHANGED,
        "42",
        "n-first",
    )
    assert outcome.note_reused is True  # the page says "already on the timeline"


def test_note_for_another_contact_is_not_reused() -> None:
    other = NoteRequest(NOTE.body_html, NOTE.timestamp, existing={"999": "n-other"})
    outcome, _ = run_save(create_then_note, note=other)
    assert (outcome.note_id, outcome.note_reused) == ("n1", False)


def test_note_failure_keeps_the_contact_status() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == NOTES_PATH:
            return httpx.Response(403, json={})
        return create_then_note(request)

    outcome, _ = run_save(handler, note=NOTE)
    assert outcome.status == ContactSaveStatus.CREATED
    assert outcome.contact_id == "77"
    assert outcome.note_id is None
    assert (outcome.reason or "").startswith("note not saved: HubSpot returned 403")


def test_note_failure_reason_is_added_to_conflicts() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == NOTES_PATH:
            return httpx.Response(500, json={})
        return httpx.Response(
            200, json=contact_json(firstname="Augusta", lastname="Lovelace", phone="+1 555 0100")
        )

    outcome, _ = run_save(handler, note=NOTE)
    assert outcome.status == ContactSaveStatus.UNCHANGED
    assert outcome.reason is not None
    assert "not changed: first name" in outcome.reason
    assert "; note not saved" in outcome.reason


@pytest.mark.parametrize("verified", [True, False])
def test_no_note_when_nothing_was_written(verified: bool) -> None:
    contact = ADA if not verified else ExtractedContact(email="ada@example.com")
    outcome, seen = run_save(create_then_note, contact, verified=verified, note=NOTE)
    assert outcome.status in (ContactSaveStatus.NEEDS_REVIEW, ContactSaveStatus.BLOCKED)
    assert outcome.note_id is None
    assert seen == []


def test_failed_save_adds_no_note() -> None:
    outcome, seen = run_save(lambda _: httpx.Response(500), note=NOTE)
    assert outcome.status == ContactSaveStatus.FAILED
    assert all(r.url.path != NOTES_PATH for r in seen)


def test_handwritten_upload_needs_review_without_any_call() -> None:
    clear_handwriting = ExtractedContact(
        email="grace@example.com",
        source_kind="handwritten_notes",
        evidence={"email": FieldEvidence("clear", "grace@example.com")},
    )
    assert review_reasons(clear_handwriting) == ["handwritten notes are reviewed before saving"]
    outcome, seen = run_save(create_then_note, clear_handwriting, note=NOTE)
    assert outcome.status == ContactSaveStatus.NEEDS_REVIEW
    assert seen == []


def test_unknown_upload_kind_needs_review() -> None:
    contact = ExtractedContact(
        email="ada@example.com", evidence={"email": FieldEvidence("clear", "ada@example.com")}
    )
    assert review_reasons(contact) == ["upload is not recognized as a business card"]


def test_reviewed_handwritten_upload_is_saved() -> None:
    confirmed = ExtractedContact(
        email="grace@example.com",
        phone="+1 555 010 2000",
        source_kind="handwritten_notes",
        evidence={
            "email": FieldEvidence("clear", "grace@example.com"),
            "phone": FieldEvidence("clear", "+1 555 010 2000"),
        },
    )
    assert review_reasons(confirmed, reviewed=True) == []
    outcome, _ = run_save(create_then_note, confirmed, note=NOTE, reviewed=True)
    assert outcome.status == ContactSaveStatus.CREATED


def test_reviewed_still_checks_values() -> None:
    confirmed = ExtractedContact(
        email="grace@example.com",
        phone="555-01",
        source_kind="handwritten_notes",
        evidence={
            "email": FieldEvidence("clear", "grace@example.com"),
            "phone": FieldEvidence("clear", "555-01"),
        },
    )
    assert review_reasons(confirmed, reviewed=True) == ["phone has too few digits"]


def test_unclear_notes_evidence_is_not_a_contact_field_reason() -> None:
    reasons = review_reasons(SAMPLE_HANDWRITTEN)
    assert "phone is partial" in reasons
    assert not any(r.startswith("notes") for r in reasons)


def test_note_text_is_kept_with_the_note() -> None:
    note = NoteRequest(NOTE.body_html, NOTE.timestamp, text="Business card upload\nUploaded x")
    outcome, _ = run_save(create_then_note, note=note)
    assert (outcome.note_id, outcome.note_text) == ("n1", "Business card upload\nUploaded x")


def test_reused_note_copies_its_text() -> None:
    repeat = NoteRequest(
        NOTE.body_html,
        NOTE.timestamp,
        existing={"42": "n-first"},
        text="new text, not sent",
        existing_text={"n-first": "Business card upload\nUploaded earlier"},
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json=contact_json(firstname="Ada", lastname="Lovelace", phone="+1 555 0100")
        )

    outcome, _ = run_save(handler, note=repeat)
    assert (outcome.note_id, outcome.note_reused) == ("n-first", True)
    assert outcome.note_text == "Business card upload\nUploaded earlier"
