"""The grid widget and the font metrics (desktop implementations/grid.py, fonts.py)."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QColor, QImage, QInputMethodEvent, QWheelEvent
from pytestqt.qtbot import QtBot

from kelpye.desktop.implementations.fonts import MAX_POINTS, MIN_POINTS, metrics
from kelpye.desktop.implementations.grid import GridWidget
from kelpye.interfaces.ui.client import (
    ClientInput,
    Cursor,
    Mouse,
    MouseKind,
    Outline,
    Rect,
    ResolvedStyle,
    TextInput,
)
from kelpye.interfaces.ui.keymap import Key, KeyChord, Mod
from tests.helpers import STYLES, frame


@pytest.fixture
def grid(qtbot: QtBot) -> tuple[GridWidget, list[ClientInput]]:
    sent: list[ClientInput] = []
    g = GridWidget(metrics("monospace", 11.0, 1.0), sent.append)
    qtbot.addWidget(g)
    g.resize(round(g.metrics.cell_w * 80), round(g.metrics.cell_h * 24))
    g.show()
    qtbot.waitExposed(g)
    return g, sent


def grab(g: GridWidget) -> QImage:
    return g.grab().toImage()


def test_cells_are_whole_device_pixels(qapp: object) -> None:
    for scale in (1.0, 1.25, 1.5, 2.0):
        m = metrics("monospace", 11.0, scale)
        assert (m.cell_w * scale).is_integer() and (m.cell_h * scale).is_integer()
        assert m.key == ("monospace", 11.0, scale)


def test_font_size_is_clamped_and_a_missing_family_is_replaced(qapp: object) -> None:
    assert metrics("monospace", 1000.0, 1.0).size == MAX_POINTS
    assert metrics("monospace", 0.1, 1.0).size == MIN_POINTS
    assert metrics("monospace", float("nan"), 1.0).size == 11.0
    m = metrics("No Such Font 9b1f", 11.0, 1.0)
    assert m.substituted == "No Such Font 9b1f"
    assert metrics("monospace", 11.0, 1.0).substituted is None


def test_each_variant_advances_exactly_one_cell(qapp: object) -> None:
    from PySide6.QtGui import QFontMetricsF

    m = metrics("monospace", 11.0, 1.0)
    for bold in (False, True):
        f = m.font(bold=bold)
        assert QFontMetricsF(f).horizontalAdvance("M" * 10) == pytest.approx(m.cell_w * 10, abs=0.5)


def test_paints_text_in_its_style(grid: tuple[GridWidget, list[ClientInput]]) -> None:
    g, _ = grid
    blank = grab(g)
    g.frame = frame({0: "MMMM"})
    g.update()
    img = grab(g)
    m = g.metrics
    bg = QColor("#1e1e1e")
    row0 = [img.pixelColor(x, y) for x in range(int(4 * m.cell_w)) for y in range(int(m.cell_h))]
    assert any(c != bg for c in row0)  # glyphs drawn
    assert img.pixelColor(int(10 * m.cell_w), int(5 * m.cell_h)) == bg
    assert img != blank


def test_a_wide_cluster_is_clipped_to_its_cells(grid: tuple[GridWidget, list[ClientInput]]) -> None:
    g, _ = grid
    g.frame = frame({0: "中a"})
    g.update()
    img = grab(g)
    m = g.metrics
    # "a" sits in column 2, after the two Cells of 中.
    assert any(img.pixelColor(x, y) != QColor("#1e1e1e")
               for x in range(int(2 * m.cell_w), int(3 * m.cell_w)) for y in range(int(m.cell_h)))


def test_keys_and_tab_go_to_the_core(grid: tuple[GridWidget, list[ClientInput]], qtbot: QtBot) -> None:
    g, sent = grid
    qtbot.keyClick(g, Qt.Key.Key_A)
    qtbot.keyClick(g, Qt.Key.Key_Tab)
    qtbot.keyClick(g, Qt.Key.Key_X, Qt.KeyboardModifier.ControlModifier)
    qtbot.keyClick(g, Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
    assert sent == [
        Key(KeyChord("a"), "a"), Key(KeyChord("tab")), Key(KeyChord("x", Mod.CTRL)), Key(KeyChord("tab", Mod.SHIFT)),
    ]
    assert g.hasFocus()  # tab didn't move focus


def test_input_methods_commit_text_and_keep_preedit_local(grid: tuple[GridWidget, list[ClientInput]]) -> None:
    g, sent = grid
    g.frame = frame({0: "x"}, cursor=Cursor(0, 1))
    pre = QInputMethodEvent("にほ", [])
    g.inputMethodEvent(pre)
    assert sent == [] and g.preedit == "にほ"
    commit = QInputMethodEvent()
    commit.setCommitString("日本")
    g.inputMethodEvent(commit)
    assert sent == [TextInput("日本")] and g.preedit == ""
    rect = g.inputMethodQuery(Qt.InputMethodQuery.ImCursorRectangle)
    assert isinstance(rect, QRect) and rect.x() == round(g.metrics.cell_w)


def test_mouse_is_sent_in_cells_and_drags_only_on_a_new_cell(grid: tuple[GridWidget, list[ClientInput]],
                                                             qtbot: QtBot) -> None:
    g, sent = grid
    m = g.metrics
    at = lambda row, col, dx=0.0: QPoint(int(col * m.cell_w + 1 + dx), int(row * m.cell_h + 1))  # noqa: E731
    qtbot.mousePress(g, Qt.MouseButton.LeftButton, pos=at(2, 3))
    qtbot.mouseMove(g, at(2, 3, 2))  # same Cell
    qtbot.mouseMove(g, at(2, 5))
    qtbot.mouseRelease(g, Qt.MouseButton.LeftButton, pos=at(2, 5))
    assert [(e.kind, e.row, e.col, e.button) for e in sent if isinstance(e, Mouse)] == [
        (MouseKind.PRESS, 2, 3, 1), (MouseKind.DRAG, 2, 5, 1), (MouseKind.RELEASE, 2, 5, 1),
    ]


def test_wheel_notches_and_pixel_scrolling(grid: tuple[GridWidget, list[ClientInput]]) -> None:
    g, sent = grid
    pos = QPointF(5, 5)

    def wheel(pixel: QPoint, angle: QPoint) -> None:
        g.wheelEvent(QWheelEvent(pos, g.mapToGlobal(pos), pixel, angle, Qt.MouseButton.NoButton,
                                 Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))

    wheel(QPoint(), QPoint(0, 240))
    assert [e.kind if isinstance(e, Mouse) else e for e in sent] == [MouseKind.WHEEL_UP] * 2
    sent.clear()
    half = int(g.metrics.cell_h / 2) + 1
    wheel(QPoint(0, -half), QPoint(0, -1))
    assert sent == []
    wheel(QPoint(0, -half), QPoint(0, -1))
    assert [e.kind if isinstance(e, Mouse) else e for e in sent] == [MouseKind.WHEEL_DOWN]


def test_damage_maps_cells_to_pixels(grid: tuple[GridWidget, list[ClientInput]]) -> None:
    g, _ = grid
    m = g.metrics
    r = g.rect_of(Rect(1, 2, 3, 4))
    assert (r.x(), r.y(), r.width(), r.height()) == (2 * m.cell_w, 1 * m.cell_h, 3 * m.cell_w, 4 * m.cell_h)
    assert g.cells() == (80, 24)


def test_quick_presses_at_one_cell_count_as_double_and_triple_clicks(
        grid: tuple[GridWidget, list[ClientInput]]) -> None:
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QGuiApplication, QMouseEvent

    g, sent = grid
    m = g.metrics
    interval = QGuiApplication.styleHints().mouseDoubleClickInterval()

    def press(stamp: int, col: int = 3) -> None:
        pos = QPointF(col * m.cell_w + 1, 2 * m.cell_h + 1)
        left = Qt.MouseButton.LeftButton
        down = QMouseEvent(QEvent.Type.MouseButtonPress, pos, g.mapToGlobal(pos), left, left,
                           Qt.KeyboardModifier.NoModifier)
        down.setTimestamp(stamp)
        g.mousePressEvent(down)
        up = QMouseEvent(QEvent.Type.MouseButtonRelease, pos, g.mapToGlobal(pos), left, Qt.MouseButton.NoButton,
                         Qt.KeyboardModifier.NoModifier)
        up.setTimestamp(stamp)
        g.mouseReleaseEvent(up)

    press(1000)
    press(1000 + interval // 2)
    press(1000 + interval)
    press(1000 + 5 * interval)  # too late: a single click again
    press(1000 + 5 * interval + 1, col=7)  # another cell
    clicks = [e.clicks for e in sent if isinstance(e, Mouse) and e.kind is MouseKind.PRESS]
    assert clicks == [1, 2, 3, 1, 1]


# --- view chrome ---------------------------------------------------------------------

CHROME = (*STYLES, ResolvedStyle("#00ff00", "#ff0000"))
BACKDROP, BASE, LINE = QColor("#ff0000"), QColor("#1e1e1e"), QColor("#00ff00")


def test_the_backdrop_fills_what_no_view_covers(grid: tuple[GridWidget, list[ClientInput]]) -> None:
    g, _ = grid
    g.frame = frame(area=Rect(1, 1, 10, 5), styles=CHROME, backdrop=2)
    g.update()
    img, m = grab(g), g.metrics
    assert img.pixelColor(1, 1) == BACKDROP
    assert img.pixelColor(int(5 * m.cell_w), int(3 * m.cell_h)) == BASE


def test_lines_are_drawn_relative_to_the_text_area(grid: tuple[GridWidget, list[ClientInput]]) -> None:
    g, _ = grid
    g.frame = frame({0: "MMMM"}, text=Rect(2, 4, 20, 5))
    g.update()
    img, m = grab(g), g.metrics

    def inked(row: int, col: int) -> bool:
        return any(img.pixelColor(x, y) != BASE for x in range(int(col * m.cell_w), int((col + 4) * m.cell_w))
                   for y in range(int(row * m.cell_h), int((row + 1) * m.cell_h)))

    assert inked(2, 4)
    assert not inked(0, 0)


def test_a_rounded_outline_is_stroked_inside_the_area(grid: tuple[GridWidget, list[ClientInput]]) -> None:
    g, _ = grid
    area = Rect(1, 1, 20, 8)
    g.frame = frame(area=area, outline=Outline(2, 8, 2), styles=CHROME, backdrop=2)
    g.update()
    img, m = grab(g), g.metrics
    left, top = round(area.left * m.cell_w), round(area.top * m.cell_h)
    right, bottom = round((area.left + area.width) * m.cell_w), round((area.top + area.height) * m.cell_h)
    mid_x, mid_y = (left + right) // 2, (top + bottom) // 2
    for x, y in ((mid_x, top), (mid_x, top + 1), (left, mid_y), (right - 1, mid_y), (mid_x, bottom - 1)):
        assert img.pixelColor(x, y) == LINE, (x, y)
    assert img.pixelColor(mid_x, top + 2) == BASE  # 2 px wide, inside the area
    assert img.pixelColor(mid_x, top - 1) == BACKDROP
    assert img.pixelColor(left, top) == BACKDROP  # the corner is rounded off
    assert img.pixelColor(left + 5, top + 5) != BACKDROP


def test_an_outline_is_at_least_one_pixel_and_at_most_half_a_cell(
    grid: tuple[GridWidget, list[ClientInput]],
) -> None:
    g, _ = grid
    area = Rect(1, 1, 20, 8)
    m = g.metrics
    top, mid_x = round(area.top * m.cell_h), round((area.left + 10) * m.cell_w)
    g.frame = frame(area=area, outline=Outline(0, 0, 2), styles=CHROME, backdrop=2)
    g.update()
    img = grab(g)
    assert img.pixelColor(mid_x, top) == LINE and img.pixelColor(mid_x, top + 1) == BASE
    g.frame = frame(area=area, outline=Outline(1000, 0, 2), styles=CHROME, backdrop=2)
    g.update()
    img = grab(g)
    half = int(min(m.cell_w, m.cell_h) // 2)
    assert img.pixelColor(mid_x, top + half - 1) == LINE and img.pixelColor(mid_x, top + half) == BASE
