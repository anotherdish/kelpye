"""evil, editing, which-key and completion driven by real key sequences
through a Client session, with the starter configuration.
"""

from __future__ import annotations

from kelpye_core_plugins import starter

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from kelpye_core_plugins.evil.interfaces import EMACS, INSERT, NORMAL, VISUAL, Evil, RegisterValue
from kelpye.interfaces.ui.client import Mouse, MouseKind, WindowFocus
from kelpye.interfaces.runtime.events import ViewFocused
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye_core_plugins import EvilPlugin, WhichKeyPlugin
from kelpye.interfaces.ui.prompt import USER
from kelpye.interfaces.ui.keymap import KeyBind, KeyState
from kelpye.interfaces.runtime.command import command
from kelpye.interfaces.core_settings import WRAP
from kelpye.interfaces.ui.view import View, Wrap
from tests.unit.interfaces.harness import Driver, async_test, core, file, logged, run, view
from tests.unit.interfaces.ui.ui_helpers import until


@asynccontextmanager
async def evil(text: str = "", setup: Any = None) -> AsyncIterator[tuple[UserApi, Driver, View]]:
    def init(api: UserApi) -> None:
        starter.activate(api)
        if setup is not None:
            setup(api)

    async with core(init) as (api, driver):
        assert driver is not None
        v = view(api)
        if text:
            v.buffer.apply([TextEdit(Range(Position(0, 0), Position(0, 0)), text)])
            v.select(SelectionSet.cursor(Position(0, 0)))
        await driver.press("C-l") if False else None
        yield api, driver, v


async def idle(d: Driver) -> None:
    """Wait for keys fed by macros: an unbound key sent now is handled after them."""
    await d.press("<f20>")


def body(v: View) -> str:
    return str(v.buffer.text)


def head(v: View) -> tuple[int, int]:
    p = v.selections.main.head
    return p.line, p.col


@async_test
async def test_starts_in_normal_state_and_inserts() -> None:
    async with evil() as (api, d, v):
        assert v.key_state == NORMAL
        await d.press("i")
        await d.type("hello")
        await d.press("ESC")
        assert body(v) == "hello"
        assert v.key_state == NORMAL
        assert head(v) == (0, 4)


@async_test
async def test_register_count_operator_count_motion() -> None:
    async with evil("one two three four five six seven") as (api, d, v):
        await d.press('" a 2 d 3 w')
        assert body(v) == "seven"
        reg = api.service(Evil).register("a")
        assert reg is not None and reg.text == "one two three four five six "


@async_test
async def test_change_inner_word_and_dot_repeat() -> None:
    async with evil("foo bar baz") as (api, d, v):
        await d.press("w c i w")
        await d.type("XY")
        await d.press("ESC w .")
        assert body(v) == "foo XY XY"


@async_test
async def test_dot_repeats_inserted_text_after_completion_accept() -> None:
    offered = ["bar baz"]  # a menu's item, gone once accepted

    @command("t-accept")
    def accept(view: View) -> None:
        """Replace the word before the cursor with a menu's item, as completion-accept does."""
        head = view.selections.main.head
        start = Position(head.line, head.col - 2)
        view.buffer.apply([TextEdit(Range(start, head), offered.pop())])
        view.select(SelectionSet.cursor(Position(head.line, start.col + 7)))

    def setup(api: UserApi) -> None:
        api.register_command(accept)
        api.state_keymap(INSERT).bind(KeyBind("<f5>", "t-accept"))

    async with evil("foo\nfoo\nfoo", setup) as (_, d, v):
        await d.press("A")
        await d.type(" ba")
        await d.press("<f5> ESC j .")
        assert body(v) == "foo bar baz\nfoo bar baz\nfoo"
        await d.press("j o")  # the newline o opens isn't part of what was typed
        await d.type("x")
        await d.press("<left> <right>")  # moving without typing starts a new insert, as in vim
        await d.type("y")
        await d.press("ESC .")
        assert body(v) == "foo bar baz\nfoo bar baz\nfoo\nxy\ny"


