"""Motions and text objects as pure functions of ``Text`` (ADR 0016).

Word scanning (``_find_word``, ``_move_to_word``) and the word text object
(``_word_object``) are ported from codemirror-vim's ``findWord``,
``moveToWord`` and ``expandWordUnderCursor`` (MIT licence, copyright
Marijn Haverbeke and others; see NOTICE), with character classes widened to
Unicode. Positions are between characters; a vim cursor names the
character after its position.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Callable

from pye.interfaces.plugins.editing import CannotMove, TextObject, Unit
from pye.interfaces.text.text import Position, Range, Text
from pye.interfaces.ui.cells import graphemes

SCAN_LIMIT = 10_000
"""Lines a bracket, sentence or paragraph scan looks through at most."""

BRACKETS = {"(": ")", "[": "]", "{": "}", "<": ">"}
CLOSING = {v: k for k, v in BRACKETS.items()}
_SENTENCE_END = ".!?"
_SENTENCE_CLOSE = ")]\"'"


# --- character classes -------------------------------------------------------------------


def is_space(ch: str) -> bool:
    return ch.isspace()


def is_word_char(ch: str) -> bool:
    """Letters, digits, connector punctuation (``_``) and combining marks."""
    if not ch:
        return False
    if ch == "_" or ch.isalnum():
        return True
    cat = unicodedata.category(ch)
    return cat[0] in "LN" or cat in ("Mn", "Mc", "Pc")


def _is_punct(ch: str) -> bool:
    return bool(ch) and not is_word_char(ch) and not ch.isspace()


def _non_space(ch: str) -> bool:
    return bool(ch) and not ch.isspace()


_WORD_TESTS: tuple[Callable[[str], bool], ...] = (is_word_char, _is_punct)
_BIG_TESTS: tuple[Callable[[str], bool], ...] = (_non_space,)


def _char(line: str, i: int) -> str:
    return line[i] if 0 <= i < len(line) else ""


# --- words (codemirror-vim findWord / moveToWord) ---------------------------------------


def _find_word(text: Text, line_no: int, pos: int, cur: Position, forward: bool, big: bool,
               empty_is_word: bool, skip_end: bool = True) -> tuple[int, int, int] | None:
    """The next word from ``(line_no, pos)``: ``(line, from, to)`` with
    ``to`` exclusive going forward and inclusive going backward, as in
    codemirror-vim. ``skip_end``: a one-character word starting at ``cur``
    doesn't count (the cursor is at the end of a word)."""
    line = text.line(line_no)
    step = 1 if forward else -1
    tests = _BIG_TESTS if big else _WORD_TESTS
    last = text.line_count - 1
    if empty_is_word and line == "":
        line_no += step
        if not 0 <= line_no <= last:
            return None
        line = text.line(line_no)
        pos = 0 if forward else len(line)
    while True:
        if empty_is_word and line == "":
            return (line_no, 0, 0)
        stop = len(line) if forward else -1
        while pos != stop:
            found = False
            for test in tests:
                if found:
                    break
                if test(_char(line, pos)):
                    start = pos
                    while pos != stop and test(_char(line, pos)):
                        pos += step
                    end = pos
                    found = start != end
                    if skip_end and start == cur.col and line_no == cur.line and end == start + step:
                        continue  # started at the end of a word: find the next one
                    return (line_no, min(start, end + 1), max(start, end))
            if not found:
                pos += step
        line_no += step
        if not 0 <= line_no <= last:
            return None
        line = text.line(line_no)
        pos = 0 if forward else len(line)


