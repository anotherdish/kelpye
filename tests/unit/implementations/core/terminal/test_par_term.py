"""The par-term engine and its splitter, beyond the engine contract: what the
library may see, the colour workaround, line counting and the encoders that
depend on negotiated modes."""

from __future__ import annotations

import random

import par_term_emu_core_rust as lib
import pytest

from kelpye.implementations.core.implementations.terminal import vt
from kelpye.implementations.core.implementations.terminal.par_term import FACTORY, _rewrite_sgr
from kelpye.implementations.core.interfaces.terminal_engine import Bell, Mark, Title
from kelpye.interfaces.ui.client import CursorShape, MouseKind
from kelpye.interfaces.ui.keymap import Key, Mod, parse_keys


def library_stream(chunks: list[bytes]) -> bytes:
    splitter = vt.Splitter(_rewrite_sgr)
    out = []
    for chunk in chunks:
        for piece in splitter.split(chunk):
            if isinstance(piece, (vt.Run, vt.Query)):
                out.append(piece.data)
    return b"".join(out)


_TOKENS = [b"\x1b", b"\x1b\x1b", b"\x7f", b"\x80", b"\xc3", b" ", b"$", b"(", b"[", b"]", b"P", b"_", b"^", b"X", b"0;t", b"2;t", b"52;c;aGk=", b"7;file:///x",
           b"133;A", b"1337;File=:AAAA", b"9;note", b"\x07", b"\x1b\\", b"\x18", b"\x1a", b"\x05", b"\r", b"\x00",
           b"q", b"#0;2;0;0;0", b"Gf=24;AAAA", b"(", b"c", b";", b"?", b"6n", b"\x9d", b"\xc2\x9d"]


@pytest.mark.security
@pytest.mark.parametrize("seed", range(20))
def test_the_library_never_sees_a_string_the_splitter_dropped(seed: int):
    """Whatever the bytes and however they are split, the library (here a
    permissive copy of it) never sets a title, clipboard, image, cwd or
    notification: only the splitter handles those."""
    rng = random.Random(seed)
    data = b"".join(rng.choice(_TOKENS) for _ in range(3000))
    cuts = sorted(rng.sample(range(len(data)), 50))
    chunks = [data[a:b] for a, b in zip([0, *cuts], [*cuts, len(data)], strict=True)]
    oracle = lib.Terminal(40, 10, 100)
    oracle.set_allow_clipboard_write(True)
    oracle.set_accept_osc7(True)
    oracle.process(library_stream(chunks))
    kinds = {e["type"] for e in oracle.poll_events()}
    assert oracle.title() == ""
    assert oracle.get_clipboard_from_slot() in (None, "")
    assert oracle.graphics_count() == 0
    assert not kinds & {"title_changed", "cwd_changed", "shell_integration", "graphics_added", "bell"}
    assert not oracle.drain_notifications()


@pytest.mark.security
def test_esc_esc_cannot_smuggle_an_osc_past_the_splitter():
    stream = library_stream([b"\x1b\x01\x1b]0;x\x07]0;evil\x07", b"\x1b", b"\x1b]2;y\x07"])
    oracle = lib.Terminal(20, 2, 10)
    oracle.process(stream)
    assert oracle.title() == ""


@pytest.mark.parametrize(
    ("body", "rewritten"),
    [(b"37", b"38;2;1;5;3"), (b"1;40", b"1;48;2;1;5;7"), (b"38;5;7", b"38;2;1;5;3"), (b"48;5;0", b"48;2;1;5;7"),
     (b"38:5:7", b"38;2;1;5;3"), (b"38;2;37;40;1", None), (b"38;5;37", None), (b"31", None), (b"137", None),
     (b"?37", None)],
)
def test_sgr_rewrite_only_touches_foreground_7_and_background_0(body: bytes, rewritten: bytes | None):
    assert _rewrite_sgr(body) == rewritten


def test_white_on_black_stays_ansi_through_any_spelling():
    e = FACTORY(10, 2, 0)
    e.feed(b"\x1b[37;40mA\x1b[38;5;7;48;5;0mB\x1b[38:5:7mC")
    styles = [span.style for span in e.screen().rows[0]]
    assert (styles[0].fg, styles[0].bg) == (7, 0)


def test_a_reset_keeps_ansi_colours_mapped():
    e = FACTORY(10, 2, 0)
    e.feed(b"\x1bc\x1b[31;44mA")
    style = e.screen().rows[0][0].style
    assert (style.fg, style.bg) == (1, 4)


def test_line_counting_survives_a_burst_larger_than_any_buffer():
    e = FACTORY(10, 3, 5)
    e.feed(b"x\r\n" * 100_000 + b"\x1b[5S" + b"abcdefghij" * 1000)
    events = e.feed(b"\x1b]133;A\x07")
    # 100000 newlines scroll 99998 lines; SU 5 another 3 (the screen); 10000 cells wrap 999 times.
    assert events == [Mark("A", 99_998 + 3 + 999 + 2)]
    assert e.text(scrollback=False).split("\n")[-1] == "abcdefghij"


