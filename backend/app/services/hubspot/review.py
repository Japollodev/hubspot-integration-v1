"""Step 5c: validate the values a person confirmed on the review page.

Confirmed values are trusted as "clear" (a person read them against the photo), but they are
still untrusted input: every value is checked again before anything is written, and a bad one
is answered with a 422 that names the field, never quietly "fixed".
"""

from collections.abc import Mapping
from dataclasses import dataclass

from app.core.errors import AppError
from app.schemas.contacts import ReviewSaveRequest
from app.services.extraction.base import (
    CONTACT_FIELDS,
    NOTES_FIELD,
    ExtractedContact,
    FieldEvidence,
    SourceKind,
)
from app.services.extraction.openai_extractor import MAX_NOTES_CHARS, WEBSITE_SHAPE, clean_notes
from app.services.hubspot.email import normalize_email
from app.services.hubspot.save import MAX_LENGTHS, value_problem

# Without these the save button stays disabled on the page, and the API agrees.
REQUIRED_FIELDS: tuple[str, ...] = ("email", "phone")


@dataclass(frozen=True)
class ConfirmedValues:
    values: dict[str, str | None]  # CONTACT_FIELDS -> trimmed value or None
    notes: str | None

    def as_contact(self, source_kind: SourceKind) -> ExtractedContact:
        """Every value a person confirmed counts as read `clear`."""
        evidence = {
            name: FieldEvidence("clear", value) for name, value in self.values.items() if value
        }
        return ExtractedContact(
            **self.values,
            source_kind=source_kind,
            notes=self.notes,
            evidence=evidence,
        )


def _single_line(value: str | None) -> str | None:
    text = " ".join(value.split()) if value else ""
    return text or None


def validate_review(body: ReviewSaveRequest) -> ConfirmedValues:
    """Raise AppError(422) naming every bad field, or return the cleaned values."""
    errors: dict[str, str] = {}
    values: dict[str, str | None] = {}
    for name in CONTACT_FIELDS:
        # Line breaks and tabs become spaces; other control characters are caught below.
        value = _single_line(getattr(body, name))
        values[name] = value
        label = name.replace("_", " ")
        if value is None:
            if name in REQUIRED_FIELDS:
                errors[name] = f"Enter the {label}."
            continue
        if len(value) > MAX_LENGTHS[name]:
            errors[name] = f"Keep the {label} under {MAX_LENGTHS[name]} characters."
        elif name == "email" and normalize_email(value) is None:
            errors[name] = "Enter a valid email address."
        elif name == "website" and not WEBSITE_SHAPE.match(value):
            errors[name] = "Enter a website like www.example.com."
        elif (problem := value_problem(name, value)) is not None:
            errors[name] = problem[0].upper() + problem[1:] + "."

    notes = clean_notes(body.notes)
    if body.notes and len(body.notes) > MAX_NOTES_CHARS:
        errors[NOTES_FIELD] = f"Keep the notes under {MAX_NOTES_CHARS:,} characters."

    if errors:
        raise AppError(
            "Check the highlighted fields.",
            code="invalid_review",
            status_code=422,
            details={"fields": errors},
        )
    return ConfirmedValues(values=values, notes=notes)


def find_corrections(
    extracted: Mapping[str, str | None], confirmed: ConfirmedValues
) -> dict[str, dict[str, str | None]]:
    """{field: {"extracted", "confirmed"}} for every value the person changed.

    Whitespace-only differences don't count (the page trims what it sends).
    """
    after: dict[str, str | None] = {**confirmed.values, NOTES_FIELD: confirmed.notes}
    corrections: dict[str, dict[str, str | None]] = {}
    for name, new in after.items():
        old = extracted.get(name)
        old_key = (clean_notes(old) if name == NOTES_FIELD else _single_line(old)) or None
        if old_key != new:
            corrections[name] = {"extracted": old, "confirmed": new}
    return corrections
