"""findandpick driven by real key sequences through a Client session, with
the keys of ``tests/own_init.py``: SPC f f, SPC /, marks and C-q export, ]q while
an export's ``RESULTS`` run is live,
resume, refine, the buffers picker's dd, and an agent's unattended run.
"""

from __future__ import annotations

import asyncio
import gc
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from kelpye.interfaces.commands import workspace_open
from kelpye.interfaces.core_settings import FOCUSABLE
from kelpye.interfaces.hosts.location import HostId, Location
from kelpye.interfaces.hosts.workspace import TrustSource, Workspace
from kelpye.interfaces.runtime.command import ClientContext, UnavailableRule
from kelpye.interfaces.runtime.events import ActivityEnded, ConfigFileLoaded
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.client import Hello, Mouse, MouseKind
from kelpye.interfaces.ui.keymap import Bound, parse_keys
from kelpye.interfaces.ui.prompt import ActivePrompt
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins import FilesPicker, FindAndPickPlugin, LiveGrepPicker
from kelpye_core_plugins.evil.interfaces import INSERT, NORMAL
from kelpye_core_plugins.findandpick.implementations.pickers.search import SWITCH
from kelpye_core_plugins.findandpick.interfaces import RESULTS, Entry, Results, SearchStart
from kelpye_core_plugins.findandpick.interfaces.commands import findandpick_files, findandpick_grep_word, findandpick_live_grep
from tests import own_init
from tests.unit.interfaces.harness import (
    HELLO,
    Driver,
    allow_agents,
    async_test,
    core,
    isolate_home,
    logged,
    within,
    workspace,
)
from tests.unit.interfaces.ui.ui_helpers import until

needs_rg = pytest.mark.skipif(shutil.which("rg") is None, reason="needs ripgrep")

FILES = {
    "src/alpha.py": "import os\nalpha = 1\nprint(alpha)\n",
    "src/beta.py": "beta = 2\nalpha_too = 3\n",
    "README.md": "# demo\nsee alpha and beta\n",
}


def FILE_PICKERS(api: UserApi) -> None:  # noqa: N802 - a setup, like the others
    """The starter leaves the pickers that read files to prompt; these tests are about the pickers."""
    allow_agents(api, findandpick_files, findandpick_live_grep, findandpick_grep_word)


@asynccontextmanager
async def picker_core(tmp_path: Path, setup: Any = None,
                      hello: Hello = HELLO) -> AsyncIterator[tuple[UserApi, Driver, ClientContext, Path]]:
    root = workspace(tmp_path)
    for name, text in FILES.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)

    def init(api: UserApi) -> None:
        own_init.activate(api)
        if setup is not None:
            setup(api)

    async with core(init, hello=hello) as (api, driver):
        assert driver is not None
        client = api.active_client()
        assert client is not None
        readme = await api.buffers.open(Location.parse((root / "README.md").as_uri()))
        client.view.show(readme)
        yield api, driver, client, root


def active(client: ClientContext) -> ActivePrompt:
    a = client.prompt.active
    assert a is not None, "no prompt is active"
    return a


def labels(client: ClientContext) -> list[str]:
    return [c.label for c in active(client).candidates]


def editor_views(api: UserApi, client: ClientContext) -> list[View]:
    """Tree Views that can take focus: not chrome such as the bufferline bar."""
    return [v for v in client.layout.views() if api.settings.get(FOCUSABLE, v)]


def floats(client: ClientContext) -> dict[str, View]:
    return {f.buffer.name: f for f in client.layout.floats()}


async def settled(client: ClientContext, pred: Any = None) -> None:
    """Wait until the picker's source finished (and ``pred`` holds)."""
    await until(lambda: client.prompt.active is not None and not client.prompt.active.loading
                and (pred is None or pred()))


@needs_rg
@async_test
async def test_clicking_the_picker_floats_keeps_the_prompt(tmp_path: Path) -> None:
    async with picker_core(tmp_path) as (api, d, client, root):
        await d.press("SPC f f")
        await settled(client, lambda: len(labels(client)) == 3)
        prompt_view = client.layout.active
        for name in ("*findandpick*", "*findandpick preview*"):
            f = floats(client)[name]
            await until(lambda: d.view_frame(f.id) is not None)  # noqa: B023 - awaited in the loop
            vf = d.view_frame(f.id)
            assert vf is not None
            await d.send(Mouse(MouseKind.PRESS, vf.area.top, vf.area.left, button=1))
            assert client.prompt.active is not None and client.layout.active is prompt_view, name
        await d.press("C-g")