@pytest.mark.parametrize(("cols", "rows"), [(12, 5), (4, 2), (10, 3)])
def test_marks_point_at_their_line_across_resizes(cols: int, rows: int):
    e = FACTORY(10, 3, 100)
    e.feed(b"".join(b"l%d\r\n" % i for i in range(10)))
    e.resize(cols, rows)
    events = e.feed(b"\r\n\r\n\x1b]133;A\x07$ ")
    [mark] = [m for m in events if isinstance(m, Mark)]
    assert ["".join(span.text for span in row).rstrip() for row in e.scrollback(mark.line, mark.line + 1)] == ["$"]


def test_cursor_shape_follows_decscusr():
    e = FACTORY(10, 2, 0)
    assert e.screen().cursor_shape is None
    e.feed(b"\x1b[6 q")
    assert e.screen().cursor_shape is CursorShape.BAR
    e.feed(b"\x1b[0 q")
    assert e.screen().cursor_shape is None


def test_bell_in_a_csi_rings_and_the_csi_still_applies():
    e = FACTORY(10, 2, 0)
    assert list(e.feed(b"\x1b[3\x071mX")) == [Bell()]
    assert e.screen().rows[0][0].style.fg == 1


def test_osc_ended_by_esc_is_dispatched():
    assert list(FACTORY(10, 2, 0).feed(b"\x1b]0;t\x1b[1mX")) == [Title("t")]


def key(spec: str) -> Key:
    chord = parse_keys(spec)[0]
    return Key(chord, chord.key if chord.printable else None)


@pytest.mark.parametrize(
    ("spec", "data"),
    [("M-DEL", b"\x1b\x7f"), ("M-RET", b"\x1b\r"), ("C-/", b"\x1f"), ("C-SPC", b"\x00"), ("<S-tab>", None),
     ("S-<tab>", b"\x1b[Z"), ("C-<up>", b"\x1b[1;5A"), ("<f1>", b"\x1bOP"), ("<f5>", b"\x1b[15~"),
     ("S-<f5>", b"\x1b[15;2~"), ("<delete>", b"\x1b[3~"), ("<prior>", b"\x1b[5~"), ("C-.", None)],
)
def test_legacy_keys(spec: str, data: bytes | None):
    e = FACTORY(10, 2, 0)
    if data is None and spec.startswith("<S-"):
        with pytest.raises(ValueError):
            key(spec)
        return
    assert e.encode_key(key(spec)) == data


def test_keys_follow_kitty_flags_the_program_pushed():
    e = FACTORY(10, 2, 0)
    e.feed(b"\x1b[>1u")
    assert e.encode_key(key("ESC")) == b"\x1b[27u"
    assert e.encode_key(key("s-a")) == b"\x1b[97;9u"
    e.feed(b"\x1b[<u")
    assert e.encode_key(key("ESC")) == b"\x1b"


@pytest.mark.security
def test_kitty_keyboard_pushes_are_capped():
    e = FACTORY(10, 2, 0)
    e.feed(b"\x1b[>1u" * 10_000)
    assert e._term.get_stats()["keyboard_stack_depth"] <= vt.MAX_KEYBOARD_STACK
    assert e.encode_key(key("ESC")) == b"\x1b[27u"


@pytest.mark.parametrize(
    ("modes", "kind", "data"),
    [(b"\x1b[?1000h", MouseKind.PRESS, b"\x1b[M #\""), (b"\x1b[?1000h", MouseKind.RELEASE, b"\x1b[M##\""),
     (b"\x1b[?1000h\x1b[?1015h", MouseKind.PRESS, b"\x1b[32;3;2M"), (b"\x1b[?9h", MouseKind.RELEASE, None),
     (b"\x1b[?1000h\x1b[?1006h", MouseKind.WHEEL_UP, b"\x1b[<64;3;2M")],
)
def test_mouse_encodings(modes: bytes, kind: MouseKind, data: bytes | None):
    e = FACTORY(10, 3, 0)
    e.feed(modes)
    assert e.encode_mouse(kind, 1, 1, 2, Mod.NONE) == data


@pytest.mark.security
def test_hyperlink_targets_are_capped():
    e = FACTORY(10, 2, 0)
    e.feed(b"\x1b]8;;" + b"h" * (vt.MAX_LINK_BYTES + 1) + b"\x1b\\x\x1b]8;;\x1b\\")
    assert e.link_at(0, 0) is None
    e.feed(b"\r\x1b]8;;https://ok\x07y\x1b]8;;\x07")
    assert e.link_at(0, 0) == "https://ok"


@pytest.mark.security
def test_window_ops_and_title_stack_never_reach_the_library():
    e = FACTORY(10, 2, 0)
    events = e.feed(b"\x1b[22;0t" * 1000 + b"\x1b[14t\x1b[18t\x1b[8;1;1t")
    assert events == []
    assert e._term.get_stats()["title_stack_depth"] == 0
    assert e.screen().cols == 10


@pytest.mark.security
def test_an_engine_failure_is_logged_without_the_programs_output(caplog: pytest.LogCaptureFixture) -> None:
    engine = FACTORY(20, 5, 10)

    def boom(run: vt.Run, events: list[object]) -> None:
        raise ValueError(f"failed on {run.data!r}")

    engine._run = boom  # type: ignore[attr-defined, method-assign]
    with caplog.at_level("ERROR"):
        assert list(engine.feed(b"t-program-output")) == []
    assert "ValueError" in caplog.text and "t-program-output" not in caplog.text
