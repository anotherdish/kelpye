"""``TerminalEngine`` (terminal/interfaces/engine.py): the terminal Plugin's
VT parser and screen model, whatever emulator library an implementation wraps.

Pinned here: bytes in, screen and events out, keys in, bytes out. Screens are
``TermScreen``s whose rows are exactly ``cols`` cells wide by ``ui/cells.py``,
with ANSI colours kept as indices so themes apply; damage lets the core skip
unchanged rows; everything a program asks for beyond drawing comes back as an
event, and the engine never answers on its own. Program output is untrusted,
so no input makes the engine raise, and queries that would echo
attacker-controlled state back are never reported as a harmless kind.

Every test runs against each name in ``ENGINE_NAMES``: the module
``kelpye_core_plugins.terminal.implementations.<name>`` exposes
``FACTORY: EngineFactory``. The module is imported inside each test, so a
missing implementation fails each test on its own.
"""

from __future__ import annotations

import base64
import importlib
import random
from collections.abc import Callable, Sequence

import pytest

from kelpye.implementations.core.interfaces.terminal_engine import (
    Bell,
    ClipboardRead,
    ClipboardWrite,
    Cwd,
    EngineEvent,
    EngineFactory,
    Mark,
    Reply,
    TerminalEngine,
    Title,
)
from kelpye.interfaces.hosts.host import PTY_MAX
from kelpye.interfaces.runtime.terminal import MAX_CLIPBOARD_BYTES, MouseMode
from kelpye.interfaces.ui.cells import cell_width, graphemes
from kelpye.interfaces.ui.client import MouseKind
from kelpye.interfaces.ui.embed import TermRow, TermScreen, TermStyle
from kelpye.interfaces.ui.keymap import Key, Mod, parse_keys

ENGINE_NAMES = ["par_term"]

type New = Callable[..., TerminalEngine]


def load(name: str) -> EngineFactory:
    module = importlib.import_module(f"kelpye.implementations.core.implementations.terminal.{name}")
    return module.FACTORY


@pytest.fixture(params=ENGINE_NAMES)
def new(request: pytest.FixtureRequest) -> New:
    """``new(cols=20, rows=5, scrollback=100)``: a fresh engine."""
    name: str = request.param

    def make(cols: int = 20, rows: int = 5, scrollback: int = 100) -> TerminalEngine:
        return load(name)(cols, rows, scrollback)

    return make


# --- helpers -------------------------------------------------------------------


def text_of(row: TermRow) -> str:
    return "".join(span.text for span in row)


def width_of(row: TermRow) -> int:
    return sum(cell_width(span.text) for span in row)


def lines(screen: TermScreen) -> list[str]:
    return [text_of(r).rstrip() for r in screen.rows]


def style_at(row: TermRow, col: int) -> TermStyle:
    x = 0
    for span in row:
        for _, w in graphemes(span.text):
            if x <= col < x + w:
                return span.style
            x += w
    raise IndexError(col)


def assert_well_formed(engine: TerminalEngine, cols: int, rows: int) -> TermScreen:
    s = engine.screen()
    assert s.cols == cols
    assert len(s.rows) == rows
    assert all(width_of(r) == cols for r in s.rows), [width_of(r) for r in s.rows]
    if s.cursor is not None:
        r, c = s.cursor
        assert 0 <= r < rows and 0 <= c < cols
    return s


def key(spec: str) -> Key:
    chord = parse_keys(spec)[0]
    return Key(chord, chord.key if chord.printable else None)


def replies(events: Sequence[EngineEvent]) -> list[Reply]:
    return [e for e in events if isinstance(e, Reply)]


def osc(body: str, st: str = "\x07") -> bytes:
    return f"\x1b]{body}{st}".encode()


# --- text, cursor, wrapping ----------------------------------------------------


def test_new_engine_is_blank_with_cursor_home(new: New):
    e = new(10, 3)
    s = assert_well_formed(e, 10, 3)
    assert lines(s) == ["", "", ""]
    assert s.cursor == (0, 0)


def test_plain_text_lands_on_screen_with_cursor_after_it(new: New):
    e = new(10, 3)
    e.feed(b"hello")
    s = assert_well_formed(e, 10, 3)
    assert lines(s)[0] == "hello"
    assert s.cursor == (0, 5)


