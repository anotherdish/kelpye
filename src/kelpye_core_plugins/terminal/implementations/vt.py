"""The emulator-independent half of a ``TerminalEngine``.

``Splitter`` stands between the program and the emulator library. The
library sees only drawing: cursor movement, SGR, modes, OSC 8 hyperlinks and
the queries kelpye classifies. Every other OSC and every DCS, SOS, PM and APC
string stops here, so titles, clipboard, shell integration, images, file
transfers, tmux control mode and notifications never reach library code;
OSC strings past ``MAX_CLIPBOARD_BYTES`` are dropped unread. Recognition
follows the ECMA-48/VT500 state machine the library uses (7-bit only: the
library treats 8-bit C1 bytes as UTF-8 text), so nothing can reach the
library as a string the splitter didn't see.

Also here: key, text, paste and mouse encoding for the legacy (xterm)
protocols.
"""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal
from urllib.parse import unquote

from kelpye_core_plugins.terminal.interfaces import MAX_CLIPBOARD_BYTES
from kelpye.interfaces.ui.client import MouseKind
from kelpye.interfaces.ui.keymap import Key, Mod
from kelpye_core_plugins.terminal.interfaces.engine import (
    Bell,
    ClipboardRead,
    ClipboardWrite,
    Cwd,
    EngineEvent,
    MouseMode,
    Title,
)

type ReplyKind = Literal["device-attributes", "cursor-position", "mode", "colour", "keyboard", "other"]

MAX_HELD = 4096  # bytes of an unfinished escape sequence kept for the next feed
MAX_LINK_BYTES = 8192  # an OSC 8 target longer than this is dropped (no link)
MAX_KEYBOARD_STACK = 64  # kitty keyboard flag pushes; the library's own stack is unbounded


@dataclass(slots=True)
class Run:
    """Bytes for the library, valid UTF-8. ``unbounded`` counts sequences in it the
    splitter couldn't parse, each of which may scroll a whole screen."""

    data: bytes
    unbounded: int = 0


@dataclass(frozen=True, slots=True)
class Query:
    """A sequence fed to the library on its own: so an answer is attributed to
    it, or because it scrolls or resets. ``kind`` is what a well-formed answer
    is ("other" when none would be harmless)."""

    data: bytes
    kind: ReplyKind


@dataclass(frozen=True, slots=True)
class MarkAt:
    """OSC 133 at the cursor's line once everything before it is drawn."""

    kind: Literal["A", "B", "C", "D"]
    exit_code: int | None
    command: str | None


type Piece = Run | Query | MarkAt | EngineEvent

# --- splitting -------------------------------------------------------------------

_OSC_END = re.compile(rb"[\x07\x18\x1a\x1b]")
_STRING_END = re.compile(rb"[\x18\x1a\x1b]")  # DCS/SOS/PM/APC: BEL is data
# After ``ESC``: params, intermediates and embedded C0 (executed in place), then a final.
_CSI = re.compile(rb"\[([\x00-\x17\x19\x1c-\x3f\x7f]*)([\x40-\x7e])")
_CSI_PARTIAL = re.compile(rb"\[[\x00-\x17\x19\x1c-\x3f\x7f]*")
_C0 = re.compile(rb"[\x00-\x1f\x7f]")
_C0_DELETE = bytes(range(0x20)) + b"\x7f"

_ISOLATED_FINALS = frozenset(b"cnpqtuxywSJ")


def _byte_class(byte_values: set[int]) -> bytes:
    return b"[" + b"".join(b"\\x%02x" % v for v in sorted(byte_values)) + b"]"


# Escape sequences the library may have exactly as written, which the
# splitter skips inside the regex engine: CSI with a final that is neither
# isolated nor SGR, and ESC sequences that don't start a string, CSI or RIS.
_PLAIN_CSI = rb"\[[\x30-\x3f]*[\x20-\x2f]*" + _byte_class(set(range(0x40, 0x7F)) - _ISOLATED_FINALS - {0x6D})
# OSC 8 as the library may have it: no controls inside, a short target, ended
# by ST (whose ESC is a plain sequence; a BEL would be taken for a bell).
_PLAIN_LINK = rb"\]8;[\x20-\x3a\x3c-\x7e\x80-\xff]{0,256};[\x20-\x7e\x80-\xff]{0,%d}\x1b\\" % MAX_LINK_BYTES
_PLAIN_LINK_END = rb"\]8;[\x20-\x3a\x3c-\x7e\x80-\xff]{0,256};\x1b\\"
_PLAIN_ESC = rb"[\x20-\x2f]*" + _byte_class(set(range(0x30, 0x7F)) - set(b"[]PX^_c"))

