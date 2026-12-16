"""Step 6a: the rendered PDF, read back with pypdf."""

import io
from datetime import UTC, datetime
from typing import Any

import pypdf
import pytest

from app.services.pdf import build_summary, render_summary
from app.services.pdf.render import clean_text
from tests.pdf_fixtures import RECORD_URL, response

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)


def render(**kw: Any) -> pypdf.PdfReader:
    data = render_summary(build_summary(response(**kw), generated_at=NOW), created_at=NOW)
    assert data.startswith(b"%PDF-")
    return pypdf.PdfReader(io.BytesIO(data))


def text_of(reader: pypdf.PdfReader) -> str:
    return "\n".join(page.extract_text() for page in reader.pages)


def link_uris(reader: pypdf.PdfReader) -> list[str]:
    uris = []
    for page in reader.pages:
        for annot in page.get("/Annots") or []:
            action = annot.get_object().get("/A") or {}
            if "/URI" in action:
                uris.append(str(action["/URI"]))
    return uris


def test_contains_contact_status_and_note() -> None:
    text = text_of(render())
    for expected in (
        "Contact import summary",
        "Ada",
        "ada.lovelace@example.com",
        "Created contact #77",
        "Business card upload",
        "Open contact #77 in HubSpot",
        "Page 1 of 1",
    ):
        assert expected in text


def test_exactly_one_link_when_confirmed() -> None:
    assert link_uris(render()) == [RECORD_URL]


@pytest.mark.parametrize("status", ["needs_review", "failed", "pending", "blocked"])
def test_no_link_when_not_confirmed(status: str) -> None:
    assert link_uris(render(save={"status": status})) == []


@pytest.mark.parametrize(
    "hostile",
    ["<b>Ada</b> & Co", "%PDF-1.4", ") Tj (x", "back\\slash", "javascript:alert(1)"],
)
def test_hostile_text_prints_literally(hostile: str) -> None:
    reader = render(contact={"last_name": hostile, "website": hostile})
    assert hostile in text_of(reader)
    assert link_uris(reader) == [RECORD_URL]  # the website never becomes a link


def test_unicode_names_render_and_missing_glyphs_do_not_raise() -> None:
    text = text_of(
        render(contact={"first_name": "Zoë", "last_name": "Ødegård", "job_title": "Łukasz 🚀 李"})
    )
    assert "Zoë" in text and "Ødegård" in text and "Łukasz" in text


def test_long_note_spans_pages_with_numbers() -> None:
    lines = "\n".join(f"- talking point {i} " + "word " * 30 for i in range(60))
    reader = render(save={"note_text": "Handwritten notes upload\n" + lines})
    assert len(reader.pages) >= 2
    text = text_of(reader)
    assert f"Page 1 of {len(reader.pages)}" in text
    assert "talking point 59" in text


def test_metadata_has_no_contact_details() -> None:
    meta: dict[str, object] = dict(render().metadata or {})
    blob = " ".join(str(v) for v in meta.values())
    assert meta.get("/Title") == "Contact import summary"
    assert "Ada" not in blob and "example.com" not in blob


def test_clean_text_removes_controls_and_clips() -> None:
    assert clean_text("a\x00b\x1bc‮d") == "abcd"
    assert clean_text("x\ny", keep_newlines=True) == "x\ny"
    # Line breaks and tabs become spaces, never deleted (6a review #1).
    assert clean_text("x\ny") == "x y"
    assert clean_text("call Tuesday\r\nsend\tdeck") == "call Tuesday send deck"
    clipped = clean_text("a" * 600)
    assert len(clipped) == 500 and clipped.endswith("…")


def test_wrapped_text_is_left_aligned_with_single_spaces() -> None:
    """6b/6c review #1: justified lines came back as "Needs  review:  handwritten  ..."."""
    reason = "handwritten notes are reviewed before saving; phone is partial; " * 3
    reader = render(save={"status": "needs_review", "reason": reason.strip()})
    text = text_of(reader)
    assert "Needs review: handwritten notes are reviewed" in text
    assert "  " not in text
