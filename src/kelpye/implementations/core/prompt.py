"""The Prompt: one active prompt per Client, ranking, streaming candidates,
marks and secret masking (WP5, clients and interaction).

Status: implemented. A candidate source (a list, a stream, or a function
of the input) is consumed by one task per run, owned by the asker; streamed
candidates are re-ranked in batches at most every ``STREAM_INTERVAL``
seconds. Marks and the selection are kept by source candidate, so they
survive re-ranking.

The core's own Browser questions (browser_asks.py) ask with ``yields``:
another ask then ends theirs with ``Preempted`` instead of raising
RuntimeError, and waits for it to clear. They also ask with
``accept_delay``: ``accept`` does nothing until that many seconds after
the prompt appeared or its input or selection last changed, so keys meant
for a page can't answer it. The core's Agent Session asks (agents.py) use
it too, with ``answerer=USER``; it isn't part of the ``Prompt`` contract.

``answerer`` (``Prompt``) is enforced in two places: the keyboard drops
fed keys and submits while a ``USER`` prompt is active
(``drops_sent_input``), and ``move``, ``select``, ``toggle_mark``,
``accept`` and edits to the input (``BufferImpl.edit_guard``) do nothing,
or refuse the edit, for an actor that may not answer. ``quit`` (C-g) is
never refused. A prompt for an Agent Session is cancelled when the session
ends.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Collection, Sequence
from typing import TYPE_CHECKING, Any

from kelpye.implementations.core.owners import Owner, actor, check_may_ask, run_as, running
from kelpye.interfaces import core_settings
from kelpye.interfaces.runtime.events import PromptChanged
from kelpye.interfaces.text.buffer_type import PROMPT
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.prompt import ANYONE, USER, ActivePrompt, Answerer, Candidate, Candidates, Pick, PromptCancelled

if TYPE_CHECKING:
    from kelpye.implementations.core.buffer import BufferImpl
    from kelpye.implementations.core.clients import ClientState
    from kelpye.implementations.core.core import Core

log = logging.getLogger("kelpye.prompt")

STREAM_INTERVAL = 0.05
"""Seconds between re-rankings while a candidate stream is running."""

_NONE: Any = object()  # no ``selected`` value to restore


class Preempted(Exception):
    """A yielding prompt gave way to another ask."""


class _State:
    def __init__(self, label: str, secret: bool, source: Candidates[Any] | None, require_match: bool,
                 future: asyncio.Future[Pick[Any] | type[Exception]], *, multi: bool = False, actions: Collection[str] = (),
                 filter: bool = True, marked: Sequence[Any] = (), selected: Any = _NONE) -> None:
        self.yields = False
        self.answerer: Answerer = ANYONE
        self.answering: Owner | None = None  # the Agent Session an owner ``answerer`` names
        self.accept_delay = 0.0
        self.accept_at = 0.0
        self.cleared = asyncio.Event()
        self.label = label
        self.secret = secret
        self.source = source
        self.require_match = require_match
        self.multi = multi
        self.actions = frozenset(actions)
        self.filter = filter
        self.future = future
        """The answer, or what ``_ask`` raises instead. Its type, not an
        instance: a raised one kept here would hold, through its traceback,
        every frame it passed and so all the candidates until a full
        garbage collection."""
        self.run = 0  # counts runs of the source; a stale run's results are dropped
        self.pool: list[Candidate[Any]] = []  # what the source gave for this run, in order
        self.pool_ids: set[int] = set()
        self.shown: list[Candidate[Any]] = []  # ranked and capped (copies may carry positions)
        self.origin: list[Candidate[Any]] = []  # the pool candidate behind each of ``shown``
        self.selected: int | None = None
        self.marks: list[Candidate[Any]] = []  # pool candidates, in mark order
        self.want_marked = list(marked)  # values to mark as they arrive (restoring a pick)
        self.want_selected = selected
        self.buffer: BufferImpl | None = None
        self.unlisten: Any = None
        self.owner: Owner | None = running()
        asker = actor()
        self.owner_label = asker.label if asker is not None else None
        self.fetch: asyncio.Task[Any] | None = None  # the running call or stream of the source
        self.flush: asyncio.TimerHandle | None = None  # a pending batch re-rank

    @property
    def loading(self) -> bool:
        return self.fetch is not None and not self.fetch.done()


class PromptImpl:
    """Implements ``Prompt`` for one Client."""

    def __init__(self, core: Core, client: ClientState) -> None:
        self.core = core
        self.client = client
        self._state: _State | None = None
        self._waiting = 0  # asks waiting for a yielding prompt to clear

    @property
    def free(self) -> bool:
        """No prompt is active and no ask is waiting for one to clear."""
        return self._state is None and self._waiting == 0

    @property
    def secret(self) -> bool:
        return self._state is not None and self._state.secret

    @property
    def drops_sent_input(self) -> bool:
        """The active prompt is ``USER``'s: fed keys and submits are dropped."""
        return self._state is not None and self._state.answerer == USER

    @property
    def answering_label(self) -> str | None:
        """The Owner Label of the Agent Session the active prompt is for, drawn as ``for <label>``."""
        s = self._state
        return None if s is None or s.answering is None else s.answering.label or s.answering.name

    @property
    def active(self) -> ActivePrompt | None:
        s = self._state
        if s is None:
            return None
        marked = {id(m) for m in s.marks}
        return ActivePrompt(
            s.label, self.client.layout.prompt_view, s.secret, tuple(s.shown), s.selected,  # type: ignore[arg-type]
            s.require_match, s.owner_label, answerer=s.answerer, multi=s.multi,
            marked=frozenset(i for i, c in enumerate(s.origin) if id(c) in marked),
            marks=len(s.marks), loading=s.loading, total=len(s.pool),
        )

    def input(self) -> str:
        """The input as one line: a newline that got in reads as a space."""
        s = self._state
        if s is None or s.buffer is None:
            return ""
        text = s.buffer.plaintext() if s.secret else str(s.buffer.text)
        return text.replace("\n", " ")

    # --- asking ----------------------------------------------------------------------

    async def read_text(self, label: str, *, initial: str = "", secret: bool = False,
                        answerer: Answerer = ANYONE) -> str:
        pick = await self._ask(label, initial=initial, secret=secret, source=None, require_match=False,
                               answerer=answerer)
        return pick.query

    async def confirm(self, label: str, *, answerer: Answerer = ANYONE) -> bool:
        return await self.choose(label, [Candidate("yes", True), Candidate("no", False)], answerer=answerer)  # type: ignore[return-value]

    async def choose(self, label: str, candidates: Candidates[Any], *, initial: str = "", require_match: bool = True,
                     answerer: Answerer = ANYONE, accept_delay: float = 0.0) -> Any:
        """``accept_delay`` is the core's own (module docstring)."""
        pick = await self.pick(label, candidates, initial=initial, require_match=require_match, answerer=answerer,
                               accept_delay=accept_delay)
        return pick.values[0] if pick.values else pick.query

    async def pick(self, label: str, candidates: Candidates[Any], *, initial: str = "", require_match: bool = True,
                   multi: bool = False, actions: Collection[str] = (), filter: bool = True,
                   marked: Sequence[Any] = (), selected: Any = None, answerer: Answerer = ANYONE,
                   accept_delay: float = 0.0) -> Pick[Any]:
        if marked and not multi:
            raise ValueError("marked needs multi=True")
        return await self._ask(label, initial=initial, secret=False, source=candidates, require_match=require_match,
                               multi=multi, actions=actions, filter=filter, marked=marked,
                               selected=_NONE if selected is None else selected, answerer=answerer,
                               accept_delay=accept_delay)

    async def ask_yielding(self, label: str, candidates: Candidates[Any], *, accept_delay: float) -> Any:
        """``choose`` for the core's own questions: gives way to any other
        ask (raises Preempted), and accepts only after ``accept_delay``.
        """
        if self._waiting:
            raise Preempted()
        pick = await self._ask(label, initial="", secret=False, source=candidates, require_match=True,
                               yields=True, accept_delay=accept_delay)
        return pick.values[0] if pick.values else pick.query

    async def _ask(self, label: str, *, initial: str, secret: bool, source: Candidates[Any] | None,
                   require_match: bool, yields: bool = False, accept_delay: float = 0.0, answerer: Answerer = ANYONE,
                   multi: bool = False, actions: Collection[str] = (), filter: bool = True,
                   marked: Sequence[Any] = (), selected: Any = _NONE) -> Pick[Any]:
        check_may_ask()
        self._answering(answerer)  # raises before waiting for a yielding prompt
        while self._state is not None:
            current = self._state
            if yields or not (current.yields or self._left(current)):
                raise RuntimeError("this Client already has an active prompt")
            if not current.future.done():
                current.future.set_result(Preempted if current.yields else PromptCancelled)
            self._waiting += 1
            try:
                await current.cleared.wait()
            finally:
                self._waiting -= 1
        if self.client.closed:
            raise PromptCancelled()
        answering = self._answering(answerer)  # the session may have ended while waiting
        future: asyncio.Future[Pick[Any] | type[Exception]] = asyncio.get_running_loop().create_future()
        state = _State(label, secret, source, require_match, future, multi=multi, actions=actions,
                       filter=filter, marked=marked, selected=selected)
        state.yields, state.accept_delay = yields, accept_delay
        state.answerer, state.answering = answerer, answering
        state.accept_at = asyncio.get_running_loop().time() + accept_delay
        self._state = state
        view = self.client.layout.prompt_view
        assert view is not None
        if secret:
            buffer = self.core.buffers.create_unowned("*secret*", listed=False, masked=True, history=False, silent=True,
                                                      type=PROMPT)
        else:
            buffer = self.client.prompt_buffer
            buffer.reset_text("")
        view.switch(buffer)
        state.buffer = buffer
        buffer.reset_text(initial)
        view.select(SelectionSet.cursor(Position(initial.count("\n"), len(initial.rpartition("\n")[2]))))
        state.unlisten = buffer.add_listener(lambda batch: self._input_changed())
        buffer.edit_guard = lambda: self._guard(state)
        # Before the prompt shows, so the first key typed already meets these View Types.
        view.set_types(())  # nothing an Agent Session entered while it was idle
        view.take_initial_types()
        self._run_source(state)
        before = self.client.layout.focus_prompt()
        self._changed()
        try:
            with self.core.tracer.span("prompt.wait", owner="core"):
                answer = await self.client.park(future)
            if isinstance(answer, type):
                raise answer()
            return answer
        finally:
            buffer.edit_guard = None
            state.unlisten()
            self._stop_source(state)
            self._state = None
            state.cleared.set()
            if not view.closed:
                view.set_types(())
            if secret:
                view.switch(self.client.prompt_buffer)
                self.core.buffers.close_silently(buffer)
            else:
                buffer.reset_text("")
            self.client.layout.restore_focus(before)
            self._changed()

    def _left(self, s: _State) -> bool:
        """Focus has left ``s`` and the running actor isn't an Agent Session,
        so a new ask replaces it."""
        a = actor()
        return (self._state is s and self.client.layout.active is not self.client.layout.prompt_view
                and (a is None or not a.agent_session))

    def _changed(self) -> None:
        view = self.client.layout.prompt_view
        assert view is not None
        self.core.publish(PromptChanged(scope=view.scope_path, view=view.id))

    def _delay(self, s: _State) -> None:
        if s.accept_delay:
            s.accept_at = asyncio.get_running_loop().time() + s.accept_delay

    def _answering(self, answerer: Answerer) -> Owner | None:
        """The Agent Session an owner ``answerer`` names, None for ``ANYONE``
        and ``USER``. Raises ValueError when no such session is attached."""
        if answerer in (ANYONE, USER):
            return None
        session = next((s for s in self.core.agents.sessions if s.owner.name == answerer), None)
        if session is None:
            raise ValueError(f"answerer {answerer!r:.80} is not 'anyone', 'user' or an attached Agent Session")
        return session.owner

    def _refused(self, s: _State) -> bool:
        """The running actor may not answer ``s``."""
        if s.answerer == ANYONE:
            return False
        a = actor()
        if s.answerer == USER:
            return a is not None and a.agent_session
        return a is None or not a.within(s.answering)

    def _guard(self, s: _State) -> None:
        if self._state is s and self._refused(s):
            who = f"for {self.answering_label}" if s.answering is not None else "for the user to answer"
            raise PermissionError(f"this prompt is {who}; C-g cancels it")

    def ended(self, session: Owner) -> None:
        """An Agent Session ended: a prompt for it is cancelled."""
        s = self._state
        if s is not None and s.answering is session and not s.future.done():
            s.future.set_result(PromptCancelled)

    def _input_changed(self) -> None:
        s = self._state
        if s is None:
            return
        self._delay(s)
        s.want_selected = _NONE
        if callable(s.source):
            self._run_source(s)  # a new call for the new input
        else:
            self._rank(s, keep=False)
        self._changed()

    # --- the source ------------------------------------------------------------------

    def _run_source(self, s: _State) -> None:
        """Start a run of ``s.source`` for the current input; a list is ranked at once."""
        self._stop_source(s)
        s.run += 1
        s.pool, s.pool_ids = [], set()
        source = s.source
        if source is None:
            self._rank(s, keep=False)
        elif isinstance(source, Sequence):
            self._add(s, source)
            self._rank(s, keep=False)
        else:
            self._rank(s, keep=False)
            s.fetch = self.core.spawn(self._consume(s, s.run, source), owner=s.owner, name="prompt candidates")

    def _stop_source(self, s: _State) -> None:
        if s.fetch is not None:
            s.fetch.cancel()
            s.fetch = None
        if s.flush is not None:
            s.flush.cancel()
            s.flush = None

    async def _consume(self, s: _State, run: int, source: Any) -> None:
        """Run one call of ``source`` (or the stream itself) into ``s.pool``."""

        def current() -> bool:
            return self._state is s and s.run == run

        stream: Any = None
        try:
            found = source(self.input()) if callable(source) else source
            if inspect.isawaitable(found):
                found = await found
            if not hasattr(found, "__aiter__"):
                if current():
                    self._add(s, found)
                return
            stream = aiter(found)
            async for candidate in stream:
                if not current():
                    return
                self._add(s, (candidate,))
                if s.flush is None:
                    s.flush = asyncio.get_running_loop().call_later(STREAM_INTERVAL, self._batch, s)
        finally:
            close = getattr(stream, "aclose", None)
            if close is not None:
                await close()
            if current():
                s.fetch = None  # finished: no longer loading
                self._batch(s)

    def _batch(self, s: _State) -> None:
        """Re-rank after candidates arrived, keeping the selection."""
        if s.flush is not None:
            s.flush.cancel()
            s.flush = None
        if self._state is s:
            self._rank(s, keep=True)
            self._changed()

    def _add(self, s: _State, found: Sequence[Candidate[Any]]) -> None:
        for c in found:
            if not isinstance(c, Candidate):
                raise TypeError(f"a prompt candidate must be a Candidate, not {type(c).__name__}")
            s.pool.append(c)
            s.pool_ids.add(id(c))
            if s.multi:
                self._remark(s, c)

    def _remark(self, s: _State, c: Candidate[Any]) -> None:
        """``c`` takes over the mark of an equal candidate from an earlier
        run, or a mark asked for with ``pick(marked=...)``."""
        for i, m in enumerate(s.marks):
            if id(m) not in s.pool_ids and m.label == c.label and _equal(m.value, c.value):
                s.marks[i] = c
                return
        for i, v in enumerate(s.want_marked):
            if _equal(v, c.value):
                del s.want_marked[i]
                s.marks.append(c)
                return

    # --- ranking ---------------------------------------------------------------------

    def _rank(self, s: _State, *, keep: bool) -> None:
        """Rank the pool for the input. ``keep``: the input didn't change,
        so the selected candidate stays selected."""
        before = s.origin[s.selected] if keep and s.selected is not None and s.selected < len(s.origin) else None
        scope = self.client.layout.prompt_view
        limit = self.core.settings.get(core_settings.PROMPT_MAX_CANDIDATES)
        text = self.input()
        if s.filter:
            shown = self._ranked(text, s.pool, limit, scope)
        else:
            shown = s.pool[:limit]
        s.shown = shown
        s.origin = _origins(shown, s.pool, s.pool_ids)
        s.selected = None
        if before is not None:
            s.selected = next((i for i, c in enumerate(s.origin) if c is before), None)
        if s.want_selected is not _NONE:
            s.selected = next((i for i, c in enumerate(s.origin) if _equal(c.value, s.want_selected)), s.selected)
        if s.selected is None and s.shown and s.require_match:
            s.selected = 0

    def _ranked(self, text: str, pool: list[Candidate[Any]], limit: int, scope: Any) -> list[Candidate[Any]]:
        rank = self.core.settings.get(core_settings.PROMPT_RANK, scope)
        if rank is None:
            return [c for c in pool if c.label.startswith(text)][:limit]
        owner = self.core.settings.setter(core_settings.PROMPT_RANK, scope)
        try:
            with run_as(owner), self.core.tracer.span("prompt.rank", owner=owner.name if owner else "core",
                                                      candidates=len(pool)):
                return list(rank(text, pool, limit))[:limit]
        except Exception:  # noqa: BLE001 - a failing ranker falls back to the core's prefix match
            log.warning("prompt.rank failed", exc_info=True)
            return [c for c in pool if c.label.startswith(text)][:limit]

    # --- answering ---------------------------------------------------------------------

    def move(self, delta: int) -> None:
        s = self._state
        if s is None or not s.shown or self._refused(s):
            return
        s.want_selected = _NONE
        s.selected = ((s.selected if s.selected is not None else -1 if delta > 0 else 0) + delta) % len(s.shown)
        self._delay(s)
        self._changed()

    def select(self, index: int) -> None:
        s = self._state
        if s is None or not s.shown or self._refused(s):
            return
        n = len(s.shown)
        s.want_selected = _NONE
        s.selected = min(max(index + n if index < 0 else index, 0), n - 1)
        self._delay(s)
        self._changed()

    def toggle_mark(self) -> None:
        s = self._state
        if s is None or not s.multi or s.selected is None or s.selected >= len(s.origin) or self._refused(s):
            return
        c = s.origin[s.selected]
        for i, m in enumerate(s.marks):
            if m is c:
                del s.marks[i]
                break
        else:
            s.marks.append(c)
        self._changed()

    def accept(self, action: str | None = None) -> None:
        s = self._state
        if s is None or s.future.done() or self._refused(s):
            return
        if action is not None and action not in s.actions:
            raise ValueError(f"this prompt has no action {action!r}")
        if asyncio.get_running_loop().time() < s.accept_at:
            return  # too soon after the prompt appeared or changed (accept_delay)
        if s.marks:
            values = tuple(m.value for m in s.marks)
        elif s.selected is not None and s.selected < len(s.shown):
            values = (s.shown[s.selected].value,)
        else:
            values = ()
        if not values and action is None and s.require_match and s.source is not None:
            return
        s.future.set_result(Pick(values, action, self.input()))

    def cancel(self) -> None:
        self.quit()

    def quit(self) -> None:
        """C-g: end the active prompt with PromptCancelled."""
        s = self._state
        if s is not None and not s.future.done():
            s.future.set_result(PromptCancelled)


def _origins(shown: Sequence[Candidate[Any]], pool: Sequence[Candidate[Any]], ids: set[int]) -> list[Candidate[Any]]:
    """The pool candidate behind each shown one: itself, or the one a ranker
    copied (same label and value object) to set ``positions``."""
    if all(id(c) in ids for c in shown):
        return list(shown)
    by_key: dict[tuple[str, int], list[Candidate[Any]]] = {}
    for c in reversed(pool):
        by_key.setdefault((c.label, id(c.value)), []).append(c)
    out = []
    for c in shown:
        if id(c) in ids:
            out.append(c)
            continue
        same = by_key.get((c.label, id(c.value)))
        out.append(same.pop() if same else c)
    return out


def _equal(a: Any, b: Any) -> bool:
    try:
        return a is b or bool(a == b)
    except Exception:  # noqa: BLE001 - values with odd equality aren't equal
        return False