def _move_to_word(text: Text, cur: Position, repeat: int, forward: bool, word_end: bool, big: bool,
                  exclusive: bool = False) -> Position:
    """codemirror-vim ``moveToWord``, in vim terms: ``w`` gives a word
    start, ``e`` a word's last character, ``ge`` the previous word's last
    character (just after it with ``exclusive``; the start of the text when
    there is none) and ``b`` a word start."""
    start_cur = cur
    words: list[tuple[int, int, int]] = []
    if forward != word_end:
        repeat += 1
    empty_is_word = not (forward and word_end)
    short = False
    for _ in range(repeat):
        word = _find_word(text, cur.line, cur.col, cur, forward, big, empty_is_word)
        if word is None:
            last = text.line_count - 1
            words.append((last, len(text.line(last)), len(text.line(last))) if forward else (0, 0, 0))
            short = True
            break
        words.append(word)
        cur = Position(word[0], max(word[2] - 1, 0) if forward else word[1])
    first = words[0]
    last_word: tuple[int, int, int] | None = words.pop()
    if forward and not word_end:  # w
        if not short and (first[1] != start_cur.col or first[0] != start_cur.line):
            last_word = words.pop() if words else None
        if last_word is None:
            raise CannotMove("no next word")
        return Position(last_word[0], last_word[1])
    if forward and word_end:  # e
        assert last_word is not None
        return Position(last_word[0], max(last_word[2] - 1, 0))
    if not forward and word_end:  # ge
        if not short and (first[2] != start_cur.col or first[0] != start_cur.line):
            last_word = words.pop() if words else None
        if last_word is None:
            raise CannotMove("no previous word")
        if short and last_word == (0, 0, 0):
            return Position(0, 0)
        col = last_word[2] + (1 if exclusive else 0)
        return Position(last_word[0], min(col, len(text.line(last_word[0]))))
    assert last_word is not None  # b
    return Position(last_word[0], last_word[1])


def _word_end_after(text: Text, pos: Position, big: bool) -> Position:
    """Just after the end of the word at or after ``pos`` (Emacs ``M-f``)."""
    word = _find_word(text, pos.line, pos.col, pos, True, big, False, skip_end=False)
    if word is None:
        last = text.line_count - 1
        return Position(last, len(text.line(last)))
    return Position(word[0], word[2])


# --- columns ------------------------------------------------------------------------------


def display_col(line: str, col: int, tab: int) -> int:
    """Cell column of code point ``col`` of ``line``, tabs expanded."""
    if line[:col].isascii() and "\t" not in line[:col]:
        return col
    x = i = 0
    for cluster, width in graphemes(line):
        if i >= col:
            break
        x += tab - x % tab if cluster == "\t" else width
        i += len(cluster)
    return x


def col_at(line: str, x: int, tab: int) -> int:
    """The code point drawn at cell ``x`` (the line's end past its last cell)."""
    if line.isascii() and "\t" not in line:
        return min(max(x, 0), len(line))
    left = i = 0
    for cluster, width in graphemes(line):
        right = left + (tab - left % tab if cluster == "\t" else width)
        if x < right:
            return i
        left = right
        i += len(cluster)
    return len(line)


