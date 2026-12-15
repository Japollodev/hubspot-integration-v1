"""Turn an accepted upload into an image OpenAI vision will accept and read well.

- HEIC (iPhone default) is not accepted by OpenAI -> re-encode as JPEG.
- Phones store many photos sideways with an EXIF "rotate" flag -> apply it, so the card is upright.
- Very large photos cost more tokens without reading better -> cap the long edge.

Only the copy sent to OpenAI is transformed; the original bytes stored in Postgres are untouched.
`prepare_for_display` makes a similar copy for the review page (browsers can't show HEIC).
"""

import io

import pillow_heif
from PIL import Image, ImageOps

from app.services.extraction.base import ExtractionError
from app.services.uploads import ValidatedImage

pillow_heif.register_heif_opener()

# Formats OpenAI vision accepts as-is (when no rotation/resize is needed).
_PASSTHROUGH = {"image/jpeg", "image/png", "image/webp"}
_JPEG_QUALITY = 90
# EXIF tag 0x0112 = Orientation; 1 means "already upright".
_EXIF_ORIENTATION = 0x0112


# Formats every major browser can show in an <img> (HEIC is Safari-only).
BROWSER_FORMATS = frozenset({"image/jpeg", "image/png", "image/webp"})
# Long edge of the display copy: enough to read handwriting next to the review form.
DISPLAY_MAX_PX = 2048


def prepare_for_display(data: bytes, content_type: str) -> tuple[bytes, str]:
    """Return (bytes, mime type) a browser can show (Step 5c review page).

    JPEG, PNG and WebP are returned unchanged. Anything else (HEIC, the iPhone default) is
    decoded, turned upright and re-encoded as JPEG. The stored original is never changed.
    Raises ValueError if the photo can't be decoded.
    """
    if content_type in BROWSER_FORMATS:
        return data, content_type
    try:
        with Image.open(io.BytesIO(data)) as opened:
            img = ImageOps.exif_transpose(opened)
            img.thumbnail((DISPLAY_MAX_PX, DISPLAY_MAX_PX), Image.Resampling.LANCZOS)
            if img.mode not in {"RGB", "L"}:
                img = img.convert("RGB")
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=_JPEG_QUALITY)
            return out.getvalue(), "image/jpeg"
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("photo could not be decoded") from exc


def prepare_for_vision(image: ValidatedImage, *, max_px: int) -> tuple[bytes, str]:
    """Return (bytes, mime type) ready to send to OpenAI vision."""
    try:
        with Image.open(io.BytesIO(image.data)) as opened:
            needs_rotation = opened.getexif().get(_EXIF_ORIENTATION, 1) != 1
            too_big = max(opened.size) > max_px
            if image.content_type in _PASSTHROUGH and not needs_rotation and not too_big:
                return image.data, image.content_type

            img = ImageOps.exif_transpose(opened)
            if too_big:
                img.thumbnail((max_px, max_px), Image.Resampling.LANCZOS)

            # Keep PNG/WebP (lossless text edges); everything else (HEIC, JPEG) -> JPEG.
            if image.content_type in {"image/png", "image/webp"}:
                fmt, mime = ("PNG", "image/png")
            else:
                fmt, mime = ("JPEG", "image/jpeg")
                if img.mode not in {"RGB", "L"}:
                    img = img.convert("RGB")

            out = io.BytesIO()
            img.save(out, format=fmt, **({"quality": _JPEG_QUALITY} if fmt == "JPEG" else {}))
            return out.getvalue(), mime
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ExtractionError(
            "The photo could not be decoded for extraction.", code="image_unreadable"
        ) from exc
