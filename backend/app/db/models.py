"""ORM models. Schema changes go through Alembic migrations (backend/alembic/versions)."""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    LargeBinary,
    String,
    Text,
    false,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class HubSpotStatus(StrEnum):
    PENDING = "pending"
    UPLOADED = "uploaded"
    FAILED = "failed"
    SKIPPED = "skipped"


class ContactLookupStatus(StrEnum):
    MATCHED = "matched"
    NO_MATCH = "no_match"
    NOT_CHECKED = "not_checked"
    FAILED = "failed"


class ContactSaveStatus(StrEnum):
    # Recorded BEFORE any HubSpot call. A row still `pending` later means the request died
    # mid-save, so HubSpot may or may not have been written (Step 8 checks and retries).
    PENDING = "pending"
    CREATED = "created"  # no match: a new contact was created
    UPDATED = "updated"  # match: blank fields were filled (Step 5b)
    UNCHANGED = "unchanged"  # match: nothing to write
    NEEDS_REVIEW = "needs_review"  # not a clear case: nothing written, a person must confirm
    BLOCKED = "blocked"  # writes disabled (no token / test account not confirmed)
    FAILED = "failed"  # HubSpot error; the outcome of a create may be unknown (Step 8)
    SKIPPED = "skipped"  # the user discarded it on the review page: nothing written (Step 5c)


class ExtractionStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class Upload(Base):
    __tablename__ = "uploads"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    original_filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int]
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    data: Mapped[bytes] = mapped_column(LargeBinary)

    hubspot_status: Mapped[HubSpotStatus] = mapped_column(
        Enum(
            HubSpotStatus,
            name="hubspot_status",
            native_enum=False,
            length=16,
            values_callable=lambda e: [m.value for m in e],
        ),
        default=HubSpotStatus.PENDING,
    )
    hubspot_file_id: Mapped[str | None] = mapped_column(String(64))
    hubspot_url: Mapped[str | None] = mapped_column(Text)
    hubspot_error: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ContactExtraction(Base):
    """Contact fields read from an upload. One per upload; blank (NULL) means not readable."""

    __tablename__ = "contact_extractions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    upload_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("uploads.id", ondelete="CASCADE"), unique=True
    )
    extractor: Mapped[str] = mapped_column(String(32))

    first_name: Mapped[str | None] = mapped_column(String(255))
    last_name: Mapped[str | None] = mapped_column(String(255))
    email: Mapped[str | None] = mapped_column(String(320))
    phone: Mapped[str | None] = mapped_column(String(64))
    job_title: Mapped[str | None] = mapped_column(String(255))
    website: Mapped[str | None] = mapped_column(String(255))
    # Step 5c. "business_card" | "handwritten_notes" | "unknown"; NULL on rows from before 5c.
    source_kind: Mapped[str | None] = mapped_column(String(32))
    # Handwritten notes transcribed verbatim, one point per line. NULL for business cards.
    notes: Mapped[str | None] = mapped_column(Text)

    status: Mapped[ExtractionStatus] = mapped_column(
        Enum(
            ExtractionStatus,
            name="extraction_status",
            native_enum=False,
            length=16,
            values_callable=lambda e: [m.value for m in e],
        ),
        default=ExtractionStatus.SUCCEEDED,
        server_default=ExtractionStatus.SUCCEEDED.value,
    )
    hubspot_lookup_status: Mapped[ContactLookupStatus | None] = mapped_column(
        Enum(
            ContactLookupStatus,
            name="hubspot_lookup_status",
            native_enum=False,
            length=16,
            values_callable=lambda e: [m.value for m in e],
        )
    )
    hubspot_contact_id: Mapped[str | None] = mapped_column(String(64))
    hubspot_lookup_error: Mapped[str | None] = mapped_column(Text)

    model: Mapped[str | None] = mapped_column(String(64))
    # {field_name: {"legibility", "source_text", "note"}} -- what was seen, for review.
    evidence: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error_code: Mapped[str | None] = mapped_column(String(64))
    error: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ContactSave(Base):
    """What Step 5 did in HubSpot for one upload. One row per upload."""

    __tablename__ = "contact_saves"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    upload_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("uploads.id", ondelete="CASCADE"), unique=True
    )
    status: Mapped[ContactSaveStatus] = mapped_column(
        Enum(
            ContactSaveStatus,
            name="contact_save_status",
            native_enum=False,
            length=16,
            values_callable=lambda e: [m.value for m in e],
        )
    )
    hubspot_contact_id: Mapped[str | None] = mapped_column(String(64), index=True)
    # Field names written to an existing contact (Step 5b).
    filled_fields: Mapped[list[str] | None] = mapped_column(JSONB)
    # {field: {"hubspot": str, "extracted": str}} held for review, never written (Step 5b).
    conflicts: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Timeline note added with this save (Step 5c).
    hubspot_note_id: Mapped[str | None] = mapped_column(String(64))
    # True when hubspot_note_id belongs to an earlier upload of the same photo (no note added).
    note_reused: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # Plain text of the note that was sent (heading, date, one line per point), before HTML
    # escaping. Shown in the Step 6 PDF. NULL on rows saved before Step 6.
    note_text: Mapped[str | None] = mapped_column(Text)
    # Why it was held, blocked or failed. Safe to show; never contains secrets.
    reason: Mapped[str | None] = mapped_column(Text)
    # {field: {"extracted": str | None, "confirmed": str | None}} for each value the user changed
    # on the review page (Step 5c). Kept for Step 6's PDF and audits.
    corrections: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
