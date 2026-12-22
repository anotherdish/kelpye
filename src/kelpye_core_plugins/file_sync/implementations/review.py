"""A review of one Buffer's disk changes: the merge, a decision per hunk,
and the diff text the review Buffer shows.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from kelpye.interfaces.text.buffer import DiskFile
from kelpye_core_plugins.file_sync.implementations.merge import HUNKS, Chunk, Kind

CONTEXT = 2
"""Unchanged lines shown on each side of a hunk."""

ADDED, REMOVED, HEADER, CONFLICT = "file-sync-added", "file-sync-removed", "file-sync-header", "file-sync-conflict"

type HunkKey = tuple[Kind, tuple[str, ...], tuple[str, ...], tuple[str, ...]]


def key(c: Chunk) -> HunkKey:
    """What identifies a hunk across recomputes: its content, not its place."""
    return (c.kind, c.base, c.mine, c.theirs)


@dataclass(frozen=True, slots=True)
class Given:
    """A change to review that isn't the file's: from ``base`` to ``theirs``."""

    title: str
    base: str
    theirs: str


@dataclass(eq=False)
class Review:
    """``decisions`` maps a Chunk index to True (take the file's lines),
    False (keep the Buffer's) or None (undecided), for hunks only.
    """

    buffer: Any  # the file Buffer
    disk: DiskFile
    version: int  # the Buffer's, when ``chunks`` was computed
    chunks: list[Chunk]
    decisions: dict[int, bool | None]
    deferred: bool = False
    view: Any = None  # the Floating View, while shown
    client: Any = None
    diff: Any = None  # the review Buffer
    given: Given | None = None
    lines: list[int | None] = field(default_factory=list)  # review line -> 1-based hunk number

    @classmethod
    def of(cls, buffer: Any, disk: DiskFile, version: int, chunks: list[Chunk], *, preset: bool,
           carry: Mapping[HunkKey, bool | None] = {}) -> Review:
        """``preset`` decides every non-conflicting hunk as accepted;
        ``carry`` keeps earlier decisions on hunks that didn't change.
        """
        decisions: dict[int, bool | None] = {}
        for i, c in enumerate(chunks):
            if c.kind in HUNKS:
                k = key(c)
                decisions[i] = carry[k] if k in carry else (True if preset and c.kind is Kind.THEIRS else None)
        return cls(buffer, disk, version, chunks, decisions)

    @property
    def hunks(self) -> list[int]:
        """Chunk indices of the hunks, in order."""
        return list(self.decisions)

    def chunk(self, number: int) -> int:
        """The Chunk index of 1-based hunk ``number``."""
        hunks = self.hunks
        if not 1 <= number <= len(hunks):
            raise ValueError(f"no hunk {number}: there {'is' if len(hunks) == 1 else 'are'} {len(hunks)}")
        return hunks[number - 1]

    def undecided(self) -> list[int]:
        """1-based numbers of the undecided hunks."""
        return [n for n, i in enumerate(self.hunks, 1) if self.decisions[i] is None]

    def carried(self) -> dict[HunkKey, bool | None]:
        return {key(self.chunks[i]): d for i, d in self.decisions.items()}

    def render(self, name: str) -> tuple[str, list[tuple[int, str]]]:
        """The diff text, and ``(line, face)`` for each styled line. Also
        fills ``lines``.
        """
        out: list[str] = []
        faces: list[tuple[int, str]] = []
        self.lines = []
        hunks = self.hunks
        conflicts = sum(1 for i in hunks if self.chunks[i].kind is Kind.CONFLICT)

        def put(text: str, hunk: int | None, face: str | None = None) -> None:
            if face is not None:
                faces.append((len(out), face))
            out.append(text)
            self.lines.append(hunk)

        put(f"{name} {self.given.title if self.given is not None else 'changed on disk'}: {_count(len(hunks), 'change')}"
            + (f", {_count(conflicts, 'conflict')} with your edits" if conflicts else ""), None, HEADER)
        take = "take the file's" if self.given is None else "take it"
        put(f"a accept ({take})  r reject (keep yours)  A/R all  n/p next/previous  RET go to  q later", None)
        for n, i in enumerate(hunks, 1):
            c = self.chunks[i]
            put("", None)
            state = {None: "undecided", True: "accept", False: "reject"}[self.decisions[i]]
            tag = "  conflict" if c.kind is Kind.CONFLICT else ""
            put(f"@@ {n}/{len(hunks)}  line {c.mine_line + 1}{tag}  [{state}]", n,
                CONFLICT if c.kind is Kind.CONFLICT else HEADER)
            before = self.chunks[i - 1].mine[-CONTEXT:] if i > 0 else ()
            after = self.chunks[i + 1].mine[:CONTEXT] if i + 1 < len(self.chunks) else ()
            for line in before:
                put(" " + _bare(line), n)
            for line in c.mine:
                put("-" + _bare(line), n, REMOVED)
            for line in c.theirs:
                put("+" + _bare(line), n, ADDED)
            for line in after:
                put(" " + _bare(line), n)
        return "\n".join(out), faces

    def first_line(self, number: int) -> int:
        """The review line of hunk ``number``'s header."""
        return self.lines.index(number)


def _bare(line: str) -> str:
    return line[:-1] if line.endswith("\n") else line


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def summary(decisions: Sequence[bool | None], *, disk: bool) -> str:
    took = sum(1 for d in decisions if d)
    return f"took {took} of {_count(len(decisions), 'change')}{' from disk' if disk else ''}"
