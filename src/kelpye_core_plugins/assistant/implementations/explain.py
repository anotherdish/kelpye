"""``assistant-explain-at-point``'s answers: once the turn it asked ends
normally, its last agent message is placed as an annotation on the text it
asked about, under the session's Origin, so follow-ups go to that session.

The text is named by a quote made unique by its surroundings when asked
(a line range when no affix up to ``MAX_AFFIX`` tells it apart), so the
answer lands on that occurrence even if the Buffer changed meanwhile. A
turn that stops any other way, or whose session stops, places nothing: its
transcript says what happened.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from kelpye.interfaces.runtime.agent import AgentDetached, TurnEnded, TurnStarted
from kelpye.interfaces.runtime.agent_sessions import AgentMessage, StopReason, SessionId, TurnId
from kelpye.interfaces.runtime.events import EventId, EventRecord
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Range
from kelpye.interfaces.ui.notification import Level
from kelpye.interfaces.ui.view import ViewId
from kelpye_core_plugins.annotations.interfaces.commands import annotations_show
from kelpye_core_plugins.annotations.interfaces.models import (
    MAX_AFFIX,
    MAX_BODY,
    Annotation,
    QuoteSelector,
    RangeSelector,
    SelectorKind,
)
from kelpye_core_plugins.annotations.interfaces.service import Annotations, Origin

log = logging.getLogger(__name__)

LABEL = "explain"
MORE = "\n\n… see assistant buffer"
MAX_PENDING = 16
"""Explains awaiting their turn's end; past it the oldest is dropped."""
_STEP = 16


def selector_at(buffer: Buffer, r: Range) -> QuoteSelector | RangeSelector:
    """``r`` of ``buffer``: its text, with as little text around it as tells
    it apart from every other occurrence."""
    text = str(buffer.text)
    start, end = buffer.text.offset_of(r.start), buffer.text.offset_of(r.end)
    exact = text[start:end]
    for n in range(0, MAX_AFFIX + _STEP, _STEP):
        n = min(n, MAX_AFFIX)
        prefix, suffix = text[max(0, start - n):start], text[end:end + n]
        if _occurrences(text, exact, prefix, suffix) == 1:
            return QuoteSelector(kind=SelectorKind.QUOTE, exact=exact, prefix=prefix, suffix=suffix,
                                 buffer=buffer.name)
    return RangeSelector(kind=SelectorKind.RANGE, start_line=r.start.line + 1, start_col=r.start.col + 1,
                         end_line=r.end.line + 1, end_col=r.end.col, buffer=buffer.name)


def _occurrences(text: str, exact: str, prefix: str, suffix: str) -> int:
    count, i = 0, text.find(exact)
    while i >= 0 and count < 2:
        if text[max(0, i - len(prefix)):i] == prefix and text[i + len(exact):i + len(exact) + len(suffix)] == suffix:
            count += 1
        i = text.find(exact, i + 1)
    return count


def body_of(answer: str) -> str:
    """The agent's answer as an annotation body: no control characters but
    tab and newline, cut to ``MAX_BODY`` with a pointer to the transcript."""
    text = "".join(c for c in answer if c in "\t\n" or ord(c) >= 0x20).strip()
    return text if len(text) <= MAX_BODY else text[: MAX_BODY - len(MORE)].rstrip() + MORE


@dataclass(eq=False)
class Pending:
    """One explain asked by ``cause`` (its Command run) about ``selector``
    in ``view``; ``session``, ``owner`` (its ``Live.owner`` then), ``turn`` and ``started`` (the
    ``TurnStarted``) are learned when its turn starts."""

    cause: EventId
    view: ViewId
    selector: QuoteSelector | RangeSelector
    session: SessionId | None = None
    owner: str | None = None
    turn: TurnId | None = None
    started: EventId | None = None


class Explains:
    def __init__(self, api: PluginApi) -> None:
        self.api = api
        self.pending: dict[EventId, Pending] = {}
        api.subscribe(TurnStarted, self._started)
        api.subscribe(TurnEnded, self._ended)
        api.subscribe(AgentDetached, self._detached)

    def expect(self, p: Pending) -> None:
        """Wait for the turn ``p.cause`` submits."""
        self.pending[p.cause] = p
        while len(self.pending) > MAX_PENDING:
            del self.pending[next(iter(self.pending))]

    def forget(self, cause: EventId) -> None:
        self.pending.pop(cause, None)

    def _started(self, record: EventRecord[TurnStarted]) -> None:
        p = self.pending.get(record.cause) if record.cause is not None else None
        if p is not None and p.turn is None:
            e = record.event
            p.session, p.owner, p.turn, p.started = e.session, record.source, e.turn, record.id

    def _detached(self, record: EventRecord[AgentDetached]) -> None:
        for p in [p for p in self.pending.values() if p.owner is not None and p.owner == record.source]:
            self.forget(p.cause)

    async def _ended(self, record: EventRecord[TurnEnded]) -> None:
        e = record.event
        p = next((p for p in self.pending.values() if p.session == e.session and p.turn == e.turn), None)
        if p is None:
            return
        self.forget(p.cause)
        if e.stop is StopReason.END_TURN:
            with self.api.span("assistant.explain.place"):
                await self._place(p, record.source)

    async def _place(self, p: Pending, owner: str) -> None:
        assert p.session is not None and p.turn is not None
        got = self.api.agent_sessions.read(p.session)
        if got is None or got.info.live is None or got.info.live.owner != owner:
            return
        answer = next((x.body.text for x in reversed(got.entries)
                       if x.turn == p.turn and isinstance(x.body, AgentMessage) and x.body.text.strip()), None)
        if answer is None:
            return
        origin = Origin(owner, got.info.label, p.started, p.session, p.turn)
        note = Annotation(selector=p.selector, body=body_of(answer), label=LABEL)
        try:
            [placed] = await self.api.service(Annotations).add(origin, [note])
        except ValueError as err:  # Unresolvable: the text changed or went; or the session's cap
            self.api.notifications.notify(f"The explanation couldn't be placed: {err}", Level.WARNING)
            return
        view = self.api.view(p.view)
        r = placed.resolution.range
        if view is None or r is None or view.buffer.id != placed.resolution.buffer:
            return
        head = view.selections.main.head
        if r.start <= head <= r.end:  # the user is still there: show it without moving them elsewhere
            view.select(SelectionSet.cursor(r.start))
            try:
                await self.api.commands.run(annotations_show, view=view)
            except ValueError:
                log.debug("explain: the popup wasn't shown", exc_info=True)
