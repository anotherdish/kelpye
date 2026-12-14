"""The hand-off between the wire thread and the GUI thread
(desktop implementations/wire_thread.py). Qt-free.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from kelpye.desktop.implementations.wire_thread import Attached, Detached, Mailbox, Unavailable, WireThread
from kelpye.interfaces.runtime.command import CommandContext, command
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.client import (
    PROTOCOL_VERSION,
    AssetChunk,
    Clipboard,
    CloseRequested,
    EmbedClose,
    Exit,
    Frame,
    Hello,
)
from kelpye.interfaces.ui.embed import EmbedId
from kelpye.interfaces.ui.keymap import Key, KeyChord
from tests.helpers import InProcess, frame

HELLO = Hello(PROTOCOL_VERSION, "test", 80, 24, 8.0, 16.0)


# --- Mailbox ---------------------------------------------------------------------------


def test_a_frame_replaces_a_frame_right_before_it() -> None:
    box = Mailbox()
    box.put(frame(id=1))
    box.put(frame(id=2))
    assert [m.frame_id for m in box.take_all()] == [2]  # type: ignore[union-attr]


def test_a_frame_is_never_dropped_across_another_message() -> None:
    box = Mailbox()
    close = EmbedClose(EmbedId("e"))
    for m in (frame(id=1), close, frame(id=2)):
        box.put(m)
    assert box.take_all() == [frame(id=1), close, frame(id=2)]


def test_put_says_when_the_mailbox_stops_being_empty() -> None:
    box = Mailbox()
    assert box.put(Clipboard("a")) is True
    assert box.put(Clipboard("b")) is False
    box.take_all()
    assert box.put(Clipboard("c")) is True


def test_the_high_water_mark_counts_items_and_asset_bytes() -> None:
    box = Mailbox(max_items=3, max_bytes=10)
    box.put(AssetChunk("s", b"12345"))
    assert not box.full()
    box.put(AssetChunk("s", b"67890"))
    assert box.full()
    box.take_all()
    for _ in range(3):
        box.put(Clipboard("x"))
    assert box.full()


# --- WireThread against an in-process core ---------------------------------------------


class Gui:
    """Stands in for the GUI thread: collects everything taken from the Mailbox."""

    def __init__(self, launcher: InProcess, mailbox: Mailbox | None = None) -> None:
        self.woken = threading.Event()
        self.wire = WireThread(launcher, self.woken.set, mailbox)
        self.got: list[Any] = []
        self.wire.start()

    def until(self, pred: Callable[[list[Any]], bool], timeout: float = 10) -> None:
        deadline = time.monotonic() + timeout
        while not pred(self.got):
            assert time.monotonic() < deadline, self.got[-5:]
            if self.woken.wait(0.05):
                self.woken.clear()
                self.got.extend(self.wire.take())


def test_attaches_reads_frames_and_sends_inputs_in_order() -> None:
    keys: list[str] = []

    def init(api: UserApi) -> None:
        @command("t-record")
        def record(ctx: CommandContext) -> None:
            assert ctx.key is not None
            keys.append(ctx.key.chord.key)

        api.register_command(record)
        api.keymap.set_default("t-record")

    gui = Gui(InProcess(init))
    try:
        gui.wire.connect(HELLO, start=True)
        gui.until(lambda got: any(isinstance(m, Frame) for m in got))
        assert isinstance(gui.got[0], Attached)
        seqs = [gui.wire.send(Key(KeyChord(c), c)) for c in "abc"]
        assert seqs == [1, 2, 3]
        gui.until(lambda got: any(isinstance(m, Frame) and m.last_input_seq == 3 for m in got))
        assert keys == ["a", "b", "c"]
        gui.wire.send(CloseRequested())  # the default close-window detaches this Client
        gui.until(lambda got: isinstance(got[-1], Detached))
        assert gui.got[-2:] == [Exit("window closed"), Detached("window closed", False)]
        assert gui.wire.send(Key(KeyChord("x"), "x")) == 0  # nothing attached: dropped
    finally:
        gui.wire.stop()


def test_a_full_mailbox_stops_the_reader_but_not_the_writers() -> None:
    def init(api: UserApi) -> None:
        @command("t-flood")
        def flood(ctx: CommandContext) -> None:
            for i in range(20):
                ctx.set_clipboard(str(i))

        api.register_command(flood)
        api.keymap.set_default("t-flood")

    launcher = InProcess(init)
    gui = Gui(launcher, Mailbox(max_items=4))
    try:
        gui.wire.connect(HELLO, start=True)
        gui.until(lambda got: any(isinstance(m, Frame) for m in got))
        gui.wire.send(Key(KeyChord("a"), "a"))
        gui.woken.wait(5)
        time.sleep(0.2)
        assert gui.wire.mailbox.full()  # the reader is waiting for room
        gui.wire.send(Key(KeyChord("b"), "b"))  # still written while the reader waits
        time.sleep(0.2)
        client = launcher.core.clients.all()[0]
        assert client.handled_seq == 2
        gui.until(lambda got: [m.text for m in got if isinstance(m, Clipboard)] == [str(i) for i in range(20)] * 2)
    finally:
        gui.wire.stop()


def test_an_unreachable_core_is_reported_after_retrying() -> None:
    launcher = InProcess(lambda api: None)
    launcher.fail = True
    gui = Gui(launcher)
    try:
        start = time.monotonic()
        gui.wire.connect(HELLO, start=False, retry=True)
        gui.until(lambda got: bool(got))
        assert gui.got == [Unavailable("nothing there", launcher.log)]
        assert time.monotonic() - start >= 4
    finally:
        gui.wire.stop()
