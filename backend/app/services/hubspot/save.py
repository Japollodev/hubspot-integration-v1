"""Step 5: write an extracted contact to HubSpot.

5a: create a contact when there is no match.
5b: on a match, fill fields that are blank in HubSpot and hold conflicts for review (merge.py).
5c: every write also adds one timeline note (notes.py). Handwritten notes are never written
    automatically; a person confirms them on the review page first (`reviewed=True`).

Rules that keep writes safe:
- Only a CLEAR case is written automatically. Anything uncertain is held as `needs_review`.
- Nothing is written unless startup confirmed the token belongs to the test account.
- The contact is looked up again right before writing. The Step 4 result stored on the
  extraction row can be stale (someone may have created the contact since).
- A value that differs from HubSpot is never overwritten; it is recorded as a conflict.
  Known gap (5b review #3): "blank" is decided from the lookup. If someone fills that field
  between our lookup and our PATCH (milliseconds), the PATCH overwrites it; HubSpot's v3 PATCH
  has no "only if still blank" option. Accepted for now. If bulk uploads arrive, process
  uploads for the same email one at a time (e.g. a Postgres advisory lock on the email).
- Never raises: every outcome is a `SaveOutcome` the caller stores and shows.
"""

import logging
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime

from app.db.models import ContactSaveStatus
from app.services.extraction import ExtractedContact
from app.services.extraction.base import OPTIONAL_FIELDS
from app.services.hubspot.contacts import FIELD_TO_PROPERTY, HubSpotContact, HubSpotContactsClient
from app.services.hubspot.email import normalize_email
from app.services.hubspot.merge import phone_base, plan_merge
from app.services.hubspot.notes import HubSpotNotesClient
from app.services.hubspot_files import HubSpotError

logger = logging.getLogger(__name__)

# Legibility values that mean "on the card, but we could not read it reliably".
UNCERTAIN = frozenset({"partial", "unreadable"})

# Matches the contact_extractions column sizes, so a value HubSpot accepts can always be stored.
MAX_LENGTHS: dict[str, int] = {
    "first_name": 255,
    "last_name": 255,
    "email": 320,
    "phone": 64,
    "job_title": 255,
    "website": 255,
}

# A phone is digits plus the usual separators, and has at least 7 digits.
_PHONE_CHARS = re.compile(r"^[0-9 +().\-]+$")
MIN_PHONE_DIGITS = 7


@dataclass(frozen=True)
class SaveOutcome:
    status: ContactSaveStatus
    contact_id: str | None = None
    filled_fields: list[str] = field(default_factory=list)
    conflicts: dict[str, dict[str, str]] = field(default_factory=dict)
    note_id: str | None = None
    # True when `note_id` is an earlier upload's note (same photo, same contact): no note was
    # added by this save.
    note_reused: bool = False
    # Plain text of the note (Step 6 PDF). None when no note, or a reused pre-Step-6 note.
    note_text: str | None = None
    reason: str | None = None


# Outcomes where a contact was written or confirmed, so a timeline note belongs on it.
NOTE_STATUSES = frozenset(
    {ContactSaveStatus.CREATED, ContactSaveStatus.UPDATED, ContactSaveStatus.UNCHANGED}
)


@dataclass(frozen=True)
class NoteRequest:
    """The note to add after a successful save (Step 5c)."""

    body_html: str
    timestamp: datetime
    # contact ID -> note ID already saved for an earlier upload of the SAME photo (sha256).
    # A repeat upload reuses that note instead of adding a second one.
    existing: Mapping[str, str] = field(default_factory=dict)
    # Plain text of this note, stored for the Step 6 PDF (see notes.build_note_text).
    text: str | None = None
    # note ID -> its stored plain text, for the reused case. Missing for pre-Step-6 rows.
    existing_text: Mapping[str, str] = field(default_factory=dict)


def _label(name: str) -> str:
    return name.replace("_", " ")