def test_cr_lf_moves_to_next_line_start(new: New):
    e = new(10, 3)
    e.feed(b"ab\r\ncd")
    s = assert_well_formed(e, 10, 3)
    assert lines(s)[:2] == ["ab", "cd"]
    assert s.cursor == (1, 2)


def test_bare_lf_moves_down_without_returning(new: New):
    e = new(10, 3)
    e.feed(b"ab\ncd")
    s = assert_well_formed(e, 10, 3)
    assert lines(s)[:2] == ["ab", "  cd"]


def test_long_line_wraps(new: New):
    e = new(10, 3)
    e.feed(b"abcdefghijkl")
    s = assert_well_formed(e, 10, 3)
    assert lines(s)[:2] == ["abcdefghij", "kl"]
    assert s.cursor == (1, 2)


def test_pending_wrap_cursor_shows_at_the_last_column(new: New):
    e = new(10, 3)
    e.feed(b"abcdefghij")
    s = assert_well_formed(e, 10, 3)
    assert lines(s)[0] == "abcdefghij"
    assert s.cursor == (0, 9)
    e.feed(b"k")
    s = assert_well_formed(e, 10, 3)
    assert lines(s)[:2] == ["abcdefghij", "k"]
    assert s.cursor == (1, 1)


def test_a_line_that_ran_past_the_last_column_is_wrapped(new: New):
    e = new(10, 4)
    e.feed(b"abcdefghijklmnopqrstuvwxy")  # 25 cells: rows 0 and 1 continue onto the next
    assert [e.wrapped(r) for r in range(4)] == [True, True, False, False]


@pytest.mark.parametrize("data", [b"abc\r\ndef", b"abcdefghij\r\nk", b"abcdefghij\x1b[2;1Hk"])
def test_a_line_the_program_ended_isnt_wrapped(new: New, data: bytes):
    e = new(10, 3)
    e.feed(data)
    assert [e.wrapped(r) for r in range(3)] == [False, False, False]


@pytest.mark.parametrize("row", [-1, 3, 100])
def test_a_row_outside_the_screen_isnt_wrapped(new: New, row: int):
    e = new(10, 3)
    e.feed(b"abcdefghijklmnopqrstuvwxyz0123456789")
    assert e.wrapped(row) is False


def test_after_a_resize_a_line_that_now_fits_isnt_wrapped(new: New):
    e = new(10, 3)
    e.feed(b"abcdefghijklmno")
    assert e.wrapped(0)
    e.resize(20, 3)
    assert [e.wrapped(r) for r in range(3)] == [False, False, False]


def test_hidden_cursor_is_none(new: New):
    e = new(10, 3)
    e.feed(b"\x1b[?25l")
    assert e.screen().cursor is None
    e.feed(b"\x1b[?25h")
    assert e.screen().cursor is not None


def test_text_is_a_line_per_row_without_trailing_blanks(new: New):
    e = new(10, 3)
    e.feed(b"hi  \r\n\r\n  x")
    assert e.text(scrollback=False).split("\n") == ["hi", "", "  x"]


def test_text_has_a_line_for_every_row_even_blank_ones(new: New):
    e = new(10, 4)
    e.feed(b"top")
    assert e.text(scrollback=False).split("\n") == ["top", "", "", ""]
    assert new(10, 3).text(scrollback=False).split("\n") == ["", "", ""]


def test_wide_characters_take_two_cells(new: New):
    e = new(10, 3)
    e.feed("中文a".encode())
    s = assert_well_formed(e, 10, 3)
    assert lines(s)[0] == "中文a"
    assert s.cursor == (0, 5)


def test_wide_character_that_does_not_fit_wraps_whole(new: New):
    e = new(5, 3)
    e.feed("abcd中".encode())
    s = assert_well_formed(e, 5, 3)
    assert lines(s)[0] == "abcd"
    assert lines(s)[1] == "中"


def test_combining_marks_stay_on_their_base_cell(new: New):
    e = new(10, 3)
    e.feed("éx".encode())
    s = assert_well_formed(e, 10, 3)
    assert lines(s)[0] == "éx"
    assert s.cursor == (0, 2)


@pytest.mark.security
def test_invalid_utf8_does_not_raise(new: New):
    e = new(10, 3)
    e.feed(b"a\xff\xfeb\xc3")
    e.feed(b"\x80\xed\xa0\x80c")  # surrogate encoding
    s = assert_well_formed(e, 10, 3)
    first = lines(s)[0]
    assert first.startswith("a") and "b" in first and first.endswith("c")


