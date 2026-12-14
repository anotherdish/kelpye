"""Display and text-safety rules: caret notation, visible format
characters, display units, and the output backstop (ui/client.py, ADR 0001).
Shared by the core and the wire's client side, which re-applies
``safe_output`` to what it receives.

Two places in the core apply the same rules:

- The Frame builder renders each line with ``units`` itself, so geometry
  is computed on what is drawn and unsafe characters get the ``unsafe``
  face, drawn so it always stands out from the text around it
  (``faces.StyleTable.unsafe_style``).
- ``safe_output`` runs on every ``ServerOutput`` in ``Session.output``. It
  is idempotent (everything ``render_char`` produces is printable ASCII or
  U+FFFD), so text the builder already made safe passes unchanged; it
  catches every other string.

What counts as unsafe:

- C0 controls, DEL and C1 controls become caret notation (``^[``, ``^?``;
  a C1 control is shown in its 7-bit form, ``^[`` + letter).
- Lone surrogates become U+FFFD.
- Format characters (Unicode category Cf: bidirectional overrides and
  isolates, zero-width characters, the BOM, invisible tag characters) and
  the line and paragraph separators are shown as ``<U+XXXX>``, so text
  can't display differently from what it is or hide content.

One exception, in Buffer text only: a zero-width joiner between two
pictographs (``joins_emoji``) stays, so an emoji sequence such as a family
shows as one picture. In labels, prompts, origins and file names, where it
could make two names look alike, it is shown as ``<U+200D>`` like any other
format character. The backstop allows it only in a ``Line``'s runs; the
Frame builder decides which of those are Buffer text.

Widths are those of ``kelpye.interfaces.ui.cells``: one or two Cells per
grapheme cluster of what is drawn.

The exempt fields (``Clipboard.text``, ``EmbedPost.json``) keep everything
except lone surrogates, which become U+FFFD there too: they can't be
encoded as UTF-8, so the wire couldn't carry them.
"""

from __future__ import annotations

import dataclasses
import unicodedata
from functools import lru_cache
from typing import Any, NamedTuple

from wcwidth import iter_graphemes
from wcwidth.bisearch import bisearch
from wcwidth.table_grapheme import EXTENDED_PICTOGRAPHIC, GRAPHEME_EXTEND

from kelpye.interfaces.ui.cells import cell_width, graphemes
from kelpye.interfaces.ui.client import Clipboard, EmbedPost, Line, ServerOutput

_EXEMPT: dict[type[Any], frozenset[str]] = {
    Clipboard: frozenset({"text"}),  # capped at MAX_CLIPBOARD_BYTES instead
    EmbedPost: frozenset({"json"}),  # read only by a Page's script
}
"""String fields delivered unchanged (ui/client.py). Bytes are never touched."""

ZWJ = "‍"
TAB = "\t"


@lru_cache(maxsize=4096)
def render_char(ch: str) -> tuple[str, bool]:
    """``(display text, unsafe?)`` for one code point."""
    o = ord(ch)
    if o < 0x20:
        return "^" + chr(o + 0x40), True
    if o == 0x7F:
        return "^?", True
    if 0x80 <= o < 0xA0:
        return "^[" + chr(o - 0x40), True
    if 0xD800 <= o <= 0xDFFF:
        return "�", True
    if o < 0xA0:
        return ch, False
    if unicodedata.category(ch) in ("Cf", "Zl", "Zp"):
        return f"<U+{o:04X}>", True
    return ch, False


def joins_emoji(s: str, i: int) -> bool:
    """``s[i]`` is a zero-width joiner between two pictographs (UAX #29
    rule GB11: a pictograph, any Extend characters such as VS16 or a skin
    tone, the joiner, a pictograph), so it joins them into one emoji.
    """
    if s[i] != ZWJ or i + 1 >= len(s) or not bisearch(ord(s[i + 1]), EXTENDED_PICTOGRAPHIC):
        return False
    j = i - 1
    while j >= 0 and bisearch(ord(s[j]), GRAPHEME_EXTEND):
        j -= 1
    return j >= 0 and bool(bisearch(ord(s[j]), EXTENDED_PICTOGRAPHIC))


