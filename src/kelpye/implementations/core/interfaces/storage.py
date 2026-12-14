"""Changeable text storage: the swappable backend behind a Buffer (ADR 0007)."""

from __future__ import annotations

from typing import Protocol

from kelpye.interfaces.text.text import Text
from kelpye.interfaces.text.undo import Batch


class TextStorage(Text, Protocol):
    def apply(self, batch: Batch) -> Batch:
        """Apply one batch (see TextEdit) and return its inverse batch, whose
        ranges refer to the text after this call.

        Applying the inverse restores the previous text exactly, and the
        inverse is itself a valid batch. Raises ValueError if ranges overlap
        or are invalid, and changes nothing in that case.
        """
        ...

    def snapshot(self) -> Text:
        """An immutable Text of the current content. Later ``apply`` calls
        don't change it. Cheap enough to take on every edit (``Buffer.text``).
        """
        ...
