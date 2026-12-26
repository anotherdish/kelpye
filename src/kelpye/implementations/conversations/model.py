"""One session's state, and how a backend's updates fold into its entries:
chunks of one message append to it, a tool call's reports patch it by its
id, and a turn's plan is replaced whole.

The conversation stands after ``head``. Each of the agent's sessions ends
somewhere (``tips``): one that ends at ``head`` is continued by reopening it;
any other place needs a fork, at the cursor the agent named there."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import count

from kelpye.implementations.conversations.backend import ToolPatch
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.agent_sessions import (
    AgentCommand,
    AgentMessage,
    AgentOption,
    AgentSessionInfo,
    Conversation,
    Entry,
    EntryBody,
    EntryId,
    EntryKind,
    FileCheckpoint,
    ForkPoint,
    Live,
    Notice,
    NoticeLevel,
    Plan,
    PlanItem,
    Queued,
    SessionId,
    SessionState,
    SessionUpdate,
    StopReason,
    Thought,
    ToolCall,
    ToolKind,
    ToolStatus,
    TreeId,
    Turn,
    TurnId,
    Usage,
    UserMessage,
)
from kelpye.interfaces.runtime.content import Capabilities

_MESSAGES: dict[EntryKind, Callable[[str], EntryBody]] = {
    EntryKind.USER_MESSAGE: UserMessage, EntryKind.AGENT_MESSAGE: AgentMessage, EntryKind.THOUGHT: Thought}
_UNFINISHED = frozenset({ToolStatus.PENDING, ToolStatus.IN_PROGRESS, ToolStatus.PAUSED})

type Changed = Callable[[ConversationModel, Sequence[Entry], Sequence[Turn]], None]


@dataclass(frozen=True, slots=True)
class FilesUndo:
    """The last restore: the files ``before`` and ``after`` it, and the Turn they stood after."""

    before: TreeId
    after: TreeId
    files_at: TurnId | None


@dataclass(frozen=True, slots=True)
class Place:
    """Where a session stands: its conversation after ``head``, where ``acp_session`` ends if one does, and
    its files after ``files_at``."""

    head: TurnId | None = None
    acp_session: str | None = None
    root_fork: ForkPoint | None = None
    files_at: TurnId | None = None
    undo: FilesUndo | None = None


class ConversationModel:
    """``changed`` is called with the entries and turns each change made or
    replaced, and with neither when only the info changed."""

    def __init__(self, id: SessionId, server: str, directory: Location, created: float, changed: Changed, *,
                 acp_session: str | None = None, title: str | None = None) -> None:
        self.id = id
        self.server = server
        self.directory = directory
        self.created = created
        self.updated = created
        self.tips: dict[str, TurnId | None] = {acp_session: None} if acp_session is not None else {}
        self.head: TurnId | None = None
        self.root_fork: ForkPoint | None = None  # where replayed history ends
        self.files_at: TurnId | None = None
        self.undo: FilesUndo | None = None
        self.title = title
        self.state = SessionState.ENDED
        self.live: Live | None = None
        self.trusted = False  # whether its Workspace was, when it last became live
        self.options: tuple[AgentOption, ...] = ()
        self.capabilities = Capabilities()
        self.commands: tuple[AgentCommand, ...] = ()
        self.usage: Usage | None = None
        self.queue: tuple[Queued, ...] = ()
        self.mcp_servers: tuple[str, ...] = ()
        self.entries: dict[EntryId, Entry] = {}
        self.turns: dict[TurnId, Turn] = {}
        self.turn: TurnId | None = None  # the running turn
        self._changed = changed
        self._numbers = count(1)
        self._message: tuple[EntryId, str | None] | None = None  # the message chunks append to
        self._tools: dict[str, EntryId] = {}
        self._plan: EntryId | None = None
        self._answered = False  # the agent said or did something in the running turn
        self._fresh = False  # and named a cursor since

    # --- reading ---------------------------------------------------------------------------

    def info(self) -> AgentSessionInfo:
        return AgentSessionInfo(
            self.id, self.server, self.directory, self.state, self.created, self.updated, self.title, live=self.live,
            conversation=Conversation(tuple(self.tips), len(self.turns), self.head, self.files_at,
                                      self.undo is not None, self.options, self.capabilities, self.commands,
                                      self.usage, self.queue, self.mcp_servers))

    def snapshot(self, seq: int) -> SessionUpdate:
        return SessionUpdate(seq, self.info(), tuple(self.entries.values()), tuple(self.turns.values()))

    # --- changing -----------------------------------------------------------------------------

    def _put(self, entry: Entry) -> Entry:
        self.entries[entry.id] = entry
        self.updated = time.time()
        self._changed(self, (entry,), ())
        return entry

    def add(self, body: EntryBody) -> Entry:
        self._message = None
        return self._put(Entry(EntryId(f"e{next(self._numbers)}"), self.turn, time.time(), body,
                               None if self.turn is not None else self.head))

    def replace(self, id: EntryId, body: EntryBody) -> Entry:
        return self._put(replace(self.entries[id], body=body))

    def message(self, kind: EntryKind, text: str, message_id: str | None = None) -> Entry:
        self._heard()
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
        self._heard()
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
        self._heard()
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

    # --- the tree of turns --------------------------------------------------------------------

    def session_at(self, at: TurnId | None) -> str | None:
        """The agent's session that ends at ``at``, the latest if several do."""
        return next((s for s, tip in reversed(self.tips.items()) if tip == at), None)

    def fork_at(self, at: TurnId | None) -> ForkPoint | None:
        return self.turns[at].fork if at is not None else self.root_fork

    @property
    def place(self) -> Place:
        return Place(self.head, self.session_at(self.head), self.root_fork, self.files_at, self.undo)

    @property
    def replayed(self) -> bool:
        """Whether history from before kelpye's first turn stands at the start."""
        return any(e.turn is None and e.after is None and e.kind is not EntryKind.NOTICE for e in self.entries.values())

    def can_go(self, at: TurnId | None) -> bool:
        return (self.session_at(at) is not None or self.fork_at(at) is not None
                or at is None and not self.replayed)

    def opened(self, acp_session: str) -> None:
        """``acp_session`` now ends at ``head``."""
        self.tips.pop(acp_session, None)
        self.tips[acp_session] = self.head
        self._changed(self, (), ())

    def cursor(self, at: ForkPoint, can_fork: bool) -> None:
        """The agent named ``at``: the end of the running turn so far, or,
        before the agent answers in it, of the one before."""
        if not can_fork:
            gone = [t for t in self.turns.values() if t.fork == at]
            self.root_fork = None if self.root_fork == at else self.root_fork
        else:
            place = self.turn if self.turn is not None else self.head
            if self.turn is not None and not self._answered:
                place = self.turns[self.turn].parent
                if self.fork_at(place) is not None:
                    return
            self._fresh = place == self.turn
            if place is None:
                self.root_fork = at
                self._changed(self, (), ())
                return
            gone = [self.turns[place]]
        turns = [replace(t, fork=at if can_fork else None) for t in gone]
        self.turns.update((t.id, t) for t in turns)
        if turns:
            self._changed(self, (), turns)

    def _heard(self) -> None:
        """The agent said or did something: a cursor it named before that isn't the turn's end."""
        self._answered = True
        self._fresh = False

    def begin(self, turn: Turn) -> None:
        self.turn = self.head = self.files_at = turn.id
        self.undo = None
        self._answered = self._fresh = False
        self.turns[turn.id] = turn
        if turn.acp_session is not None:
            self.tips[turn.acp_session] = turn.id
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
        turn = replace(self.turns[id], ended=time.time(), stop=stop, fork=self.turns[id].fork if self._fresh else None)
        self.turns[id] = turn
        self.turn = None
        self._message = None
        self.updated = time.time()
        self._changed(self, (), (turn,))
        return turn

    def moved_files(self, at: TurnId | None, undo: FilesUndo | None) -> None:
        self.files_at = at
        self.undo = undo
        self._changed(self, (), ())

    def checkpoint(self, turn: TurnId, files: FileCheckpoint) -> None:
        self.turns[turn] = replace(self.turns[turn], files=files)
        self._changed(self, (), (self.turns[turn],))

    def restore(self, entries: Iterable[Entry], turns: Iterable[Turn], tips: Mapping[str, TurnId | None],
                place: Place) -> None:
        """What the store kept, without reporting it."""
        self.tips = dict(tips)
        self.head = place.head
        self.root_fork = place.root_fork
        self.files_at = place.files_at
        self.undo = place.undo
        for turn in turns:
            self.turns[turn.id] = turn
        for entry in entries:
            self.entries[entry.id] = entry
            if isinstance(entry.body, ToolCall):
                self._tools[entry.body.call_id] = entry.id
        numbers = [int(i[1:]) for i in self.entries if i[1:].isdigit()]
        self._numbers = count(max(numbers, default=0) + 1)
