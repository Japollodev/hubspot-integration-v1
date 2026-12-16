"""Step 5c: the timeline note body and the Notes API client (mocked HubSpot)."""

import asyncio
import html
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import pytest

from app.services.hubspot.notes import (
    MAX_NOTE_BODY_CHARS,
    NOTES_PATH,
    TRUNCATED_HTML,
    TRUNCATED_TEXT,
    HubSpotNotesClient,
    build_note,
    build_note_body,
    build_note_text,
)
from app.services.hubspot_files import HubSpotError

WHEN = datetime(2026, 12, 14, 21, 7, tzinfo=UTC)
FILE_URL = "https://files.example/987/card.png"


# --- body builder --------------------------------------------------------------------------------


def test_business_card_body_has_heading_date_and_photo_link() -> None:
    body = build_note_body("business_card", uploaded_at=WHEN, file_url=FILE_URL)
    assert body.startswith("<p>Business card upload</p>")
    assert "<p>Uploaded 2026-12-14 21:07 UTC</p>" in body
    assert f'<a href="{FILE_URL}">' in body
    assert "<ul>" not in body


def test_business_card_body_without_file_has_no_link() -> None:
    body = build_note_body("business_card", uploaded_at=WHEN)
    assert "<a " not in body


@pytest.mark.parametrize("url", ["javascript:alert(1)", "data:text/html,x", "//evil.example"])
def test_only_http_links_are_added(url: str) -> None:
    assert "<a " not in build_note_body("business_card", uploaded_at=WHEN, file_url=url)


def test_handwritten_body_lists_each_line() -> None:
    body = build_note_body(
        "handwritten_notes",
        uploaded_at=WHEN,
        notes="Met at the meetup\n\nWants a demo [illegible] January\n",
    )
    assert body.startswith("<p>Handwritten notes upload</p>")
    assert "<ul><li>Met at the meetup</li><li>Wants a demo [illegible] January</li></ul>" in body


def test_transcribed_text_is_html_escaped() -> None:
    body = build_note_body(
        "handwritten_notes",
        uploaded_at=WHEN,
        notes='<script>alert("x")</script>\nA & B <b>bold</b>',
    )
    assert "<script>" not in body
    assert "<b>" not in body
    assert "<li>&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;</li>" in body
    assert "<li>A &amp; B &lt;b&gt;bold&lt;/b&gt;</li>" in body


def test_link_is_attribute_escaped() -> None:
    body = build_note_body(
        "business_card", uploaded_at=WHEN, file_url='https://x.example/a"onmouseover="1'
    )
    assert '"onmouseover="' not in body
    assert "&quot;onmouseover=&quot;" in body


def test_long_notes_are_truncated_and_say_so() -> None:
    notes = "\n".join(f"Talking point number {i} " + "x" * 80 for i in range(500))
    body = build_note_body("handwritten_notes", uploaded_at=WHEN, notes=notes)
    assert len(body) <= MAX_NOTE_BODY_CHARS
    assert body.endswith(TRUNCATED_HTML)
    assert "<li>Talking point number 0 " in body
    assert body.count("<li>") == body.count("</li>")  # no half-open tags


def test_one_huge_line_is_cut_without_breaking_entities() -> None:
    body = build_note_body("handwritten_notes", uploaded_at=WHEN, notes="&" * 20_000, max_chars=500)
    assert len(body) <= 500
    assert body.endswith(TRUNCATED_HTML)
    item = body[body.index("<li>") + 4 : body.index("</li>")]
    assert item.rstrip("…").replace("&amp;", "") == ""  # only whole &amp; entities


def test_short_notes_are_not_marked_truncated() -> None:
    body = build_note_body("handwritten_notes", uploaded_at=WHEN, notes="one\ntwo")
    assert TRUNCATED_HTML not in body


# --- client --------------------------------------------------------------------------------------


