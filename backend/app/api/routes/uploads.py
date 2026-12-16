import asyncio
import logging
import uuid
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, File, Request, Response, UploadFile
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
from app.schemas.contacts import (
    ContactLookupResult,
    ContactSaveResult,
    FieldConflict,
    FieldCorrection,
    ReviewSaveRequest,
)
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
from app.services.extraction.base import NOTES_FIELD, SOURCE_KINDS, SourceKind
from app.services.extraction.image_prep import prepare_for_display
from app.services.hubspot.account import account_verified, require_verified_account
from app.services.hubspot.contacts import HubSpotContactsClient, get_hubspot_contacts
from app.services.hubspot.email import normalize_email
from app.services.hubspot.lookup import contact_record_url, lookup_contact
from app.services.hubspot.notes import (
    HubSpotNotesClient,
    build_note,
    get_hubspot_notes,
)
from app.services.hubspot.review import find_corrections, validate_review
from app.services.hubspot.save import NoteRequest, SaveOutcome, save_contact
from app.services.hubspot_files import HubSpotError, HubSpotFilesClient, get_hubspot_files
from app.services.pdf import build_summary, render_summary
from app.services.pdf.filename import summary_filename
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
    notes: Annotated[HubSpotNotesClient | None, Depends(get_hubspot_notes)],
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
    # created_at is set by the database; load it now (async sessions can't lazy-load later).
    await session.refresh(upload, attribute_names=["created_at"])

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
        lookup = await lookup_contact(
            contacts,
            fields.email,
            portal_id=settings.hubspot_portal_id,
            app_base=settings.hubspot_app_base,
        )
        extraction = ContactExtraction(
            upload_id=upload.id,
            extractor=extractor.name,
            status=ExtractionStatus.SUCCEEDED,
            model=fields.model,
            evidence={name: asdict(ev) for name, ev in fields.evidence.items()} or None,
            source_kind=fields.source_kind,
            notes=fields.notes,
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
        # The upload is happening now. (`upload.created_at` is a server default and isn't
        # loaded on this in-memory row: the session doesn't expire or refresh on commit.)
        note = await _note_request(
            session,
            upload,
            fields.source_kind,
            notes_text=fields.notes,
            uploaded_at=datetime.now(UTC),
        )
        outcome = await save_contact(
            contacts, fields, verified=account_verified(request), notes=notes, note=note
        )
    _record_outcome(save, outcome)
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
    return _to_response(
        upload,
        extraction,
        save,
        portal_id=settings.hubspot_portal_id,
        app_base=settings.hubspot_app_base,
    )


@router.get("/uploads/{upload_id}")
async def get_upload(
    request: Request,
    upload_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> UploadResponse:
    """Read an upload and its extracted contact back from Postgres (never loads the photo bytes)."""
    upload, extraction, save = await _load(session, upload_id)
    settings: Settings = request.app.state.settings
    return _to_response(
        upload,
        extraction,
        save,
        portal_id=settings.hubspot_portal_id,
        app_base=settings.hubspot_app_base,
    )


@router.get("/uploads/{upload_id}/photo")
async def get_upload_photo(
    upload_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Response:
    """The stored photo, so the review page can show the original next to the fields.

    The content type was detected from the bytes at upload time (never the client's claim).
    HEIC (the iPhone default) is converted to JPEG, because only Safari can show HEIC.
    """
    row = (
        await session.execute(
            select(Upload.data, Upload.content_type).where(Upload.id == upload_id)
        )
    ).first()
    if row is None:
        raise AppError("Upload not found.", code="upload_not_found", status_code=404)
    stored, stored_type = row
    try:
        # Decoding a 12 MP HEIC takes a moment: keep it off the event loop.
        data, content_type = await asyncio.to_thread(prepare_for_display, stored, stored_type)
    except ValueError as exc:
        raise AppError(
            "The photo could not be shown.", code="photo_unreadable", status_code=422
        ) from exc
    return Response(
        content=data,
        media_type=content_type,
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "inline",
        },
    )


@router.get(
    "/uploads/{upload_id}/summary.pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}, "description": "PDF summary"}},
)
async def get_upload_summary_pdf(
    request: Request,
    upload_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Response:
    """Step 6: the import result as a downloadable PDF.

    Built on request from the SAME data as `GET /uploads/{id}` (same `_load` + `_to_response`),
    never stored, so it always matches the page, including right after a review save.
    No authentication yet: see "After Step 9" in the build plan.
    """
    upload, extraction, save = await _load(session, upload_id)
    settings: Settings = request.app.state.settings
    resp = _to_response(
        upload,
        extraction,
        save,
        portal_id=settings.hubspot_portal_id,
        app_base=settings.hubspot_app_base,
    )
    now = datetime.now(UTC)
    summary = build_summary(resp, generated_at=now)
    # Laying out a long note takes a moment: keep it off the event loop.
    pdf = await asyncio.to_thread(render_summary, summary)
    day = (resp.uploaded_at or now).astimezone(UTC).date()
    filename = summary_filename(resp.contact.last_name if resp.contact else None, day)
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/uploads/{upload_id}/save", dependencies=[Depends(require_verified_account)])
async def save_reviewed_upload(
    request: Request,
    upload_id: uuid.UUID,
    body: ReviewSaveRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    contacts: Annotated[HubSpotContactsClient | None, Depends(get_hubspot_contacts)],
    notes: Annotated[HubSpotNotesClient | None, Depends(get_hubspot_notes)],
) -> UploadResponse:
    """Step 5c: save the values a person confirmed on the review page.

    Runs the same save path as an upload (re-lookup -> create or fill blanks / hold conflicts
    -> one note). Only while the save is `needs_review`, or after a review save that failed
    (see `_can_review`): any other status returns the stored result, so a second POST never
    writes twice or adds a second note.
    """
    settings: Settings = request.app.state.settings
    confirmed = validate_review(body)  # 422 naming the field; nothing is locked or written yet

    upload, extraction, save = await _load(session, upload_id, lock_save=True)
    if save is None or not _can_review(save, extraction):
        await session.commit()  # release the row lock
        return _to_response(
            upload,
            extraction,
            save,
            portal_id=settings.hubspot_portal_id,
            app_base=settings.hubspot_app_base,
        )

    if save.status == ContactSaveStatus.FAILED:
        # A timed-out create may have succeeded. A different email would bypass its lookup.
        prior_email = (
            (save.corrections or {})
            .get("email", {})
            .get("confirmed", extraction.email if extraction else None)
        )
        if normalize_email(prior_email) != normalize_email(confirmed.values["email"]):
            raise AppError(
                "Retry with the original email address.",
                code="invalid_review",
                status_code=422,
                details={"fields": {"email": "The previous save may have reached HubSpot."}},
            )

    source_kind = _source_kind(extraction)
    extracted: dict[str, str | None] = {
        name: getattr(extraction, name, None) for name in (*confirmed.values, NOTES_FIELD)
    }
    # Intent first (same rule as uploads): `pending` is committed before any HubSpot call. It
    # also makes a concurrent second POST, waiting on the row lock, see "not needs_review".
    save.status = ContactSaveStatus.PENDING
    save.corrections = find_corrections(extracted, confirmed) or None
    await session.commit()

    note = await _note_request(
        session,
        upload,
        source_kind,
        notes_text=confirmed.notes,
        uploaded_at=upload.created_at,  # loaded by _load's SELECT
    )
    outcome = await save_contact(
        contacts,
        confirmed.as_contact(source_kind),
        verified=account_verified(request),
        notes=notes,
        note=note,
        reviewed=True,
    )
    _record_outcome(save, outcome)
    await session.commit()
    logger.info(
        "Reviewed upload saved",
        extra={
            "upload_id": str(upload.id),
            "save_status": save.status.value,
            "corrected_fields": sorted(save.corrections or {}),
        },
    )
    return _to_response(
        upload,
        extraction,
        save,
        portal_id=settings.hubspot_portal_id,
        app_base=settings.hubspot_app_base,
    )


@router.post("/uploads/{upload_id}/discard")
async def discard_reviewed_upload(
    request: Request,
    upload_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> UploadResponse:
    """Step 5c: the person chose not to save this upload. Writes nothing to HubSpot."""
    upload, extraction, save = await _load(session, upload_id, lock_save=True)
    # Only `needs_review`: a `failed` save may have written to HubSpot (e.g. a timeout after the
    # create), and Step 8 finds those by status, so it must not be relabelled `skipped`.
    if save is not None and save.status == ContactSaveStatus.NEEDS_REVIEW:
        save.status = ContactSaveStatus.SKIPPED
        save.reason = "discarded on the review page"
    await session.commit()
    settings: Settings = request.app.state.settings
    return _to_response(
        upload,
        extraction,
        save,
        portal_id=settings.hubspot_portal_id,
        app_base=settings.hubspot_app_base,
    )


async def _load(
    session: AsyncSession, upload_id: uuid.UUID, *, lock_save: bool = False
) -> tuple[Upload, ContactExtraction | None, ContactSave | None]:
    """Upload (without photo bytes), its extraction and its save row.

    `lock_save` takes a row lock on the save (SELECT ... FOR UPDATE) until the next commit,
    so two review POSTs for the same upload can't both write.
    """
    stmt = (
        select(Upload, ContactExtraction)
        .outerjoin(ContactExtraction, ContactExtraction.upload_id == Upload.id)
        .where(Upload.id == upload_id)
        .options(defer(Upload.data))
    )
    row = (await session.execute(stmt)).first()
    if row is None:
        raise AppError("Upload not found.", code="upload_not_found", status_code=404)
    upload, extraction = row
    save_stmt = select(ContactSave).where(ContactSave.upload_id == upload_id)
    if lock_save:
        save_stmt = save_stmt.with_for_update().execution_options(populate_existing=True)
    save = (await session.execute(save_stmt)).scalar_one_or_none()
    return upload, extraction, save


def _can_review(save: ContactSave, extraction: ContactExtraction | None) -> bool:
    """Whether POST /save may write for this upload.

    `needs_review`: the normal case. `failed` on a handwritten upload: a review save that hit a
    HubSpot error, so the person can try again without uploading and retyping. Handwritten
    uploads never call HubSpot on the upload path, so `failed` on one always comes from a review
    save. A retry is safe: the save looks the contact up again (and turns a 409 into the
    existing contact), and the note is only added after the contact write succeeds.
    """
    if save.status == ContactSaveStatus.NEEDS_REVIEW:
        return True
    return save.status == ContactSaveStatus.FAILED and _source_kind(extraction) == (
        "handwritten_notes"
    )


def _source_kind(extraction: ContactExtraction | None) -> SourceKind:
    kind = extraction.source_kind if extraction is not None else None
    for known in SOURCE_KINDS:
        if kind == known:
            return known
    return "unknown"


async def _note_request(
    session: AsyncSession,
    upload: Upload,
    source_kind: SourceKind,
    *,
    notes_text: str | None,
    uploaded_at: datetime,
) -> NoteRequest:
    """The timeline note for this upload, plus notes already saved for the same photo.

    `uploaded_at` goes in the body ("Uploaded …"); the note's `hs_timestamp` is the save time.
    They differ on the review path, where the save can come days after the upload.
    """
    now = datetime.now(UTC)
    earlier = await session.execute(
        select(ContactSave.hubspot_contact_id, ContactSave.hubspot_note_id, ContactSave.note_text)
        .join(Upload, Upload.id == ContactSave.upload_id)
        .where(
            Upload.sha256 == upload.sha256,
            Upload.id != upload.id,
            ContactSave.hubspot_contact_id.is_not(None),
            ContactSave.hubspot_note_id.is_not(None),
        )
        .order_by(ContactSave.created_at)
    )
    existing: dict[str, str] = {}
    existing_text: dict[str, str] = {}
    for contact_id, note_id, note_text in earlier.all():
        if contact_id and note_id:  # both filtered NOT NULL above; this narrows the types
            existing.setdefault(contact_id, note_id)
            if note_text:
                existing_text.setdefault(note_id, note_text)
    built = build_note(
        source_kind, uploaded_at=uploaded_at, notes=notes_text, file_url=upload.hubspot_url
    )
    return NoteRequest(
        body_html=built.html,
        timestamp=now,
        existing=existing,
        text=built.text,  # same kept lines as the HTML (6a review #4)
        existing_text=existing_text,
    )


def _record_outcome(save: ContactSave, outcome: SaveOutcome) -> None:
    save.status = outcome.status
    save.hubspot_contact_id = outcome.contact_id
    save.filled_fields = outcome.filled_fields or None
    save.conflicts = outcome.conflicts or None
    save.hubspot_note_id = outcome.note_id
    save.note_reused = outcome.note_reused
    save.note_text = outcome.note_text
    save.reason = outcome.reason


def _save_result(
    save: ContactSave | None, *, portal_id: str | None, app_base: str
) -> ContactSaveResult | None:
    if save is None:
        return None
    return ContactSaveResult(
        status=save.status,
        contact_id=save.hubspot_contact_id,
        record_url=contact_record_url(portal_id, save.hubspot_contact_id, app_base=app_base),
        filled_fields=list(save.filled_fields or []),
        conflicts={
            name: FieldConflict(extracted=str(c.get("extracted", "")))
            for name, c in (save.conflicts or {}).items()
        },
        note_id=save.hubspot_note_id,
        note_reused=bool(save.note_reused),
        note_text=save.note_text,
        reason=save.reason,
        corrections={
            name: FieldCorrection.model_validate(c) for name, c in (save.corrections or {}).items()
        },
    )


def _to_response(
    upload: Upload,
    extraction: ContactExtraction | None,
    save: ContactSave | None,
    *,
    portal_id: str | None,
    app_base: str,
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
            record_url=contact_record_url(
                portal_id, extraction.hubspot_contact_id, app_base=app_base
            ),
            reason=extraction.hubspot_lookup_error,
        )
    return UploadResponse(
        id=upload.id,
        uploaded_at=upload.created_at,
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
        save=_save_result(save, portal_id=portal_id, app_base=app_base),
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
                source_kind=_source_kind(extraction) if extraction.source_kind else None,
                notes=extraction.notes,
            )
            if extraction
            else None
        ),
    )
