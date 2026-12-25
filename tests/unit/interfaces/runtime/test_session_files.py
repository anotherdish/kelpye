"""Taking back and bringing back what Turns did to files, on real files."""

from __future__ import annotations

import asyncio
import os
import subprocess
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath

import pytest

from kelpye.interfaces.core_settings import AGENT_CHECKPOINT_MB
from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.runtime.agent_sessions import (
    CantGoBack,
    FileAction,
    Prompt,
    Restored,
    SessionId,
    SessionState,
    TurnId,
)
from kelpye.interfaces.text.text import Position, Range, TextEdit
from tests.unit.fakes.acp_agent import Do, Hang, Say, Script, Step, Tool
from tests.unit.interfaces.harness import async_test
from tests.unit.interfaces.runtime.sessions_harness import SERVER, Sessions, sessions_core
from tests.unit.interfaces.ui.ui_helpers import until

type Edits = Mapping[str, str | None]


def edit(root: Path, edits: Edits) -> None:
    for name, text in edits.items():
        path = root / name
        if text is None:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)


def turn(root: Path, edits: Edits) -> list[Step]:
    return [Do(lambda: edit(root, edits)), Say("done")]


@asynccontextmanager
async def working(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *turns: Edits,
                  start: Edits) -> AsyncIterator[tuple[Sessions, Path, SessionId]]:
    """A Thread in ``/ws`` (holding ``start``) that ran ``turns``, each named u1, u2, …"""
    root = tmp_path / "ws"
    root.mkdir(exist_ok=True)
    edit(root, start)
    script = Script(cursors=True, resume=True, turns=[turn(root, t) for t in turns])
    async with sessions_core(monkeypatch, tmp_path, script, disk=True) as t:
        id = (await t.sessions.start(SERVER, directory=at(root))).id
        for n in range(len(turns)):
            await run(t, id, f"turn {n + 1}")
        yield t, root, id


def at(path: Path) -> Location:
    return Location(LOCAL, PurePosixPath(path))


async def run(t: Sessions, id: SessionId, text: str) -> None:
    await t.sessions.submit(id, Prompt.plain(text), cause=None)
    await t.until_state(id, SessionState.IDLE)


async def restore(t: Sessions, id: SessionId, to: str | None, *, undo: bool = False) -> Restored:
    plan = await t.sessions.plan_files(id, TurnId(to) if to is not None else None, undo=undo)
    done = await t.sessions.restore_files(plan)
    assert done.changes == plan.changes and not done.failed
    return done


def contents(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): p.read_text() for p in sorted(root.rglob("*")) if p.is_file()}


