"""The window: one Client's lifecycle, its hand-off with the wire thread, and
what the desktop tells the core.

- Startup: the wire thread attaches with a provisional ``Hello`` (80 by 24
  Cells of the system's fixed font). The window stays hidden until the
  first Frame, then takes ``Frame.font`` and ``Frame.initial_size``, shows,
  and reports its real size with ``Resize``. If no core can be reached at
  all, ``fatal`` is emitted and the window never shows.
- Each ``Resize`` carries the window in Cells, the Cell size, the display
  scale and the desktop's appearance; one is sent whenever any of those
  changes.
- Closing asks the core (``CloseRequested``) and stays open until ``Exit``.
  Closing again ``FORCE_CLOSE_SECONDS`` later closes at once, so a hung
  core can't trap the window; so does closing while disconnected.
- ``Exit`` closes the window unless it reports a failure. A failure, or a
  connection that just ends, keeps the last Frame dimmed under a
  "disconnected" overlay while the wire thread retries; when that gives up
  the window offers to start a new core and names the core's log.
- Clipboard reads are answered with the system clipboard's text: limits on
  who may read it belong at the agent boundary. Only the
  system clipboard is used, never the primary selection. Tunnels aren't
  offered by this Client: ``TunnelListen`` is refused.
- This Client shows no Browser, so ``EmbedCapture`` is answered with
  nothing captured.
- With ``wait``, the first ``Hello`` asks for ``VisitDone``; on it the
  window records ``visit_ok`` and closes.

Profiling: spans ``client.apply``, ``client.paint`` and
``client.image.decode``, owned by ``desktop``, with numbers only. A paint
records ``kelpye.input.seq`` (the Frame's ``last_input_seq``) and
``kelpye.input.latency_us``, the age of the oldest input that Frame covers,
which joins the core's ``input`` spans on ``kelpye.client`` and
``kelpye.input.seq``.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from typing import Any

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtGui import QClipboard, QCloseEvent, QGuiApplication, QImage, QResizeEvent
from PySide6.QtWidgets import QPushButton, QVBoxLayout, QWidget

from kelpye.desktop.implementations.fonts import Metrics, metrics
from kelpye.desktop.implementations.grid import GridWidget
from kelpye.desktop.implementations.images import Decoder, Pixmaps
from kelpye.desktop.implementations.wire_thread import Attached, Detached, Unavailable, WireThread
from kelpye.desktop.interfaces.launcher import Launcher
from kelpye.desktop.interfaces.screen import Screen, new_screen
from kelpye.implementations.core.implementations.trace.otel import OtelTracer
from kelpye.interfaces.ui.client import (
    MAX_CLIPBOARD_BYTES,
    PROTOCOL_VERSION,
    ClientId,
    ClientInput,
    ClientReport,
    Clipboard,
    ClipboardRead,
    ClipboardText,
    CloseRequested,
    EmbedCapture,
    EmbedCaptured,
    Exit,
    Frame,
    Hello,
    Resize,
    TunnelListen,
    TunnelListening,
    VisitDone,
    WindowFocus,
)
from kelpye.interfaces.ui.embed import EmbedKind

FORCE_CLOSE_SECONDS = 3.0
PROVISIONAL = (80, 24)
MAX_REASON = 200
OWNER = "desktop"


class _Bridge(QObject):
    """Emitted from the wire thread; delivered on the GUI thread."""

    ready = Signal()


def dark_mode() -> bool | None:
    scheme = QGuiApplication.styleHints().colorScheme()
    if scheme == Qt.ColorScheme.Dark:
        return True
    if scheme == Qt.ColorScheme.Light:
        return False
    return None


class MainWindow(QWidget):
    fatal = Signal(str)
    """No core could be reached before the window showed; the text says why."""
    closed = Signal()
    """The window has closed for good."""

    def __init__(self, launcher: Launcher, *, visit: Sequence[str] = (), cwd: str = "", wait: bool = False,
                 tracer: OtelTracer | None = None) -> None:
        super().__init__()
        self.setWindowTitle("kelpye")
        self.launcher = launcher
        self.tracer = tracer or OtelTracer(running_owner=lambda: OWNER)
        self._screen: Screen = new_screen()
        self.client: ClientId | None = None
        self.state = "connecting"  # attached, disconnected, closing
        self._visit, self._cwd, self._wait = tuple(visit), cwd, wait
        self.visit_ok = False
        """With ``wait``: the core reported every visited file finished."""
        self._ever_attached = False
        self._shown = False
        self._last_resize: tuple[Any, ...] | None = None
        self._close_asked: float | None = None
        self._inputs: deque[tuple[int, int]] = deque(maxlen=4096)  # (seq, monotonic ns) of inputs sent

        self.grid = GridWidget(metrics("monospace", 11.0, self.devicePixelRatioF()), self._send, self)
        self.grid.on_resize = self._environment_changed
        self.grid.span = self._paint_span
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.grid)
        self.start_button = QPushButton("Start a new core", self.grid)
        self.start_button.hide()
        self.start_button.clicked.connect(self._start_new_core)
        self.pixmaps = Pixmaps()
        self.grid.pixmap = self.pixmaps.get
        self.decoder = Decoder(self)
        self.decoder.decoded.connect(self._decoded)
        self._bridge = _Bridge()
        self._bridge.ready.connect(self._drain, Qt.ConnectionType.QueuedConnection)
        self.wire = WireThread(launcher, self._bridge.ready.emit, tracer=self.tracer)
        QGuiApplication.styleHints().colorSchemeChanged.connect(self._environment_changed)

    # --- lifecycle --------------------------------------------------------------------------

    def start(self) -> None:
        self.wire.start()
        self.wire.connect(self._hello(first=True), start=True)

    def _hello(self, *, first: bool) -> Hello:
        m = self.grid.metrics
        cols, rows = self.grid.cells() if self._shown else PROVISIONAL
        return Hello(
            PROTOCOL_VERSION, "kelpye-desktop", cols, rows, m.cell_w, m.cell_h, m.scale, dark_mode(),
            frozenset({EmbedKind.IMAGE}), cwd=self._cwd if first else "", visit=self._visit if first else (),
            wait=self._wait and first,
        )

    def _attached(self, msg: Attached) -> None:
        self.client, self.state = msg.client, "attached"
        self._ever_attached = True
        self._screen = new_screen()
        self._inputs.clear()
        self._last_resize = None
        self.start_button.hide()
        self.grid.overlay = None
        self.grid.update()

    def _detached(self, msg: Detached) -> None:
        if not msg.error:
            self.state = "closing"
            self.close()
            return
        self.state = "disconnected"
        self._disconnected(f"disconnected: {msg.reason[:MAX_REASON]}; reconnecting")
        self.wire.connect(self._hello(first=False), start=False, retry=True)

    def _unavailable(self, msg: Unavailable) -> None:
        reason = msg.reason[:MAX_REASON]
        log = f" (core log: {msg.log})" if msg.log is not None else ""
        if not self._ever_attached:
            self.state = "closing"
            self.fatal.emit(f"kelpye couldn't reach a core: {reason}{log}")
            return
        self.state = "disconnected"
        self._disconnected(f"disconnected: {reason}{log or f' (core log: {self.launcher.log})'}")
        self.start_button.adjustSize()
        self.start_button.move((self.grid.width() - self.start_button.width()) // 2, self.grid.height() // 2 + 40)
        self.start_button.show()

    def _disconnected(self, text: str) -> None:
        self.grid.overlay = text
        self.grid.update()

    def _start_new_core(self) -> None:
        self.start_button.hide()
        self._disconnected("starting a core")
        self.wire.connect(self._hello(first=False), start=True)

    def closeEvent(self, e: QCloseEvent) -> None:
        now = time.monotonic()
        if self.state != "attached" or (self._close_asked is not None and now - self._close_asked >= FORCE_CLOSE_SECONDS):
            self.state = "closing"
            self.wire.stop()
            self.decoder.wait()
            e.accept()
            self.closed.emit()
            return
        e.ignore()
        if self._close_asked is None:
            self._close_asked = now
            self._send(CloseRequested())

    # --- messages from the wire ----------------------------------------------------------------

    def _drain(self) -> None:
        items = self.wire.take()
        reports: list[ClientReport] = []
        with self.tracer.span("client.apply", owner=OWNER, **{"kelpye.messages": len(items)}):
            for msg in items:
                if isinstance(msg, Attached):
                    self._attached(msg)
                elif isinstance(msg, Detached):
                    self._detached(msg)
                elif isinstance(msg, Unavailable):
                    self._unavailable(msg)
                elif isinstance(msg, Clipboard):
                    QGuiApplication.clipboard().setText(msg.text, QClipboard.Mode.Clipboard)
                elif isinstance(msg, ClipboardRead):
                    reports.append(ClipboardText(msg.request, _clipboard_text()))
                elif isinstance(msg, TunnelListen):
                    reports.append(TunnelListening(msg.tunnel, None))
                elif isinstance(msg, EmbedCapture):
                    reports.append(EmbedCaptured(msg.request, None, None))
                elif isinstance(msg, VisitDone):
                    self.visit_ok = msg.ok
                    self.close()
                elif not isinstance(msg, Exit):
                    reports.extend(self._screen.apply(msg))
        for r in reports:
            self.wire.report(r)
        for job in self._screen.take_decodes():
            self.decoder.submit(job)
        self._show_frame()

    def _show_frame(self) -> None:
        frame = self._screen.frame
        if frame is None or self.state != "attached":
            return
        moved = self.grid.frame is None or self.grid.frame.cursor != frame.cursor
        self.grid.frame = frame
        self.grid.images = self._screen.images()
        self.pixmaps.keep_only(set(self.grid.images.values()))
        damage = self._screen.take_damage()
        m = self.grid.metrics
        if (frame.font.family, frame.font.size) != (m.family, m.size):
            self._set_metrics(metrics(frame.font.family, frame.font.size, self.devicePixelRatioF()))
            damage = None
        if not self._shown:
            self._shown = True
            m = self.grid.metrics
            self.resize(round(frame.initial_size.width * m.cell_w), round(frame.initial_size.height * m.cell_h))
            self.show()
            self._environment_changed()
        if damage is None or damage.full:
            self.grid.update()
        else:
            self.grid.damage(damage.rects)
        if moved:
            self.grid.preedit = ""
            QGuiApplication.inputMethod().update(Qt.InputMethodQuery.ImCursorRectangle)

    def _set_metrics(self, m: Metrics) -> None:
        self.grid.metrics = m
        if m.substituted is not None:
            self.grid.show_toast(f"font '{m.substituted[:40]}' isn't installed; using {m.font().family()}")
        self._environment_changed()

    def _decoded(self, sha256: str, out: QImage | str) -> None:
        pixels = out.width() * out.height() if isinstance(out, QImage) else 0
        with self.tracer.span("client.image.decode", owner=OWNER, pixels=pixels):
            if isinstance(out, str):
                reports = self._screen.decoded(sha256, out)
            elif self.pixmaps.add(sha256, out):
                reports = self._screen.decoded(sha256, None)
            else:
                reports = self._screen.decoded(sha256, "image is too large to keep")
        for r in reports:
            self.wire.report(r)
        self._show_frame()

    # --- input and environment ------------------------------------------------------------------

    def _send(self, input: ClientInput) -> None:
        if self.state != "attached":
            return
        seq = self.wire.send(input)
        if seq:
            self._inputs.append((seq, time.monotonic_ns()))

    def _environment_changed(self, *_: object) -> None:
        if not self._shown:
            return
        scale = self.devicePixelRatioF()
        m = self.grid.metrics
        if scale != m.scale:
            m = metrics(m.family, m.size, scale)
            self.grid.metrics = m
            self.grid.update()
        cols, rows = self.grid.cells()
        now = (cols, rows, m.cell_w, m.cell_h, m.scale, dark_mode())
        if now != self._last_resize and self.state == "attached":
            self._last_resize = now
            self._send(Resize(*now))

    def changeEvent(self, e: QEvent) -> None:
        if e.type() == QEvent.Type.ActivationChange and self.state == "attached":
            self._send(WindowFocus(self.isActiveWindow()))
        super().changeEvent(e)

    def event(self, e: QEvent) -> bool:
        if e.type() == QEvent.Type.DevicePixelRatioChange:
            self._environment_changed()
        return super().event(e)

    def resizeEvent(self, e: QResizeEvent) -> None:
        super().resizeEvent(e)
        if self.start_button.isVisible():
            self.start_button.move((self.grid.width() - self.start_button.width()) // 2, self.grid.height() // 2 + 40)

    # --- profiling -------------------------------------------------------------------------------

    @contextmanager
    def _paint_span(self, frame: Frame | None) -> Generator[None]:
        if not self.tracer.recording or frame is None:
            yield
            return
        attrs: dict[str, Any] = {"kelpye.frame": frame.frame_id, "kelpye.input.seq": frame.last_input_seq}
        oldest = None
        while self._inputs and self._inputs[0][0] <= frame.last_input_seq:
            oldest = oldest or self._inputs[0][1]
            self._inputs.popleft()
        if oldest is not None:
            attrs["kelpye.input.latency_us"] = (time.monotonic_ns() - oldest) // 1000
        if self.client is not None:
            attrs["kelpye.client"] = str(self.client)
        with self.tracer.span("client.paint", owner=OWNER, **attrs):
            yield


def _clipboard_text() -> str | None:
    text = QGuiApplication.clipboard().text(QClipboard.Mode.Clipboard)
    if not text or len(text.encode("utf-8", "surrogatepass")) > MAX_CLIPBOARD_BYTES:
        return None
    return text

