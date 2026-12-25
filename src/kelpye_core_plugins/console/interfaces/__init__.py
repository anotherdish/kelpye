"""The ``console`` Plugin's contract: what every Console (``CONSOLE``: a
terminal, the Python Console, an assistant's Thread) shares.

Views start in ``LIVE_INPUT``, typing. ``console-browse`` leaves it for
evil's ``NORMAL``, to move through, search and copy the whole Buffer, and
``console-type`` goes back. What a Console does itself on the way is its
``Console`` Service (``ui/console.py``).

A key bound at ``CONSOLE & NORMAL`` or ``CONSOLE & LIVE_INPUT`` applies in all
of them, but a terminal's ``LIVE_INPUT`` takes every key for its program
first (``TERMINAL``), so ESC and the like still reach it.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.ui.view import Layout, View

PLUGIN = "console"


class ConsolePlacement(ABC):
    """A Service at GLOBAL: where Consoles that share the main area with
    files go, such as the default terminal and the Python Console. Each
    Client's Layout is judged alone. Text below is a file, or a writable text
    Buffer that isn't empty (so not an untouched ``*scratch*``).
    """

    @abstractmethod
    def show(self, layout: Layout, buffer: Buffer) -> View:
        """Go to ``buffer`` in ``layout``, and return the focused View showing it.

        It takes the main area's recent View, replacing a Console there, or
        opens in the bottom dock while the main area shows text. Where it is
        already shown it is only focused, except that it returns from the
        bottom dock once the main area shows nothing but blank text and
        Consoles placed here.

        From then until it closes, text shown in a main area moves it from
        there to the bottom dock, leaving focus as it was.
        """
        ...


__all__ = ["PLUGIN", "ConsolePlacement"]