# --- split input ---------------------------------------------------------------


SPLIT_INPUT = (
    b"\x1b[1;38;2;1;2;3mbold\x1b[0m "
    + "é中😀".encode()
    + b"\r\n\x1b[4;31mred\x1b[m"
    + osc("0;a title")
    + osc("133;A", "\x1b\\")
    + b"\x1b[2;3H\x1b[?2004h\x07"
)


def test_input_split_anywhere_gives_the_same_screen_and_events(new: New):
    whole = new(20, 4)
    events_whole = list(whole.feed(SPLIT_INPUT))
    pieces = new(20, 4)
    events_pieces: list[EngineEvent] = []
    for i in range(len(SPLIT_INPUT)):
        events_pieces.extend(pieces.feed(SPLIT_INPUT[i : i + 1]))
    assert pieces.screen() == whole.screen()
    assert events_pieces == events_whole
    assert pieces.modes == whole.modes
    assert_well_formed(pieces, 20, 4)


# --- SGR -----------------------------------------------------------------------


def styled(new: New, sgr: str) -> TermStyle:
    e = new(10, 2)
    e.feed(f"\x1b[{sgr}mX".encode())
    return style_at(e.screen().rows[0], 0)


@pytest.mark.parametrize(("sgr", "index"), [(f"{30 + n}", n) for n in range(8)] + [(f"{90 + n}", 8 + n) for n in range(8)])
def test_ansi_foreground_is_a_palette_index(new: New, sgr: str, index: int):
    assert styled(new, sgr).fg == index


@pytest.mark.parametrize(("sgr", "index"), [(f"{40 + n}", n) for n in range(8)] + [(f"{100 + n}", 8 + n) for n in range(8)])
def test_ansi_background_is_a_palette_index(new: New, sgr: str, index: int):
    assert styled(new, sgr).bg == index


def test_256_colour_low_indices_stay_palette_indices(new: New):
    assert styled(new, "38;5;3").fg == 3
    assert styled(new, "48;5;12").bg == 12


@pytest.mark.parametrize(
    ("sgr", "fg"),
    [("38;5;196", "#ff0000"), ("38;5;16", "#000000"), ("38;5;231", "#ffffff"), ("38;5;232", "#080808"),
     ("38;2;18;52;86", "#123456"), ("38;2;171;205;239", "#abcdef")],
)
def test_extended_foreground_is_lowercase_hex(new: New, sgr: str, fg: str):
    assert styled(new, sgr).fg == fg


def test_truecolour_background_is_lowercase_hex(new: New):
    assert styled(new, "48;2;255;0;170").bg == "#ff00aa"


def test_default_colours_are_none(new: New):
    assert styled(new, "31;42;39;49") == TermStyle()
    assert styled(new, "") == TermStyle()


def test_attributes(new: New):
    s = styled(new, "1;3;4;7")
    assert (s.bold, s.italic, s.underline, s.reverse) == (True, True, True, True)
    assert styled(new, "1;31").fg == 1


def test_reset_clears_everything(new: New):
    e = new(10, 2)
    e.feed(b"\x1b[1;3;4;7;31;42mA\x1b[0mB")
    row = e.screen().rows[0]
    assert style_at(row, 0) == TermStyle(fg=1, bg=2, bold=True, italic=True, underline=True, reverse=True)
    assert style_at(row, 1) == TermStyle()


# --- damage --------------------------------------------------------------------


def test_damage_clears_on_screen_and_sets_on_output(new: New):
    e = new(10, 3)
    e.screen()
    assert not e.damaged
    e.feed(b"x")
    assert e.damaged
    e.screen()
    assert not e.damaged


def test_unchanged_rows_are_reused(new: New):
    e = new(10, 4)
    e.feed(b"a\r\nb")
    first = e.screen()
    same = e.screen(first)
    assert all(r is p for r, p in zip(same.rows, first.rows, strict=True))
    e.feed(b"\x1b[3;1Hc")
    second = e.screen(same)
    assert lines(second)[2] == "c"
    assert second.rows[0] is same.rows[0]
    assert second.rows[3] is same.rows[3]
    assert second.rows[1] is not same.rows[1]  # the cursor left it
    assert second.rows[2] is not same.rows[2]


