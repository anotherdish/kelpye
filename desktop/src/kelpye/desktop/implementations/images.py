"""Decoding Image Embeds, which may come from agents or any Plugin, so they
are untrusted input (ADR 0014).

- Only ``embed.IMAGE_TYPES``, each with its own decoder named and format
  detection off, so Qt's other installed decoders (PDF, SVG, TIFF, ...) are
  never reached whatever the data says it is. ``Screen`` has already
  checked the hash, the size and the type's signature.
- The image's size is read from its header before decoding: an invalid
  size, more than ``MAX_IMAGE_PIXELS`` or a side over ``MAX_SIDE`` is
  refused before anything is allocated. ``QImageReader``'s allocation limit
  (``install_limits``) backs that up.
- Decoding runs on one worker thread, so a slow image never holds up input
  or painting; the result comes back to the GUI thread as a QImage, which
  becomes a QPixmap there.
- ``Pixmaps`` caps the decoded images kept at ``MAX_DECODED_BYTES``.

Any failure is a reason string, sent to the core as ``EmbedGone``, which
then shows the Embed's text alternative.
"""

from __future__ import annotations

from collections import OrderedDict

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QObject, QRunnable, QThreadPool, Signal
from PySide6.QtGui import QImage, QImageReader, QPixmap

from kelpye.desktop.interfaces.screen import Decode
from kelpye.interfaces.ui.embed import IMAGE_TYPES, MAX_IMAGE_PIXELS

FORMATS = {"image/png": b"png", "image/jpeg": b"jpeg", "image/webp": b"webp"}
assert set(FORMATS) == IMAGE_TYPES
MAX_SIDE = 16384
ALLOCATION_LIMIT_MB = MAX_IMAGE_PIXELS * 4 // (1024 * 1024)
MAX_DECODED_BYTES = 1024 * 1024 * 1024


def install_limits() -> None:
    """Process-wide: refuse any QImage over ``MAX_IMAGE_PIXELS`` 32-bit pixels."""
    QImageReader.setAllocationLimit(ALLOCATION_LIMIT_MB)


def decode(data: bytes, media_type: str) -> QImage | str:
    """The decoded image, or why it can't be shown. Safe on any thread."""
    fmt = FORMATS.get(media_type)
    if fmt is None:
        return "unsupported image type"
    buffer = QBuffer()
    buffer.setData(QByteArray(data))
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer, QByteArray(fmt))
    reader.setAutoDetectImageFormat(False)
    reader.setDecideFormatFromContent(False)
    size = reader.size()
    if not size.isValid() or size.width() <= 0 or size.height() <= 0:
        return "unreadable image"
    if size.width() > MAX_SIDE or size.height() > MAX_SIDE or size.width() * size.height() > MAX_IMAGE_PIXELS:
        return "image is too large"
    image = reader.read()
    if image.isNull():
        return f"can't decode image: {reader.errorString()}"
    return image


class _Result(QObject):
    done = Signal(str, object)  # sha256, QImage or the error


class _Job(QRunnable):
    def __init__(self, job: Decode, result: _Result) -> None:
        super().__init__()
        self.job, self.result = job, result

    def run(self) -> None:
        try:
            out: QImage | str = decode(self.job.data, self.job.media_type)
        except Exception as e:  # noqa: BLE001 - reported as the Embed's failure
            out = f"can't decode image: {type(e).__name__}"
        self.result.done.emit(self.job.sha256, out)


class Decoder(QObject):
    """Decodes on one worker thread; ``decoded(sha256, QImage | str)`` arrives on this object's thread."""

    decoded = Signal(str, object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._result = _Result()
        self._result.done.connect(self.decoded)

    def submit(self, job: Decode) -> None:
        self._pool.start(_Job(job, self._result))

    def wait(self, msecs: int = 3000) -> bool:
        return self._pool.waitForDone(msecs)


class Pixmaps:
    """Decoded images by hash, least recently used dropped first past ``limit`` bytes."""

    def __init__(self, limit: int = MAX_DECODED_BYTES) -> None:
        self._items: OrderedDict[str, QPixmap] = OrderedDict()
        self._bytes = 0
        self.limit = limit

    @staticmethod
    def _size(p: QPixmap) -> int:
        return p.width() * p.height() * 4

    def add(self, sha256: str, image: QImage) -> bool:
        """Keep ``image``; False if it alone is over the limit."""
        size = image.width() * image.height() * 4
        if size > self.limit:
            return False
        self.discard(sha256)
        while self._items and self._bytes + size > self.limit:
            _, old = self._items.popitem(last=False)
            self._bytes -= self._size(old)
        self._items[sha256] = QPixmap.fromImage(image)
        self._bytes += size
        return True

    def get(self, sha256: str) -> QPixmap | None:
        p = self._items.get(sha256)
        if p is not None:
            self._items.move_to_end(sha256)
        return p

    def discard(self, sha256: str) -> None:
        p = self._items.pop(sha256, None)
        if p is not None:
            self._bytes -= self._size(p)

    def keep_only(self, wanted: set[str]) -> None:
        for sha in [s for s in self._items if s not in wanted]:
            self.discard(sha)
