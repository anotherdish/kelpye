"""Going back with the files, through the assistant's Commands, on real files."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from kelpye.interfaces.runtime.agent_sessions import Notice, SessionId
from kelpye_core_plugins.assistant.interfaces.commands import (
    assistant_branches_show,
    assistant_files_undo,
    assistant_turn_diff,
    assistant_turn_goto,
    assistant_turns_list,
)
from tests.unit.fakes.acp_agent import Do, Say, Script, Step
from tests.unit.interfaces.harness import async_test, edit
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.assistant.helpers import CODE_TEXT, Env, env
from tests.unit.kelpye_core_plugins.assistant.interfaces.test_branches import ask, tree

TWO = CODE_TEXT.replace("return x", "return 2")
THREE = TWO.replace("def f(x)", "def three(x)")


@asynccontextmanager
async def worked(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[tuple[Env, SessionId, Path]]:
    """A Thread whose first Turn wrote ``TWO`` to m.py, and whose second wrote ``THREE`` and ``new.py``."""
    m = tmp_path / "ws/m.py"

    def second() -> None:
        m.write_text(THREE)
        m.with_name("new.py").write_text("new\n")

    turns: list[list[Step]] = [[Do(lambda: m.write_text(TWO)), Say("one")], [Do(second), Say("two")], [Say("three")]]
    async with env(monkeypatch, tmp_path, Script(cursors=True, resume=True, turns=turns), disk=True) as e:
        id = await e.new()
        await ask(e, id, "first")
        await ask(e, id, "second")
        yield e, id, m


async def answer(e: Env, text: str) -> None:
    prompt = client(e.api).prompt
    await until(lambda: prompt.active is not None)
    await e.d.type(text)
    await e.d.press("RET")


def notices(e: Env, id: SessionId) -> list[str]:
    got = e.sessions.read(id)
    assert got is not None
    return [x.body.text for x in got.entries if isinstance(x.body, Notice)]


@async_test
async def test_going_back_asks_what_goes_and_lists_the_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with worked(monkeypatch, tmp_path) as (e, id, m):
        v = await tree(e, id)
        assert "1 file" in v.buffer.text.line(1) and "2 files" in v.buffer.text.line(2)
        await e.d.press("k")
        await e.d.press("RET")
        await answer(e, "list the")
        await until(lambda: any(b.name == "*files to put back*" and "delete: " in str(b.text) and "write: " in str(b.text)
                                for b in e.api.buffers.all(unlisted=True)))
        await answer(e, "conversation and")
        await until(lambda: not m.with_name("new.py").exists() and m.read_text() == TWO)
        await until(lambda: e.info(id).conversation.head == "u1" and e.info(id).conversation.files_at == "u1")
        await e.shows(id, "Files put back: 2")
        assert "second" not in e.text(id)
        await e.run(assistant_files_undo.name, session=id)
        assert m.read_text() == THREE and m.with_name("new.py").exists() and e.info(id).conversation.head == "u1"
        assert "the files are here" in str((await tree(e, id)).buffer.text)


@async_test
async def test_only_the_conversation_or_only_the_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with worked(monkeypatch, tmp_path) as (e, id, m):
        await e.run(assistant_turn_goto.name, turn="u1", restore="conversation", session=id)
        assert m.read_text() == THREE and e.info(id).conversation.head == "u1"
        await e.run(assistant_turn_goto.name, turn="u2", restore="conversation", session=id)
        await e.run(assistant_turn_goto.name, turn="u1", before=True, restore="files", session=id)
        assert m.read_text() == CODE_TEXT and e.info(id).conversation.head == "u2" and e.info(id).conversation.files_at is None


@async_test
async def test_your_overlapping_edit_is_reviewed_in_its_buffer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with worked(monkeypatch, tmp_path) as (e, id, m):
        m.write_text(THREE.replace("three", "mine"))
        await e.run(assistant_turn_goto.name, turn="u1", restore="both", session=id)

        def review() -> str:
            return next((str(f.buffer.text) for f in client(e.api).layout.floats()
                         if f.buffer.name.startswith("*disk changes")), "")

        await until(lambda: "goes back: 1 change" in review())
        assert "-def mine(x):" in review() and "+def f(x):" in review() and "mine" in m.read_text()
        assert "(to review)" in notices(e, id)[-1]


@async_test
async def test_a_buffer_open_on_a_restored_file_keeps_your_unsaved_edits(monkeypatch: pytest.MonkeyPatch,
                                                                         tmp_path: Path) -> None:
    async with worked(monkeypatch, tmp_path) as (e, id, m):
        b = e.code.buffer
        await until(lambda: str(b.text) == THREE)
        edit(b, b.text.position_at(len(THREE)), "# mine\n")
        await e.run(assistant_turn_goto.name, turn="u1", restore="both", session=id)
        await until(lambda: str(b.text) == TWO + "# mine\n")
        assert m.read_text() == TWO


@async_test
async def test_a_turns_changes_are_shown_and_listed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with worked(monkeypatch, tmp_path) as (e, id, _):
        text = await e.run(assistant_turn_diff.name, turn="u1", session=id)
        assert "-    return x" in text and "+    return 2" in text and "new.py" not in text
        assert [t["files"] for t in await e.run(assistant_turns_list.name, session=id)] == [["m.py"], ["m.py", "new.py"]]
        await e.run(assistant_branches_show.name, session=id)
        await e.d.press("d")
        await until(lambda: any(b.name == "*turn changes*" and "+new" in str(b.text)
                                for b in e.api.buffers.all(unlisted=True)))