_STATE_GROUND, _STATE_OSC, _STATE_OSC_DROP, _STATE_STRING_DROP = range(4)


class Splitter:
    """Splits program output into ``Piece``s, in order. Keeps state between
    calls, so input may be split anywhere. Never raises."""

    def __init__(self, sgr: Callable[[bytes], bytes | None] | None = None, sgr_rewrites: bytes = b"") -> None:
        """``sgr`` may rewrite an SGR's parameters for the library (None: as
        is); it is only asked about SGRs whose parameters contain a match
        for the regex ``sgr_rewrites``."""
        self._sgr = sgr
        plain_sgr = rb"\[(?![0-9;:]*?(?:" + sgr_rewrites + rb"))[0-9;:]*m" if sgr and sgr_rewrites else rb"\[[0-9;:]*m"
        # What the split loop must look at: BEL, and ESC unless it starts a plain sequence.
        plain = plain_sgr + rb"|" + _PLAIN_CSI + rb"|" + _PLAIN_ESC
        self._searches = (
            re.compile(rb"\x07|\x1b(?!" + plain + rb"|" + _PLAIN_LINK_END + rb")").search,
            re.compile(rb"\x07|\x1b(?!" + plain + rb"|" + _PLAIN_LINK + rb")").search,
        )
        self._held = b""
        self._state = _STATE_GROUND
        self._osc = bytearray()
        self._command: str | None = None  # OSC 633 E, for the next OSC 133 C
        self.keyboard_depth = 0  # kitty keyboard pushes the library holds, as far as we know
        self.links = True  # whether OSC 8 may open new hyperlinks

    def split(self, data: bytes) -> list[Piece]:
        out: list[Piece] = []
        if self._held:
            data, self._held = self._held + data, b""
        n = len(data)
        pos = self._resume_string(data, out) if self._state != _STATE_GROUND else 0
        parts: list[bytes] = []
        unbounded = 0

        def flush() -> None:
            nonlocal unbounded
            run = b"".join(parts)
            parts.clear()
            if run:
                out.append(Run(_valid_utf8(run), unbounded))
            unbounded = 0

        run_start = pos
        search = self._searches[self.links]
        while pos < n:
            m = search(data, pos)
            if m is None:
                break
            i = m.start()
            if data[i] == 0x07:
                parts.append(data[run_start:i])
                flush()
                out.append(Bell())
                pos = run_start = i + 1
                continue
            # ESC. C0 controls between it and the next byte run as if before
            # it; DEL and 8-bit bytes there are ignored, as the library does.
            j = i + 1
            while j < n and ((data[j] < 0x20 and data[j] not in (0x18, 0x1A, 0x1B)) or data[j] >= 0x7F):
                j += 1
            if j >= n:
                parts.append(data[run_start:i])
                if n - i <= MAX_HELD:
                    self._held = data[i:]
                else:  # never leave the library a dangling ESC
                    parts.append(bytes(b for b in data[i + 1 :] if b < 0x20 and b != 0x07))
                run_start = pos = n
                break
            moved = j > i + 1
            if moved:
                parts.append(data[run_start:i])
                for b in data[i + 1 : j]:
                    if b == 0x07:
                        flush()
                        out.append(Bell())
                    elif b < 0x20:
                        parts.append(bytes((b,)))
                run_start = run_end = j
            else:
                run_end = i
            c = data[j]
            if c == 0x5B:  # CSI
                csi = _CSI.match(data, j)
                if csi is None:
                    partial = _CSI_PARTIAL.match(data, j)
                    if partial is not None and partial.end() == n and n - i <= MAX_HELD:
                        parts.append(data[run_start:run_end])
                        self._held = b"\x1b" + data[j:]
                        run_start = pos = n
                        break
                    # Malformed (8-bit bytes in it): the library gets it unparsed.
                    if moved:
                        parts.append(b"\x1b")
                    unbounded += 1
                    pos = j + 1
                    continue
                body, final = csi.group(1), csi.group(2)[0]
                if _C0.search(body) is not None:
                    parts.append(data[run_start:run_end])
                    for b in body:
                        if b == 0x07:
                            flush()
                            out.append(Bell())
                        elif b < 0x20:
                            parts.append(bytes((b,)))
                    body = body.translate(None, _C0_DELETE)
                    seq = b"\x1b[" + body + bytes((final,))
                    pos = run_start = csi.end()
                    if self._isolated(body, final):
                        flush()
                        self._csi(body, final, seq, out)
                    else:
                        parts.append(self._rewrite(body, final) or seq)
                    continue
                if self._isolated(body, final):
                    parts.append(data[run_start:run_end])
                    flush()
                    self._csi(body, final, b"\x1b" + data[j : csi.end()], out)
                    pos = run_start = csi.end()
                elif (rewritten := self._rewrite(body, final)) is not None:
                    parts.append(data[run_start:run_end])
                    parts.append(rewritten)
                    pos = run_start = csi.end()
                else:
                    if moved:
                        parts.append(b"\x1b")
                    pos = csi.end()
                continue
            if c == 0x5D:  # OSC
                parts.append(data[run_start:run_end])
                parts.append(b"\x18")  # what the ESC would do: end any sequence the library is in
                end = _OSC_END.search(data, j + 1)
                if end is None:
                    if n - (j + 1) > MAX_CLIPBOARD_BYTES:
                        self._state = _STATE_OSC_DROP
                    else:
                        self._state = _STATE_OSC
                        self._osc = bytearray(data[j + 1 :])
                    run_start = pos = n
                    break
                t = end.start()
                if data[t] in (0x07, 0x1B) and t - (j + 1) <= MAX_CLIPBOARD_BYTES:
                    self._osc_dispatch(data[j + 1 : t], parts, out, flush)
                pos = run_start = t if data[t] == 0x1B else t + 1
                continue
            if c in b"PX^_":  # DCS, SOS, PM, APC: dropped
                parts.append(data[run_start:run_end])
                parts.append(b"\x18")
                end = _STRING_END.search(data, j + 1)
                if end is None:
                    self._state = _STATE_STRING_DROP
                    run_start = pos = n
                    break
                t = end.start()
                pos = run_start = t if data[t] == 0x1B else t + 1
                continue
            if c == 0x63:  # RIS: also clears scrollback and keyboard modes
                parts.append(data[run_start:run_end])
                flush()
                out.append(Query(b"\x1bc", "other"))
                self.keyboard_depth = 0
                pos = run_start = j + 1
                continue
            if c in (0x18, 0x1A, 0x1B):  # ESC ESC is ESC; ESC CAN cancels: drop the first ESC
                if not moved:
                    parts.append(data[run_start:i])
                    run_start = j
            elif moved:
                parts.append(b"\x1b")
            pos = j
        if run_start < n:
            end = n - _utf8_tail(data, run_start)
            parts.append(data[run_start:end])
            if end < n:  # a character the next feed finishes
                self._held = data[end:]
        flush()
        return out

    def _resume_string(self, data: bytes, out: list[Piece]) -> int:
        """Continue an OSC or string from the last feed; where ground resumes."""
        state = self._state
        end = (_STRING_END if state == _STATE_STRING_DROP else _OSC_END).search(data)
        if end is None:
            if state == _STATE_OSC:
                self._osc += data
                if len(self._osc) > MAX_CLIPBOARD_BYTES:
                    self._osc = bytearray()
                    self._state = _STATE_OSC_DROP
            return len(data)
        t = end.start()
        if state == _STATE_OSC:
            body = bytes(self._osc) + data[:t]
            self._osc = bytearray()
            if data[t] in (0x07, 0x1B) and len(body) <= MAX_CLIPBOARD_BYTES:
                parts: list[bytes] = []

                def flush() -> None:
                    run = b"".join(parts)
                    parts.clear()
                    if run:
                        out.append(Run(_valid_utf8(run)))

                self._osc_dispatch(body, parts, out, flush)
                flush()
        self._state = _STATE_GROUND
        return t if data[t] == 0x1B else t + 1

    def _rewrite(self, body: bytes, final: int) -> bytes | None:
        if final != 0x6D or self._sgr is None:
            return None
        params = self._sgr(body)
        return None if params is None else b"\x1b[" + params + b"m"

    @staticmethod
    def _isolated(body: bytes, final: int) -> bool:
        return final in _ISOLATED_FINALS or (final == 0x6D and body[:1] == b"?")  # XTQMODKEYS

    def _csi(self, body: bytes, final: int, seq: bytes, out: list[Piece]) -> None:
        if final == 0x74:  # XTWINOPS: window changes, reports and the title stack
            return
        if final == 0x75 and body[:1] in (b">", b"<", b"="):
            seq = self._keyboard_stack(body, seq)
        out.append(Query(seq, classify(body, final)))

    def _keyboard_stack(self, body: bytes, seq: bytes) -> bytes:
        """Kitty keyboard pushes: the library's stack has no limit, so past
        ``MAX_KEYBOARD_STACK`` a push only sets the flags."""
        if body[:1] == b">":
            if self.keyboard_depth >= MAX_KEYBOARD_STACK:
                return b"\x1b[=" + (body[1:].split(b";")[0] or b"0") + b";1u"
            self.keyboard_depth += 1
        elif body[:1] == b"<":
            count = body[1:]
            self.keyboard_depth = max(0, self.keyboard_depth - (int(count) if count.isdigit() and len(count) < 6 else 1))
        return seq

    def _osc_dispatch(self, body: bytes, parts: list[bytes], out: list[Piece], flush: Callable[[], None]) -> None:
        if _C0.search(body) is not None:
            body = body.translate(None, _C0_DELETE)
        cmd, _, rest = body.partition(b";")
        event: Piece | None = None
        if cmd in (b"0", b"2"):
            event = Title(rest.decode("utf-8", "replace"))
        elif cmd == b"8":
            params, sep, target = rest.partition(b";")
            if sep and len(target) <= MAX_LINK_BYTES and len(params) <= 256 and (self.links or not target):
                parts.append(b"\x1b]8;" + params + b";" + target + b"\x1b\\")
            return
        elif cmd == b"52":
            event = _clipboard(rest)
        elif cmd == b"7":
            event = _cwd(rest)
        elif cmd == b"133":
            kind = rest[:1].decode("ascii", "replace")
            if kind in ("A", "B", "C", "D") and rest[1:2] in (b"", b";"):
                args = rest[2:].split(b";")
                exit_code = None
                if kind == "D" and re.fullmatch(rb"-?[0-9]{1,9}", args[0]):
                    exit_code = int(args[0])
                command = None
                if kind == "C":
                    command, self._command = self._command, None
                event = MarkAt(kind, exit_code, command)
        elif cmd == b"633":
            if rest[:2] == b"E;":
                self._command = _unescape_633(rest[2:].split(b";")[0].decode("utf-8", "replace"))
            return
        elif cmd in (b"4", b"10", b"11", b"12") and _colour_query(cmd, rest):
            event = Query(b"\x1b]" + body + b"\x1b\\", "colour")
        if event is not None:
            flush()
            out.append(event)