@needs_rg
@async_test
async def test_spc_f_f_lists_files_previews_and_opens(tmp_path: Path) -> None:
    async with picker_core(tmp_path) as (api, d, client, root):
        await d.press("SPC f f")
        await settled(client, lambda: len(labels(client)) == 3)
        assert active(client).label == "files: "
        assert INSERT in active(client).view.types
        shown = floats(client)
        assert set(shown) == {"*findandpick*", "*findandpick preview*"}  # completion's list is hidden
        # 80 columns is narrow: the preview goes below the results.
        assert shown["*findandpick preview*"].width == shown["*findandpick*"].width
        await d.type("beta")
        await settled(client, lambda: labels(client) == ["src/beta.py"])
        await until(lambda: str(floats(client)["*findandpick preview*"].buffer.text).startswith("beta = 2"))
        results = str(floats(client)["*findandpick*"].buffer.text)
        assert results.splitlines()[1].startswith("1/3") and "src/beta.py" in results
        await d.press("RET")
        assert client.prompt.active is None
        assert client.view.buffer.location == Location.parse((root / "src/beta.py").as_uri())
        assert not floats(client)


@needs_rg
@async_test
async def test_spc_slash_live_greps_and_opens_at_the_match(tmp_path: Path) -> None:
    async with picker_core(tmp_path) as (api, d, client, root):
        await d.press("SPC /")
        await d.type("alpha_")
        await settled(client, lambda: len(labels(client)) == 1)
        [c] = active(client).candidates
        assert c.label == "src/beta.py:2:1: alpha_too = 3"
        start = c.label.index("alpha_")
        assert c.positions == tuple(range(start, start + len("alpha_")))
        await d.press("RET")
        assert client.view.buffer.location == Location.parse((root / "src/beta.py").as_uri())
        head = client.view.selections.main.head
        assert (head.line, head.col) == (1, 0)


@needs_rg
@async_test
async def test_live_grep_errors_go_to_messages(tmp_path: Path) -> None:
    async with picker_core(tmp_path) as (api, d, client, root):
        await d.press("SPC /")
        await d.type("(")
        await settled(client)
        await until(lambda: any(b.name == "*Messages*" for b in api.buffers.all()))
        messages = next(b for b in api.buffers.all() if b.name == "*Messages*")
        assert "live-grep: rg:" in str(messages.text)
        await d.press("ESC ESC")
        assert client.prompt.active is None


@needs_rg
@async_test
async def test_marks_export_and_step_through_results(tmp_path: Path) -> None:
    async with picker_core(tmp_path) as (api, d, client, root):
        await d.press("SPC /")
        await d.type("alpha")
        await settled(client, lambda: len(labels(client)) == 4)
        await d.press("TAB")
        await d.press("TAB")
        assert active(client).marks == 2
        await d.press("C-q")
        assert client.prompt.active is None
        export = client.view.buffer
        assert export.name == "*findandpick: live-grep alpha*" and export.read_only
        lines = str(export.text).splitlines()
        assert len(lines) == 2 and all(":" in line for line in lines)
        first_path, first_line = lines[0].split(":")[0], int(lines[0].split(":")[1])
        # ]q from the results opens the first entry elsewhere, ]q again the second.
        await d.press("] q")
        target = next(v for v in editor_views(api, client) if v.buffer is not export)
        assert target.buffer.location == Location.parse((root / first_path).as_uri())
        assert target.selections.main.head.line == first_line - 1
        await d.press("] q")
        second_path = lines[1].split(":")[0]
        assert target.buffer.location == Location.parse((root / second_path).as_uri())
        # RET on a line of the results jumps there.
        assert client.view.buffer is export
        await d.press("g g RET")
        assert client.view.buffer.location == Location.parse((root / first_path).as_uri())


