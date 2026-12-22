"""One Thread's state, and how a backend's updates fold into its entries:
chunks of one message append to it, a tool call's reports patch it by its
id, and a turn's plan is replaced whole."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from itertools import count

from kelpye.implementations.threads.backend import ToolPatch
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.agent_threads import (
    AgentMessage,
    Entry,
    EntryBody,
    EntryId,
    EntryKind,
    Notice,
    NoticeLevel,
    Plan,
    PlanItem,
    Queued,
    StopReason,
    Thought,
    ThreadCommand,
    ThreadId,
    ThreadInfo,
    ThreadOption,
    ThreadState,
    ThreadUpdate,
    ToolCall,
    ToolKind,
    ToolStatus,
    Turn,
    TurnId,
    Usage,
    UserMessage,
)
from kelpye.interfaces.runtime.content import Capabilities

_MESSAGES: dict[EntryKind, Callable[[str], EntryBody]] = {
    EntryKind.USER_MESSAGE: UserMessage, EntryKind.AGENT_MESSAGE: AgentMessage, EntryKind.THOUGHT: Thought}
_UNFINISHED = frozenset({ToolStatus.PENDING, ToolStatus.IN_PROGRESS, ToolStatus.PAUSED})

type Changed = Callable[[ThreadModel, Sequence[Entry], Sequence[Turn]], None]


class ThreadModel:
    """``changed`` is called with the entries and turns each change made or
    replaced, and with neither when only the info changed."""

    def __init__(self, id: ThreadId, server: str, cwd: Location, created: float, changed: Changed, *,
                 acp_session: str | None = None, title: str | None = None) -> None:
        self.id = id
        self.server = server
        self.cwd = cwd
        self.created = created
        self.updated = created
        self.acp_session = acp_session
        self.title = title
        self.state = ThreadState.ENDED
        self.session: str | None = None
        self.label: str | None = None
        self.options: tuple[ThreadOption, ...] = ()
        self.capabilities = Capabilities()
        self.commands: tuple[ThreadCommand, ...] = ()
        self.usage: Usage | None = None
        self.queue: tuple[Queued, ...] = ()
        self.entries: dict[EntryId, Entry] = {}
        self.turns: dict[TurnId, Turn] = {}
        self.turn: TurnId | None = None  # the running turn
        self._changed = changed
        self._numbers = count(1)
        self._message: tuple[EntryId, str | None] | None = None  # the message chunks append to
        self._tools: dict[str, EntryId] = {}
        self._plan: EntryId | None = None

    # --- reading ---------------------------------------------------------------------------

    def info(self) -> ThreadInfo:
        return ThreadInfo(self.id, self.server, self.cwd, self.state, self.created, self.updated, self.title,
                          self.session, self.label, self.acp_session, len(self.turns), self.options,
                          self.capabilities, self.commands, self.usage, self.queue)

    def snapshot(self, seq: int) -> ThreadUpdate:
        return ThreadUpdate(seq, self.info(), tuple(self.entries.values()), tuple(self.turns.values()))

    # --- changing -----------------------------------------------------------------------------

    def _put(self, entry: Entry) -> Entry:
        self.entries[entry.id] = entry
        self.updated = time.time()
        self._changed(self, (entry,), ())
        return entry

    def add(self, body: EntryBody) -> Entry:
        self._message = None
        return self._put(Entry(EntryId(f"e{next(self._numbers)}"), self.turn, time.time(), body))

    def replace(self, id: EntryId, body: EntryBody) -> Entry:
        return self._put(replace(self.entries[id], body=body))

    def message(self, kind: EntryKind, text: str, message_id: str | None = None) -> Entry:
        last = self._message
        if last is not None and last[1] == message_id:
            entry = self.entries[last[0]]
            if entry.kind is kind and entry.turn == self.turn:
                body = entry.body
                assert isinstance(body, (UserMessage, AgentMessage, Thought))
                return self._put(replace(entry, body=replace(body, text=body.text + text)))
        entry = self.add(_MESSAGES[kind](text))
        self._message = (entry.id, message_id)
        return entry

    def tool(self, patch: ToolPatch) -> Entry:
        known = self._tools.get(patch.call_id)
        if known is None or known not in self.entries:
            body = ToolCall(patch.call_id, patch.tool or ToolKind.OTHER, patch.title or "",
                            patch.status or ToolStatus.PENDING, patch.locations or (), patch.content or ())
            entry = self.add(body)
            self._tools[patch.call_id] = entry.id
            return entry
        old = self.entries[known].body
        assert isinstance(old, ToolCall)
        p = patch
        return self.replace(known, ToolCall(
            old.call_id, p.tool if p.tool is not None else old.tool, p.title if p.title is not None else old.title,
            p.status if p.status is not None else old.status,
            p.locations if p.locations is not None else old.locations,
            p.content if p.content is not None else old.content))

    def plan(self, items: Iterable[PlanItem]) -> Entry:
        body = Plan(tuple(items))
        if self._plan is not None and self._plan in self.entries and self.entries[self._plan].turn == self.turn:
            return self.replace(self._plan, body)
        entry = self.add(body)
        self._plan = entry.id
        return entry

    def notice(self, level: NoticeLevel, text: str) -> Entry:
        return self.add(Notice(level, text))

    def set_info(self, **changes: object) -> None:
        """Set attributes of the info (``state``, ``title``, ``options``, ...)."""
        if all(getattr(self, k) == v for k, v in changes.items()):
            return
        for k, v in changes.items():
            setattr(self, k, v)
        self.updated = time.time()
        self._changed(self, (), ())

    def begin(self, turn: Turn) -> None:
        self.turn = turn.id
        self.turns[turn.id] = turn
        self._message = None
        self.updated = time.time()
        self._changed(self, (), (turn,))

    def end(self, stop: StopReason) -> Turn | None:
        """End the running turn; a cancelled or broken one cancels its unfinished tool calls."""
        id = self.turn
        if id is None:
            return None
        if stop in (StopReason.CANCELLED, StopReason.DISCONNECTED, StopReason.ERROR):
            for call_id, entry_id in list(self._tools.items()):
                body = self.entries[entry_id].body if entry_id in self.entries else None
                if isinstance(body, ToolCall) and body.status in _UNFINISHED and self.entries[entry_id].turn == id:
                    self.replace(entry_id, replace(body, status=ToolStatus.CANCELLED))
        turn = replace(self.turns[id], ended=time.time(), stop=stop)
        self.turns[id] = turn
        self.turn = None
        self._message = None
        self.updated = time.time()
        self._changed(self, (), (turn,))
        return turn

    def restore(self, entries: Iterable[Entry], turns: Iterable[Turn]) -> None:
        """Entries and turns read back from the store, without reporting them."""
        for turn in turns:
            self.turns[turn.id] = turn
        for entry in entries:
            self.entries[entry.id] = entry
            if isinstance(entry.body, ToolCall):
                self._tools[entry.body.call_id] = entry.id
        numbers = [int(i[1:]) for i in self.entries if i[1:].isdigit()]
        self._numbers = count(max(numbers, default=0) + 1)
