# 5c Review: Notes, and handwritten-notes uploads

**Branch:** `joel-step-five-save-contact`
**Checked against:** section 5c (B7, B8, B9, B16) plus the 5c parts of Tests (B10–B13), Frontend (B14) and Docs (B15) of [step-5-save-contact.md](step-5-save-contact.md)
**Date:** 2026-12-14

## Scope
This is a snapshot. All 5c work is **staged and not yet committed** on top of `3e0665c` (the 5B fixes).

**What I reviewed:**
- New backend files: `services/hubspot/notes.py`, `services/hubspot/review.py`, migration `20261214_0007_notes_and_review.py`
- Changed backend files: `api/routes/uploads.py` (the `/photo`, `/save` and `/discard` endpoints, `_note_request`, `_load(lock_save=…)`), `services/hubspot/save.py` (`_add_note`, `NoteRequest`, `reviewed=`), `services/extraction/base.py`, `openai_extractor.py` (prompt, `NotesField`, `clean_notes`), `sample.py`, `db/models.py`, `schemas/contacts.py`, `schemas/uploads.py`, `config.py`, `.env.example`
- Frontend: `features/review/ReviewUpload.tsx`, `features/review/messages.ts`, `components/Toast.tsx`, `features/upload/evidence.ts`, and the changes to `UploadForm.tsx`, `ContactCard.tsx` and `lib/api.ts`
- Tests: `test_hubspot_notes.py`, `test_hubspot_save_live.py` (both new), plus the additions to `test_hubspot_save.py`, `test_uploads.py`, `test_extraction.py`, `ReviewUpload.test.tsx` and `UploadForm.test.tsx`

**Tests run:**
- `pytest tests/test_hubspot_notes.py tests/test_hubspot_save.py tests/test_hubspot_merge.py tests/test_extraction.py`: **151 passed**
- `pytest tests/test_uploads.py` (local Postgres was running): **58 passed**
- `vitest run src/features/review src/features/upload`: **43 passed**

**Not run:** `make test-live-hubspot` (it writes to Sinfra Dev), the OpenAI live extraction tests, the full `make check` (lint and type checks).

## Verdict
5c meets the plan. Every save adds one note. Each transcribed line is HTML-escaped and the note is capped at 10,000 characters. A repeat upload of the same photo reuses its note. A note failure leaves the contact status as it was. Handwritten uploads always stop at `needs_review` and make no HubSpot calls. The review endpoint checks every value again, has the write gate, stores `corrections`, and locks the row so a second POST can't write twice. Each B10 test the plan lists for 5c exists and passes.

Nothing has to be fixed before merging. #1 is a usability bug that iPhone users will hit on the review page. The rest are small.

**Fixed since the 5B review:**
- #1: conflicts no longer return HubSpot's stored value (only `extracted`). Authentication is now a recorded decision to build it after Step 9.
- #2: a `pending` row is committed before any HubSpot call, on both the upload path and the review path.
- #3: the overwrite race is documented in the `save.py` docstring.
- #4: when a PATCH succeeds but the response body can't be read, the update is still recorded as successful.

---

## Findings, ranked

### #1: The review page can't show HEIC photos in Chrome, Firefox or Edge (score 5/10, edge case)
**Where:** `get_upload_photo` in `uploads.py`, which returns the stored bytes with `media_type=content_type`. The photo is shown by `<img src={uploadPhotoUrl(...)}>` in `ReviewUpload.tsx`.

**Why it's a problem:** `read_and_validate` accepts HEIC and stores the original bytes as `image/heic`. Only the copy sent to OpenAI is converted to JPEG (`image_prep.prepare_for_vision`). HEIC is the iPhone camera's default format, and a phone is the natural way to photograph a page of handwritten notes. Chrome, Firefox and Edge can't display HEIC in an `<img>`, so the left side of the review page shows a broken image. The page exists so someone can check the fields against the photo, and that check isn't possible without the image.

**Why change it:** Handwritten uploads can't be saved any other way, so this blocks the main 5c flow for iPhone users on most browsers. The tests don't catch it because every fixture is a PNG.

**Fix:** In `/photo`, when `content_type == "image/heic"`, decode the image with Pillow (the `pillow_heif` opener is already registered in `image_prep`), apply `exif_transpose`, and return a JPEG with `media_type="image/jpeg"`. You could reuse `prepare_for_vision(image, max_px=…)`, which already does this. Keep `no-store` and `nosniff`. JPEG, PNG and WebP are sent unchanged, as now.

