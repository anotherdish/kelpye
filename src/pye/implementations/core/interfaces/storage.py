"""Changeable text storage: the swappable backend behind a Buffer (ADR 0007)."""

from __future__ import annotations

from typing import Protocol

from pye.interfaces.text.text import Text
from pye.interfaces.text.undo import Batch


class TextStorage(Text, Protocol):
    def apply(self, batch: Batch) -> Batch:
        """Apply one batch (see TextEdit) and return its inverse batch, whose
        ranges refer to the text after this call.

        Applying the inverse restores the previous text exactly. Raises
        ValueError if ranges overlap or are invalid, and changes nothing in
        that case.
        """
        ...
