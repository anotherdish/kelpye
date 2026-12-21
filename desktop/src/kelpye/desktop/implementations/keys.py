"""``interfaces.keys.translate``."""

from __future__ import annotations

import unicodedata

from kelpye.desktop.interfaces.keys import NAMED_KEYS, KeyPress
from kelpye.interfaces.ui.client import TextInput
from kelpye.interfaces.ui.keymap import Key, KeyChord, Mod

_COMMANDS = Mod.CTRL | Mod.META | Mod.SUPER | Mod.HYPER


def _printable(text: str) -> bool:
    return bool(text) and all(unicodedata.category(ch)[0] != "C" for ch in text)


def translate(press: KeyPress) -> Key | TextInput | None:
    key, text, mods = press.key, press.text, press.mods
    if key in NAMED_KEYS:
        return Key(KeyChord(key, mods))
    if mods & _COMMANDS and press.latin and not (len(key) == 1 and key.isascii()):
        key = press.latin  # the key's place on a Latin layout: C-x under a Russian layout
    if mods & _COMMANDS and len(key) == 1 and _printable(key):
        if mods & Mod.SHIFT and key.isalpha() and len(upper := key.upper()) == 1:
            key = upper  # ß upper-cases to "SS", not a key: it stays ß
        return Key(KeyChord(key, mods & ~Mod.SHIFT))
    if not _printable(text):
        return None
    if len(text) == 1:
        return Key(KeyChord(text), text)
    return TextInput(text)
