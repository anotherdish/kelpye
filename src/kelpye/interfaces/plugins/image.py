"""The bundled ``image`` Plugin's contract: ``show-image`` opens a PNG, JPEG
or WebP file in a View of its own, so closing that View dismisses only the
image.

- ``show-image(path, where=None, side=None)``. ``where`` is ``float``
  (centred, 80% of the screen) or ``split`` (beside the current View, on
  ``side``: left, right, up or down). An argument left out comes from the
  ``image.where`` / ``image.side`` Settings; ``side`` passed with a float
  is an error. The new View takes focus.
- Each call opens a new View showing an unlisted, read-only ``IMAGE``
  Buffer ``*image: <file>*`` whose text is the file's path: the Image
  Embed's text alternative, for agents and Clients that can't draw images.
- Closing the View (``close-view``) closes the Buffer and Embed with it.
  The Plugin binds no keys; config binds them at ``IMAGE`` or its parent
  ``SPECIAL``, such as ``q`` for ``close-view``.
- The file is read through its Host, capped at ``MAX_EMBED_BYTES``, so a
  huge file or a device fails fast instead of blocking.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.text.buffer_type import SPECIAL, BufferType

PLUGIN = "image"
SHOW_IMAGE = "show-image"
IMAGE = BufferType("image", "Image", parent=SPECIAL, doc="An image shown by show-image; its text is the file's path.")
WHERES = ("float", "split")
SIDES = ("left", "right", "up", "down")


def one_of(allowed: tuple[str, ...]) -> Callable[[Any], str]:
    def check(value: Any) -> str:
        if value not in allowed:
            raise ValueError(f"must be one of {', '.join(allowed)}, not {value!r}")
        return value

    return check


WHERE: Setting[str] = Setting(
    f"{PLUGIN}.where", str, "float",
    "Where show-image opens an image: float (centred over the screen) or split (beside the current View).",
    read_at="view", workspace="always", validate=one_of(WHERES))
SIDE: Setting[str] = Setting(
    f"{PLUGIN}.side", str, "right",
    "The side a split image opens on: left, right, up or down.",
    read_at="view", workspace="always", validate=one_of(SIDES))
