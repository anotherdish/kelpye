"""The window's lifecycle against an in-process core (desktop implementations/window.py)."""

from __future__ import annotations

from kelpye.interfaces.ui.keymap import KeyBind

from collections.abc import Callable, Iterator

import pytest
from PySide6.QtGui import QClipboard, QGuiApplication
from pytestqt.qtbot import QtBot

from kelpye.desktop.implementations import wire_thread
from kelpye.desktop.implementations.window import MainWindow
from kelpye.interfaces.runtime.command import CommandContext, command
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.client import Resize
from kelpye.interfaces.ui.decoration import EmbedBlock
from kelpye.interfaces.ui.embed import Image
from tests.helpers import InProcess, png

WAIT = 10_000


@pytest.fixture
def make(qtbot: QtBot) -> Iterator[Callable[..., tuple[MainWindow, InProcess]]]:
    windows: list[MainWindow] = []

    def make(init: Callable[[UserApi], None] = lambda api: None, **kw: object) -> tuple[MainWindow, InProcess]:
        launcher = InProcess(init)
        w = MainWindow(launcher, **kw)  # type: ignore[arg-type]
        qtbot.addWidget(w)
        windows.append(w)
        return w, launcher

    yield make
    for w in windows:
        w.wire.stop()


def shown(qtbot: QtBot, w: MainWindow) -> None:
    w.start()
    qtbot.waitUntil(lambda: w.isVisible() and w.grid.frame is not None, timeout=WAIT)


def test_shows_on_the_first_frame_at_the_initial_size_then_reports_its_size(make, qtbot: QtBot) -> None:  # type: ignore[no-untyped-def]
    w, launcher = make()
    assert not w.isVisible()
    shown(qtbot, w)
    m = w.grid.metrics
    assert w.grid.cells() == (100, 36)  # core_settings.INITIAL_SIZE
    hello = launcher.attached[0]
    assert (hello.width, hello.height) == (80, 24)
    client = launcher.core.clients.all()[0]
    qtbot.waitUntil(lambda: client.size == (100, 36), timeout=WAIT)
    assert w._last_resize is not None and w._last_resize[:4] == (100, 36, m.cell_w, m.cell_h)


def test_visit_and_cwd_go_in_the_first_hello_only(make, qtbot: QtBot, tmp_path) -> None:  # type: ignore[no-untyped-def]
    (tmp_path / "a.txt").write_text("hello")
    w, launcher = make(visit=["a.txt"], cwd=str(tmp_path))
    shown(qtbot, w)
    assert launcher.attached[0].visit == ("a.txt",) and launcher.attached[0].cwd == str(tmp_path)
    qtbot.waitUntil(lambda: any("hello" in "".join(r.text for r in line.runs)
                                for v in w.grid.frame.views for line in v.lines), timeout=WAIT)
    assert w._hello(first=False).visit == ()


def test_wait_asks_in_the_first_hello_and_visit_done_closes_the_window(make, qtbot: QtBot, tmp_path) -> None:  # type: ignore[no-untyped-def]
    (tmp_path / "msg.txt").write_text("")
    w, launcher = make(visit=["msg.txt"], cwd=str(tmp_path), wait=True)
    shown(qtbot, w)
    assert launcher.attached[0].wait and not w._hello(first=False).wait
    core = launcher.core
    qtbot.waitUntil(lambda: any(b.name == "msg.txt" and core.visits.waiting(b) for b in core.buffers.all()),
                    timeout=WAIT)
    buffer = next(b for b in core.buffers.all() if b.name == "msg.txt")
    w.wire._call(lambda: core.visits.finish(buffer, True))  # as visit-done does, in the core's loop
    qtbot.waitUntil(lambda: not w.isVisible(), timeout=WAIT)
    assert w.visit_ok


def test_closing_asks_the_core_and_closes_on_exit(make, qtbot: QtBot) -> None:  # type: ignore[no-untyped-def]
    w, _ = make()
    shown(qtbot, w)
    w.close()
    qtbot.waitUntil(lambda: not w.isVisible(), timeout=WAIT)
    assert w.state == "closing"