@async_test
async def test_undo_takes_back_the_whole_insert() -> None:
    async with evil("x") as (api, d, v):
        await d.press("A")
        await d.type("abc")
        await d.press("ESC u")
        assert body(v) == "x"
        await d.press("C-r")
        assert body(v) == "xabc"


@async_test
async def test_evil_leaves_a_view_in_another_key_state_alone() -> None:
    other = KeyState("other")
    async with evil("x") as (api, d, v):
        api.state_keymap(other).set_default("text-insert")
        v.set_key_state(other)
        await d.type("ij")
        await d.press("<f20>")
        assert v.key_state == other and body(v) == "ijx"


@async_test
async def test_dd_p_and_linewise_registers() -> None:
    async with evil("a\nb\nc") as (api, d, v):
        await d.press("d d p")
        assert body(v) == "b\na\nc"
        await d.press("y y P")
        assert body(v) == "b\na\na\nc"


@async_test
async def test_macro_record_and_replay() -> None:
    async with evil("1\n2\n3\n4") as (api, d, v):
        await d.press("q a A")
        await d.type("!")
        await d.press("ESC j q 2 @ a")
        await idle(d)
        assert body(v) == "1!\n2!\n3!\n4"


@async_test
async def test_recursive_macro_stops_at_the_end() -> None:
    async with evil("a\nb\nc") as (api, d, v):
        await d.press("q b q")  # empty b, so @b inside a does nothing yet
        await d.press("q a x j @ a q")
        await d.press("@ a")
        await idle(d)
        assert body(v) == "\n\n"


@async_test
async def test_substitute() -> None:
    async with evil("x x\ny x") as (api, d, v):
        await d.press(":")
        await d.type("%s/x/z/g")
        await d.press("RET")
        assert body(v) == "z z\ny z"


@async_test
async def test_search_and_next() -> None:
    async with evil("foo a foo b foo") as (api, d, v):
        await d.press("/")
        await d.type("foo")
        await d.press("RET")
        assert head(v) == (0, 6)
        await d.press("n")
        assert head(v) == (0, 12)
        await d.press("N")
        assert head(v) == (0, 6)


@async_test
async def test_jk_escapes_without_leaving_j() -> None:
    async with evil("") as (api, d, v):
        await d.press("i")
        await d.type("ab")
        await d.press("j k")
        assert v.key_state == NORMAL
        assert body(v) == "ab"
        await d.press("u")
        assert body(v) == ""


@async_test
async def test_jk_after_the_delay_inserts_both() -> None:
    def setup(api: UserApi) -> None:
        api.enable(EvilPlugin, escape_delay=0.05)

    async with evil("", setup) as (api, d, v):
        await d.press("i j")
        await asyncio.sleep(0.1)
        await d.press("k")
        assert v.key_state == INSERT
        assert body(v) == "jk"


@async_test
async def test_visual_delete_and_text_objects() -> None:
    async with evil("f(a, b) c") as (api, d, v):
        await d.press("f a v i ( d")
        assert body(v) == "f() c"


@async_test
async def test_leader_write_file_prompts(tmp_path: Any = None) -> None:
    async with evil("") as (api, d, v):
        await d.press("SPC f w")
        client = api.active_client()
        assert client is not None and client.prompt.active is not None
        await d.press("ESC")
        assert client.prompt.active is not None and client.prompt.active.view.key_state == NORMAL
        await d.press("ESC")
        assert client.prompt.active is None


@async_test
async def test_mx_runs_a_command_with_completion() -> None:
    async with evil("abc") as (api, d, v):
        await d.press("M-x")
        await d.type("undo-tr")
        client = api.active_client()
        assert client is not None and client.prompt.active is not None
        labels = [c.label for c in client.prompt.active.candidates]
        assert labels[0] == "undo-travel"
        await d.press("ESC")


