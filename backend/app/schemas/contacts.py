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
    hubspot: str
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
