"""evil's pure parts: operator ranges, visual Selections, ex parsing,
registers, and that every default binding names a real command."""

from __future__ import annotations

from kelpye_core_plugins import starter

import pytest

from kelpye._native import RopeStorage
from kelpye_core_plugins.evil.implementations import ex, keymaps
from kelpye_core_plugins.evil.implementations import motions as m
from kelpye_core_plugins.editing.interfaces import Editing
from kelpye_core_plugins.evil.implementations.registers import Registers
from kelpye_core_plugins.evil.interfaces import MotionKind, RegisterValue
from kelpye.interfaces.text.selection import Selection
from kelpye.interfaces.text.text import Position as P
from kelpye.interfaces.text.text import Range, Text
from kelpye.interfaces.ui.keymap import parse_keys
from tests.unit.interfaces.harness import async_test, core


def t(s: str) -> Text:
    return RopeStorage(text=s).snapshot()


@pytest.mark.parametrize(
    ("text", "start", "end", "kind", "word", "want", "linewise"),
    [
        ("abc def", P(0, 0), P(0, 4), MotionKind.EXCLUSIVE, True, Range(P(0, 0), P(0, 4)), False),
        ("abc def", P(0, 0), P(0, 2), MotionKind.INCLUSIVE, False, Range(P(0, 0), P(0, 3)), False),
        # dw on a line's last word stops at its end
        ("abc\ndef", P(0, 0), P(1, 0), MotionKind.EXCLUSIVE, True, Range(P(0, 0), P(0, 3)), False),
        # exclusive at column 0 from the line's indent becomes linewise (d})
        ("a\nb\n\nc", P(0, 0), P(2, 0), MotionKind.EXCLUSIVE, False, Range(P(0, 0), P(2, 0)), True),
        # otherwise it ends at the previous line's end
        ("xa\nb\n\nc", P(0, 1), P(2, 0), MotionKind.EXCLUSIVE, False, Range(P(0, 1), P(1, 1)), False),
        ("a\nb\nc", P(1, 0), P(2, 0), MotionKind.LINEWISE, False, Range(P(0, 1), P(2, 1)), True),
        ("a\nb\nc", P(1, 0), P(0, 0), MotionKind.LINEWISE, False, Range(P(0, 0), P(2, 0)), True),
    ],
)
def test_motion_range(text: str, start: P, end: P, kind: MotionKind, word: bool, want: Range, linewise: bool) -> None:
    r = m.motion_range(t(text), start, end, kind, word_motion=word)
    assert (r.range, r.linewise) == (want, linewise)


def test_visual_selection_round_trip() -> None:
    text = t("abc\n\ndef")
    for a, h in [(P(0, 0), P(0, 2)), (P(0, 2), P(0, 0)), (P(0, 1), P(2, 1)), (P(1, 0), P(1, 0))]:
        v = m.VimSel(a, h)
        s = m.to_selection(text, v, "char")
        assert m.from_selection(text, s) == v
    assert m.to_selection(text, m.VimSel(P(0, 1), P(0, 1)), "char") == Selection(P(0, 1), P(0, 2))
    assert m.to_selection(text, m.VimSel(P(0, 1), P(2, 0)), "line") == Selection(P(0, 0), P(2, 3))
    assert m.to_selection(text, m.VimSel(P(2, 1), P(0, 0)), "line") == Selection(P(2, 3), P(0, 0))


@async_test
async def test_line_down_and_up_move_by_buffer_line_like_down_and_up() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        ed, text = api.service(Editing), t("abcd\nx\nabcd")
        assert m.MOTIONS["line-down"].kind is m.MOTIONS["line-up"].kind is MotionKind.LINEWISE
        for name, start, count in (("line-down", P(0, 3), 2), ("line-up", P(2, 3), 2), ("line-down", P(0, 3), 1)):
            want = m.basic_motion(ed, text, start, name.removeprefix("line-"), count, goal=3)
            assert m.basic_motion(ed, text, start, name, count, goal=3) == want
        assert m.basic_motion(ed, text, P(0, 3), "line-down", 2, goal=3) == P(2, 3)