def test_a_cursor_move_damages_its_old_and_new_rows(new: New):
    e = new(10, 4)
    e.feed(b"a\r\nb")
    first = e.screen()
    e.feed(b"\x1b[4;3H")
    assert e.damaged
    second = e.screen(first)
    assert second.cursor == (3, 2)
    assert lines(second) == lines(first)
    assert second.rows[0] is first.rows[0]
    assert second.rows[2] is first.rows[2]
    assert second.rows[1] is not first.rows[1]
    assert second.rows[3] is not first.rows[3]


def test_resize_damages_and_changes_the_grid(new: New):
    e = new(10, 3)
    e.feed(b"hello")
    e.screen()
    e.resize(12, 4)
    assert e.damaged
    s = assert_well_formed(e, 12, 4)
    assert lines(s)[0] == "hello"


@pytest.mark.parametrize(("cols", "rows"), [(0, 3), (10, 0), (PTY_MAX + 1, 3), (10, PTY_MAX + 1), (-1, -1)])
def test_resize_out_of_range_raises(new: New, cols: int, rows: int):
    e = new(10, 3)
    with pytest.raises(ValueError):
        e.resize(cols, rows)
    assert_well_formed(e, 10, 3)


@pytest.mark.parametrize(("cols", "rows", "scrollback"), [(0, 3, 10), (10, 0, 10), (PTY_MAX + 1, 3, 10),
                                                        (10, PTY_MAX + 1, 10), (10, 3, -1)])
def test_factory_rejects_bad_sizes(cols: int, rows: int, scrollback: int):
    for name in ENGINE_NAMES:
        with pytest.raises(ValueError):
            load(name)(cols, rows, scrollback)


def test_alt_screen_switches_and_restores(new: New):
    e = new(10, 3)
    e.feed(b"main")
    assert not e.modes.alt_screen
    e.feed(b"\x1b[?1049h")
    assert e.modes.alt_screen
    assert "main" not in e.text(scrollback=False)
    e.feed(b"alt")
    assert "alt" in e.text(scrollback=False)
    e.screen()
    e.feed(b"\x1b[?1049l")
    assert e.damaged
    assert not e.modes.alt_screen
    assert lines(e.screen())[0] == "main"


# --- events --------------------------------------------------------------------


@pytest.mark.parametrize("body", ["0;hello", "2;hello"])
def test_osc_title(new: New, body: str):
    assert list(new().feed(osc(body))) == [Title("hello")]
    assert list(new().feed(osc(body, "\x1b\\"))) == [Title("hello")]


def test_bel_is_a_bell(new: New):
    e = new()
    assert list(e.feed(b"\x07")) == [Bell()]
    assert lines(e.screen())[0] == ""


def test_osc52_set_is_a_clipboard_write_of_decoded_text(new: New):
    payload = base64.b64encode("hi thére".encode()).decode()
    assert list(new().feed(osc(f"52;c;{payload}"))) == [ClipboardWrite("hi thére")]


def test_osc52_query_is_a_clipboard_read(new: New):
    assert list(new().feed(osc("52;c;?"))) == [ClipboardRead()]


def test_osc7_is_a_cwd(new: New):
    assert list(new().feed(osc("7;file://myhost/home/u/dir"))) == [Cwd("myhost", "/home/u/dir")]
    assert list(new().feed(osc("7;file:///tmp"))) == [Cwd("", "/tmp")]


def test_osc133_marks(new: New):
    e = new(20, 5)
    events = e.feed(
        osc("133;A") + b"$ " + osc("133;B") + b"ls\r\n" + osc("133;C") + b"out\r\n" + osc("133;D;3")
    )
    assert list(events) == [Mark("A", 0), Mark("B", 0), Mark("C", 1), Mark("D", 2, exit_code=3)]


def test_osc133_d_without_exit_code(new: New):
    assert list(new().feed(osc("133;D"))) == [Mark("D", 0, exit_code=None)]


def test_mark_lines_count_from_the_first_line_ever_written(new: New):
    e = new(10, 3, 100)
    e.feed(b"".join(b"l%d\r\n" % i for i in range(10)))
    events = e.feed(osc("133;A") + b"$ ")
    assert list(events) == [Mark("A", 10)]
    rows = e.scrollback(10, 11)
    assert [text_of(r).rstrip() for r in rows] == ["$"]


