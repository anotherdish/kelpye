"""``TerminalEngine`` on par-term-emu-core-rust (MIT).

The library parses and keeps the grid; ``vt.Splitter`` decides what reaches
it (see vt.py), and the library's own PTY, triggers, clipboard, graphics and
file transfers are never used.

The library reports colours only as RGB, so palette slots 0-15 and the
default colours are set to sentinels that the 256-colour cube and grey ramp
never produce, and mapped back to ``TermColor`` indices and None. A
truecolour SGR naming a sentinel exactly is drawn as that ANSI colour.

The library doesn't count lines that leave its capped scrollback, which
``Mark.line`` and ``scrollback`` need, so a second library terminal (the
counter) parses the same bytes and has its scrollback emptied after every
piece small enough not to overflow it: its length then is exactly the lines
that piece scrolled off.
"""

from __future__ import annotations

import logging
import re
import traceback
from collections.abc import Sequence
from typing import Any

from par_term_emu_core_rust import MouseEncoding as _LibMouseEncoding
from par_term_emu_core_rust import NormalizationForm as _NormalizationForm
from par_term_emu_core_rust import Terminal as _Library

from kelpye.implementations.core.implementations.terminal import vt
from kelpye.implementations.core.interfaces.terminal_engine import (
    EngineEvent,
    EngineFactory,
    Mark,
    Reply,
    TerminalEngine,
)
from kelpye.interfaces.hosts.host import PTY_MAX
from kelpye.interfaces.runtime.terminal import MAX_CLIPBOARD_BYTES, MAX_SCROLLBACK_BYTES, Modes, MouseMode
from kelpye.interfaces.ui.cells import cell_width
from kelpye.interfaces.ui.client import CursorShape, MouseKind
from kelpye.interfaces.ui.embed import TermColor, TermRow, TermScreen, TermSpan, TermStyle
from kelpye.interfaces.ui.keymap import Key, Mod

_log = logging.getLogger(__name__)

BYTES_PER_CELL = 40  # the library's own scrollback accounting (ScrollbackStats.memory_bytes)
COUNTER_BYTES = MAX_SCROLLBACK_BYTES  # most scrollback the counter may fill between emptyings
LINK_BYTES = 4 * 1024 * 1024  # the library frees hyperlink targets only on reset; stop adding past this

# Off the 256-colour cube (components 0, 95, 135, ...) and the grey ramp (r == g == b).
_PALETTE = tuple((1, 3, 5 + 2 * i) for i in range(16))
# The library reports foreground 7 as the default foreground and background 0 as
# the default background, so SGR asking for those is rewritten to these truecolours.
_FG7 = (1, 5, 3)
_BG0 = (1, 5, 7)
_INDEX = {rgb: i for i, rgb in enumerate(_PALETTE)} | {_FG7: 7, _BG0: 0}
# The defaults are also what OSC 10/11 colour queries answer, so they look like a dark theme.
_DEFAULT_FG = (229, 229, 228)
_DEFAULT_BG = (0, 0, 1)

_MOUSE_MODES = {"off": MouseMode.NONE, "x10": MouseMode.PRESS, "normal": MouseMode.PRESS,
                "button": MouseMode.DRAG, "any": MouseMode.ANY}  # fmt: skip
_MOUSE_ENCODINGS: dict[Any, vt.MouseEncoding] = {
    _LibMouseEncoding.Default: "x10", _LibMouseEncoding.Utf8: "utf8",
    _LibMouseEncoding.Sgr: "sgr", _LibMouseEncoding.Urxvt: "urxvt",
}  # fmt: skip
_SHAPES = {1: CursorShape.BLOCK, 2: CursorShape.BLOCK, 3: CursorShape.UNDERLINE, 4: CursorShape.UNDERLINE,
           5: CursorShape.BAR, 6: CursorShape.BAR}  # fmt: skip

