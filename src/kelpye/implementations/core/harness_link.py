"""The link between a launched Agent Session and what an adapter runs inside its
harness (``HARNESS_SYNC``, ``runtime/harness.py``): the state it reports, and
questions handed to its own queue.

The adapter's side repeats one call that says all it knows and is held until
there is something to tell it, so a lost connection or a retry needs nothing
special. A question is offered first and given only to a call that takes it.
Until then it can still be pasted instead; once taken it is pasted only if the
adapter says it never entered, so it never arrives both ways. If the adapter
goes away in between, nobody knows, and the user is told.

It lives in the core, so a Reload doesn't touch it. What it is told comes from
a program the agent can imitate: it is shown to the user and decides nothing.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass
from enum import Enum, auto
from itertools import count
from typing import TYPE_CHECKING

from kelpye.implementations.core.harnesses import clean_prompt
from kelpye.interfaces.config.scope import GLOBAL_PATH
from kelpye.interfaces.runtime.agent import HarnessStateChanged
from kelpye.interfaces.runtime.agent_sessions import Delivery, HarnessState
from kelpye.interfaces.runtime.harness import HARNESS_SYNC, MAX_PROMPT
from kelpye.interfaces.runtime.terminal import TerminalState, display
from kelpye.interfaces.ui.agent import Audience, Json, JsonObject, ToolResult, ToolSpec, check_args
from kelpye.interfaces.ui.notification import Level, NotificationId

if TYPE_CHECKING:
    from kelpye.implementations.core.agents import LiveSession, SessionChannel

HOLD_SECONDS = 45.0
"""How long a call is held; a harness gives a tool about a minute."""
TAKE_SECONDS = 2.0
"""How long an offered question waits to be taken before it is pasted, and how
long after its last call the adapter still counts as there."""
LOST_SECONDS = 15.0
"""How long after its last call the adapter counts as gone."""
SILENT_SECONDS = 20.0
"""How long after a harness connects its adapter has to make a first call."""
PASTE_SECONDS = 5.0
"""How long a harness that is still starting has to turn bracketed paste on."""

_UNKNOWN = "Can't tell whether this question was sent; look before asking again:"

_ID: dict[str, Json] = {"type": "string", "minLength": 1, "maxLength": 64}
SYNC = ToolSpec(HARNESS_SYNC, "What this harness is doing, answered with the user's next question for it.", {
    "type": "object",
    "properties": {
        "load": {**_ID, "description": "One run of the adapter's code."},
        "seq": {"type": "integer", "minimum": 1, "description": "Counts that run's calls."},
        "state": {"type": "string", "enum": [s.value for s in HarnessState]},
        "take": {"type": ["string", "null"], "maxLength": 64, "description": "The offered question it takes."},
        "done": {"type": "array", "maxItems": 64, "items": {
            "type": "object", "properties": {"id": _ID, "entered": {
                "type": ["boolean", "null"], "description": "Null when it can't tell."}},
            "required": ["id", "entered"], "additionalProperties": False}},
    },
    "required": ["load", "seq", "state", "take", "done"], "additionalProperties": False,
}, audience=Audience.HARNESS)


class _Stage(Enum):
    OFFERED = auto()
    TAKEN = auto()  # given to the adapter, which hasn't said whether it entered


@dataclass(eq=False, slots=True)
class _Question:
    id: str
    text: str
    taken: asyncio.Future[None]
    stage: _Stage = _Stage.OFFERED


class HarnessLink:
    """One launched session's. ``linked``: its adapter calls ``HARNESS_SYNC``."""

    def __init__(self, session: LiveSession) -> None:
        self._session = session
        self._core = session.manager.core
        self.linked = False
        self.picking = False  # it opens on its list of conversations, for as long as the user likes
        self.state: HarnessState | None = None
        self._questions: list[_Question] = []  # oldest first
        self._ids = count(1)
        self._load = ""
        self._replaced: deque[str] = deque(maxlen=64)  # earlier runs of the adapter's code
        self._seq = 0
        self._held: asyncio.Future[None] | None = None
        self._via: SessionChannel | None = None  # what the held call came through
        self._seen = -LOST_SECONDS
        self._lost: asyncio.TimerHandle | None = None
        self._silent: asyncio.TimerHandle | None = None
        self._warned: NotificationId | None = None  # that the adapter never called

    # --- the adapter's call -----------------------------------------------------------------------------

    async def sync(self, args: JsonObject, via: SessionChannel) -> ToolResult:
        """One ``HARNESS_SYNC`` call. Raises ValueError for bad ``args``."""
        a = check_args(SYNC.input_schema, args)
        load, seq, take, done = a["load"], a["seq"], a["take"], a["done"]
        assert isinstance(load, str) and isinstance(seq, int) and isinstance(done, (list, tuple))
        if load in self._replaced:
            raise ValueError("a newer run of the adapter's code has taken over")  # an error, so it slows down
        if self._silent is not None:
            self._silent.cancel()
        if self._warned is not None:
            self._core.notifications.acknowledge(self._core.owner, self._warned)
            self._warned = None
        if load != self._load:
            if self._load:
                self._replaced.append(self._load)
            self._load, self._seq = load, 0
            self._unconfirmed(_UNKNOWN)
        self._there()
        for d in done:
            assert isinstance(d, dict)
            entered = d["entered"]
            self._settle(str(d["id"]), entered=entered if isinstance(entered, bool) else None)
        newest = seq > self._seq
        if newest:  # a delayed older call says nothing new
            self._seq = seq
            self._become(HarnessState(str(a["state"])))
            self.release()
        given = self._give(take) if isinstance(take, str) else None
        if newest and given is None and self._offer() is None:
            await self._hold(via)
        return _answer(self._offer(), given)

    def connected(self) -> None:
        """The harness reached kelpye: its adapter should call soon, unless the user is ``picking``."""
        if self.linked and not self.picking and not self._load and self._silent is None:
            self._silent = asyncio.get_running_loop().call_later(SILENT_SECONDS, self._never_called)

    def _never_called(self) -> None:
        name = self._session.name
        text = (f"{name} isn't running kelpye's add-on (too old, or its hooks are turned off): questions wait in "
                "its input for you to send, and its state isn't shown")
        self._session.log.note(text)
        self._warned = self._core.notifications.notify(
            self._core.owner, text, Level.WARNING, key=f"harness {name} silent").id

    async def _hold(self, via: SessionChannel) -> None:
        held = self._held = asyncio.get_running_loop().create_future()
        self._via = via
        if self._lost is not None:
            self._lost.cancel()
        try:
            await asyncio.wait({held}, timeout=HOLD_SECONDS)
        finally:
            if self._held is held:
                self._held = self._via = None
            if not self._session.closed:
                self._there()

    def release(self, via: SessionChannel | None = None) -> None:
        """Answer the held call, if there is one (and it came through ``via``)."""
        if self._held is not None and (via is None or via is self._via):
            if not self._held.done():
                self._held.set_result(None)
            self._held = self._via = None

    def _there(self) -> None:
        self._seen = time.monotonic()
        if self._lost is not None:
            self._lost.cancel()
        self._lost = asyncio.get_running_loop().call_later(LOST_SECONDS, self._gone)

    def _gone(self) -> None:
        if self._held is None:
            self._become(None)
            self._unconfirmed(_UNKNOWN)

    def close(self) -> None:
        """The session ended."""
        for timer in (self._lost, self._silent):
            if timer is not None:
                timer.cancel()
        self.release()
        self._unconfirmed("It ended before it could say whether this question was sent:")
        for q in self._questions:  # still offered: asking fails, as pasting now would
            if not q.taken.done():
                q.taken.set_result(None)
        self._questions.clear()

    def _become(self, state: HarnessState | None) -> None:
        if state is self.state:
            return
        previous, self.state = self.state, state
        s = self._session
        self._core.publish(HarnessStateChanged(scope=GLOBAL_PATH, session=s.id, state=state, previous=previous),
                           source=s.owner.name)
        self._core.invalidate()

    # --- questions --------------------------------------------------------------------------------------

    async def ask(self, text: str, *, direct: bool) -> Delivery:
        """Hand ``text`` to the harness's queue if ``direct`` and it takes it, else paste it."""
        if self.linked and direct and (self._held is not None or time.monotonic() - self._seen < TAKE_SECONDS):
            q = _Question(f"q{next(self._ids)}", clean_prompt(text), asyncio.get_running_loop().create_future())
            self._questions.append(q)
            self.release()
            await asyncio.wait({q.taken}, timeout=TAKE_SECONDS)
            if q.stage is _Stage.TAKEN:
                return Delivery.QUEUED
            if q in self._questions:
                self._questions.remove(q)
            self._note(q, "wasn't taken in time, so it is pasted")
        await self.paste(text)
        return Delivery.PASTED

    def _offer(self) -> str | None:
        return next((q.id for q in self._questions if q.stage is _Stage.OFFERED), None)

    def _give(self, id: str) -> _Question | None:
        """The question the adapter takes; again if its answer to an earlier call was lost."""
        q = next((q for q in self._questions if q.id == id), None)
        if q is not None and q.stage is _Stage.OFFERED:
            q.stage = _Stage.TAKEN
            if not q.taken.done():
                q.taken.set_result(None)
            self._note(q, f"taken, {len(q.text)} characters")
        return q

    def _settle(self, id: str, *, entered: bool | None) -> None:
        q = next((q for q in self._questions if q.id == id and q.stage is _Stage.TAKEN), None)
        if q is None:
            return
        if entered is None:
            self._unconfirmed(_UNKNOWN, only=q)
            return
        self._questions.remove(q)
        self._note(q, "entered" if entered else "dropped by the harness")
        if not entered:
            self._core.spawn_detached(self._paste_back(q), name=f"paste {self._session.label} {q.id}")

    async def _paste_back(self, q: _Question) -> None:
        try:
            await self.paste(q.text)
        except ValueError:
            self._tell(q, f"It ended before this question was sent:{q.text}", Level.WARNING)
        else:
            self._tell(q, "Your question wasn't sent. It is in the input: press Enter to send it.", Level.INFO)

    def _unconfirmed(self, why: str, *, only: _Question | None = None) -> None:
        """Tell the user of the taken questions nobody will hear about again."""
        for q in [q for q in self._questions if q.stage is _Stage.TAKEN and (only is None or q is only)]:
            self._questions.remove(q)
            self._note(q, "taken, but whether it entered is unknown")
            self._tell(q, why + q.text, Level.WARNING)

    def _tell(self, q: _Question, text: str, level: Level) -> None:
        label = self._session.label
        self._core.notifications.notify(self._core.owner, f"{label}: {text}"[:4000], level, key=f"{label} {q.id}")

    def _note(self, q: _Question, what: str) -> None:
        if not self._session.closed:  # its log is closed too
            self._session.log.note(f"question {q.id}: {what}")

    async def paste(self, text: str) -> None:
        """Type ``text`` into the harness as a paste, never with Enter. One that
        never turns bracketed paste on gets it on one line, as each newline
        would be an Enter to it. Raises ValueError once it has ended."""
        terminal = self._core.agent_sessions.terminal(self._session.id)
        with self._core.tracer.span("agent.paste", owner=self._session.owner.name, event=None):
            clean = display(text, MAX_PROMPT, keep="\n\t")
            for _ in range(int(PASTE_SECONDS / 0.05)):
                if self._session.closed or terminal is None or (r := terminal.reader) is not None and r.modes.bracketed_paste:
                    break
                await asyncio.sleep(0.05)
            reader = terminal.reader if terminal is not None else None
            if self._session.closed or terminal is None or reader is None \
                    or terminal.state is not TerminalState.RUNNING:
                raise ValueError(f"{self._session.label} has ended")
            terminal.send(reader.encode_paste(clean if reader.modes.bracketed_paste else " ".join(clean.split())))


def _answer(offer: str | None, given: _Question | None) -> ToolResult:
    question: Json = {"id": given.id, "text": given.text} if given is not None else None
    return ToolResult.json({"offer": offer, "question": question})


__all__ = ["SYNC", "HarnessLink"]