async def keys_give(text: str, keys: str, *, typed: str | None = None) -> tuple[str, tuple[int, int]]:
    async with evil(text) as (api, d, v):
        await d.press(keys)
        if typed is not None:
            await d.type(typed)
            await d.press("ESC")
        await idle(d)
        return body(v), head(v)


@pytest.mark.parametrize(
    ("text", "keys", "typed", "want"),
    [
        ("foo bar", "c w", "X", "X bar"),
        ("foo bar\nbaz", "w d w", None, "foo \nbaz"),
        ("", "3 i", "hi", "hihihi"),
        ("a b c d", "x . 2 .", None, "c d"),
        ("one two", "y i w w P", None, "one onetwo"),
        ("a\nb\nc", "V j d", None, "c"),
        ("a\nb", "> >", None, "    a\nb"),
        ("a\nb\nc", "j d G", None, "a"),
        ('say "hi there" now', 'f h c i "', "yo", 'say "yo" now'),
        ("a,b,c,d", "f , ; x", None, "a,bc,d"),
        ("x foo y foo", "w * x", None, "x foo y oo"),
        ("a x\nb\nc x", None, None, "b"),
        ("a\nb", "J", None, "a b"),
        ("hello", "~ ~", None, "HEllo"),
        ("abc", "r x", None, "xbc"),
        ("a b", "d $", None, ""),
        ("  foo", "c c", "x", "  x"),
        ("word", "A", "s", "words"),
        ("x", "o", "y", "x\ny"),
        ("(a (b) c)", "f b d a (", None, "(a  c)"),
        ("one. two. three.", "w w d )", None, "one. three."),
        ("a\n\nb\nc", "j j d }", None, "a\n\n"),
        ("abc", "v l y $ p", None, "abcab"),
        ("one two", "d e", None, " two"),
        ("one two", "w d b", None, "two"),
        ("a\nb\nc", "g j d d", None, "a\nc"),  # unwrapped, g j is j and g $ is $
        ("abc", "g $ x g 0 x", None, "b"),
    ],
)
def test_vim_keys(text: str, keys: str | None, typed: str | None, want: str) -> None:
    async def go() -> None:
        if keys is None:  # :g/x/d
            async with evil(text) as (api, d, v):
                await d.press(":")
                await d.type("g/x/d")
                await d.press("RET")
                assert body(v) == want
            return
        got, _ = await keys_give(text, keys, typed=typed)
        assert got == want

    run(go())


@async_test
async def test_insert_one_command_with_c_o() -> None:
    async with evil("abc") as (api, d, v):
        await d.press("A C-o 0")
        assert v.key_state == INSERT
        await d.type("X")
        await d.press("ESC")
        assert body(v) == "Xabc"


@async_test
async def test_command_jump_pushes_evil_jump() -> None:
    @command("t-far", jump=True)
    def far(view: View) -> None:
        view.select(SelectionSet.cursor(Position(3, 1)))

    @command("t-near")
    def near(view: View) -> None:
        view.select(SelectionSet.cursor(Position(1, 0)))

    @command("t-stay", jump=True)
    def stay(view: View) -> None: ...

    def setup(api: UserApi) -> None:
        for fn in (far, near, stay):
            api.register_command(fn)
        api.keymap.bind(KeyBind("<f5>", "t-far"), KeyBind("<f6>", "t-near"), KeyBind("<f7>", "t-stay"))

    async with evil("zero\none\ntwo\nthree", setup) as (_, d, v):
        await d.press("j l <f7> <f5>")
        assert head(v) == (3, 1)
        await d.press("C-o")
        assert head(v) == (1, 1)  # where t-far ran from; t-stay moved nothing, so pushed nothing
        await d.press("<f6> <f5> C-o")
        assert head(v) == (1, 0)


@async_test
async def test_emacs_state_types_and_moves() -> None:
    async with evil("") as (api, d, v):
        await d.press("C-z")
        assert v.key_state == EMACS
        await d.type("hello")
        await d.press("C-a C-d")
        assert body(v) == "ello"
        await d.press("C-z")
        assert v.key_state == NORMAL