def value_problem(name: str, value: str) -> str | None:
    """Why a non-blank value is not safe to write as-is (None = fine).

    Card text is untrusted input. Values that don't look like the field are held for a human,
    never quietly "fixed".
    """
    if len(value) > MAX_LENGTHS.get(name, 255):
        return f"{_label(name)} is too long"
    if any(unicodedata.category(ch) == "Cc" for ch in value):
        return f"{_label(name)} contains control characters"
    if name == "phone":
        base = phone_base(value)
        if not _PHONE_CHARS.fullmatch(base):
            return "phone has unexpected characters"
        if sum(ch.isdigit() for ch in base) < MIN_PHONE_DIGITS:
            return "phone has too few digits"
    return None


def review_reasons(contact: ExtractedContact, *, reviewed: bool = False) -> list[str]:
    """Why this extraction is NOT a clear case. Empty list = safe to write automatically.

    Only a business card can be a clear case. Handwritten notes are where misreads happen, so
    they always need a person; `reviewed=True` means a person confirmed the values on the
    review page (Step 5c), which lifts that rule but not the value checks below.

    Allowlist: every non-blank value must have evidence saying it was read `clear`. A value
    with no evidence (e.g. an extractor that keeps none) is not trusted.

    A field that is simply absent from the card is fine. A field that is ON the card but was
    blurred, cut off or unreadable is not: writing the rest would silently drop it, and a
    misread email would create the wrong contact.
    """
    reasons: list[str] = []
    if not reviewed and contact.source_kind != "business_card":
        reasons.append(
            "handwritten notes are reviewed before saving"
            if contact.source_kind == "handwritten_notes"
            else "upload is not recognized as a business card"
        )
    if normalize_email(contact.email) is None:
        reasons.append("email missing or invalid")

    # On the card but unclear (the value itself was blanked by extraction).
    for name, evidence in sorted(contact.evidence.items()):
        if name in OPTIONAL_FIELDS or name not in FIELD_TO_PROPERTY:
            continue  # an unclear website is just left blank (extraction already blanked it)
        if evidence.legibility in UNCERTAIN:
            reasons.append(f"{_label(name)} is {evidence.legibility}")

    # Values we would write: each needs clear evidence and a sane shape.
    for name, value in contact.values().items():
        if value is None or not value.strip():
            continue
        seen = contact.evidence.get(name)
        if seen is None:
            reasons.append(f"{_label(name)} has no legibility evidence")
        elif seen.legibility != "clear":
            # A value whose own evidence says it wasn't read clearly (or was "absent": the
            # extractor contradicts itself). Skip it if the loop above already reported it.
            reason = f"{_label(name)} is {seen.legibility}"
            if reason not in reasons:
                reasons.append(reason)
        problem = value_problem(name, value.strip())
        if problem is not None:
            reasons.append(problem)
    return reasons


def contact_values(contact: ExtractedContact) -> dict[str, str]:
    """Non-blank fields keyed by OUR field names, trimmed, with the email normalized."""
    values: dict[str, str] = {}
    for name, value in contact.values().items():
        if value is None or not value.strip():
            continue
        if name == "email":
            normalized = normalize_email(value)
            if normalized is None:
                continue
            value = normalized
        values[name] = value.strip()
    return values


def to_properties(values: dict[str, str]) -> dict[str, str]:
    """Our field names -> HubSpot property names."""
    return {FIELD_TO_PROPERTY[name]: value for name, value in values.items()}


def contact_properties(contact: ExtractedContact) -> dict[str, str]:
    """HubSpot properties for the non-blank fields, with the email normalized."""
    return to_properties(contact_values(contact))


def _conflict_reason(conflicts: dict[str, dict[str, str]]) -> str | None:
    if not conflicts:
        return None
    names = ", ".join(_label(name) for name in sorted(conflicts))
    return f"differs from HubSpot, not changed: {names}"


