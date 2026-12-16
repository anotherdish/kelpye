"""What the terminal does with what a program asks for (``plugins/terminal.py``).

Everything a program sends is untrusted. Titles and other text it chooses
are sanitized before they are shown; only replies to harmless queries are
written back; clipboard access follows ``terminal.clipboard_write`` and
``terminal.clipboard_read`` for the shell's Host, a prompt naming the Host
and only the user's own typing answering it.
"""

from __future__ import annotations

import base64
import itertools
import unicodedata

from kelpye_core_plugins.terminal.interfaces import MAX_CLIPBOARD_BYTES, MAX_TITLE, Permission
from kelpye_core_plugins.terminal.interfaces.engine import Reply

AGENT_READ_CLIPBOARD = "agent-read-clipboard"
"""The Agent Permission that caps clipboard reads in a terminal an agent drove."""

# Device attributes, cursor position, mode and colour queries. "keyboard" and
# "other" replies are never sent; nor are palette (OSC 4) replies, since the
# engine's palette holds sentinel colours, not the theme's.
SENT_REPLIES = frozenset({"device-attributes", "cursor-position", "mode", "colour"})
_HIDDEN = frozenset({"Cc", "Cf", "Cs", "Co", "Zl", "Zp"})


def display(text: str, limit: int = MAX_TITLE, *, keep: str = "") -> str:
    """``text`` safe to show: control, format (bidi overrides included) and
    separator characters dropped, except those in ``keep``, then cut to
    ``limit`` characters."""
    shown = (c for c in text if c in keep or unicodedata.category(c) not in _HIDDEN)
    return "".join(itertools.islice(shown, limit))  # stops early: a huge title costs only ``limit``


_STRICTNESS: dict[Permission, int] = {"allow": 0, "prompt": 1, "deny": 2}


def stricter(a: Permission, b: Permission) -> Permission:
    """The stricter of two permissions."""
    return a if _STRICTNESS[a] >= _STRICTNESS[b] else b


def sendable(reply: Reply) -> bool:
    if reply.query not in SENT_REPLIES:
        return False
    return not (reply.query == "colour" and reply.data.startswith(b"\x1b]4;"))


def clipboard_reply(text: str | None) -> bytes:
    """OSC 52's answer: ``text`` cut to ``MAX_CLIPBOARD_BYTES`` at a character
    boundary, base64."""
    data = (text or "").encode("utf-8", "replace")[:MAX_CLIPBOARD_BYTES]
    data = data.decode("utf-8", "ignore").encode()
    return b"\x1b]52;c;" + base64.b64encode(data) + b"\x1b\\"


def fits_clipboard(text: str) -> bool:
    return len(text.encode("utf-8", "replace")) <= MAX_CLIPBOARD_BYTES


def shell_quote(text: str, fish: bool) -> str:
    """``text`` as one word for bash/zsh, or fish when ``fish``."""
    if fish:
        return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"
    return "'" + text.replace("'", "'\\''") + "'"
