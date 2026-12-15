"""Render the synthetic business-card fixtures used by the Step 3 tests.

    uv run python scripts/make_card_fixtures.py

Writes (committed to the repo):
- tests/fixtures/card_clear.png        every field crisp  -> all fields extracted
- tests/fixtures/card_blurry_email.png email row blurred  -> email must come back blank
- tests/fixtures/notes_handwritten.png a page of handwritten-style notes (Step 5c): a name, an
  email, a smudged phone and four talking points -> source_kind "handwritten_notes"

All data is fictional (example.com is reserved for documentation). Uses Pillow's bundled
scalable font so output is identical on every machine.
"""

import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures"

# Expected values, mirrored in tests/test_extraction_live.py.
CARD = {
    "name": "Ada Lovelace",
    "job_title": "Head of Engineering",
    "company": "Analytical Engines Ltd",
    "email": "ada.lovelace@example.com",
    "phone": "+1 555 0100",
    "website": "www.example.com",
}

SIZE = (1050, 600)  # 3.5in x 2in at 300 dpi
INK = (20, 32, 56)
MUTED = (90, 100, 120)
ACCENT = (37, 99, 235)
BLUR_RADIUS = 14


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    return ImageFont.load_default(size=size)


def render_card() -> tuple[Image.Image, tuple[int, int, int, int]]:
    """Return the card image and the bounding box of the email line."""
    img = Image.new("RGB", SIZE, (250, 250, 247))
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, 18, SIZE[1]), fill=ACCENT)

    x = 80
    draw.text((x, 70), CARD["name"], font=_font(72), fill=INK)
    draw.text((x, 165), CARD["job_title"], font=_font(40), fill=MUTED)
    draw.text((x, 220), CARD["company"], font=_font(36), fill=ACCENT)

    draw.line((x, 300, SIZE[0] - 80, 300), fill=(210, 214, 222), width=3)

    contact_font = _font(38)
    email_xy = (x, 340)
    draw.text(email_xy, CARD["email"], font=contact_font, fill=INK)
    draw.text((x, 410), CARD["phone"], font=contact_font, fill=INK)
    draw.text((x, 480), CARD["website"], font=contact_font, fill=INK)

    left, top, right, bottom = draw.textbbox(email_xy, CARD["email"], font=contact_font)
    pad = 12
    return img, (left - pad, top - pad, right + pad, bottom + pad)


# Expected values, mirrored in app/services/extraction/sample.py (SAMPLE_HANDWRITTEN).
NOTES_PAGE = {
    "name": "Grace Hopper",
    "email": "grace.hopper@example.com",
    "phone": "555-010-2000",
    "points": [
        "Met at the compilers meetup",
        "Wants a demo of the importer in January",
        "Team of 12, evaluating CRMs before Q2",
        "Send pricing sheet by Friday",
    ],
}
PAGE_SIZE = (1000, 1300)
PAPER = (252, 250, 240)
RULE = (190, 210, 235)
MARGIN = (235, 160, 160)
PEN = (28, 48, 120)
LINE_GAP = 90


def _ink_line(page: Image.Image, xy: tuple[int, int], text: str, rng: random.Random) -> None:
    """Draw one line of "handwriting": jittered baseline and a slight random slant."""
    font = _font(40)
    layer = Image.new("RGBA", (PAGE_SIZE[0], 120), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    x = 0
    for word in text.split(" "):
        draw.text((x, 30 + rng.randint(-4, 4)), word, font=font, fill=(*PEN, 255))
        x += int(draw.textlength(word + " ", font=font)) + rng.randint(-2, 6)
    layer = layer.rotate(rng.uniform(-1.6, 1.6), resample=Image.Resampling.BICUBIC)
    page.paste(layer, (xy[0], xy[1] - 30), layer)


def render_notes_page() -> Image.Image:
    rng = random.Random(5)  # noqa: S311 -- fixed seed for identical output, not security
    page = Image.new("RGB", PAGE_SIZE, PAPER)
    draw = ImageDraw.Draw(page)
    for y in range(160, PAGE_SIZE[1], LINE_GAP):
        draw.line((0, y, PAGE_SIZE[0], y), fill=RULE, width=2)
    draw.line((110, 0, 110, PAGE_SIZE[1]), fill=MARGIN, width=3)

    x = 140
    lines = [
        NOTES_PAGE["name"],
        NOTES_PAGE["email"],
        "tel " + NOTES_PAGE["phone"],
        "",
        *(f"- {point}" for point in NOTES_PAGE["points"]),
    ]
    phone_y = 0
    for i, text in enumerate(lines):
        y = 160 + i * LINE_GAP - 52
        if text.startswith("tel "):
            phone_y = y
        if text:
            _ink_line(page, (x, y), text, rng)

    # Smudge the middle of the phone number, the kind of misread the review page exists for.
    box = (x + 200, phone_y - 5, x + 290, phone_y + 60)
    page.paste(page.crop(box).filter(ImageFilter.GaussianBlur(7)), box)
    return page


def main() -> None:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    clear, email_box = render_card()
    clear.save(FIXTURES / "card_clear.png", optimize=True)

    blurry = clear.copy()
    region = blurry.crop(email_box).filter(ImageFilter.GaussianBlur(BLUR_RADIUS))
    blurry.paste(region, email_box)
    blurry.save(FIXTURES / "card_blurry_email.png", optimize=True)

    render_notes_page().save(FIXTURES / "notes_handwritten.png", optimize=True)
    print(f"Wrote fixtures to {FIXTURES}")


if __name__ == "__main__":
    main()
