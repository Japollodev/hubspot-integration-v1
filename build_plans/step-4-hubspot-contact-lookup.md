# Step 4: Look up a test contact

From [HubSpot_CRM_Importer_Build_Plan.md](../HubSpot_CRM_Importer_Build_Plan.md):

> **Build:** Connect to the HubSpot test account from Python. Validate the email and look up a matching contact.
> **Done when:** A seeded email returns its contact ID. A new email returns no match.

This step is **read-only** against HubSpot. Nothing here creates or updates contacts. That is Step 5.

---

## Where the branch stands (`joel-step-4-test-hubspot`)

| Area                 | State                                                                                                                                                                                           |
| -------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Steps 1–3            | Merged to `main`: photo upload → Postgres → HubSpot Files, OpenAI extraction with per-field evidence.                                                                                           |
| `hubspot-app/`       | Trimmed to `hsproject.json` + `src/app/app-hsmeta.json` (static auth, distribution `private`). Scopes: `oauth`, `crm.objects.contacts.read`, `crm.objects.contacts.write`, `files`.             |
| `hubspot.config.yml` | Git-ignored. `defaultPortal` is **Sinfra-note-scan** (`env: prod`, `accountType: STANDARD`, portal 248253308). This is **not** a test account.                                                  |
| Backend config       | `HUBSPOT_ACCESS_TOKEN`, `hubspot_api_base`, `hubspot_timeout_s` already exist in `backend/app/core/config.py`. A shared `httpx.AsyncClient` (`app.state.hubspot_http`) is created in `main.py`. |
| HubSpot code         | `services/hubspot_files.py` (Files API client + `HubSpotError`). `services/hubspot/__init__.py` is an empty placeholder for Steps 4–5.                                                          |
| DB                   | Tables `uploads`, `contact_extractions` (migrations 0001–0003). No CRM lookup columns yet.                                                                                                      |
| Frontend             | `UploadForm.tsx` shows the file and HubSpot Files status. `ContactCard.tsx` shows extracted fields. No CRM match shown.                                                                         |
| Tests                | pytest with `httpx.MockTransport` pattern, `live` marker excluded by default; fixtures `card_clear.png`, `card_blurry_email.png`.                                                               |

---

## Part A: HubSpot developer portal and test account

Do these first. Part B can be built and unit-tested with mocks in parallel, but the live check at the end needs Part A done.

### A1. Create (or confirm) a developer test account

1. Sign in to your HubSpot **developer account** (the one that owns the `hubspot-app` project).
2. Open **Test accounts** and create one if none exists. Name it something obvious, e.g. hs test-account create.
3. Note its **portal (Hub) ID**.

> Why: the build plan says every CRM operation uses the test account. The portal in `hubspot.config.yml` today is marked `prod`/`STANDARD`.

### A2. Point the HubSpot CLI at the test account

Run in a terminal (outside the repo is fine):

```bash
hs account auth            # authenticate the test account with a personal access key
hs account list            # confirm it appears
hs account use <test-account-name>   # optional: make it the default
```

This edits `hubspot.config.yml`, which stays git-ignored. Do not paste keys anywhere else.

### A3. Upload the trimmed project

From `hubspot-app/`:

```bash
hs project upload --account <developer-account-name>
```

The project now contains only the app component, so the build should have no actions, functions, webhooks or workflow actions.

### A4. Install the app into the test account and get its token

1. In the developer portal, open **Projects → hubspot-app → the app component**.
2. Install it into the **test account** from A1 (Distribution / install for a static-auth private app).
3. Approve the scopes: `crm.objects.contacts.read`, `crm.objects.contacts.write`, `files`.
4. On the app's **Auth** tab, copy the **access token** for the test-account installation.
5. Put it in the repo's `.env`:

   ```
    HUBSPOT_ACCESS_TOKEN=<token>
   ```

   If your existing token already comes from this test-account install _after_ `files` was added, keep it.

### A5. Seed a known contact in the test account

In the test account: **CRM → Contacts → Create contact**.

| Property          | Value                                                                                                     |
| ----------------- | --------------------------------------------------------------------------------------------------------- |
| Email             | the email on `backend/tests/fixtures/card_clear.png` (or a dedicated one like `seed.contact@example.com`) |
| First / last name | anything                                                                                                  |
| Phone             | **leave blank** (Step 5 will test filling it)                                                             |
| Job title         | anything                                                                                                  |

Record the **email** and **record ID**. Add them to `.env` for the live test:

```
HUBSPOT_SEED_EMAIL=seed.contact@example.com
HUBSPOT_SEED_CONTACT_ID=123456789
```

