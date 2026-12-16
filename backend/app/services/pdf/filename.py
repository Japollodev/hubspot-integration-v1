"""Step 6b: a safe download file name for the PDF summary.

Card text never goes into an HTTP header as-is: the name is reduced to ASCII letters, digits
and dashes, so quotes, slashes, CR/LF or non-ASCII can't break `Content-Disposition`.
"""

import re
import unicodedata
from datetime import date

MAX_SLUG = 40

# Letters NFKD doesn't decompose into an ASCII base letter.
_TRANSLIT = str.maketrans(
    {
        "ø": "o",
        "Ø": "O",
        "æ": "ae",
        "Æ": "AE",
        "œ": "oe",
        "Œ": "OE",
        "ß": "ss",
        "ł": "l",
        "Ł": "L",
        "đ": "d",
        "Đ": "D",
        "ð": "d",
        "Ð": "D",
        "þ": "th",
        "Þ": "Th",
    }
)


def slugify(text: str | None, *, fallback: str = "upload") -> str:
    """`Ødegård/../x` -> `odegard-x`. Empty or non-Latin input -> `fallback`."""
    ascii_text = (
        unicodedata.normalize("NFKD", (text or "").translate(_TRANSLIT))
        .encode("ascii", "ignore")
        .decode("ascii")
        .lower()
    )
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text).strip("-")[:MAX_SLUG].strip("-")
    return slug or fallback


def summary_filename(last_name: str | None, day: date) -> str:
    return f"contact-summary-{slugify(last_name)}-{day.isoformat()}.pdf"
