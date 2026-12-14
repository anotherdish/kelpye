"""The ex command line's grammar (ADR 0016): a fixed set of commands over
an optional line range. Arguments are strings, never evaluated; there is
no ``:!``, ``:set``, ``:normal`` or expression syntax.

    line    := ws* [range ws*] [command]
    range   := "%" | addr [("," | ";") addr]
    addr    := base offset* | offset+
    base    := digits | "." | "$" | "'" markchar
    offset  := ("+" | "-") [digits]
    command := name ["!"] [ws+ args]
             | "s" delim pat delim rep [delim flags] [ws* count]
             | ("g" | "v") ["!"] delim pat delim subcommand
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

MAX_LINE = 4096


@dataclass(frozen=True, slots=True)
class Addr:
    base: str | None  # digits, ".", "$", "'x", or None (current line)
    offset: int = 0


@dataclass(frozen=True, slots=True)
class ExRange:
    start: Addr
    end: Addr | None = None
    whole: bool = False  # "%"


@dataclass(frozen=True, slots=True)
class Substitute:
    pattern: str
    replacement: str
    flags: str = ""
    count: int | None = None


@dataclass(frozen=True, slots=True)
class Global:
    pattern: str
    invert: bool
    command: str


@dataclass(frozen=True, slots=True)
class ExCommand:
    range: ExRange | None
    name: str  # "" for a bare range (go to line)
    bang: bool = False
    args: str = ""
    substitute: Substitute | None = None
    global_: Global | None = None


class ExError(ValueError):
    pass


_NAME = re.compile(r"[A-Za-z][A-Za-z0-9-]*|[<>&~]")
_DIGITS = re.compile(r"\d+")
_SPECIAL = {"s": "substitute", "substitute": "substitute", "g": "global", "global": "global",
            "v": "vglobal", "vglobal": "vglobal"}


def parse(line: str) -> ExCommand:
    if len(line) > MAX_LINE:
        raise ExError("ex line too long")
    p = _Parser(line)
    return p.command()


class _Parser:
    def __init__(self, s: str) -> None:
        self.s = s
        self.i = 0

    def peek(self) -> str:
        return self.s[self.i] if self.i < len(self.s) else ""

    def ws(self) -> None:
        while self.peek() in (" ", "\t") and self.peek():
            self.i += 1

    def command(self) -> ExCommand:
        self.ws()
        while self.peek() == ":":
            self.i += 1
            self.ws()
        rng = self.range()
        self.ws()
        if self.i >= len(self.s):
            return ExCommand(rng, "")
        if self.peek() == "!":
            raise ExError("shell commands aren't supported")
        m = _NAME.match(self.s, self.i)
        if m is None:
            raise ExError(f"not an editor command: {self.s[self.i:]}")
        name = m.group()
        special = _SPECIAL.get(name)
        if special is not None:
            after = m.end()
            if special == "global" and self.s[after:after + 1] == "!":
                special, after = "vglobal", after + 1
            nxt = self.s[after:after + 1]
            if nxt and not nxt.isalnum() and nxt not in ' \t"|\\':
                self.i = after
                return self.special(rng, special)
        self.i = m.end()
        bang = False
        if self.peek() == "!":
            bang = True
            self.i += 1
        self.ws()
        return ExCommand(rng, name, bang, self.s[self.i:].strip())

    def special(self, rng: ExRange | None, name: str) -> ExCommand:
        delim = self.peek()
        if delim == "" or delim.isalnum() or delim in ' \\"|':
            raise ExError("bad delimiter")
        self.i += 1
        pattern = self.part(delim)
        if name == "substitute":
            replacement = self.part(delim) if self.i <= len(self.s) else ""
            rest = self.s[self.i:]
            m = re.fullmatch(r"([&cgiIn]*)\s*(\d*)\s*", rest)
            if m is None:
                raise ExError(f"trailing characters: {rest}")
            count = int(m.group(2)) if m.group(2) else None
            return ExCommand(rng, "substitute", substitute=Substitute(pattern, replacement, m.group(1), count))
        sub = self.s[self.i:].strip()
        return ExCommand(rng, name, global_=Global(pattern, name == "vglobal", sub or "p"))

    def part(self, delim: str) -> str:
        out = []
        while self.i < len(self.s):
            ch = self.s[self.i]
            if ch == "\\" and self.i + 1 < len(self.s) and self.s[self.i + 1] == delim:
                out.append(delim)
                self.i += 2
                continue
            if ch == delim:
                self.i += 1
                return "".join(out)
            out.append(ch)
            if ch == "\\" and self.i + 1 < len(self.s):
                out.append(self.s[self.i + 1])
                self.i += 1
            self.i += 1
        self.i = len(self.s) + 1
        return "".join(out)

    def range(self) -> ExRange | None:
        if self.peek() == "%":
            self.i += 1
            return ExRange(Addr("1"), Addr("$"), whole=True)
        start = self.addr()
        if start is None:
            if self.peek() in (",", ";"):
                start = Addr(None)
            else:
                return None
        self.ws()
        if self.peek() in (",", ";"):
            self.i += 1
            self.ws()
            end = self.addr() or Addr(None)
            return ExRange(start, end)
        return ExRange(start)

    def addr(self) -> Addr | None:
        base: str | None = None
        c = self.peek()
        m = _DIGITS.match(self.s, self.i)
        if m:
            base = m.group()
            self.i = m.end()
        elif c in (".", "$"):
            base = c
            self.i += 1
        elif c == "'" and self.i + 1 < len(self.s):
            base = self.s[self.i: self.i + 2]
            self.i += 2
        offset, any_offset = 0, False
        while self.peek() in ("+", "-"):
            sign = 1 if self.peek() == "+" else -1
            self.i += 1
            m = _DIGITS.match(self.s, self.i)
            if m:
                offset += sign * int(m.group())
                self.i = m.end()
            else:
                offset += sign
            any_offset = True
        if base is None and not any_offset:
            return None
        return Addr(base, offset)


def resolve(rng: ExRange | None, current: int, last: int, mark: Callable[[str], int | None]) -> tuple[int, int]:
    """0-based inclusive lines. ``mark(name)`` gives a mark's line."""
    if rng is None:
        return current, current

    def line(a: Addr) -> int:
        if a.base is None or a.base == ".":
            n = current
        elif a.base == "$":
            n = last
        elif a.base.startswith("'"):
            m = mark(a.base[1])
            if m is None:
                raise ExError(f"mark not set: {a.base[1]}")
            n = m
        else:
            n = int(a.base) - 1
        n += a.offset
        return min(max(n, 0), last)

    start = line(rng.start)
    end = line(rng.end) if rng.end is not None else start
    if end < start:
        start, end = end, start
    return start, end


def python_template(rep: str) -> str:
    """vim's ``&`` and ``\\0`` to Python's ``\\g<0>`` (``Match.expand``)."""
    out, i = [], 0
    while i < len(rep):
        ch = rep[i]
        if ch == "\\" and i + 1 < len(rep):
            nxt = rep[i + 1]
            if nxt == "&":
                out.append("&")
            elif nxt == "0":
                out.append(r"\g<0>")
            else:
                out.append(ch + nxt)
            i += 2
            continue
        out.append(r"\g<0>" if ch == "&" else ch)
        i += 1
    return "".join(out)
