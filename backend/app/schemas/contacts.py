from pydantic import BaseModel, Field

from app.db.models import ContactLookupStatus, ContactSaveStatus


class ContactLookupRequest(BaseModel):
    email: str | None


class ContactLookupResult(BaseModel):
    status: ContactLookupStatus
    email: str | None = None
    contact_id: str | None = None
    record_url: str | None = None
    reason: str | None = None


class FieldConflict(BaseModel):
    """A field that differs from HubSpot and was NOT changed.

    Only the uploaded value is returned. HubSpot's stored value stays in the database (for
    Step 7's review page) and is not sent to the browser until the API has authentication:
    otherwise anyone could read a contact's CRM fields by uploading a card with their email.
    See "After Step 9: authentication" in the build plan.
    """

    extracted: str


class FieldCorrection(BaseModel):
    """A value the user changed on the review page (Step 5c). None = blank."""

    extracted: str | None = None
    confirmed: str | None = None


class ContactSaveResult(BaseModel):
    """What was written to HubSpot for an upload (Step 5)."""

    status: ContactSaveStatus
    contact_id: str | None = None
    record_url: str | None = None
    filled_fields: list[str] = []
    conflicts: dict[str, FieldConflict] = {}
    note_id: str | None = None
    # True when note_id is an earlier upload's note (same photo): this save added no note.
    note_reused: bool = False
    # Plain text of the timeline note as sent (Step 6 PDF). None on rows from before Step 6.
    note_text: str | None = None
    reason: str | None = None
    corrections: dict[str, FieldCorrection] = {}


class ReviewSaveRequest(BaseModel):
    """POST /api/uploads/{id}/save: the values a person confirmed on the review page.

    Plain strings here; the route validates each one and answers 422 naming the field.
    `max_length` only stops absurd bodies; the real per-field caps are in the route.
    """

    first_name: str | None = Field(default=None, max_length=1000)
    last_name: str | None = Field(default=None, max_length=1000)
    email: str | None = Field(default=None, max_length=1000)
    phone: str | None = Field(default=None, max_length=1000)
    job_title: str | None = Field(default=None, max_length=1000)
    website: str | None = Field(default=None, max_length=1000)
    notes: str | None = Field(default=None, max_length=50_000)
