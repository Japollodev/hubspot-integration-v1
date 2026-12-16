"""Step 6a: what the PDF says, decided from the same UploadResponse the page shows."""

from datetime import UTC, datetime

import pytest

from app.services.pdf.summary import Row, build_summary
from tests.pdf_fixtures import RECORD_URL, response

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)


def rows(rs: list[Row]) -> dict[str, str]:
    return {r.label: r.value for r in rs}


@pytest.mark.parametrize("status", ["created", "updated", "unchanged"])
def test_record_link_when_confirmed(status: str) -> None:
    s = build_summary(
        response(save={"status": status, "filled_fields": ["phone"]}), generated_at=NOW
    )
    assert s.record_link is not None
    assert s.record_link.url == RECORD_URL
    assert s.record_link.text == "Open contact #77 in HubSpot"


@pytest.mark.parametrize("status", ["needs_review", "blocked", "failed", "pending", "skipped"])
def test_no_record_link_unless_confirmed(status: str) -> None:
    s = build_summary(response(save={"status": status, "reason": "x"}), generated_at=NOW)
    assert s.record_link is None
    assert s.no_link_reason == "No HubSpot record yet."


def test_confirmed_without_portal_id_explains_missing_link() -> None:
    s = build_summary(response(save={"record_url": None}), generated_at=NOW)
    assert s.record_link is None
    assert "HUBSPOT_PORTAL_ID" in (s.no_link_reason or "")


def test_status_wording_matches_the_page() -> None:
    s = build_summary(
        response(save={"status": "updated", "filled_fields": ["phone", "job_title"]}),
        generated_at=NOW,
    )
    assert rows(s.hubspot_rows) == {
        "Lookup": "New contact (not in HubSpot yet)",
        "Save": "Updated contact #77: filled phone, job title",
    }


def test_corrections_only_when_present_and_blank_shown() -> None:
    assert build_summary(response(), generated_at=NOW).corrections == []
    s = build_summary(
        response(save={"corrections": {"phone": {"extracted": None, "confirmed": "+1 555 0100"}}}),
        generated_at=NOW,
    )
    assert rows(s.corrections) == {"Phone": "(blank) → +1 555 0100"}
    phone = next(r for r in s.contact_rows if r.label == "Phone")
    assert (phone.value, phone.detail) == ("+1 555 0100", "Corrected on the review page")


def test_conflicts_never_include_hubspot_values() -> None:
    s = build_summary(
        response(save={"status": "unchanged", "conflicts": {"job_title": {"extracted": "CTO"}}}),
        generated_at=NOW,
    )
    assert [(r.label, r.value) for r in s.conflicts] == [("Job title", "CTO")]


def test_website_is_text_not_a_link() -> None:
    s = build_summary(response(contact={"website": "javascript:alert(1)"}), generated_at=NOW)
    assert rows(s.contact_rows)["Website"] == "javascript:alert(1)"
    assert s.record_link is not None and s.record_link.url == RECORD_URL  # the only link


def test_unclear_field_shows_what_was_read() -> None:
    s = build_summary(
        response(
            contact={
                "phone": None,
                "evidence": {"phone": {"legibility": "partial", "source_text": "555-01?"}},
            }
        ),
        generated_at=NOW,
    )
    phone = next(r for r in s.contact_rows if r.label == "Phone")
    assert phone.value == "(blank)"
    assert phone.detail == "Partly readable — read as “555-01?”"


def test_stored_note_text_is_used() -> None:
    s = build_summary(
        response(save={"note_text": "Handwritten notes upload\nUploaded x\n- call Tuesday"}),
        generated_at=NOW,
    )
    assert s.note_heading == "Handwritten notes upload"
    assert s.note_lines == ["Uploaded x", "- call Tuesday"]
    assert s.note_status == "Note added to the timeline"
    assert s.note_reconstructed is False


