"""``@`` mentions: completing, sending, and opening them."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from kelpye.interfaces.ui.view_type import LIVE_INPUT
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.agent_threads import ThreadId, UserMessage
from kelpye.interfaces.runtime.content import Lines, Mention
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.decoration import Span
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.assistant.interfaces import MENTION
from kelpye_core_plugins.assistant.interfaces.commands import assistant_ask
from kelpye_core_plugins.completion.interfaces import DELAY, POPUP
from kelpye_core_plugins.lang.interfaces.requests import Completions, Trigger, TriggerKind
from tests.unit.fakes.acp_agent import Say, Script
from tests.unit.interfaces.harness import async_test
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.assistant.helpers import CODE, Env, env

FILES = {"/ws/src": None, "/ws/src/app.py": b"one\ntwo\nthree\n", "/ws/src/util.py": b"", "/ws/my notes.md": b"n\n",
         "/ws/.env.example": b"", "/other": None, "/other/app.py": b"x\n", "/other/only.py": b"y\n"}


@asynccontextmanager
async def thread(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **kw: Any) -> AsyncIterator[tuple[Env, ThreadId, View]]:
    def setup(api: UserApi) -> None:
        api.values.set(DELAY, 0.0)

    async with env(monkeypatch, tmp_path, Script(turns=[[Say("answer")]] * 4), then=setup, **kw) as e:
        for path, data in FILES.items():
            e.t.host.tree[PurePosixPath(path)] = data
        id = await e.new()
        v = e.view_of(id)
        client(e.api).layout.focus(v)
        yield e, id, v


def rows(e: Env) -> list[str]:
    p = next((f for f in client(e.api).layout.floats() if f.buffer.name == POPUP), None)
    return [] if p is None else [r.split("  ")[0].strip() for r in str(p.buffer.text).split("\n")]


def draft(e: Env, id: ThreadId) -> str:
    return e.assistant.views[id].transcript.input_text()  # type: ignore[attr-defined]


async def sent(e: Env, id: ThreadId) -> tuple[UserMessage, list[Any]]:
    """The last message, and the blocks its agent got."""
    def message() -> UserMessage | None:
        got = e.threads.get(id)
        assert got is not None
        found = [x.body for x in got.entries if isinstance(x.body, UserMessage)]
        return found[-1] if found else None

    await until(lambda: bool(e.t.agent.seen["prompt"]) and message() is not None)
    found = message()
    assert found is not None
    return found, list(e.t.agent.seen["prompt"][-1][1])


def links(blocks: list[Any]) -> list[str]:
    return [b.uri for b in blocks if b.type == "resource_link"]


# --- completing ---------------------------------------------------------------------------


@async_test
async def test_at_lists_the_workspace_and_ret_accepts_then_sends(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path) as (e, id, _v):
        await e.d.type("look at @")
        await until(lambda: "src/" in rows(e))
        assert {"m.py", ".env.example", "my notes.md"} <= set(rows(e))
        await e.d.type("app")
        await until(lambda: rows(e) == ["src/app.py"])
        await e.d.press("RET")
        assert draft(e, id) == "look at @src/app.py" and rows(e) == []
        await e.d.press("RET")
        message, blocks = await sent(e, id)
        assert message.text == "look at @src/app.py"
        assert message.mentions == (Mention(8, 19, Location.parse("/ws/src/app.py")),)
        assert "file:///ws/src/app.py" in links(blocks)


@async_test
async def test_deleting_widens_the_list_and_esc_only_closes_it(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path) as (e, id, v):
        await e.d.type("@src/ap")
        await until(lambda: rows(e) == ["src/app.py"])
        await e.d.press("DEL DEL")
        await until(lambda: "src/util.py" in rows(e))
        await e.d.press("ESC")
        assert rows(e) == [] and LIVE_INPUT in v.types and draft(e, id) == "@src/"


@async_test
async def test_a_path_with_spaces_is_quoted(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path) as (e, id, _v):
        await e.d.type("@notes")
        await until(lambda: rows(e) == ["my notes.md"])
        await e.d.press("TAB")
        assert draft(e, id) == '@"my notes.md"'
        await e.d.press("RET")
        message, _ = await sent(e, id)
        assert [m.location for m in message.mentions] == [Location.parse("/ws/my notes.md")]


@async_test
async def test_a_path_typed_in_full_is_sent_at_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path) as (e, id, _v):
        await e.d.type("@src/app.py")
        await until(lambda: rows(e) == [])
        await e.d.press("RET")
        message, _ = await sent(e, id)
        assert len(message.mentions) == 1


@async_test
async def test_the_list_opens_while_the_agent_writes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path) as (e, id, _v):
        await e.run(assistant_ask.name, e.code, question="go")
        await e.d.type("@uti")
        await e.shows(id, "answer")
        await until(lambda: rows(e) == ["src/util.py"])


@pytest.mark.security
@async_test
async def test_only_the_users_own_cursor_is_answered(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path) as (e, _id, v):
        await e.d.type("@src x")
        at = v.selections.main.head
        elsewhere = Completions(buffer=v.buffer, position=Position(at.line, at.col - 2),
                                trigger=Trigger(TriggerKind.INVOKED))
        assert await e.api.ask(elsewhere, at=v).collect() == []


# --- sending ------------------------------------------------------------------------------


@async_test
async def test_only_files_that_exist_are_mentions(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path) as (e, id, _v):
        text = "@dataclass a@b.c (@src/app.py#L2-3), @src @/other/app.py @../other/only.py."
        await e.run(assistant_ask.name, e.code, question=text)
        message, blocks = await sent(e, id)
        assert [(text[m.start:m.end], str(m.location.path), m.lines) for m in message.mentions] == [
            ("@src/app.py#L2-3", "/ws/src/app.py", Lines(2, 3)), ("@src", "/ws/src", None),
            ("@/other/app.py", "/other/app.py", None), ("@../other/only.py", "/other/only.py", None)]
        assert {"file:///ws/src/app.py#L2-L3", "file:///ws/src", "file:///other/app.py",
                "file:///other/only.py"} <= set(links(blocks))


@async_test
async def test_paths_follow_the_active_workspace_but_keep_the_file_they_named(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path) as (e, id, _v):
        await e.d.type("@src/app.py ")
        tv = e.assistant.view(id)  # type: ignore[attr-defined]
        await until(lambda: "src/app.py" in tv.paths)
        client(e.api).set_workspace(await e.api.workspaces.open(Location.parse("/other")))
        await e.d.type("@only.py ")
        await e.d.press("RET")
        message, _ = await sent(e, id)
        assert [str(m.location.path) for m in message.mentions] == ["/ws/src/app.py", "/other/only.py"]


@async_test
async def test_unsaved_edits_are_sent_with_the_link(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path, permissions={"agent-buffer-read": "prompt"}) as (e, id, _v):
        b = await e.api.buffers.open(Location.parse("/ws/src/app.py"))
        b.apply([TextEdit(Range(Position(0, 0), Position(0, 3)), "EDITED")])
        await e.run(assistant_ask.name, e.code, question="@src/app.py @src/util.py")
        _, blocks = await sent(e, id)
        assert {"file:///ws/src/app.py", "file:///ws/src/util.py"} <= set(links(blocks))
        assert any("EDITED" in getattr(b, "text", "") and "newer than the file" in b.text for b in blocks)


@async_test
async def test_long_unsaved_files_are_sent_as_their_changes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path) as (e, id, _v):
        e.t.host.tree[PurePosixPath("/ws/long.txt")] = b"same\n" * 2000
        b = await e.api.buffers.open(Location.parse("/ws/long.txt"))
        b.apply([TextEdit(Range(Position(1500, 0), Position(1500, 4)), "CHANGED")])
        await e.run(assistant_ask.name, e.code, question="@long.txt")
        _, blocks = await sent(e, id)
        [text] = [b.text for b in blocks if "CHANGED" in getattr(b, "text", "")]
        assert "+CHANGED" in text and "-same" in text and text.count("\n") < 40


@pytest.mark.security
@async_test
async def test_a_denied_read_keeps_the_text_back(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path, permissions={"agent-buffer-read": "deny"}) as (e, id, _v):
        b = await e.api.buffers.open(Location.parse("/ws/src/app.py"))
        b.apply([TextEdit(Range(Position(0, 0), Position(0, 3)), "EDITED")])
        await e.run(assistant_ask.name, e.code, question="@src/app.py")
        _, blocks = await sent(e, id)
        assert not any("EDITED" in getattr(b, "text", "") for b in blocks)
        assert "file:///ws/src/app.py" in links(blocks)


# --- in the Buffer -------------------------------------------------------------------------


@async_test
async def test_mentions_are_highlighted_and_open_from_the_transcript(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path) as (e, id, v):
        def marked() -> list[str]:
            decos = [*e.assistant.decorations(v), *e.assistant.decorate(v, 0, 999)]  # type: ignore[attr-defined]
            return [v.buffer.text.slice(d.range) for d in decos if isinstance(d, Span) and d.face == MENTION]

        await e.d.type("why @src/app.py#L3 @nope ")
        await until(lambda: marked() == ["@src/app.py#L3"])
        await e.d.press("RET")
        await e.shows(id, "answer")
        assert marked() == ["@src/app.py#L3"]
        await e.d.press("ESC")
        await e.d.press("g g w l")
        await e.d.press("RET")
        active = client(e.api).layout.active
        assert active.buffer.location == Location.parse("/ws/src/app.py")
        assert active.selections.main.head.line == 2


@async_test
async def test_a_recalled_message_keeps_its_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with thread(monkeypatch, tmp_path) as (e, id, _v):
        await e.run(assistant_ask.name, e.code, question="@src/app.py")
        await e.shows(id, "answer")
        await e.d.press("<up>")
        assert draft(e, id) == "@src/app.py"
        assert e.assistant.view(id).paths == {"src/app.py": Location.parse("/ws/src/app.py")}  # type: ignore[attr-defined]
        assert CODE.parent == Location.parse("/ws")
