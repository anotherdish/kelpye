"""What the Client shows, built from the core's messages (ADR 0014). Qt-free.

Messages are applied one at a time, in the order received; painting reads
the newest state. A Frame replaced before a paint is never drawn, while
everything around it is still applied in order. Dropping Frames that wait
behind newer ones happens at the hand-off between threads
(``implementations/wire_thread.py``), not here.

Image Embeds: the first time a Frame places an Embed in a View, ``apply``
asks for its asset; once every chunk has arrived and its hash checks out,
the asset is handed out by ``take_decodes``, and the decoder's answer comes
back through ``decoded``, which reports each instance ready or gone. Kinds
other than Image are never drawn: the Client's ``Hello`` offers only
Images, so the core shows their text alternative.

``Screen`` keeps the Frame as received; the wire has already checked it.
Damage is clamped to ``MAX_COLS`` by ``MAX_ROWS`` Cells, and the painter
clips everything to the window.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from kelpye.interfaces.ui.client import ClientReport, Frame, Rect, ServerOutput
from kelpye.interfaces.ui.embed import EmbedId


@dataclass(frozen=True, slots=True)
class Damage:
    """What to repaint since the last ``take_damage``, in Cells. ``full``:
    everything (the first Frame, or new styles or font)."""

    rects: tuple[Rect, ...] = ()
    full: bool = False


@dataclass(frozen=True, slots=True)
class Decode:
    """A complete asset whose sha256 has been checked, for the Client to decode."""

    sha256: str
    media_type: str  # one of embed.IMAGE_TYPES
    data: bytes


class Screen(Protocol):
    @property
    def frame(self) -> Frame | None:
        """The newest Frame applied."""
        ...

    def apply(self, msg: ServerOutput) -> Sequence[ClientReport]:
        """Apply one message. Returns the reports to send, in order:

        - ``AssetRequest`` when a placed Image needs an asset not yet asked for;
        - ``EmbedReady`` when an instance is placed whose image is already decoded;
        - ``EmbedGone`` for an instance of an Embed whose ``EmbedOpen`` breaks
          the ``AssetRef`` rules or names a type outside ``embed.IMAGE_TYPES``,
          after an ``AssetError``, chunks past the asset's size, or a hash
          mismatch; ``EmbedGone("unsupported")`` for a kind other than Image.

        Messages that aren't screen state (``Clipboard``, ``ClipboardRead``,
        ``Exit``, Tunnel and web messages) are ignored here.
        """
        ...

    def take_damage(self) -> Damage: ...

    def take_decodes(self) -> Sequence[Decode]:
        """Assets completed since the last call."""
        ...

    def decoded(self, sha256: str, error: str | None) -> Sequence[ClientReport]:
        """Record a decode's result: ``EmbedReady`` for every instance of an
        Embed whose current revision uses ``sha256``, or ``EmbedGone(error)``
        for each."""
        ...

    def images(self) -> Mapping[EmbedId, str]:
        """Each Image Embed whose current revision decoded, mapped to its
        sha256. The painter draws only these."""
        ...


def new_screen() -> Screen:
    from kelpye.desktop.implementations.screen import ScreenImpl

    return ScreenImpl()