def _scrub_surrogates(s: str) -> str:
    if s.isascii():
        return s
    if not any(0xD800 <= ord(ch) <= 0xDFFF for ch in s):
        return s
    return "".join("�" if 0xD800 <= ord(ch) <= 0xDFFF else ch for ch in s)


def sanitize(s: str, *, join_emoji: bool = False) -> str:
    """``s`` with every unsafe character replaced by its display text. With
    ``join_emoji``, a zero-width joiner between two pictographs stays.
    """
    if s.isascii() and s.isprintable():
        return s
    out = "".join(
        ch if join_emoji and ch == ZWJ and joins_emoji(s, i) else render_char(ch)[0] for i, ch in enumerate(s)
    )
    return s if out == s else out


# --- display units ----------------------------------------------------------------


class Unit(NamedTuple):
    """What one piece of a line is drawn as: a grapheme cluster, one unsafe
    character's display text, or a tab. ``start`` and ``end`` are code
    point offsets in the line. ``width`` is in Cells, and 0 for a tab,
    which reaches the next tab stop.
    """

    start: int
    end: int
    text: str
    width: int
    unsafe: bool = False


@lru_cache(maxsize=4096)
def units(line: str, join_emoji: bool) -> tuple[Unit, ...]:
    """``line`` split into what is drawn, in order. A cluster holding an
    unsafe character is split around it, so the unsafe character's display
    text is a Unit of its own. A position inside a Unit is drawn where the
    Unit starts.
    """
    out: list[Unit] = []
    i = 0
    for cluster in iter_graphemes(line):
        if cluster == TAB:
            out.append(Unit(i, i + 1, TAB, 0))
            i += 1
            continue
        safe_from = i
        for k, ch in enumerate(cluster, i):
            shown, bad = render_char(ch)
            if bad and not (join_emoji and ch == ZWJ and joins_emoji(line, k)):
                _safe_units(out, line, safe_from, k)
                out.append(Unit(k, k + 1, shown, cell_width(shown), True))
                safe_from = k + 1
        i += len(cluster)
        _safe_units(out, line, safe_from, i)
    return tuple(out)


def _safe_units(out: list[Unit], line: str, start: int, end: int) -> None:
    for cluster, width in graphemes(line[start:end]):
        out.append(Unit(start, start + len(cluster), cluster, width))
        start += len(cluster)


# --- the output backstop -----------------------------------------------------------


def _clean(value: Any, join_emoji: bool = False) -> Any:
    if isinstance(value, str):
        return sanitize(value, join_emoji=join_emoji)
    if isinstance(value, tuple):
        cleaned = tuple(_clean(v, join_emoji) for v in value)
        return value if all(a is b for a, b in zip(cleaned, value)) else cleaned
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        skip = _EXEMPT.get(type(value), frozenset())
        changes: dict[str, Any] = {}
        for f in dataclasses.fields(value):
            old = getattr(value, f.name)
            if f.name in skip:
                new = _scrub_surrogates(old)
            else:
                # A Line's runs may hold Buffer text, where emoji may join (see above).
                new = _clean(old, join_emoji or (type(value) is Line and f.name == "runs"))
            if new is not old:
                changes[f.name] = new
        return dataclasses.replace(value, **changes) if changes else value
    return value  # bytes, numbers, enums, None


def safe_output(msg: ServerOutput) -> ServerOutput:
    """Apply the text-safety rules to every string in ``msg`` except the
    documented exceptions (``Clipboard.text``, ``EmbedPost.json``, where
    only lone surrogates are replaced; bytes are never strings; a joiner
    between pictographs in a ``Line``'s runs). Returns ``msg`` itself when
    nothing changes.
    """
    return _clean(msg)  # type: ignore[no-any-return]