def first_non_blank(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


def end_of(text: Text) -> Position:
    last = text.line_count - 1
    return Position(last, len(text.line(last)))


def next_char(text: Text, pos: Position) -> Position | None:
    if pos.col < len(text.line(pos.line)):
        return Position(pos.line, pos.col + 1)
    if pos.line + 1 < text.line_count:
        return Position(pos.line + 1, 0)
    return None


def prev_char(text: Text, pos: Position) -> Position | None:
    if pos.col > 0:
        return Position(pos.line, pos.col - 1)
    if pos.line > 0:
        return Position(pos.line - 1, len(text.line(pos.line - 1)))
    return None


# --- motions ------------------------------------------------------------------------------


def move(text: Text, pos: Position, unit: Unit, count: int = 1, *, char: str | None = None,
         goal: int | None = None, tab: int = 8) -> Position:
    pos = text.clamp(pos)
    if count == 0:
        return pos
    n = abs(count)
    forward = count > 0
    line = text.line(pos.line)
    match unit:
        case Unit.CHAR:
            p: Position | None = pos
            for _ in range(n):
                q = next_char(text, p) if forward else prev_char(text, p)  # type: ignore[arg-type]
                if q is None:
                    break
                p = q
            out = p
        case Unit.COLUMN:
            out = Position(pos.line, min(max(pos.col + count, 0), len(line)))
        case Unit.WORD_START | Unit.BIG_WORD_START:
            big = unit is Unit.BIG_WORD_START
            out = _move_to_word(text, pos, n, forward, False, big)
        case Unit.WORD_END | Unit.BIG_WORD_END:
            big = unit is Unit.BIG_WORD_END
            if forward:
                out = pos
                for _ in range(n):
                    out = _word_end_after(text, out, big)
            else:
                out = _move_to_word(text, pos, n, False, True, big, exclusive=True)
        case Unit.LINE:
            target = min(max(pos.line + count, 0), text.line_count - 1)
            x = goal if goal is not None else display_col(line, pos.col, tab)
            out = Position(target, col_at(text.line(target), x, tab))
        case Unit.LINE_START:
            out = Position(pos.line, 0)
        case Unit.LINE_INDENT:
            out = Position(pos.line, first_non_blank(line))
        case Unit.LINE_END:
            target = min(pos.line + n - 1, text.line_count - 1)
            out = Position(target, len(text.line(target)))
        case Unit.PARAGRAPH:
            out = _paragraph(text, pos, n, forward)
        case Unit.SENTENCE:
            out = _sentence(text, pos, n, forward)
        case Unit.BUFFER:
            out = end_of(text) if forward else Position(0, 0)
        case Unit.BRACKET:
            found = match_bracket(text, pos)
            if found is None:
                raise CannotMove("no matching bracket")
            out = found
        case Unit.FIND_CHAR | Unit.TILL_CHAR:
            if not char:
                raise ValueError("find-char needs a char")
            out = _find_char(line, pos, char, n, forward, unit is Unit.TILL_CHAR)
        case _:
            raise ValueError(f"can't move by {unit}")
    if out == pos and unit not in (Unit.LINE_START, Unit.LINE_INDENT, Unit.LINE_END, Unit.BUFFER):
        raise CannotMove(_EDGE[forward])
    return out


_EDGE = {True: "end of buffer", False: "beginning of buffer"}


def _find_char(line: str, pos: Position, char: str, n: int, forward: bool, till: bool) -> Position:
    col = pos.col
    i = col + 1 if forward else col - 1
    found = -1
    for _ in range(n):
        if forward:
            found = line.find(char, i)
        else:
            found = line.rfind(char, 0, i + 1) if i >= 0 else -1
        if found < 0:
            raise CannotMove(f"{char!r} not found")
        i = found + 1 if forward else found - 1
    if till:
        found = found - 1 if forward else found + 1
    return Position(pos.line, found)


def _paragraph(text: Text, pos: Position, n: int, forward: bool) -> Position:
    step = 1 if forward else -1
    last = text.line_count - 1
    line = pos.line
    for _ in range(n):
        # Skip the empty lines here, then the paragraph, landing on the next empty line.
        scanned = 0
        while 0 <= line <= last and text.line(line) == "" and scanned < SCAN_LIMIT:
            line += step
            scanned += 1
        while 0 <= line <= last and text.line(line) != "" and scanned < SCAN_LIMIT:
            line += step
            scanned += 1
        if not 0 <= line <= last:
            return end_of(text) if forward else Position(0, 0)
    return Position(line, 0)


def _window(text: Text, line: int) -> tuple[int, int, str]:
    """A slice of lines around ``line`` as one string: (first line, last line, joined)."""
    first = max(line - SCAN_LIMIT // 2, 0)
    last = min(line + SCAN_LIMIT // 2, text.line_count - 1)
    return first, last, "\n".join(text.lines(first, last + 1))


def _to_offset(lines_from: int, s: str, pos: Position, text: Text) -> int:
    off = 0
    for i in range(lines_from, pos.line):
        off += len(text.line(i)) + 1
    return off + pos.col


def _to_position(lines_from: int, s: str, off: int) -> Position:
    before = s[:off]
    nl = before.count("\n")
    return Position(lines_from + nl, off - (before.rfind("\n") + 1))


def _sentence_starts(s: str) -> list[int]:
    """Offsets where sentences start: after ``.!?`` (and closing marks)
    followed by white space, at a paragraph's first non-blank, and the start."""
    starts = [0]
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        if ch in _SENTENCE_END:
            j = i + 1
            while j < n and s[j] in _SENTENCE_CLOSE:
                j += 1
            if j >= n or s[j].isspace():
                while j < n and s[j].isspace():
                    j += 1
                if j < n:
                    starts.append(j)
                i = j
                continue
        elif ch == "\n" and (i + 1 >= n or s[i + 1] == "\n"):
            j = i + 1
            while j < n and s[j] == "\n":
                starts.append(j)  # an empty line is a sentence (and paragraph) boundary
                j += 1
            if j < n:
                while j < n and s[j] in " \t":
                    j += 1
                starts.append(j)
            i = j
            continue
        i += 1
    return sorted(set(starts))


def _sentence(text: Text, pos: Position, n: int, forward: bool) -> Position:
    first, _, s = _window(text, pos.line)
    off = _to_offset(first, s, pos, text)
    starts = _sentence_starts(s)
    for _ in range(n):
        if forward:
            later = [x for x in starts if x > off]
            off = later[0] if later else len(s)
        else:
            earlier = [x for x in starts if x < off]
            off = earlier[-1] if earlier else 0
    return _to_position(first, s, off)


def match_bracket(text: Text, pos: Position) -> Position | None:
    """The bracket matching the first bracket at or after ``pos`` on its line."""
    line = text.line(pos.line)
    col = next((i for i in range(pos.col, len(line)) if line[i] in BRACKETS or line[i] in CLOSING), None)
    if col is None:
        return None
    ch = line[col]
    if ch in BRACKETS:
        return _scan_close(text, Position(pos.line, col + 1), ch, BRACKETS[ch])
    return _scan_open(text, Position(pos.line, col), CLOSING[ch], ch)


def _scan_close(text: Text, start: Position, opening: str, closing: str, depth: int = 1) -> Position | None:
    """The unmatched ``closing`` at or after ``start``."""
    last = min(text.line_count - 1, start.line + SCAN_LIMIT)
    for l in range(start.line, last + 1):
        line = text.line(l)
        for i in range(start.col if l == start.line else 0, len(line)):
            if line[i] == opening:
                depth += 1
            elif line[i] == closing:
                depth -= 1
                if depth == 0:
                    return Position(l, i)
    return None


def _scan_open(text: Text, end: Position, opening: str, closing: str, depth: int = 1) -> Position | None:
    """The unmatched ``opening`` before ``end``."""
    first = max(0, end.line - SCAN_LIMIT)
    for l in range(end.line, first - 1, -1):
        line = text.line(l)
        for i in range((end.col if l == end.line else len(line)) - 1, -1, -1):
            if line[i] == closing:
                depth += 1
            elif line[i] == opening:
                depth -= 1
                if depth == 0:
                    return Position(l, i)
    return None


# --- text objects --------------------------------------------------------------------------


def text_object(text: Text, pos: Position, obj: TextObject, *, inner: bool, count: int = 1,
                char: str | None = None) -> Range | None:
    pos = text.clamp(pos)
    count = max(count, 1)
    match obj:
        case TextObject.WORD | TextObject.BIG_WORD:
            return _word_object(text, pos, inner, obj is TextObject.BIG_WORD, count)
        case TextObject.LINE:
            line = text.line(pos.line)
            last = min(pos.line + count - 1, text.line_count - 1)
            if inner:
                return Range(Position(pos.line, first_non_blank(line)), Position(last, len(text.line(last))))
            return _whole_lines(text, pos.line, last)
        case TextObject.BUFFER:
            return Range(Position(0, 0), end_of(text))
        case TextObject.PARAGRAPH:
            return _paragraph_object(text, pos.line, inner, count)
        case TextObject.SENTENCE:
            return _sentence_object(text, pos, inner, count)
        case TextObject.QUOTE:
            return _quote_object(text, pos, char or '"', inner)
        case TextObject.BRACKET:
            opening = char or "("
            if opening in CLOSING:
                opening = CLOSING[opening]
            if opening not in BRACKETS:
                raise ValueError(f"not a bracket: {opening!r}")
            return _bracket_object(text, pos, opening, inner, count)
    raise ValueError(f"unknown text object {obj}")


def _whole_lines(text: Text, first: int, last: int) -> Range:
    if last + 1 < text.line_count:
        return Range(Position(first, 0), Position(last + 1, 0))
    if first > 0:  # the last line: take the line break before it instead
        return Range(Position(first - 1, len(text.line(first - 1))), end_of(text))
    return Range(Position(first, 0), end_of(text))


def _word_object(text: Text, pos: Position, inner: bool, big: bool, count: int) -> Range | None:
    """codemirror-vim ``expandWordUnderCursor``, on one line, repeated ``count`` times."""
    line = text.line(pos.line)
    rng = _expand_word(line, pos.col, inner, big)
    if rng is None:
        return None
    start, end = rng
    for _ in range(count - 1):
        if end >= len(line):
            break
        nxt = _expand_word(line, end, inner, big)
        if nxt is None:
            break
        end = nxt[1]
    return Range(Position(pos.line, start), Position(pos.line, end))


def _expand_word(line: str, idx: int, inner: bool, big: bool) -> tuple[int, int] | None:
    test: Callable[[str], bool]
    if not line:
        return None
    idx = min(idx, len(line) - 1)
    cur = idx
    if inner and line[idx].isspace():
        test = str.isspace
    else:
        while not _non_space(_char(line, idx)):
            idx += 1
            if idx >= len(line):
                return None
        if big:
            test = _non_space
        else:
            test = is_word_char if is_word_char(line[idx]) else _is_punct
    start = end = idx
    while start >= 0 and test(_char(line, start)):
        start -= 1
    start += 1
    while end < len(line) and test(_char(line, end)):
        end += 1
    if not inner:
        word_end = end
        starts_with_space = cur <= start and line[cur].isspace()
        if not starts_with_space:
            while end < len(line) and line[end].isspace():
                end += 1
        if word_end == end or starts_with_space:
            word_start = start
            while start > 0 and line[start - 1].isspace():
                start -= 1
            if start == 0 and not starts_with_space:
                start = word_start
    return start, end


def _paragraph_object(text: Text, line: int, inner: bool, count: int) -> Range:
    last = text.line_count - 1
    first = end = line
    blank = text.line(line) == ""

    def same(l: int, b: bool) -> bool:
        return (text.line(l) == "") == b

    while first > 0 and same(first - 1, blank):
        first -= 1
    for k in range(count):
        if k:
            if end >= last:
                break
            end += 1
            blank = text.line(end) == ""
        while end < last and same(end + 1, blank):
            end += 1
    if not inner and end < last:
        # "a paragraph" also takes the blank lines after it (or the paragraph after blanks).
        b = text.line(end + 1) == ""
        while end < last and same(end + 1, b):
            end += 1
    return _whole_lines(text, first, end)


def _sentence_object(text: Text, pos: Position, inner: bool, count: int) -> Range | None:
    first, _, s = _window(text, pos.line)
    off = _to_offset(first, s, pos, text)
    starts = _sentence_starts(s) + [len(s)]
    begin = max(x for x in starts if x <= off)
    later = [x for x in starts if x > begin]
    idx = min(count, len(later)) - 1
    end = later[idx] if later else len(s)
    if inner:
        while end > begin and s[end - 1].isspace():
            end -= 1
    return Range(_to_position(first, s, begin), _to_position(first, s, end))


def _quote_object(text: Text, pos: Position, quote: str, inner: bool) -> Range | None:
    line = text.line(pos.line)
    marks = [i for i, ch in enumerate(line) if ch == quote and (i == 0 or line[i - 1] != "\\")]
    pairs = list(zip(marks[0::2], marks[1::2]))
    col = pos.col
    chosen = next(((a, b) for a, b in pairs if a <= col <= b), None)
    if chosen is None:
        chosen = next(((a, b) for a, b in pairs if a > col), None)
    if chosen is None:
        return None
    a, b = chosen
    if inner:
        return Range(Position(pos.line, a + 1), Position(pos.line, b))
    end = b + 1
    start = a
    if end < len(line) and line[end].isspace():
        while end < len(line) and line[end].isspace():
            end += 1
    else:
        while start > 0 and line[start - 1].isspace():
            start -= 1
    return Range(Position(pos.line, start), Position(pos.line, end))


def _bracket_object(text: Text, pos: Position, opening: str, inner: bool, count: int) -> Range | None:
    closing = BRACKETS[opening]
    line = text.line(pos.line)
    here = _char(line, pos.col)
    if here == opening:
        open_at: Position | None = pos
    elif here == closing:
        open_at = _scan_open(text, pos, opening, closing)
    else:
        open_at = _scan_open(text, pos, opening, closing)
    for _ in range(count - 1):
        if open_at is None:
            return None
        open_at = _scan_open(text, open_at, opening, closing)
    if open_at is None:
        return None
    close_at = _scan_close(text, Position(open_at.line, open_at.col + 1), opening, closing)
    if close_at is None:
        return None
    if not inner:
        return Range(open_at, Position(close_at.line, close_at.col + 1))
    start = Position(open_at.line, open_at.col + 1)
    end = close_at
    # vim: an inner block that starts at a line's end and ends at a line's indent keeps those lines whole.
    if start.col == len(text.line(start.line)) and start.line < end.line:
        start = Position(start.line + 1, 0)
        if text.line(end.line)[: end.col].strip() == "" and end.line > start.line:
            end = Position(end.line - 1, len(text.line(end.line - 1)))
    return Range(start, end) if start <= end else Range(start, start)


def word_at(text: Text, pos: Position, *, big: bool = False) -> Range | None:
    """The word at or just after ``pos`` on its line (vim ``*``)."""
    line = text.line(pos.line)
    i = pos.col
    test = _non_space if big else is_word_char
    while i < len(line) and not test(line[i]):
        i += 1
    if i >= len(line):
        return None
    start = end = i
    while start > 0 and test(line[start - 1]):
        start -= 1
    while end < len(line) and test(line[end]):
        end += 1
    return Range(Position(pos.line, start), Position(pos.line, end))
