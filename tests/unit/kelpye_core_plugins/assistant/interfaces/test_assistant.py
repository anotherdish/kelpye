"""The assistant's Commands over a real program: which session they mean, where
it is shown, and that a question is only ever put in its input."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from pathlib import Path

import pytest

from kelpye.implementations.core.owners import acting
from kelpye.interfaces.commands import config_reload, session_stop
from kelpye.interfaces.runtime.terminal import TerminalState
from kelpye.interfaces.text.selection import Selection, SelectionSet
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.view import Region
from kelpye_core_plugins.annotations.interfaces.models import Annotation
from kelpye_core_plugins.annotations.interfaces.service import Annotations, Origin
from kelpye_core_plugins.assistant.interfaces.commands import (
    assistant,
    assistant_ask,
    assistant_explain_at_point,
    assistant_new,
)
from tests.unit.interfaces.harness import async_test
from tests.unit.interfaces.runtime.harness_helpers import Mod, fake
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.assistant.helpers import Env, env

PASTED = re.compile(r"\x1b\[200~(.*?)\x1b\[201~", re.S)


def pasted(e: Env) -> list[str]:
    return PASTED.findall(e.typed())


@async_test
async def test_a_new_one_opens_in_the_right_dock_and_the_next_takes_its_place(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path) as e:
        layout = client(e.api).layout
        _, first = await e.new()
        view = layout.active
        assert view.buffer is first.buffer and layout.region_of(view) is Region.RIGHT
        _, second = await e.new()
        assert layout.active is view and view.buffer is second.buffer
        layout.focus(e.code)
        await e.run(assistant.name, e.code)
        assert layout.active is view and view.buffer is second.buffer
        await e.run(assistant.name, e.code, session=first.session)
        assert view.buffer is first.buffer
        layout.focus(e.code)
        await e.run(assistant.name, e.code)  # the one shown, not the newest
        assert view.buffer is first.buffer and len(e.starts()) == 2


@async_test
async def test_with_none_here_going_to_it_starts_one(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path) as e:
        await e.run(assistant.name, e.code)
        await until(lambda: len(e.starts()) == 1)
        assert e.starts()[0]["cwd"] == str(e.root) and e.starts()[0]["argv"] == ["--config", "x"]


@async_test
async def test_a_first_question_goes_with_the_launch_and_the_next_waits_unsent(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path) as e:
        e.at(1, 6)
        await e.run(assistant_ask.name, e.code, question="why?")
        await until(lambda: len(e.starts()) == 1)
        assert e.starts()[0]["argv"][-1] == " In m.py:2: why?"
        e.code.select(SelectionSet((Selection(Position(0, 0), Position(2, 0)),)))
        await e.run(assistant_ask.name, e.code, question="two\nlines\x1b[201~\r")
        await until(lambda: bool(pasted(e)))
        [text] = pasted(e)
        assert text.startswith("In m.py:1-2: two\rlines") and "\x1b" not in text
        assert e.typed().endswith("\x1b[201~")  # and no Enter after it
        assert client(e.api).layout.active.buffer.type.name == "harness" and len(e.starts()) == 1


@async_test
async def test_a_harness_without_bracketed_paste_gets_one_line(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("kelpye.implementations.core.harness_link.PASTE_SECONDS", 0.1)
    notes = tmp_path / "notes"
    plain = fake(notes)
    object.__setattr__(plain, "env", {**plain.env, "T_PLAIN": "1"})
    async with env(monkeypatch, tmp_path, harnesses={"fake": plain}) as e:
        await e.new()
        await e.run(assistant_ask.name, e.code, question="two\n\tlines")
        await until(lambda: "lines" in e.typed())
        assert e.typed().endswith("two lines") and "\r" not in e.typed()


@async_test
async def test_explaining_asks_for_an_annotation_on_that_very_text(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path) as e:
        await e.new()
        e.at(0, 6)  # the x of f(x), not the one it returns
        await e.run(assistant_explain_at_point.name, e.code)
        await until(lambda: bool(pasted(e)))
        [text] = pasted(e)
        assert text.startswith("In m.py:1: explain x") and "agent-annotations-add" in text
        selector = json.loads(text[text.index("{"):])
        [placed] = await e.api.service(Annotations).add(
            Origin("t", "t"), [Annotation.model_validate({"selector": selector, "body": "b"})], view=e.code)
        assert placed.resolution.range.start == Position(0, 6)


@pytest.mark.security
@async_test
async def test_a_secret_beside_the_text_is_left_out(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    secret = "ghp_" + "a1B2c3D4e5F6g7H8i9J0" + "k1L2m3N4o5P6q7R8"
    async with env(monkeypatch, tmp_path) as e:
        await e.new()
        from kelpye.interfaces.text.text import Range, TextEdit
        text = f"x x\ntoken = '{secret}' x\n"
        last = e.code.buffer.text.line_count - 1
        e.code.buffer.apply([TextEdit(Range(Position(0, 0), Position(last, 0)), text)])
        e.at(1, len(f"token = '{secret}' "))
        await e.run(assistant_explain_at_point.name, e.code)
        await until(lambda: bool(pasted(e)))
        assert secret not in e.typed() and '"range"' in pasted(e)[0]


@pytest.mark.security
@async_test
async def test_the_middle_of_a_secret_is_left_out(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from kelpye.interfaces.text.text import Range, TextEdit
    body = [hashlib.sha512(str(n).encode()).hexdigest()[:64] for n in range(40)]
    kind = "RSA PRIVATE KEY"
    async with env(monkeypatch, tmp_path) as e:
        await e.new()
        last = e.code.buffer.text.line_count - 1
        text = "\n".join([f"-----BEGIN {kind}-----", *body, f"-----END {kind}-----", ""])
        e.code.buffer.apply([TextEdit(Range(Position(0, 0), Position(last, 0)), text)])
        e.at(20, 5)
        await e.run(assistant_explain_at_point.name, e.code)
        await until(lambda: bool(pasted(e)))
        assert not any(line in e.typed() for line in body) and '"range"' in pasted(e)[0]


@async_test
async def test_one_put_in_its_queue_leaves_the_user_in_the_code(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path, linked=True) as e:
        _, t = await e.new()
        mod, layout = await Mod.of(e.api, e.starts()[0]), client(e.api).layout
        layout.close(layout.active)
        layout.focus(e.code)
        taking = asyncio.create_task(mod.take())
        await asyncio.sleep(0.02)
        await e.run(assistant_ask.name, e.code, question="why?")
        assert (await taking)["text"].endswith("why?") and not pasted(e)
        assert layout.active is e.code and t.buffer in [v.buffer for v in layout.views()]


@async_test
async def test_a_clean_exit_closes_its_tab_and_a_failure_stays(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path) as e:
        layout = client(e.api).layout
        _, good = await e.new()
        good.send(b"exit0")
        await until(lambda: good.buffer.closed)
        assert all(layout.region_of(v) is Region.MAIN for v in layout.views())
        _, bad = await e.new()
        bad.send(b"exit2")
        await until(lambda: bad.state is TerminalState.ENDED)
        await asyncio.sleep(0.1)
        assert not bad.buffer.closed and layout.active.buffer is bad.buffer


@pytest.mark.usefixtures("reloads_plugins")
@async_test
async def test_hiding_it_leaves_it_running_and_a_reload_does_too(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path) as e:
        info, t = await e.new()
        layout = client(e.api).layout
        layout.close(layout.active)
        assert t.state is TerminalState.RUNNING
        await e.run(config_reload.name)
        assert t.state is TerminalState.RUNNING and [s.id for s in e.api.agent_sessions.live()] == [info.id]
        layout = client(e.api).layout
        await e.run(assistant_ask.name, layout.active, question="still there?")
        await until(lambda: bool(pasted(e)))
        assert len(e.starts()) == 1 and layout.active.buffer is t.buffer
        await e.run(session_stop.name, session=info.id)
        await until(lambda: t.state is TerminalState.ENDED)


@pytest.mark.security
@async_test
async def test_an_agent_cannot_start_one_whatever_it_is_allowed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path, permissions={"*": "allow"}) as e:
        info, _ = await e.new()
        live = next(s for s in e.api.core.agents.sessions if s.id == info.id)
        with acting(live.owner), pytest.raises(Exception, match="can't launch"):
            await e.run(assistant_new.name, e.code)
        assert len(e.starts()) == 1


@async_test
async def test_with_none_configured_it_says_where_to(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async with env(monkeypatch, tmp_path, harnesses={}) as e:
        with pytest.raises(ValueError, match="init.py"):
            await e.run(assistant_new.name, e.code)
        with pytest.raises(ValueError, match="init.py"):
            await e.run(assistant_ask.name, e.code, question="x")
