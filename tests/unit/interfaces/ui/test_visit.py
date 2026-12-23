"""Visit (ui/visit.py): files opened in an attached Client from outside it,
and waiting until they are finished."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

import pytest

from kelpye.interfaces.commands import visit_cancel, visit_done
from kelpye.interfaces.core_settings import VISIT_KEYS
from kelpye.interfaces.runtime.events import BufferCreated, CommandInvoked
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.agent import Peer
from kelpye.interfaces.ui.client import PROTOCOL_VERSION, Hello, VisitDone
from kelpye.interfaces.ui.keymap import Bound, parse_keys
from kelpye.interfaces.ui.visit import Visit, Visiting
from tests.unit.interfaces.harness import HELLO, Driver, async_test, clients_core, core, file, logged

WAIT = 5


def visit_keys(api: UserApi) -> None:
    api.values.set(VISIT_KEYS, {"C-c C-c": visit_done.name, "C-c C-k": visit_cancel.name})


def visit(tmp_path: Path, *files: str, terminal: str | None = None, wait: bool = False) -> Visit:
    return Visit(PROTOCOL_VERSION, str(tmp_path), files, terminal, wait)


def buffer_at(api: UserApi, path: Path):  # type: ignore[no-untyped-def]
    return next((b for b in api.buffers.all() if b.location is not None and b.location.path == path), None)


async def finished(visiting: Visiting) -> bool:
    return await asyncio.wait_for(visiting.wait(), WAIT)


async def eventually(check: Callable[[], bool]) -> None:
    for _ in range(250):
        if check():
            return
        await asyncio.sleep(0.02)
    assert check()


def test_a_visit_needs_files_and_a_short_printable_terminal_hint() -> None:
    with pytest.raises(ValueError):
        Visit(PROTOCOL_VERSION, "/u", ())
    with pytest.raises(ValueError):
        Visit(PROTOCOL_VERSION, "relative", ("a",))
    for bad in ("", "a b", "\x1b", "t" * 65):
        with pytest.raises(ValueError):
            Visit(PROTOCOL_VERSION, "/u", ("a",), bad)


@async_test
async def test_with_no_client_attached_nothing_is_opened(tmp_path: Path) -> None:
    file(tmp_path, "a.txt", "a\n")
    async with core(attach=False) as (api, _):
        visiting = await clients_core(api).visit(visit(tmp_path, "a.txt"))
        assert visiting.client is None
        assert buffer_at(api, tmp_path / "a.txt") is None
        with pytest.raises(ValueError):
            await visiting.wait()


@async_test
async def test_the_first_file_opens_in_another_view_and_takes_focus(tmp_path: Path) -> None:
    file(tmp_path, "a.txt", "a\n")
    file(tmp_path, "b.txt", "b\n")
    async with core(visit_keys) as (api, d):
        assert d is not None
        ctx = api.active_client()
        assert ctx is not None
        before = ctx.view
        visiting = await clients_core(api).visit(visit(tmp_path, "a.txt", "b.txt"))
        assert visiting.client == d.session.id
        assert ctx.view is not before and ctx.view.buffer.location.path == tmp_path / "a.txt"  # type: ignore[union-attr]
        assert len(ctx.layout.views()) == 2
        assert buffer_at(api, tmp_path / "b.txt") is not None  # opened, not shown


@async_test
async def test_a_terminal_hint_picks_the_client_showing_it_over_the_more_recent_one(tmp_path: Path) -> None:
    file(tmp_path, "a.txt", "a\n")
    async with core(visit_keys) as (api, a):
        assert a is not None
        b = Driver(await clients_core(api).attach(HELLO))
        try:
            terminal = api.buffers.create("*t*")
            in_b = api.clients()[1]
            in_b.view.show(terminal)
            await a.press("C-x")  # Client A is now the most recently active
            visiting = await clients_core(api).visit(visit(tmp_path, "a.txt", terminal=terminal.id))
            assert visiting.client == b.session.id
            assert in_b.view.buffer.location.path == tmp_path / "a.txt"  # type: ignore[union-attr]
            # An unknown hint falls back to the most recently active Client.
            file(tmp_path, "c.txt", "c\n")
            other = await clients_core(api).visit(visit(tmp_path, "c.txt", terminal="b-none"))
            assert other.client == api.active_client().client_id  # type: ignore[union-attr]
        finally:
            await b.close()


@async_test
async def test_provenance_records_where_the_visit_came_from(tmp_path: Path) -> None:
    file(tmp_path, "a.txt", "a\n")
    async with core(visit_keys) as (api, d):
        assert d is not None
        terminal = api.buffers.create("*t*")
        api.active_client().view.show(terminal)  # type: ignore[union-attr]
        api.profile.start()
        peer = Peer(pid=4121, parent_command=("/usr/bin/git", "commit"))
        await api.core.visit(visit(tmp_path, "a.txt", terminal=terminal.id), peer=peer)  # type: ignore[attr-defined]
        invoked = [r for r in logged(api, CommandInvoked) if r.event.command == "files-visit"][-1]
        args = dict(invoked.event.args)
        assert args["origin"] == "terminal *t*, git (pid 4121)"
        assert args["cwd"] == str(tmp_path) and args["paths"] == ["a.txt"]
        created = buffer_at(api, tmp_path / "a.txt")
        record = next(r for r in logged(api, BufferCreated) if r.event.buffer == created.id)  # type: ignore[union-attr]
        assert record.cause == invoked.id
        span = next(r for root in api.profile.turns(limit=100) for r in api.profile.tree(root.id) if r.name == "visit")
        attrs = dict(span.attrs)
        assert attrs["files"] == 1 and attrs["peer_pid"] == 4121 and attrs["terminal_found"] is True
        assert attrs["kelpye.visit.placement"] == "other"
        assert not any(isinstance(v, str) and "a.txt" in v for v in attrs.values())


@async_test
async def test_visit_done_saves_closes_and_finishes(tmp_path: Path) -> None:
    file(tmp_path, "msg.txt", "")
    async with core(visit_keys) as (api, d):
        assert d is not None
        visiting = await clients_core(api).visit(visit(tmp_path, "msg.txt", wait=True))
        b = buffer_at(api, tmp_path / "msg.txt")
        assert b is not None and api.visit_waiting(b)
        await eventually(lambda: "C-c C-c visit-done" in d.echo())
        b.apply([TextEdit(Range(Position(0, 0), Position(0, 0)), "fix: a bug")])
        await d.press("C-c C-c")
        assert await finished(visiting) is True
        assert (tmp_path / "msg.txt").read_text() == "fix: a bug"
        assert b.closed and not api.visit_waiting(b)
        assert len(api.active_client().layout.views()) == 1  # type: ignore[union-attr]  # its View closed


@async_test
async def test_visit_abort_closes_without_saving(tmp_path: Path) -> None:
    file(tmp_path, "msg.txt", "old")
    async with core(visit_keys) as (api, d):
        assert d is not None
        visiting = await clients_core(api).visit(visit(tmp_path, "msg.txt", wait=True))
        b = buffer_at(api, tmp_path / "msg.txt")
        assert b is not None
        b.apply([TextEdit(Range(Position(0, 0), Position(0, 0)), "new ")])
        await d.press("C-c C-k")
        assert await finished(visiting) is False
        assert (tmp_path / "msg.txt").read_text() == "old"
        assert b.closed


@async_test
async def test_closing_the_buffer_or_the_visits_view_finishes_and_detaching_fails(tmp_path: Path) -> None:
    file(tmp_path, "a.txt", "a")
    file(tmp_path, "b.txt", "b")
    async with core(visit_keys) as (api, d):
        assert d is not None
        visiting = await clients_core(api).visit(visit(tmp_path, "a.txt", wait=True))
        api.buffers.close(buffer_at(api, tmp_path / "a.txt"))  # type: ignore[arg-type]
        assert await finished(visiting) is True

        visiting = await clients_core(api).visit(visit(tmp_path, "b.txt", wait=True))
        ctx = api.active_client()
        assert ctx is not None
        ctx.layout.close(ctx.view)  # the View the Visit opened
        assert await finished(visiting) is True
        assert not buffer_at(api, tmp_path / "b.txt").closed  # type: ignore[union-attr]

        file(tmp_path, "c.txt", "c")
        visiting = await clients_core(api).visit(visit(tmp_path, "c.txt", wait=True))
        await d.close()
        assert await finished(visiting) is False


@async_test
async def test_several_files_are_finished_one_by_one(tmp_path: Path) -> None:
    file(tmp_path, "a.txt", "a")
    file(tmp_path, "b.txt", "b")
    async with core(visit_keys) as (api, d):
        assert d is not None
        visiting = await clients_core(api).visit(visit(tmp_path, "a.txt", "b.txt", wait=True))
        ctx = api.active_client()
        assert ctx is not None
        await d.press("C-c C-c")
        assert ctx.view.buffer.location.path == tmp_path / "b.txt"  # type: ignore[union-attr]  # shown next
        await d.press("C-c C-c")
        assert await finished(visiting) is True


@async_test
async def test_closing_the_visit_leaves_the_buffer_open_and_unbinds_its_keys(tmp_path: Path) -> None:
    file(tmp_path, "a.txt", "a")
    async with core(visit_keys) as (api, d):
        assert d is not None
        visiting = await clients_core(api).visit(visit(tmp_path, "a.txt", wait=True))
        b = buffer_at(api, tmp_path / "a.txt")
        assert b is not None
        view = api.active_client().view  # type: ignore[union-attr]
        bound = api.keys.resolve(parse_keys("C-c C-c"), view)
        assert isinstance(bound, Bound) and bound.command == visit_done.name
        assert bound.owner == "core:visit-wait" and bound.scope == b.ref  # type: ignore[attr-defined]
        await visiting.close()
        await eventually(lambda: not api.visit_waiting(b))  # over the wire, once the core sees it closed
        assert not b.closed
        assert not isinstance(api.keys.resolve(parse_keys("C-c C-c"), view), Bound)
        with pytest.raises(ValueError, match="no Visit is waiting"):
            await api.commands.run(visit_done, view=view)


@async_test
async def test_visit_keys_follow_the_setting(tmp_path: Path) -> None:
    file(tmp_path, "a.txt", "a")

    def setup(api: UserApi) -> None:
        api.values.set(VISIT_KEYS, {"C-x #": visit_done.name})

    async with core(setup) as (api, d):
        assert d is not None
        visiting = await clients_core(api).visit(visit(tmp_path, "a.txt", wait=True))
        await d.press("C-x #")
        assert await finished(visiting) is True


@async_test
async def test_a_window_hello_with_wait_gets_visit_done(tmp_path: Path) -> None:
    file(tmp_path, "msg.txt", "")
    hello = Hello(PROTOCOL_VERSION, "test", 80, 24, 8.0, 16.0, cwd=str(tmp_path), visit=("msg.txt",), wait=True)
    async with core(visit_keys, hello=hello) as (api, d):
        assert d is not None
        await eventually(lambda: (b := buffer_at(api, tmp_path / "msg.txt")) is not None and api.visit_waiting(b))
        await d.press("C-c C-k")
        await eventually(lambda: VisitDone(False) in d.outputs)