@async_test
async def test_yank_reaches_the_clipboard_and_paste_reads_it() -> None:
    async with evil("abc") as (api, d, v):
        await d.press("y y")
        assert d.clipboard == "abc\n"
        d.clipboard = "from-outside"
        await d.press("$ p")
        assert body(v) == "abcfrom-outside"


@async_test
async def test_agent_drives_evil_with_commands() -> None:
    async with evil("one two three") as (api, d, v):
        agent = api.child("agent", label="bot")
        with agent.acting():
            await api.commands.run("evil-operator-apply", view=v, operator="delete", motion="word", count=2,
                                   unattended=True)
        assert body(v) == "three"
        assert v.buffer.undo()
        assert body(v) == "one two three"


@async_test
async def test_foreign_macro_asks_when_configured() -> None:
    def setup(api: UserApi) -> None:
        api.enable(EvilPlugin, confirm_foreign_macros=True)

    async with evil("abc", setup) as (api, d, v):
        evil_service = api.service(Evil)
        evil_service.set_register("a", RegisterValue(("x",), "char", "agent", "set"))
        await d.press("@ a")
        client = api.active_client()
        assert client is not None and client.prompt.active is not None
        assert "agent" in client.prompt.active.label
        await d.press("ESC ESC")
        await idle(d)
        assert body(v) == "abc"


@pytest.mark.security
@async_test
async def test_a_macro_an_agent_session_wrote_always_asks_the_user() -> None:
    async with evil("abc") as (api, d, v):  # confirm_foreign_macros is off
        api.service(Evil).set_register("a", RegisterValue(("x",), "char", "core:agent-1", "set"))
        await d.press("@ a")
        client = api.active_client()
        assert client is not None and client.prompt.active is not None
        assert "core:agent-1" in client.prompt.active.label and client.prompt.active.answerer == USER
        await d.press("ESC ESC")
        await idle(d)
        assert body(v) == "abc"


@async_test
async def test_double_click_selects_a_word_in_visual_state() -> None:
    async with evil("foo bar") as (api, d, v):
        await d.send(WindowFocus(True))
        vf = d.view_frame(v.id)
        assert vf is not None
        await d.send(Mouse(MouseKind.PRESS, vf.area.top, vf.area.left + vf.gutter_width + 5, button=1, clicks=2))
        assert v.key_state == VISUAL
        assert str(v.buffer.text.slice(v.selections.main.range)) == "bar"


@async_test
async def test_which_key_lists_leader_keys_after_a_pause() -> None:
    def setup(api: UserApi) -> None:
        api.enable(WhichKeyPlugin, delay=0.0)

    async with evil("", setup) as (api, d, v):
        await d.press("SPC")
        for _ in range(50):
            await asyncio.sleep(0.01)
            client = api.active_client()
            if client is not None and client.layout.floats():
                break
        client = api.active_client()
        assert client is not None
        floats = client.layout.floats()
        assert floats, "which-key didn't show"
        listing = str(floats[0].buffer.text)
        assert "+file" in listing and "find and pick" in listing  # findandpick's label
        await d.press("ESC")


async def click(d: Driver, v: View) -> None:
    await until(lambda: d.frame is not None and d.view_frame(v.id) is not None)
    vf = d.view_frame(v.id)
    assert vf is not None
    await d.send(Mouse(MouseKind.PRESS, vf.area.top, vf.area.left, button=1))
    await d.send(Mouse(MouseKind.RELEASE, vf.area.top, vf.area.left, button=1))


@async_test
async def test_clicking_the_which_key_float_keeps_focus() -> None:
    def setup(api: UserApi) -> None:
        api.enable(WhichKeyPlugin, delay=0.0)

    async with evil("", setup) as (api, d, v):
        client = api.active_client()
        assert client is not None
        await d.press("SPC")
        await until(lambda: bool(client.layout.floats()))
        [shown] = client.layout.floats()
        await click(d, shown)
        assert client.layout.active is v
        assert not [r for r in logged(api, ViewFocused) if r.event.view == shown.id]


