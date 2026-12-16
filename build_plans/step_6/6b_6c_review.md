# 6b + 6c Review: Download endpoint, frontend and docs

**Branch:** `joel/step-six-pdf-summary`
**Checked against:** 6b (B7) and 6c (B8, B9), plus their tests (B12 parity, B13 route tests, B14 frontend) in [step-6-pdf-summary.md](step-6-pdf-summary.md)
**Date:** 2026-12-16

## Scope
This is a snapshot of commit `3d86ff9` ("6B+C endpoint for pdf download & frontend download button + docs"). The working tree is clean: nothing staged, unstaged or untracked.

**Files reviewed:**
- `api/routes/uploads.py` (`get_upload_summary_pdf`)
- `services/pdf/filename.py`
- `lib/api.ts`, `features/upload/{UploadForm.tsx,wording.ts}`, `lib/wording-cases.json`
- `README.md`, `HubSpot_CRM_Importer_Build_Plan.md`
- tests: `test_pdf_filename.py`, `test_pdf_wording_parity.py`, the new section of `test_uploads.py`, `UploadForm.test.tsx`, `wording.test.ts`

**Also read, to check behaviour:**
- `ReviewUpload.tsx` and `UploadForm.onReviewed`, for the post-review link
- `services/pdf/{render,summary,wording}.py`
- `save._add_note` and `_note_request`, for note reuse
- `db/models.py`, for the `created_at` timezone
- `tests/conftest.py`, for migrations

