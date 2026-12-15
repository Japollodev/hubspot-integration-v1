# Step 5: Save a clear case (plus notes)

From [HubSpot_CRM_Importer_Build_Plan.md](../HubSpot_CRM_Importer_Build_Plan.md):

> **Build:** Create a contact when there is no match. Fill blank fields on a match and hold conflicts for review.
> **Done when:** The first upload creates a contact. A repeat returns the same ID. A matching contact's blank phone field can be filled.

**Added to this step (not in the original plan): notes.** Every save also adds a HubSpot **Note** to the contact's timeline:

| What was uploaded | Note body                                                                                                        |
| ----------------- | ---------------------------------------------------------------------------------------------------------------- |
| A business card   | `Business card upload` (plus date and the uploaded file's HubSpot link when present)                             |
| Handwritten notes | `Handwritten notes upload`, followed by the talking points, descriptions and reminders transcribed from the page |

A note always adds a new timeline entry and never overwrites a field, so it doesn't collide with the "fill blanks, hold conflicts" rule, and Step 6's PDF can include it.

**Also added: a review page for handwritten notes.** Contact details read from handwriting (phone, email) are where misreads happen, so a handwritten-notes upload is **never saved automatically**. The user confirms or corrects the fields and notes on a review page, then saves. A toast confirms the save afterwards. Business cards that are a clear case still save automatically.

This is the first step that **writes** to HubSpot. Every write must go to the test account.

**Also added: website (optional).** Contacts now carry a `website` field next to first name, last name, email, phone and job title. It is extracted, stored, shown on the page and written to HubSpot's `website` property, but never required: a missing website doesn't block anything, and an unclear one is left blank instead of holding the contact for review.

---

## Where things stand (`joel-step-five-save-contact`, from `main` @ `8ea5f95`)

| Area            | State                                                                                                                                                                                                                                                                                   |
| --------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Step 4          | Merged. `lookup_contact()` returns matched / no_match / not_checked / failed. Saved on `contact_extractions` (`hubspot_lookup_status`, `hubspot_contact_id`, `hubspot_lookup_error`).                                                                                                   |
| Account guard   | `verify_hubspot_account()` runs at startup and sets `app.state.hubspot_account_verified`. Nothing reads it yet. **Step 5 writes must require it.**                                                                                                                                      |
| Contacts client | `HubSpotContactsClient.find_by_email()` only. Unknown email = HTML 404 with `x-hubspot-correlation-id`.                                                                                                                                                                                 |
| Extraction      | OpenAI or OpenRouter vision model; prompt is business-card only (`USER_PROMPT = "Extract the contact details from this business card."`). Fields: first_name, last_name, email, phone, job_title, each with legibility evidence. Non-"clear" values are blanked by `apply_blank_rules`. |
| App scopes      | `crm.objects.contacts.read`, `crm.objects.contacts.write`, `files.read/write/delete`, `oauth`. No notes scope yet (see A2).                                                                                                                                                             |
| Migrations      | 0001–0004.                                                                                                                                                                                                                                                                              |

---

## Part A: HubSpot portal (Sinfra Dev test account)

### A1. Confirm you're in the test account

`HUBSPOT_PORTAL_ID` in `.env` = Sinfra Dev's Hub ID. `make dev` logs **HubSpot account confirmed**. If not, stop: Step 5 code refuses to write without it.

### A2. Check the scope for notes

Notes are their own CRM object. Creating one and attaching it to a contact may need a notes write scope in addition to `crm.objects.contacts.write`.

1. In the developer portal, open the app's scope picker and search "notes".
2. If a notes write scope is listed, add it to `requiredScopes` in `hubspot-app/src/app/app-hsmeta.json` (Part B does this file edit), then `hs project upload` and **reinstall** in Sinfra Dev so the token gains it.
3. The B9 live test is the real check: a `403` on note creation names the missing scope.

### A3. Seed the contacts the tests need

In Sinfra Dev → CRM → Contacts:

| Seed             | Email                                 | Fill                                                               | Leave blank | Purpose                         |
| ---------------- | ------------------------------------- | ------------------------------------------------------------------ | ----------- | ------------------------------- |
| Blank-phone seed | `HUBSPOT_SEED_EMAIL` (already exists) | names, job title                                                   | **phone**   | "blank phone can be filled"     |
| Conflict seed    | e.g. `conflict.seed@example.com`      | names, phone, job title **different** from what the test card says | nothing     | "conflict is held, not written" |

Add the second one to `.env`: `HUBSPOT_CONFLICT_EMAIL=...`.

### A4. Plan for cleanup

Live tests create contacts. Use a unique email per run (`step5-{uuid}@example.com`) and have the test delete what it created. If anything is left, delete it by hand in Sinfra Dev. Never point these tests at the prod portal.

---

## Part B: Work in this repo

Run `make check` after each part. Commit after 5a, 5b and 5c.

### 5a. Write safety and create-on-no-match

**B1. Write gate** (`services/hubspot/account.py`)

- `require_verified_account(request)` dependency: raises `AppError(code="hubspot_unverified", status_code=503)` unless `app.state.hubspot_account_verified is True`.
- Every write path calls it. Outside tests, an unset `HUBSPOT_PORTAL_ID` now means "no writes" (status `blocked`), not just a warning.

**B2. Contacts client writes** (`services/hubspot/contacts.py`)

- `create(properties) -> HubSpotContact`: `POST /crm/v3/objects/contacts`, body `{"properties": {...}}`.
  - `409` (email already exists, e.g. created by another request since the lookup) → look up again by email and return that contact. Never create twice.
- `update(contact_id, properties) -> HubSpotContact`: `PATCH /crm/v3/objects/contacts/{id}`.
- Map our fields to HubSpot properties: `first_name→firstname`, `last_name→lastname`, `email`, `phone`, `job_title→jobtitle`.
- Same error rules as `find_by_email`; writes use the normal (30 s) timeout, not the 8 s lookup timeout.

**B3. Save service** (`services/hubspot/save.py`)
`async def save_contact(client, extraction, *, verified: bool) -> SaveResult`

1. If not `verified` → `blocked`.
2. Decide if this is a **clear case**: `source_kind == "business_card"`, normalized email present, **and** every non-blank value has legibility `clear`. Otherwise → `needs_review`. **Every handwritten-notes upload lands here** and goes to the review page (B16); other `needs_review` cases are resolved in Step 7, which reuses that page.
3. **Look up again** right before writing. Never trust the stored Step 4 result: it can be stale (Step 8 relies on this).
4. No match → `create` with the non-blank fields → `created`.
5. Match → 5b.
6. Any `HubSpotError` → `failed` with the message. Never raises.

**B4. Storage** (migration `0005_contact_saves`)
New table `contact_saves` (one row per upload):
`id`, `upload_id` (unique FK), `status` (`created | updated | unchanged | needs_review | blocked | failed`), `hubspot_contact_id`, `filled_fields` (JSONB list), `conflicts` (JSONB: `{field: {"hubspot": ..., "extracted": ...}}`), `hubspot_note_id`, `error`, timestamps.

**B5. Wire into `POST /api/uploads`**
After the lookup, call `save_contact` and store the row. Failures are recorded, never raised (same rule as Files and lookup). Add `save` to `UploadResponse` and to `GET /api/uploads/{id}`.

### 5b. Fill blanks, hold conflicts

**B6. Merge rules** (`services/hubspot/merge.py`, pure function, heavily unit-tested)
For each field we extracted (non-blank):

| HubSpot value          | Result                                                  |
| ---------------------- | ------------------------------------------------------- |
| blank                  | **fill** (goes in the PATCH, listed in `filled_fields`) |
| same after normalizing | nothing                                                 |
| different              | **conflict**: not written, stored in `conflicts`        |

Normalizing for comparison only (never for what's written): trim + casefold for names and job title; digits-only for phone (so `+1 (555) 010-2000` = `15550102000`). Email is the match key, so it's never a conflict. Website: casefold and ignore `http(s)://`, a leading `www.` and a trailing `/` (so `https://www.example.com/` = `example.com`).

Result status: some fills → `updated`; nothing to do → `unchanged`; any conflict → still apply the safe fills, and record the conflicts. The page shows them for review.

### 5c. Notes, and handwritten-notes uploads

**B7. Teach extraction about the two upload kinds** (`services/extraction/`)

- `base.py`: add to `ExtractedContact`:
  - `source_kind: Literal["business_card", "handwritten_notes", "unknown"]`
  - `notes: str | None`: talking points / descriptions transcribed from handwritten notes; `None` for business cards.
  - evidence entry for `notes`, same legibility rules.
- `openai_extractor.py`:
  - Prompt: "This image is either a business card or a page of handwritten notes about a contact." Ask the model to classify `source_kind`, extract contact fields as before (if present), and for handwritten notes transcribe the remaining content into `notes` **verbatim**, as bullet points, never summarizing or inventing. Illegible words become `[illegible]`.
  - Keep `apply_blank_rules` for contact fields. For `notes`, keep legible text and mark the rest; don't drop the whole note for one bad word.
  - `USER_PROMPT` no longer says "business card".
- `sample.py`: a handwritten sample for tests.
- Migration (fold into 0005): `contact_extractions.source_kind`, `contact_extractions.notes`.
  **As built:** 0005 and 0006 had already shipped, so 5c's columns (these two and `contact_saves.corrections`) are in a new migration, `0007_notes_and_review`.
- Frontend `ContactCard.tsx`: show the upload kind and the transcribed notes.

**B8. Create the note** (`services/hubspot/notes.py`)

- `create_note(contact_id, body_html, timestamp) -> note_id`:
  `POST /crm/v3/objects/notes` with
  ```json
  {
    "properties": { "hs_note_body": "...", "hs_timestamp": "<ISO 8601>" },
    "associations": [
      {
        "to": { "id": "<contact id>" },
        "types": [
          { "associationCategory": "HUBSPOT_DEFINED", "associationTypeId": 202 }
        ]
      }
    ]
  }
  ```
  (`202` = note → contact.)
- Body builder:
  - business card → `<p>Business card upload</p>` + date + file link if `hubspot_url` exists
  - handwritten notes → `<p>Handwritten notes upload</p><ul><li>…</li></ul>`
  - **HTML-escape every transcribed line** (`html.escape`). `hs_note_body` is rendered as rich text in HubSpot, so raw model output must never be injected as markup.
  - Cap length (e.g. 10 000 chars) and say so in the note if truncated.
- In `save_contact`: after create/update succeeds, add one note. Store `hubspot_note_id`.
- **No duplicate notes:** if an earlier upload with the **same `sha256`** already has a saved note on the same contact, skip and reuse it. This is what makes "a repeat returns the same ID" also mean "no second note".
- A note failure doesn't undo the contact: status stays `created`/`updated`, with `error` set ("note not saved").
- `needs_review` and `blocked` saves add no note (nothing was written).

**B9. Scopes**
If A2 found a notes scope, add it to `requiredScopes` in `hubspot-app/src/app/app-hsmeta.json` and update the scope comment in `config.py` and `.env.example`.

**B16. Review page for handwritten notes**

Backend:

- `GET /api/uploads/{id}/photo`: streams the stored photo bytes from Postgres (`Content-Type` from the upload row, `Cache-Control: private, no-store`). Needed so the page can show the original next to the fields.
- `POST /api/uploads/{id}/save` with the confirmed values:

  ```json
  {
    "first_name": "...",
    "last_name": "...",
    "email": "...",
    "phone": "...",
    "job_title": "...",
    "notes": "..."
  }
  ```

  - Validate again: email through `normalize_email` (invalid → `422` with the field named), phone at least 7 digits, lengths capped.
  - Values the user confirmed count as `clear`, then run the same `save_contact` path (re-lookup → create or fill blanks / hold conflicts → one note).
  - Store what the user changed vs. what was extracted (`contact_saves.corrections`, JSONB) so Step 6's PDF and audits can show it.
  - Only allowed while the save status is `needs_review`; a second POST after a save returns the existing result (no double write, no second note).
  - Write gate (B1) applies.

Frontend (`features/review/ReviewUpload.tsx`, route or panel opened from the upload result):

- Left: the photo (from `/photo`). Right: editable fields and the notes text area, prefilled from extraction.
- Highlight fields whose evidence legibility is `partial` or `unreadable`, showing the model's `source_text` (e.g. `555-01?-2000`) as a hint. Blank fields show as empty inputs, not hidden.
- Email and phone are required before **Save to HubSpot** is enabled; inline validation messages come from the `422` response.
- Buttons: **Save to HubSpot**, **Discard** (marks the upload skipped, writes nothing).
- After the save: a **toast** ("Saved to HubSpot: contact #id, note added", or the conflict count), then show the same outcome block as B14.
- The upload result for a handwritten upload says "Review before saving" with a button to this page, instead of saving.

Migration: fold `corrections` into 0005; add `skipped` to the save status values.

### Tests

**B10. Unit tests (mocked, `httpx.MockTransport`)**

- Merge rules: blank → fill, equal (case and phone formatting) → nothing, different → conflict, mixed.
- Clear-case gate: partial legibility → `needs_review`; no email → `needs_review`; unverified account → `blocked` with **zero** HubSpot calls.
- Create: 201 → `created`; 409 → re-lookup → same ID, no second create.
- Update: only blank fields in the PATCH body; conflicts never sent.
- Notes: association type 202, correct body per `source_kind`, HTML escaping (`<script>` in notes arrives escaped), truncation.
- Duplicate photo: second upload of the same bytes → same contact ID, **one** note.
- Note failure → contact status kept, error recorded.
- Review save: handwritten upload → `needs_review` with zero HubSpot calls; `POST /save` with a bad email → `422` naming `email`; valid values → `created`, `corrections` stored; second POST → same result, no extra calls; `/photo` returns the bytes with `no-store`.
- Vitest: review page highlights a `partial` field, blocks Save without email/phone, shows the toast after a successful save.

**B11. Upload tests (Postgres)**
`contact_saves` row persisted for each status; `GET /api/uploads/{id}` returns the same `save` block.

**B12. Fixtures**
Add `backend/tests/fixtures/notes_handwritten.png`: a **synthetic** page of handwritten-style notes (a name, an email, 3–4 talking points). No real person's details.

**B13. Live tests** (`tests/test_hubspot_save_live.py`, `@pytest.mark.live`, `make test-live-hubspot`)
Refuses to run unless the portal check passes. Then:

1. New unique email → `created`; same input again → same ID, `unchanged`, one note.
2. Blank-phone seed + a phone → `updated`, phone filled.
3. Conflict seed → conflicts recorded, HubSpot values unchanged.
4. Note exists and is associated with the contact.
5. Clean up: delete created contacts and notes. **Reset the blank-phone seed's phone to blank** so the test can run again.

### Frontend

**B14. Show the save outcome** (`UploadForm.tsx`, `lib/api.ts`)

- `created` → "Created contact #id" (link)
- `updated` → "Updated contact #id: filled phone"
- `unchanged` → "Already up to date (#id)"
- `needs_review` → amber "Needs review: …" (Step 7 adds the fix-it UI)
- `conflicts` → list: field, HubSpot value, card value, "not changed"
- `blocked` / `failed` → reason
- Note: "Note added" with its text
- Vitest case per status.

### Docs

**B15.** README section on saving and notes. Add the notes addition to the Step 5 row of `HubSpot_CRM_Importer_Build_Plan.md`, and mention it under Step 6 (PDF includes the note).

---

## Verification ("done when", plus notes)

1. `make db-up && make migrate && make check` all pass.
2. `make test-live-hubspot` passes against Sinfra Dev.
3. In the app (localhost:5173):
   - Upload `card_clear.png` with an email not in HubSpot → **Created contact #id**; the contact exists in Sinfra Dev with a **Business card upload** note on its timeline.
   - Upload the same photo again → same ID, **Already up to date**, still **one** note.
   - Upload a card for the blank-phone seed → **Updated: filled phone**; HubSpot shows the phone.
   - Upload a card for the conflict seed → conflicts listed, HubSpot unchanged.
   - Upload `notes_handwritten.png` → **Review before saving**, nothing written yet. Open the review page: photo on the left, fields and notes on the right, unclear fields highlighted. Correct a field, save → toast confirms; the contact exists with a **Handwritten notes upload** note containing the talking points.
   - Upload `card_blurry_email.png` → **Needs review**, nothing written.
4. Refresh `GET /api/uploads/{id}` for each: same result.

## Out of scope (later steps)

- Fixing conflicts and non-handwritten `needs_review` cases from the UI → Step 7 (reuses the B16 review page).
- Retrying a write that may or may not have happened → Step 8 (this step already re-looks-up before writing and handles 409, which Step 8 builds on).
- PDF summary including the note → Step 6.
- PDF input → Step 9.