def run_create(handler: Callable[[httpx.Request], httpx.Response]) -> tuple[str, httpx.Request]:
    seen: list[httpx.Request] = []

    def recording(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    async def run() -> str:
        async with httpx.AsyncClient(
            base_url="https://api.hubapi.test", transport=httpx.MockTransport(recording)
        ) as http:
            client = HubSpotNotesClient(http, token="t")  # noqa: S106
            return await client.create_note("42", "<p>Business card upload</p>", WHEN)

    note_id = asyncio.run(run())
    return note_id, seen[0]


def test_create_note_associates_with_contact() -> None:
    note_id, request = run_create(lambda _: httpx.Response(201, json={"id": "n1"}))
    assert note_id == "n1"
    assert request.method == "POST"
    assert request.url.path == NOTES_PATH
    assert request.headers["authorization"] == "Bearer t"
    assert json.loads(request.content) == {
        "properties": {
            "hs_note_body": "<p>Business card upload</p>",
            "hs_timestamp": "2026-12-14T21:07:00+00:00",
        },
        "associations": [
            {
                "to": {"id": "42"},
                "types": [{"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": 202}],
            }
        ],
    }


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(403, json={}), "403 on note create"),
        (httpx.Response(401, json={}), "401"),
        (httpx.Response(500, json={}), "500 for note create"),
        (httpx.Response(201, json={"properties": {}}), "returned no note ID"),
        (httpx.Response(201, text="not json"), "returned no note ID"),
    ],
)
def test_create_note_errors(response: httpx.Response, message: str) -> None:
    with pytest.raises(HubSpotError, match=message):
        run_create(lambda _: response)


def test_create_note_unreachable() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    with pytest.raises(HubSpotError, match="unreachable during note create"):
        run_create(down)


def test_note_text_is_the_plain_twin_of_the_body() -> None:
    text = build_note_text(
        "handwritten_notes",
        uploaded_at=datetime(2026, 12, 16, 10, 0, tzinfo=UTC),
        notes="call <b>Tuesday</b>\n\n send deck ",
        file_url="javascript:alert(1)",
    )
    assert text.splitlines() == [
        "Handwritten notes upload",
        "Uploaded 2026-12-16 10:00 UTC",
        "- call <b>Tuesday</b>",  # plain text: not escaped, the PDF draws it as text
        "- send deck",
    ]


def _points_in_html(body: str) -> list[str]:
    """The talking points HubSpot receives, unescaped, in order."""
    return [html.unescape(m) for m in re.findall(r"<li>(.*?)</li>", body)]


def _points_in_text(text: str) -> list[str]:
    return [line[2:] for line in text.splitlines() if line.startswith("- ")]


@pytest.mark.parametrize(
    ("notes", "max_chars", "cut"),
    [
        # The review's case: ~9,500 characters over 200 lines; the HTML overhead cuts it.
        ("\n".join(f"point {i:03d} " + "x" * 37 for i in range(200)), MAX_NOTE_BODY_CHARS, True),
        # Escaping makes the HTML much longer than the text: & -> &amp;, < -> &lt;
        ("\n".join("R&D <beta> & co " * 8 for _ in range(150)), MAX_NOTE_BODY_CHARS, True),
        # Cut in the middle of a line.
        ("short\n" + "y" * 5_000, 1_000, True),
        # Fits: nothing cut.
        ("call Tuesday\nsend deck", MAX_NOTE_BODY_CHARS, False),
    ],
)
def test_note_text_keeps_exactly_what_hubspot_received(
    notes: str, max_chars: int, cut: bool
) -> None:
    """6a review #4: the PDF must never show a point the HubSpot note doesn't have."""
    built = build_note(
        "handwritten_notes", uploaded_at=WHEN, notes=notes, file_url=FILE_URL, max_chars=max_chars
    )
    assert len(built.html) <= max_chars
    assert _points_in_text(built.text) == _points_in_html(built.html)
    assert (TRUNCATED_HTML in built.html) == built.truncated
    assert (TRUNCATED_TEXT in built.text) == built.truncated
    assert built.truncated is cut


def test_wrappers_match_build_note() -> None:
    kw = {"uploaded_at": WHEN, "notes": "a\nb", "file_url": FILE_URL}
    built = build_note("handwritten_notes", **kw)  # type: ignore[arg-type]
    assert build_note_body("handwritten_notes", **kw) == built.html  # type: ignore[arg-type]
    assert build_note_text("handwritten_notes", **kw) == built.text  # type: ignore[arg-type]
