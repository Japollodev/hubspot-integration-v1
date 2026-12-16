# Step 6: Download the PDF summary

From [HubSpot_CRM_Importer_Build_Plan.md](../../HubSpot_CRM_Importer_Build_Plan.md):

> **Build:** Generate a PDF summary from the same result shown on the page. Include the HubSpot status and a record link when confirmed. Include the Step 5 note and any review corrections.
> **Done when:** You can download a summary for a confirmed test contact and open the CRM record from it.

The one rule that shapes everything below: **the PDF is a second view of the same data as the page, never a second source of truth.** It is built from the same `UploadResponse` that `GET /api/uploads/{id}` returns, rendered on request, and never stored. If the page and the PDF disagree, that's a bug.

This step only **reads**. It makes no HubSpot calls and writes nothing except one new column (B4).

---

## Where things stand (`joel/step-six-pdf-summary`, from `main` @ `4e85c98`)

| Area | State |
|---|---|
| Step 5 | Merged (PR #4). Uploads create or fill-blank contacts, hold conflicts, add one timeline note, and send handwritten notes to a review page. |
| What the page shows | `UploadResponse`: upload info, `contact` (fields + per-field `evidence`), `crm` (Step 4 lookup), `save` (status, `contact_id`, `record_url`, `filled_fields`, `conflicts` (uploaded value only), `note_id`, `note_reused`, `reason`, `corrections`). |
| Record link | `contact_record_url()` builds `https://app.hubspot.com/contacts/{portal}/record/0-1/{id}` when `HUBSPOT_PORTAL_ID` is set. |
| Note text | **Not stored.** `notes.py` builds the HTML body and sends it; only `hubspot_note_id` is saved. The PDF needs the text (B4). |
| Upload date | `uploads.created_at` exists in the DB but isn't in `UploadResponse`. |
| PDF code | `services/pdf/__init__.py` is an empty placeholder. No PDF library installed. |
| Photo display | `GET /api/uploads/{id}/photo` already converts HEIC to JPEG (5c review #1). |
| Auth | None yet (deferred to "After Step 9" in the main plan). |

---

## Part A: HubSpot portal

Nothing new to set up. One check:

### A1. Confirm the record link opens in the test account
1. `HUBSPOT_PORTAL_ID` in `.env` is Sinfra Dev's Hub ID (already required by Step 5's write gate).
2. Upload a clear card, open the "Created contact #id" link on the page, and confirm it lands on the record **in Sinfra Dev**.
3. If the account URL starts with `app-eu1.hubspot.com` (EU data centre) instead of `app.hubspot.com`, the links are wrong: B1 adds a setting for that.

---

## Part B: Work in this repo

Run `make check` after each part. Commit after 6a, 6b and 6c.

### 6a. Summary data and the PDF renderer

**B1. Record link setting** (`core/config.py`, `.env.example`, `services/hubspot/lookup.py`)
- Add `hubspot_app_base: str = "https://app.hubspot.com"` (`HUBSPOT_APP_BASE`) and use it in `contact_record_url()`. Default unchanged; EU accounts set `https://app-eu1.hubspot.com`.
- Only allow `https://` values (startup error otherwise), so a link in the PDF can never be anything else.

**B2. Library**
- `uv add fpdf2` (pure Python; no system packages, so the Dockerfile doesn't change). Chosen over ReportLab because it doesn't parse markup in text by default: card text is drawn as plain text, so a name like `<b>Ada</b> & Co` can't change formatting or break rendering.
- `uv add --dev pypdf` to read the PDFs back in tests.
- Bundle a Unicode TTF font in `backend/app/services/pdf/fonts/` (DejaVu Sans regular + bold, with its licence file). The built-in PDF fonts only cover Latin-1, so names like `Zoë Ødegård` or `Łukasz` would fail without it.

**B3. Summary view model** (`services/pdf/summary.py`, pure function, no PDF code)
`build_summary(resp: UploadResponse, *, generated_at: datetime) -> Summary`, a plain dataclass of labelled sections, all text already decided:

| Section | Content |
|---|---|
| Header | "Contact import summary", generated date/time (UTC), upload ID |
| Upload | file name, type, size, uploaded at, upload kind (business card / handwritten notes / unknown) |
| Contact | name, email, phone, job title, website. Each value with its status: **clear**, **partial**, **unreadable**, **not on the card**. Website is **plain text, never a link**. |
| Review corrections | Only when `save.corrections` is non-empty: one row per field, "Read from upload" → "Confirmed". A blank on either side shows as "(blank)". |
| HubSpot | lookup result in words, then the save status in words (same wording as the page): created / updated (filled: …) / already up to date / not changed / needs review: reason / not saved: reason / save failed: reason / save did not finish / discarded. |
| Record link | **Only when confirmed**: status is created, updated or unchanged **and** `record_url` is set. Shown as "Open contact #id in HubSpot" with the URL printed underneath too (some PDF viewers block links). Otherwise: "No HubSpot record yet". |
| Conflicts | Field name and the uploaded value, "not changed in HubSpot". **No HubSpot values** (same rule as the API until there is authentication: 5b review #1). |
| Timeline note | Heading ("Business card upload" / "Handwritten notes upload"), then the note's talking points as a list. "Same note as an earlier upload of this photo" when `note_reused`. "No note was added" when `note_id` is null; include the reason if the note failed. |

Shared wording: put the status strings in one place (`services/pdf/wording.py`) and keep them identical to the page (`UploadForm.tsx` / `messages.ts`); a test asserts they match (B12).

**B4. Store the note text** (migration `0008_note_text`)
- Add `contact_saves.note_text` (Text, nullable): the **plain text** of the note that was sent (heading, date line, one line per talking point), before HTML escaping.
- Set it in `save._add_note` alongside `note_id`; for `note_reused`, copy the earlier row's `note_text`.
- Return it as `save.note_text` in `UploadResponse`.
- **As built:** the migration is `0009_note_text` (`0008` was already used by 5c's `note_reused`).
- Rows from before 6 have `note_text = NULL`: the PDF falls back to rebuilding it from `extraction.source_kind` + confirmed notes (corrections) or extracted notes, marked "(reconstructed)".

**B5. Upload date in the response**
Add `uploaded_at` (from `uploads.created_at`) to `UploadResponse` and the frontend type. The page can show it too.

**B6. Renderer** (`services/pdf/render.py`)
`render_summary(summary: Summary) -> bytes`
- A4 portrait, margins 18 mm, DejaVu Sans 10 pt body, 14 pt title.
- Every value is drawn as text with wrapping (`multi_cell`), never as markup. Long values wrap; long notes flow onto more pages, with page numbers in the footer ("Page 1 of 2").
- Clip each single value to 500 characters with "…" (the DB allows up to 320; notes have their own cap) so a hostile value can't produce a huge PDF.
- Remove control characters before drawing (keep newlines in notes only).
- Characters the font doesn't have (emoji, CJK) render as a placeholder box and **never raise**.
- PDF metadata: title "Contact import summary", no contact name or email (metadata is easy to overlook when a file is forwarded).
- Deterministic apart from the generated-at time (helps tests).

### 6b. Download endpoint

**B7. `GET /api/uploads/{id}/summary.pdf`** (`api/routes/uploads.py`)
- Load with the same `_load()` + `_to_response()` that `GET /api/uploads/{id}` uses, then `build_summary` → `render_summary`. One code path: if the page is right, the PDF is right.
- 404 (JSON error) for an unknown ID. A failed extraction still returns a PDF (it says so).
- Headers:
  - `Content-Type: application/pdf`
  - `Content-Disposition: attachment; filename="contact-summary-<slug>-<yyyy-mm-dd>.pdf"` where `<slug>` is the last name (or "upload") reduced to ASCII `a-z0-9-`, max 40 chars. Never put raw card text in a header.
  - `Cache-Control: private, no-store`, `X-Content-Type-Options: nosniff`
- Render off the event loop (`run_in_threadpool`), like the HEIC conversion.
- No auth yet: anyone with an upload ID can download the PDF. Add this endpoint to the list in the main plan's "After Step 9: authentication" section (along with `/photo`).

### 6c. Frontend and docs

**B8. Download button** (`lib/api.ts`, `UploadForm.tsx`, `ReviewUpload.tsx`)
- `summaryPdfUrl(id)` next to `uploadPhotoUrl`.
- "Download PDF summary" link (`<a href download>`) under the upload result, and on the review page after a save or discard.
- Because the PDF is built on request, downloading after a review save already reflects the save. No caching, nothing to refresh. (Step 7's "refreshed PDF reflects the result" relies on this.)

**B9. Docs**
- README: a "PDF summary (Step 6)" section: what's in it, the "same data as the page" rule, `HUBSPOT_APP_BASE`, no auth yet.
- README layout: `services/pdf/  Step 6: PDF summary` (already listed).
- Main build plan: add `/photo` and `/summary.pdf` to the authentication section's list.

### Tests

**B10. Summary view model** (`tests/test_pdf_summary.py`, no PDF parsing needed)
- Record link only for created / updated / unchanged with a `record_url`; none for needs_review, blocked, failed, pending, skipped, or when `HUBSPOT_PORTAL_ID` is unset.
- Corrections section appears only when there are corrections; "(blank)" on either side.
- Conflicts never include a HubSpot value.
- Website is never a link.
- Note: stored `note_text` used; reused wording; "No note was added"; reconstructed fallback for old rows.
- Failed extraction and missing `save` (very old rows) still produce a summary.

**B11. Renderer** (`tests/test_pdf_render.py`, read back with `pypdf`)
- Output starts with `%PDF-` and parses.
- Text contains the contact values, the status wording and the note points.
- Exactly one link annotation, pointing at the record URL, when confirmed; zero otherwise.
- Hostile text renders literally and doesn't break: `<b>x</b>`, `&amp;`, `%PDF`, `)` `(` `\`, `javascript:alert(1)` as a website (text, no link).
- Unicode: `Zoë Ødegård`, `Łukasz` render; emoji and CJK don't raise.
- A 10 000-character note spans several pages with "Page n of m".
- Metadata has no contact name or email.

**B12. Wording parity**
**As built (6c):** the cases live in `frontend/src/lib/wording-cases.json` (lookup, save, note and evidence wording). `features/upload/wording.test.ts` runs them against the page's functions (`wording.ts`, `evidence.ts`, `messages.ts`), and `backend/tests/test_pdf_wording_parity.py` runs the same file against `services/pdf/wording.py`.
**As built (6a):** the shared wording lives in `services/pdf/wording.py`; the parity test itself lands in 6c with the frontend export.
**After the 6a review:** the parity test must also cover `wording.evidence_text` against `evidenceText` in `features/upload/evidence.ts` (6a review #3), not only the status strings.
A test that loads the status strings from `wording.py` and from the frontend (`messages.ts`/`UploadForm.tsx` via a small exported map) and asserts they're the same, so the page and PDF can't drift.

**B13. Route tests** (`tests/test_uploads.py`, Postgres)
- 200 with the headers above; filename slug from a last name with accents and slashes (`Ødegård/../x` → `odegard-x`).
- 404 for an unknown ID.
- The PDF's text matches `GET /api/uploads/{id}` for: a created contact, a held conflict, a review save with corrections, a failed extraction.
- `note_text` stored on save and returned; copied for `note_reused`.
- Migration 0008 upgrades and downgrades cleanly. **As built:** the migration is 0009. The downgrade is checked by hand, not by a test (6b/6c review #4): `cd backend && uv run alembic downgrade -1 && uv run alembic upgrade head` against the dev DB.

**B14. Frontend tests**
- The download link appears with the right `href` after an upload and after a review save.

---

## Verification ("done when")

1. `make db-up && make migrate && make check` all pass.
2. In the app (localhost:5173) against Sinfra Dev:
   - Upload `card_clear.png` with an email not in HubSpot → **Created contact #id**. Click **Download PDF summary**: the file opens, shows the contact, "Created contact", the note ("Business card upload"), and the record link. Click the link: the contact opens in Sinfra Dev. **(This is Step 6's "done when".)**
   - Upload a card for the conflict seed → PDF lists the conflicting fields with the uploaded values only.
   - Upload `notes_handwritten.png`, correct a field on the review page, save, download → PDF shows the corrections table and the handwritten talking points.
   - Upload `card_blurry_email.png` → PDF says "Needs review", has no record link.
3. Open one PDF in a second viewer (browser + Preview/Acrobat) to check fonts and the link.

## Out of scope (later steps)
- Resolving conflicts and other exceptions from the UI → Step 7 (its "refreshed PDF reflects the result" works because the PDF is built on request).
- Recovering an interrupted save → Step 8 (the PDF already shows "Save did not finish" for `pending`).
- PDF **input** → Step 9.
- Authentication on the download → "After Step 9".
- Storing PDFs, emailing them, attaching them to the HubSpot record, or batch summaries.
