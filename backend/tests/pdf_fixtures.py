"""Shared builders for the Step 6 PDF tests."""

import uuid
from typing import Any

from app.schemas.uploads import UploadResponse

RECORD_URL = "https://app.hubspot.com/contacts/123/record/0-1/77"


def response(
    *,
    save: dict[str, Any] | None = None,
    contact: dict[str, Any] | None = None,
    crm: dict[str, Any] | None = None,
    no_contact: bool = False,
    no_save: bool = False,
) -> UploadResponse:
    base_contact: dict[str, Any] = {
        "extractor": "openai",
        "first_name": "Ada",
        "last_name": "Lovelace",
        "email": "ada.lovelace@example.com",
        "phone": "+1 555 0100",
        "job_title": "Head of Engineering",
        "website": "www.example.com",
        "source_kind": "business_card",
        "evidence": {
            "first_name": {"legibility": "clear"},
            "phone": {"legibility": "clear"},
            "job_title": {"legibility": "clear"},
        },
    }
    base_save: dict[str, Any] = {
        "status": "created",
        "contact_id": "77",
        "record_url": RECORD_URL,
        "note_id": "n1",
        "note_text": "Business card upload\nUploaded 2026-12-16 10:00 UTC",
    }
    return UploadResponse.model_validate(
        {
            "id": str(uuid.UUID(int=1)),
            "uploaded_at": "2026-12-16T10:00:00Z",
            "filename": "card_clear.png",
            "content_type": "image/png",
            "size_bytes": 36634,
            "sha256": "abc",
            "hubspot": {"status": "uploaded", "file_id": "1", "url": None, "error": None},
            "contact": None if no_contact else {**base_contact, **(contact or {})},
            "crm": crm if crm is not None else {"status": "no_match"},
            "save": None if no_save else {**base_save, **(save or {})},
        }
    )