async def _merge_into(
    client: HubSpotContactsClient, existing: HubSpotContact, values: dict[str, str]
) -> SaveOutcome:
    """5b: fill blanks on an existing contact; hold anything that differs."""
    plan = plan_merge(values, existing.properties)
    filled = sorted(plan.fills)
    if plan.fills:
        await client.update(existing.id, to_properties(plan.fills))
    return SaveOutcome(
        ContactSaveStatus.UPDATED if filled else ContactSaveStatus.UNCHANGED,
        contact_id=existing.id,
        filled_fields=filled,
        conflicts=plan.conflicts,
        reason=_conflict_reason(plan.conflicts),
    )


async def _add_note(
    notes: HubSpotNotesClient | None, outcome: SaveOutcome, note: NoteRequest | None
) -> SaveOutcome:
    """One note per save. A note failure never undoes the contact write."""
    if note is None or outcome.status not in NOTE_STATUSES or outcome.contact_id is None:
        return outcome
    reused = note.existing.get(outcome.contact_id)
    if reused is not None:
        # Same photo, same contact: no second note.
        return replace(
            outcome, note_id=reused, note_reused=True, note_text=note.existing_text.get(reused)
        )
    if notes is None:
        return _with_reason(outcome, "note not saved: no HubSpot token")
    try:
        note_id = await notes.create_note(outcome.contact_id, note.body_html, note.timestamp)
    except HubSpotError as exc:
        return _with_reason(outcome, f"note not saved: {exc}")
    except Exception:
        logger.exception("Unexpected error while adding the HubSpot note")
        return _with_reason(outcome, "note not saved: unexpected error")
    return replace(outcome, note_id=note_id, note_text=note.text)


def _with_reason(outcome: SaveOutcome, extra: str) -> SaveOutcome:
    reason = f"{outcome.reason}; {extra}" if outcome.reason else extra
    return replace(outcome, reason=reason)


async def save_contact(
    client: HubSpotContactsClient | None,
    contact: ExtractedContact,
    *,
    verified: bool,
    notes: HubSpotNotesClient | None = None,
    note: NoteRequest | None = None,
    reviewed: bool = False,
) -> SaveOutcome:
    """Write one contact (create, or fill blanks) and add its timeline note. Never raises.

    `reviewed=True`: a person confirmed these values on the review page (Step 5c).
    """
    try:
        outcome = await _save_contact(client, contact, verified=verified, reviewed=reviewed)
    except HubSpotError as exc:
        return SaveOutcome(ContactSaveStatus.FAILED, reason=str(exc))
    except Exception:
        # A bug or an unexpected response shape. Record it instead of failing the upload with a
        # 500 and no row (a write may already have happened; Step 8 retries rely on the row).
        logger.exception("Unexpected error while saving contact to HubSpot")
        return SaveOutcome(ContactSaveStatus.FAILED, reason="unexpected error while saving")
    return await _add_note(notes, outcome, note)


async def _save_contact(
    client: HubSpotContactsClient | None,
    contact: ExtractedContact,
    *,
    verified: bool,
    reviewed: bool = False,
) -> SaveOutcome:
    # 1. Uncertain extractions are never written automatically, whatever the account.
    reasons = review_reasons(contact, reviewed=reviewed)
    if reasons:
        return SaveOutcome(ContactSaveStatus.NEEDS_REVIEW, reason="; ".join(reasons))

    # 2. Write gate. Both checks happen before any HubSpot call.
    if client is None:
        return SaveOutcome(ContactSaveStatus.BLOCKED, reason="no HubSpot token")
    if not verified:
        return SaveOutcome(
            ContactSaveStatus.BLOCKED,
            reason="HubSpot test account not confirmed (set HUBSPOT_PORTAL_ID)",
        )

    values = contact_values(contact)
    email = values["email"]  # present: review_reasons() checked it

    # 3. Fresh lookup: never trust the stored Step 4 result for a write decision.
    existing = await client.find_by_email(email)
    if existing is not None:
        return await _merge_into(client, existing, values)

    # 4. No match: create. `create` turns a 409 into the existing contact.
    saved, created = await client.create(to_properties(values))
    if not created:
        # Someone created it between our lookup and our create: treat it as a match.
        return await _merge_into(client, saved, values)
    return SaveOutcome(ContactSaveStatus.CREATED, contact_id=saved.id)
