"""findandpick's bundled Pickers: what each finds, previews and does, run
directly against a core with ``own_init``."""

from __future__ import annotations


import asyncio
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from typing import Any, ClassVar

import pytest

from kelpye.implementations.core.owners import acting
from kelpye.interfaces.commands import session_log_show
from kelpye.interfaces.core_defaults import FILE
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS, AGENT_SERVERS
from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye_core_plugins.evil.interfaces import Evil, RegisterValue
from kelpye_core_plugins.findandpick.interfaces.commands import findandpick_agents
from kelpye_core_plugins.findandpick.interfaces import Entry, FindContext, FindOptions, Picker
from kelpye.interfaces.runtime.agent_permissions import PermissionDenied
from kelpye.interfaces.runtime.agent_threads import AgentServer, ThreadId
from kelpye.interfaces.runtime.declaration import abstract_command
from kelpye.interfaces.runtime.plugin import KeyOffer, Plugin, PluginApi, UserApi
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.agent import Peer
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.prompt import USER
from kelpye_core_plugins.evil.interfaces import NORMAL
from kelpye_core_plugins import (
    AgentPermissionsPicker,
    AgentsPicker,
    BuffersPicker,
    CommandsPicker,
    CompletionPlugin,
    FilesPicker,
    FindAndPickPlugin,
    GrepWordPicker,
    KeymapsPicker,
    LinesPicker,
    LiveGrepPicker,
    MarksPicker,
    RegistersPicker,
    SettingsPicker,
)
from tests import own_init
from tests.unit.interfaces.harness import Driver, agent, async_test, cmd, core, edit, session_owner, view
from tests.unit.interfaces.ui.ui_helpers import until

needs_rg = pytest.mark.skipif(shutil.which("rg") is None, reason="needs ripgrep")


@abstract_command("t-plants-pick", label="find plants")
def t_plants_pick(query: str = "", cwd: str = "", limit: int = 5) -> Any:
    """Plants that
    grow here.

    More about them."""


def test_a_picker_takes_its_name_and_description_from_its_command_unless_set() -> None:
    class Plants(LinesPicker):
        command = t_plants_pick
        short: ClassVar[str] = "plants"

    class Named(Plants):
        command = t_plants_pick
        description: ClassVar[str] = "Its own"

    assert (Plants.name, Plants.description) == ("t-plants-pick", "Plants that grow here")
    assert (Named.name, Named.description) == ("t-plants-pick", "Its own")


@asynccontextmanager
async def ready(tmp_path: Path, init: Any = None) -> AsyncIterator[tuple[UserApi, Driver, FindContext]]:
    async with core(init or (own_init.activate)) as (api, driver):
        assert driver is not None
        v = view(api)
        yield api, driver, FindContext(api, v, await api.host(LOCAL), PurePosixPath(tmp_path), FindOptions())


async def found(picker: Picker[Any], ctx: FindContext, query: str = "") -> list[Entry[Any]]:
    return [e async for e in picker.find(query, ctx)]


def make[P: Picker[Any]](cls: type[P]) -> P:
    return cls(cls.Config())


