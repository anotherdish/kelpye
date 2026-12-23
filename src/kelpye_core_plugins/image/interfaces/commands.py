"""The image Plugin's Command declarations."""

from __future__ import annotations

from kelpye.interfaces.runtime.declaration import ASKED, abstract_command


@abstract_command("image-show", label="show image")
def image_show(path: str = ASKED, where: str | None = None, side: str | None = None) -> None:
    """Show the PNG, JPEG or WebP image at ``path`` in a new View: a
    centred float or a split beside this View (``where``, default the
    ``image.where`` Setting), on ``side`` for a split (default
    ``image.side``). view-close closes it."""