@needs_rg
@async_test
async def test_an_export_is_a_results_run_whose_keys_go_with_its_buffer(tmp_path: Path) -> None:
    async with picker_core(tmp_path) as (api, d, client, _):
        view = client.view
        assert not isinstance(api.keys.resolve(parse_keys("] q"), within(api, view, NORMAL)), Bound)
        why = api.commands.unavailable("findandpick-result-next", view)
        assert why is not None and why.rule is UnavailableRule.INACTIVE
        await d.press("SPC f f")
        await settled(client, lambda: len(labels(client)) == 3)
        await d.press("C-q")
        export = client.view.buffer
        [run] = api.activities.running(RESULTS)
        bound = api.keys.resolve(parse_keys("] q"), within(api, view, NORMAL))
        assert isinstance(bound, Bound) and bound.command == "findandpick-result-next"
        assert bound.scope == RESULTS
        assert api.service(Results, at=view).buffer is export
        assert api.commands.unavailable("findandpick-result-next", view) is None
        api.buffers.close(export)
        await until(lambda: not api.activities.running(RESULTS))  # once BufferClosed is delivered
        assert [r.event.run for r in api.events.recent() if isinstance(r.event, ActivityEnded)] == [run.id]
        assert not isinstance(api.keys.resolve(parse_keys("] q"), within(api, view, NORMAL)), Bound)


@needs_rg
@async_test
async def test_export_without_marks_takes_every_result(tmp_path: Path) -> None:
    async with picker_core(tmp_path) as (api, d, client, root):
        await d.press("SPC f f")
        await settled(client, lambda: len(labels(client)) == 3)
        await d.type("py")
        await settled(client, lambda: len(labels(client)) == 2)
        await d.press("C-q")
        assert sorted(str(client.view.buffer.text).splitlines()) == ["src/alpha.py", "src/beta.py"]


@needs_rg
@async_test
async def test_resume_reopens_the_last_picker_as_it_was(tmp_path: Path) -> None:
    async with picker_core(tmp_path) as (api, d, client, root):
        await d.press("SPC /")
        await d.type("alpha")
        await settled(client, lambda: len(labels(client)) == 4)
        await d.press("C-n")
        selected = active(client).candidates[1].label
        await d.press("ESC")  # normal state
        await d.press("ESC")  # cancel
        assert client.prompt.active is None and not floats(client)
        await d.press("SPC '")
        await settled(client, lambda: len(labels(client)) == 4)
        a = active(client)
        assert a.label == "live-grep: " and str(a.view.buffer.text) == "alpha"
        assert a.selected is not None and a.candidates[a.selected].label == selected
        assert NORMAL in a.view.types
        await d.press("ESC")


def held(root: Path) -> list[str]:
    """The Entries for files under ``root`` still in memory, by label."""
    return sorted(o.label for o in gc.get_objects()
                  if type(o) is Entry and o.location is not None and o.location.path.is_relative_to(root))


@needs_rg
@pytest.mark.parametrize("end", ["C-g", "RET"], ids=["cancelled", "accepted"])
@async_test
async def test_a_closed_picker_keeps_only_what_resume_needs_without_a_collection(tmp_path: Path, end: str) -> None:
    async with picker_core(tmp_path) as (_, d, client, root):
        gc.disable()  # cycles that outlive the picker must not hold its results
        try:
            await d.press("SPC f f")
            await settled(client, lambda: len(labels(client)) == 3)
            # The picker has seen the selection once it previews it.
            await until(lambda: str(floats(client)["*findandpick preview*"].buffer.text) in FILES.values())
            a = active(client)
            assert a.selected is not None and len(held(root)) == 3
            selected = a.candidates[a.selected].label
            del a
            await d.press(end)
            await until(lambda: held(root) == [selected])
        finally:
            gc.enable()
        await d.press("SPC '")
        await settled(client, lambda: len(labels(client)) == 3)
        await d.press("C-g")


@needs_rg
@async_test
async def test_refine_freezes_results_and_filters_them(tmp_path: Path) -> None:
    async with picker_core(tmp_path) as (api, d, client, root):
        await d.press("SPC /")
        await d.type("alpha")
        await settled(client, lambda: len(labels(client)) == 4)
        await d.press("C-SPC")
        await settled(client, lambda: len(labels(client)) == 4)
        assert active(client).label == "live-grep (refine): "
        await d.type("too")
        await settled(client, lambda: len(labels(client)) == 1)
        assert labels(client)[0].startswith("src/beta.py:2:")
        await d.press("C-SPC")  # back to the live query
        await settled(client, lambda: len(labels(client)) == 4)
        assert str(active(client).view.buffer.text) == "alpha"
        await d.press("C-g")


