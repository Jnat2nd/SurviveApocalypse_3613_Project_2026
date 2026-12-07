"""Validate and re-encode uploaded images.

Opening the file with Pillow checks the real bytes (not the filename or the
client-supplied Content-Type). Re-encoding to WebP drops EXIF metadata,
including GPS coordinates, after applying the EXIF rotation so photos taken
on phones are not left sideways.
"""

from __future__ import annotations

from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}
# Render's free tier has 512 MB of RAM, so refuse very large decoded images.
MAX_PIXELS = 25_000_000
MAX_SIDE = 1600
WEBP_QUALITY = 82

IMAGE_CONTENT_TYPE = "image/webp"
IMAGE_SUFFIX = ".webp"


class InvalidImage(Exception):
    """Raised when the upload is not a supported, safely decodable image."""


def process_image(data: bytes) -> bytes:
    try:
        with Image.open(BytesIO(data)) as opened:
            if opened.format not in ALLOWED_FORMATS:
                raise InvalidImage("unsupported image format")
            if opened.width * opened.height > MAX_PIXELS:
                raise InvalidImage("image dimensions are too large")
            opened.load()
            image = ImageOps.exif_transpose(opened)
            image.thumbnail((MAX_SIDE, MAX_SIDE))
            image = image.convert("RGBA" if "A" in image.getbands() else "RGB")
            output = BytesIO()
            # No exif= argument: nothing from the original metadata is written.
            image.save(output, format="WEBP", quality=WEBP_QUALITY)
            return output.getvalue()
    except InvalidImage:
        raise
    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        OSError,
        ValueError,
    ) as exc:
        raise InvalidImage("not a valid image") from exc