### A6. Sanity-check the token (optional, before writing code)

```bash
curl -s -H "Authorization: Bearer $HUBSPOT_ACCESS_TOKEN" \
  "https://api.hubapi.com/crm/v3/objects/contacts/$HUBSPOT_SEED_EMAIL?idProperty=email&properties=email"
```

Expect `200` with the seed's `id`. A `401` is a bad token, a `403` is a missing scope, and a `404` means the email isn't in that account.

---

## Part B: Work in this repo

Run `make check` after each sub-step. Commit at the end of 4a and again at the end of 4b.

### 4a. Contacts client + lookup endpoint

**B1. Settings and env**

- `backend/app/core/config.py`: update the `hubspot_access_token` comment to list the scopes (`files`, `crm.objects.contacts.read`, `crm.objects.contacts.write`).
- `.env.example`: add commented `HUBSPOT_SEED_EMAIL=` and `HUBSPOT_SEED_CONTACT_ID=` under the HubSpot section, marked "live tests only".

**B2. Email validation** (`backend/app/services/hubspot/email.py`)

- `uv add email-validator` in `backend/`.
- `normalize_email(raw: str | None) -> str | None`: strip, lowercase, validate syntax with `email_validator.validate_email(..., check_deliverability=False)`. Return `None` for blank or invalid.
- No network calls. Unit-test: valid, mixed case + whitespace, missing `@`, `None`, empty string.

**B3. Contacts client** (`backend/app/services/hubspot/contacts.py`)

- Follow the same pattern as `hubspot_files.py`: injected `httpx.AsyncClient`, token in the constructor, raises `HubSpotError` (import it from `hubspot_files`, or move `HubSpotError` + `_error_message` into `services/hubspot/errors.py` and re-export).
- Dataclass `HubSpotContact(id: str, email: str, properties: dict[str, str | None])`.
- `async def find_by_email(self, email: str) -> HubSpotContact | None`:
  - `GET /crm/v3/objects/contacts/{email}?idProperty=email&properties=email,firstname,lastname,phone,jobtitle`
  - `200` → `HubSpotContact`; `404` → `None`
  - `401`/`403` → `HubSpotError` with a message naming the token or scope
  - `429`/`5xx`/transport error → `HubSpotError`
- Use `idProperty=email`, not the Search API. Search is eventually consistent and can miss a contact for a few seconds after it's created, which would break Step 5's "a repeat upload returns the same ID".
- FastAPI dependency `get_hubspot_contacts(request) -> HubSpotContactsClient | None` (None when no token), same as `get_hubspot_files`.

**B4. Lookup result type** (`backend/app/schemas/contacts.py`)

```python
class ContactLookupStatus(StrEnum):   # put the enum in app/db/models.py so 4b can store it
    MATCHED = "matched"
    NO_MATCH = "no_match"
    NOT_CHECKED = "not_checked"   # blank/invalid email, or no token
    FAILED = "failed"            # HubSpot error

class ContactLookupResult(BaseModel):
    status: ContactLookupStatus
    email: str | None = None         # normalized email that was looked up
    contact_id: str | None = None
    record_url: str | None = None    # https://app.hubspot.com/contacts/{portal_id}/record/0-1/{id}
    reason: str | None = None        # why not_checked / failed
```

- `record_url` needs the portal ID: add `hubspot_portal_id: str | None = None` to settings (and `.env.example`), and leave the URL `None` when it isn't set. Step 6 will reuse it for the PDF link.

**B5. Lookup service** (`backend/app/services/hubspot/lookup.py`)

- `async def lookup_contact(client: HubSpotContactsClient | None, raw_email: str | None, *, portal_id: str | None) -> ContactLookupResult`
  - invalid/blank email → `NOT_CHECKED` with reason `"email missing or invalid"`; **never call HubSpot**
  - `client is None` → `NOT_CHECKED` with reason `"no HubSpot token"`
  - found → `MATCHED` + id + url; `None` → `NO_MATCH`; `HubSpotError` → `FAILED` + message
- Never raises. This keeps the upload route simple in 4b.

**B6. Endpoint** (`backend/app/api/routes/contacts.py`)

- `POST /contacts/lookup` (served at `POST /api/contacts/lookup`), body `{"email": str | null}` → `ContactLookupResult`.
- Register in `api/router.py`.
- Useful for manual testing from `/api/docs` and for Step 7's "validate again before saving".

**B7. Tests (mocked)**