@needs_rg
@async_test
async def test_grep_word_searches_the_word_under_the_cursor(tmp_path: Path) -> None:
    async with picker_core(tmp_path) as (api, d, client, root):
        await d.press("g g j w")  # "alpha" in README.md's "see alpha and beta"
        await d.press("SPC *")
        await settled(client, lambda: len(labels(client)) >= 1)
        assert all(" alpha" in label or "alpha " in label or "(alpha)" in label for label in labels(client))
        assert not any("alpha_too" in label for label in labels(client))
        await d.press("C-g")


@async_test
async def test_buffers_dd_kills_and_keeps_the_picker_open(tmp_path: Path) -> None:
    async with picker_core(tmp_path) as (api, d, client, root):
        scratch = api.buffers.create("doomed")
        await d.press("SPC b b")
        await settled(client, lambda: "doomed" in labels(client))
        await d.type("doomed")
        await settled(client, lambda: labels(client) == ["doomed"])
        await d.press("ESC")
        assert NORMAL in active(client).view.types
        await d.press("d d")
        await settled(client, lambda: "doomed" not in labels(client))
        assert api.buffers.get(scratch.id) is None
        assert active(client).label == "buffers: "
        await d.press("ESC")
        assert client.prompt.active is None


@async_test
async def test_keymaps_picker_shows_where_keys_come_from(tmp_path: Path) -> None:
    async with picker_core(tmp_path) as (api, d, client, root):
        await d.press("SPC h b")
        await d.type("SPC f f")  # there are more bindings than a prompt keeps
        await settled(client, lambda: any(c.label.startswith("SPC f f ") for c in active(client).candidates))
        [c] = [c for c in active(client).candidates if c.label.startswith("SPC f f ")]
        assert c.label == "SPC f f  findandpick-files"
        assert "init.py:" in c.detail and "user -> FILE" in c.detail and "<- SPC @NORMAL" in c.detail
        await d.press("C-g")


@async_test
async def test_picker_keys_are_bound_on_the_prompt_view_only_while_open(tmp_path: Path) -> None:
    from kelpye.interfaces.ui.keymap import Bound, parse_keys

    async with picker_core(tmp_path) as (api, d, client, root):
        await d.press("SPC b b")
        await settled(client, lambda: len(labels(client)) >= 1)
        view = active(client).view
        bound = api.keys.resolve(parse_keys("d d"), within(api, view, NORMAL))
        assert isinstance(bound, Bound) and (bound.command, bound.args) == ("findandpick--action", (("action", "kill"),))
        assert bound.owner == "findandpick/findandpick-buffers"
        tab = api.keys.resolve(parse_keys("TAB"), within(api, view, INSERT))
        assert isinstance(tab, Bound) and tab.args == (("action", "mark"),)
        await d.press("C-g")
        assert api.keys.resolve(parse_keys("TAB"), within(api, view, INSERT)) != tab


@async_test
async def test_a_session_that_fails_to_open_leaves_nothing_behind(tmp_path: Path) -> None:
    from unittest import mock

    from kelpye_core_plugins.findandpick.implementations import session

    made: list[Any] = []

    def failing_ui(api: Any, owner: Any, *args: Any, **kwargs: Any) -> None:
        with owner.acting():
            made.append(api.buffers.create("*half-made*", listed=False))
        raise ValueError("no room for the floats")

    async with picker_core(tmp_path) as (api, d, client, root):
        with mock.patch.object(session, "PickerUI", failing_ui), pytest.raises(ValueError, match="no room"):
            await api.commands.run("findandpick", picker="buffers", view=client.view)
        [buffer] = made
        assert api.buffers.get(buffer.id) is None  # the session's owner was closed
        assert client.prompt.active is None


