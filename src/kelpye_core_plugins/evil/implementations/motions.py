"""vim motions, operator ranges and visual Selections as functions of Text.

Positions stay between characters. In normal and visual state a
vim cursor *names* the character after its position. Operator range
normalisation follows vim's documented rules (``:help exclusive``,
``:help exclusive-linewise``, ``cw``), as codemirror-vim (MIT) implements
them.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from kelpye_core_plugins.editing.interfaces import CannotMove, Editing, TextObject, Unit
from kelpye_core_plugins.evil.interfaces import MotionKind
from kelpye.interfaces.text.selection import Selection
from kelpye.interfaces.text.text import Position, Range, Text

EXCL, INCL, LINE = MotionKind.EXCLUSIVE, MotionKind.INCLUSIVE, MotionKind.LINEWISE


@dataclass(frozen=True, slots=True)
class Motion:
    kind: MotionKind
    jump: bool = False  # adds to the jump list
    needs_char: bool = False


MOTIONS: dict[str, Motion] = {
    "left": Motion(EXCL), "right": Motion(EXCL), "down": Motion(LINE), "up": Motion(LINE),
    "line-down": Motion(LINE), "line-up": Motion(LINE), "row-start": Motion(EXCL), "row-end": Motion(INCL),
    "word": Motion(EXCL), "big-word": Motion(EXCL), "back-word": Motion(EXCL), "back-big-word": Motion(EXCL),
    "word-end": Motion(INCL), "big-word-end": Motion(INCL),
    "back-word-end": Motion(INCL), "back-big-word-end": Motion(INCL),
    "line-start": Motion(EXCL), "line-indent": Motion(EXCL), "line-end": Motion(INCL),
    "last-non-blank": Motion(INCL),
    "next-line-indent": Motion(LINE), "prev-line-indent": Motion(LINE), "line-indent-count": Motion(LINE),
    "buffer-start": Motion(LINE, jump=True), "buffer-end": Motion(LINE, jump=True),
    "paragraph": Motion(EXCL, jump=True), "back-paragraph": Motion(EXCL, jump=True),
    "sentence": Motion(EXCL, jump=True), "back-sentence": Motion(EXCL, jump=True),
    "bracket": Motion(INCL, jump=True),
    "find": Motion(INCL, needs_char=True), "till": Motion(INCL, needs_char=True),
    "back-find": Motion(EXCL, needs_char=True), "back-till": Motion(EXCL, needs_char=True),
    "repeat-find": Motion(INCL), "reverse-find": Motion(INCL),
    "view-top": Motion(LINE, jump=True), "view-middle": Motion(LINE, jump=True),
    "view-bottom": Motion(LINE, jump=True),
    "column": Motion(EXCL),
    "mark": Motion(EXCL, jump=True, needs_char=True), "mark-line": Motion(LINE, jump=True, needs_char=True),
    "search-next": Motion(EXCL, jump=True), "search-prev": Motion(EXCL, jump=True),
    "search-word": Motion(EXCL, jump=True), "back-search-word": Motion(EXCL, jump=True),
    "search-word-part": Motion(EXCL, jump=True), "back-search-word-part": Motion(EXCL, jump=True),
    "half-page-down": Motion(LINE), "half-page-up": Motion(LINE),
    "page-down": Motion(LINE), "page-up": Motion(LINE),
}

FIND_MOTIONS = {"find": (1, False), "till": (1, True), "back-find": (-1, False), "back-till": (-1, True)}

OBJECTS: dict[str, TextObject] = {
    "word": TextObject.WORD, "big-word": TextObject.BIG_WORD, "sentence": TextObject.SENTENCE,
    "paragraph": TextObject.PARAGRAPH, "quote": TextObject.QUOTE, "bracket": TextObject.BRACKET,
    "line": TextObject.LINE, "buffer": TextObject.BUFFER,
}


# --- cursor helpers ------------------------------------------------------------------------


def last_col(text: Text, line: int) -> int:
    return max(len(text.line(line)) - 1, 0)


def clamp_normal(text: Text, pos: Position) -> Position:
    """The normal-state cursor: on a character, or column 0 of an empty line."""
    pos = text.clamp(pos)
    return Position(pos.line, min(pos.col, last_col(text, pos.line)))


def char_after(text: Text, pos: Position) -> Position:
    """Just after the character ``pos`` names (its line's newline included)."""
    line = text.line(pos.line)
    if pos.col < len(line):
        return Position(pos.line, pos.col + 1)
    if pos.line + 1 < text.line_count:
        return Position(pos.line + 1, 0)
    return pos


def char_before(text: Text, pos: Position) -> Position:
    if pos.col > 0:
        return Position(pos.line, pos.col - 1)
    if pos.line > 0:
        return Position(pos.line - 1, len(text.line(pos.line - 1)))
    return pos


def first_non_blank(text: Text, line: int) -> Position:
    s = text.line(line)
    return Position(line, len(s) - len(s.lstrip(" \t")))


def line_start_after(text: Text, line: int) -> Position:
    if line + 1 < text.line_count:
        return Position(line + 1, 0)
    return Position(line, len(text.line(line)))


def whole_lines(text: Text, first: int, last: int) -> Range:
    """Lines ``first``..``last`` with their newlines; on the last line, the
    newline before them instead, so no empty line is left behind."""
    if last + 1 < text.line_count:
        return Range(Position(first, 0), Position(last + 1, 0))
    if first > 0:
        return Range(Position(first - 1, len(text.line(first - 1))), Position(last, len(text.line(last))))
    return Range(Position(first, 0), Position(last, len(text.line(last))))


# --- motions -----------------------------------------------------------------------------


def basic_motion(ed: Editing, text: Text, pos: Position, name: str, count: int | None, *,
                 char: str | None = None, goal: int | None = None, tab: int = 8,
                 operator: bool = False) -> Position:
    """The target of a motion that needs nothing but the text. Raises
    CannotMove, or KeyError for a motion that needs more (marks, search,
    the View)."""
    n = count or 1
    match name:
        case "left":
            if pos.col == 0:
                raise CannotMove("beginning of line")
            return Position(pos.line, max(pos.col - n, 0))
        case "right":
            end = len(text.line(pos.line)) if operator else last_col(text, pos.line)
            if pos.col >= end:
                raise CannotMove("end of line")
            return Position(pos.line, min(pos.col + n, end))
        case "down" | "up" | "line-down" | "line-up":
            return ed.move(text, pos, Unit.LINE, -n if name.endswith("up") else n, goal=goal, tab=tab)
        case "word" | "big-word":
            unit = Unit.WORD_START if name == "word" else Unit.BIG_WORD_START
            return ed.move(text, pos, unit, n)
        case "back-word" | "back-big-word":
            unit = Unit.WORD_START if name == "back-word" else Unit.BIG_WORD_START
            return ed.move(text, pos, unit, -n)
        case "word-end" | "big-word-end":
            unit = Unit.WORD_END if name == "word-end" else Unit.BIG_WORD_END
            start = char_after(text, pos)
            if start == pos:
                raise CannotMove("end of buffer")
            end = ed.move(text, start, unit, n)
            target = char_before(text, end) if end.col > 0 else end
            if target <= pos:
                raise CannotMove("end of buffer")
            return target
        case "back-word-end" | "back-big-word-end":
            unit = Unit.WORD_END if name == "back-word-end" else Unit.BIG_WORD_END
            after = ed.move(text, pos, unit, -n)
            return char_before(text, after) if after.col > 0 else after
        case "line-start":
            return Position(pos.line, 0)
        case "line-indent":
            return first_non_blank(text, pos.line)
        case "line-end":
            line = min(pos.line + n - 1, text.line_count - 1)
            return Position(line, last_col(text, line))
        case "last-non-blank":
            line = min(pos.line + n - 1, text.line_count - 1)
            s = text.line(line)
            return Position(line, max(len(s.rstrip(" \t")) - 1, 0))
        case "next-line-indent" | "prev-line-indent" | "line-indent-count":
            step = {"next-line-indent": n, "prev-line-indent": -n, "line-indent-count": n - 1}[name]
            line = pos.line + step
            if not 0 <= line < text.line_count:
                raise CannotMove("no such line")
            return first_non_blank(text, line)
        case "buffer-start" | "buffer-end":
            if count is not None:
                line = min(max(count, 1), text.line_count) - 1
            else:
                line = 0 if name == "buffer-start" else text.line_count - 1
            return first_non_blank(text, line)
        case "paragraph" | "back-paragraph":
            return ed.move(text, pos, Unit.PARAGRAPH, n if name == "paragraph" else -n)
        case "sentence" | "back-sentence":
            return ed.move(text, pos, Unit.SENTENCE, n if name == "sentence" else -n)
        case "bracket":
            return ed.move(text, pos, Unit.BRACKET)
        case "find" | "till" | "back-find" | "back-till":
            if not char:
                raise ValueError(f"{name} needs a char")
            sign, till = FIND_MOTIONS[name]
            unit = Unit.TILL_CHAR if till else Unit.FIND_CHAR
            return ed.move(text, pos, unit, sign * n, char=char)
        case "column":
            line = text.line(pos.line)
            return Position(pos.line, min(max(n - 1, 0), max(len(line) - (0 if operator else 1), 0)))
    raise KeyError(name)


# --- operator ranges -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OpRange:
    range: Range
    linewise: bool
    backward: bool = False  # the motion went before the cursor


def motion_range(text: Text, start: Position, end: Position, kind: MotionKind, *, word_motion: bool = False) -> OpRange:
    """vim's rules for turning a motion into an operator's range."""
    backward = end < start
    lo, hi = sorted((start, end))
    if kind is LINE:
        return OpRange(whole_lines(text, lo.line, hi.line), True, backward)
    if kind is INCL:
        line = text.line(hi.line)
        hi = Position(hi.line, min(hi.col + 1, len(line)))
    if word_motion and hi.line > lo.line:
        # dw on a line's last word stops at its end, not at the next line's first word.
        prev = hi.line - 1
        while prev > lo.line and not text.line(prev).strip():
            prev -= 1
        hi = Position(prev, len(text.line(prev)))
        if prev == lo.line:
            return OpRange(Range(lo, hi), False, backward)
    if kind is EXCL and hi.line > lo.line and hi.col == 0:
        if lo.col <= first_non_blank(text, lo.line).col:
            return OpRange(whole_lines(text, lo.line, hi.line - 1), True, backward)
        hi = Position(hi.line - 1, len(text.line(hi.line - 1)))
    return OpRange(Range(lo, hi), False, backward)


def change_word_target(ed: Editing, text: Text, pos: Position, count: int, big: bool) -> Position | None:
    """``cw`` on a non-blank acts like ``ce`` (vim ``:help cw``): the end
    of the count-th word, inclusive. None on a blank."""
    line = text.line(pos.line)
    if pos.col >= len(line) or line[pos.col].isspace():
        return None
    # The word's own end counts as the first when the cursor is inside it.
    end = ed.move(text, pos, Unit.BIG_WORD_END if big else Unit.WORD_END, count)
    return char_before(text, end)


def object_range(ed: Editing, text: Text, pos: Position, obj: str, inner: bool, count: int,
                 char: str | None) -> OpRange | None:
    t = OBJECTS[obj]
    r = ed.object(text, pos, t, inner=inner, count=count, char=char)
    if r is None:
        return None
    return OpRange(r, t is TextObject.PARAGRAPH or (t is TextObject.LINE and not inner))


# --- visual Selections ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class VimSel:
    anchor: Position  # both name characters
    head: Position


def to_selection(text: Text, v: VimSel, kind: str) -> Selection:
    a, h = v.anchor, v.head
    if kind == "line":
        first, last = sorted((a.line, h.line))
        start = Position(first, 0)
        end = line_start_after(text, last)
        return Selection(start, end) if h.line >= a.line else Selection(end, start)
    lo, hi = sorted((a, h))
    hi = char_after(text, hi)
    return Selection(lo, hi) if h >= a else Selection(hi, lo)


def from_selection(text: Text, s: Selection) -> VimSel:
    """The vim anchor and head a Selection shows (char-wise reading)."""
    if s.head > s.anchor:
        return VimSel(s.anchor, char_before(text, s.head))
    if s.head < s.anchor:
        return VimSel(char_before(text, s.anchor), s.head)
    return VimSel(s.head, s.head)


def selection_ranges(text: Text, sels: Sequence[Selection], kind: str) -> list[OpRange]:
    """What an operator acts on in visual state."""
    out = []
    for s in sels:
        r = s.range
        if kind == "line":
            last = r.end.line - 1 if r.end.col == 0 and r.end.line > r.start.line else r.end.line
            out.append(OpRange(whole_lines(text, r.start.line, last), True))
        else:
            out.append(OpRange(r, False))
    return out
