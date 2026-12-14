"""Style validation (kelpye.interfaces.ui.style)."""

import pytest

from kelpye.interfaces.ui.style import Style


def test_accepts_hex_any_case() -> None:
    Style(fg="#abcdef", bg="#ABCDEF")


@pytest.mark.parametrize("colour", ["#fff", "red", "#ggg000", "#abcdef\n", "abcdef"])
def test_rejects_bad_colour(colour: str) -> None:
    with pytest.raises(ValueError):
        Style(fg=colour)


@pytest.mark.parametrize("flag", [1, "yes", 0])
def test_rejects_non_bool_flags(flag: object) -> None:
    with pytest.raises(ValueError):
        Style(bold=flag)  # type: ignore[arg-type]


def test_none_means_take_it_from_below() -> None:
    s = Style()
    assert (s.fg, s.bg, s.bold, s.italic, s.underline, s.reverse, s.inherit) == (
        None, None, None, None, None, None, ()
    )


@pytest.mark.parametrize("inherit", [["keyword"], ("Keyword",), ("",), ("a b",)])
def test_inherit_must_be_tuple_of_face_names(inherit: object) -> None:
    with pytest.raises(ValueError):
        Style(inherit=inherit)  # type: ignore[arg-type]


def test_owner_label_allowed_in_inherit() -> None:
    # Accepted here; ignored when faces are resolved.
    Style(inherit=("owner-label",))
