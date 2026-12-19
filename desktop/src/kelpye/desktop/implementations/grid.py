"""The grid widget: paints Frames and turns input into wire messages.

Painting fills the window with the Frame's backdrop, then walks the Frame
in draw order (Views, Bars, Floating Views, the Echo Area), skipping
elements outside the region being repainted. Each View's area (rounded
when its Outline has a radius) is filled with its base style, then its
Lines are drawn within its text area, then the Image Embeds it places and
its mode line, and its Outline last, so a Floating View drawn later covers
an image beneath it. Rounded areas and Outlines are snapped to device
pixels so they stay sharp at fractional scales. The cursor, input-method pre-edit text, a toast and the
disconnected overlay come last.

Text: each Run is split into grapheme clusters with ``cells.graphemes``,
the core's own function, and each cluster drawn at the column the core
gave it. Single-Cell clusters in a row go out in one ``drawText`` call
(``fonts.Metrics`` spaces each variant to exactly one Cell); a wider
cluster, or one that isn't ASCII, is drawn on its own and clipped to its
Cells, so a glyph wider than the grid can't spill onto its neighbours.

Input goes to ``send``: keys through ``keys.translate``, committed
input-method text as ``TextInput``, the mouse as Cells. Pre-edit text is
drawn here and never sent.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext

from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFocusEvent,
    QGuiApplication,
    QInputMethodEvent,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPixmap,
    QResizeEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import QWidget

from kelpye.desktop.implementations import qt_keys
from kelpye.desktop.implementations.fonts import Metrics
from kelpye.desktop.interfaces.keys import translate
from kelpye.interfaces.ui.cells import graphemes
from kelpye.interfaces.ui.client import (
    MAX_COLS,
    MAX_ROWS,
    Bar,
    ClientInput,
    CursorShape,
    Frame,
    Mouse,
    MouseKind,
    Outline,
    Rect,
    ResolvedStyle,
    Run,
    TextInput,
    ViewFrame,
)
from kelpye.interfaces.ui.embed import EmbedId
from kelpye.interfaces.ui.style import UnderlineStyle

_FALLBACK = ResolvedStyle("#d4d4d4", "#1e1e1e")
_BUTTONS = {Qt.MouseButton.LeftButton: 1, Qt.MouseButton.MiddleButton: 2, Qt.MouseButton.RightButton: 3}
WHEEL_STEP = 120  # angleDelta units per notch
TOAST_MS = 5000


class GridWidget(QWidget):
    def __init__(self, metrics: Metrics, send: Callable[[ClientInput], None], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.metrics = metrics
        self.send = send
        self.frame: Frame | None = None
        self.images: Mapping[EmbedId, str] = {}
        self.pixmap: Callable[[str], QPixmap | None] = lambda sha: None
        self.overlay: str | None = None
        self.on_resize: Callable[[], None] = lambda: None
        self.span: Callable[[Frame | None], AbstractContextManager[object]] = lambda frame: nullcontext()
        """Wraps each paint, for profiling."""
        self.preedit = ""
        self.toast: str | None = None
        self._colours: dict[str, QColor] = {}
        self._pressed: dict[int, tuple[int, int]] = {}  # button: last cell
        # The last press, for click counting: (button, cell, timestamp ms, clicks).
        self._last_press: tuple[int, tuple[int, int], int, int] | None = None
        self._wheel = [0.0, 0.0]  # pixel deltas accumulated (x, y)
        self._blink_on = True
        self._blink = QTimer(self)
        self._blink.timeout.connect(self._toggle_blink)
        self._toast_timer = QTimer(self, singleShot=True)
        self._toast_timer.timeout.connect(self._clear_toast)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(False)
        self.restart_blink()

    # --- geometry ------------------------------------------------------------------

    def cells(self) -> tuple[int, int]:
        """The window in Cells, at most ``MAX_COLS`` by ``MAX_ROWS``."""
        m = self.metrics
        return (min(max(int(self.width() / m.cell_w), 1), MAX_COLS),
                min(max(int(self.height() / m.cell_h), 1), MAX_ROWS))

    def rect_of(self, r: Rect) -> QRectF:
        m = self.metrics
        return QRectF(r.left * m.cell_w, r.top * m.cell_h, r.width * m.cell_w, r.height * m.cell_h)

    def damage(self, rects: tuple[Rect, ...] | None) -> None:
        """Repaint ``rects`` (Cells), or everything for None."""
        if rects is None:
            self.update()
            return
        for r in rects:
            self.update(self.rect_of(r).toAlignedRect().adjusted(-1, -1, 1, 1))

    def cell_at(self, x: float, y: float) -> tuple[int, int]:
        m = self.metrics
        cols, rows = self.cells()
        return (min(max(math.floor(y / m.cell_h), 0), rows - 1), min(max(math.floor(x / m.cell_w), 0), cols - 1))

    # --- painting ----------------------------------------------------------------------

    def _colour(self, hex: str) -> QColor:
        c = self._colours.get(hex)
        if c is None:
            c = self._colours[hex] = QColor(hex)
        return c

    def _style(self, index: int) -> ResolvedStyle:
        styles = self.frame.styles if self.frame is not None else ()
        return styles[index] if 0 <= index < len(styles) else (styles[0] if styles else _FALLBACK)

    def resizeEvent(self, e: QResizeEvent) -> None:
        super().resizeEvent(e)
        self.on_resize()

    def paintEvent(self, event: QPaintEvent) -> None:
        with self.span(self.frame):
            self._paint(event)

    def _paint(self, event: QPaintEvent) -> None:
        p = QPainter(self)
        region = QRectF(event.rect())
        frame = self.frame
        p.fillRect(event.rect(), self._colour(self._style(frame.backdrop if frame is not None else 0).bg))
        if frame is not None:
            for v in frame.views:
                self._view(p, region, v)
            for b in frame.bars:
                self._bar(p, region, b)
            for v in frame.floats:
                self._view(p, region, v)
            self._view(p, region, frame.echo)
            self._cursor(p, frame)
        if self.toast:
            self._message(p, self.toast, bottom=True)
        if self.overlay:
            p.fillRect(self.rect(), QColor(0, 0, 0, 160))
            self._message(p, self.overlay, bottom=False)
        p.end()

    def _view(self, p: QPainter, region: QRectF, v: ViewFrame) -> None:
        box = self.rect_of(v.area)
        if not box.intersects(region):
            return
        p.save()
        o = v.outline
        shape: QPainterPath | None = None
        if o is not None and o.radius > 0:
            box = self._snap(box)
            shape = QPainterPath()
            radius = min(o.radius, box.width() / 2, box.height() / 2)
            shape.addRoundedRect(box, radius, radius)
            p.setClipPath(shape)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.fillPath(shape, self._colour(self._style(v.base).bg))
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        else:
            p.setClipRect(box)
            p.fillRect(box, self._colour(self._style(v.base).bg))
        t = v.text
        p.save()
        p.setClipRect(self.rect_of(t), Qt.ClipOperation.IntersectClip)
        for line in v.lines:
            row = t.top + line.row
            if line.gutter:
                self._runs(p, line.gutter, row, t.left, t.left + v.gutter_width)
            self._runs(p, line.runs, row, t.left + v.gutter_width, t.left + t.width)
        p.restore()
        for placement in v.embeds:
            sha = self.images.get(placement.embed)
            pixmap = self.pixmap(sha) if sha is not None else None
            if pixmap is not None:
                self._image(p, pixmap, placement.area, placement.clip, box)
        if v.mode_line is not None and v.area.height > 0:
            self._runs(p, v.mode_line, v.area.top + v.area.height - 1, v.area.left, v.area.left + v.area.width)
        if o is not None:
            self._outline(p, box if shape is not None else self._snap(box), o)
        p.restore()

    def _snap(self, r: QRectF) -> QRectF:
        """``r`` with its edges on device pixels."""
        k = self.metrics.scale
        left, top = round(r.left() * k) / k, round(r.top() * k) / k
        return QRectF(left, top, round(r.right() * k) / k - left, round(r.bottom() * k) / k - top)

    def _outline(self, p: QPainter, box: QRectF, o: Outline) -> None:
        """Fill the ring just inside ``box``: whole device pixels wide, at
        least one, at most half a cell."""
        m = self.metrics
        k = m.scale
        most = max(math.floor(min(m.cell_w, m.cell_h) * k / 2), 1)
        width = min(max(round(o.width * k), 1), most) / k
        radius = min(o.radius, box.width() / 2, box.height() / 2)
        ring = QPainterPath()
        ring.setFillRule(Qt.FillRule.OddEvenFill)
        ring.addRoundedRect(box, radius, radius)
        inner = max(radius - width, 0.0)
        ring.addRoundedRect(box.adjusted(width, width, -width, -width), inner, inner)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, radius > 0)
        p.fillPath(ring, self._colour(self._style(o.style).fg))

    def _image(self, p: QPainter, pixmap: QPixmap, area: Rect, clip: Rect, box: QRectF) -> None:
        target = self.rect_of(area)
        if pixmap.width() <= 0 or pixmap.height() <= 0 or target.isEmpty():
            return
        k = min(target.width() / pixmap.width(), target.height() / pixmap.height())
        w, h = pixmap.width() * k, pixmap.height() * k
        p.save()
        p.setClipRect(self.rect_of(clip).intersected(box))
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.drawPixmap(QRectF(target.left(), target.top(), w, h), pixmap, QRectF(pixmap.rect()))
        p.restore()

    def _bar(self, p: QPainter, region: QRectF, b: Bar) -> None:
        box = self.rect_of(b.area)
        if not box.intersects(region):
            return
        p.save()
        p.setClipRect(box)
        p.fillRect(box, self._colour(self._style(b.style).bg))
        self._runs(p, b.runs, b.area.top, b.area.left, b.area.left + b.area.width)
        p.restore()

    def _runs(self, p: QPainter, runs: tuple[Run, ...], row: int, col: int, end: int) -> None:
        """Draw ``runs`` from Cell ``col`` of ``row``, stopping at ``end``."""
        m = self.metrics
        y = row * m.cell_h
        for run in runs:
            if col >= end:
                return
            style = self._style(run.style)
            clusters = list(graphemes(run.text))
            width = min(sum(w for _, w in clusters), end - col)
            p.fillRect(QRectF(col * m.cell_w, y, width * m.cell_w, m.cell_h), self._colour(style.bg))
            # The font draws a plain underline; a curly or coloured one is drawn below.
            plain = style.underline_style is UnderlineStyle.STRAIGHT and style.underline_color is None
            p.setFont(m.font(style.bold, style.italic, style.underline and plain))
            p.setPen(self._colour(style.fg))
            if style.underline and not plain:
                self._underline(p, style, col, y, width)
            batch: list[str] = []
            batch_col = col
            for cluster, w in clusters:
                if w == 1 and cluster.isascii():
                    if not batch:
                        batch_col = col
                    batch.append(cluster)
                else:
                    self._text(p, "".join(batch), batch_col, y)
                    batch = []
                    p.save()
                    p.setClipRect(QRectF(col * m.cell_w, y, w * m.cell_w, m.cell_h), Qt.ClipOperation.IntersectClip)
                    p.drawText(QPointF(col * m.cell_w, y + m.baseline), cluster)
                    p.restore()
                col += w
            self._text(p, "".join(batch), batch_col, y)

    def _underline(self, p: QPainter, style: ResolvedStyle, col: int, y: float, width: int) -> None:
        """A curly or coloured underline under ``width`` Cells from ``col``."""
        m = self.metrics
        x0, x1 = col * m.cell_w, (col + width) * m.cell_w
        base = y + min(m.baseline + 2, m.cell_h - 1)
        p.save()
        p.setPen(self._colour(style.underline_color or style.fg))
        p.setBrush(Qt.BrushStyle.NoBrush)
        if style.underline_style is UnderlineStyle.CURLY:
            amp, step = 1.5, max(m.cell_w / 2, 2.0)
            path = QPainterPath(QPointF(x0, base))
            x, up = x0, True
            while x < x1:
                path.quadTo(QPointF(x + step / 2, base - amp if up else base + amp), QPointF(x + step, base))
                x, up = x + step, not up
            p.setClipRect(QRectF(x0, y, x1 - x0, m.cell_h), Qt.ClipOperation.IntersectClip)
            p.drawPath(path)
        else:
            p.drawLine(QPointF(x0, base), QPointF(x1, base))
        p.restore()

    def _text(self, p: QPainter, text: str, col: int, y: float) -> None:
        if not text:
            return
        p.drawText(QPointF(col * self.metrics.cell_w, y + self.metrics.baseline), text)

    def _cursor(self, p: QPainter, frame: Frame) -> None:
        c = frame.cursor
        if c is None or not (0 <= c.row < MAX_ROWS and 0 <= c.col < MAX_COLS):
            return
        m = self.metrics
        cell = QRectF(c.col * m.cell_w, c.row * m.cell_h, m.cell_w, m.cell_h)
        style = self._style(0)
        if self.preedit:
            p.setFont(m.font(underline=True))
            p.setPen(self._colour(style.fg))
            p.fillRect(QRectF(cell.left(), cell.top(), m.cell_w * max(len(self.preedit), 1) * 2, m.cell_h),
                       self._colour(style.bg))
            p.drawText(QPointF(cell.left(), cell.top() + m.baseline), self.preedit)
            return
        colour = self._colour(style.fg)
        if not self.hasFocus():
            p.setPen(colour)
            p.drawRect(cell.adjusted(0.5, 0.5, -0.5, -0.5))
            return
        if not self._blink_on:
            return
        if c.shape is CursorShape.BAR:
            p.fillRect(QRectF(cell.left(), cell.top(), max(2 / m.scale, 1), m.cell_h), colour)
        elif c.shape is CursorShape.UNDERLINE:
            p.fillRect(QRectF(cell.left(), cell.bottom() - 2, m.cell_w, 2), colour)
        else:
            p.save()
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Difference)
            p.fillRect(cell, QColor("white"))
            p.restore()

    def _message(self, p: QPainter, text: str, *, bottom: bool) -> None:
        """Client-drawn text, never the core's except a sanitized Exit reason."""
        m = self.metrics
        p.setFont(m.font(bold=True))
        width = min(len(text) + 2, max(self.cells()[0], 1)) * m.cell_w
        x = (self.width() - width) / 2
        y = self.height() - 2 * m.cell_h if bottom else (self.height() - m.cell_h) / 2
        p.fillRect(QRectF(x, y, width, m.cell_h), QColor("#303030"))
        p.setPen(QColor("#ffffff"))
        p.drawText(QPointF(x + m.cell_w, y + m.baseline), text)

    # --- cursor blink and toast ------------------------------------------------------

    def restart_blink(self) -> None:
        self._blink_on = True
        interval = QGuiApplication.styleHints().cursorFlashTime() // 2
        if interval > 0 and self.hasFocus():
            self._blink.start(interval)
        else:
            self._blink.stop()
        self._damage_cursor()

    def _toggle_blink(self) -> None:
        self._blink_on = not self._blink_on
        self._damage_cursor()

    def _damage_cursor(self) -> None:
        c = self.frame.cursor if self.frame is not None else None
        if c is not None:
            self.damage((Rect(c.row, c.col, 2 + len(self.preedit) * 2, 1),))

    def show_toast(self, text: str) -> None:
        self.toast = text
        self._toast_timer.start(TOAST_MS)
        self.update()

    def _clear_toast(self) -> None:
        self.toast = None
        self.update()

    # --- keys and input methods ----------------------------------------------------------

    def event(self, e: QEvent) -> bool:
        # Tab and Backtab are keys for the core, not focus changes.
        if e.type() == QEvent.Type.KeyPress and isinstance(e, QKeyEvent) and e.key() in (Qt.Key.Key_Tab,
                                                                                        Qt.Key.Key_Backtab):
            self.keyPressEvent(e)
            return True
        return super().event(e)

    def keyPressEvent(self, e: QKeyEvent) -> None:
        out = translate(qt_keys.press(e))
        if out is not None:
            self.send(out)
            self.restart_blink()

    def inputMethodEvent(self, e: QInputMethodEvent) -> None:
        if e.commitString():
            try:
                self.send(TextInput(e.commitString()))
            except ValueError:  # control characters or more than MAX_TEXT_INPUT: not text the core takes
                pass
        self.preedit = e.preeditString()
        self.restart_blink()
        e.accept()

    def inputMethodQuery(self, query: Qt.InputMethodQuery) -> object:
        if query == Qt.InputMethodQuery.ImEnabled:
            return True
        if query == Qt.InputMethodQuery.ImCursorRectangle:
            c = self.frame.cursor if self.frame is not None else None
            return self.rect_of(Rect(c.row, c.col, 1, 1)).toAlignedRect() if c is not None else QRect()
        if query == Qt.InputMethodQuery.ImSurroundingText:
            return ""
        if query == Qt.InputMethodQuery.ImCursorPosition:
            return 0
        return super().inputMethodQuery(query)

    def focusInEvent(self, e: QFocusEvent) -> None:
        self.restart_blink()
        super().focusInEvent(e)

    def focusOutEvent(self, e: QFocusEvent) -> None:
        self.preedit = ""
        self.restart_blink()
        super().focusOutEvent(e)

    # --- the mouse ---------------------------------------------------------------------------

    def _mouse(self, kind: MouseKind, button: int, e: QMouseEvent, clicks: int = 1) -> None:
        row, col = self.cell_at(e.position().x(), e.position().y())
        self.send(Mouse(kind, row, col, button, qt_keys.mods(e.modifiers()), clicks))

    def _clicks(self, button: int, cell: tuple[int, int], stamp: int) -> int:
        """1, 2 or 3: presses of ``button`` at ``cell`` within the
        platform's double-click interval of each other, cycling after 3."""
        last = self._last_press
        interval = QGuiApplication.styleHints().mouseDoubleClickInterval()
        if last is not None and last[0] == button and last[1] == cell and 0 <= stamp - last[2] <= interval:
            clicks = last[3] % 3 + 1
        else:
            clicks = 1
        self._last_press = (button, cell, stamp, clicks)
        return clicks

    def mousePressEvent(self, e: QMouseEvent) -> None:
        button = _BUTTONS.get(e.button())
        if button is not None:
            cell = self.cell_at(e.position().x(), e.position().y())
            last = self._last_press
            if last is not None and last[0] == button and last[2] == e.timestamp() and button in self._pressed:
                return  # Qt's double-click event for a press already sent
            self._pressed[button] = cell
            self._mouse(MouseKind.PRESS, button, e, self._clicks(button, cell, e.timestamp()))

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:
        button = _BUTTONS.get(e.button())
        if button is not None and self._pressed.pop(button, None) is not None:
            self._mouse(MouseKind.RELEASE, button, e)

    def mouseMoveEvent(self, e: QMouseEvent) -> None:
        cell = self.cell_at(e.position().x(), e.position().y())
        for button, last in list(self._pressed.items()):
            if cell != last:
                self._pressed[button] = cell
                self._mouse(MouseKind.DRAG, button, e)

    def wheelEvent(self, e: QWheelEvent) -> None:
        m = self.metrics
        pixels = e.pixelDelta()
        if not pixels.isNull():
            steps = []
            for axis, delta, size in ((0, pixels.x(), m.cell_w), (1, pixels.y(), m.cell_h)):
                self._wheel[axis] += delta
                n = int(self._wheel[axis] / size)
                self._wheel[axis] -= n * size
                steps.append(n)
            dx, dy = steps
        else:
            angle = e.angleDelta()
            dx, dy = int(angle.x() / WHEEL_STEP), int(angle.y() / WHEEL_STEP)
        row, col = self.cell_at(e.position().x(), e.position().y())
        mods = qt_keys.mods(e.modifiers())
        for n, plus, minus in ((dy, MouseKind.WHEEL_UP, MouseKind.WHEEL_DOWN),
                               (dx, MouseKind.WHEEL_LEFT, MouseKind.WHEEL_RIGHT)):
            for _ in range(min(abs(n), 32)):
                self.send(Mouse(plus if n > 0 else minus, row, col, 0, mods))
        e.accept()
