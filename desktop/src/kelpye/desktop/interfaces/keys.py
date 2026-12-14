"""Turning key presses into wire input (ADR 0014). Qt-free.

The window system reports a press as a ``KeyPress``; ``translate`` decides
what, if anything, goes to the core. Keys always go to the core first, so
any key can be bound: a printable key is sent as a ``Key`` carrying its
``text``, and the core's Keymaps decide whether it inserts.
"""

from __future__ import annotations

from dataclasses import dataclass

from kelpye.interfaces.ui.client import TextInput
from kelpye.interfaces.ui.keymap import Key, Mod

NAMED_KEYS: frozenset[str] = frozenset({
    "return", "kp-enter", "tab", "backspace", "escape", "delete", "insert", "home", "end",
    "prior", "next",  # Page Up and Page Down, as Emacs names them
    "left", "right", "up", "down", "menu", "pause", "print",
    *(f"f{i}" for i in range(1, 25)),
})
"""The named keys a Client sends. Keymaps bind them as ``<name>``. The
core runs an unbound ``<kp-enter>`` as ``<return>`` (``keymap.KEY_FALLBACKS``)."""


@dataclass(frozen=True, slots=True)
class KeyPress:
    """A key press as the window system reports it.

    ``key`` is a name in ``NAMED_KEYS``; or the one character printed on
    the key, lowercase for letters, and for a symbol key with Shift held
    the shifted symbol the system reports; or "" when unknown. ``text`` is
    what the press types under the current layout, possibly "". ``mods`` is
    every modifier held, SHIFT included. Alt is META; AltGr isn't a
    modifier here, it only changes ``text``. ``latin`` is the character the
    same physical key gives on the US QWERTY layout, lowercase, or "" when
    unknown.
    """

    key: str
    text: str
    mods: Mod = Mod.NONE
    latin: str = ""


def translate(press: KeyPress) -> Key | TextInput | None:
    """The wire input for one press, or None to send nothing.

    - A named key: ``Key(KeyChord(name, mods))``, SHIFT kept.
    - CTRL, META, SUPER or HYPER held on a character key: ``Key(KeyChord(c,
      mods without SHIFT))``, with ``c`` uppercased when SHIFT is held and it
      is a letter. ``text`` is dropped (under Ctrl it is a control character).
      When ``key`` isn't ASCII and ``latin`` is known, ``c`` is ``latin``, so
      ``C-x`` works under a Russian or Greek layout. Unmodified typing keeps
      the layout's characters.
    - Otherwise printable ``text`` of one code point: ``Key(KeyChord(text),
      text=text)``. A dead key or compose sequence usually ends here, with
      one precomposed code point.
    - Printable ``text`` of several code points: ``TextInput(text)``, which
      the core handles like typed keys (input methods commit through
      ``TextInput`` separately, see ``grid``).
    - Anything else (a modifier alone, media keys, nothing known): None.
    """
    from kelpye.desktop.implementations.keys import translate as _translate

    return _translate(press)