@async_test
async def test_configuring_an_open_picker_rebuilds_its_keys(tmp_path: Path) -> None:
    from kelpye.interfaces.ui.keymap import Bound, parse_keys
    from kelpye_core_plugins import BuffersPicker

    async with picker_core(tmp_path) as (api, d, client, root):
        scratch = api.buffers.create("doomed")
        await d.press("SPC b b")
        await settled(client, lambda: "doomed" in labels(client))
        view = active(client).view
        api.configure(BuffersPicker, keys={NORMAL: {"x x": "kill"}})
        xx = api.keys.resolve(parse_keys("x x"), within(api, view, NORMAL))
        assert isinstance(xx, Bound) and xx.args == (("action", "kill"),)
        assert xx.owner == "findandpick/findandpick-buffers"
        dd = api.keys.resolve(parse_keys("d d"), within(api, view, NORMAL))
        assert not (isinstance(dd, Bound) and dd.command == "findandpick--action")
        within(api, view, INSERT)  # the picker keeps working with the rebuilt instance
        await d.type("doomed")
        await settled(client, lambda: labels(client) == ["doomed"])
        await d.press("ESC x x")
        await settled(client, lambda: "doomed" not in labels(client))
        assert api.buffers.get(scratch.id) is None
        assert active(client).label == "buffers: "
        nav = api.keys.resolve(parse_keys("C-n"), within(api, active(client).view, INSERT))
        assert isinstance(nav, Bound) and nav.args == (("action", "next"),)  # shared keys stay
        again = api.keys.resolve(parse_keys("x x"), within(api, active(client).view, NORMAL))
        assert isinstance(again, Bound) and again.args == (("action", "kill"),)
        await d.press("ESC")
        assert client.prompt.active is None


@needs_rg
@async_test
async def test_an_agent_runs_a_picker_unattended(tmp_path: Path) -> None:
    async with picker_core(tmp_path, FILE_PICKERS) as (api, d, client, root):
        agent = api.child("agent", label="Agent", agent_session=True)
        with agent.acting():
            names = await api.commands.run("findandpick", unattended=True)
            rows = await api.commands.run("findandpick", picker="files", query="bta", unattended=True)
            grep = await api.commands.run("findandpick", picker="live-grep", query="alpha", limit=2,
                                          unattended=True)
        assert {"name": "files", "description": FilesPicker.description} in names
        assert rows[0]["label"] == "src/beta.py" and rows[0]["path"] == str(root / "src/beta.py")
        assert rows[0]["positions"] == [4, 6, 7] and rows[0]["line"] is None
        assert len(grep) == 2 and all(r["line"] >= 1 and r["col"] >= 1 for r in grep)
        assert client.prompt.active is None and not floats(client)


@needs_rg
@async_test
async def test_an_agent_runs_a_picker_with_no_client_attached(monkeypatch: pytest.MonkeyPatch,
                                                              tmp_path: Path) -> None:
    home = isolate_home(monkeypatch, tmp_path)
    (home / "notes.txt").write_text("alpha_ at home\n")
    root = workspace(tmp_path)
    for name, text in FILES.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    def init(api: UserApi) -> None:
        own_init.activate(api)
        FILE_PICKERS(api)

    async with core(init, attach=False) as (api, _):
        assert api.active_client() is None
        agent = api.child("agent", label="Agent", agent_session=True)
        with agent.acting():
            # cwd= says where to search.
            names = {r["name"] for r in await api.commands.run("findandpick", cwd=str(root), unattended=True)}
            rows = await api.commands.run("findandpick", picker="files", query="bta", cwd=str(root))
            # Without cwd= and with no Client's Current Workspace: home, though a Workspace is open.
            await api.workspaces.open(Location.parse(root.as_uri()))
            grep = await api.commands.run("findandpick", picker="live-grep", query="alpha_", unattended=True)
            commands = await api.commands.run("findandpick", picker="commands", query="findandpick-resu",
                                              unattended=True)
            with pytest.raises(ValueError, match="isn't available"):
                await api.commands.run("findandpick", picker="lines", unattended=True)
            # A query is capped, so an agent can't make ranking 10k entries arbitrarily slow.
            with pytest.raises(ValueError, match="query longer"):
                await api.commands.run("findandpick", picker="commands", query="a " * 1000, unattended=True)
        assert {"files", "live-grep", "buffers", "commands", "settings"} <= names
        assert not {"lines", "grep-word", "marks"} & names  # these need a View
        assert rows[0]["path"] == str(root / "src/beta.py")
        assert [(r["path"], r["line"]) for r in grep] == [(str(home / "notes.txt"), 1)]
        assert commands[0]["label"] == "findandpick-resume"


