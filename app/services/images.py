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
AVATAR_SIZE = 512
AVATAR_QUALITY = 86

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


def process_avatar(data: bytes, size: int = AVATAR_SIZE) -> bytes:
    """Validate, square-crop, and re-encode a profile picture as WebP."""
    try:
        with Image.open(BytesIO(data)) as opened:
            if opened.format not in ALLOWED_FORMATS:
                raise InvalidImage("unsupported image format")
            if opened.width * opened.height > MAX_PIXELS:
                raise InvalidImage("image dimensions are too large")
            opened.load()
            image = ImageOps.exif_transpose(opened)
            image = ImageOps.fit(
                image,
                (size, size),
                method=Image.Resampling.LANCZOS,
            )
            has_alpha = "A" in image.getbands() or "transparency" in image.info
            image = image.convert("RGBA" if has_alpha else "RGB")
            output = BytesIO()
            # No exif= argument: nothing from the original metadata is written.
            image.save(output, format="WEBP", quality=AVATAR_QUALITY, method=6)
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