def test_reused_note_wording() -> None:
    s = build_summary(response(save={"note_reused": True}), generated_at=NOW)
    assert s.note_status == "Note already on the timeline"


def test_old_rows_rebuild_the_note() -> None:
    s = build_summary(
        response(
            save={
                "note_text": None,
                "corrections": {
                    "notes": {"extracted": "a", "confirmed": "call Tuesday\nsend deck"}
                },
            },
            contact={"source_kind": "handwritten_notes", "notes": "a"},
        ),
        generated_at=NOW,
    )
    assert s.note_reconstructed is True
    assert s.note_heading == "Handwritten notes upload"
    assert s.note_lines == ["- call Tuesday", "- send deck"]


def test_confirmed_save_without_note() -> None:
    s = build_summary(
        response(save={"note_id": None, "note_text": None, "reason": "note not saved: 403"}),
        generated_at=NOW,
    )
    assert s.note_status == "No note was added: note not saved: 403"
    assert s.note_heading is None
    no_reason = build_summary(
        response(save={"note_id": None, "note_text": None, "reason": None}), generated_at=NOW
    )
    assert no_reason.note_status == "No note was added"


def test_failed_extraction_and_missing_save_still_summarize() -> None:
    s = build_summary(
        response(contact={"status": "failed", "error": "OpenAI timed out."}, no_save=True),
        generated_at=NOW,
    )
    assert s.extraction_problem == "Contact extraction failed: OpenAI timed out."
    assert rows(s.hubspot_rows)["Save"] == "Not recorded (upload predates saving)"
    assert s.record_link is None

    s = build_summary(response(no_contact=True), generated_at=NOW)
    assert s.extraction_problem == "No contact was extracted from this upload."
    assert s.contact_rows == []


def test_upload_rows() -> None:
    s = build_summary(response(), generated_at=NOW)
    assert rows(s.upload_rows)["Uploaded"] == "2026-12-16 10:00 UTC"
    assert rows(s.upload_rows)["Type"] == "image/png, 35.8 KB"
    assert rows(s.upload_rows)["Upload kind"] == "Business card"
    assert s.generated_at == "2026-12-16 12:00 UTC"


def test_notes_correction_points_to_the_timeline_note() -> None:
    """6a review #1: multi-line notes don't get squeezed into one corrections row."""
    s = build_summary(
        response(
            save={
                "corrections": {
                    "notes": {"extracted": "call Tusday", "confirmed": "call Tuesday\nsend deck"},
                    "phone": {"extracted": None, "confirmed": "+1 555 0100"},
                }
            }
        ),
        generated_at=NOW,
    )
    assert rows(s.corrections) == {
        "Notes": "Edited on the review page (see Timeline note)",
        "Phone": "(blank) \u2192 +1 555 0100",
    }


@pytest.mark.parametrize(
    ("evidence", "expected"),
    [
        ({"legibility": "absent"}, "Not on the card"),
        ({"legibility": "absent", "source_text": "x"}, "Not on the card"),
        (
            {"legibility": "unreadable", "source_text": "ada.lov??@", "note": "blurred"},
            "Unreadable \u2014 read as \u201cada.lov??@\u201d (blurred)",
        ),
        ({"legibility": "partial", "note": "cut off"}, "Partly readable (cut off)"),
    ],
)
def test_blank_field_evidence_matches_the_page(evidence: dict[str, str], expected: str) -> None:
    """6a review #3: same text as evidenceText in features/upload/evidence.ts."""
    s = build_summary(
        response(contact={"email": None, "evidence": {"email": evidence}}), generated_at=NOW
    )
    email = next(r for r in s.contact_rows if r.label == "Email")
    assert (email.value, email.detail) == ("(blank)", expected)


def test_filled_field_shows_its_status_label() -> None:
    s = build_summary(response(), generated_at=NOW)
    phone = next(r for r in s.contact_rows if r.label == "Phone")
    assert phone.detail == "Read clearly"