@async_test
async def test_clicking_the_completion_float_keeps_the_prompt() -> None:
    async with evil("") as (api, d, v):
        await d.press("M-x")
        await d.type("key-desc")
        client = api.active_client()
        assert client is not None
        [float_] = [f for f in client.layout.floats() if f.buffer.name == "*completions*"]
        prompt_view = client.layout.active
        await click(d, float_)
        assert client.prompt.active is not None and client.layout.active is prompt_view
        await d.press("C-g")


@async_test
async def test_completion_shows_candidates_in_a_float() -> None:
    async with evil("") as (api, d, v):
        await d.press("M-x")
        await d.type("key-desc")
        client = api.active_client()
        assert client is not None
        floats = [f for f in client.layout.floats() if f.buffer.name == "*completions*"]
        assert floats and str(floats[0].buffer.text).startswith("key-describe")
        await d.press("RET")
        assert not [f for f in client.layout.floats() if f.buffer.name == "*completions*"]
        await d.press("SPC f f")
        assert "SPC f f runs findandpick-files" in d.echo()
        assert "Reached: " in d.echo() or "starter.py" in d.echo()


def test_ex_write_saves_the_file(tmp_path: Path) -> None:
    async def go() -> None:
        async with evil() as (api, d, v):
            v.show(await api.buffers.open(file(tmp_path, "a.txt", "old")))
            await d.press("c c")
            await d.type("new")
            await d.press("ESC :")
            await d.type("w")
            await d.press("RET")
            assert (tmp_path / "a.txt").read_text() == "new"
            await d.press(":")
            await d.type("w b.txt")
            await d.press("RET")
            assert (tmp_path / "b.txt").read_text() == "new"

    run(go())


# --- prompts in vim states -----------------------------------------------------------------


def active(api: UserApi) -> Any:
    client = api.active_client()
    assert client is not None and client.prompt.active is not None
    return client.prompt.active


@async_test
async def test_prompt_opens_in_insert_and_esc_leaves_for_normal() -> None:
    async with evil("abc") as (api, d, v):
        await d.press("M-x")
        assert active(api).view.key_state == INSERT
        await d.type("jk")  # evil.escape_keys don't apply in a prompt
        assert str(active(api).view.buffer.text) == "jk"
        await d.press("ESC")
        assert active(api).view.key_state == NORMAL
        await d.press("q")
        client = api.active_client()
        assert client is not None and client.prompt.active is None
        assert v.key_state == NORMAL


@async_test
async def test_prompt_normal_state_moves_the_selection_and_accepts() -> None:
    async with evil("abc") as (api, d, v):
        await d.press("M-x")
        await d.type("prompt-")
        n = len(active(api).candidates)
        assert n > 2
        await d.press("ESC j j")
        assert active(api).selected == 2
        await d.press("k")
        assert active(api).selected == 1
        await d.press("G")
        assert active(api).selected == n - 1
        await d.press("g g")
        assert active(api).selected == 0
        await d.press("2 j")
        assert active(api).selected == 2
        await d.press("ESC")
        client = api.active_client()
        assert client is not None and client.prompt.active is None


@async_test
async def test_prompt_normal_state_edits_the_input_with_vim_keys() -> None:
    async with evil("abc") as (api, d, v):
        await d.press("M-x")
        await d.type("foo bar baz")
        await d.press("ESC b d w")
        assert str(active(api).view.buffer.text) == "foo bar "
        await d.press("0 c w")
        assert active(api).view.key_state == INSERT
        await d.type("undo")
        await d.press("ESC A DEL DEL DEL DEL DEL")
        assert str(active(api).view.buffer.text) == "undo"
        await d.press("ESC RET")
        await idle(d)
        assert api.active_client().prompt.active is None  # type: ignore[union-attr]
        assert api.service(Evil).register(".") is None  # nothing typed in a prompt is kept for "."
        await d.press("i")
        await d.type("z")
        await d.press("ESC")
        assert api.service(Evil).register(".") == RegisterValue(("z",), "char", "evil", "set")


