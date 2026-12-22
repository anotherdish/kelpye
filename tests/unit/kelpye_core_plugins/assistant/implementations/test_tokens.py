"""How ``@`` mentions are read from text."""

from __future__ import annotations

import pytest

from kelpye.interfaces.runtime.content import Lines
from kelpye_core_plugins.assistant.implementations.tokens import tokens


@pytest.mark.parametrize(("text", "readings"), [
    ("see @a/b.py now", [[("@a/b.py", "a/b.py", None)]]),
    ("@a.py#L10-20", [[("@a.py#L10-20", "a.py", Lines(10, 20))]]),
    ("@a.py#L10-L20", [[("@a.py#L10-L20", "a.py", Lines(10, 20))]]),
    ("@a.py#L7.", [[("@a.py#L7.", "a.py#L7.", None), ("@a.py#L7", "a.py", Lines(7, 7))]]),
    ("(@a.py)", [[("@a.py)", "a.py)", None), ("@a.py", "a.py", None)]]),
    ('@"a b.md" and @"c d"#L2', [[('@"a b.md"', "a b.md", None)], [('@"c d"#L2', "c d", Lines(2, 2))]]),
    ("me@example.com, x@y", []),
    ("@ alone", []),
    ("@a.py#L9-3", []),
    ("@../x @/etc/hosts", [[("@../x", "../x", None)], [("@/etc/hosts", "/etc/hosts", None)]]),
])
def test_readings(text: str, readings: list[list[tuple[str, str, Lines | None]]]) -> None:
    assert [[(text[t.start:t.end], t.path, t.lines) for t in r] for r in tokens(text)] == readings


def test_a_long_run_of_mentions_is_bounded() -> None:
    assert len(tokens("@a " * 10_000)) <= 200
    assert tokens("@" + "a" * 10_000) == []
