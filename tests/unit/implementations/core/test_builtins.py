"""The core's own Commands: closing a window, exiting with or without
saving, toggling a View's wrap (implementations/core/builtins.py).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from kelpye.implementations.core.core import Core, start_core
from kelpye.interfaces import core_settings as cs
from kelpye.interfaces.commands import view_wrap_toggle
from kelpye.interfaces.config.scope import ScopeKind, ScopeRef
from kelpye.interfaces.runtime.agent_permissions import PermissionDenied
from kelpye.interfaces.runtime.command import Unattended
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.client import CloseRequested, Exit
from kelpye.interfaces.ui.keymap import Key, parse_keys
from kelpye.interfaces.ui.view import Wrap
from kelpye_core_plugins import starter
from tests.unit.interfaces.harness import HELLO, Driver, allow_agents, async_test, core, edit, editing, file, view
from tests.unit.interfaces.ui.ui_helpers import client

Setup = Callable[[UserApi], None]
RET = Key(parse_keys("RET")[0])


@asynccontextmanager
async def served(exit_with_last_client: bool = True, setup: Setup = editing) -> AsyncIterator[tuple[Core, UserApi]]:
    holder: dict[str, UserApi] = {}

    def init(api: UserApi) -> None:
        holder["api"] = api
        setup(api)

    core = await start_core(config_dir=None, init=init, exit_with_last_client=exit_with_last_client)
    try:
        yield core, holder["api"]
    finally:
        await core.close()


async def exits(d: Driver) -> list[Exit]:
    async with d._changed:
        await d._changed.wait_for(lambda: any(isinstance(o, Exit) for o in d.outputs))
    return [o for o in d.outputs if isinstance(o, Exit)]


@async_test
async def test_closing_the_last_window_exits_the_core() -> None:
    async with served() as (core, _):
        d = Driver(await core.attach(HELLO))
        await d.session.send(CloseRequested())
        assert await exits(d) == [Exit("kelpye exited")]
        assert core.exit_requested.is_set()


@async_test
async def test_closing_one_of_two_windows_detaches_only_it() -> None:
    async with served() as (core, _):
        first = Driver(await core.attach(HELLO))
        second = Driver(await core.attach(HELLO))
        await first.session.send(CloseRequested())
        assert await exits(first) == [Exit("window closed")]
        while len(core.clients.all()) != 1:
            await asyncio.sleep(0.01)
        assert not core.exit_requested.is_set()
        await second.close()


@async_test
async def test_a_daemon_core_stays_up_when_its_last_window_closes() -> None:
    async with served(exit_with_last_client=False) as (core, _):
        d = Driver(await core.attach(HELLO))
        await d.session.send(CloseRequested())
        assert await exits(d) == [Exit("window closed")]
        assert not core.exit_requested.is_set()


async def modified(api: UserApi, tmp_path: Path) -> Path:
    buffer = await api.buffers.open(file(tmp_path, "notes.txt", "old"))
    edit(buffer, Position(0, 0), "new ")
    return tmp_path / "notes.txt"


@pytest.mark.parametrize(
    ("moves", "saved", "exited"),
    [("", "new old", True), ("C-n", "old", True), ("C-n C-n", "old", False)],
    ids=["buffers-save", "discard", "cancel"],
)
@async_test
async def test_exiting_with_modified_buffers_asks_first(tmp_path: Path, moves: str, saved: str, exited: bool) -> None:
    async with served() as (core, api):
        path = await modified(api, tmp_path)
        d = Driver(await core.attach(HELLO))
        await d.send(CloseRequested())
        assert "1 modified buffer" in d.echo()
        if moves:
            await d.press(moves)
        if exited:
            await d.session.send(RET)
            await exits(d)
        else:
            await d.send(RET)
            assert d.echo() == "exit cancelled"
            await d.close()
        assert core.exit_requested.is_set() is exited
        assert path.read_text() == saved


@pytest.mark.security
@async_test
async def test_an_unattended_exit_with_modified_buffers_never_exits(tmp_path: Path) -> None:
    async with served() as (core, api):
        await modified(api, tmp_path)
        d = Driver(await core.attach(HELLO))
        with pytest.raises(Unattended):
            await api.commands.run("kelpye-exit", unattended=True)
        assert not core.exit_requested.is_set()
        await d.close()


@async_test
async def test_exit_kelpye_with_nothing_modified_exits_every_client() -> None:
    async with served(exit_with_last_client=False) as (core, api):
        first = Driver(await core.attach(HELLO))
        second = Driver(await core.attach(HELLO))
        await api.commands.run("kelpye-exit")
        assert await exits(first) == [Exit("kelpye exited")]
        assert await exits(second) == [Exit("kelpye exited")]
        assert core.exit_requested.is_set()


def job_running(api: UserApi) -> None:
    """A Buffer whose owner guards its close, as the terminal Plugin does for
    a running job.
    """
    owner = api.child("t-job-owner")
    with owner.acting():
        b = api.buffers.create("*t-job*")

        async def check(_: Buffer) -> str | None:
            return "*t-job* is running sleep"

        api.buffers.guard_close(b, check)


@pytest.mark.parametrize(("moves", "exited"), [("", True), ("C-n", False)], ids=["exit-anyway", "cancel"])
@async_test
async def test_exiting_with_a_guarded_buffer_asks_first(moves: str, exited: bool) -> None:
    async with served() as (core, api):
        job_running(api)
        d = Driver(await core.attach(HELLO))
        await d.send(CloseRequested())
        assert "*t-job* is running sleep" in d.echo()
        if moves:
            await d.press(moves)
        if exited:
            await d.session.send(RET)
            await exits(d)
        else:
            await d.send(RET)
            assert d.echo() == "exit cancelled"
            await d.close()
        assert core.exit_requested.is_set() is exited


@async_test
async def test_one_question_covers_modified_and_guarded_buffers(tmp_path: Path) -> None:
    async with served() as (core, api):
        await modified(api, tmp_path)
        job_running(api)
        d = Driver(await core.attach(HELLO))
        await d.send(CloseRequested())
        echo = d.echo()
        assert "1 modified buffer" in echo and "*t-job* is running sleep" in echo
        assert echo.count("unsaved") == 0  # the save question covers unsaved changes
        await d.press("C-n C-n")
        await d.send(RET)
        assert not core.exit_requested.is_set()
        await d.close()


@pytest.mark.security
@async_test
async def test_an_unattended_exit_with_a_guarded_buffer_never_exits() -> None:
    async with served() as (core, api):
        job_running(api)
        d = Driver(await core.attach(HELLO))
        with pytest.raises(Unattended):
            await api.commands.run("kelpye-exit", unattended=True)
        assert not core.exit_requested.is_set()
        await d.close()


def evil_job(api: UserApi) -> None:
    starter.activate(api)
    job_running(api)


@async_test
async def test_evil_quit_refuses_with_a_guarded_buffer_unless_forced() -> None:
    async with served(setup=evil_job) as (core, api):
        d = Driver(await core.attach(HELLO))
        client = api.active_client()
        assert client is not None
        view = client.view
        with pytest.raises(ValueError, match=r"\*t-job\* is running sleep \(add ! to override\)"):
            await api.commands.run("evil-ex", view=view, line="q")
        # With ! it goes on to kelpye-exit, which asks, like with unsaved changes.
        with pytest.raises(Unattended):
            await api.commands.run("evil-ex", view=view, line="q!", unattended=True)
        assert not core.exit_requested.is_set()
        await d.close()


# --- view-wrap-toggle ---------------------------------------------------------------------------


@async_test
async def test_toggle_view_wrap_cycles_off_word_char_at_the_view() -> None:
    async with core() as (api, _):
        v = view(api)
        got = [await api.commands.run(view_wrap_toggle, view=v) for _ in range(4)]
        assert got == ["word", "char", "off", "word"]
        r = api.settings.resolve(cs.WRAP, v)
        assert (r.value, r.provenance.source, r.provenance.scope) == (Wrap.WORD, "user", ScopeRef(ScopeKind.VIEW, v.id))
        assert api.settings.get(cs.WRAP) is Wrap.OFF  # only this View


@async_test
async def test_toggle_view_wrap_mode_sets_it_and_refuses_others() -> None:
    async with core() as (api, _):
        v = view(api)
        assert await api.commands.run(view_wrap_toggle.with_args(mode="char"), view=v) == "char"
        assert api.settings.get(cs.WRAP, v) is Wrap.CHAR
        with pytest.raises(ValueError):
            await api.commands.run(view_wrap_toggle.with_args(mode="sideways"), view=v)
        assert api.settings.get(cs.WRAP, v) is Wrap.CHAR


@pytest.mark.security
@async_test
async def test_toggle_view_wrap_by_a_session_writes_as_it_only_at_its_own_views() -> None:
    async with core(lambda api: allow_agents(api, view_wrap_toggle.name)) as (api, _):
        s = api.child("t-session", label="Agent", agent_session=True)
        theirs = view(api)
        with s.acting():
            own = client(api).layout.open(api.buffers.create("a", text="x"), beside=theirs, focus=False)
            await api.commands.run(view_wrap_toggle.with_args(mode="word"), view=own)
            with pytest.raises(PermissionDenied):
                await api.commands.run(view_wrap_toggle, view=theirs)
        r = api.settings.resolve(cs.WRAP, own)
        assert (r.value, r.provenance.source) == (Wrap.WORD, s.owner)
        assert api.settings.get(cs.WRAP, theirs) is Wrap.OFF


@async_test
async def test_toggle_view_wrap_is_allowed_for_agents_by_the_starter() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        decision = api.agent_permissions.decide(view_wrap_toggle.name)
        assert (decision.policy, decision.key) == ("allow", view_wrap_toggle.name)
