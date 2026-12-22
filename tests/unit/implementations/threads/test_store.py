"""Kept Threads (threads/store.py): user-only files, append-only records,
torn lines skipped, unknown protocol values read as OTHER."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from kelpye.implementations.threads import store as store_module
from kelpye.implementations.threads.model import FilesUndo, Place
from kelpye.implementations.threads.store import ThreadStore, entry_record, head_record, header, turn_record
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.agent_threads import (
    Diff,
    Entry,
    EntryId,
    FileCheckpoint,
    ForkPoint,
    Notice,
    NoticeLevel,
    PermissionAsk,
    PermissionOutcome,
    Plan,
    PlanItem,
    PlanPriority,
    StopReason,
    ThreadId,
    ToolCall,
    ToolKind,
    ToolLocation,
    ToolStatus,
    TreeId,
    Turn,
    TurnId,
    UserMessage,
)
from kelpye.interfaces.runtime.content import Lines, Mention, TextPart

ID = ThreadId("t0123456789ab")
CWD = Location.parse("/ws")
ENTRIES = [
    Entry(EntryId("e1"), TurnId("u1"), 1.0, UserMessage("why?", "ctx-1", ("m.py",))),
    Entry(EntryId("e2"), TurnId("u1"), 2.0, ToolCall("c1", ToolKind.EDIT, "Edit", ToolStatus.COMPLETED,
                                                     (ToolLocation("/ws/m.py", 2),),
                                                     (TextPart("ok"), Diff("/ws/m.py", None, "x = 1")))),
    Entry(EntryId("e3"), TurnId("u1"), 3.0, Plan((PlanItem("a", True, PlanPriority.HIGH),))),
    Entry(EntryId("e4"), TurnId("u1"), 4.0, PermissionAsk("c1", "acp-edit", "Edit", PermissionOutcome.HELD)),
    Entry(EntryId("e6"), TurnId("u1"), 4.5, UserMessage("@a.py @b", mentions=(
        Mention(0, 5, Location.parse("box:/ws/a.py"), Lines(2, 9)), Mention(6, 8, Location.parse("/ws/b"))))),
    Entry(EntryId("e5"), None, 5.0, Notice(NoticeLevel.WARNING, "careful"), after=TurnId("u1")),
]


@pytest.mark.security
def test_records_round_trip_in_user_only_files(tmp_path: Path) -> None:
    s = ThreadStore(tmp_path / "threads")
    turn = Turn(TurnId("u1"), 1.0, 6.0, StopReason.END_TURN, "ctx-1", None, acp_session="s1", fork=ForkPoint("s1", "c"))
    tree = TreeId("ab" * 20)
    place = Place(turn.id, "s1", ForkPoint("s0", "r"), TurnId("u2"), FilesUndo(tree, TreeId("cd" * 20), None))
    branch = Turn(TurnId("u2"), 7.0, 8.0, StopReason.END_TURN, parent=turn.id, acp_session="s2",
                  files_from=turn.id, files=FileCheckpoint(TreeId("ab" * 20), None, ("a b.py",), ("a b.py",), True))
    size = s.append(ID, [header(ID, "fake", CWD, 0.5), *map(entry_record, ENTRIES), turn_record(turn),
                         turn_record(branch), turn_record(turn), head_record(place),
                         {"type": "title", "title": "Fixing"}], 0)
    assert size == os.path.getsize(s.path(ID))
    assert stat.S_IMODE(os.stat(tmp_path / "threads").st_mode) == 0o700
    assert stat.S_IMODE(os.stat(s.path(ID)).st_mode) == 0o600
    [got] = s.load()
    assert (got.id, got.server, got.cwd, got.title) == (ID, "fake", CWD, "Fixing")
    assert got.place == place and got.tips == {"s1": "u1", "s2": "u2"}
    assert list(got.entries.values()) == ENTRIES and list(got.turns.values()) == [turn, branch]


def test_a_record_from_before_branches_reads_as_one_line(tmp_path: Path) -> None:
    s = ThreadStore(tmp_path)
    old = [{k: v for k, v in turn_record(Turn(TurnId(i), 1.0, 2.0)).items() if k not in ("parent", "acp_session", "fork")}
           for i in ("u1", "u2", "u1")]
    s.append(ID, [header(ID, "fake", CWD, 0.0) | {"acp_session": "s1"}, *old], 0)
    [got] = s.load()
    assert [t.parent for t in got.turns.values()] == [None, "u1"] and (got.place.head, got.tips) == ("u2", {"s1": "u2"})


def test_the_latest_record_for_an_id_wins_and_a_torn_last_line_is_ignored(tmp_path: Path) -> None:
    s = ThreadStore(tmp_path)
    first = Entry(EntryId("e1"), None, 1.0, Notice(NoticeLevel.INFO, "one"))
    later = Entry(EntryId("e1"), None, 1.0, Notice(NoticeLevel.INFO, "one, longer"))
    s.append(ID, [header(ID, "fake", CWD, 0.0), entry_record(first), entry_record(later),
                  {"type": "session", "acp_session": "s2"}], 0)
    with open(s.path(ID), "a") as f:
        f.write('{"type":"entry","id":"e2","turn":null,"at":2.0,"body":{"kind":"not')
    [got] = s.load()
    assert list(got.entries.values()) == [later] and got.tips == {"s2": None}


def test_unknown_protocol_values_read_as_other(tmp_path: Path) -> None:
    s = ThreadStore(tmp_path)
    record = entry_record(ENTRIES[1])
    record["body"] |= {"tool": "teleport", "status": "levitating"}
    s.append(ID, [header(ID, "fake", CWD, 0.0), record,
                  {**turn_record(Turn(TurnId("u1"), 1.0)), "stop": "bored"}], 0)
    [got] = s.load()
    [call] = [e.body for e in got.entries.values()]
    assert isinstance(call, ToolCall) and call.tool is ToolKind.OTHER and call.status is ToolStatus.OTHER
    assert got.turns[TurnId("u1")].stop is StopReason.OTHER


@pytest.mark.security
def test_a_file_stops_growing_at_its_cap_and_links_are_never_followed(tmp_path: Path,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store_module, "MAX_FILE_BYTES", 300)
    s = ThreadStore(tmp_path)
    size = s.append(ID, [header(ID, "fake", CWD, 0.0)], 0)
    assert size is not None
    assert s.append(ID, [entry_record(ENTRIES[1])] * 3, size) is None
    assert os.path.getsize(s.path(ID)) == size
    other = ThreadId("t0000000000ff")
    target = tmp_path / "elsewhere"
    target.write_text("")
    os.symlink(target, s.path(other))
    with pytest.raises(OSError):
        s.append(other, [header(other, "fake", CWD, 0.0)], 0)
    assert target.read_text() == ""
    assert [t.id for t in s.load()] == [ID]


def test_foreign_files_are_skipped(tmp_path: Path) -> None:
    (tmp_path / "notes.jsonl").write_text("{}\n")
    (tmp_path / "t0123456789ab.jsonl").write_text(json.dumps({"v": 2, "type": "thread", "id": ID}) + "\n")
    with pytest.raises(ValueError):
        ThreadStore(tmp_path).path(ThreadId("../x"))
    assert ThreadStore(tmp_path).load() == []