**Convention:** When you store the original file, also check that every place that displays it can render the format. Storage formats and display formats are separate decisions.

### #2: A failed review save can't be retried; the user has to upload again and retype everything (score 4/10, edge case)
**Where:** `save_reviewed_upload` in `uploads.py`, which returns the stored result whenever `save.status != NEEDS_REVIEW`. Also `awaitsReview` in `UploadForm.tsx`, which only offers the review button for `needs_review`.

**Why it's a problem:** Take a review save that hits a temporary HubSpot error, such as a 5xx, a timeout, or a 403 before the notes scope is added. `save_contact` records `failed`. Every later POST to `/save` just returns that `failed` result, and the page no longer shows a review button. The values the person typed are lost apart from the `corrections` diff. To try again, they have to upload the same photo again and redo the review. Retrying would be safe, because the save path looks the contact up again and handles a 409. If the first attempt did create the contact, a retry merges into it and adds the one note that's missing (notes are only added after a successful save).

**Why change it:** Saves that fail on the review page cost the user their typing. On the upload path, a failure costs nothing, because the user just uploads again.

**Fix:** Allow `/save` when the status is `needs_review`, or when it's `failed` and the save came from the review page. Mark that with a flag, or use `corrections is not None` / `source_kind == "handwritten_notes"`. Keep the row lock and the `pending` commit so a retry still can't double-write. In the UI, show a **Try again** button on a failed handwritten save that reopens the page with the values the person entered. **Interim:** if this belongs with Step 8's retry work, write that down in the plan's Out of scope section.

### #3: The note wording isn't always accurate (score 2/10, correctness)
**Where:**
- `SaveOutcome` in `UploadForm.tsx` shows "Note added to the timeline", and `savedMessage` in `messages.ts` says "note added", whenever `note_id` is set.
- `_note_request` in `uploads.py` labels `datetime.now(UTC)` as "Uploaded …".

**Why it's a problem:**
- When the same photo is uploaded again, `_add_note` **reuses** the earlier note. No note is added, but the page still says one was. On the review path, any notes text the person edited on the second review is not sent to HubSpot, and the page still says a note was added.
- On a review save, "Uploaded <date>" is the time of the review, which can be days after the actual upload.

**Why change it:** These are small, but Step 6's PDF and audits will rely on these values being accurate.

**Fix:** Add `note_reused: bool` to `SaveOutcome` and `ContactSaveResult`, and show "Note already on the timeline" when it's set. Build the date line from `upload.created_at`, and keep `hs_timestamp` as the save time.

### #4: Phone extensions are rejected, now on the review page as well (score 2/10, carried over from 5B #5)
**Where:** `_PHONE_CHARS` in `save.py`, which `validate_review` uses through `value_problem`.

**Why it's a problem:** `555-010-2000 x204` still fails the character check. Before, this only sent a business card to review. Now the review page also returns a 422 ("Phone has unexpected characters"), so the person has to delete the extension to save.

**Fix:** Same as in 5B: allow an extension suffix (`(?:\s*(?:x|ext\.?)\s*\d{1,6})?$`) and remove it before counting digits and comparing.

---

## Considered and not flagged
- **XSS in the note body:** every transcribed line and the heading go through `html.escape`. The photo link has to be http(s) and is attribute-escaped. `_fit_escaped` never cuts an entity in half. Each of these is tested (`test_transcribed_text_is_html_escaped`, `test_link_is_attribute_escaped`, `test_one_huge_line_is_cut_without_breaking_entities`). The frontend shows notes as React text, never as HTML.
- **No authentication on `/save`, `/discard` and `/photo`:** anyone who has an upload's UUID could post their own values to `/save` and get them written to HubSpot. Authentication is deliberately deferred until after Step 9 (build plan decision, Dec 14). That section covers "every `/api/*` endpoint", so these three endpoints are included. The IDs are UUID4, which can't be guessed. `/photo` returns the raw image, which is more than `GET /uploads/{id}` returned before, so keep it on that checklist.
- **Two `/save` requests at once:** `SELECT … FOR UPDATE` plus committing `pending` before calling HubSpot means the second request sees "not needs_review". This is covered by `test_second_review_save_returns_the_first_result`.
- **Write gate:** `/save` has `require_verified_account`, and `save_contact` checks `verified` again. `/discard` writes nothing to HubSpot, so it's right that it has no gate.
- **Handwritten notes misread as a business card (or a prompt injected into the page):** this would skip the review page. But the uploader controls the image and could just as well upload a card, and the legibility and value checks still apply. So it gives an attacker nothing new.
- **Two uploads of the same photo at the same moment:** both could add a note, because the reuse check only sees committed rows. That needs identical bytes uploaded simultaneously, and the worst result is one extra timeline entry.
- **Notes longer than 50,000 characters:** Pydantic returns its generic `validation_error` instead of `invalid_review`, so the field isn't highlighted. Only an absurdly large request body triggers this.
- **The migration matches the models:** the columns are nullable, `corrections` is JSONB, and `status` is a plain VARCHAR(16) with no CHECK constraint, so `skipped` fits without a schema change.
- **B9 scopes:** the code assumes `crm.objects.contacts.write` covers notes, and the 403 message says so. The live test is the real check, and I didn't run it.

