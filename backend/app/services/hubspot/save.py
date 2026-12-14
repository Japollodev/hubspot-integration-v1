"""Step 5: write an extracted contact to HubSpot.

5a (this module today): create a contact when there is no match.
5b adds fill-blank updates and held conflicts on a match; 5c adds the timeline note.

Rules that keep writes safe:
- Only a CLEAR case is written automatically. Anything uncertain is held as `needs_review`.
- Nothing is written unless startup confirmed the token belongs to the test account.
- The contact is looked up again right before writing. The Step 4 result stored on the
  extraction row can be stale (someone may have created the contact since).
- Never raises: every outcome is a `SaveOutcome` the caller stores and shows.
"""

from dataclasses import dataclass, field

from app.db.models import ContactSaveStatus
from app.services.extraction import ExtractedContact
from app.services.extraction.base import OPTIONAL_FIELDS
from app.services.hubspot.contacts import FIELD_TO_PROPERTY, HubSpotContactsClient
from app.services.hubspot.email import normalize_email
from app.services.hubspot_files import HubSpotError

# Legibility values that mean "on the card, but we could not read it reliably".
UNCERTAIN = frozenset({"partial", "unreadable"})


@dataclass(frozen=True)
class SaveOutcome:
    status: ContactSaveStatus
    contact_id: str | None = None
    filled_fields: list[str] = field(default_factory=list)
    conflicts: dict[str, dict[str, str]] = field(default_factory=dict)
    note_id: str | None = None
    reason: str | None = None


def review_reasons(contact: ExtractedContact) -> list[str]:
    """Why this extraction is NOT a clear case. Empty list = safe to write automatically.

    A field that is simply absent from the card is fine. A field that is ON the card but was
    blurred, cut off or unreadable is not: writing the rest would silently drop it, and a
    misread email would create the wrong contact.
    """
    reasons: list[str] = []
    if normalize_email(contact.email) is None:
        reasons.append("email missing or invalid")
    for name, evidence in sorted(contact.evidence.items()):
        if name in OPTIONAL_FIELDS:
            continue  # an unclear website is just left blank (extraction already blanked it)
        if evidence.legibility in UNCERTAIN:
            reasons.append(f"{name.replace('_', ' ')} is {evidence.legibility}")
    return reasons


def contact_properties(contact: ExtractedContact) -> dict[str, str]:
    """HubSpot properties for the non-blank fields, with the email normalized."""
    properties: dict[str, str] = {}
    for name, value in contact.values().items():
        if value is None or not value.strip():
            continue
        if name == "email":
            normalized = normalize_email(value)
            if normalized is None:
                continue
            value = normalized
        properties[FIELD_TO_PROPERTY[name]] = value.strip()
    return properties


async def save_contact(
    client: HubSpotContactsClient | None,
    contact: ExtractedContact,
    *,
    verified: bool,
) -> SaveOutcome:
    # 1. Uncertain extractions are never written automatically, whatever the account.
    reasons = review_reasons(contact)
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

    properties = contact_properties(contact)
    email = properties["email"]  # present: review_reasons() checked it

    try:
        # 3. Fresh lookup: never trust the stored Step 4 result for a write decision.
        existing = await client.find_by_email(email)
        if existing is not None:
            # 5b replaces this with fill-blank updates and held conflicts.
            return SaveOutcome(ContactSaveStatus.UNCHANGED, contact_id=existing.id)

        # 4. No match: create. `create` turns a 409 into the existing contact.
        saved, created = await client.create(properties)
    except HubSpotError as exc:
        return SaveOutcome(ContactSaveStatus.FAILED, reason=str(exc))

    if not created:
        # Someone created it between our lookup and our create. Same contact, nothing new.
        return SaveOutcome(ContactSaveStatus.UNCHANGED, contact_id=saved.id)
    return SaveOutcome(ContactSaveStatus.CREATED, contact_id=saved.id)
