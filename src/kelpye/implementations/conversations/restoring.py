"""Which files to change to take back, or bring back, what Turns did. Pure:
``steps_between`` says which Turns, ``changes`` what becomes of each path."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from kelpye.implementations.conversations.checkpoints import SUBMODULE, SYMLINK, Side
from kelpye.interfaces.runtime.agent_sessions import FileAction, Turn, TurnId


@dataclass(frozen=True, slots=True)
class Step:
    """What taking back or bringing back one Turn does to each path. Those in
    ``yours`` you changed too while it ran. ``reported`` are the only ones known to be
    the agent's; None: every one."""

    changes: Mapping[str, tuple[Side, Side]]
    yours: frozenset[str] = frozenset()
    reported: frozenset[str] | None = None


@dataclass(frozen=True, slots=True)
class PathChange:
    """``path`` goes from ``now`` to ``target``. With MERGE, ``now`` has changes since ``base`` to keep."""

    path: str
    now: Side
    base: Side
    target: Side
    action: FileAction
    why: str = ""


def steps_between(turns: Mapping[TurnId, Turn], at: TurnId | None, to: TurnId | None) -> tuple[list[Turn], list[Turn]]:
    """The Turns to take back, latest first, then those to bring back, earliest first,
    for the files to go from after ``at`` to after ``to``."""
    def line(id: TurnId | None) -> list[TurnId]:
        out: list[TurnId] = []
        while id is not None and id in turns and id not in out:
            out.append(id)
            id = turns[id].files_from
        return out

    back, forth = line(at), line(to)
    while back and forth and back[-1] == forth[-1]:
        back.pop()
        forth.pop()
    return [turns[i] for i in back], [turns[i] for i in reversed(forth)]


def changes(steps: Sequence[Step], now: Mapping[str, Side]) -> list[PathChange]:
    """What ``steps``, in turn, make of the files ``now``. A file that changed
    otherwise too is merged; one whose changes can't be told apart is left."""
    ends: dict[str, tuple[Side, Side]] = {}
    yours: set[str] = set()
    unsure: set[str] = set()
    for step in steps:
        for path, (before, after) in step.changes.items():
            first, last = ends.get(path, (before, before))
            if last != before:
                yours.add(path)  # changed between the Turns
            ends[path] = first, after
            if path in step.yours:
                yours.add(path)
            if step.reported is not None and path not in step.reported:
                unsure.add(path)
    out: list[PathChange] = []
    for path, (base, target) in sorted(ends.items()):
        has = now.get(path)
        if has == target:
            continue
        action, why = _action(has, base, target, path in yours, path in unsure)
        out.append(PathChange(path, has, base, target, action, why))
    return out


def _action(now: Side, base: Side, target: Side, yours: bool, unsure: bool) -> tuple[FileAction, str]:
    if any(s is not None and s.mode in (SYMLINK, SUBMODULE) for s in (now, target)):
        return FileAction.LEAVE, "a link, not a file"
    if unsure:
        return FileAction.LEAVE, "another session worked here at the same time, and the agent didn't report changing it"
    changed = now != base
    if not yours and not changed:
        return (FileAction.DELETE if target is None else FileAction.WRITE), ""
    if now is None:
        return FileAction.LEAVE, "it was deleted since"
    if target is None:
        return FileAction.LEAVE, "it would be deleted, but you changed it too"
    if yours:
        return FileAction.REVIEW, "you changed it too"
    return FileAction.MERGE, "changed since"


__all__ = ["PathChange", "Step", "changes", "steps_between"]
