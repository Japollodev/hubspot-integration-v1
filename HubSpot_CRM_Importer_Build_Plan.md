# HubSpot CRM Importer

## Nine-step build plan

Use one synthetic business-card photo as the main test fixture. Finish each step’s verification before starting the next. Use the HubSpot test account for all CRM operations.

> **Note: authentication is deferred, not forgotten.** From Step 5 on, `POST /api/uploads` creates and updates HubSpot contacts, and nothing checks who is calling. That's acceptable while the app only runs on `localhost`. It must be added before the app is deployed or shared by link: see [After Step 9: authentication](#after-step-9-authentication-before-any-shared-demo-or-deployment).

| Step                                | Build                                                                                                                                              | Done when                                                                                                               |
| ----------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------- |
| 1. Upload a photo                   | Serve a plain react typescript page from FastAPI. Send a photo to a Python endpoint and display the response.                                      | The browser shows the uploaded filename and size.                                                                       |
| 2. Show sample contact fields       | Return a fixed sample contact from Python with name, email, phone, and job title. Display those fields on the page.                                | Uploading the photo shows the sample contact in the browser.                                                            |
| 3. Extract with OpenAI              | Replace the fixed response with structured extraction from the photo. Leave absent or unreadable fields blank and keep source evidence for review. | A clear card yields the expected fields. An unreadable email is left blank.                                             |
| 4. Look up a test contact           | Connect to the HubSpot test account from Python. Validate the email and look up a matching contact.                                                | A seeded email returns its contact ID. A new email returns no match.                                                    |
| 5. Save a clear case                | Create a contact when there is no match. Fill blank fields on a match and hold conflicts for review. **Added:** every save adds a timeline note (business card, or the handwritten talking points); handwritten notes are confirmed on a review page before saving. | The first upload creates a contact. A repeat returns the same ID (and no second note). A matching contact’s blank phone field can be filled. |
| 6. Download the PDF                 | Generate a PDF summary from the same result shown on the page. Include the HubSpot status and a record link when confirmed. Include the Step 5 note and any review corrections. | You can download a summary for a confirmed test contact and open the CRM record from it.                                |
| 7. Resolve an exception             | Show the field that needs attention. Let the user correct, confirm, or skip the proposed change, then validate again before saving.                | A blurry email or conflicting title pauses the write. After a confirmed save, the refreshed PDF reflects the result.    |
| 8. Recover from an interrupted save | Persist import status and the contact ID in Postgres. Check HubSpot before retrying an uncertain write.                                            | Refreshing recovers the result. A simulated timeout after creation still leaves one contact.                            |
| 9. Accept PDFs                      | Add text-based PDF input, then scanned PDF input. Pass both through the same validation and save rules as photos.                                  | Both input types produce the expected contact result and downloadable summary.                                          |

### First session

Build `GET /` for the upload page and `POST /uploads` for the file. Submit one local photo and verify its filename and size appear in the browser.

## After Step 9: authentication (before any shared demo or deployment)

**Decision (Dec 14, 2026):** build authentication after the nine steps, not during them. It doesn't change how any step works. Until then the app runs only on `localhost`, where nobody else can reach it.

**Why it's needed:** the API has no login. Anyone who can reach a deployed copy could:
- create junk contacts in HubSpot with the server's token (Step 5a);
- read a real contact's stored phone, name, job title and website, because conflicts return HubSpot's current value next to the card's value (Step 5b);
- fill blank fields on any existing contact (Step 5b);
- read any upload's photo (`GET /api/uploads/{id}/photo`, Step 5c) or its PDF summary with the contact's details (`GET /api/uploads/{id}/summary.pdf`, Step 6) by its ID.

**Build:**
1. Require authentication on every `/api/*` endpoint except `/api/health`, including the read endpoints `/photo` and `/summary.pdf`. A shared access key or password is the minimum; a real user login is better.
2. Record who made each HubSpot write (a `user` column on `contact_saves`).
3. Rate-limit the write endpoints (`POST /api/uploads`, and Step 7's review save).
4. Only then return HubSpot's stored values (conflicts) to the browser.
5. Keep `HUBSPOT_PORTAL_ID` pointed at the test account until a deliberate switch to production.

**Done when:** an unauthenticated request to `POST /api/uploads` or `GET /api/uploads/{id}` returns `401` and makes no HubSpot call, and a signed-in request works as before.

**For a demo before this step exists:** show it from your own machine (screen share is fine). If it has to be reachable by someone else, put a shared password or an IP allowlist in front of it, keep it on the test account, and say that full authentication is planned as the next step.
