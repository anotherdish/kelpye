"""Style validation (kelpye.interfaces.ui.style): colours are hex or palette keys."""

import pytest

from kelpye.interfaces.ui.style import HEX_COLOUR, PALETTE_KEY, Style, UnderlineStyle


def test_accepts_hex_any_case() -> None:
    Style(fg="#abcdef", bg="#ABCDEF")


@pytest.mark.parametrize("key", ["red", "base-0", "abcdef", "a", "x" * 32, "a1-b2", "a-" * 15 + "ab"])
def test_accepts_palette_keys(key: str) -> None:
    assert Style(fg=key, bg=key).fg == key


@pytest.mark.parametrize(
    "colour",
    ["#fff", "#ggg000", "#abcdef\n", "Red", "-red", "0red", "red_1", "x" * 33, "", "base 0", "#red", 1,
     "red-", "a--b", "base-0\n"],
)
def test_rejects_what_is_neither_hex_nor_a_palette_key(colour: object) -> None:
    with pytest.raises(ValueError):
        Style(fg=colour)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        Style(bg=colour)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        Style(underline_color=colour)  # type: ignore[arg-type]


@pytest.mark.parametrize("value", ["#abcdef", "#ABCDEF", "#000000"])
def test_a_palette_key_never_looks_like_a_hex_colour(value: str) -> None:
    assert HEX_COLOUR.match(value) and not PALETTE_KEY.match(value)


@pytest.mark.parametrize("flag", [1, "yes", 0])
def test_rejects_non_bool_flags(flag: object) -> None:
    with pytest.raises(ValueError):
        Style(bold=flag)  # type: ignore[arg-type]


def test_none_means_take_it_from_below() -> None:
    s = Style()
    assert (s.fg, s.bg, s.bold, s.italic, s.underline, s.reverse, s.underline_style, s.underline_color,
            s.inherit) == (None, None, None, None, None, None, None, None, ())


def test_curly_underline_with_colour() -> None:
    s = Style(underline=True, underline_style=UnderlineStyle.CURLY, underline_color="red")
    assert (s.underline_style, s.underline_color) == (UnderlineStyle.CURLY, "red")
    with pytest.raises(ValueError):
        Style(underline_style="wavy")  # type: ignore[arg-type]


@pytest.mark.parametrize("inherit", [["keyword"], ("Keyword",), ("",), ("a b",)])
def test_inherit_must_be_tuple_of_face_names(inherit: object) -> None:
    with pytest.raises(ValueError):
        Style(inherit=inherit)  # type: ignore[arg-type]


def test_owner_label_allowed_in_inherit() -> None:
    # Accepted here; ignored when faces are resolved.
    Style(inherit=("owner-label",))
