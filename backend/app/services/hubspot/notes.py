"""Step 5c: add a Note to a contact's HubSpot timeline for every save.

A note always adds a new timeline entry and never overwrites a field, so it can't collide with
"fill blanks, hold conflicts". `hs_note_body` is rendered as rich text in HubSpot, so every
piece of model output is HTML-escaped: raw transcription is never injected as markup.
"""

import html
from datetime import datetime
from urllib.parse import urlsplit

import httpx
from fastapi import Request

from app.core.config import Settings
from app.services.extraction.base import SourceKind
from app.services.hubspot_files import HubSpotError

NOTES_PATH = "/crm/v3/objects/notes"
# HubSpot-defined association type: note -> contact.
NOTE_TO_CONTACT_ASSOCIATION = 202

# Cap for the whole hs_note_body (HTML). Long transcriptions are cut and the note says so.
MAX_NOTE_BODY_CHARS = 10_000
TRUNCATED_HTML = (
    "<p><em>Note truncated: the transcription was too long to include in full.</em></p>"
)

HEADINGS: dict[SourceKind, str] = {
    "business_card": "Business card upload",
    "handwritten_notes": "Handwritten notes upload",
    "unknown": "Contact upload",
}


def _fit_escaped(text: str, room: int) -> str:
    """The longest prefix of `text` whose escaped form fits in `room` characters."""
    n = min(len(text), room)
    while n > 0:
        escaped = html.escape(text[:n])
        if len(escaped) <= room:
            return escaped
        # Shrink in proportion (one char can escape to up to 6), always by at least one.
        n = min(n - 1, n * room // len(escaped))
    return ""


def _safe_link(url: str | None) -> str | None:
    """An <a> for the uploaded photo, only for a plain http(s) URL."""
    if not url or urlsplit(url).scheme not in ("http", "https"):
        return None
    href = html.escape(url, quote=True)
    return f'<p>Photo: <a href="{href}">{href}</a></p>'


def build_note_body(
    source_kind: SourceKind,
    *,
    uploaded_at: datetime,
    notes: str | None = None,
    file_url: str | None = None,
    max_chars: int = MAX_NOTE_BODY_CHARS,
) -> str:
    """HTML body for the timeline note.

    business card  -> heading, date, link to the photo in HubSpot Files (when there is one)
    handwritten    -> heading, date, link, then one <li> per transcribed line
    """
    head = [
        f"<p>{html.escape(HEADINGS[source_kind])}</p>",
        f"<p>Uploaded {uploaded_at.strftime('%Y-%m-%d %H:%M %Z').strip()}</p>",
    ]
    link = _safe_link(file_url)
    if link:
        head.append(link)
    body = "".join(head)

    lines = [line.strip() for line in (notes or "").splitlines() if line.strip()]
    if not lines:
        return body[:max_chars]

    # Room for the list tags and, if needed, the truncation message.
    room = max_chars - len(body) - len("<ul></ul>") - len(TRUNCATED_HTML)
    items: list[str] = []
    truncated = False
    for line in lines:
        item = f"<li>{html.escape(line)}</li>"
        if len(item) <= room:
            items.append(item)
            room -= len(item)
            continue
        # Doesn't fit: keep as much of this line as fits, then stop.
        partial = _fit_escaped(line, room - len("<li>…</li>"))
        if partial:
            items.append(f"<li>{partial}…</li>")
        truncated = True
        break

    body += f"<ul>{''.join(items)}</ul>" if items else ""
    if truncated:
        body += TRUNCATED_HTML
    return body


MAX_NOTE_TEXT_CHARS = 10_000


def build_note_text(
    source_kind: SourceKind,
    *,
    uploaded_at: datetime,
    notes: str | None = None,
    file_url: str | None = None,
    max_chars: int = MAX_NOTE_TEXT_CHARS,
) -> str:
    """Plain-text twin of `build_note_body`, stored for the Step 6 PDF.

    Same content, same order: heading, date, photo link (http(s) only), one "- " line per point.
    Never rendered as HTML, so nothing is escaped here; the PDF draws it as text.
    """
    lines = [
        HEADINGS[source_kind],
        f"Uploaded {uploaded_at.strftime('%Y-%m-%d %H:%M %Z').strip()}",
    ]
    if file_url and urlsplit(file_url).scheme in ("http", "https"):
        lines.append(f"Photo: {file_url}")
    lines += [f"- {line.strip()}" for line in (notes or "").splitlines() if line.strip()]
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[: max_chars - 1].rstrip() + "…"
    return text


class HubSpotNotesClient:
    def __init__(self, http: httpx.AsyncClient, *, token: str) -> None:
        self._http = http
        self._token = token

    async def create_note(self, contact_id: str, body_html: str, timestamp: datetime) -> str:
        """POST a note associated with the contact. Returns the note ID."""
        payload = {
            "properties": {
                "hs_note_body": body_html,
                "hs_timestamp": timestamp.isoformat(),
            },
            "associations": [
                {
                    "to": {"id": contact_id},
                    "types": [
                        {
                            "associationCategory": "HUBSPOT_DEFINED",
                            "associationTypeId": NOTE_TO_CONTACT_ASSOCIATION,
                        }
                    ],
                }
            ],
        }
        try:
            response = await self._http.post(
                NOTES_PATH,
                headers={"Authorization": f"Bearer {self._token}"},
                json=payload,
            )
        except httpx.HTTPError as exc:
            raise HubSpotError(
                f"HubSpot unreachable during note create: {type(exc).__name__}"
            ) from exc

        if response.status_code == 401:
            raise HubSpotError("HubSpot returned 401: check the access token")
        if response.status_code == 403:
            raise HubSpotError(
                "HubSpot returned 403 on note create: the token needs a scope that allows "
                "writing notes (crm.objects.contacts.write)"
            )
        if response.status_code not in (200, 201):
            raise HubSpotError(f"HubSpot returned {response.status_code} for note create")
        try:
            note_id = response.json().get("id")
        except (ValueError, AttributeError):
            note_id = None
        if not isinstance(note_id, str) or not note_id:
            # The note exists but we can't record its ID. Report it, don't retry (no duplicates).
            raise HubSpotError("HubSpot created the note but returned no note ID")
        return note_id


def get_hubspot_notes(request: Request) -> HubSpotNotesClient | None:
    settings: Settings = request.app.state.settings
    token = settings.hubspot_access_token
    if token is None or not token.get_secret_value():
        return None
    return HubSpotNotesClient(request.app.state.hubspot_http, token=token.get_secret_value())