- `tests/test_hubspot_email.py`: B2 cases.
- `tests/test_hubspot_contacts.py`: `httpx.MockTransport` for 200, 404, 401, 403, 429, 500, `httpx.ConnectError`. Assert the request path, `idProperty=email`, and the `Authorization` header. Also check that an email with `+` or other URL-special characters is URL-encoded in the path.
- `tests/test_contacts_route.py`: endpoint returns matched / no_match / not_checked (blank, invalid, no token) / failed. For `not_checked`, assert the transport was **never called**.

**B8. Live test** (`tests/test_hubspot_live.py`, `@pytest.mark.live`)

- Skip unless `HUBSPOT_ACCESS_TOKEN` and `HUBSPOT_SEED_EMAIL` are set.
- Seed email → `MATCHED` and `contact_id == HUBSPOT_SEED_CONTACT_ID`.
- A fresh `f"nobody-{uuid4().hex}@example.com"` → `NO_MATCH`.
- Makefile: add `test-live-hubspot` (`uv run pytest -m live -v tests/test_hubspot_live.py`), and update the `live` marker description in `pyproject.toml` to cover HubSpot.

**B9. Commit 4a**
`feat: step 4a, HubSpot contact lookup client and endpoint`

### 4b. Run the lookup on every upload and show it

**B10. Migration** (`backend/alembic/versions/2026xxxx_0004_contact_lookup.py`)
Add to `contact_extractions`:

- `hubspot_lookup_status` (`String(16)`, non-native enum, nullable; `NULL` for rows created before Step 4)
- `hubspot_contact_id` (`String(64)`, nullable)
- `hubspot_lookup_error` (`Text`, nullable)

Update `ContactExtraction` in `db/models.py` to match. Run `make migrate`.

**B11. Wire into** `POST /api/uploads` (`api/routes/uploads.py`)

- Add the `get_hubspot_contacts` dependency.
- After a **succeeded** extraction, call `lookup_contact(...)` on `fields.email` and store the result on the extraction row. A failed extraction → `NOT_CHECKED`.
- Lookup failures are recorded, never raised (same rule as the Files upload).
- Add `"lookup_status"` to the existing `Upload stored` log line. Never log the token.

**B12. Response contract**

- `schemas/uploads.py`: add `crm: ContactLookupResult | None = None` to `UploadResponse`, filled from the extraction row in `_to_response` (so `GET /api/uploads/{id}` returns it too).
- `frontend/src/lib/api.ts`: mirror the `ContactLookupStatus` / `ContactLookupResult` types and the `crm` field.

**B13. Frontend**

- In `UploadForm.tsx` (or a small `features/upload/CrmMatch.tsx`), add a "HubSpot contact" row:
  - `matched` → "Existing contact #" linking to `record_url` when present
  - `no_match` → "New contact (not in HubSpot yet)"
  - `not_checked` → "Not checked: "
  - `failed` → amber "Lookup failed: "
- Update `UploadForm.test.tsx` fixtures with a `crm` block and add one assertion per status.

**B14. Upload tests** (`tests/test_uploads.py`)

- Clear card + mocked 200 → `crm.status == "matched"` with the id, and the row is persisted.
- Mocked 404 → `no_match`.
- `card_blurry_email.png` path (extractor returns `email=None`) → `not_checked`, and the contacts transport is never called.
- No token → `not_checked`.
- `GET /api/uploads/{id}` returns the same `crm` block.

**B15. Docs**

- `README.md` "Layout": mention `services/hubspot/` (email, contacts, lookup) and `POST /api/contacts/lookup`.
- `HubSpot_CRM_Importer_Build_Plan.md`: optionally add a 4a/4b note under Step 4 and refresh the stale "First session" section.

**B16. Commit 4b, push, open PR**
`feat: step 4b, run HubSpot lookup on upload and show match`

---

## Verification (Step 4 "done when")

1. `make check` passes (lint, mypy strict, tsc, pytest, vitest).
2. `make test-live-hubspot` passes against the **test account**.
3. Manual, with `make dev`:
   - Upload `card_clear.png`. If its email is the seeded one, the page shows **Existing contact #** and the link opens the record in the test account.
   - Use `/api/docs` → `POST /api/contacts/lookup` with a made-up email: it returns `no_match`.
   - Upload `card_blurry_email.png`: it shows **Not checked**, and no contacts request appears in the logs.
4. Refresh `GET /api/uploads/{id}` for each: the `crm` block matches what was shown.

## Out of scope (later steps)

- Creating contacts or filling blank fields → Step 5.
- Holding conflicts for review → Steps 5 and 7.
- Retry and idempotency for uncertain writes → Step 8.