# The library's key codes (kitty keyboard protocol numbering) for kelpye's named keys.
_LIB_KEYS = {
    "return": 13, "tab": 9, "escape": 27, "backspace": 127, "kp-enter": 57414,
    "insert": 57426, "delete": 57427, "left": 57428, "right": 57429, "up": 57430, "down": 57431,
    "prior": 57432, "next": 57433, "home": 57434, "end": 57435,
    "print": 57361, "pause": 57362, "menu": 57363,
    **{f"f{i}": 57375 + i for i in range(1, 25)},
}  # fmt: skip
_LIB_MODS = ((Mod.SHIFT, 1), (Mod.META, 2), (Mod.CTRL, 4), (Mod.SUPER, 8), (Mod.HYPER, 16))

_BLANK_STYLE = TermStyle()


def _check_size(cols: int, rows: int) -> None:
    if not (1 <= cols <= PTY_MAX and 1 <= rows <= PTY_MAX):
        raise ValueError(f"terminal size {cols}x{rows} isn't within 1..{PTY_MAX}")


def _library(cols: int, rows: int, scrollback: int) -> _Library:
    t = _Library(cols, rows, scrollback)
    _configure(t)
    return t


def _configure(t: _Library) -> None:
    """Off: everything that acts beyond the grid. The splitter already keeps
    these sequences away; this is the second wall."""
    t.set_allow_clipboard_read(False)
    t.set_allow_clipboard_write(False)
    t.set_allow_file_media("off")
    t.set_max_inline_images(0)
    t.set_sixel_graphics_limit(0)
    t.set_max_transfer_size(0)
    t.set_tmux_control_mode(False)
    t.set_tmux_auto_detect(False)
    t.set_answerback_string(None)
    t.set_max_osc_data_length(MAX_CLIPBOARD_BYTES)
    t.set_bold_brightening(False)
    t.set_normalization_form(_NormalizationForm.Disabled)  # text stays as the program wrote it
    t.set_default_fg(*_DEFAULT_FG)
    t.set_default_bg(*_DEFAULT_BG)
    for i, rgb in enumerate(_PALETTE):
        t.set_ansi_palette_color(i, *rgb)


_SGR_REWRITES = rb"(?<![0-9])(?:37|40|5[;:]0*[07])(?![0-9])"
_SGR_SUSPECT = re.compile(_SGR_REWRITES)
_FG7_SGR = b"38;2;%d;%d;%d" % _FG7
_BG0_SGR = b"48;2;%d;%d;%d" % _BG0


def _rewrite_sgr(body: bytes) -> bytes | None:
    """SGR parameters with foreground 7 and background 0 as their sentinels,
    or None when there are none."""
    if _SGR_SUSPECT.search(body) is None or body.strip(b"0123456789;:"):
        return None
    groups = body.split(b";")
    out: list[bytes] = []
    changed = False
    k = 0
    while k < len(groups):
        g = groups[k]
        if b":" in g:  # 38:5:7
            sub = g.split(b":")
            if len(sub) >= 3 and sub[1] == b"5" and sub[2].isdigit():
                if sub[0] == b"38" and int(sub[2]) == 7 or sub[0] == b"48" and int(sub[2]) == 0:
                    g, changed = _FG7_SGR if sub[0] == b"38" else _BG0_SGR, True
            out.append(g)
            k += 1
        elif g == b"37" or g == b"40":
            out.append(_FG7_SGR if g == b"37" else _BG0_SGR)
            changed = True
            k += 1
        elif g in (b"38", b"48") and k + 1 < len(groups) and groups[k + 1] in (b"2", b"5"):
            if groups[k + 1] == b"5" and k + 2 < len(groups) and groups[k + 2].isdigit():
                index = int(groups[k + 2])
                if g == b"38" and index == 7 or g == b"48" and index == 0:
                    out.append(_FG7_SGR if g == b"38" else _BG0_SGR)
                    changed = True
                    k += 3
                    continue
            span = 3 if groups[k + 1] == b"5" else 5
            out.extend(groups[k : k + span])
            k += span
        else:
            out.append(g)
            k += 1
    return b";".join(out) if changed else None


def _colour(rgb: tuple[int, int, int], default: tuple[int, int, int]) -> TermColor:
    if rgb == default:
        return None
    index = _INDEX.get(rgb)
    return index if index is not None else "#%02x%02x%02x" % rgb