## Verification for whoever fixes these
- **#1:** add a small HEIC fixture (or create one with `pillow_heif` in the test). Then check that `GET /api/uploads/{id}/photo` returns `image/jpeg` and that Pillow can decode the bytes.
- **#2:** a Postgres test where a review save gets a mocked 503, so the status is `failed`. A second POST with a mocked 201 should then give `created`, with exactly one create call and one note.
- **#3:** a test where the same photo goes through twice. The second response should have `note_reused: true`, and the page should say "already on the timeline". Also check that the note body's date equals the upload's `created_at`.
- **#4:** `validate_review` accepts `555-010-2000 x204`.
- Then run `make check`, and `make test-live-hubspot` against Sinfra Dev.

## Inventory: what 5c adds
**New files:**
- `backend/app/services/hubspot/notes.py`
- `backend/app/services/hubspot/review.py`
- `backend/alembic/versions/20261214_0007_notes_and_review.py`
- `backend/tests/test_hubspot_notes.py`
- `backend/tests/test_hubspot_save_live.py`
- `backend/tests/fixtures/notes_handwritten.png`
- `frontend/src/components/Toast.tsx`
- `frontend/src/features/review/ReviewUpload.tsx`
- `frontend/src/features/review/ReviewUpload.test.tsx`
- `frontend/src/features/review/messages.ts`
- `frontend/src/features/upload/evidence.ts`

**New functions, classes and endpoints:**
- `notes.py`: `_fit_escaped()`, `_safe_link()`, `build_note_body()`, `HubSpotNotesClient.create_note()`, `get_hubspot_notes()`
- `review.py`: `ConfirmedValues` (`.as_contact()`), `_single_line()`, `validate_review()`, `find_corrections()`
- `save.py`: `NoteRequest`, `_add_note()`, `_with_reason()`. `value_problem()` is now public, and `review_reasons()` / `save_contact()` take a new `reviewed=` argument.
- `openai_extractor.py`: `NotesField`, `clean_notes()`. `CardExtraction` gains `source_kind` and `notes`.
- `uploads.py`: `GET /uploads/{id}/photo`, `POST /uploads/{id}/save`, `POST /uploads/{id}/discard`, `_source_kind()`, `_note_request()`, `_record_outcome()`. `_load()` gains `lock_save=`.
- `schemas/contacts.py`: `FieldCorrection`, `ReviewSaveRequest`
- Frontend:
  - `ReviewUpload`, `initialValues`
  - `Toast`
  - `savedMessage`
  - `evidenceText` / `isUnclear` / `sourceKindLabel` (moved into `evidence.ts`)
  - `ReviewPrompt`, `awaitsReview`, `TranscribedNotes`
  - `uploadPhotoUrl`, `saveReviewedUpload`, `discardUpload`, `reviewFieldErrors`

**New constants and columns:**
- `NOTES_PATH`, `NOTE_TO_CONTACT_ASSOCIATION`, `MAX_NOTE_BODY_CHARS`, `TRUNCATED_HTML`, `HEADINGS` (in `notes.py`)
- `REQUIRED_FIELDS` (in `review.py`)
- `NOTE_STATUSES` (in `save.py`)
- `MAX_NOTES_CHARS`, `_BULLET`, `_CONTROL` (in `openai_extractor.py`)
- `SourceKind`, `SOURCE_KINDS`, `NOTES_FIELD` (in `base.py`)
- `ContactSaveStatus.SKIPPED`
- Columns: `contact_extractions.source_kind`, `contact_extractions.notes`, `contact_saves.corrections`
- `.env.example`: `HUBSPOT_CONFLICT_EMAIL`