def _valid_utf8(data: bytes) -> bytes:
    """``data`` with invalid UTF-8 as U+FFFD, so the library decodes it the
    same however the output was split into feeds."""
    return data if data.isascii() else data.decode("utf-8", "replace").encode()


def _utf8_tail(data: bytes, start: int) -> int:
    """How many bytes at the end of ``data[start:]`` begin a UTF-8 character
    that isn't finished yet."""
    n = len(data)
    for back in range(1, min(4, n - start + 1)):
        b = data[n - back]
        if b < 0x80:
            return 0
        if b >= 0xC0:
            need = 2 if b < 0xE0 else 3 if b < 0xF0 else 4
            return back if 0xC2 <= b <= 0xF4 and back < need else 0
    return 0


def _clipboard(rest: bytes) -> EngineEvent | None:
    _, sep, data = rest.partition(b";")
    if not sep:
        return None
    if data == b"?":
        return ClipboardRead()
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        return None
    return ClipboardWrite(raw.decode("utf-8", "replace"))


def _cwd(rest: bytes) -> Cwd | None:
    url = rest.decode("utf-8", "replace")
    if not url.startswith("file://"):
        return None
    host, slash, path = url[7:].partition("/")
    if not slash:
        return None
    return Cwd(host, unquote("/" + path))


