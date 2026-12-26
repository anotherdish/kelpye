"""What a harness is asked, as text: the user's words after the place they are
about. File names, annotations and code are untrusted, so secrets are taken
out of them; the core and ``Harnesses.ask`` drop control characters."""

from __future__ import annotations

import re

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position, Range
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.annotations.interfaces import AGENT_ADD
from kelpye_core_plugins.annotations.interfaces.follow_ups import FollowUp
from kelpye_core_plugins.annotations.interfaces.models import (
    MAX_AFFIX,
    QuoteSelector,
    RangeSelector,
    SelectorKind,
)
from kelpye_core_plugins.annotations.interfaces.service import Resolved
from kelpye_core_plugins.llmcontext.interfaces.redact import Redactor

MAX_CODE = 8_000
"""Characters of annotated code quoted in a follow-up."""
NEAR = 64_000
"""Characters on either side of quoted text searched for a secret it may be the middle of."""
_STEP = 16
_WORD = re.compile(r"\w+")


def at_point(view: View) -> Range | None:
    """The main selection without the blanks around it, else the word at or just before the cursor."""
    sel = view.selections.main
    text = view.buffer.text
    if sel.anchor != sel.head:
        r = sel.range
        chosen = text.slice(r)
        if not chosen.strip():
            return None
        start, end = text.offset_of(r.start), text.offset_of(r.end)
        lead, trail = len(chosen) - len(chosen.lstrip()), len(chosen) - len(chosen.rstrip())
        return Range(text.position_at(start + lead), text.position_at(end - trail))
    head = sel.head
    found = next((m for m in _WORD.finditer(text.line(head.line)) if m.start() <= head.col <= m.end()), None)
    return Range(Position(head.line, found.start()), Position(head.line, found.end())) if found else None


def place(buffer: Buffer, r: Range, directory: Location) -> str:
    """``src/a.py:10-20``, relative to ``directory`` where the session works."""
    at = buffer.location
    if at is None:
        name = buffer.name
    elif at.host == directory.host and at.path.is_relative_to(directory.path):
        name = str(at.path.relative_to(directory.path))
    else:
        name = str(at.path)
    # A selection of whole lines ends at the start of the next.
    last = r.end.line - 1 if r.end.col == 0 and r.end.line > r.start.line else r.end.line
    lines = str(r.start.line + 1) if last == r.start.line else f"{r.start.line + 1}-{last + 1}"
    return f"{name}:{lines}"


def asked(api: PluginApi, view: View, question: str, directory: Location) -> str:
    where = place(view.buffer, view.selections.main.range, directory)
    return f"In {api.service(Redactor).redact(where).text}: {question}"


def explain(api: PluginApi, view: View, r: Range, directory: Location) -> str:
    redact = api.service(Redactor).redact
    text = view.buffer.text
    selector, what = selector_at(view.buffer, r), text.slice(r)
    around = Range(text.position_at(max(0, text.offset_of(r.start) - MAX_AFFIX)),
                   text.position_at(min(len(str(text)), text.offset_of(r.end) + MAX_AFFIX)))
    if _shareable(api, view.buffer, around) is None:
        selector, what = _lines(view.buffer, r), "what is there"
    return (f"In {redact(place(view.buffer, r, directory)).text}: explain {what}\n\n"
            f"Put the answer there with {AGENT_ADD}, using this selector, or answer here if you can't: "
            f"{selector.model_dump_json(exclude_defaults=True)}")


def follow_up(api: PluginApi, f: FollowUp, directory: Location) -> str:
    """``f``'s question with the note and the code it is about."""
    note = f.annotation
    if note is None:
        return asked(api, f.view, f.question, directory)
    redact = api.service(Redactor).redact
    parts = [f.question, f"It is about this note:\n{note.annotation.body}"]
    where = "About a note"
    if isinstance(note.resolution, Resolved):
        buffer = next((b for b in api.buffers.all() if b.id == note.resolution.buffer), None)
        r = note.resolution.range
        if buffer is not None and r is not None:
            where = f"In {place(buffer, r, directory)}"
            if (code := _shareable(api, buffer, r)) is not None:
                parts.append(f"on this code:\n{code[:MAX_CODE]}{' …' if len(code) > MAX_CODE else ''}")
    head, *about = parts
    return f"{redact(where).text}: {head}\n\n" + redact("\n\n".join(about)).text


def selector_at(buffer: Buffer, r: Range) -> QuoteSelector | RangeSelector:
    """``r`` of ``buffer``: its text, with as little text around it as tells
    it apart from every other occurrence, so an edit elsewhere doesn't move it."""
    text = str(buffer.text)
    start, end = buffer.text.offset_of(r.start), buffer.text.offset_of(r.end)
    exact = text[start:end]
    for n in range(0, MAX_AFFIX + _STEP, _STEP):
        n = min(n, MAX_AFFIX)
        prefix, suffix = text[max(0, start - n):start], text[end:end + n]
        if _occurrences(text, exact, prefix, suffix) == 1:
            return QuoteSelector(kind=SelectorKind.QUOTE, exact=exact, prefix=prefix, suffix=suffix,
                                 buffer=buffer.name)
    return _lines(buffer, r)


def _shareable(api: PluginApi, buffer: Buffer, r: Range) -> str | None:
    """The whole lines of ``r``, or None when a secret is in them or they are in
    one. A part of a secret isn't recognized alone, so they must come through
    the redaction of what surrounds them."""
    lines = "\n".join(buffer.text.line(n) for n in range(r.start.line, r.end.line + 1))
    text = str(buffer.text)
    near = text[max(0, buffer.text.offset_of(r.start) - NEAR):buffer.text.offset_of(r.end) + NEAR]
    return lines if lines in api.service(Redactor).redact(near).text else None


def _lines(buffer: Buffer, r: Range) -> RangeSelector:
    return RangeSelector(kind=SelectorKind.RANGE, start_line=r.start.line + 1, start_col=r.start.col + 1,
                         end_line=r.end.line + 1, end_col=r.end.col, buffer=buffer.name)


def _occurrences(text: str, exact: str, prefix: str, suffix: str) -> int:
    count, i = 0, text.find(exact)
    while i >= 0 and count < 2:
        if text[max(0, i - len(prefix)):i] == prefix and text[i + len(exact):i + len(exact) + len(suffix)] == suffix:
            count += 1
        i = text.find(exact, i + 1)
    return count
