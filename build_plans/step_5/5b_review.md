# 5b Review: fill blanks, hold conflicts

**Branch:** `joel-step-five-save-contact`  
**Checked against:** section 5b of [step-5-save-contact.md](step-5-save-contact.md)  
**Date:** 2026-12-14

## Scope
**What I reviewed:** the staged and unstaged changes on `joel-step-five-save-contact`, as of 2026-12-14:
- `backend/app/services/hubspot/merge.py` (new)
- `backend/app/services/hubspot/save.py`
- `backend/app/api/routes/uploads.py`
- `backend/app/db/models.py`
- `frontend/src/features/upload/UploadForm.tsx`
- the new or changed tests in `test_hubspot_merge.py`, `test_hubspot_save.py`, `test_uploads.py` and `UploadForm.test.tsx`

**Test run:** `pytest tests/test_hubspot_merge.py tests/test_hubspot_save.py` gave **51 passed**. I didn't run the Postgres upload tests or the Vitest tests.

## Verdict
5b matches the plan:
- Fields that are blank in HubSpot get filled.
- Values that match after normalizing are left alone.
- Values that differ are held as conflicts and never sent to HubSpot.
- Email is never filled or flagged.
- Normalizing is only used to compare values; HubSpot gets the extracted value exactly as read.
- A 409 (contact already exists) leads into the same merge step.

The tests cover each rule in the plan's B10 list for 5b. Only one finding needs work before the step ships (#1). The rest are smaller and listed by priority.

**Fixed since the 5A review:**
- H3: the clear-case check now requires each value to be read `clear`, and blocks values with no evidence.
- M1: lengths, control characters and phone shape are checked before writing.
- M2: a matched contact is merged instead of being reported as unchanged.
- M3: `save_contact` now catches unexpected exceptions too, so it really doesn't raise.
- M5: the model now declares `index=True`.
- L5: `_save_result` now uses `model_validate`.
- The website check rejects `javascript:` and similar links, and the frontend shows the website as text, not a link.

---

## Findings, ranked
Each finding has a score from 1 to 10 for need × impact (10 = fix before merging).

### #1: Shows any contact's HubSpot data to anyone, and lets anyone fill blanks on any contact (score 9/10, security)
**Where:**
- `ContactSaveResult.conflicts` (`schemas/contacts.py`) returns `{"hubspot": <current value>, "extracted": ...}` from both `POST /api/uploads` and `GET /api/uploads/{id}`.
- The conflicts table in `UploadForm.tsx` displays it.
- `_merge_into` in `save.py` sends the PATCH.

**Why it's a problem:** `/api/uploads` still has no authentication (5A review, H1). With 5b, an anonymous caller can upload a card with a real person's email and made-up values for the other fields. Each made-up value comes back as a conflict with **HubSpot's stored value next to it**. That reveals the person's phone, name, job title and website. Repeated with different emails, this becomes a way to read the CRM one contact at a time. The same request also **writes** into any field that's blank in HubSpot. For example, an attacker could add a website on a real customer's record that a sales rep will later click. Before 5b, an outsider could only learn whether a contact existed. Now they can read its fields and change it. The HubSpot values are also copied into `contact_saves.conflicts` in Postgres, so this personal data is stored in a second place.

**Why change it:** This is the one finding where the harm goes beyond the test portal's data quality. It exposes personal data stored in the CRM, and it lets outsiders change real records.

**Fix (in order of preference):**
1. Do 5A's H1: add authentication to `/api/uploads` and `/api/uploads/{id}`. That fixes both the reading and the writing.
2. If authentication waits until a later step, stop returning `hubspot` values from the API until it's in. Return only the conflicting field names. Keep the values in the database for Step 7's review page, which will be behind authentication.

**Convention:** Only show data from a system of record to a caller you have authenticated and who is allowed to see it. The rule of thumb: whoever can write a record should have permission for that record.

### #2: The HubSpot write still happens before the database record is saved (score 5/10, carried over from 5A H2)
**Where:** `uploads.py`. `save_contact()` runs at about line 135, and `session.commit()` runs afterwards.

**Why it's a problem:** 5b adds a second kind of write, the PATCH that fills blanks. If the commit fails or the request is cancelled after the PATCH, HubSpot is changed but there's no `contact_saves` row saying the app did it. The new `MAX_LENGTHS` check removes the most likely trigger (overly long values), and that's why the score dropped from High. What's left is database errors and cancelled requests.

**Why change it:** Step 8's retries depend on that row to find saves that may not have finished.

**Fix:** Same as 5A:
1. Commit a `contact_saves` row with status `pending`.
2. Call HubSpot.
3. Update the row with the outcome.