@async_test
async def test_prompt_ignores_keys_that_reach_beyond_it() -> None:
    async with evil("abc") as (api, d, v):
        await d.press("M-x")
        await d.type("x")
        await d.press("ESC")
        label = active(api).label
        for keys in ("SPC", ":", "/", "@", "o", "O", "v", "V", "C-w", "C-z", "Z Z", "m", "."):
            await d.press(keys)
            p = active(api)
            assert p.label == label, keys
            assert p.view.key_state == NORMAL, keys
            assert str(p.view.buffer.text) == "x", keys
        assert body(v) == "abc"
        await d.press("q")


@async_test
async def test_prompt_input_stays_one_line() -> None:
    async with evil("abc") as (api, d, v):
        await d.press("M-x")
        prompt_view = active(api).view
        with pytest.raises(ValueError, match="one line"):
            await api.commands.run("line-open", view=prompt_view)
        with pytest.raises(ValueError, match="one line"):
            await api.commands.run("newline-insert", view=prompt_view)
        assert str(prompt_view.buffer.text) == ""
        await d.press("C-g")


@async_test
async def test_prompt_yank_reaches_registers() -> None:
    async with evil("abc") as (api, d, v):
        await d.press("M-x")
        await d.type("hello")
        await d.press("ESC y y")
        assert d.clipboard == "hello\n"
        assert api.service(Evil).register('"') is not None
        await d.press("q")


async def _secret(api: UserApi) -> asyncio.Task[Any]:
    from tests.unit.interfaces.ui.ui_helpers import start_prompt

    return await start_prompt(api, lambda ctx: ctx.prompt.read_text("Password: ", secret=True))


@pytest.mark.security
@async_test
async def test_secret_prompt_normal_state_keeps_input_out_of_registers() -> None:
    async with evil("abc") as (api, d, v):
        await d.press("y y")
        before = api.service(Evil).registers()
        clip = d.clipboard
        task = await _secret(api)
        await d.type("hunter2")
        await d.press("ESC")
        p = active(api)
        assert p.secret and p.view.key_state == NORMAL
        await d.press("y y x")
        await d.press("0 ~")  # change case would write masks back
        await d.press("g U i w")
        await d.press("P")  # registers don't reach a secret prompt either
        await d.press("A")
        await d.type("X")
        await d.press("ESC RET")
        assert await asyncio.wait_for(task, 5) == "hunterX"
        assert api.service(Evil).registers() == before
        assert d.clipboard == clip
        assert api.service(Evil).register(".") is None


@async_test
async def test_prompt_select_and_toggle_mark_commands() -> None:
    from kelpye.interfaces.ui.prompt import Candidate
    from tests.unit.interfaces.ui.ui_helpers import start_prompt

    async with evil("abc") as (api, d, v):
        fruit = [Candidate("apple", 1), Candidate("apricot", 2), Candidate("banana", 3)]
        task = await start_prompt(api, lambda ctx: ctx.prompt.pick("Fruit: ", fruit, multi=True))
        await api.commands.run("prompt-select", index=-1)
        assert active(api).selected == 2
        await api.commands.run("prompt-mark-toggle")
        await api.commands.run("prompt-select", index=0)
        await api.commands.run("prompt-mark-toggle")
        await d.press("RET")
        pick = await asyncio.wait_for(task, 5)
        assert pick.values == (3, 1)
        await api.commands.run("ignore")


@async_test
async def test_evil_service_lists_and_deletes_marks() -> None:
    from kelpye_core_plugins.evil.interfaces import Mark

    async with evil("one\ntwo") as (api, d, v):
        await d.press("m a j l m B")
        ev = api.service(Evil)
        b = v.buffer.id
        assert ev.marks(b) == [Mark("a", b, Position(0, 0)), Mark("B", b, Position(1, 1))]
        await d.press("g g O")
        await d.type("zero")
        await d.press("ESC")
        assert Mark("B", b, Position(2, 1)) in ev.marks(b)  # marks follow edits
        ev.delete_mark(b, "B")
        ev.delete_mark(b, "a")
        ev.delete_mark(b, "c")  # not set: nothing happens
        assert [m.name for m in ev.marks(b)] == [".", "^"]
        with pytest.raises(ValueError):
            ev.delete_mark(b, "!")


