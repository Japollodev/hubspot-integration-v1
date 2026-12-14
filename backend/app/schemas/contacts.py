from pydantic import BaseModel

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


class ContactSaveResult(BaseModel):
    """What was written to HubSpot for an upload (Step 5)."""

    status: ContactSaveStatus
    contact_id: str | None = None
    record_url: str | None = None
    filled_fields: list[str] = []
    conflicts: dict[str, FieldConflict] = {}
    note_id: str | None = None
    reason: str | None = None