This could also wait for Step 8, as long as that decision is written down.

### #3: Overwrites a value that changes between our lookup and our PATCH (score 3/10, edge case, document it)
**Where:** `_merge_into` in `save.py`. It looks the contact up (`find_by_email`), plans the merge, then sends the PATCH.

**Why it's a problem:** "Blank" is decided from the lookup. If a rep, or a second upload for the same person, fills that field before our PATCH arrives, the PATCH overwrites it. That breaks the plan's rule that differing values are never overwritten. The gap is milliseconds, but two uploads at once for the same person with different phone numbers is realistic, for example a bulk import later on.

**Why change it:** It's real, but rare, and the plan doesn't call for handling it. HubSpot's v3 PATCH has no "only write if the field is still blank" option.

**Fix:** No code change for now. Add one line to the `save.py` docstring and the README saying this can happen. If bulk uploads arrive later, process uploads for the same email one at a time; a Postgres advisory lock on the email is one way.

### #4: A PATCH that succeeded can be recorded as `failed` (score 3/10, edge case)
**Where:** `HubSpotContactsClient.update()` (`contacts.py`) parses the response with `_parse_contact`. `_merge_into` doesn't use the result.

**Why it's a problem:** If HubSpot returns 200 with a body we don't expect, `_parse_contact` raises `HubSpotError`. `save_contact` then records `FAILED` and an empty `filled_fields`, even though HubSpot was changed. The record no longer matches what really happened.

**Why change it:** It's a small fix, and it keeps the record accurate.

**Fix:** In `update`, treat a 200 status as success and don't require the body to parse. Alternatively, have `_merge_into` catch errors that happen after a successful PATCH and record `UPDATED`, noting that the response couldn't be read.

### #5: Phone edge cases (score 2/10, usability, no security impact)
**Where:** `_PHONE_CHARS` in `save.py`, and `normalize_for_compare("phone", ...)` in `merge.py`.

**What happens:**
- **Extensions** (`555-010-2000 ext. 204` or `x204`) fail the character check. Every card with an extension goes to `needs_review` instead of saving automatically. Extensions are common on business cards.
- **Country codes:** HubSpot has `+1 555 010 2000` and the card says `(555) 010-2000`. The digits are `15550102000` and `5550102000`, so this shows up as a conflict even though it's the same number. It's only a false alarm, never a wrong write. The plan specifies digits-only comparison, so this follows the plan.

**Why change it:** It cuts down on reviews that weren't needed. It's optional.

**Fix:**
- Allow an extension suffix (`(?:\s*(?:x|ext\.?)\s*\d{1,6})?$`) and remove it before counting digits and comparing.
- When comparing two numbers of different lengths, treat a leading `1` as optional. A fuller option is the `phonenumbers` library with a default region.

---

## Considered and not flagged
- **XSS from conflict values:** React escapes the text in the table cells, so it's safe.
- **Names that differ only in Unicode form (`José` written two ways):** at worst this causes a false conflict, never a wrong write.
- **A 409 followed by a merge:** this path is covered by `test_409_then_fills_blanks_on_the_existing_contact`.
- **Status `unchanged` with conflicts:** this matches the plan, and the frontend labels it "Not changed".

## Verification for whoever fixes these
- #1: An API test showing that an unauthenticated `POST /api/uploads` returns 401. Or, if you choose the interim fix, a test showing `conflicts` has no `hubspot` values.
- #4: A unit test where the PATCH returns 200 with body `{}`, and the expected status is `updated` with `filled_fields` set.
- #5: A parametrized test: `555-010-2000 x204` is a clear case, and `+1 555 010 2000` compared with `(555) 010-2000` is not a conflict.
- Then run `make check`.

## Inventory: what 5b adds
**New files:** `backend/app/services/hubspot/merge.py`, `backend/tests/test_hubspot_merge.py`

**New functions and classes:**
- `merge.py`: `MergePlan`, `normalize_for_compare()`, `_is_blank()`, `plan_merge()`
- `save.py`: `_label()`, `_value_problem()`, `contact_values()`, `to_properties()`, `_conflict_reason()`, `_merge_into()`, `_save_contact()` (the old body of `save_contact`, which now just wraps it)
- `UploadForm.tsx`: `SaveStatus`, `SaveConflicts`, `fieldLabel`

**New constants:** `MATCH_KEY`, `_NON_DIGITS`, `_URL_SCHEME` (in `merge.py`); `MAX_LENGTHS`, `_PHONE_CHARS`, `MIN_PHONE_DIGITS`, `logger` (in `save.py`)