@async_test
async def test_a_mark_set_before_an_edits_event_arrives_is_not_shifted_by_it() -> None:
    from kelpye_core_plugins.evil.interfaces import Mark
    from tests.unit.interfaces.harness import register

    async with evil("one\ntwo") as (api, d, v):
        b = v.buffer.id

        async def edit_then_mark(view: View) -> None:
            # BufferChanged for this edit is delivered after the run; the
            # marks are set from the text that already has the new line.
            view.buffer.apply([TextEdit(Range(Position(0, 0), Position(0, 0)), "zero\n")])
            view.select(SelectionSet.cursor(Position(2, 1)))
            await api.commands.run("evil-mark-set", view=view, name="a")
            await api.commands.run("evil-mark-set", view=view, name="B")

        register(api, edit_then_mark, "t-edit-then-mark")
        await api.commands.run("t-edit-then-mark", view=v)
        await idle(d)
        ev = api.service(Evil)
        assert str(v.buffer.text).split("\n")[2] == "two"
        assert Mark("a", b, Position(2, 1)) in ev.marks(b)
        assert Mark("B", b, Position(2, 1)) in ev.marks(b)
        # A later edit still moves them.
        await d.press("g g O")
        await d.type("top")
        await d.press("ESC")
        assert Mark("a", b, Position(3, 1)) in ev.marks(b)
        assert Mark("B", b, Position(3, 1)) in ev.marks(b)


@pytest.mark.security
@async_test
async def test_evil_service_clears_registers_without_the_clipboard() -> None:
    async with evil("abc") as (api, d, v):
        ev = api.service(Evil)
        ev.set_register("a", RegisterValue(("x",), "char", "user", "set"))
        ev.clear_register("A")
        assert ev.register("a") is None
        await d.press("y y")
        d.clipboard = "from-outside"
        assert ev.registers()['"'].text == "abc"  # as stored: the clipboard isn't read
        ev.clear_register("+")
        assert '"' not in ev.registers()
        assert d.clipboard == "from-outside"
        with pytest.raises(ValueError, match="read-only"):
            ev.clear_register("/")
        with pytest.raises(ValueError):
            ev.clear_register("!")


# --- a Visit waiting (kelpye --wait) ---------------------------------------------------------


async def ex(d: Driver, line: str) -> None:
    await d.press(":")
    await d.type(line)
    await d.press("RET")


@pytest.mark.parametrize("line, ok, saved", [("wq", True, "new"), ("x", True, "new"), ("q!", True, "old"),
                                              ("cq", False, "old")])
def test_ex_quits_finish_or_abort_a_waiting_visit(tmp_path: Path, line: str, ok: bool, saved: str) -> None:
    from kelpye.interfaces.ui.client import PROTOCOL_VERSION
    from kelpye.interfaces.ui.visit import Visit
    from tests.unit.interfaces.harness import clients_core

    async def go() -> None:
        file(tmp_path, "msg.txt", "old")
        async with evil() as (api, d, _):
            visiting = await clients_core(api).visit(Visit(PROTOCOL_VERSION, str(tmp_path), ("msg.txt",), wait=True))
            v = view(api)
            assert v.buffer.name == "msg.txt" and api.visit_waiting(v.buffer)
            await d.press("c c")
            await d.type("new")
            await d.press("ESC")
            if line == "q!":
                await ex(d, "q")  # unsaved changes: refused, still waiting
                assert api.visit_waiting(v.buffer)
            await ex(d, line)
            assert await asyncio.wait_for(visiting.wait(), 5) is ok
            assert (tmp_path / "msg.txt").read_text() == saved
            assert not api.core.exit_requested.is_set()  # type: ignore[attr-defined]  # one View, yet kelpye stays

    run(go())