def test_clamp_normal() -> None:
    text = t("abc\n")
    assert m.clamp_normal(text, P(0, 3)) == P(0, 2)
    assert m.clamp_normal(text, P(1, 0)) == P(1, 0)


def test_ex_grammar() -> None:
    c = ex.parse("'<,'>s/a\\/b/c/gi 3")
    assert c.range == ex.ExRange(ex.Addr("'<"), ex.Addr("'>"))
    assert c.substitute == ex.Substitute("a/b", "c", "gi", 3)
    assert ex.parse("g!/x/d").global_ == ex.Global("x", True, "d")
    assert ex.parse(".,+2d").range == ex.ExRange(ex.Addr("."), ex.Addr(None, 2))
    assert ex.parse("w! out.txt") == ex.ExCommand(None, "w", True, "out.txt")
    assert ex.resolve(ex.parse("%d").range, 3, 9, lambda _: None) == (0, 9)
    assert ex.resolve(ex.parse("$-1").range, 3, 9, lambda _: None) == (8, 8)
    assert ex.python_template(r"<&\0\&>") == r"<\g<0>\g<0>&>"


@pytest.mark.security
@pytest.mark.parametrize("line", ["!rm -rf /", "1,2!sort", "x" * 5000])
def test_ex_refuses_shell_and_huge_lines(line: str) -> None:
    with pytest.raises(ValueError):
        ex.parse(line)


def test_registers_follow_vims_rules() -> None:
    events: list[object] = []
    r = Registers(events.append)
    line = RegisterValue(("a",), "line", "user", "delete")
    small = RegisterValue(("x",), "char", "user", "delete")
    r.store(None, line)
    r.store(None, RegisterValue(("b",), "line", "user", "delete"))
    r.store(None, small)
    assert r.register("1").texts == ("b",) and r.register("2").texts == ("a",)  # type: ignore[union-attr]
    assert r.register("-").texts == ("x",)  # type: ignore[union-attr]
    r.store(None, RegisterValue(("y",), "char", "user", "yank"))
    assert r.register("0").texts == ("y",)  # type: ignore[union-attr]
    r.store("a", RegisterValue(("p",), "char", "user", "yank"))
    r.store("A", RegisterValue(("q",), "char", "user", "yank"))
    assert r.register("a").text == "pq" and r.register('"').text == "pq"  # type: ignore[union-attr]
    r.store("_", RegisterValue(("gone",), "char", "user", "yank"))
    assert r.register('"').text == "pq"  # type: ignore[union-attr]
    with pytest.raises(ValueError):
        r.set_register("/", small)
    assert all(not hasattr(e, "text") for e in events)  # RegisterChanged carries no text


def test_clipboard_adoption() -> None:
    r = Registers(lambda e: None)
    r.store(None, RegisterValue(("a", "b"), "char", "user", "yank"))
    r.last_clipboard = "a\nb"
    assert r.adopt_clipboard("a\nb").texts == ("a", "b")  # type: ignore[union-attr]
    other = r.adopt_clipboard("line\n")
    assert other is not None and (other.texts, other.kind, other.origin) == (("line",), "line", "clipboard")


@async_test
async def test_every_default_binding_names_a_registered_command_with_valid_args() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        tables = [keymaps.normal(), keymaps.visual(), keymaps.operator_pending(), keymaps.insert(), keymaps.goto(), keymaps.view(), keymaps.ctl_x(),
                  keymaps.emacs(), keymaps.prompt()]
        for table in tables:
            for keys, (name, args) in table.items():
                parse_keys(keys)
                spec = api.commands.get(name)
                assert spec is not None, f"{keys}: {name}"
                import inspect

                params = inspect.signature(spec.fn).parameters
                for arg in args:
                    assert arg in params, f"{keys}: {name} has no {arg}"
