from io import BytesIO

import pytest
from PIL import Image

from app.services.images import MAX_SIDE, InvalidImage, process_image

GPS_IFD = 0x8825
ORIENTATION = 0x0112


def _jpeg_with_gps(size=(16, 16)) -> bytes:
    exif = Image.Exif()
    exif[0x010F] = "TestCamera"
    gps = exif.get_ifd(GPS_IFD)
    gps[1] = "N"
    gps[2] = (10.0, 39.0, 0.0)
    gps[3] = "W"
    gps[4] = (61.0, 24.0, 0.0)
    buffer = BytesIO()
    Image.new("RGB", size, "blue").save(buffer, format="JPEG", exif=exif)
    return buffer.getvalue()


def test_exif_gps_is_present_in_the_fixture_and_removed_by_processing():
    original = _jpeg_with_gps()
    assert dict(Image.open(BytesIO(original)).getexif().get_ifd(GPS_IFD))

    processed = process_image(original)

    result = Image.open(BytesIO(processed))
    assert result.format == "WEBP"
    assert dict(result.getexif()) == {}
    assert dict(result.getexif().get_ifd(GPS_IFD)) == {}
    assert b"TestCamera" not in processed


def test_exif_rotation_is_applied_before_metadata_is_dropped():
    exif = Image.Exif()
    exif[ORIENTATION] = 6  # camera stored it rotated; viewers must rotate 90 degrees
    buffer = BytesIO()
    Image.new("RGB", (40, 20), "green").save(buffer, format="JPEG", exif=exif)

    result = Image.open(BytesIO(process_image(buffer.getvalue())))

    assert result.size == (20, 40)


def test_large_images_are_scaled_down():
    buffer = BytesIO()
    Image.new("RGB", (MAX_SIDE * 2, 100), "red").save(buffer, format="PNG")

    result = Image.open(BytesIO(process_image(buffer.getvalue())))

    assert max(result.size) <= MAX_SIDE


def test_transparency_is_kept():
    buffer = BytesIO()
    Image.new("RGBA", (8, 8), (255, 0, 0, 0)).save(buffer, format="PNG")

    result = Image.open(BytesIO(process_image(buffer.getvalue())))

    assert "A" in result.getbands()


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"not an image",
        b"<svg xmlns='http://www.w3.org/2000/svg'></svg>",
        b"GIF89a" + b"\x00" * 32,
    ],
)
def test_non_images_are_rejected(data):
    with pytest.raises(InvalidImage):
        process_image(data)


def test_unsupported_but_real_image_formats_are_rejected():
    buffer = BytesIO()
    Image.new("RGB", (4, 4)).save(buffer, format="GIF")
    with pytest.raises(InvalidImage):
        process_image(buffer.getvalue())


def test_images_with_too_many_pixels_are_rejected(monkeypatch):
    from app.services import images

    monkeypatch.setattr(images, "MAX_PIXELS", 100)
    buffer = BytesIO()
    Image.new("RGB", (20, 20)).save(buffer, format="PNG")
    with pytest.raises(InvalidImage):
        images.process_image(buffer.getvalue())
