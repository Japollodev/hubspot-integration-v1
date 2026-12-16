"""Step 6: lay out a `Summary` as a PDF. Layout only: every word comes from summary.py.

Safety rules (card and note text is untrusted):
- Everything is drawn as plain text with fpdf2, which doesn't interpret markup, so text like
  `<b>x</b>` or `%PDF` prints literally.
- Control characters are removed (notes keep their line breaks) and each value is clipped, so
  a hostile value can't break the layout or inflate the file.
- The only link is the HubSpot record URL, which the server builds (https only).
- Characters the bundled font lacks (emoji, CJK) print as a placeholder; they never raise.
"""

import logging
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fpdf import FPDF
from fpdf.enums import XPos, YPos

from app.services.pdf.summary import Row, Summary

FONT_DIR = Path(__file__).parent / "fonts"
FONT = "DejaVu"

MAX_VALUE_CHARS = 500
MAX_NOTE_LINE_CHARS = 2_000

MARGIN_MM = 18
LABEL_W = 38
LINE_H = 5.2
BODY_PT = 10
SMALL_PT = 8
TITLE_PT = 14
HEADING_PT = 11

# fpdf2 logs a warning per missing glyph; that's expected for emoji/CJK, not an error.
logging.getLogger("fpdf.output").setLevel(logging.ERROR)


def clean_text(
    text: str | None, *, limit: int = MAX_VALUE_CHARS, keep_newlines: bool = False
) -> str:
    """Remove control characters (line breaks and tabs become spaces) and clip to `limit`."""
    if not text:
        return ""
    # Line breaks and tabs separate words: turn them into spaces rather than deleting them,
    # which would run words together ("call Tuesday\nsend" -> "call Tuesdaysend").
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    if not keep_newlines:
        text = text.replace("\n", " ")
    kept = "".join(
        ch
        for ch in text
        if (keep_newlines and ch == "\n") or unicodedata.category(ch) not in ("Cc", "Cf", "Cs")
    )
    if len(kept) > limit:
        kept = kept[: limit - 1].rstrip() + "…"
    return kept


class _SummaryPDF(FPDF):
    def multi_cell(self, *args: Any, **kwargs: Any) -> Any:
        # Left-aligned, never justified (fpdf2's default). Justifying stretches the gaps in a
        # wrapped line, and those gaps come back as extra spaces when the text is copied or
        # searched ("Needs  review"), so the PDF's words would differ from the page's
        # (6b/6c review #1).
        kwargs.setdefault("align", "L")
        return super().multi_cell(*args, **kwargs)

    def footer(self) -> None:
        self.set_y(-12)
        self.set_font(FONT, size=SMALL_PT)
        self.set_text_color(110, 110, 110)
        self.cell(0, 5, f"Page {self.page_no()} of {{nb}}", align="C")