class ParTermEngine:
    def __init__(self, cols: int, rows: int, scrollback: int) -> None:
        _check_size(cols, rows)
        if scrollback < 0:
            raise ValueError(f"negative scrollback: {scrollback}")
        self._cols, self._rows = cols, rows
        self._term = _library(cols, rows, min(scrollback, MAX_SCROLLBACK_BYTES // (cols * BYTES_PER_CELL)))
        self._counter = _library(cols, rows, PTY_MAX + 1)
        self._counter_room = self._room()
        self._splitter = vt.Splitter(_rewrite_sgr, _SGR_REWRITES)
        self._lines = 0  # lines that have scrolled off the top of the primary screen, ever
        self._shape: CursorShape | None = None
        # The last screen() made: its rows, the library's damage generation and the cursor drawn.
        self._built: list[TermRow] = []
        self._built_gen = -1
        self._built_cursor: tuple[tuple[int, int] | None, CursorShape | None] = (None, None)
        self._all_damaged = True
        self._styles: dict[tuple[Any, ...], TermStyle] = {}
        self._widths: dict[str, int] = {}

    # --- output ----------------------------------------------------------------

    def feed(self, data: bytes) -> Sequence[EngineEvent]:
        events: list[EngineEvent] = []
        try:
            for piece in self._splitter.split(data):
                if isinstance(piece, vt.Run):
                    self._run(piece, events)
                elif isinstance(piece, vt.Query):
                    self._query(piece, events)
                elif isinstance(piece, vt.MarkAt):
                    line = self._lines + self._term.cursor_position()[1]
                    events.append(Mark(piece.kind, line, piece.exit_code, piece.command))
                else:
                    events.append(piece)
            self._term.poll_events()  # the library queues events kelpye doesn't use
            self._counter.poll_events()
            self._counter.drain_responses()
        except Exception as e:  # untrusted input must never break the caller
            # The type and where, not the message: it may quote the program's output.
            _log.error("terminal engine failed on program output: %s\n%s", type(e).__name__,
                       "".join(traceback.format_tb(e.__traceback__)))
        return events

    def _run(self, run: vt.Run, events: list[EngineEvent]) -> None:
        data = run.data
        self._term.process(data)
        if self._term.has_pending_responses():
            events.append(Reply("other", bytes(self._term.drain_responses())))
        if b"\x1b]8;" in data:
            self._splitter.links = self._term.get_stats()["hyperlink_memory_bytes"] < LINK_BYTES
        self._count_within(data, self._rows * run.unbounded)

    def _count_within(self, data: bytes, extra: int) -> None:
        """Count ``data`` in pieces that can't overflow the counter. Each byte
        scrolls at most one line; ``extra`` is what unparsed sequences may add."""
        bound = (data.count(b"\n") + data.count(b"\x0b") + data.count(b"\x0c") + data.count(b"\x1bD")
                 + data.count(b"\x1bE") + len(data) // self._cols + 1 + extra)  # fmt: skip
        if bound <= self._counter_room or len(data) <= 64:
            self._count(data)
        else:
            half = len(data) // 2
            self._count_within(data[:half], extra)
            self._count_within(data[half:], extra)

    def _count(self, data: bytes) -> None:
        counter = self._counter
        counter.process(data)
        scrolled = counter.scrollback_len()
        if scrolled:
            self._lines += scrolled
            counter.process(b"\x1b[3J")

    def _query(self, query: vt.Query, events: list[EngineEvent]) -> None:
        data = query.data
        self._term.process(data)
        self._count(data)
        if data == b"\x1bc":
            _configure(self._term)
            self._shape = None
            self._splitter.links = True
        elif data.endswith(b" q"):  # DECSCUSR
            param = data[2:-2]
            self._shape = _SHAPES.get(int(param)) if param.isdigit() and len(param) < 3 else None
        reply = bytes(self._term.drain_responses())
        if reply:
            events.append(Reply(vt.reply_kind(query.kind, reply), reply))

    def resize(self, cols: int, rows: int) -> None:
        _check_size(cols, rows)
        before = self._term.scrollback_len()
        self._term.resize(cols, rows)
        self._lines = max(0, self._lines + self._term.scrollback_len() - before)  # reflow moves lines
        # The counter's screen is blank, so it reflows differently: put its cursor where ours is.
        self._counter.resize(cols, rows)
        col, row = self._term.cursor_position()
        top = self._term.scroll_region()[0] if self._term.origin_mode() else 0
        self._counter.process(b"\x1b[%d;%dH" % (row - top + 1, col + 1))
        self._counter.process(b"\x1b[3J")
        self._cols, self._rows = cols, rows
        self._counter_room = self._room()
        self._all_damaged = True

    def _room(self) -> int:
        """How many lines a piece may scroll in the counter before it is emptied."""
        return min(PTY_MAX + 1, max(self._rows + 1, COUNTER_BYTES // (self._cols * BYTES_PER_CELL)))

    # --- screen ------------------------------------------------------------------

    def _cursor(self) -> tuple[tuple[int, int] | None, CursorShape | None]:
        if not self._term.cursor_visible():
            return None, self._shape
        col, row = self._term.cursor_position()
        return (min(max(row, 0), self._rows - 1), min(max(col, 0), self._cols - 1)), self._shape

    def screen(self, previous: TermScreen | None = None) -> TermScreen:
        # Rows are rebuilt only when damaged since the last call, so a row
        # undamaged since any earlier screen is still that screen's object.
        gen = self._term.damage_generation()
        cursor = self._cursor()
        built = self._built
        if self._all_damaged or len(built) != self._rows:
            built[:] = [self._row(self._term.get_line_cells(r)) for r in range(self._rows)]
        else:
            damaged = set(self._term.dirty_rows_since(self._built_gen)) if gen != self._built_gen else set()
            if cursor != self._built_cursor:
                for at in (self._built_cursor[0], cursor[0]):
                    if at is not None:
                        damaged.add(at[0])
            for r in damaged:
                if 0 <= r < self._rows:
                    built[r] = self._row(self._term.get_line_cells(r))
        self._built_gen, self._built_cursor, self._all_damaged = gen, cursor, False
        return TermScreen(self._cols, tuple(built), cursor[0], cursor[1])

    @property
    def damaged(self) -> bool:
        return (self._all_damaged or self._term.damage_generation() != self._built_gen
                or self._cursor() != self._built_cursor)  # fmt: skip

    def _row(self, cells: Sequence[tuple[str, tuple[int, int, int], tuple[int, int, int], Any]]) -> TermRow:
        """A library row as spans exactly ``cols`` cells wide by ``ui/cells``.
        A cell whose character ``ui/cells`` measures differently from the
        library becomes U+FFFD, so the grid and its drawing agree."""
        cols = self._cols
        widths = self._widths
        spans: list[TermSpan] = []
        chars: list[str] = []
        span_cells = 0
        key: tuple[Any, ...] = ()
        n = min(len(cells), cols)
        x = k = 0
        while k < n:
            ch, fg, bg, a = cells[k]
            if a.wide_char and k + 1 < n and cells[k + 1][3].wide_char_spacer:
                w, k = 2, k + 2
            else:
                w, k = 1, k + 1
            if a.hidden or not ch:
                ch = " " * w
            elif not (len(ch) == 1 and " " <= ch < "\x7f"):
                kw = widths.get(ch)
                if kw is None:
                    kw = 0 if any(c < " " or "\x7f" <= c < "\xa0" for c in ch) else cell_width(ch)
                    if len(widths) < 65536:
                        widths[ch] = kw
                if kw != w:
                    ch = "\ufffd" + " " * (w - 1)
            cell_key = (fg, bg, a.bold, a.italic, a.underline, a.reverse, a.hyperlink_id is not None)
            if cell_key != key:
                if chars:
                    spans.append(self._span(chars, span_cells, key))
                    chars, span_cells = [], 0
                key = cell_key
            chars.append(ch)
            span_cells += w
            x += w
        if chars:
            spans.append(self._span(chars, span_cells, key))
        if x < cols:
            spans.append(TermSpan(" " * (cols - x), _BLANK_STYLE))
        return tuple(spans)

    def _span(self, chars: list[str], cells: int, key: tuple[Any, ...]) -> TermSpan:
        text = "".join(chars)
        if not text.isascii() and cell_width(text) != cells:
            # Neighbouring cells joined into one grapheme cluster (regional
            # indicators, jamo, ZWJ): keep each cell on its own.
            text = "".join(c if c.isascii() else "\ufffd" + " " * (cell_width(c) - 1) for c in chars)
        style = self._styles.get(key)
        if style is None:
            fg, bg, bold, italic, underline, reverse, link = key
            style = TermStyle(_colour(fg, _DEFAULT_FG), _colour(bg, _DEFAULT_BG), bool(bold), bool(italic),
                              bool(underline), bool(reverse), link)  # fmt: skip
            if len(self._styles) < 65536:
                self._styles[key] = style
        return TermSpan(text, style)

    def scrollback(self, first: int, last: int) -> Sequence[TermRow]:
        if first < 0 or first > last:
            raise ValueError(f"bad scrollback range [{first}, {last})")
        kept = self._term.scrollback_len()
        oldest = self._lines - kept  # Mark.line of scrollback line 0
        rows: list[TermRow] = []
        for line in range(max(first, oldest, 0), min(last, self._lines + self._rows)):
            if line < self._lines:
                cells = self._term.scrollback_line(line - oldest) or []
            else:
                cells = self._term.get_line_cells(line - self._lines)
            rows.append(self._row(cells))
        return rows

    @property
    def first_line(self) -> int:
        return self._lines - self._term.scrollback_len()

    @property
    def screen_line(self) -> int:
        return self._lines

    def text(self, *, scrollback: bool) -> str:
        lines: list[str] = list(self._term.scrollback()) if scrollback else []
        # get_line reads the primary screen even while the alternate one shows.
        lines.extend("".join(span.text for span in self._row(self._term.get_line_cells(r))) for r in range(self._rows))
        return "\n".join(line.rstrip(" ") for line in lines)

    def link_at(self, row: int, col: int) -> str | None:
        if not (0 <= row < self._rows and 0 <= col < self._cols):
            return None
        return self._term.get_hyperlink(col, row) or None

    def wrapped(self, row: int) -> bool:
        return 0 <= row < self._rows and bool(self._term.is_line_wrapped(row))

    @property
    def modes(self) -> Modes:
        t = self._term
        return Modes(
            app_cursor=t.application_cursor(),
            bracketed_paste=bool(t.bracketed_paste()),
            alt_screen=bool(t.is_alt_screen_active()),
            mouse=_MOUSE_MODES.get(t.mouse_mode(), MouseMode.NONE),
            focus_events=bool(t.focus_tracking()),
        )

    # --- input -------------------------------------------------------------------

    def encode_key(self, key: Key) -> bytes | None:
        t = self._term
        if t.keyboard_flags() or t.modify_other_keys_mode():
            return self._library_key(key)
        return vt.encode_key(key, t.application_cursor())

    def _library_key(self, key: Key) -> bytes | None:
        """Keys as the program negotiated (kitty flags or modifyOtherKeys)."""
        chord = key.chord
        if chord.is_mouse:
            return None
        if len(chord.key) == 1:
            code, codepoint = 1, ord(key.text if key.text and len(key.text) == 1 and not chord.mods else chord.key)
        elif chord.key in _LIB_KEYS:
            code, codepoint = _LIB_KEYS[chord.key], 0
        else:
            return None
        mods = sum(bit for mod, bit in _LIB_MODS if chord.mods & mod)
        return self._term.encode_key(code, mods, codepoint) or None

    def encode_text(self, text: str) -> bytes:
        return vt.encode_text(text)

    def encode_paste(self, text: str) -> bytes:
        return vt.encode_paste(text, bool(self._term.bracketed_paste()))

    def encode_mouse(self, kind: MouseKind, button: int, row: int, col: int, mods: Mod) -> bytes | None:
        if not (0 <= row < self._rows and 0 <= col < self._cols):
            return None
        mode_name = self._term.mouse_mode()
        encoding: vt.MouseEncoding = _MOUSE_ENCODINGS.get(self._term.mouse_encoding(), "x10")
        mode = _MOUSE_MODES.get(mode_name, MouseMode.NONE)
        return vt.encode_mouse(kind, button, row, col, mods, mode, encoding, x10=mode_name == "x10")


def _new(cols: int, rows: int, scrollback: int) -> TerminalEngine:
    return ParTermEngine(cols, rows, scrollback)


FACTORY: EngineFactory = _new
