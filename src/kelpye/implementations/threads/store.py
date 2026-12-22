"""Kept Threads: ``$XDG_STATE_HOME/kelpye/threads/<thread>.jsonl``, one
append-only file per Thread, readable only by the user.

Line 1 is ``{"v": 1, "type": "thread", "id", "server", "cwd",
"acp_session", "created"}``; then ``entry`` records (the latest for an id
wins), ``turn`` records (likewise), ``title`` and ``session`` (a new ACP
session id). A file stops growing at ``MAX_FILE_BYTES``. A torn or unreadable
line is skipped. What an LLM Context sent is never in an entry, so never
here.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.agent_threads import (
    AgentMessage,
    Diff,
    Entry,
    EntryBody,
    EntryId,
    EntryKind,
    ForkPoint,
    Notice,
    NoticeLevel,
    PermissionAsk,
    PermissionOutcome,
    Plan,
    PlanItem,
    PlanPriority,
    StopReason,
    Thought,
    ThreadId,
    ToolCall,
    ToolContent,
    ToolKind,
    ToolLocation,
    ToolStatus,
    Turn,
    TurnId,
    UserMessage,
)
from kelpye.interfaces.runtime.content import Lines, Mention, TextPart
from kelpye.interfaces.runtime.events import EventId

log = logging.getLogger("kelpye.threads")

VERSION = 1
MAX_FILE_BYTES = 16 * 1024 * 1024
THREAD_ID = re.compile(r"t[0-9a-f]{12}")


# --- records --------------------------------------------------------------------------------


def _content(c: ToolContent) -> dict[str, Any]:
    if isinstance(c, Diff):
        return {"type": "diff", "path": c.path, "old": c.old, "new": c.new}
    return {"type": "text", "text": c.text}


def _mention(m: Mention) -> dict[str, Any]:
    return {"start": m.start, "end": m.end, "location": m.location.uri(),
            "lines": [m.lines.first, m.lines.last] if m.lines is not None else None}


def _body(body: EntryBody) -> dict[str, Any]:
    match body:
        case UserMessage():
            out: dict[str, Any] = {"text": body.text, "context": body.context,
                                   "context_titles": list(body.context_titles),
                                   "mentions": [_mention(m) for m in body.mentions]}
        case AgentMessage() | Thought():
            out = {"text": body.text}
        case ToolCall():
            out = {"call_id": body.call_id, "tool": body.tool.value, "title": body.title,
                   "status": body.status.value,
                   "locations": [{"path": loc.path, "line": loc.line} for loc in body.locations],
                   "content": [_content(c) for c in body.content]}
        case Plan():
            out = {"items": [{"text": i.text, "done": i.done, "priority": i.priority.value} for i in body.items]}
        case PermissionAsk():
            out = {"call_id": body.call_id, "permission": body.permission, "title": body.title,
                   "outcome": body.outcome.value if body.outcome is not None else None}
        case Notice():
            out = {"level": body.level.value, "text": body.text}
    return {"kind": body.kind.value, **out}


def entry_record(entry: Entry) -> dict[str, Any]:
    return {"type": "entry", "id": entry.id, "turn": entry.turn, "at": entry.at, "after": entry.after,
            "body": _body(entry.body)}


def turn_record(turn: Turn) -> dict[str, Any]:
    return {"type": "turn", "id": turn.id, "started": turn.started, "ended": turn.ended,
            "stop": turn.stop.value if turn.stop is not None else None, "context": turn.context, "cause": turn.cause,
            "parent": turn.parent, "acp_session": turn.acp_session, "fork": _fork(turn.fork)}


def head_record(head: TurnId | None, acp_session: str | None, root_fork: ForkPoint | None) -> dict[str, Any]:
    """Where the conversation stands, and the agent's session that ends there, if one does."""
    return {"type": "head", "turn": head, "acp_session": acp_session, "root_fork": _fork(root_fork)}


