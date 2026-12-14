import logging
import uuid
from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Depends, File, Request, UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.core.config import Settings
from app.core.errors import AppError
from app.db.models import (
    ContactExtraction,
    ContactLookupStatus,
    ContactSave,
    ContactSaveStatus,
    ExtractionStatus,
    HubSpotStatus,
    Upload,
)
from app.db.session import get_session
from app.schemas.contacts import ContactLookupResult, ContactSaveResult, FieldConflict
from app.schemas.uploads import (
    ContactFields,
    FieldEvidenceOut,
    HubSpotFileResult,
    UploadResponse,
)
from app.services.extraction import (
    ContactExtractor,
    ExtractedContact,
    ExtractionError,
    OpenAIKeyError,
    get_contact_extractor,
)
from app.services.hubspot.account import account_verified
from app.services.hubspot.contacts import HubSpotContactsClient, get_hubspot_contacts
from app.services.hubspot.email import normalize_email
from app.services.hubspot.lookup import contact_record_url, lookup_contact
from app.services.hubspot.save import SaveOutcome, save_contact
from app.services.hubspot_files import HubSpotError, HubSpotFilesClient, get_hubspot_files
from app.services.uploads import read_and_validate

logger = logging.getLogger(__name__)

router = APIRouter(tags=["uploads"])


@router.post("/uploads", status_code=200)
async def create_upload(
    request: Request,
    file: Annotated[UploadFile, File(description="Business-card photo (JPEG/PNG/WebP/HEIC)")],
    session: Annotated[AsyncSession, Depends(get_session)],
    hubspot: Annotated[HubSpotFilesClient | None, Depends(get_hubspot_files)],
    contacts: Annotated[HubSpotContactsClient | None, Depends(get_hubspot_contacts)],
    extractor: Annotated[ContactExtractor, Depends(get_contact_extractor)],
) -> UploadResponse:
    settings: Settings = request.app.state.settings
    image = await read_and_validate(file, max_bytes=settings.max_upload_bytes)

    # 1. Postgres first: the photo is durable before any external call.
    upload = Upload(
        original_filename=image.filename,
        content_type=image.content_type,
        size_bytes=image.size_bytes,
        sha256=image.sha256,
        data=image.data,
        hubspot_status=HubSpotStatus.PENDING,
    )
    session.add(upload)
    await session.commit()

    # 2. Contact extraction (OpenAI with the user's key), stored against the upload.
    #    Failures are recorded on the row, not raised -- except an invalid key (raised below,
    #    after the row is saved) because only the user can fix it.
    key_error: OpenAIKeyError | None = None
    fields: ExtractedContact | None = None
    try:
        fields = await extractor.extract(image)
    except (ExtractionError, OpenAIKeyError) as exc:
        if isinstance(exc, OpenAIKeyError):
            key_error = exc
        logger.warning(
            "Contact extraction failed",
            extra={"upload_id": str(upload.id), "error_code": exc.code},
        )
        lookup = ContactLookupResult(
            status=ContactLookupStatus.NOT_CHECKED, reason="contact extraction failed"
        )
        extraction = ContactExtraction(
            upload_id=upload.id,
            extractor=extractor.name,
            status=ExtractionStatus.FAILED,
            error_code=exc.code,
            error=str(exc),
        )
    else:
        lookup = await lookup_contact(contacts, fields.email, portal_id=settings.hubspot_portal_id)
        extraction = ContactExtraction(
            upload_id=upload.id,
            extractor=extractor.name,
            status=ExtractionStatus.SUCCEEDED,
            model=fields.model,
            evidence={name: asdict(ev) for name, ev in fields.evidence.items()} or None,
            **fields.values(),
        )
    extraction.hubspot_lookup_status = lookup.status
    extraction.hubspot_contact_id = lookup.contact_id
    extraction.hubspot_lookup_error = lookup.reason
    session.add(extraction)

    # 3. HubSpot Files. A failure here is recorded, not raised: the upload itself succeeded.
    if hubspot is None:
        upload.hubspot_status = HubSpotStatus.SKIPPED
    else:
        try:
            hs_file = await hubspot.upload(
                filename=image.filename, content_type=image.content_type, data=image.data
            )
        except HubSpotError as exc:
            logger.warning("HubSpot file upload failed", extra={"upload_id": str(upload.id)})
            upload.hubspot_status = HubSpotStatus.FAILED
            upload.hubspot_error = str(exc)
        else:
            upload.hubspot_status = HubSpotStatus.UPLOADED
            upload.hubspot_file_id = hs_file.id
            upload.hubspot_url = hs_file.url

    # 4. Step 5: write the contact to HubSpot (clear cases only, test account only).
    #    Recorded, never raised. Runs after the file upload so 5c's note can link the photo.
    #    Intent first: commit a `pending` row BEFORE calling HubSpot, so a write that happens
    #    and is then followed by a crash or a failed commit still leaves a trace (Step 8).
    save = ContactSave(upload_id=upload.id, status=ContactSaveStatus.PENDING)
    session.add(save)
    await session.commit()

    if fields is None:
        outcome = SaveOutcome(ContactSaveStatus.NEEDS_REVIEW, reason="contact extraction failed")
    else:
        outcome = await save_contact(contacts, fields, verified=account_verified(request))
    save.status = outcome.status
    save.hubspot_contact_id = outcome.contact_id
    save.filled_fields = outcome.filled_fields or None
    save.conflicts = outcome.conflicts or None
    save.hubspot_note_id = outcome.note_id
    save.reason = outcome.reason
    await session.commit()

    logger.info(
        "Upload stored",
        extra={
            "upload_id": str(upload.id),
            "size_bytes": upload.size_bytes,
            "hubspot_status": upload.hubspot_status.value,
            "extractor": extraction.extractor,
            "extraction_status": extraction.status.value,
            "lookup_status": lookup.status.value,
            "save_status": save.status.value,
        },
    )
    if key_error is not None:
        raise AppError(
            str(key_error),
            code=key_error.code,
            status_code=401,
            details={"upload_id": str(upload.id)},
        )
    return _to_response(upload, extraction, save, portal_id=settings.hubspot_portal_id)


