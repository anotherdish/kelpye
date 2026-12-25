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

PLUGIN = "console"

__all__ = ["PLUGIN"]
