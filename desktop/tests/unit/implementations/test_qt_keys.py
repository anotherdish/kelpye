"""``QKeyEvent`` to ``KeyPress`` (implementations/qt_keys.py)."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent

from kelpye.desktop.implementations import qt_keys
from kelpye.desktop.interfaces.keys import NAMED_KEYS, KeyPress
from kelpye.interfaces.ui.keymap import Mod

K = Qt.Key


def event(key: int, text: str = "", mods: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
          scan: int = 0) -> QKeyEvent:
    return QKeyEvent(QEvent.Type.KeyPress, key, mods, scan, 0, 0, text)


def test_keypad_enter_is_kp_enter_and_main_enter_is_return(qapp: object) -> None:
    assert qt_keys.press(event(K.Key_Enter, "\r", Qt.KeyboardModifier.KeypadModifier)).key == "kp-enter"
    assert qt_keys.press(event(K.Key_Return, "\r")).key == "return"
    assert "kp-enter" in NAMED_KEYS


@pytest.mark.parametrize("platform", ["xcb", "wayland"])
def test_linux_scan_codes_give_the_latin_character(qapp: object, platform: str) -> None:
    # Ctrl+the key labelled ф on a Russian layout, which is A on US QWERTY (evdev 30, XKB 38).
    p = qt_keys.press(event(0x0444, "\x01", Qt.KeyboardModifier.ControlModifier, scan=38), platform)
    assert p == KeyPress("ф", "\x01", Mod.CTRL, latin="a")


@pytest.mark.parametrize("platform", ["offscreen", "windows", "cocoa"])
def test_other_platforms_leave_latin_unknown(qapp: object, platform: str) -> None:
    assert qt_keys.press(event(0x0444, "ф", scan=38), platform).latin == ""


def test_the_table_covers_letters_digits_and_punctuation() -> None:
    assert set("abcdefghijklmnopqrstuvwxyz0123456789-=[];'`\\,./ ") == set(qt_keys.EVDEV_LATIN.values())
    assert qt_keys.latin(38, "xcb") == "a" and qt_keys.latin(9, "xcb") == ""  # 9 is Escape