@router.get("/uploads/{upload_id}")
async def get_upload(
    request: Request,
    upload_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> UploadResponse:
    """Read an upload and its extracted contact back from Postgres (never loads the photo bytes)."""
    stmt = (
        select(Upload, ContactExtraction, ContactSave)
        .outerjoin(ContactExtraction, ContactExtraction.upload_id == Upload.id)
        .outerjoin(ContactSave, ContactSave.upload_id == Upload.id)
        .where(Upload.id == upload_id)
        .options(defer(Upload.data))
    )
    row = (await session.execute(stmt)).first()
    if row is None:
        raise AppError("Upload not found.", code="upload_not_found", status_code=404)
    upload, extraction, save = row
    settings: Settings = request.app.state.settings
    return _to_response(upload, extraction, save, portal_id=settings.hubspot_portal_id)


def _save_result(save: ContactSave | None, *, portal_id: str | None) -> ContactSaveResult | None:
    if save is None:
        return None
    return ContactSaveResult(
        status=save.status,
        contact_id=save.hubspot_contact_id,
        record_url=contact_record_url(portal_id, save.hubspot_contact_id),
        filled_fields=list(save.filled_fields or []),
        conflicts={
            name: FieldConflict(extracted=str(c.get("extracted", "")))
            for name, c in (save.conflicts or {}).items()
        },
        note_id=save.hubspot_note_id,
        reason=save.reason,
    )


def _to_response(
    upload: Upload,
    extraction: ContactExtraction | None,
    save: ContactSave | None,
    *,
    portal_id: str | None,
) -> UploadResponse:
    crm = None
    if extraction is not None and extraction.hubspot_lookup_status is not None:
        status = extraction.hubspot_lookup_status
        crm = ContactLookupResult(
            status=status,
            email=(
                normalize_email(extraction.email)
                if status != ContactLookupStatus.NOT_CHECKED
                else None
            ),
            contact_id=extraction.hubspot_contact_id,
            record_url=contact_record_url(portal_id, extraction.hubspot_contact_id),
            reason=extraction.hubspot_lookup_error,
        )
    return UploadResponse(
        id=upload.id,
        filename=upload.original_filename,
        content_type=upload.content_type,
        size_bytes=upload.size_bytes,
        sha256=upload.sha256,
        hubspot=HubSpotFileResult(
            status=upload.hubspot_status,
            file_id=upload.hubspot_file_id,
            url=upload.hubspot_url,
            error=upload.hubspot_error,
        ),
        crm=crm,
        save=_save_result(save, portal_id=portal_id),
        contact=(
            ContactFields(
                extractor=extraction.extractor,
                status=extraction.status,
                model=extraction.model,
                error_code=extraction.error_code,
                error=extraction.error,
                evidence={
                    name: FieldEvidenceOut(**ev) for name, ev in (extraction.evidence or {}).items()
                },
                first_name=extraction.first_name,
                last_name=extraction.last_name,
                email=extraction.email,
                phone=extraction.phone,
                job_title=extraction.job_title,
                website=extraction.website,
            )
            if extraction
            else None
        ),
    )
