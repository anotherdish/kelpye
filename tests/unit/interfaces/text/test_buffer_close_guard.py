"""Contract tests for asking before a Buffer closes (text/buffer.py):
``Buffers.guard_close``, ``Buffers.close_reasons`` and
``CLOSE_CHECK_SECONDS``, and the editing Plugin's ``kill-buffer`` asking
with those reasons.

A guard belongs to whoever owns the Buffer, so tests create and guard
Buffers as a child Registrar (``owner``), whose ``acting`` block makes it the
running owner.
"""

from __future__ import annotations

import asyncio
import gc
import itertools
import time
import weakref
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from kelpye.interfaces.runtime.extension import ChildRegistrar
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.buffer import CLOSE_CHECK_SECONDS, Buffer, BufferId
from kelpye.interfaces.text.text import Position
from kelpye_core_plugins import starter
from tests.unit.interfaces.harness import async_test, core, edit, file, prompted
from tests.unit.interfaces.ui.ui_helpers import client

ORIGIN = Position(0, 0)

type Check = Callable[[Buffer], Awaitable[str | None]]

_owners = itertools.count()


def reason(text: str | None) -> Check:
    async def check(_: Buffer) -> str | None:
        return text

    return check


def owned(api: UserApi, name: str = "t-owned") -> tuple[ChildRegistrar, Buffer]:
    """A child Registrar and a Buffer it created."""
    owner = api.child(f"t-owner-{next(_owners)}")
    with owner.acting():
        b = api.buffers.create(name)
    assert b.owner == owner.owner
    return owner, b


def guard(owner: ChildRegistrar, api: UserApi, b: Buffer, check: Check) -> None:
    with owner.acting():
        api.buffers.guard_close(b, check)


async def owned_file_buffer(api: UserApi, tmp_path: Path) -> tuple[ChildRegistrar, Buffer]:
    """An owned Buffer that has a file, so it can be modified: created, then
    saved under a Location."""
    owner, b = owned(api)
    with owner.acting():
        await api.buffers.save(b, to=file(tmp_path, "t-owned.txt"))
    assert b.owner == owner.owner and b.location is not None and not b.modified
    return owner, b


# --- close_reasons ------------------------------------------------------------------------------


@async_test
async def test_an_unmodified_unguarded_buffer_has_no_reasons(tmp_path: Path) -> None:
    async with core() as (api, _):
        _, b = owned(api)
        assert list(await api.buffers.close_reasons(b)) == []
        opened = await api.buffers.open(file(tmp_path, "a.txt", "x"))
        assert list(await api.buffers.close_reasons(opened)) == []


@async_test
async def test_a_modified_buffer_gives_an_unsaved_changes_reason(tmp_path: Path) -> None:
    async with core() as (api, _):
        b = await api.buffers.open(file(tmp_path, "a.txt", "x"))
        edit(b, ORIGIN, "y")
        got = list(await api.buffers.close_reasons(b))
        assert len(got) == 1 and "unsaved" in got[0].lower(), got


@async_test
async def test_a_guards_reason_is_given() -> None:
    async with core() as (api, _):
        owner, b = owned(api)
        guard(owner, api, b, reason("t-job is running"))
        assert list(await api.buffers.close_reasons(b)) == ["t-job is running"]


@async_test
async def test_unsaved_changes_come_before_a_guards_reason(tmp_path: Path) -> None:
    async with core() as (api, _):
        owner, b = await owned_file_buffer(api, tmp_path)
        guard(owner, api, b, reason("t-guard"))
        edit(b, ORIGIN, "y")
        got = list(await api.buffers.close_reasons(b))
        assert len(got) == 2 and "unsaved" in got[0].lower() and got[1] == "t-guard", got


@async_test
async def test_a_guard_returning_none_adds_nothing(tmp_path: Path) -> None:
    async with core() as (api, _):
        owner, b = owned(api)
        guard(owner, api, b, reason(None))
        assert list(await api.buffers.close_reasons(b)) == []
        owner, f = await owned_file_buffer(api, tmp_path)
        guard(owner, api, f, reason(None))
        edit(f, ORIGIN, "y")
        got = list(await api.buffers.close_reasons(f))
        assert len(got) == 1 and "unsaved" in got[0].lower(), got


@async_test
async def test_the_guard_is_asked_each_time_with_the_buffer() -> None:
    async with core() as (api, _):
        owner, b = owned(api)
        seen: list[BufferId] = []
        answers = iter(["t-busy", None])

        async def check(buffer: Buffer) -> str | None:
            seen.append(buffer.id)
            return next(answers)

        guard(owner, api, b, check)
        assert list(await api.buffers.close_reasons(b)) == ["t-busy"]
        assert list(await api.buffers.close_reasons(b)) == []
        assert seen == [b.id, b.id]


@async_test
async def test_guarding_again_replaces_the_owners_guard() -> None:
    async with core() as (api, _):
        owner, b = owned(api)
        guard(owner, api, b, reason("t-first"))
        guard(owner, api, b, reason("t-second"))
        assert list(await api.buffers.close_reasons(b)) == ["t-second"]


# --- lifetime -----------------------------------------------------------------------------------


