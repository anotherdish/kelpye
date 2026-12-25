"""Which files a restore changes, and how (threads/restoring.py)."""

from __future__ import annotations

from kelpye.implementations.conversations.checkpoints import SYMLINK, Blob, Side
from kelpye.implementations.conversations.restoring import Step, changes, steps_between
from kelpye.interfaces.runtime.agent_sessions import FileAction, Turn, TurnId


def b(text: str, mode: str = "100644") -> Blob:
    return Blob(mode, text)


def action(steps: list[Step], now: Side) -> tuple[FileAction, Side] | None:
    found = changes(steps, {"f": now} if now is not None else {})
    return (found[0].action, found[0].target) if found else None


def step(before: Side, after: Side, *, yours: bool = False, reported: frozenset[str] | None = None) -> Step:
    return Step({"f": (before, after)}, frozenset({"f"} if yours else ()), reported)


def test_a_file_only_the_turns_changed_goes_all_the_way_back() -> None:
    steps = [step(b("3"), b("2")), step(b("2"), b("1"))]
    assert action(steps, b("3")) == (FileAction.WRITE, b("1"))
    assert action(steps, b("1")) is None
    assert action([step(b("3"), None)], b("3")) == (FileAction.DELETE, None)
    assert action([step(None, b("1"))], None) == (FileAction.WRITE, b("1"))


def test_what_you_changed_is_merged_reviewed_or_left() -> None:
    assert action([step(b("2"), b("1"))], b("mine")) == (FileAction.MERGE, b("1"))
    assert action([step(b("2"), b("1"), yours=True)], b("2")) == (FileAction.REVIEW, b("1"))
    assert action([step(b("3"), b("2")), step(b("other"), b("1"))], b("3")) == (FileAction.REVIEW, b("1"))
    assert action([step(b("2"), None)], b("mine")) == (FileAction.LEAVE, None)
    assert action([step(b("2"), b("1"))], None) == (FileAction.LEAVE, b("1"))


def test_links_and_what_another_thread_may_have_done_are_left() -> None:
    assert action([step(b("x", SYMLINK), b("1"))], b("x", SYMLINK)) == (FileAction.LEAVE, b("1"))
    assert action([step(b("2"), b("1"), reported=frozenset())], b("2")) == (FileAction.LEAVE, b("1"))
    assert action([step(b("2"), b("1"), reported=frozenset({"f"}))], b("2")) == (FileAction.WRITE, b("1"))


def test_steps_follow_the_files_not_the_conversation() -> None:
    ids = [TurnId(f"u{n}") for n in range(1, 5)]
    one, two, three, four = ids
    turns = {t.id: t for t in (Turn(one, 0.0), Turn(two, 0.0, files_from=one), Turn(three, 0.0, files_from=two),
                               Turn(four, 0.0, parent=one, files_from=one))}

    def between(at: TurnId | None, to: TurnId | None) -> tuple[list[str], list[str]]:
        back, forth = steps_between(turns, at, to)
        return [t.id for t in back], [t.id for t in forth]

    assert between(three, one) == ([three, two], [])
    assert between(four, three) == ([four], [two, three])
    assert between(two, None) == ([two, one], []) and between(two, two) == ([], [])