def test_mark_lines_keep_counting_past_dropped_scrollback(new: New):
    e = new(10, 3, 2)
    e.feed(b"".join(b"l%d\r\n" % i for i in range(20)))
    assert list(e.feed(osc("133;A"))) == [Mark("A", 20)]


def test_events_come_in_order(new: New):
    events = new().feed(osc("0;t") + b"\x07" + osc("133;A") + osc("2;u"))
    assert list(events) == [Title("t"), Bell(), Mark("A", 0), Title("u")]


def test_osc8_hyperlink(new: New):
    e = new(20, 3)
    e.feed(b"\x1b]8;;https://example.com/x\x1b\\link\x1b]8;;\x1b\\ plain")
    row = e.screen().rows[0]
    for col in range(4):
        assert e.link_at(0, col) == "https://example.com/x"
        assert style_at(row, col).link is True
    for col in (4, 5, 9, 19):
        assert e.link_at(0, col) is None
    assert style_at(row, 5).link is False
    assert e.link_at(1, 0) is None


# --- replies -------------------------------------------------------------------


def test_device_attributes_reply(new: New):
    e = new()
    got = replies(e.feed(b"\x1b[c"))
    assert len(got) == 1
    assert got[0].query == "device-attributes"
    assert got[0].data.startswith(b"\x1b[?") and got[0].data.endswith(b"c")


def test_cursor_position_reply_is_one_based(new: New):
    e = new()
    got = replies(e.feed(b"\x1b[3;5H\x1b[6n"))
    assert got == [Reply("cursor-position", b"\x1b[3;5R")]


def test_replies_are_returned_not_drawn(new: New):
    """The engine has no I/O: an answer only exists as a Reply."""
    e = new()
    e.feed(b"\x1b[c\x1b[6n\x1b[5n")
    assert lines(e.screen()) == [""] * 5
    assert e.screen().cursor == (0, 0)


@pytest.mark.security
@pytest.mark.parametrize(
    "data",
    [
        osc("2;evil; rm -rf ~") + b"\x1b[21t",  # title report echoes a program-chosen title
        b"\x1b[20t",  # icon label report
        b"\x1bP$qm\x1b\\",  # DECRQSS
        b"\x1bP$q\"p\x1b\\",
        osc("1337;File=inline=1;size=4:" + base64.b64encode(b"\x89PNG").decode()),
        b"\x1b_Ga=q,i=31,s=1,v=1,f=24;AAAA\x1b\\",  # kitty graphics query
        b"\x1b_Gi=31,s=1,v=1,a=T,f=24;AAAA\x1b\\",
    ],
)
def test_echoing_queries_are_never_reported_as_harmless(new: New, data: bytes):
    e = new()
    got = replies(e.feed(data))
    assert {r.query for r in got} <= {"other"}
    assert_well_formed(e, 20, 5)


# --- modes and encoding --------------------------------------------------------


def test_cursor_keys_follow_app_cursor_mode(new: New):
    e = new()
    assert e.encode_key(key("<up>")) == b"\x1b[A"
    e.feed(b"\x1b[?1h")
    assert e.modes.app_cursor
    assert e.encode_key(key("<up>")) == b"\x1bOA"
    e.feed(b"\x1b[?1l")
    assert e.encode_key(key("<up>")) == b"\x1b[A"


@pytest.mark.parametrize(
    ("spec", "data"),
    [("a", b"a"), ("RET", b"\r"), ("C-c", b"\x03"), ("M-x", b"\x1bx"), ("TAB", b"\t"), ("ESC", b"\x1b")],
)
def test_key_encoding(new: New, spec: str, data: bytes):
    assert new().encode_key(key(spec)) == data


@pytest.mark.parametrize("spec", ["s-a", "H-a"])
def test_keys_a_terminal_cannot_send_are_none(new: New, spec: str):
    assert new().encode_key(key(spec)) is None


def test_encode_text_is_utf8(new: New):
    assert new().encode_text("héllo 中") == "héllo 中".encode()


def test_paste_unbracketed_without_the_mode(new: New):
    e = new()
    assert not e.modes.bracketed_paste
    assert e.encode_paste("abc") == b"abc"


def test_paste_bracketed_with_the_mode(new: New):
    e = new()
    e.feed(b"\x1b[?2004h")
    assert e.modes.bracketed_paste
    assert e.encode_paste("abc") == b"\x1b[200~abc\x1b[201~"