_ESCAPE_633 = re.compile(r"\\(\\|x([0-9a-fA-F]{2}))")


def _unescape_633(text: str) -> str:
    return _ESCAPE_633.sub(lambda m: "\\" if m.group(2) is None else chr(int(m.group(2), 16)), text)


def _colour_query(cmd: bytes, rest: bytes) -> bool:
    args = rest.split(b";")
    if cmd == b"4":
        return len(args) % 2 == 0 and all(
            (a.isdigit() and len(a) <= 3) if k % 2 == 0 else a == b"?" for k, a in enumerate(args)
        )
    return all(a == b"?" for a in args)


# --- replies ---------------------------------------------------------------------

_REPLY_FORMATS: dict[ReplyKind, re.Pattern[bytes]] = {
    "device-attributes": re.compile(rb"(?:\x1b\[[?>]?[0-9;]*c|\x1b\[[03]n)+"),
    "cursor-position": re.compile(rb"(?:\x1b\[\??[0-9;]*R)+"),
    "mode": re.compile(rb"(?:\x1b\[\??[0-9;]*\$y)+"),
    "keyboard": re.compile(rb"(?:\x1b\[\?[0-9;]*u|\x1b\[>[0-9;]*m)+"),
    "colour": re.compile(rb"(?:\x1b\][0-9;]*;rgb:[0-9a-fA-F/]*(?:\x1b\\|\x07))+"),
}


