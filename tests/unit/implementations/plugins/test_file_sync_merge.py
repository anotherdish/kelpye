"""``file-sync``'s three-way merge: Chunks that rebuild every side, and
``resolve`` that keeps the Buffer's own edits.
"""

from __future__ import annotations

import random

from kelpye_core_plugins.file_sync.implementations.merge import Kind, lines, merge3, resolve

BASE = "a\nb\nc\nd\ne\n"


def kinds(base: str, mine: str, theirs: str) -> list[Kind]:
    return [c.kind for c in merge3(base, mine, theirs)]


def test_lines_split_only_after_newlines() -> None:
    assert lines("a\x0cb\r\nc") == ("a\x0cb\r\n", "c")
    assert lines("") == ()


def test_separate_changes_are_mine_and_theirs() -> None:
    chunks = merge3(BASE, "a\nB\nc\nd\ne\n", "a\nb\nc\nD\ne\n")
    assert [c.kind for c in chunks] == [Kind.SAME, Kind.MINE, Kind.SAME, Kind.THEIRS, Kind.SAME]
    assert chunks[3].mine_line == 3
    assert resolve(chunks, lambda i: True) == "a\nB\nc\nD\ne\n"
    assert resolve(chunks, lambda i: False) == "a\nB\nc\nd\ne\n"


def test_different_changes_to_the_same_lines_conflict() -> None:
    assert kinds(BASE, "a\nX\nc\nd\ne\n", "a\nY\nc\nd\ne\n") == [Kind.SAME, Kind.CONFLICT, Kind.SAME]


def test_the_same_change_on_both_sides_is_not_a_hunk() -> None:
    assert kinds(BASE, "a\nX\nc\nd\ne\n", "a\nX\nc\nd\ne\n") == [Kind.SAME, Kind.BOTH, Kind.SAME]


def test_a_missing_final_newline_is_kept() -> None:
    assert resolve(merge3("a\n", "a\n", "a\nb"), lambda i: True) == "a\nb"


def test_chunks_rebuild_every_side_and_resolve_keeps_mine() -> None:
    rng = random.Random(7)

    def mutate(xs: list[str]) -> str:
        xs = list(xs)
        for _ in range(rng.randint(0, 3)):
            op = rng.random()
            if op < 0.3 and xs:
                xs.pop(rng.randrange(len(xs)))
            elif op < 0.6:
                xs.insert(rng.randint(0, len(xs)), rng.choice("xyz") + "\n")
            elif xs:
                xs[rng.randrange(len(xs))] = rng.choice("XYZ") + "\n"
        return "".join(xs)

    for _ in range(2000):
        base_lines = [rng.choice("abcde") + "\n" for _ in range(rng.randint(0, 8))]
        base, mine, theirs = "".join(base_lines), mutate(base_lines), mutate(base_lines)
        chunks = merge3(base, mine, theirs)
        assert "".join(line for c in chunks for line in c.base) == base
        assert "".join(line for c in chunks for line in c.theirs) == theirs
        assert resolve(chunks, lambda i: False) == mine
        assert resolve(merge3(base, base, theirs), lambda i: True) == theirs
