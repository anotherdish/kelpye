"""``get_screen``'s renderer, pinned on hand-built Frames."""

from __future__ import annotations

from kelpye.interfaces.text.selection import Selection, SelectionSet
from kelpye.interfaces.text.text import Position as P
from kelpye.interfaces.ui.client import (
    Bar,
    Cursor,
    EmbedPlacement,
    Font,
    Frame,
    Line,
    PassThrough,
    Rect,
    ResolvedStyle,
    Run,
    ViewFrame,
)
from kelpye.interfaces.ui.embed import EmbedId
from kelpye.interfaces.ui.keymap import parse_keys
from kelpye.interfaces.ui.view import ViewId
from kelpye_core_plugins.agent.implementations.screen import ViewInfo, render_screen

V1, V2, F1, E1 = ViewId("v1"), ViewId("v2"), ViewId("v3"), ViewId("v4")


def line(row: int, text: str, gutter: str = "") -> Line:
    return Line(row, row, (Run(text, 0),), (Run(gutter, 0),) if gutter else ())


def frame(**kw: object) -> Frame:
    base: dict[str, object] = {
        "frame_id": 1, "last_input_seq": 0, "styles": (ResolvedStyle("#ffffff", "#000000"),),
        "views": (ViewFrame(V1, Rect(0, 0, 40, 3), 0, (line(0, "hello"), line(1, "world  ")),
                            Rect(0, 0, 40, 2), mode_line=(Run(" NORMAL  *scratch*", 0),)),),
        "echo": ViewFrame(E1, Rect(3, 0, 40, 1), 0, (line(0, "Saved"),), Rect(3, 0, 40, 1)),
        "active": V1, "font": Font("monospace", 12.0), "cursor": Cursor(1, 2),
    }
    base.update(kw)
    return Frame(**base)  # type: ignore[arg-type]


INFOS = {
    V1: ViewInfo("b1", "*scratch*", ("normal",), SelectionSet((Selection(P(1, 2), P(1, 2)),))),
    E1: ViewInfo("b9", "*prompt*"),
}


def test_one_view_and_the_echo_area() -> None:
    assert render_screen(frame(), INFOS) == (
        '[view v1] buffer "*scratch*" (b1) at row 0 col 0, 40x3, active, in normal\n'
        "  selections: 2:3\n"
        "   0 L1  |hello\n"
        "   1 L2 >|world\n"
        "   2    =| NORMAL  *scratch*\n"
        '[echo v4] buffer "*prompt*" (b9) at row 3 col 0, 40x1\n'
        "   3 L1  |Saved\n"
    )


def test_splits_bars_floats_and_embeds_in_draw_order() -> None:
    f = frame(
        views=(
            ViewFrame(V1, Rect(0, 0, 20, 2), 0, (line(0, "left", " 1 "),), Rect(0, 0, 20, 2), gutter_width=3),
            ViewFrame(V2, Rect(0, 21, 19, 2), 0, (), Rect(0, 21, 19, 2),
                      embeds=(EmbedPlacement(EmbedId("e1"), Rect(0, 21, 19, 2), Rect(0, 21, 19, 2)),)),
        ),
        bars=(Bar(Rect(0, 20, 1, 2), 0, (Run("│", 0),)), Bar(Rect(2, 0, 40, 1), 0, (Run("  ", 0),))),
        floats=(ViewFrame(F1, Rect(1, 5, 10, 1), 0, (Line(0, -1, (Run("popup", 0),)),), Rect(1, 5, 10, 1)),),
        cursor=None,
    )
    infos = {**INFOS, V1: ViewInfo("b1", "a.py", None, SelectionSet((Selection(P(0, 0), P(0, 3)),
                                                                        Selection(P(0, 4), P(0, 4))), primary=1))}
    assert render_screen(f, infos) == (
        '[view v1] buffer "a.py" (b1) at row 0 col 0, 20x2, active\n'
        "  selections: 1:1-1:4, *1:5\n"
        "   0 L1  | 1 left\n"
        "[view v2] buffer ? at row 0 col 21, 19x2\n"
        "  embed e1 at row 0 col 21, 19x2\n"
        "[bar] at row 0 col 20, 1x2: │\n"
        "[float v3] buffer ? at row 1 col 5, 10x1\n"
        "   1  |popup\n"
        '[echo v4] buffer "*prompt*" (b9) at row 3 col 0, 40x1\n'
        "   3 L1  |Saved\n"
    )


def wrapped(top: tuple[int, int], *numbers: int) -> str:
    lines = tuple(Line(i, n, (Run(f"r{i}", 0),)) for i, n in enumerate(numbers))
    f = frame(views=(ViewFrame(V1, Rect(0, 0, 40, len(lines)), 0, lines, Rect(0, 0, 40, len(lines))),), cursor=None)
    return render_screen(f, {V1: ViewInfo("b1", "a", top=top)}).split("\n")[1:len(lines) + 1]


def test_a_wrapped_lines_further_rows_are_labelled_with_their_row() -> None:
    assert wrapped((38, 0), 38, 39, 39, 39, 40) == [
        "   0 L39    |r0", "   1 L40    |r1", "   2 L40.1  |r2", "   3 L40.2  |r3", "   4 L41    |r4"]


def test_a_top_line_scrolled_into_its_rows_counts_from_the_top_row() -> None:
    assert wrapped((39, 2), 39, 39, 40) == ["   0 L40.2  |r0", "   1 L40.3  |r1", "   2 L41    |r2"]


def test_rows_the_core_draws_have_no_label() -> None:
    assert wrapped((0, 0), -1, -1, 0) == ["   0     |r0", "   1     |r1", "   2 L1  |r2"]


def test_a_view_of_core_rows_only_has_no_label_column() -> None:
    assert wrapped((0, 0), -1) == ["   0  |r0"]


def test_pass_through_is_said_last() -> None:
    f = frame(pass_through=PassThrough(EmbedId("e1"), V1, parse_keys("C-]")))
    assert render_screen(f, INFOS).endswith("pass-through: keys go to embed e1 in view v1; C-] ends it\n")


def test_hidden_characters_are_shown() -> None:
    f = frame(views=(ViewFrame(V1, Rect(0, 0, 40, 1), 0, (line(0, "a‮b\x1b"),), Rect(0, 0, 40, 1)),))
    infos = {**INFOS, V1: ViewInfo("b1", "evil\u200bname")}
    out = render_screen(f, infos)
    assert "a<U+202E>b^[" in out and '"evil<U+200B>name"' in out
