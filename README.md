# HubSpot CRM Importer

Turns a business-card photo (and later, a PDF) into a validated HubSpot contact, with a downloadable PDF summary.
The feature roadmap is in [HubSpot_CRM_Importer_Build_Plan.md](HubSpot_CRM_Importer_Build_Plan.md). This repo currently contains the **boilerplate only**: no build-plan step has been implemented.

| Layer | Stack |
|---|---|
| Frontend | React 19 · TypeScript (strict) · Tailwind CSS v4 · Vite · Vitest |
| Backend | Python 3.12 · FastAPI · pydantic-settings · pytest · ruff · mypy (strict) |
| Tooling | uv · npm (Node 22 via Volta) · Docker · GitHub Actions |

## Prerequisites
- [uv](https://docs.astral.sh/uv/) (installs Python 3.12 automatically)
- Node 22: pinned in `frontend/package.json`. Volta switches to it automatically; otherwise use Node ≥ 20.19.
- Docker (optional)

## Quick start
```bash
cp .env.example .env      # fill in keys as later steps need them
make install
make dev                  # API on :8000, UI on http://localhost:5173
```
The header badge should read **Backend: ok**.

## Common commands
| Command | What it does |
|---|---|
| `make dev` | FastAPI with reload + Vite with HMR (Vite proxies `/api` → :8000) |
| `make check` | Lint, format check, type check and tests for both apps (same as CI) |
| `make format` | Auto-fix formatting |
| `make serve` | Build the frontend, then FastAPI serves it at http://localhost:8000/ |
| `make docker` | Build and run the production container on :8000 |

## How it fits together
- **Production:** one process. FastAPI serves the JSON API under `/api/*` and the built React app (`frontend/dist`) at `/`. Unknown non-API paths fall back to `index.html`; unknown `/api/*` paths return a JSON 404.
- **Development:** Vite serves the UI on :5173 and proxies `/api` to FastAPI on :8000, so frontend code always calls relative `/api/...` URLs.
- **Errors:** every API error uses one shape: `{"error": {"code", "message", "details?"}}`. Raise `AppError` in the backend. The frontend's `apiFetch` turns errors into `ApiError`.
- **Config:** all settings come from env vars or `.env` via [backend/app/core/config.py](backend/app/core/config.py).
- **API docs:** http://localhost:8000/api/docs

## AI provider: OpenAI or OpenRouter

Card photos are read by a vision model using the user's own key. In the key form, pick
**OpenAI** or **OpenRouter** ([quickstart](https://openrouter.ai/docs/quickstart)). The
browser sends the key as `X-OpenAI-Key` or `X-OpenRouter-Key`. It is used for that one
request and never stored on the server.

- OpenAI uses `OPENAI_MODEL` (default `gpt-4o-mini`) through the Responses API.
- OpenRouter uses `OPENROUTER_MODEL` (default `openai/gpt-4o-mini`) through Chat Completions,
  with `provider.require_parameters` so it only routes to providers that honour the strict
  JSON schema. The model must accept image input.
- `POST /api/openrouter/verify` checks a key (`GET /key`) and the model (`GET /models/{model}/endpoints`)
  without spending tokens.
- `OPENAI_API_KEY` / `OPENROUTER_API_KEY` in `.env` are dev-only fallbacks, ignored in production.
- `make test-live-openrouter` runs the Step 3 live extraction checks through OpenRouter.

## HubSpot contact lookup

`POST /api/contacts/lookup` accepts `{"email":"ada@example.com"}` and returns the lookup
outcome. Uploads run the same lookup after successful extraction, and the upload response
and `GET /api/uploads/{id}` include the saved outcome as `crm`. Set `HUBSPOT_PORTAL_ID`
to the test account's portal ID to enable links to matching contact records.

`make test-live-hubspot` checks a seeded contact and a fresh email using
`HUBSPOT_ACCESS_TOKEN`, `HUBSPOT_SEED_EMAIL`, and `HUBSPOT_SEED_CONTACT_ID` from Part A
of the [Step 4 build plan](build_plans/step_4/step-4-hubspot-contact-lookup.md).

## Saving contacts to HubSpot (Step 5)

After the lookup, each upload is saved to HubSpot only when it is a clear case and startup
confirmed the token belongs to the test account (`HUBSPOT_PORTAL_ID`). No match creates a
contact; a match fills fields that are blank in HubSpot, and values that differ are held as
conflicts and never overwritten. The outcome is returned as `save`.

- A `contact_saves` row is committed as `pending` before any HubSpot call, then updated with
  the outcome. A row left `pending` means the request stopped mid-save (Step 8 handles it).
- Conflicts return only the uploaded value. HubSpot's stored value is kept in the database
  but not sent to the browser until the API has authentication (see the build plan).
- Known gap: if someone fills a field between our lookup and our update (milliseconds), the
  update can overwrite it. HubSpot has no "only if still blank" update.

### Notes and handwritten uploads (Step 5c)

Every save also adds one **Note** to the contact's HubSpot timeline (associated with type
`202`, note → contact). A note never overwrites a field.

| Upload            | Note body                                                                   |
| ----------------- | --------------------------------------------------------------------------- |
| Business card     | `Business card upload`, the date, and a link to the photo in HubSpot Files  |
| Handwritten notes | `Handwritten notes upload`, the date, then one bullet per transcribed point |

- The model classifies each photo (`source_kind`: `business_card`, `handwritten_notes`,
  `unknown`) and transcribes handwritten talking points verbatim, marking unreadable words
  `[illegible]`. Every transcribed line is HTML-escaped before it goes into the note, and the
  note body is capped at 10,000 characters (it says so when cut).
- Uploading the **same photo** again (same `sha256`) reuses the first note: same contact ID,
  no second note. A note that fails doesn't undo the contact; the save keeps its status and
  `reason` says "note not saved".
- **Handwritten notes are never saved automatically.** The upload shows "Review before
  saving"; the review page shows the photo (`GET /api/uploads/{id}/photo`) next to editable
  fields, highlights anything read only partly, and requires an email and phone.
  `POST /api/uploads/{id}/save` validates again (422 names the field), then runs the same save
  path; what the user changed is stored in `contact_saves.corrections`. A second POST returns
  the first result. **Discard** (`POST /api/uploads/{id}/discard`) marks it `skipped`.
- No extra HubSpot scope: `crm.objects.contacts.write` covers creating notes. A `403` on note
  creation names the scope if that ever changes.

`make test-live-hubspot` also runs the Step 5 live saves (`tests/test_hubspot_save_live.py`):
it creates a `step5-*@example.com` contact and deletes it, fills the blank-phone seed's phone
and resets it, and (with `HUBSPOT_CONFLICT_EMAIL`) checks a conflict leaves HubSpot unchanged.

## PDF summary (Step 6)

`GET /api/uploads/{id}/summary.pdf` downloads a PDF of the import result: upload details, each
contact field and how clearly it was read, review corrections, the HubSpot lookup and save
status, held conflicts (uploaded value only), the timeline note, and a link to the HubSpot
record when the contact was created, updated or already up to date. The page shows a
**Download PDF summary** link under every upload result.

- **Same data as the page.** The PDF is built on request from the same response as
  `GET /api/uploads/{id}` and is never stored, so it always matches the page, including right
  after a review save. Status wording is shared: `frontend/src/lib/wording-cases.json` is checked
  by both the frontend tests and `backend/tests/test_pdf_wording_parity.py`.
- **Plain text only.** Card and note text is drawn as text (fpdf2, bundled DejaVu Sans), never
  as markup or links; the only link is the HubSpot record URL the server builds.
- **Record links** use `HUBSPOT_APP_BASE` (default `https://app.hubspot.com`; EU-hosted accounts
  use `https://app-eu1.hubspot.com`) and need `HUBSPOT_PORTAL_ID`.
- **No authentication yet**: anyone with an upload ID can download its PDF or photo. See
  "After Step 9" in the build plan.

## Layout
```
backend/app/
  main.py               app factory, router + static/SPA mounting
  core/                 config, logging, error envelope
  api/router.py         everything mounted under /api
  api/routes/           one module per resource (health.py today)
  schemas/              shared Pydantic models
  services/extraction/  Step 3 & 9: OpenAI extraction, PDF input
  services/hubspot/     Steps 4-5: email, Contacts + Notes API clients, lookup, save, review
  services/pdf/         Step 6: PDF summary
  db/                   Step 8: SQLite import status
frontend/src/
  lib/api.ts            typed fetch wrapper (all backend calls)
  components/           shared UI
  features/             one folder per feature (Step 1 → features/upload, 5c → features/review)
```

## Conventions for build-plan steps
- Add API endpoints as `backend/app/api/routes/<name>.py` and register them in `api/router.py`. Step 1's `POST /uploads` is served at **`POST /api/uploads`**.
- Add third-party dependencies in the step that first needs them (`uv add …` / `npm install …`).
- Use the HubSpot **test** account for every CRM operation. Never commit `.env`, uploads or `data/`.