**Tests run:**
- `uv run pytest -q tests/` (Postgres up): **371 passed, 2 failed**. Both failures are new 6b tests (#1, #2).
- `uv run pytest` on the PDF unit tests (`test_pdf_{filename,wording_parity,summary,render}.py`): 75 passed.
- `npx vitest run src/features/upload src/features/review`: 73 passed.
- `npx tsc -b --noEmit`: exit 0. The JSON import in `wording.test.ts` typechecks.

**Not run:** `make check` as a whole (lint and format), the manual "done when" steps against Sinfra Dev, and opening a PDF in a second viewer.

## Verdict
The code matches the plan:
- the endpoint reuses `_load` + `_to_response`, so it uses the same data as the page;
- 404 is JSON, and a failed extraction still gets a PDF;
- the filename slug is ASCII-only, and the headers are the ones the plan lists;
- rendering runs off the event loop;
- the link uses `summaryPdfUrl`;
- the wording parity file is shared by both test suites;
- the README and the main plan's auth list are updated.

**Two findings need action before merging.** Both are failing tests, so `make check` is red:
- #1: the PDF justifies wrapped text, which breaks the text search the test relies on;
- #2: a test setup bug means note-text copying isn't proven through the route.

The other two findings are small test gaps.

**Fixed since the 6a review:**
- #1: a notes correction now shows "Edited on the review page (see Timeline note)", and `clean_text` turns line breaks into spaces.
- #2: "No note was added: <reason>".
- #3: `evidence_text` mirrors `evidenceText` and is in the parity file.
- #4: the note's text and HTML are built from the same kept lines.

## Findings, ranked

### #1: Wrapped PDF text is justified, so a route test fails and copied or searched text has double spaces (score 7/10, correctness)
**Where:** `services/pdf/render.py`, the `multi_cell` calls in `_Writer.heading`, `paragraph` and `row`, plus the note lines in `render_summary` (around lines 84, 93, 117, 122, 126, 194). The failure shows in `tests/test_uploads.py::test_summary_pdf_after_review_save_shows_corrections_and_notes` (line 1124).

**Why it's a problem:** fpdf2's `multi_cell` justifies text by default (`align="J"`). When a value wraps, every line except the last is stretched to the full width. On the handwritten upload, the "Save" row wraps, and pypdf reads it back as:

`Save Needs  review:  handwritten  notes  are  reviewed  before  saving;  phone  is\npartial`

So `assert "Needs review" in before` fails. The same stretched spacing reaches anyone who copies text out of the PDF or searches it for "Needs review", depending on the viewer. Values in the narrow column are also unevenly spaced, which looks odd for short card data. The test only passes in the other cases because those values fit on one line.

**Why change it:** it makes `make check` fail, and Step 6's "done when" starts with `make check` passing. It also makes the PDF's words behave differently from the page's words, which is what this step's parity rule is meant to prevent.

**Fix:** pass `align="L"` on every `multi_cell` in `render.py`, or set it once in a small helper. Rerun the test. Its later assertions, such as `"(blank) → 555-010-2000"` and the `- Wants a demo <b>in</b> January` note line, haven't been reached yet. Then add a `test_pdf_render` case with a value long enough to wrap, and assert its text reads back with single spaces.

**Convention:** left-align data documents. Justification is for prose columns. In a PDF, the stretched gaps between words can come back as extra spaces when the text is extracted.

### #2: The reused-note route test never triggers reuse, so it fails (score 6/10, test gap)
**Where:** `tests/test_uploads.py::test_reused_note_copies_its_stored_text` (line 1158). The handler at line 1169 returns `existing_contact(...)`.

**Why it's a problem:** `existing_contact()` (line 410) always returns contact id `"42"`, but the first upload created `"77"`. `_note_request` keys earlier notes by contact id. `save._add_note` then looks up `note.existing.get("42")`, finds nothing, and creates a new note. So `second["note_reused"]` is `False`. The production code is fine: `test_repeat_upload_reuses_note` (around line 985) returns id `"77"` and passes. But B13's "`note_text` … copied for `note_reused`" is currently proven by a failing test, so the route path has no coverage.

**Why change it:** a red test blocks `make check`. Until it's fixed, a regression in `existing_text` (for example, copying `None` for a Step 6 row) would go unnoticed.

**Fix:** have the handler return `httpx.Response(200, json={"id": "77", "properties": {...}})`, the same way the passing reuse test does. Alternatively, give `existing_contact` an `id=` parameter. Keep the `note_text` equality assertion, and also assert `second["note_text"]` is not `None`.

**Convention:** in a test about "the same record seen twice", make the mock return the same ID both times, and assert the precondition (`note_reused is True`) before the behaviour that depends on it. That part of this test is already right: it failed loudly instead of passing silently.

### #3: No frontend test for the download link after a review save (score 3/10, test gap)
**Where:** `UploadForm.test.tsx` and `ReviewUpload.test.tsx`.

**Why it's a problem:** B14 asks for the link "after an upload **and after a review save**". The behaviour works: `onReviewed` sets the saved result and returns to `UploadResult`, which renders the link. But only the after-upload case has a test. If someone later keeps the user on `ReviewUpload` after saving (Step 7 changes this screen), the link could disappear and no test would fail. B8's "on the review page after a save or discard" is met this way, not by a link inside `ReviewUpload`. That's fine, but nothing pins it down.

**Fix:** add an `UploadForm` test that uploads a `needs_review` handwritten result, opens review, mocks `POST /api/uploads/:id/save`, saves, and asserts the `Download PDF summary` link has `href="/api/uploads/<id>/summary.pdf"`. Do the same for discard.

### #4: No migration downgrade test (score 2/10, test gap)
**Where:** `tests/conftest.py:112` only runs `command.upgrade(cfg, "head")`.

**Why it's a problem:** B13 lists "Migration 0008 (built as 0009) upgrades and downgrades cleanly". The upgrade runs on every test session. The downgrade (`drop_column note_text`) never runs. The risk is low, because it's a single nullable column.

**Fix:** either do a one-off manual run of `alembic downgrade -1 && alembic upgrade head` against the dev DB, or add a test that does it on a scratch database. Or record it as "checked manually" in the plan.

## Considered and not flagged
- **Header injection through the filename:** `slugify` keeps only `[a-z0-9-]` after NFKD and an explicit transliteration table, caps the result at 40 and falls back to "upload". The test covers `Ødegård/../x"\r\n`, CJK and empty input.
- **Filename date:** `uploads.created_at` is `DateTime(timezone=True)`, so `.astimezone(UTC)` is correct. When `uploaded_at` is null, it falls back to `now`.
- **`asyncio.to_thread` instead of the plan's `run_in_threadpool`:** both run the work off the event loop, and this matches the `/photo` route.
- **404 and failed extraction:** `_load` raises the JSON `upload_not_found` error, and a failed extraction renders "Contact extraction failed…". Both are tested.
- **Same data as the page:** the route calls `_to_response` with the same `portal_id` and `app_base` as `GET /uploads/{id}`, and the tests compare the record link with `page["save"]["record_url"]`.
- **Unauthenticated read by UUID:** this is intended, documented in the README, and added to the main plan's "After Step 9" list along with `/photo`.
- **`<a download>` when the API is on another origin:** the browser ignores `download`, but `Content-Disposition: attachment` still forces a download.
- **Refactoring the page wording into `wording.ts`:** the strings are identical to the old inline JSX. `inlineLabel` matches the old `fieldLabel` (`replace(/_/g, ' ')`), and the colour classes for each status are unchanged.
- **Parity test skipped in a backend-only checkout:** `pytest.skip` when the JSON file is missing is reasonable. The frontend suite still checks the same cases.
- **Stale docstring:** `wording.py`'s docstring still says the page wording is in `UploadForm.tsx` (CrmMatch, SaveStatus) and that "6c adds a test". It is now in `features/upload/wording.ts`, and the test exists. This is cosmetic and worth a one-line touch-up.

## Verification for whoever fixes these
1. **#1:** `uv run pytest -q tests/test_uploads.py -k after_review_save` passes, plus a new `test_pdf_render` case where a 200-character status reads back with no `"  "`.
2. **#2:** `uv run pytest -q tests/test_uploads.py -k reused_note` passes, with `note_reused is True` and a non-null, equal `note_text`.
3. **#3:** a new `UploadForm` test (review save, and review discard) asserts the link `href`.
4. **#4:** `cd backend && uv run alembic downgrade -1 && uv run alembic upgrade head` on the dev DB runs cleanly.

Then `make db-up && make migrate && make check`, and the manual "done when" in the plan (download after `card_clear.png`, then open the record link in Sinfra Dev).

## Inventory: what 6b + 6c add
**New files:**
- `backend/app/services/pdf/filename.py`
- `backend/tests/test_pdf_filename.py`, `backend/tests/test_pdf_wording_parity.py`
- `frontend/src/features/upload/wording.ts`, `frontend/src/features/upload/wording.test.ts`
- `frontend/src/lib/wording-cases.json`

**New functions:**
- Backend:
  - route `get_upload_summary_pdf` (`GET /api/uploads/{id}/summary.pdf`)
  - `filename.slugify`, `filename.summary_filename`
- Frontend: `summaryPdfUrl` (`lib/api.ts`), `lookupText`, `saveStatusText` (`wording.ts`)
- Test helpers: `pdf_text`, `pdf_links` (`test_uploads.py`), `asSave` (`wording.test.ts`)

**New variables and constants:**
- `filename.MAX_SLUG`, `filename._TRANSLIT`
- `test_pdf_wording_parity.CASES_FILE`, `CASES`
- `wording.ts` `inlineLabel`
- `wording.test.ts` `saveDefaults`

**Changed:** `CrmMatch` and `SaveStatus` in `UploadForm.tsx` now delegate to `wording.ts`. Added the "Download PDF summary" link in `UploadResult`, a README "PDF summary (Step 6)" section, and `/photo` and `/summary.pdf` in the main plan's auth section.