class _Writer:
    def __init__(self, pdf: _SummaryPDF) -> None:
        self.pdf = pdf

    @property
    def width(self) -> float:
        return self.pdf.w - self.pdf.l_margin - self.pdf.r_margin

    def heading(self, text: str) -> None:
        pdf = self.pdf
        if pdf.get_y() > pdf.h - pdf.b_margin - 18:  # keep a heading with its first row
            pdf.add_page()
        pdf.ln(3)
        pdf.set_font(FONT, "B", HEADING_PT)
        pdf.set_text_color(20, 20, 20)
        pdf.multi_cell(0, 6, text, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_draw_color(210, 210, 210)
        pdf.line(pdf.l_margin, pdf.get_y(), pdf.w - pdf.r_margin, pdf.get_y())
        pdf.ln(1.5)

    def paragraph(self, text: str, *, size: int = BODY_PT, grey: bool = False) -> None:
        pdf = self.pdf
        pdf.set_font(FONT, size=size)
        pdf.set_text_color(*((100, 100, 100) if grey else (20, 20, 20)))
        pdf.multi_cell(0, LINE_H, clean_text(text), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    def _line_count(self, width: float, text: str) -> int:
        lines = self.pdf.multi_cell(width, LINE_H, text, dry_run=True, output="LINES")
        return len(lines) if isinstance(lines, list) else 1

    def row(self, row: Row) -> None:
        pdf = self.pdf
        value_w = self.width - LABEL_W
        value = clean_text(row.value)
        detail = clean_text(row.detail) if row.detail else ""

        pdf.set_font(FONT, size=BODY_PT)
        lines = self._line_count(value_w, value)
        if detail:
            pdf.set_font(FONT, size=SMALL_PT)
            lines += self._line_count(value_w, detail)
        if pdf.get_y() + lines * LINE_H > pdf.h - pdf.b_margin:
            pdf.add_page()

        top = pdf.get_y()
        pdf.set_font(FONT, size=BODY_PT)
        pdf.set_text_color(100, 100, 100)
        pdf.set_xy(pdf.l_margin, top)
        pdf.multi_cell(LABEL_W, LINE_H, clean_text(row.label, limit=60))
        label_bottom = pdf.get_y()

        pdf.set_xy(pdf.l_margin + LABEL_W, top)
        pdf.set_text_color(20, 20, 20)
        pdf.multi_cell(value_w, LINE_H, value, new_x=XPos.LEFT, new_y=YPos.NEXT)
        if detail:
            pdf.set_font(FONT, size=SMALL_PT)
            pdf.set_text_color(100, 100, 100)
            pdf.multi_cell(value_w, LINE_H, detail, new_x=XPos.LEFT, new_y=YPos.NEXT)
        pdf.set_xy(pdf.l_margin, max(pdf.get_y(), label_bottom) + 0.8)

    def link(self, text: str, url: str) -> None:
        pdf = self.pdf
        pdf.set_font(FONT, "B", BODY_PT)
        pdf.set_text_color(20, 70, 190)
        pdf.cell(0, LINE_H + 1, clean_text(text), link=url, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        # Printed too: some viewers block links, and a printed copy still has the address.
        self.paragraph(url, size=SMALL_PT, grey=True)


def render_summary(summary: Summary, *, created_at: datetime | None = None) -> bytes:
    """The summary as PDF bytes. `created_at` fixes the PDF's creation date (tests)."""
    pdf = _SummaryPDF(orientation="P", unit="mm", format="A4")
    pdf.add_font(FONT, "", str(FONT_DIR / "DejaVuSans.ttf"))
    pdf.add_font(FONT, "B", str(FONT_DIR / "DejaVuSans-Bold.ttf"))
    pdf.set_margins(MARGIN_MM, MARGIN_MM, MARGIN_MM)
    pdf.set_auto_page_break(auto=True, margin=MARGIN_MM)
    # Metadata travels with a forwarded file and is easy to overlook: no contact details in it.
    pdf.set_title(summary.title)
    pdf.set_creator("HubSpot CRM Importer")
    pdf.set_creation_date(created_at or datetime.now(UTC))
    pdf.add_page()
    w = _Writer(pdf)

    pdf.set_font(FONT, "B", TITLE_PT)
    pdf.set_text_color(20, 20, 20)
    pdf.multi_cell(0, 8, summary.title, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    w.paragraph(f"Generated {summary.generated_at}", size=SMALL_PT, grey=True)

    w.heading("Upload")
    for row in summary.upload_rows:
        w.row(row)

    w.heading("Contact")
    if summary.extraction_problem:
        w.paragraph(summary.extraction_problem)
    for row in summary.contact_rows:
        w.row(row)

    if summary.corrections:
        w.heading("Review corrections")
        w.paragraph("Read from the upload → confirmed on the review page", size=SMALL_PT, grey=True)
        for row in summary.corrections:
            w.row(row)

    w.heading("HubSpot")
    for row in summary.hubspot_rows:
        w.row(row)
    if summary.record_link:
        w.link(summary.record_link.text, summary.record_link.url)
    elif summary.no_link_reason:
        w.paragraph(summary.no_link_reason, size=SMALL_PT, grey=True)

    if summary.conflicts:
        w.heading("Conflicts (not changed in HubSpot)")
        for row in summary.conflicts:
            w.row(row)

    w.heading("Timeline note")
    if summary.note_status:
        w.paragraph(summary.note_status, size=SMALL_PT, grey=True)
    if summary.note_heading:
        w.paragraph(summary.note_heading)
        for line in summary.note_lines:
            pdf.set_font(FONT, size=BODY_PT)
            pdf.set_text_color(20, 20, 20)
            pdf.multi_cell(
                0,
                LINE_H,
                clean_text(line, limit=MAX_NOTE_LINE_CHARS),
                new_x=XPos.LMARGIN,
                new_y=YPos.NEXT,
            )
        if summary.note_reconstructed:
            w.paragraph(
                "Rebuilt from the saved upload: this note was saved before its text was stored.",
                size=SMALL_PT,
                grey=True,
            )
    elif not summary.note_status:
        w.paragraph("No note.", size=SMALL_PT, grey=True)

    return bytes(pdf.output())