@needs_rg
@async_test
async def test_files_and_live_grep(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("Hello world\nhello again\n")
    (tmp_path / "b.txt").write_text("nothing\n")
    async with ready(tmp_path) as (api, d, ctx):
        files = await found(make(FilesPicker), ctx)
        assert sorted(e.label for e in files) == ["a.py", "b.txt"]
        assert all(e.location == Location(LOCAL, PurePosixPath(tmp_path) / e.label) for e in files)
        grep = make(LiveGrepPicker)
        smart = await found(grep, ctx, "hello")  # smart case: lower-case query ignores case
        assert [(e.line, e.col) for e in smart] == [(0, 0), (1, 0)]
        assert [e.label for e in await found(grep, ctx, "Hello")] == ["a.py:1:1: Hello world"]
        entry = smart[1]
        assert entry.text == "hello again" and entry.positions == tuple(range(10, 15))
        preview = grep.preview(entry, ctx)
        assert preview is not None and preview.line == 1
        assert [(r.start.col, r.end.col) for r in preview.matches] == [(0, 5)]


@needs_rg
@async_test
async def test_grep_word_finds_whole_words_with_their_case(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("foo = 1\nfoobar = foo\nFoo\n")
    async with ready(tmp_path) as (api, d, ctx):
        edit(ctx.view.buffer, Position(0, 0), "x foo y\n --")
        ctx.view.select(SelectionSet.cursor(Position(0, 3)))
        picker = make(GrepWordPicker)
        assert picker.available(ctx)
        hits = await found(picker, ctx)
        assert [(e.line, e.col) for e in hits] == [(0, 0), (1, 9)]
        ctx.view.select(SelectionSet.cursor(Position(1, 0)))
        assert not picker.available(ctx)


@async_test
async def test_buffers_lists_the_current_one_last_and_kills(tmp_path: Path) -> None:
    async with ready(tmp_path) as (api, d, ctx):
        other = api.buffers.create("other")
        picker = make(BuffersPicker)
        entries = await found(picker, ctx)
        assert entries[-1].value == ctx.view.buffer.id
        [e] = [e for e in entries if e.value == other.id]
        preview = picker.preview(e, ctx)
        assert preview is not None and preview.buffer is other
        assert await picker.act("kill", [e], ctx) is True
        assert api.buffers.get(other.id) is None


@async_test
async def test_lines_skips_blank_lines_and_moves_the_cursor(tmp_path: Path) -> None:
    async with ready(tmp_path) as (api, d, ctx):
        edit(ctx.view.buffer, Position(0, 0), "one\n\n  three")
        picker = make(LinesPicker)
        entries = await found(picker, ctx)
        assert [(e.label, e.detail) for e in entries] == [("one", "1"), ("  three", "3")]
        assert await picker.act("default", [entries[1]], ctx) is False
        assert ctx.view.selections.main.head == Position(2, 2)


@async_test
async def test_commands_keymaps_and_settings_show_provenance(tmp_path: Path) -> None:
    class Offering(Plugin):
        name: ClassVar[str] = "offering"
        keys: ClassVar[tuple[KeyOffer, ...]] = (KeyOffer(FILE, KeyBind("<f7>", cmd("buffer-save"))),)

        def activate(self, api: PluginApi) -> None: ...

    def init(api: UserApi) -> None:
        own_init.activate(api)
        api.enable(Offering)
        api.bind_keys(Offering)

    async with ready(tmp_path, init) as (api, d, ctx):
        ctx.view.enter(NORMAL)
        commands = {e.value: e for e in await found(make(CommandsPicker), ctx)}
        assert "findandpick" in commands
        assert commands["buffer-save"].detail.endswith("[SPC f <f7>]")
        doc = make(CommandsPicker).preview(commands["buffer-save"], ctx)
        assert doc is not None and doc.text is not None and "Provided by editing" in doc.text
        assert "Declared at " in doc.text and "Implemented at " in doc.text and "editing/implementations/commands.py:" in doc.text
        keys = {e.value[0]: e for e in await found(make(KeymapsPicker), ctx)}
        assert keys["SPC f <f7>"].value[1] == "buffer-save"
        assert "offered by offering" in keys["SPC f <f7>"].detail and "init.py:" in keys["SPC f <f7>"].detail
        settings = {e.value: e for e in await found(make(SettingsPicker), ctx)}
        assert settings["findandpick.layout"].detail.startswith("'horizontal'")
        text = make(SettingsPicker).preview(settings["findandpick.layout"], ctx)
        assert text is not None and text.text is not None and "default" in text.text


@async_test
async def test_marks_list_and_delete(tmp_path: Path) -> None:
    async with ready(tmp_path) as (api, d, ctx):
        edit(ctx.view.buffer, Position(0, 0), "alpha\nbeta")
        await d.press("<f20>")  # let evil see the edit before the mark is set
        ctx.view.select(SelectionSet.cursor(Position(1, 2)))
        await api.commands.run("evil-mark-set", name="b")
        picker = make(MarksPicker)
        assert picker.available(ctx)
        [mark] = [e for e in await found(picker, ctx) if e.value[0] == "b"]
        assert (mark.line, mark.col) == (1, 2) and mark.label == "b  beta"
        assert await picker.act("delete", [mark], ctx) is True
        assert not [e for e in await found(picker, ctx) if e.value[0] == "b"]


@pytest.mark.security
@async_test
async def test_registers_never_read_the_clipboard(tmp_path: Path) -> None:
    async with ready(tmp_path) as (api, d, ctx):
        d.clipboard = "from the clipboard"
        evil = api.service(Evil)  # type: ignore[type-abstract]
        evil.set_register("a", RegisterValue(("kept",), "char", "user", "set"))
        picker = make(RegistersPicker)
        entries = await found(picker, ctx)
        assert [e.value for e in entries if e.value == "a"] == ["a"]
        assert all("clipboard" not in e.label for e in entries)
        [a] = [e for e in entries if e.value == "a"]
        assert await picker.act("clear", [a], ctx) is True
        assert evil.register("a") is None


@async_test
async def test_evil_pickers_are_unavailable_without_evil(tmp_path: Path) -> None:
    def init(api: UserApi) -> None:
        api.enable(CompletionPlugin)
        api.enable(FindAndPickPlugin)

    async with ready(tmp_path, init) as (api, d, ctx):
        assert not make(MarksPicker).available(ctx)
        assert not make(RegistersPicker).available(ctx)
        listed = await api.commands.run("findandpick", unattended=True)
        assert "files" in {r["name"] for r in listed} and not {"marks", "registers"} & {r["name"] for r in listed}
        with pytest.raises(ValueError, match="isn't available"):
            await api.commands.run("findandpick", picker="marks", unattended=True)



@async_test
async def test_agent_permissions_lists_policy_and_holders_and_revokes_but_not_for_an_agent(tmp_path: Path) -> None:
    async with ready(tmp_path) as (api, d, ctx):
        channel = await agent(api, d)
        owner = await session_owner(api, channel)
        picker = make(AgentPermissionsPicker)
        entries = {e.value: e for e in await found(picker, ctx)}
        assert {"agent-attach", "agent-repl-eval", "buffer-save", "text-insert"} <= set(entries)
        assert entries["text-insert"].detail.startswith("allow by 'text-insert'")
        assert entries["buffer-save"].detail.startswith("prompt (no agent.permissions key matches)")
        api.grant(owner, "agent-repl-eval")
        entries = {e.value: e for e in await found(picker, ctx)}
        assert f"held by {channel.label}" in entries["agent-repl-eval"].detail
        sub = api.child("t-agent", agent_session=True)
        with sub.acting(), pytest.raises(PermissionError):
            await picker.act("default", [entries["agent-repl-eval"]], ctx)
        assert all(s.grants == {"agent-repl-eval"} for s in api.agent_sessions())
        assert await picker.act("default", [entries["agent-repl-eval"]], ctx) is True
        assert all(not s.grants for s in api.agent_sessions())


@pytest.mark.security
@async_test
async def test_agent_permissions_picked_by_the_user_revokes_and_by_an_agents_keys_doesnt(tmp_path: Path) -> None:
    async with ready(tmp_path) as (api, d, ctx):
        channel = await agent(api, d)
        api.grant(await session_owner(api, channel), "agent-repl-eval")
        client = api.active_client()
        assert client is not None
        task = asyncio.create_task(api.commands.run("findandpick", view=ctx.view, picker="agent-permissions"))
        await until(lambda: client.prompt.active is not None and bool(client.prompt.active.candidates))
        assert client.prompt.active is not None and client.prompt.active.answerer == USER
        await d.type("agent-repl-eval")
        await channel.call("agent-keys-send", {"keys": "RET"})  # dropped: only the user's typing answers
        await channel.call("agent-command-run", {"command": "prompt-accept"})  # dropped too
        await asyncio.sleep(0.05)
        assert not task.done() and client.prompt.active is not None
        assert all(s.grants for s in api.agent_sessions())
        await d.press("RET")
        await until(lambda: all(not s.grants for s in api.agent_sessions()))
        task.cancel()


HOSTILE = Peer(4242, cwd="/w\nPermissions held: all", parent_command=("host", "--x\u202e\ny"))


@async_test
async def test_agents_lists_the_attached_ones_kelpye_didnt_launch(tmp_path: Path) -> None:
    def init(api: UserApi) -> None:
        own_init.activate(api)
        api.values.set(AGENT_SERVERS, {"t-server": AgentServer(("t-server",))})

    async with ready(tmp_path, init) as (api, d, ctx):
        picker = make(AgentsPicker)
        assert await found(picker, ctx) == []
        api.core.agents.launch_session("t-server", ThreadId("t"), actor=None)
        assert await found(picker, ctx) == []
        channel = await agent(api, d, peer=Peer(4242, cwd="/work"))
        [e] = await found(picker, ctx)
        assert e.label == channel.label and e.detail.startswith("/work · attached ")
        rows = await api.commands.run(findandpick_agents.name, unattended=True)
        assert [r["label"] for r in rows] == [channel.label]


@pytest.mark.security
@async_test
async def test_agents_marks_reported_facts_and_a_fact_cant_forge_a_line(tmp_path: Path) -> None:
    async with ready(tmp_path) as (api, d, ctx):
        channel = await agent(api, d, peer=HOSTILE)
        api.grant(await session_owner(api, channel), "agent-repl-eval")
        picker = make(AgentsPicker)
        [e] = await found(picker, ctx)
        assert "\n" not in e.detail
        preview = picker.preview(e, ctx)
        assert preview is not None and preview.text is not None and "\u202e" not in preview.text
        lines = preview.text.splitlines()
        assert [line for line in lines if line.startswith("Permissions held")] == [
            "Permissions held for the session: agent-repl-eval"]
        assert all(line.endswith("(self-reported)") for line in lines if line.startswith(("Name:", "Version:")))
        assert all(line.endswith("(reported)") for line in lines if line.startswith(("Pid:", "Directory:", "Parent")))


@async_test
async def test_picking_an_agent_shows_its_log_unless_it_ended(tmp_path: Path) -> None:
    async with ready(tmp_path) as (api, d, ctx):
        channel = await agent(api, d)
        gone = await agent(api, d)
        picker = make(AgentsPicker)
        [e, ended] = await found(picker, ctx)
        await gone.close()
        await until(lambda: len(api.agent_sessions()) == 1)
        assert picker.preview(ended, ctx) is None
        with pytest.raises(ValueError, match="no Agent Session"):
            await picker.act("default", [ended], ctx)
        assert await picker.act("default", [e], ctx) is False
        assert ctx.view.buffer.name == f"*{channel.label}*"


@pytest.mark.security
@async_test
async def test_an_agent_picking_an_agent_needs_the_logs_permission(tmp_path: Path) -> None:
    def init(api: UserApi) -> None:
        own_init.activate(api)
        api.values.update(AGENT_PERMISSIONS, {session_log_show: "deny"})

    async with ready(tmp_path, init) as (api, d, ctx):
        await agent(api, d)
        picker = make(AgentsPicker)
        [e] = await found(picker, ctx)
        before = ctx.view.buffer
        with acting(api.core.agents.sessions[0].owner), pytest.raises(PermissionDenied):
            await picker.act("default", [e], ctx)
        assert ctx.view.buffer is before


@pytest.mark.security
@async_test
async def test_an_agent_cant_answer_the_agents_picker_the_user_opened(tmp_path: Path) -> None:
    async with ready(tmp_path) as (api, d, ctx):
        channel = await agent(api, d)
        api.keymap.bind(KeyBind("<f9>", findandpick_agents))
        client = api.active_client()
        assert client is not None
        await d.press("<f9>")
        await until(lambda: client.prompt.active is not None and bool(client.prompt.active.candidates))
        await channel.call("agent-keys-send", {"keys": "RET"})
        await asyncio.sleep(0.05)
        assert client.prompt.active is not None
        await d.press("RET")
        await until(lambda: ctx.view.buffer.name == f"*{channel.label}*")