def test_clipboard_writes_and_reads_use_the_system_clipboard(make, qtbot: QtBot) -> None:  # type: ignore[no-untyped-def]
    got: list[str | None] = []

    def init(api: UserApi) -> None:
        @command("t-copy")
        async def copy(ctx: CommandContext) -> None:
            ctx.set_clipboard("from the core")
            got.append(await ctx.read_clipboard())

        api.register_command(copy)
        api.keymap.bind(KeyBind("a", "t-copy"))

    w, _ = make(init)
    shown(qtbot, w)
    QGuiApplication.clipboard().setText("old", QClipboard.Mode.Clipboard)
    qtbot.keyClick(w.grid, "a")
    qtbot.waitUntil(lambda: bool(got), timeout=WAIT)
    assert QGuiApplication.clipboard().text(QClipboard.Mode.Clipboard) == "from the core"
    assert got == ["from the core"]


def test_an_image_embed_is_decoded_and_painted(make, qtbot: QtBot) -> None:  # type: ignore[no-untyped-def]
    def init(api: UserApi) -> None:
        @command("t-image")
        def show_image(ctx: CommandContext) -> None:
            b = api.buffers.create("img", text="x\n" * 10)
            ctx.view.show(b)
            e = api.embed(Image(png(8, 8), "image/png", "a red square"))
            api.decoration_layer(b, "plots").replace([EmbedBlock(0, e.id, 3)], version=b.version)

        api.register_command(show_image)
        api.keymap.bind(KeyBind("a", "t-image"))

    w, _ = make(init)
    shown(qtbot, w)
    qtbot.keyClick(w.grid, "a")
    qtbot.waitUntil(lambda: bool(w.grid.images) and w.pixmaps.get(next(iter(w.grid.images.values()))) is not None,
                    timeout=WAIT)
    placement = w.grid.frame.views[0].embeds[0]
    r = w.grid.rect_of(placement.area)
    img = w.grid.grab().toImage()
    c = img.pixelColor(int(r.left() + 2), int(r.top() + 2))
    assert (c.red(), c.green(), c.blue()) == (255, 0, 0)


def test_a_lost_core_dims_the_window_then_offers_a_new_one(make, qtbot: QtBot, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(wire_thread, "RETRY_SECONDS", 0.6)
    monkeypatch.setattr(wire_thread, "RETRY_EVERY", 0.2)
    w, launcher = make()
    shown(qtbot, w)
    launcher.fail = True
    launcher.drop()
    qtbot.waitUntil(lambda: w.state == "disconnected", timeout=WAIT)
    assert "connection reset" in (w.grid.overlay or "")
    qtbot.waitUntil(lambda: w.start_button.isVisible(), timeout=WAIT)
    assert str(launcher.log) in (w.grid.overlay or "")
    w.close()  # closing while disconnected closes at once
    assert not w.isVisible()


def test_no_core_at_all_is_fatal(make, qtbot: QtBot) -> None:  # type: ignore[no-untyped-def]
    w, launcher = make()
    launcher.fail = True
    with qtbot.waitSignal(w.fatal, timeout=WAIT) as sig:
        w.start()
    assert sig.args is not None and "nothing there" in sig.args[0] and not w.isVisible()


def test_resize_is_sent_only_when_something_changed(make, qtbot: QtBot) -> None:  # type: ignore[no-untyped-def]
    w, _ = make()
    shown(qtbot, w)
    sent: list[object] = []
    w.wire.send = lambda input: sent.append(input) or 1  # type: ignore[method-assign]
    w._environment_changed()
    assert sent == []
    m = w.grid.metrics
    w.resize(round(90 * m.cell_w), round(30 * m.cell_h))
    qtbot.waitUntil(lambda: bool(sent), timeout=WAIT)
    assert isinstance(sent[-1], Resize) and (sent[-1].width, sent[-1].height) == (90, 30)


def test_a_capture_is_answered_with_nothing_captured(make, qtbot: QtBot, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from kelpye.interfaces.ui.client import EmbedCapture, EmbedCaptured
    from kelpye.interfaces.ui.embed import EmbedId
    from kelpye.interfaces.ui.view import ViewId

    w, _ = make()
    sent: list[object] = []
    monkeypatch.setattr(w.wire, "take", lambda: [EmbedCapture(7, EmbedId("e"), ViewId("v"))])
    monkeypatch.setattr(w.wire, "report", sent.append)
    w._drain()
    assert sent == [EmbedCaptured(7, None, None)]