def classify(body: bytes, final: int) -> ReplyKind:
    """What a well-formed answer to ``CSI body final`` is."""
    inter = body.lstrip(b"0123456789:;<=>?")
    params = body[: len(body) - len(inter)]
    if final == 0x63 and not inter:  # c: DA1, DA2, DA3
        return "device-attributes"
    if final == 0x6E and not inter:  # n: DSR
        if params in (b"6", b"?6"):
            return "cursor-position"
        if params == b"5":
            return "device-attributes"
    if final == 0x70 and inter == b"$":  # DECRQM
        return "mode"
    if final == 0x75 and params == b"?" or final == 0x6D and params[:1] == b"?":  # kitty flags, XTQMODKEYS
        return "keyboard"
    return "other"


def reply_kind(kind: ReplyKind, data: bytes) -> ReplyKind:
    """``kind`` if ``data`` is exactly what such a reply looks like, else "other"."""
    pattern = _REPLY_FORMATS.get(kind)
    return kind if pattern is not None and pattern.fullmatch(data) else "other"


# --- input encoding --------------------------------------------------------------

_CURSOR_KEYS = {"up": "A", "down": "B", "right": "C", "left": "D", "home": "H", "end": "F"}
_SS3_KEYS = {"f1": "P", "f2": "Q", "f3": "R", "f4": "S"}
_TILDE_KEYS = {
    "insert": 2, "delete": 3, "prior": 5, "next": 6,
    "f5": 15, "f6": 17, "f7": 18, "f8": 19, "f9": 20, "f10": 21, "f11": 23, "f12": 24,
    "f13": 25, "f14": 26, "f15": 28, "f16": 29, "f17": 31, "f18": 32, "f19": 33, "f20": 34,
}  # fmt: skip
_CTRL_SYMBOLS = {
    "@": 0, " ": 0, "2": 0, "[": 0x1B, "3": 0x1B, "\\": 0x1C, "4": 0x1C, "]": 0x1D, "5": 0x1D,
    "^": 0x1E, "6": 0x1E, "~": 0x1E, "_": 0x1F, "7": 0x1F, "/": 0x1F, "?": 0x7F, "8": 0x7F,
}  # fmt: skip