def _fork(at: ForkPoint | None) -> list[str] | None:
    return [at.acp_session, at.cursor] if at is not None else None


def _read_fork(value: Any) -> ForkPoint | None:
    if value is None:
        return None
    session, cursor = value
    return ForkPoint(_str(session), _str(cursor))


def _str(value: Any) -> str:
    if not isinstance(value, str):
        raise TypeError("expected a string")
    return value


def _opt_str(value: Any) -> str | None:
    return None if value is None else _str(value)


def _num(value: Any) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise TypeError("expected a number")
    return float(value)


def _read_content(c: Mapping[str, Any]) -> ToolContent:
    if c.get("type") == "diff":
        return Diff(_str(c["path"]), _opt_str(c.get("old")), _str(c["new"]))
    return TextPart(_str(c["text"]))


def _read_mention(m: Mapping[str, Any]) -> Mention:
    lines = m.get("lines")
    return Mention(int(m["start"]), int(m["end"]), Location.parse(_str(m["location"])),
                   Lines(*map(int, lines)) if lines is not None else None)


def _read_body(b: Mapping[str, Any]) -> EntryBody:
    match EntryKind(b["kind"]):
        case EntryKind.USER_MESSAGE:
            return UserMessage(_str(b["text"]), _opt_str(b.get("context")),
                               tuple(_str(t) for t in b.get("context_titles") or ()),
                               tuple(_read_mention(m) for m in b.get("mentions") or ()))
        case EntryKind.AGENT_MESSAGE:
            return AgentMessage(_str(b["text"]))
        case EntryKind.THOUGHT:
            return Thought(_str(b["text"]))
        case EntryKind.TOOL_CALL:
            locations = tuple(ToolLocation(_str(loc["path"]), loc.get("line") if isinstance(loc.get("line"), int)
                                           else None) for loc in b.get("locations") or ())
            return ToolCall(_str(b["call_id"]), ToolKind(b["tool"]), _str(b["title"]), ToolStatus(b["status"]),
                            locations, tuple(_read_content(c) for c in b.get("content") or ()))
        case EntryKind.PLAN:
            return Plan(tuple(PlanItem(_str(i["text"]), bool(i["done"]), PlanPriority(i.get("priority")))
                              for i in b["items"]))
        case EntryKind.PERMISSION:
            outcome = b.get("outcome")
            return PermissionAsk(_opt_str(b.get("call_id")), _str(b["permission"]), _str(b["title"]),
                                 PermissionOutcome(outcome) if outcome is not None else None)
        case EntryKind.NOTICE:
            return Notice(NoticeLevel(b["level"]), _str(b["text"]))


def read_entry(r: Mapping[str, Any]) -> Entry:
    return Entry(EntryId(_str(r["id"])), TurnId(_str(r["turn"])) if r.get("turn") is not None else None,
                 _num(r["at"]), _read_body(r["body"]), _read_turn_id(r.get("after")))


def _read_turn_id(value: Any) -> TurnId | None:
    return TurnId(_str(value)) if value is not None else None


def read_turn(r: Mapping[str, Any]) -> Turn:
    ended, stop, cause = r.get("ended"), r.get("stop"), r.get("cause")
    return Turn(TurnId(_str(r["id"])), _num(r["started"]), _num(ended) if ended is not None else None,
                StopReason(stop) if stop is not None else None, _opt_str(r.get("context")),
                EventId(cause) if isinstance(cause, int) else None, _read_turn_id(r.get("parent")),
                _opt_str(r.get("acp_session")), _read_fork(r.get("fork")))


# --- files ---------------------------------------------------------------------------------


@dataclass
class Stored:
    """One Thread read back."""

    id: ThreadId
    server: str
    cwd: Location
    created: float
    tips: dict[str, TurnId | None] = field(default_factory=dict)
    head: TurnId | None = None
    root_fork: ForkPoint | None = None
    title: str | None = None
    entries: dict[EntryId, Entry] = field(default_factory=dict)
    turns: dict[TurnId, Turn] = field(default_factory=dict)
    size: int = 0


