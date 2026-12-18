"""The notify Plugin's pure renderer: notifications and settings to the
float's text, its face ranges and the row -> notification map."""

from __future__ import annotations

from typing import Any

import pytest

from kelpye.interfaces.ui.notification import Ack, AckReason, Level, Notification, NotificationId
from kelpye.interfaces.ui.style import StyledRun
from kelpye.interfaces.ui.view import Corner
from kelpye_core_plugins.notify.implementations.render import ELLIPSIS, Stack, Styled, origin_width, render


def note(id: int, body: str | tuple[StyledRun, ...] = "", **kw: Any) -> Notification:
    runs = (StyledRun(body),) if isinstance(body, str) else body
    kw.setdefault("level", Level.INFO)
    kw.setdefault("ack", Ack.MANUAL)
    return Notification(id=NotificationId(id), body=runs, source="p", **kw)


def draw(*ns: Notification, corner: Corner = Corner.TOP_RIGHT, max_visible: int = 5, width: int = 20,
         max_lines: int = 3) -> Stack:
    return render(ns, corner=corner, max_visible=max_visible, width=width, max_lines=max_lines)


def rows(stack: Stack) -> list[str]:
    return [r.rstrip() for r in stack.text.split("\n")]


def test_a_toast_is_a_header_then_its_body() -> None:
    s = draw(note(1, "disk full", title="df"))
    assert rows(s) == [" df", "disk full"]
    assert dict(s.origins) == {0: 1}


@pytest.mark.security
def test_the_origin_is_left_to_the_core_never_drawn_as_text() -> None:
    s = draw(note(1, "b", label="Bot", title="t"))
    assert "Bot" not in s.text
    assert dict(s.origins) == {0: 1}


@pytest.mark.parametrize(("title", "header"), [("t", " t"), (None, "")])
def test_the_header_holds_only_the_title(title: str | None, header: str) -> None:
    assert rows(draw(note(1, "b", title=title)))[0] == header


def test_every_row_is_padded_to_the_width_less_the_origin_on_headers() -> None:
    a, b = note(1, "x", title="t"), note(2, "y")
    s = draw(a, b, width=12)
    texts = s.text.split("\n")
    for r, text in enumerate(texts):
        assert len(text) == (12 - origin_width(a) if r in s.origins else 12)


def test_newest_is_nearest_a_top_corner() -> None:
    s = draw(note(1, "old"), note(2, "new"), corner=Corner.TOP_LEFT)
    assert rows(s) == ["", "new", "", "", "old"]


def test_newest_is_nearest_a_bottom_corner() -> None:
    s = draw(note(1, "old"), note(2, "new"), corner=Corner.BOTTOM_RIGHT)
    assert rows(s) == ["", "old", "", "", "new"]


def test_transient_and_acknowledged_are_not_drawn() -> None:
    s = draw(note(1, "gone", acknowledged=AckReason.USER), note(2, "echo", ack=Ack.TRANSIENT, client=None),
             note(3, "timed", ack=Ack.TIMED))
    assert rows(s) == ["", "timed"]


def test_nothing_live_is_an_empty_stack() -> None:
    s = draw(note(1, "x", ack=Ack.TRANSIENT))
    assert (s.text, s.styled, dict(s.ids)) == ("", (), {})


def test_past_max_visible_a_count_row_is_farthest_from_the_corner() -> None:
    ns = [note(i, f"n{i}") for i in range(1, 6)]
    top = draw(*ns, max_visible=2)
    assert rows(top) == ["", "n5", "", "", "n4", "+3 more"]
    bottom = draw(*ns, max_visible=2, corner=Corner.BOTTOM_LEFT)
    assert rows(bottom) == ["+3 more", "", "n4", "", "", "n5"]
    assert sorted(bottom.ids) == [1, 2, 4, 5]  # not the count row nor the gap


def test_the_body_wraps_at_the_width_on_spaces() -> None:
    s = draw(note(1, "alpha beta gamma delta"), width=11)
    assert rows(s)[1:] == ["alpha beta", "gamma delta"]


def test_a_word_longer_than_the_width_is_broken() -> None:
    s = draw(note(1, "abcdefghij"), width=4, max_lines=5)
    assert rows(s)[1:] == ["abcd", "efgh", "ij"]


def test_line_breaks_in_the_body_start_rows() -> None:
    s = draw(note(1, "one\ntwo\r\nthree"))
    assert rows(s)[1:] == ["one", "two", "three"]


def test_a_body_past_max_lines_is_cut_with_an_ellipsis() -> None:
    s = draw(note(1, "aaaa bbbb cccc dddd"), width=4, max_lines=2)
    assert rows(s)[1:] == ["aaaa", f"bbb{ELLIPSIS}"]


def test_a_body_that_fits_max_lines_has_no_ellipsis() -> None:
    s = draw(note(1, "a\nb"), max_lines=2)
    assert ELLIPSIS not in s.text


def test_a_long_header_is_cut_to_the_width() -> None:
    n = note(1, "b", title="a very long title indeed")
    s = draw(n, width=10)
    assert rows(s)[0] == f" a ver{ELLIPSIS}"
    assert len(s.text.split("\n")[0]) == 10 - origin_width(n)


def test_wide_characters_count_two_cells() -> None:
    s = draw(note(1, "漢字漢字"), width=5)
    assert rows(s)[1:] == ["漢字", "漢字"]


@pytest.mark.security
def test_control_and_bidi_characters_are_not_drawn() -> None:
    s = draw(note(1, "a\x1b[31mb\u202ec", title="t\u2066x", label="L\x07"), width=40)
    for raw in ("\x1b", "\u202e", "\u2066", "\x07"):
        assert raw not in s.text
    assert "^[" in s.text and "<U+202E>" in s.text


def test_each_toast_row_maps_to_its_notification() -> None:
    s = draw(note(1, "one"), note(2, "two\nlines", title="t"))
    assert dict(s.ids) == {0: 2, 1: 2, 2: 2, 4: 1, 5: 1}


def test_toast_rows_are_drawn_in_their_level_face_with_body_faces_on_top() -> None:
    body = (StyledRun("ok "), StyledRun("bold", ("strong",)))
    s = draw(note(1, body, level=Level.WARNING, title="t"), width=10)
    assert Styled(0, 0, 10 - origin_width(note(1)), ("notify-warning",)) in s.styled
    level = s.styled.index(Styled(1, 0, 10, ("notify-warning",)))
    body_face = s.styled.index(Styled(1, 3, 7, ("strong",)))
    assert level < body_face


def test_separator_and_count_rows_have_no_level_face() -> None:
    s = draw(note(1, "a"), note(2, "b"), note(3, "c"), max_visible=2)
    assert {st.row for st in s.styled} == {0, 1, 3, 4}
