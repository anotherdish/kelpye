"""The installed Qt wheel has what the Client relies on."""

from PySide6.QtGui import QImageReader


def test_decoders_for_every_image_type_are_installed(qapp: object) -> None:
    formats = {bytes(f.data()).decode() for f in QImageReader.supportedImageFormats()}
    assert {"png", "jpeg", "webp"} <= formats
