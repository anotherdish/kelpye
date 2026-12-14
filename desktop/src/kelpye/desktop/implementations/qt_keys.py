"""``QKeyEvent`` to ``KeyPress`` (interfaces/keys.py).

``KeyPress.latin`` comes from the key's scan code on Linux (``xcb`` and
``wayland``), where ``nativeScanCode`` is an XKB keycode, evdev + 8, looked
up in a fixed US QWERTY table. Other platforms leave it "" for now.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QKeyEvent

from kelpye.desktop.interfaces.keys import KeyPress
from kelpye.interfaces.ui.keymap import Mod

K = Qt.Key
NAMES: dict[int, str] = {
    K.Key_Return: "return", K.Key_Enter: "kp-enter", K.Key_Tab: "tab", K.Key_Backtab: "tab",
    K.Key_Backspace: "backspace", K.Key_Escape: "escape", K.Key_Delete: "delete", K.Key_Insert: "insert",
    K.Key_Home: "home", K.Key_End: "end", K.Key_PageUp: "prior", K.Key_PageDown: "next",
    K.Key_Left: "left", K.Key_Right: "right", K.Key_Up: "up", K.Key_Down: "down",
    K.Key_Menu: "menu", K.Key_Pause: "pause", K.Key_Print: "print",
    **{getattr(K, f"Key_F{i}"): f"f{i}" for i in range(1, 25)},
}
_UNICODE_END = 0x01000000  # Qt's codes from here on are special keys

# evdev key codes (linux/input-event-codes.h) to the US QWERTY character.
_EVDEV_ROWS = ((2, "1234567890-="), (16, "qwertyuiop[]"), (30, "asdfghjkl;'`"), (43, "\\zxcvbnm,./"), (57, " "))
EVDEV_LATIN: dict[int, str] = {code + i: ch for code, row in _EVDEV_ROWS for i, ch in enumerate(row)}
_XKB_OFFSET = 8  # an XKB keycode is the evdev code + 8
_SCAN_CODE_PLATFORMS = frozenset({"xcb", "wayland"})


def latin(scan_code: int, platform: str) -> str:
    """The US QWERTY character of the key with ``scan_code``, or ""."""
    if platform not in _SCAN_CODE_PLATFORMS:
        return ""
    return EVDEV_LATIN.get(scan_code - _XKB_OFFSET, "")

_MODS = (
    (Qt.KeyboardModifier.ShiftModifier, Mod.SHIFT),
    (Qt.KeyboardModifier.ControlModifier, Mod.CTRL),
    (Qt.KeyboardModifier.AltModifier, Mod.META),
    (Qt.KeyboardModifier.MetaModifier, Mod.SUPER),  # the Super ("Windows") key on Linux
)


def mods(modifiers: Qt.KeyboardModifier) -> Mod:
    out = Mod.NONE
    for qt, mod in _MODS:
        if modifiers & qt:
            out |= mod
    return out


def press(event: QKeyEvent, platform: str | None = None) -> KeyPress:
    """``platform`` defaults to ``QGuiApplication.platformName()``."""
    code = event.key()
    m = mods(event.modifiers())
    name = NAMES.get(code)
    if name is not None:
        return KeyPress(name, event.text(), m | Mod.SHIFT if code == K.Key_Backtab else m)
    key = chr(code).lower() if 0 < code < _UNICODE_END else ""
    where = platform if platform is not None else QGuiApplication.platformName()
    return KeyPress(key, event.text(), m, latin(event.nativeScanCode(), where))
