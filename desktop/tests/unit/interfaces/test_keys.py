"""Key presses into wire input (desktop interfaces/keys.py). Qt-free."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from kelpye.desktop.interfaces.keys import NAMED_KEYS, KeyPress, translate
from kelpye.interfaces.ui.client import TextInput
from kelpye.interfaces.ui.keymap import Key, KeyChord, Mod, parse_keys

S, C, M, SUPER = Mod.SHIFT, Mod.CTRL, Mod.META, Mod.SUPER


def chord(spec: str) -> KeyChord:
    return parse_keys(spec)[0]


@pytest.mark.parametrize(
    ("press", "want"),
    [
        (KeyPress("x", "\x18", C), Key(chord("C-x"))),
        (KeyPress("x", "\x18", C | S), Key(chord("C-X"))),
        (KeyPress("x", "x", M), Key(chord("M-x"))),
        (KeyPress("x", "x", SUPER), Key(chord("s-x"))),
        (KeyPress("2", "", C | S), Key(chord("C-2"))),
        (KeyPress(" ", " ", C), Key(chord("C-SPC"))),
        (KeyPress("a", "a"), Key(chord("a"), "a")),
        (KeyPress("a", "A", S), Key(chord("A"), "A")),
        (KeyPress("@", "@", S), Key(chord("@"), "@")),
        (KeyPress(" ", " "), Key(chord("SPC"), " ")),
        (KeyPress("return", "\r"), Key(chord("RET"))),
        (KeyPress("tab", "\t"), Key(chord("TAB"))),
        (KeyPress("tab", "", S), Key(chord("S-<tab>"))),  # Backtab
        (KeyPress("f5", ""), Key(chord("<f5>"))),
        (KeyPress("left", "", C | S), Key(chord("C-S-<left>"))),
        (KeyPress("i", "\t", C), Key(chord("C-i"))),  # not tab
        (KeyPress("q", "@", Mod.NONE), Key(chord("@"), "@")),  # AltGr+q on a German layout
        (KeyPress("", "é"), Key(chord("é"), "é")),
        (KeyPress("", "é"), TextInput("é")),  # a dead key gave two code points
        (KeyPress("", "ab"), TextInput("ab")),
        (KeyPress("kp-enter", "\r"), Key(chord("<kp-enter>"))),
        (KeyPress("ф", "\x01", C, latin="a"), Key(chord("C-a"))),  # Russian layout: the key's Latin place
        (KeyPress("ф", "\x01", C | S, latin="a"), Key(chord("C-A"))),
        (KeyPress("ч", "ч", M, latin="x"), Key(chord("M-x"))),
        (KeyPress("ф", "\x01", C), Key(chord("C-ф"))),  # no Latin place known
        (KeyPress("ß", "", C | S), Key(chord("C-ß"))),  # upper-cases to "SS": stays ß
        (KeyPress("ф", "ф", latin="a"), Key(chord("ф"), "ф")),  # unmodified typing keeps the layout
        (KeyPress("x", "\x18", C, latin="b"), Key(chord("C-x"))),  # an ASCII key (e.g. Dvorak) stays as it is
        (KeyPress("", "", S), None),  # Shift alone
        (KeyPress("", "", C), None),
        (KeyPress("", "\x1b"), None),
        (KeyPress("", "‎"), None),  # a format character on its own
    ],
)
def test_translate(press: KeyPress, want: object) -> None:
    assert translate(press) == want


def test_c_i_and_tab_are_different_chords() -> None:
    assert translate(KeyPress("i", "\t", C)) != translate(KeyPress("tab", "\t"))


keys = st.one_of(st.sampled_from(sorted(NAMED_KEYS)), st.characters(), st.just(""))
mods = st.integers(0, 31).map(Mod)


@given(st.builds(KeyPress, keys, st.text(max_size=3), mods, st.sampled_from(["", "a", "1", ";", " "])))
def test_whatever_is_pressed_any_key_sent_is_a_valid_chord(press: KeyPress) -> None:
    out = translate(press)  # KeyChord's own checks raise if it isn't
    if isinstance(out, Key):
        assert KeyChord(out.chord.key, out.chord.mods) == out.chord
        assert out.text is None or out.text.isprintable() or out.text == " "
    elif isinstance(out, TextInput):
        assert out.text