def test_paste_newlines_become_carriage_returns(new: New):
    e = new()
    assert e.encode_paste("a\nb\n") == b"a\rb\r"
    e.feed(b"\x1b[?2004h")
    assert e.encode_paste("a\nb") == b"\x1b[200~a\rb\x1b[201~"


@pytest.mark.security
@pytest.mark.parametrize(
    ("text", "inner"),
    [("x\x1b[201~y", b"xy"), ("\x1b[201~", b""), ("\x1b[20\x1b[201~1~rm -rf ~\n", b"rm -rf ~\r"),
     ("\x1b[20\x1b[20\x1b[201~1~1~z", b"z")],
)
def test_paste_cannot_end_the_bracket_early(new: New, text: str, inner: bytes):
    e = new()
    e.feed(b"\x1b[?2004h")
    assert e.encode_paste(text) == b"\x1b[200~" + inner + b"\x1b[201~"


@pytest.mark.security
def test_paste_end_markers_are_removed_unbracketed_too(new: New):
    e = new()
    assert not e.modes.bracketed_paste
    assert e.encode_paste("x\x1b[20\x1b[201~1~y") == b"xy"


def test_focus_events_mode(new: New):
    e = new()
    assert not e.modes.focus_events
    e.feed(b"\x1b[?1004h")
    assert e.modes.focus_events


def test_no_mouse_mode_sends_nothing(new: New):
    e = new()
    assert e.modes.mouse is MouseMode.NONE
    assert e.encode_mouse(MouseKind.PRESS, 1, 2, 3, Mod.NONE) is None


def test_sgr_mouse_press_and_release(new: New):
    e = new()
    e.feed(b"\x1b[?1000h\x1b[?1006h")
    assert e.modes.mouse is MouseMode.PRESS
    assert e.encode_mouse(MouseKind.PRESS, 1, 2, 3, Mod.NONE) == b"\x1b[<0;4;3M"
    assert e.encode_mouse(MouseKind.RELEASE, 1, 2, 3, Mod.NONE) == b"\x1b[<0;4;3m"
    assert e.encode_mouse(MouseKind.DRAG, 1, 2, 3, Mod.NONE) is None


def test_sgr_mouse_drag_in_drag_mode(new: New):
    e = new()
    e.feed(b"\x1b[?1002h\x1b[?1006h")
    assert e.modes.mouse is MouseMode.DRAG
    assert e.encode_mouse(MouseKind.DRAG, 1, 0, 0, Mod.NONE) == b"\x1b[<32;1;1M"


def test_mouse_mode_off_again(new: New):
    e = new()
    e.feed(b"\x1b[?1000h\x1b[?1006h\x1b[?1000l")
    assert e.modes.mouse is MouseMode.NONE
    assert e.encode_mouse(MouseKind.PRESS, 1, 2, 3, Mod.NONE) is None


# --- scrollback ----------------------------------------------------------------


TEN_LINES = b"\r\n".join(b"l%d" % i for i in range(10))


@pytest.mark.parametrize(("first", "last"), [(-1, 3), (5, 4), (-3, -1)])
def test_scrollback_rejects_bad_ranges(new: New, first: int, last: int):
    e = new(10, 3, 100)
    e.feed(TEN_LINES)
    with pytest.raises(ValueError):
        e.scrollback(first, last)


def test_scrollback_empty_range_is_empty(new: New):
    e = new(10, 3, 100)
    e.feed(TEN_LINES)
    assert list(e.scrollback(4, 4)) == []


def test_scrolled_off_lines_are_kept(new: New):
    e = new(10, 3, 100)
    e.feed(TEN_LINES)
    assert lines(e.screen()) == ["l7", "l8", "l9"]
    assert e.text(scrollback=False).split("\n") == ["l7", "l8", "l9"]
    assert e.text(scrollback=True).split("\n") == [f"l{i}" for i in range(10)]


def test_scrollback_range_counts_from_the_first_line_and_includes_the_screen(new: New):
    e = new(10, 3, 100)
    e.feed(TEN_LINES)
    assert [text_of(r).rstrip() for r in e.scrollback(0, 3)] == ["l0", "l1", "l2"]
    assert [text_of(r).rstrip() for r in e.scrollback(8, 10)] == ["l8", "l9"]
    assert [text_of(r).rstrip() for r in e.scrollback(5, 1000)] == [f"l{i}" for i in range(5, 10)]
    assert all(width_of(r) == 10 for r in e.scrollback(0, 10))


