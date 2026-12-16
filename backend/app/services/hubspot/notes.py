"""Step 5c: add a Note to a contact's HubSpot timeline for every save.

A note always adds a new timeline entry and never overwrites a field, so it can't collide with
"fill blanks, hold conflicts". `hs_note_body` is rendered as rich text in HubSpot, so every
piece of model output is HTML-escaped: raw transcription is never injected as markup.
"""

import html
from dataclasses import dataclass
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


def _fit_escaped(text: str, room: int) -> tuple[str, str]:
    """The longest prefix of `text` whose escaped form fits in `room` characters.

    Returns (plain prefix, escaped prefix), so the HTML and the plain text keep the same words.
    """
    n = min(len(text), room)
    while n > 0:
        escaped = html.escape(text[:n])
        if len(escaped) <= room:
            return text[:n], escaped
        # Shrink in proportion (one char can escape to up to 6), always by at least one.
        n = min(n - 1, n * room // len(escaped))
    return "", ""


def _safe_url(url: str | None) -> str | None:
    """The photo URL, only when it's a plain http(s) URL."""
    if not url or urlsplit(url).scheme not in ("http", "https"):
        return None
    return url


TRUNCATED_TEXT = "(Note truncated: the transcription was too long to include in full.)"


@dataclass(frozen=True)
class BuiltNote:
    """One note in two forms, built from the SAME kept lines.

    `html` is what HubSpot receives; `text` is stored for the Step 6 PDF. Because both come from
    one pass, the PDF can never show a talking point HubSpot didn't get (6a review #4).
    """

    html: str
    text: str
    truncated: bool


def build_note(
    source_kind: SourceKind,
    *,
    uploaded_at: datetime,
    notes: str | None = None,
    file_url: str | None = None,
    max_chars: int = MAX_NOTE_BODY_CHARS,
) -> BuiltNote:
    """The timeline note as HTML (capped at `max_chars`) and its plain-text twin.

    business card  -> heading, date, link to the photo in HubSpot Files (when there is one)
    handwritten    -> heading, date, link, then one point per transcribed line

    The cap applies to the HTML, which is what HubSpot stores. The text keeps exactly the
    points the HTML kept, and says so when the note was cut.
    """
    heading = HEADINGS[source_kind]
    dated = f"Uploaded {uploaded_at.strftime('%Y-%m-%d %H:%M %Z').strip()}"
    url = _safe_url(file_url)

    head_html = [f"<p>{html.escape(heading)}</p>", f"<p>{html.escape(dated)}</p>"]
    head_text = [heading, dated]
    if url:
        href = html.escape(url, quote=True)
        head_html.append(f'<p>Photo: <a href="{href}">{href}</a></p>')
        head_text.append(f"Photo: {url}")
    body = "".join(head_html)

    lines = [line.strip() for line in (notes or "").splitlines() if line.strip()]
    if not lines:
        return BuiltNote(html=body[:max_chars], text="\n".join(head_text), truncated=False)

    # Room for the list tags and, if needed, the truncation message.
    room = max_chars - len(body) - len("<ul></ul>") - len(TRUNCATED_HTML)
    items: list[str] = []
    kept: list[str] = []
    truncated = False
    for line in lines:
        item = f"<li>{html.escape(line)}</li>"
        if len(item) <= room:
            items.append(item)
            kept.append(line)
            room -= len(item)
            continue
        # Doesn't fit: keep as much of this line as fits, then stop.
        plain, escaped = _fit_escaped(line, room - len("<li>…</li>"))
        if escaped:
            items.append(f"<li>{escaped}…</li>")
            kept.append(f"{plain}…")
        truncated = True
        break

    body += f"<ul>{''.join(items)}</ul>" if items else ""
    text_lines = head_text + [f"- {line}" for line in kept]
    if truncated:
        body += TRUNCATED_HTML
        text_lines.append(TRUNCATED_TEXT)
    return BuiltNote(html=body, text="\n".join(text_lines), truncated=truncated)


def build_note_body(
    source_kind: SourceKind,
    *,
    uploaded_at: datetime,
    notes: str | None = None,
    file_url: str | None = None,
    max_chars: int = MAX_NOTE_BODY_CHARS,
) -> str:
    """HTML body for the timeline note (see `build_note`)."""
    return build_note(
        source_kind, uploaded_at=uploaded_at, notes=notes, file_url=file_url, max_chars=max_chars
    ).html


def build_note_text(
    source_kind: SourceKind,
    *,
    uploaded_at: datetime,
    notes: str | None = None,
    file_url: str | None = None,
    max_chars: int = MAX_NOTE_BODY_CHARS,
) -> str:
    """Plain text of the same note, stored for the Step 6 PDF (see `build_note`).

    `max_chars` is the HTML cap: the text keeps exactly what the HTML kept. Not escaped; the
    PDF draws it as plain text.
    """
    return build_note(
        source_kind, uploaded_at=uploaded_at, notes=notes, file_url=file_url, max_chars=max_chars
    ).text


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
