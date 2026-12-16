"""Status wording shared by the PDF summary. Kept identical to the page.

The page's twin is `frontend/src/features/upload/wording.ts` (lookup and save status), plus
`features/upload/evidence.ts` (evidenceText) and `features/review/messages.ts` (noteText).
`frontend/src/lib/wording-cases.json` holds cases that both test suites check
(`tests/test_pdf_wording_parity.py` here), so changing one side alone fails a test.
"""

from app.schemas.contacts import ContactLookupResult, ContactSaveResult
from app.schemas.uploads import FieldEvidenceOut

SOURCE_KIND_LABELS: dict[str, str] = {
    "business_card": "Business card",
    "handwritten_notes": "Handwritten notes",
    "unknown": "Unrecognized upload",
}

LEGIBILITY_LABELS: dict[str, str] = {
    "clear": "Read clearly",
    "partial": "Partly readable",
    "unreadable": "Unreadable",
    "absent": "Not on the card",
}

FIELD_LABELS: dict[str, str] = {
    "first_name": "First name",
    "last_name": "Last name",
    "email": "Email",
    "phone": "Phone",
    "job_title": "Job title",
    "website": "Website",
    "notes": "Notes",
}


def evidence_text(ev: FieldEvidenceOut) -> str:
    """Why a field is blank. Same text as evidenceText in features/upload/evidence.ts.

    e.g. Unreadable — read as “ada.lov??@…” (blurred)
    """
    text = LEGIBILITY_LABELS.get(ev.legibility, ev.legibility)
    if ev.source_text and ev.legibility != "absent":
        text += f" — read as “{ev.source_text}”"
    if ev.note:
        text += f" ({ev.note})"
    return text


def field_label(name: str) -> str:
    return FIELD_LABELS.get(name, name.replace("_", " ").capitalize())


def _inline_label(name: str) -> str:
    """Lower-case field name used inside a sentence, as the page does ("filled job title")."""
    return name.replace("_", " ")


def lookup_text(crm: ContactLookupResult) -> str:
    """Same text as CrmMatch in UploadForm.tsx."""
    match crm.status:
        case "matched":
            return f"Existing contact #{crm.contact_id}"
        case "no_match":
            return "New contact (not in HubSpot yet)"
        case "not_checked":
            return f"Not checked: {crm.reason}" if crm.reason else "Not checked"
        case "failed":
            return f"Lookup failed: {crm.reason}" if crm.reason else "Lookup failed"
    return str(crm.status)


def save_text(save: ContactSaveResult) -> str:
    """Same text as SaveStatus in UploadForm.tsx."""
    reason = f": {save.reason}" if save.reason else ""
    match save.status:
        case "pending":
            return "Save did not finish; check HubSpot before retrying"
        case "created":
            return f"Created contact #{save.contact_id}"
        case "updated":
            filled = ", ".join(_inline_label(n) for n in save.filled_fields)
            return f"Updated contact #{save.contact_id}: filled {filled}"
        case "unchanged":
            if save.conflicts:
                return f"Not changed (#{save.contact_id})"
            return f"Already up to date (#{save.contact_id})"
        case "needs_review":
            return f"Needs review{reason}"
        case "blocked":
            return f"Not saved{reason}"
        case "failed":
            return f"Save failed{reason}"
        case "skipped":
            return "Discarded: nothing was saved to HubSpot"
    return str(save.status)


def note_status_text(save: ContactSaveResult) -> str | None:
    """Same text as noteText in messages.ts."""
    if not save.note_id:
        return None
    return "Note already on the timeline" if save.note_reused else "Note added to the timeline"