def encode_key(key: Key, app_cursor: bool) -> bytes | None:
    """A key in the legacy xterm encoding (no modifyOtherKeys, no kitty
    flags): Meta as an ESC prefix, modified cursor and function keys as
    ``CSI 1;m X``/``CSI n;m ~``. None for Super, Hyper and chords these
    encodings have no bytes for (``C-.``)."""
    chord = key.chord
    mods = chord.mods
    if mods & (Mod.SUPER | Mod.HYPER) or chord.is_mouse:
        return None
    meta = b"\x1b" if mods & Mod.META else b""
    name = chord.key
    if len(name) == 1:
        if mods & Mod.CTRL:
            code = ord(name.lower()) - 96 if "a" <= name.lower() <= "z" else _CTRL_SYMBOLS.get(name)
            return None if code is None else meta + bytes((code,))
        return meta + encode_text(key.text if key.text and not mods else name)
    xmod = 1 + (1 if mods & Mod.SHIFT else 0) + (2 if mods & Mod.META else 0) + (4 if mods & Mod.CTRL else 0)
    if name in _CURSOR_KEYS or name in _SS3_KEYS:
        final = _CURSOR_KEYS.get(name) or _SS3_KEYS[name]
        if xmod > 1:
            return f"\x1b[1;{xmod}{final}".encode()
        ss3 = name in _SS3_KEYS or app_cursor
        return (b"\x1bO" if ss3 else b"\x1b[") + final.encode()
    if name in _TILDE_KEYS:
        number = _TILDE_KEYS[name]
        return (f"\x1b[{number};{xmod}~" if xmod > 1 else f"\x1b[{number}~").encode()
    if name in ("return", "kp-enter"):
        return meta + b"\r"
    if name == "tab":
        return meta + (b"\x1b[Z" if mods & Mod.SHIFT else b"\t")
    if name == "backspace":
        return meta + (b"\x08" if mods & Mod.CTRL else b"\x7f")
    if name == "escape":
        return meta + b"\x1b"
    return None


def encode_text(text: str) -> bytes:
    return text.encode("utf-8", "replace")


PASTE_START = "\x1b[200~"
PASTE_END = "\x1b[201~"


def encode_paste(text: str, bracketed: bool) -> bytes:
    text = text.replace("\r\n", "\r").replace("\n", "\r")
    while PASTE_END in text:
        text = text.replace(PASTE_END, "")
    if bracketed:
        text = PASTE_START + text + PASTE_END
    return encode_text(text)


type MouseEncoding = Literal["x10", "utf8", "sgr", "urxvt"]

_WHEEL = {MouseKind.WHEEL_UP: 64, MouseKind.WHEEL_DOWN: 65, MouseKind.WHEEL_LEFT: 66, MouseKind.WHEEL_RIGHT: 67}


def encode_mouse(
    kind: MouseKind, button: int, row: int, col: int, mods: Mod,
    mode: MouseMode, encoding: MouseEncoding, x10: bool,
) -> bytes | None:  # fmt: skip
    """xterm mouse reporting: ``mode`` decides what is reported, ``encoding``
    how. ``x10`` (mode 9) reports presses only, without modifiers."""
    if mode is MouseMode.NONE or row < 0 or col < 0:
        return None
    if kind is MouseKind.DRAG and mode not in (MouseMode.DRAG, MouseMode.ANY):
        return None
    if kind is MouseKind.RELEASE and x10:
        return None
    if kind in _WHEEL:
        code = _WHEEL[kind]
    elif button in (1, 2, 3):
        code = button - 1
    else:
        return None
    release = kind is MouseKind.RELEASE
    if release and encoding != "sgr":
        code = 3
    if kind is MouseKind.DRAG:
        code += 32
    if not x10:
        code += (4 if mods & Mod.SHIFT else 0) + (8 if mods & Mod.META else 0) + (16 if mods & Mod.CTRL else 0)
    x, y = col + 1, row + 1
    if encoding == "sgr":
        return f"\x1b[<{code};{x};{y}{'m' if release else 'M'}".encode()
    if encoding == "urxvt":
        return f"\x1b[{code + 32};{x};{y}M".encode()
    if encoding == "utf8":
        if max(x, y) + 32 > 0x7FF:
            return None
        return b"\x1b[M" + "".join(chr(32 + v) for v in (code, x, y)).encode()
    if max(x, y) + 32 > 0xFF:
        return None
    return b"\x1b[M" + bytes((32 + code, 32 + x, 32 + y))