# --- wrapping (ui.wrap) --------------------------------------------------------------------------


@asynccontextmanager
async def wrapped(lines: list[str] | None = None) -> AsyncIterator[tuple[UserApi, Driver, View, int]]:
    """evil in a View wrapping by char; ``lines`` default to 50 lines of three rows each. Yields the text width too."""
    async with evil() as (api, d, v):
        api.at(v).values.set(WRAP, Wrap.CHAR)
        await idle(d)
        w = v.width  # beside the wrap column
        body = "\n".join(lines) if lines is not None else "\n".join("x" * (w * 3) for _ in range(50))
        v.buffer.apply([TextEdit(Range(Position(0, 0), Position(0, 0)), body.replace("W", "x" * w))])
        v.select(SelectionSet.cursor(Position(0, 3)))
        yield api, d, v, w


@async_test
async def test_jk_move_by_screen_row_keeping_the_rows_cell() -> None:
    async with wrapped(["WWxxxxx", "ab"]) as (api, d, v, w):
        for keys, want in (("j", (0, w + 3)), ("j", (0, 2 * w + 3)), ("j", (1, 1)), ("k", (0, 2 * w + 3)), ("k", (0, w + 3))):
            await d.press(keys)
            assert head(v) == want, keys
        await d.press("k k")  # k on the first row stays
        assert head(v) == (0, 3)


@async_test
async def test_counted_jk_operators_and_gj_go_by_line() -> None:
    async with wrapped() as (api, d, v, w):
        await d.press("2 j")
        assert head(v) == (2, 3)
        await d.press("g j")
        assert head(v) == (3, 3)
        await d.press("g k g k")
        assert head(v) == (1, 3)
        await d.press("d j")
        assert v.buffer.text.line_count == 48 and head(v) == (1, 0)


@async_test
async def test_g0_and_g_dollar_go_to_the_screen_rows_ends() -> None:
    async with wrapped(["WWxxxxx"]) as (api, d, v, w):
        await d.press("j g 0")
        assert head(v) == (0, w)
        await d.press("g $")
        assert head(v) == (0, 2 * w - 1)
        await d.press("j g $")
        assert head(v) == (0, 2 * w + 4)
        await d.press("0")
        assert head(v) == (0, 0)


@async_test
async def test_visual_j_extends_by_screen_row() -> None:
    async with wrapped(["WWxxxxx"]) as (api, d, v, w):
        await d.press("v j")
        assert v.selections.main.anchor == Position(0, 3) and head(v) == (0, w + 4)  # the char under the head is in


@async_test
async def test_dollar_then_j_sticks_to_row_ends() -> None:
    async with wrapped(["Wxxxxx", "WW"]) as (api, d, v, w):
        for keys, want in (("$", (0, w + 4)), ("j", (1, w - 1)), ("j", (1, 2 * w - 1))):
            await d.press(keys)
            assert head(v) == want, keys


@async_test
async def test_hml_go_to_screen_rows() -> None:
    async with wrapped() as (api, d, v, w):
        h = v.height
        for keys, row in (("L", h - 1), ("M", (h - 1) // 2), ("H", 0), ("2 H", 1)):
            await d.press(keys)
            line, k = divmod(row, 3)
            assert head(v) == (line, k * w), keys


@async_test
async def test_wheel_scrolls_rows_and_keeps_the_cursor_on_screen() -> None:
    async with wrapped() as (api, d, v, w):
        await until(lambda: d.frame is not None and d.view_frame(v.id) is not None)
        vf = d.view_frame(v.id)
        assert vf is not None
        await d.send(Mouse(MouseKind.WHEEL_DOWN, vf.area.top, vf.area.left))
        await until(lambda: v.top_row == 0 and v.top_line == 1)
        assert head(v) == (1, 3)  # its row scrolled out: the same cell of the first row shown