@async_test
async def test_commands_are_found_by_description_but_not_in_m_x(tmp_path: Path) -> None:
    async with picker_core(tmp_path) as (api, d, client, _):
        rows = await api.commands.run("findandpick", picker="commands", query="buffer disk", unattended=True)
        found = [r["label"] for r in rows]
        assert "buffer-save" in found
        await d.press("SPC h a")
        await settled(client)
        await d.press("b u f f e r SPC d i s k")
        await settled(client, lambda: active(client).total > len(labels(client)))
        await until(lambda: labels(client)[: len(found)] == found)
        await d.press("C-g")
        await d.press("M-x")
        await until(lambda: client.prompt.active is not None)
        await d.press("b u f f e r SPC d i s k")
        await until(lambda: "buffer-save" not in labels(client))
        await d.press("C-g")


@needs_rg
@async_test
async def test_wide_screens_put_the_preview_beside_and_ctrl_v_opens_beside(tmp_path: Path) -> None:
    async with picker_core(tmp_path, hello=replace(HELLO, width=140, height=40)) as (api, d, client, root):
        await d.press("SPC f f")
        await d.type("alpha")
        await settled(client, lambda: labels(client) == ["src/alpha.py"])
        results, preview = floats(client)["*findandpick*"], floats(client)["*findandpick preview*"]
        assert results.width == int(140 * 0.8) and abs(preview.width - results.width // 2) <= 1
        await d.press("C-v")
        assert client.prompt.active is None
        [left, right] = editor_views(api, client)
        assert left.buffer.name == "README.md" and right.buffer.location == Location.parse(
            (root / "src/alpha.py").as_uri())


@needs_rg
@async_test
async def test_preview_opens_buffers_closes_the_ones_not_picked(tmp_path: Path) -> None:
    from kelpye_core_plugins import FindAndPickPlugin

    async with picker_core(tmp_path, lambda api: api.enable(FindAndPickPlugin, preview_opens_buffers=True)) as (
            api, d, client, root):
        def opened(name: str) -> bool:
            return api.buffers.find(Location.parse((root / name).as_uri())) is not None

        await d.press("SPC f f")
        await d.type(".py")
        await settled(client, lambda: len(labels(client)) == 2)
        first = labels(client)[0]
        await until(lambda: opened(first))
        await d.press("C-n")
        second = labels(client)[1]
        await until(lambda: opened(second))
        await d.press("RET")
        assert opened(second) and not opened(first)
        assert client.view.buffer.location == Location.parse((root / second).as_uri())


# --- the Workspace searched ---------------------------------------------------------


@asynccontextmanager
async def two_workspaces(tmp_path: Path, setup: Any = None) -> AsyncIterator[
        tuple[UserApi, Driver, ClientContext, Path, Path]]:
    """``picker_core``'s Workspace is the Current one; the focused Buffer lies in ``other``."""
    other = tmp_path / "other"
    (other / ".git").mkdir(parents=True)
    (other / "near.py").write_text("alpha = 9\n")
    async with picker_core(tmp_path, setup) as (api, d, client, root):
        client.view.show(await api.buffers.open(Location.parse((other / "near.py").as_uri())))
        assert client.workspace == at(root)
        yield api, d, client, root, other


def at(root: Path) -> Workspace:
    return Workspace(Location.parse(root.as_uri()))


def searched(client: ClientContext) -> str:
    """The root row."""
    return str(floats(client)["*findandpick*"].buffer.text).splitlines()[0]


async def searching(client: ClientContext, root: Path, count: int) -> None:
    await settled(client, lambda: len(labels(client)) == count)
    await until(lambda: searched(client).endswith(f"/{root.name}/"))


def start(api: UserApi, client: ClientContext, name: str, **args: Any) -> asyncio.Future[Any]:
    """Run a picker's command, whatever key it is on."""
    return asyncio.ensure_future(api.commands.run(name, view=client.view, **args))


async def do(api: UserApi, client: ClientContext, action: str) -> None:
    """A picker action, whatever key it is on."""
    await api.commands.run("findandpick--action", view=active(client).view, action=action)


async def quit_picker(d: Driver, run: asyncio.Future[Any]) -> None:
    await d.press("C-g")
    await asyncio.wait([run], timeout=5)
    assert run.done()


def query(client: ClientContext) -> str:
    return str(active(client).view.buffer.text)


def start_effective(api: UserApi) -> None:
    api.enable(FindAndPickPlugin, search_start=SearchStart.EFFECTIVE)


@needs_rg
@pytest.mark.parametrize("name, text, in_root", [("findandpick-files", "", 3), ("findandpick-live-grep", "alpha", 4),
                                                 ("findandpick-grep-word", "", 3)])
@pytest.mark.parametrize("setup, effective", [(None, False), (start_effective, True)], ids=["default", "effective"])
@async_test
async def test_a_search_starts_where_search_start_says_and_switches(
        tmp_path: Path, setup: Any, effective: bool, name: str, text: str, in_root: int) -> None:
    async with two_workspaces(tmp_path, setup) as (api, d, client, root, other):
        current, buffers = (root, in_root), (other, 1)
        first, second = (buffers, current) if effective else (current, buffers)
        run = start(api, client, name, query=text)
        await searching(client, *first)
        await do(api, client, "mark")
        assert active(client).marks == 1
        await do(api, client, SWITCH)
        await searching(client, *second)
        assert query(client) == text and active(client).marks == 0
        await do(api, client, SWITCH)
        await searching(client, *first)
        assert client.workspace == at(root)  # switching never moves it
        if not effective:
            await do(api, client, SWITCH)
            await searching(client, *buffers)
        await d.press("RET")
        await asyncio.wait_for(run, 5)
        assert client.view.buffer.location == Location.parse((other / "near.py").as_uri())


@needs_rg
@async_test
async def test_effective_starts_in_the_current_workspace_for_a_buffer_with_none(tmp_path: Path) -> None:
    async with two_workspaces(tmp_path, start_effective) as (api, d, client, root, _other):
        client.view.show(api.buffers.create("loose"))
        run = start(api, client, "findandpick-files")
        await searching(client, root, 3)
        await quit_picker(d, run)


@pytest.mark.security
@async_test
async def test_a_trusted_workspaces_config_cant_set_search_start(tmp_path: Path) -> None:
    async with picker_core(tmp_path) as (api, _d, _client, _root):
        theirs = tmp_path / "theirs"
        (theirs / ".git").mkdir(parents=True)
        (theirs / ".kelpye").mkdir()
        config = theirs / ".kelpye" / "settings.toml"
        config.write_text('"findandpick.search_start" = "effective"\n')
        (theirs / "a.py").write_text("")
        await api.workspaces.trust(at(theirs).root, TrustSource.COMMAND)
        await api.buffers.open(Location.parse((theirs / "a.py").as_uri()))
        loaded = [r.event for r in logged(api, ConfigFileLoaded) if r.event.file == Location.parse(config.as_uri())]
        assert loaded and all("findandpick.search_start" in e.ignored for e in loaded)


@needs_rg
@async_test
async def test_switching_works_with_no_matches_and_leaves_a_refine(tmp_path: Path) -> None:
    async with two_workspaces(tmp_path, start_effective) as (api, d, client, root, other):
        run = start(api, client, "findandpick-live-grep", query="alpha_too")
        await searching(client, other, 0)
        await do(api, client, SWITCH)
        await searching(client, root, 1)
        await do(api, client, "refine")
        await d.type("zzz")
        await settled(client, lambda: not labels(client))
        await do(api, client, SWITCH)
        await searching(client, other, 0)
        assert query(client) == "alpha_too" and active(client).label == "live-grep: "
        await quit_picker(d, run)


@needs_rg
@async_test
async def test_with_nothing_to_switch_to_the_picker_and_its_marks_stay(tmp_path: Path) -> None:
    async with picker_core(tmp_path) as (api, d, client, root):
        for buffer, why in ((client.view.buffer, "this Buffer's is the Current Workspace"),
                            (api.buffers.create("loose"), "this Buffer has none")):
            client.view.show(buffer)
            run = start(api, client, "findandpick-live-grep", query="alpha")
            await searching(client, root, 4)
            await do(api, client, "mark")
            await do(api, client, SWITCH)
            await until(lambda: any(why in n.text for n in api.notifications.history()))  # noqa: B023 - awaited here
            await searching(client, root, 4)
            assert active(client).marks == 1 and query(client) == "alpha"
            await quit_picker(d, run)


@needs_rg
@async_test
async def test_an_unreachable_host_keeps_the_picker_open_and_doesnt_stop_it_opening(tmp_path: Path) -> None:
    async with two_workspaces(tmp_path, start_effective) as (api, d, client, _root, other):
        client.set_workspace(Workspace(Location(HostId("gone"), Location.parse("file:///w").path)))
        run = start(api, client, "findandpick-live-grep", query="alpha")
        await searching(client, other, 1)
        await do(api, client, SWITCH)
        await until(lambda: any(b.name == "*Messages*" for b in api.buffers.all()))
        await searching(client, other, 1)
        assert query(client) == "alpha"
        await quit_picker(d, run)


@needs_rg
@async_test
async def test_an_explicit_cwd_wins_then_switches_to_the_buffers_workspace(tmp_path: Path) -> None:
    async with two_workspaces(tmp_path) as (api, d, client, root, other):
        run = asyncio.ensure_future(api.commands.run("findandpick", picker="files", cwd=str(root / "src"),
                                                     view=client.view))
        await searching(client, root / "src", 2)
        await do(api, client, SWITCH)
        await searching(client, other, 1)
        await do(api, client, SWITCH)
        await searching(client, root, 3)
        await quit_picker(d, run)


@needs_rg
@async_test
async def test_resume_searches_where_the_picker_did_wherever_the_focus_is(tmp_path: Path) -> None:
    async with two_workspaces(tmp_path, start_effective) as (api, d, client, root, other):
        near, readme = client.view.buffer, next(b for b in api.buffers.all() if b.name == "README.md")
        run = start(api, client, "findandpick-live-grep", query="alpha")
        await searching(client, other, 1)
        await quit_picker(d, run)
        client.view.show(readme)
        run = start(api, client, "findandpick-resume")
        await searching(client, other, 1)
        await do(api, client, SWITCH)
        await searching(client, root, 4)
        await quit_picker(d, run)
        client.view.show(near)
        run = start(api, client, "findandpick-resume")
        await searching(client, root, 4)
        await quit_picker(d, run)


@needs_rg
@async_test
async def test_the_switch_key_is_configurable(tmp_path: Path) -> None:
    def bind(api: UserApi) -> None:
        api.configure(LiveGrepPicker, keys={INSERT: {"C-c o": SWITCH}, NORMAL: {"o": SWITCH}})

    async with two_workspaces(tmp_path, bind) as (api, d, client, root, other):
        run = start(api, client, "findandpick-live-grep", query="alpha")
        await searching(client, root, 4)
        await d.press("C-c o")
        await searching(client, other, 1)
        active(client).view.enter(NORMAL)
        await d.press("o")
        await searching(client, root, 4)
        await quit_picker(d, run)


@needs_rg
@async_test
async def test_workspace_open_picks_in_the_workspace_it_opened(tmp_path: Path) -> None:
    async with two_workspaces(tmp_path) as (api, d, client, _root, _other):
        third = tmp_path / "third"
        (third / ".git").mkdir(parents=True)
        (third / "new.py").write_text("")
        await api.workspaces.trust(at(third).root, TrustSource.COMMAND)  # so it doesn't ask
        run = asyncio.ensure_future(api.commands.run(workspace_open.with_args(root=str(third)), view=client.view))
        await searching(client, third, 1)
        assert labels(client) == ["new.py"] and client.workspace == at(third)
        await quit_picker(d, run)


@needs_rg
@async_test
async def test_an_unattended_run_searches_the_current_workspace_whatever_search_start_says(tmp_path: Path) -> None:
    async with two_workspaces(tmp_path, start_effective) as (api, _d, client, root, _other):
        rows = await api.commands.run("findandpick", picker="live-grep", query="alpha_", view=client.view,
                                      unattended=True)
        assert [r["path"] for r in rows] == [str(root / "src/beta.py")]
