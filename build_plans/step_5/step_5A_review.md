# Step Review

**Branch:** `joel-step-five-save-contact` (Step 5a: create a contact when there's no match)  
**Date:** 2026-12-14

## Context
You asked for a review only, with no changes. This branch is the first one that **writes** to HubSpot, so a mistake here changes real CRM data. Below are the problems I found. Each one says what's wrong, why it happens, and the usual way to fix it. No code has been changed. The "Recommended fixes" section is the order I'd do the work in.

What I reviewed (all uncommitted on this branch):
- `backend/app/services/hubspot/save.py` (new)
- `backend/alembic/versions/20261214_0005_contact_saves.py` (new)
- `backend/app/services/hubspot/contacts.py`: `create`, `update`, `_raise_for_write`, `_message`, `_parse_contact`
- `backend/app/services/hubspot/account.py`: `account_verified`, `require_verified_account`
- `backend/app/api/routes/uploads.py`: save step, `_save_result`, extra join in GET
- `backend/app/db/models.py`, `backend/app/schemas/contacts.py`, `backend/app/schemas/uploads.py`

I did not run the tests.

---

## HIGH

### H1. Anyone who can reach the server can now create CRM contacts
**Where:** `uploads.py:50` `POST /api/uploads`. Nothing in `main.py` or the routers checks who is calling.
**Why it's a problem:** This was already true before, but it mattered less: the endpoint only stored photos and looked contacts up. Now it **creates contacts with the server's HubSpot token**. The caller brings their own OpenAI or OpenRouter key, so any valid key works. Someone who finds the URL can fill the portal with junk contacts, and nothing records who sent them. CORS doesn't stop this. It only limits which websites a browser will let call the API. `curl` ignores it.
**Convention:** Put authentication in front of every endpoint that writes. A shared API key or session dependency is the minimum, and a logged-in user is better. Record who made each write. Add a rate limit to write endpoints. This rule matters more than usual because the app writes automatically, with no human checking first.

### H2. HubSpot is written before the database record is saved (the "dual write" problem)
**Where:** `uploads.py:135` calls HubSpot. The `ContactSave` and `ContactExtraction` rows are committed later, at `uploads.py:146`.
**Why it's a problem:** If anything goes wrong between those two lines, the contact exists in HubSpot but there's no row saying the app made it, and the user gets a 500 error. A realistic way to trigger this: the model returns a `job_title` or name longer than 255 characters. HubSpot accepts it, then Postgres rejects it because those columns are `String(255)` (`models.py:86-90`). Nothing caps the length; `CardField` has no `max_length`. A cancelled request (client disconnects, server restarts) leaves the same orphan contact behind.
**Convention:** Use an intent log, sometimes called the outbox pattern:
1. Validate everything first, including lengths.
2. Save a `contact_saves` row with status `pending` and commit it.
3. Make the HubSpot call.
4. Update the row to `created` or `failed` and commit again.

A `pending` row that never moves on is exactly the "the write may or may not have happened" case Step 8 is meant to handle. The general rule: **save your record before any external side effect you can't undo.**

### H3. The "clear case" check lets a field through when it has no evidence
**Where:** `save.py:46-48` `review_reasons()`.
**Why it's a problem:** It only rejects fields whose evidence says `partial` or `unreadable`. A field with **no evidence entry** counts as clear. `ExtractedContact.evidence` is empty by default ("Empty for extractors that keep no evidence", `base.py:35`). So the sample extractor, the planned PDF extractor (Step 9), or any test fake would be written to HubSpot automatically. Your build plan (B3) says the opposite: "every non-blank value has legibility `clear`".
**Convention:** For safety checks, list what is allowed (allowlist) and reject everything else. Don't try to list what is forbidden (denylist). Write it as: for each non-blank value, `evidence.get(name)` must exist and its `legibility` must be `"clear"`; otherwise send it to `needs_review`. Missing information should block the write. Also, the `source_kind == "business_card"` check from B3 doesn't exist yet. Add it before 5c's handwriting support lands, or handwritten pages will be saved automatically.

---

## MEDIUM

### M1. Model output goes to HubSpot unchecked
**Where:** `save.py:52-64` `contact_properties()`.
**Why it's a problem:** Only the email is validated. Phone, names and job title are whatever the model read off the card, and a card is input anyone can make. Someone could print text on a card that tricks the model (prompt injection), or simply print very long text. Values that start with `=`, `+`, `-` or `@` are treated as formulas if the contacts are ever exported to a spreadsheet (CSV or formula injection). In 5c, the same text will go into note HTML.
**Convention:** Check values against what each field should look like before writing:
- Cap the length to match the DB columns.
- Phone: only digits, spaces, `+`, `(`, `)`, `-` and `.`, with at least 7 digits.
- Remove control characters.
- If a value fails, send the upload to `needs_review`. Don't quietly fix it.
- When exporting later, escape at that point (prefix `'` for CSV, `html.escape` for notes).

### M2. `UNCHANGED` is wrong when a contact already exists
**Where:** `save.py:93-95`.
**Why it's a problem:** Until 5b exists, a match always reports `unchanged`, meaning "nothing to write". But the card might have a different phone or job title than HubSpot. The status hides data you haven't saved, and nobody gets prompted to review it.
**Convention:** A status should describe what actually happened. Until merging exists, return `NEEDS_REVIEW` with a reason like "existing contact; merge not implemented yet", or only ship 5a and 5b together.

### M3. `save_contact` claims it never raises, but it can
**Where:** `save.py:11` (the docstring) and `save.py:99` (only `HubSpotError` is caught).
**Why it's a problem:** Any other exception, such as a bug or an unexpected response shape, escapes and causes the H2 failure: a 500 error, and no row for a write that may already have happened.
**Convention:** Where your code meets an external service, either (a) keep catching only the errors you expect and add the H2 intent row, so surprises still leave a trace, or (b) catch `Exception`, log it with the stack trace, and return `FAILED`. Option (a) is cleaner. Don't promise "never raises" in a docstring unless the code guarantees it.

### M4. No tests for any of the new code
`tests/` has nothing for `save.py`, `create` or `update`, the 409 path, the `contact_saves` table, or the new `save` field in the response. The plan's B10 and B11 lists these as required. Test the safety rules most: "not verified means **zero** HTTP calls", "partial legibility means needs_review", "409 leads to a re-lookup and no second create". An `httpx.MockTransport` that fails on any unexpected request makes the "zero calls" check easy.

### M5. The migration creates an index the model doesn't declare
**Where:** The migration creates `ix_contact_saves_hubspot_contact_id`, but `models.py:145` has no `index=True`.
**Why it's a problem:** The next `alembic revision --autogenerate` will compare the two and propose **dropping** the index. Compare `Upload.sha256`, which does this correctly with `index=True` plus a matching `create_index`.
**Convention:** Keep the model and the migration matching exactly, and check by running autogenerate and confirming it produces an empty migration. Also, `Enum(..., native_enum=False)` in SQLAlchemy 2 doesn't create a CHECK constraint unless you pass `create_constraint=True`, so the database will accept any string in `status`.

---

## LOW / NIT

- **L1. HubSpot's error text is shown to users** (`contacts.py` `_message`, up to 300 characters, saved in `reason` and returned by the API). HubSpot's 400 messages can repeat property values back. The convention is to log the detailed message and show users a short, fixed one.
- **L2. `create()` treats every 409 as "email already exists"** (`contacts.py` `create`). HubSpot's 409 body includes `Existing ID: N`. Reading it would avoid an extra request, and you could check the message before assuming it's a duplicate.
- **L3. Two lookups for the same email in one request** (Step 4's `lookup_contact` at `uploads.py:99`, then `save.py:92`). Re-checking right before the write is a good idea, so keep it. Just know it uses two HubSpot API calls per upload, which counts against rate limits.
- **L4. `SaveOutcome` is frozen but holds a mutable `list` and `dict`.** `frozen=True` only stops you reassigning the attributes; the list and dict inside can still be changed. Use `tuple[str, ...]` and `Mapping` if you want it truly read-only.
- **L5. `_save_result` uses `FieldConflict(**c)`** (`uploads.py:199`). One badly shaped JSONB row would make `GET /uploads/{id}` return a 500. `FieldConflict.model_validate(c)` gives clearer errors and is the Pydantic convention.
- **L6. The account check only runs at startup.** Blocking writes when that check fails is the right choice. But a brief network error at startup blocks writes until the next restart, and a token changed while the app runs is never re-checked. Mention this in the README.
- **L7. The plan and the code disagree:** the plan says the column is `error`, the code says `reason`. `require_verified_account` isn't used yet; that's fine until 5c, but the plan says every write path calls it.
- **Good choices:** the gate check uses `is True`, `quote(contact_id)` is used in the PATCH URL, `update` refuses an empty update, `create` refuses to run without an email, the default for `filled_fields` is correct, and Pydantic's `= []` defaults are safe because Pydantic copies them (a plain dataclass wouldn't).

---

## Recommended fixes
1. H3: make `review_reasons` an allowlist that requires evidence for every non-blank value.
2. M1 and H2: add a validator for values before they're written (lengths, phone shape); see the inventory below.
3. H2 and M3: commit a `pending` `ContactSave` row before calling HubSpot, then update it.
4. M2: return `NEEDS_REVIEW` on a match until 5b.
5. M5: add `index=True` on `ContactSave.hubspot_contact_id`; consider `create_constraint=True`.
6. M4: add `tests/test_hubspot_save.py`, plus `create`/`update` cases in `tests/test_hubspot_contacts.py` and `contact_saves` assertions in `tests/test_uploads.py`.
7. H1: add an auth dependency on `/api/uploads`. This needs a decision from you (shared key or user login), so it may become its own step.

## Verification
- `make check` (lint, types and unit tests) passes.
- New unit tests:
  - Evidence missing gives `needs_review`.
  - Not verified gives `blocked` with zero HTTP calls.
  - A 300-character `job_title` gives `needs_review`, never a HubSpot call.
  - 409 leads to a re-lookup and one create.
  - A match gives `needs_review`.
- `alembic revision --autogenerate` produces an empty migration.
- `make test-live-hubspot` against Symfra Dev: a new email gives `created`, and repeating it gives the same ID.

## Inventory: what this branch adds
**New files:** `backend/app/services/hubspot/save.py`, `backend/alembic/versions/20261214_0005_contact_saves.py`, `build_plans/step_5/step-5-save-contact.md`

**New functions and classes:**
- `save.py`: `SaveOutcome`, `review_reasons()`, `contact_properties()`, `save_contact()`, constant `UNCERTAIN`
- `contacts.py`: `HubSpotContactsClient.create()`, `.update()`, `_raise_for_write()`, `_message()`, `_parse_contact()` (moved out of `find_by_email`), constants `CONTACTS_PATH`, `FIELD_TO_PROPERTY`
- `account.py`: `account_verified()`, `require_verified_account()`
- `models.py`: `ContactSaveStatus` (enum), `ContactSave` (table `contact_saves`)
- `schemas/contacts.py`: `FieldConflict`, `ContactSaveResult`
- `uploads.py`: `_save_result()`; `_to_response()` now takes a `save` argument

**New variables and fields:** `fields` (set up before the `try` in `create_upload`), `outcome`, `save`; `UploadResponse.save`; log field `save_status`; DB columns `status`, `hubspot_contact_id`, `filled_fields`, `conflicts`, `hubspot_note_id`, `reason`
