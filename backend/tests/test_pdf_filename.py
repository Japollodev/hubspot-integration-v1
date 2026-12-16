"""Step 6b: the download file name never carries raw card text into a header."""

from datetime import date

import pytest

from app.services.pdf.filename import MAX_SLUG, slugify, summary_filename


@pytest.mark.parametrize(
    ("raw", "slug"),
    [
        ("Lovelace", "lovelace"),
        ("Ødegård/../x", "odegard-x"),
        ("Łukasz Wałęsa", "lukasz-walesa"),
        ('O\'Brien "x"\r\n', "o-brien-x"),
        ("李", "upload"),
        ("", "upload"),
        (None, "upload"),
        ("--", "upload"),
    ],
)
def test_slugify(raw: str | None, slug: str) -> None:
    assert slugify(raw) == slug


def test_slug_is_capped() -> None:
    assert len(slugify("a" * 100)) == MAX_SLUG


def test_summary_filename() -> None:
    assert (
        summary_filename("Lovelace", date(2026, 12, 16))
        == "contact-summary-lovelace-2026-12-16.pdf"
    )