def test_screen_line_is_where_the_screen_starts_whatever_is_kept(new: New):
    for kept in (100, 2):
        e = new(10, 3, kept)
        assert e.screen_line == 0
        e.feed(TEN_LINES)
        assert [text_of(r).rstrip() for r in e.scrollback(e.screen_line, 10)] == lines(e.screen())


def test_scrollback_is_capped_at_scrollback_lines(new: New):
    e = new(10, 3, 2)
    e.feed(TEN_LINES)
    assert e.text(scrollback=True).split("\n") == [f"l{i}" for i in range(5, 10)]
    assert [text_of(r).rstrip() for r in e.scrollback(0, 10)] == [f"l{i}" for i in range(5, 10)]
    assert list(e.scrollback(0, 5)) == []


def test_no_scrollback_when_zero_lines(new: New):
    e = new(10, 3, 0)
    e.feed(TEN_LINES)
    assert e.text(scrollback=True).split("\n") == ["l7", "l8", "l9"]


def test_alt_screen_output_does_not_enter_scrollback(new: New):
    e = new(10, 3, 100)
    e.feed(b"\x1b[?1049h" + TEN_LINES + b"\x1b[?1049l")
    assert "l0" not in e.text(scrollback=True)


# --- untrusted input -----------------------------------------------------------


_TOKENS = [b"\x1b", b"[", b"]", b"P", b"_", b"^", b";", b"?", b"\x07", b"\x1b\\", b"\x9b", b"\x9d",
           b"0", b"1", b"2", b"9", b"38", b"5", b"255", b"999999999", b"h", b"l", b"m", b"H", b"J", b"K",
           b"r", b"t", b"n", b"c", b"q", b"\r", b"\n", b"\t", b"\x08", "中".encode(), "😀".encode(),
           "é".encode(), b"\xff", b"\xc3", b"8;;http://x\x1b\\", b"52;c;", b"133;D;", b"7;file://"]


@pytest.mark.security
def test_random_bytes_never_break_the_engine(new: New):
    rng = random.Random(0x7E57)
    cols, rows = 13, 5
    e = new(cols, rows, 50)
    for i in range(200):
        if rng.random() < 0.5:
            chunk = bytes(rng.randrange(256) for _ in range(rng.randrange(1, 200)))
        else:
            chunk = b"".join(rng.choice(_TOKENS) for _ in range(rng.randrange(1, 80)))
        e.feed(chunk)
        if i % 10 == 0:
            assert_well_formed(e, cols, rows)
        if i % 50 == 25:
            cols, rows = rng.randrange(1, 30), rng.randrange(1, 10)
            e.resize(cols, rows)
    assert_well_formed(e, cols, rows)
    e.text(scrollback=True)
    for r in range(rows):
        for c in range(cols):
            e.link_at(r, c)


@pytest.mark.security
def test_huge_osc_strings_are_dropped(new: New):
    e = new()
    big = base64.b64encode(b"A" * (3 * 1024 * 1024)).decode()
    events = list(e.feed(osc(f"52;c;{big}")))
    events += e.feed(osc("0;" + "t" * (3 * 1024 * 1024)))
    events += e.feed(osc("8;;" + "h" * (3 * 1024 * 1024)) + b"x" + osc("8;;"))
    assert events == []
    assert e.link_at(0, 0) is None
    e.feed(b"\r\nok")
    assert "ok" in e.text(scrollback=False)
    assert_well_formed(e, 20, 5)


def test_osc_within_the_limit_is_reported_whole(new: New):
    text = "C" * (MAX_CLIPBOARD_BYTES // 2)
    payload = base64.b64encode(text.encode()).decode()
    assert list(new().feed(osc(f"52;c;{payload}"))) == [ClipboardWrite(text)]


@pytest.mark.security
def test_huge_osc_split_across_feeds_is_dropped(new: New):
    e = new()
    events: list[EngineEvent] = list(e.feed(b"\x1b]52;c;"))
    chunk = base64.b64encode(b"B" * 48 * 1024)
    for _ in range(64):  # 4 MiB of payload
        events += e.feed(chunk)
    events += e.feed(b"\x07ok")
    events += e.feed(osc("0;after"))
    assert events == [Title("after")]
    assert "ok" in e.text(scrollback=False)