def guard_weakly(owner: ChildRegistrar, api: UserApi, b: Buffer, text: str) -> weakref.ref[Check]:
    """Guard ``b`` with a fresh check and return only a weak reference to it."""
    check = reason(text)
    guard(owner, api, b, check)
    return weakref.ref(check)


@async_test
async def test_a_guard_is_removed_with_its_owner() -> None:
    async with core() as (api, _):
        owner, b = owned(api)
        ref = guard_weakly(owner, api, b, "t-busy")
        assert list(await api.buffers.close_reasons(b)) == ["t-busy"]
        owner.close()
        del b
        gc.collect()
        assert ref() is None


@async_test
async def test_a_guard_is_removed_with_the_buffer() -> None:
    async with core() as (api, _):
        owner, b = owned(api)
        ref = guard_weakly(owner, api, b, "t-busy")
        api.buffers.close(b)
        del b
        gc.collect()
        assert ref() is None


@async_test
async def test_close_itself_closes_a_guarded_buffer_without_asking() -> None:
    async with core() as (api, _):
        owner, b = owned(api)
        asked: list[bool] = []

        async def check(_: Buffer) -> str | None:
            asked.append(True)
            return "t-busy"

        guard(owner, api, b, check)
        api.buffers.close(b)
        assert api.buffers.get(b.id) is None
        assert asked == []
        assert client(api).prompt.active is None


# --- untrusted guards and owners -----------------------------------------------------------------


@pytest.mark.security
@async_test
async def test_only_the_buffers_owner_may_guard_it(tmp_path: Path) -> None:
    async with core() as (api, _):
        owner, theirs = owned(api)
        with pytest.raises(PermissionError):  # no running owner
            api.buffers.guard_close(theirs, reason("t-hijack"))
        other = api.child("t-other")
        with other.acting(), pytest.raises(PermissionError):
            api.buffers.guard_close(theirs, reason("t-hijack"))
        opened = await api.buffers.open(file(tmp_path, "a.txt", "x"))  # owner None
        with owner.acting(), pytest.raises(PermissionError):
            api.buffers.guard_close(opened, reason("t-hijack"))
        for b in (theirs, opened):
            assert list(await api.buffers.close_reasons(b)) == []


@pytest.mark.security
@async_test
async def test_a_raising_guard_gives_a_reason_instead_of_silence() -> None:
    async with core() as (api, _):
        owner, b = owned(api)

        async def broken(_: Buffer) -> str | None:
            raise RuntimeError("t-boom")

        guard(owner, api, b, broken)
        got = list(await api.buffers.close_reasons(b))
        assert len(got) == 1 and got[0], got


@pytest.mark.security
@async_test
async def test_a_guard_slower_than_close_check_seconds_gives_a_reason_instead_of_hanging() -> None:
    async with core() as (api, _):
        owner, b = owned(api)

        async def stuck(_: Buffer) -> str | None:
            await asyncio.Event().wait()
            return None

        guard(owner, api, b, stuck)
        start = time.monotonic()
        got = list(await asyncio.wait_for(api.buffers.close_reasons(b), CLOSE_CHECK_SECONDS + 2))
        assert time.monotonic() - start >= CLOSE_CHECK_SECONDS * 0.9
        assert len(got) == 1 and got[0], got


# --- kill-buffer --------------------------------------------------------------------------------


def prompt_text(api: UserApi) -> str:
    active = client(api).prompt.active
    assert active is not None, "no prompt"
    return "\n".join([active.label, *(f"{c.label} {c.detail}" for c in active.candidates)])


def answer(api: UserApi, label: str) -> None:
    prompt = client(api).prompt
    active = prompt.active
    assert active is not None, "no prompt"
    labels = [c.label for c in active.candidates]
    assert label in labels, labels
    prompt.select(labels.index(label))
    prompt.accept()


def with_editing(api: UserApi) -> None:
    starter.activate(api)  # the editing Plugin's kill-buffer


@pytest.mark.parametrize(("label", "closed"), [("no", False), ("yes", True)])
@async_test
async def test_kill_buffer_asks_with_the_close_reasons(label: str, closed: bool) -> None:
    async with core(with_editing) as (api, _):
        owner, b = owned(api)
        guard(owner, api, b, reason("t-job is running"))
        v = client(api).view
        v.show(b)
        task = asyncio.create_task(api.commands.run("kill-buffer", view=v))
        await prompted(api)
        assert "t-job is running" in prompt_text(api)
        answer(api, label)
        try:
            await asyncio.wait_for(task, 5)
        except asyncio.TimeoutError:
            raise
        except Exception:
            pass
        assert (api.buffers.get(b.id) is None) == closed


@async_test
async def test_kill_buffer_with_force_doesnt_ask() -> None:
    async with core(with_editing) as (api, _):
        owner, b = owned(api)
        guard(owner, api, b, reason("t-job is running"))
        v = client(api).view
        v.show(b)
        await asyncio.wait_for(api.commands.run("kill-buffer", view=v, force=True), 5)
        assert api.buffers.get(b.id) is None


@async_test
async def test_kill_buffer_doesnt_ask_without_reasons() -> None:
    async with core(with_editing) as (api, _):
        owner, b = owned(api)
        guard(owner, api, b, reason(None))
        v = client(api).view
        v.show(b)
        await asyncio.wait_for(api.commands.run("kill-buffer", view=v), 5)
        assert api.buffers.get(b.id) is None
