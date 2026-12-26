"""The ``console`` Plugin's contract: what every Console (``CONSOLE``: a
terminal, the Python Console, an Assistant Buffer) shares.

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
from collections.abc import Collection
from enum import StrEnum

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.hosts.location import HostId, Location
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.ui.view import Layout, View

PLUGIN = "console"


class StartIn(StrEnum):
    """The values of ``console.start``."""

    EFFECTIVE = "effective"  # the Effective Workspace of the Buffer it is started from, else CURRENT
    CURRENT = "current"  # the Client's Current Workspace, else home


START: Setting[StartIn] = Setting(
    "console.start", StartIn, StartIn.EFFECTIVE,
    "Where a Console given no directory starts: 'effective' (the Workspace of the Buffer it is started from, else "
    "as 'current') or 'current' (the Current Workspace, else home).",
    read_at="global", validate=StartIn)


class ConsoleStart(ABC):
    """A Service at GLOBAL: where a Console given no directory starts."""

    @abstractmethod
    async def root(self, view: View | None, host: HostId | None = None) -> Location:
        """The directory one started from ``view`` starts in, on ``host`` if
        given, as ``console.start`` says (``Workspaces.working_root``). From
        a prompt, its Client's ``recent_view()`` counts. Without a View (an
        unattended run) it is the Current Workspace, whatever the Setting."""
        ...


class ConsolePlacement(ABC):
    """A Service at GLOBAL: where Consoles that share the main area with
    files go, such as the default terminal and the Python Console. Each
    Client's Layout is judged alone. Text below is a file, or a writable text
    Buffer that isn't empty (so not an untouched ``*scratch*``).
    """

    @abstractmethod
    def show(self, layout: Layout, buffer: Buffer, *, instead_of: Collection[Buffer] = ()) -> View:
        """Go to ``buffer`` in ``layout``, and return the focused View showing it.

        It takes the main area's recent View, replacing a Console there, or
        opens in the bottom dock while the main area shows text. Where it is
        already shown it is only focused, except that it returns from the
        bottom dock once the main area shows nothing but blank text and
        Consoles placed here. Where it isn't shown and one of ``instead_of``
        is, it first takes that one's place, wherever the user moved it
        (never in a float).

        From then until it closes, text shown in a main area moves it from
        there to the bottom dock, leaving focus as it was.
        """
        ...

    @abstractmethod
    def adopt(self, buffer: Buffer) -> None:
        """Treat ``buffer`` as shown here before, as after a Reload it outlived."""
        ...


__all__ = ["PLUGIN", "START", "ConsolePlacement", "ConsoleStart", "StartIn"]