@async_test
async def test_back_forward_and_undo(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with working(monkeypatch, tmp_path, {"a": "2", "sub/new": "n"}, {"a": "3", "b": None},
                       start={"a": "1", "b": "b", "c": "c"}) as (t, root, id):
        os.chmod(root / "a", 0o600)
        (root / "c").write_text("yours")  # untouched by the agent, so never by a restore
        await restore(t, id, "u1")
        assert contents(root) == {"a": "2", "b": "b", "c": "yours", "sub/new": "n"}
        assert os.stat(root / "a").st_mode & 0o777 == 0o600
        await restore(t, id, None)
        assert contents(root) == {"a": "1", "b": "b", "c": "yours"}
        await restore(t, id, None, undo=True)
        assert contents(root)["a"] == "2"
        got = t.sessions.read(id)
        assert got is not None and (got.info.conversation.files_at, got.info.conversation.head) == ("u1", "u2")  # only the files moved
        await restore(t, id, "u2")
        assert contents(root) == {"a": "3", "c": "yours", "sub/new": "n"}
        assert "-1" in await t.sessions.diff(id, TurnId("u1")) and "+2" in await t.sessions.diff(id, TurnId("u1"))


@async_test
async def test_what_you_changed_since_is_merged_or_left_for_review(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    text = "1\n2\n3\n4\n5\n"
    async with working(monkeypatch, tmp_path, {"apart": "1\n2\n3\n4\nfive\n", "same": "1\n2\n3\n4\nfive\n", "new": "n"},
                       start={"apart": text, "same": text}) as (t, root, id):
        edit(root, {"apart": "one\n2\n3\n4\nfive\n", "same": "1\n2\n3\n4\nmine\n", "new": "mine"})
        done = await restore(t, id, None)
        assert {c.location.path.name: c.action for c in done.changes} == {
            "apart": FileAction.MERGE, "same": FileAction.REVIEW, "new": FileAction.LEAVE}
        assert contents(root) == {"apart": "one\n2\n3\n4\n5\n", "same": "1\n2\n3\n4\nmine\n", "new": "mine"}
        [review] = done.reviews
        assert review.base.endswith("five\n") and review.theirs == text


@async_test
async def test_a_file_you_save_during_the_turn_is_reviewed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    edit(root, {"a": "1\n", "b": "1\n"})
    script = Script(turns=[[Do(lambda: edit(root, {"b": "2\n"})), Hang()]])
    async with sessions_core(monkeypatch, tmp_path, script, disk=True) as t:
        id = (await t.sessions.start(SERVER, directory=at(root))).id
        await t.sessions.submit(id, Prompt.plain("go"), cause=None)
        await until(lambda: contents(root)["b"] == "2\n")
        b = await t.api.buffers.open(at(root / "a"))
        b.apply([TextEdit(Range(Position(0, 0), Position(0, 0)), "mine\n")])
        await t.api.buffers.save(b)
        t.sessions.cancel(id)
        await t.until_state(id, SessionState.IDLE)
        plan = await t.sessions.plan_files(id, None)
        assert {c.location.path.name: c.action for c in plan.changes} == {"a": FileAction.REVIEW, "b": FileAction.WRITE}


@async_test
async def test_with_two_threads_at_once_only_reported_files_go_back(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    script = Script(turns=[[Do(lambda: edit(root, {"mine": "1", "whose": "1"})),
                            Tool("c1", kind="edit", title="Edit", status="completed", locations=(str(root / "mine"),)),
                            Hang()]])
    async with sessions_core(monkeypatch, tmp_path, script, Script(turns=[[Hang()]]), disk=True) as t:
        ids = [(await t.sessions.start(SERVER, directory=at(root))).id for _ in range(2)]
        for id in ids:
            await t.sessions.submit(id, Prompt.plain("go"), cause=None)
        await until(lambda: len(contents(root)) == 2 and sum(len(a.seen["prompt"]) for a in t.agents) == 2)
        for id in ids:
            t.sessions.cancel(id)
            await t.until_state(id, SessionState.IDLE)
        first = next(i for i in ids if any(x.files is not None and x.files.changed for x in t.sessions.read(i).turns))  # type: ignore[union-attr]
        await restore(t, first, None)
        assert contents(root) == {"whose": "1"}


@async_test
async def test_checkpoints_outlive_a_restart_and_go_with_the_thread(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with working(monkeypatch, tmp_path, {"a": "2"}, start={"a": "1"}) as (t, root, id):
        pass
    async with sessions_core(monkeypatch, tmp_path, disk=True) as t:
        await restore(t, id, None)
        assert contents(root) == {"a": "1"}
        [store] = (tmp_path / "state/kelpye/checkpoints").iterdir()

        def refs() -> bytes:
            return subprocess.run(["git", "for-each-ref"], cwd=store, env={**os.environ, "GIT_DIR": str(store)},
                                  capture_output=True, check=True).stdout

        assert id.encode() in refs()
        await t.sessions.delete(id)
        await until(lambda: id.encode() not in refs())


@pytest.mark.security
@async_test
async def test_a_planted_link_never_takes_a_restore_outside(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with working(monkeypatch, tmp_path, {"dir/key": None}, start={"dir/key": "old", "x": "x"}) as (t, root, id):
        outside = tmp_path / "outside"
        outside.mkdir()
        (root / "dir").rmdir()
        (root / "dir").symlink_to(outside)
        done = await t.sessions.restore_files(await t.sessions.plan_files(id, None))
        assert [why for _, why in done.failed] == ["it now lies elsewhere, through a link"] and not list(outside.iterdir())
        got = t.sessions.read(id)
        assert got is not None and got.info.conversation.files_at == "u1"  # so that it can be tried again
        (root / "dir").unlink()
        await restore(t, id, None)
        assert contents(root) == {"dir/key": "old", "x": "x"}


@async_test
async def test_no_checkpoints_where_off_or_running(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with working(monkeypatch, tmp_path, {"a": "2"}, start={"a": "1"}) as (t, _, id):
        t.agent.script.turns.append([Hang()])
        await t.sessions.submit(id, Prompt.plain("go"), cause=None)
        with pytest.raises(CantGoBack, match="cancel it first"):
            await t.sessions.plan_files(id, None)
        await until(lambda: len(t.agent.seen["prompt"]) == 2)
        t.sessions.cancel(id)
        await t.until_state(id, SessionState.IDLE)
        t.api.values.set(AGENT_CHECKPOINT_MB, 0)
        await run(t, id, "unkept")
        with pytest.raises(CantGoBack, match="no checkpoints"):
            await t.sessions.plan_files(id, None)
        t.api.values.set(AGENT_CHECKPOINT_MB, 64)
        with pytest.raises(CantGoBack, match="has no checkpoint"):
            await t.sessions.plan_files(id, None)
        assert not (await t.sessions.plan_files(id, TurnId("u3"))).changes


@async_test
async def test_a_message_sent_while_files_go_back_waits(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with working(monkeypatch, tmp_path, {"a": "2"}, start={"a": "1"}) as (t, root, id):
        seen: list[str] = []
        t.agent.script.turns.append([Do(lambda: seen.append((root / "a").read_text()))])
        plan = await t.sessions.plan_files(id, None)
        restoring = asyncio.ensure_future(t.sessions.restore_files(plan))
        await asyncio.sleep(0)
        await run(t, id, "next")
        await restoring
        assert seen == ["1"]
