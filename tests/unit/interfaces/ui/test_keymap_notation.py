"""KeyChord, parse_keys and format_keys (kelpye.interfaces.ui.keymap)."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from kelpye.interfaces.ui.keymap import KeyChord, Mod, format_keys, parse_keys

K = KeyChord


# --- KeyChord ------------------------------------------------------------------


def test_printable_single_char() -> None:
    assert K("x").printable and K("X").printable and K(" ").printable


@pytest.mark.parametrize("mods", [Mod.CTRL, Mod.META, Mod.SUPER, Mod.HYPER])
def test_not_printable_with_modifier(mods: Mod) -> None:
    assert not K("x", mods).printable


def test_not_printable_named_key() -> None:
    assert not K("tab").printable


@pytest.mark.parametrize(
    "key, mods", [("", Mod.NONE), ("\x01", Mod.NONE), ("a", Mod.SHIFT), ("F5", Mod.NONE), ("tab-", Mod.NONE)]
)
def test_chord_rejects_invalid(key: str, mods: Mod) -> None:
    with pytest.raises(ValueError):
        K(key, mods)


def test_shift_allowed_on_named_key() -> None:
    K("tab", Mod.SHIFT)


# --- parse_keys ----------------------------------------------------------------


def test_parse_simple_sequence() -> None:
    assert parse_keys("C-x C-f") == (K("x", Mod.CTRL), K("f", Mod.CTRL))


def test_parse_named_and_mouse() -> None:
    assert parse_keys("M-<f5>") == (K("f5", Mod.META),)
    assert parse_keys("<mouse-1>") == (K("mouse-1"),)
    assert parse_keys("C-<wheel-up>") == (K("wheel-up", Mod.CTRL),)


def test_parse_all_prefixes() -> None:
    all_mods = Mod.CTRL | Mod.META | Mod.SHIFT | Mod.SUPER | Mod.HYPER
    assert parse_keys("C-M-S-s-H-<return>") == (K("return", all_mods),)


def test_parse_modifier_order_free() -> None:
    assert parse_keys("M-C-x") == parse_keys("C-M-x")


@pytest.mark.parametrize(
    "alias, key", [("TAB", "tab"), ("RET", "return"), ("ESC", "escape"), ("DEL", "backspace"), ("SPC", " ")]
)
def test_parse_aliases(alias: str, key: str) -> None:
    assert parse_keys(alias) == (K(key),)
    assert parse_keys(f"C-{alias}") == (K(key, Mod.CTRL),)


def test_parse_ctrl_i_distinct_from_tab() -> None:
    assert parse_keys("C-i") != parse_keys("TAB")


def test_parse_shift_named_key() -> None:
    assert parse_keys("S-<tab>") == (K("tab", Mod.SHIFT),)


def test_parse_minus_and_lt_keys() -> None:
    assert parse_keys("C--") == (K("-", Mod.CTRL),)
    assert parse_keys("-") == (K("-"),)
    assert parse_keys("<") == (K("<"),)
    assert parse_keys("C-M-%") == (K("%", Mod.CTRL | Mod.META),)


def test_parse_collapses_whitespace() -> None:
    assert parse_keys("  C-x \t C-f ") == parse_keys("C-x C-f")


@pytest.mark.parametrize(
    "spec", ["", "   ", "C-C-x", "c-x", "<>", "<F5>", "C-tab", "<C-tab>", "\x01", "S-a", "C-"]
)
def test_parse_rejects(spec: str) -> None:
    with pytest.raises(ValueError):
        parse_keys(spec)


# --- format_keys ---------------------------------------------------------------


def test_format_canonical_modifier_order() -> None:
    assert format_keys((K("x", Mod.HYPER | Mod.SUPER | Mod.META | Mod.CTRL),)) == "C-M-s-H-x"
    assert format_keys((K("tab", Mod.SHIFT | Mod.CTRL),)) == "C-S-TAB"


def test_format_uses_aliases() -> None:
    assert format_keys((K("return"), K(" "), K("escape"), K("backspace"))) == "RET SPC ESC DEL"


def test_format_named_in_brackets() -> None:
    assert format_keys((K("f5", Mod.META), K("x", Mod.CTRL))) == "M-<f5> C-x"


# --- properties ----------------------------------------------------------------

_mods = st.sets(st.sampled_from([Mod.CTRL, Mod.META, Mod.SUPER, Mod.HYPER])).map(
    lambda ms: Mod(sum(ms))
)
_char = st.characters(min_codepoint=0x21, max_codepoint=0x7E)
_named = st.sampled_from(["tab", "return", "f5", "left", "mouse-1", "wheel-up", "backspace"])
_chord = st.one_of(
    st.builds(K, _char, _mods),
    st.builds(lambda k, m, s: K(k, m | (Mod.SHIFT if s else Mod.NONE)), _named, _mods, st.booleans()),
)


@given(st.lists(_chord, min_size=1, max_size=4).map(tuple))
def test_prop_parse_format_roundtrip(seq: tuple[KeyChord, ...]) -> None:
    assert parse_keys(format_keys(seq)) == seq


@given(st.lists(_chord, min_size=1, max_size=4).map(tuple))
def test_prop_format_parse_is_canonical(seq: tuple[KeyChord, ...]) -> None:
    canonical = format_keys(seq)
    assert format_keys(parse_keys(canonical)) == canonical