def header(id: ThreadId, server: str, cwd: Location, created: float) -> dict[str, Any]:
    return {"v": VERSION, "type": "thread", "id": id, "server": server, "cwd": cwd.uri(), "created": created}


class ThreadStore:
    """The directory of kept Threads: mode 0700, files 0600, never through a link."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def path(self, id: ThreadId) -> Path:
        if not THREAD_ID.fullmatch(id):
            raise ValueError(f"not a thread id: {id!r:.40}")
        return self.directory / f"{id}.jsonl"

    def append(self, id: ThreadId, records: Iterable[Mapping[str, Any]], size: int) -> int | None:
        """Append ``records`` to a file now ``size`` bytes long; its new size,
        or None, writing nothing, when that would pass ``MAX_FILE_BYTES``."""
        data = "".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in records).encode()
        if not data:
            return size
        if size + len(data) > MAX_FILE_BYTES:
            return None
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.directory, 0o700, follow_symlinks=False)
        fd = os.open(self.path(id), os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            os.fchmod(fd, 0o600)
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
        finally:
            os.close(fd)
        return size + len(data)

    def remove(self, id: ThreadId) -> None:
        try:
            os.unlink(self.path(id))
        except FileNotFoundError:
            pass

    def load(self) -> list[Stored]:
        try:
            names = sorted(os.listdir(self.directory))
        except FileNotFoundError:
            return []
        out = []
        for name in names:
            stem, _, ext = name.partition(".")
            if ext != "jsonl" or not THREAD_ID.fullmatch(stem):
                continue
            try:
                stored = self._read(ThreadId(stem))
            except OSError:
                log.warning("reading thread %s failed", stem, exc_info=True)
                continue
            if stored is not None:
                out.append(stored)
        return out

    def _read(self, id: ThreadId) -> Stored | None:
        fd = os.open(self.path(id), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as f:
            data = f.read(MAX_FILE_BYTES + 1)
        stored: Stored | None = None
        linear: str | None = None  # the one session of a record written before there were branches
        for line in data.split(b"\n"):
            if not line.strip():
                continue
            try:
                r = json.loads(line)
                if stored is None:
                    if r.get("v") != VERSION or r.get("type") != "thread" or r.get("id") != id:
                        return None
                    stored = Stored(id, _str(r["server"]), Location.parse(_str(r["cwd"])), _num(r["created"]))
                    linear = _opt_str(r.get("acp_session"))
                    continue
                match r.get("type"):
                    case "entry":
                        entry = read_entry(r)
                        stored.entries[entry.id] = entry
                    case "turn":
                        turn = read_turn(r)
                        if "parent" not in r:  # written before Turns had one: each followed the last
                            before = stored.turns.get(turn.id)
                            turn = replace(turn, parent=before.parent if before else next(reversed(stored.turns), None))
                        if turn.id not in stored.turns:
                            stored.head = turn.id
                            if turn.acp_session is not None:
                                stored.tips[turn.acp_session] = turn.id
                        stored.turns[turn.id] = turn
                    case "title":
                        stored.title = _opt_str(r.get("title"))
                    case "session":
                        linear = _opt_str(r.get("acp_session"))
                    case "head":
                        stored.head = _read_turn_id(r.get("turn"))
                        stored.root_fork = _read_fork(r.get("root_fork"))
                        if (session := _opt_str(r.get("acp_session"))) is not None:
                            stored.tips.pop(session, None)
                            stored.tips[session] = stored.head
            except (ValueError, KeyError, TypeError, AttributeError):  # a torn or foreign line
                if stored is None:
                    return None
        if stored is not None:
            stored.size = len(data)
            if linear is not None and not stored.tips:
                stored.tips[linear] = stored.head
        return stored
