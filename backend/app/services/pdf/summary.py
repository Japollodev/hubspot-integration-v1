"""Step 6: what goes in the PDF summary, decided from the same data the page shows.

`build_summary` takes the exact `UploadResponse` that `GET /api/uploads/{id}` returns and turns it
into plain text sections. It has no PDF code, so it is easy to test, and the renderer only lays
out what it is given. The PDF is never a second source of truth: if the page and the PDF
disagree, that's a bug here.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime

from app.db.models import ContactSaveStatus
from app.schemas.uploads import UploadResponse
from app.services.extraction.base import CONTACT_FIELDS, NOTES_FIELD
from app.services.hubspot.notes import HEADINGS
from app.services.pdf.wording import (
    LEGIBILITY_LABELS,
    SOURCE_KIND_LABELS,
    evidence_text,
    field_label,
    lookup_text,
    note_status_text,
    save_text,
)

# Saves where the contact exists in HubSpot as a result: only these get a record link.
CONFIRMED_STATUSES = frozenset(
    {ContactSaveStatus.CREATED, ContactSaveStatus.UPDATED, ContactSaveStatus.UNCHANGED}
)

BLANK = "(blank)"
NOTES_EDITED = "Edited on the review page (see Timeline note)"


@dataclass(frozen=True)
class Row:
    label: str
    value: str
    detail: str | None = None  # second, smaller line (e.g. "Read clearly")


@dataclass(frozen=True)
class RecordLink:
    text: str
    url: str


@dataclass(frozen=True)
class Summary:
    title: str
    generated_at: str
    upload_rows: list[Row]
    contact_rows: list[Row]
    extraction_problem: str | None
    corrections: list[Row]  # label, "read -> confirmed"
    hubspot_rows: list[Row]
    record_link: RecordLink | None
    no_link_reason: str | None
    conflicts: list[Row]
    note_heading: str | None
    note_lines: list[str] = field(default_factory=list)
    note_status: str | None = None
    note_reconstructed: bool = False


def _fmt_time(value: datetime | None) -> str:
    if value is None:
        return "unknown"
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def _fmt_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def _or_blank(value: str | None) -> str:
    return value if value else BLANK


def build_summary(resp: UploadResponse, *, generated_at: datetime) -> Summary:
    contact = resp.contact
    save = resp.save
    corrections = save.corrections if save else {}

    # --- Upload
    kind = contact.source_kind if contact and contact.source_kind else None
    upload_rows = [
        Row("File", resp.filename),
        Row("Type", f"{resp.content_type}, {_fmt_size(resp.size_bytes)}"),
        Row("Uploaded", _fmt_time(resp.uploaded_at)),
        Row("Upload kind", SOURCE_KIND_LABELS.get(kind or "", "Not recorded")),
        Row("Upload ID", str(resp.id)),
    ]

    # --- Contact: the value that was saved (confirmed on review, else as read).
    contact_rows: list[Row] = []
    extraction_problem: str | None = None
    if contact is None:
        extraction_problem = "No contact was extracted from this upload."
    else:
        if contact.status == "failed":
            extraction_problem = "Contact extraction failed" + (
                f": {contact.error}" if contact.error else "."
            )
        for name in CONTACT_FIELDS:
            read = getattr(contact, name, None)
            ev = contact.evidence.get(name)
            detail: str | None
            if name in corrections:
                value = corrections[name].confirmed
                detail = "Corrected on the review page"
            else:
                value = read
                if ev is None:
                    detail = None
                elif value:
                    detail = LEGIBILITY_LABELS.get(ev.legibility)
                else:
                    # A blank field explains why, exactly as the page does (6a review #3).
                    detail = evidence_text(ev)
            contact_rows.append(Row(field_label(name), _or_blank(value), detail))

    # --- Review corrections
    # Notes are multi-line: the edited text is shown in full under "Timeline note", so the
    # table only says they were edited instead of squeezing both versions into one row.
    correction_rows = [
        Row(field_label(name), NOTES_EDITED)
        if name == NOTES_FIELD
        else Row(field_label(name), f"{_or_blank(c.extracted)} → {_or_blank(c.confirmed)}")
        for name, c in corrections.items()
    ]

    # --- HubSpot
    hubspot_rows: list[Row] = []
    if resp.crm is not None:
        hubspot_rows.append(Row("Lookup", lookup_text(resp.crm)))
    if save is not None:
        hubspot_rows.append(Row("Save", save_text(save)))
    else:
        hubspot_rows.append(Row("Save", "Not recorded (upload predates saving)"))

    record_link: RecordLink | None = None
    no_link_reason: str | None = None
    if save is not None and save.status in CONFIRMED_STATUSES and save.record_url:
        record_link = RecordLink(f"Open contact #{save.contact_id} in HubSpot", save.record_url)
    elif save is not None and save.status in CONFIRMED_STATUSES:
        no_link_reason = "Set HUBSPOT_PORTAL_ID to include a link to the record."
    else:
        no_link_reason = "No HubSpot record yet."

    # Only the uploaded value: HubSpot's value isn't shown until the API has authentication.
    conflict_rows = [
        Row(field_label(name), c.extracted, "Differs from HubSpot, not changed")
        for name, c in (save.conflicts.items() if save else [])
    ]

    # --- Timeline note
    note_heading: str | None = None
    note_lines: list[str] = []
    reconstructed = False
    note_status = note_status_text(save) if save else None
    if save is not None and save.note_id:
        if save.note_text:
            first, *rest = save.note_text.splitlines() or [""]
            note_heading, note_lines = first, rest
        else:
            # Saved before Step 6 stored the note text: rebuild it from what was saved.
            reconstructed = True
            note_heading = HEADINGS.get(kind or "unknown", HEADINGS["unknown"])
            notes = (
                corrections[NOTES_FIELD].confirmed
                if NOTES_FIELD in corrections
                else (contact.notes if contact else None)
            )
            note_lines = [f"- {ln.strip()}" for ln in (notes or "").splitlines() if ln.strip()]
    elif save is not None and save.status in CONFIRMED_STATUSES:
        # The reason says why (e.g. "note not saved: HubSpot returned 403"), which tells the
        # user to fix the token's scope rather than assume there was nothing to note.
        note_status = f"No note was added: {save.reason}" if save.reason else "No note was added"

    return Summary(
        title="Contact import summary",
        generated_at=_fmt_time(generated_at),
        upload_rows=upload_rows,
        contact_rows=contact_rows,
        extraction_problem=extraction_problem,
        corrections=correction_rows,
        hubspot_rows=hubspot_rows,
        record_link=record_link,
        no_link_reason=no_link_reason,
        conflicts=conflict_rows,
        note_heading=note_heading,
        note_lines=note_lines,
        note_status=note_status,
        note_reconstructed=reconstructed,
    )
