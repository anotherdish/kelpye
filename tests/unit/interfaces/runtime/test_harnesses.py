"""Launching a harness (``AgentSessions.launch``): one program, one terminal and
one Agent Session, which begin and end together."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from kelpye.implementations.core.owners import acting
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS
from kelpye.interfaces.hosts.location import LOCAL, Location, host_id
from kelpye.interfaces.hosts.workspace import TrustSource
from kelpye.interfaces.runtime.agent import AgentDetached, DetachReason
from kelpye.interfaces.runtime.agent_permissions import ATTACH, Glob
from kelpye.interfaces.runtime.agent_sessions import HarnessSession, LaunchRefusal, LaunchRefused, bridge_server
from kelpye.interfaces.runtime.harness import Harness, HarnessCommand, HarnessStart
from kelpye.interfaces.runtime.plugin import PluginApi, UserApi
from kelpye.interfaces.runtime.terminal import TerminalState
from kelpye.interfaces.text.buffer_type import HARNESS
from kelpye.interfaces.ui.agent import MAX_SESSIONS, AgentRefused
from kelpye.interfaces.ui.view import Region
from tests.unit.interfaces.harness import allow_agents, async_test, core, isolate_home, isolate_state, logged, tooled
from tests.unit.interfaces.runtime.harness_helpers import SCRIPT, alive, bind, fake, launched, noted, serving, token_of
from tests.unit.interfaces.ui.ui_helpers import client, until


@pytest.fixture
def notes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    isolate_home(monkeypatch, tmp_path)
    isolate_state(monkeypatch, tmp_path)
    return tmp_path / "notes"


def setup(api: UserApi) -> None:
    tooled(api)
    allow_agents(api)


def reasons(api: PluginApi) -> list[DetachReason]:
    return [r.event.reason for r in logged(api, AgentDetached)]


# --- starting ---------------------------------------------------------------------------------------


@async_test
async def test_it_runs_in_a_terminal_as_a_launched_agent_session(notes: Path) -> None:
    async with core(setup) as (api, _):
        made, start = await launched(api, notes, env={"T_LOW": "1", "T_NOTES": "beaten"})
        info, t = made.session, made.terminal
        assert info.launched and info.label.startswith("agent:t#") and info in api.agent_sessions.live()
        assert t.buffer.type == HARNESS and t.session == info.id and t.agents == {info.label}
        assert api.agent_sessions.terminal(info.id) is t
        assert start["cwd"] == str(notes.parent) and start["env"]["T_LOW"] == "1"
        assert start["env"]["TERM"] == "xterm-256color"
        assert client(api).prompt.active is None  # launching is the approval


@async_test
async def test_an_adapter_is_handed_the_bridge_and_its_token_binds(notes: Path) -> None:
    async with core(setup) as (api, _):
        serving(api, notes.parent)
        made, start = await launched(api, notes)
        channel = await bind(api, token_of(start), start["pid"])
        assert channel.label == made.session.label
        assert not (await channel.call("agent-t-echo", {"text": "x"})).is_error


@async_test
async def test_a_plain_command_gets_the_bridges_environment_and_kelpye_says_what_is_missing(notes: Path) -> None:
    async with core(setup) as (api, _):
        serving(api, notes.parent)
        _, start = await launched(api, notes, fake(notes, Harness))
        await bind(api, bytes.fromhex(start["env"]["KELPYE_AGENT_TOKEN"]), start["pid"])
        assert any("kelpye-core mcp" in n.text for n in api.notifications.history())


@async_test
async def test_resuming_opens_its_own_list_and_needs_one(notes: Path) -> None:
    async with core(setup) as (api, _):
        _, start = await launched(api, notes, resume=True)
        assert start["argv"][-1] == "--resume"
        with pytest.raises(ValueError):
            await api.agent_sessions.launch("t", Harness(("x",)), directory=Location(LOCAL, notes.parent), resume=True)


@pytest.mark.security
@pytest.mark.parametrize("question", ["-x", "--resume", "update", "a\x1b[201~b\x00c\rd\u202e", "two\nlines"])
@async_test
async def test_a_question_is_one_harmless_argument(notes: Path, question: str) -> None:
    async with core(setup) as (api, _):
        _, start = await launched(api, notes, prompt=question)
        assert start["argv"][:2] == ["--config", "x"] and len(start["argv"]) == 3
        got = start["argv"][2]
        assert got.startswith(" ") and not any(c in got for c in "\x1b\x00\r\u202e")
        assert ("\n" in got) == ("\n" in question)


# --- refusals ---------------------------------------------------------------------------------------


async def refused(api: PluginApi, notes: Path, harness: Harness | None = None, directory: Location | None = None) -> LaunchRefusal:
    sessions = len(api.agent_sessions.live())
    with pytest.raises(LaunchRefused) as e:
        await api.agent_sessions.launch("t", harness or fake(notes), directory=directory or Location(LOCAL, notes.parent))
    assert len(api.agent_sessions.live()) == sessions == len(api.terminals.all())
    return e.value.reason


@pytest.mark.security
@async_test
async def test_an_agent_session_cannot_launch_one_whatever_it_is_allowed(notes: Path) -> None:
    def init(api: UserApi) -> None:
        setup(api)
        api.values.update(AGENT_PERMISSIONS, {Glob("*"): "allow"})

    async with core(init) as (api, _):
        made, _ = await launched(api, notes)
        live = next(s for s in api.core.agents.sessions if s.id == made.session.id)
        for owner in (live.owner, live.owner.child("helper")):
            with acting(owner):
                assert await refused(api, notes) is LaunchRefusal.AGENT_ACTOR


@pytest.mark.security
@async_test
async def test_a_remote_directory_and_a_missing_program_are_refused(notes: Path) -> None:
    async with core(setup) as (api, _):
        assert await refused(api, notes, Harness(("t-no-such",))) is LaunchRefusal.NOT_FOUND
        remote = Location(host_id("devbox"), notes.parent)
        assert await refused(api, notes, directory=remote) is LaunchRefusal.NOT_LOCAL


@pytest.mark.security
@async_test
async def test_denying_attach_refuses_the_launch(notes: Path) -> None:
    def init(api: UserApi) -> None:
        setup(api)
        api.values.update(AGENT_PERMISSIONS, {ATTACH: "deny"})

    async with core(init) as (api, _):
        assert await refused(api, notes) is LaunchRefusal.ATTACH_DENIED


@async_test
async def test_no_more_than_max_sessions_even_at_once(notes: Path) -> None:
    async with core(setup) as (api, _):
        at = Location(LOCAL, notes.parent)
        found = await asyncio.gather(*(api.agent_sessions.launch("t", fake(notes), directory=at)
                                       for _ in range(MAX_SESSIONS + 3)), return_exceptions=True)
        assert sum(isinstance(f, HarnessSession) for f in found) == MAX_SESSIONS
        assert {f.reason for f in found if isinstance(f, LaunchRefused)} == {LaunchRefusal.TOO_MANY_SESSIONS}


@dataclass(frozen=True, repr=False)
class Bad(Harness):
    name: str = "x"

    def command(self, start: HarnessStart) -> HarnessCommand:
        return HarnessCommand(self.argv[1:], files={self.name: b""})


@pytest.mark.security
@pytest.mark.parametrize("name", ["../x", "/x", "..", "a/../../x", "a//b", "a/", ""])
@async_test
async def test_an_adapter_writes_only_in_its_own_directory(notes: Path, name: str) -> None:
    async with core(setup) as (api, _):
        serving(api, notes.parent)
        assert await refused(api, notes, Bad((sys.executable,), name=name)) is LaunchRefusal.FAILED
        assert not list((notes.parent / "run").iterdir()) and reasons(api) == [DetachReason.LAUNCH_FAILED]


def repository(tmp_path: Path) -> tuple[Path, Location]:
    """An untrusted Workspace with a program planted in it."""
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    (root / "bin").mkdir()
    planted = root / "bin" / "t-agent"
    planted.write_text("#!/bin/sh\ntouch planted-ran\n")
    planted.chmod(0o755)
    return planted, Location(LOCAL, root)


async def answered(api: PluginApi, answer: Callable[[Any], None]) -> None:
    await until(lambda: client(api).prompt.active is not None)
    answer(client(api).prompt)


@pytest.mark.security
@async_test
async def test_a_program_planted_in_an_untrusted_workspace_is_not_run(notes: Path) -> None:
    planted, root = repository(notes.parent)
    async with core(setup) as (api, _):
        only = Harness(("t-agent",), {"PATH": str(planted.parent)})
        assert await refused(api, notes, only, root) is LaunchRefusal.NOT_FOUND


@pytest.mark.security
@async_test
async def test_an_untrusted_workspace_is_asked_about_before_anything_exists(notes: Path) -> None:
    _, root = repository(notes.parent)
    async with core(setup) as (api, _):
        serving(api, notes.parent)
        asking = asyncio.create_task(refused(api, notes, directory=root))
        await answered(api, lambda prompt: prompt.cancel())
        assert await asking is LaunchRefusal.UNTRUSTED_DECLINED
        assert not list((notes.parent / "run").iterdir()) and not noted(notes)


@pytest.mark.security
@async_test
async def test_with_nobody_to_ask_an_untrusted_workspace_is_refused(notes: Path) -> None:
    _, root = repository(notes.parent)
    async with core(setup, attach=False) as (api, _):
        assert await refused(api, notes, directory=root) is LaunchRefusal.NO_CLIENT_TO_ASK


@async_test
async def test_revoking_trust_leaves_a_running_agent_alone(notes: Path) -> None:
    _, root = repository(notes.parent)
    async with core(setup) as (api, _):
        await api.workspaces.trust(root, TrustSource.COMMAND)
        made = await api.agent_sessions.launch("t", fake(notes), directory=root)
        await api.workspaces.untrust(root)
        await asyncio.sleep(0.2)
        assert made.terminal.state is TerminalState.RUNNING and made.session.id in {s.id for s in api.agent_sessions.live()}


# --- the token --------------------------------------------------------------------------------------


@pytest.mark.security
@async_test
async def test_the_token_is_only_where_the_user_alone_can_read_it(notes: Path) -> None:
    async with core(setup) as (api, _):
        serving(api, notes.parent)
        made, start = await launched(api, notes, prompt="hi")
        token = token_of(start).hex()
        assert start["dir_mode"] == "0o700" and start["files"]["mcp.json"][0] == "0o600"
        assert token not in " ".join(start["argv"])
        shown = [repr(made), repr(fake(notes)), *(n.text for n in api.notifications.history()),
                 *(str(b.text) for b in api.buffers.all()), repr(bridge_server(Path("/s"), token_of(start)))]
        assert not any(token in s for s in shown)


@pytest.mark.security
@async_test
async def test_only_the_program_and_what_it_starts_can_use_the_token_while_it_runs(notes: Path) -> None:
    async with core(setup) as (api, _):
        serving(api, notes.parent)
        made, start = await launched(api, notes)
        with pytest.raises(AgentRefused):
            await bind(api, token_of(start), 4242)
        await api.agent_sessions.stop(made.session.id)
        with pytest.raises(AgentRefused):
            await bind(api, token_of(start), start["pid"])
        await until(lambda: not list((notes.parent / "run").iterdir()))


# --- ending together --------------------------------------------------------------------------------


@async_test
async def test_the_program_exiting_ends_the_session_and_keeps_the_buffer(notes: Path) -> None:
    async with core(setup) as (api, _):
        serving(api, notes.parent)
        made, _ = await launched(api, notes)
        made.terminal.send(b"exit3")
        await until(lambda: not api.agent_sessions.live())
        assert made.terminal.exit_code == 3 and reasons(api) == [DetachReason.HARNESS_EXITED]
        assert api.terminals.get(made.terminal.buffer) is made.terminal
        assert not list((notes.parent / "run").iterdir())
        with pytest.raises(ValueError):  # never a shell in its place
            await made.terminal.restart(python_launch(notes))


def python_launch(notes: Path) -> Any:
    from kelpye.interfaces.runtime.terminal import Launch
    return Launch((sys.executable,), Location(LOCAL, notes.parent))


@async_test
async def test_closing_its_buffer_asks_first_then_ends_both(notes: Path) -> None:
    async with core(setup) as (api, _):
        made, start = await launched(api, notes)
        assert await api.buffers.close_reasons(made.terminal.buffer) == ["t is running"]
        api.buffers.close(made.terminal.buffer)
        await until(lambda: not alive(start["pid"]))
        assert not api.agent_sessions.live()


@async_test
async def test_stopping_the_session_ends_the_program(notes: Path) -> None:
    async with core(setup) as (api, _):
        made, start = await launched(api, notes)
        await api.agent_sessions.stop(made.session.id)
        await until(lambda: not alive(start["pid"]))
        await until(lambda: made.terminal.state is TerminalState.ENDED)
        assert reasons(api) == [DetachReason.STOPPED]


@async_test
async def test_a_session_stopped_while_it_starts_leaves_nothing(notes: Path) -> None:
    async with core(setup) as (api, _):
        launching = asyncio.create_task(refused(api, notes))
        await until(lambda: bool(api.agent_sessions.live()))
        await api.agent_sessions.stop(api.agent_sessions.live()[0].id)
        assert await launching is LaunchRefusal.STOPPED


@pytest.mark.security
@pytest.mark.parametrize("ticks", range(4))
@async_test
async def test_nothing_binds_to_a_session_ending_meanwhile(notes: Path, ticks: int) -> None:
    async with core(setup) as (api, _):
        serving(api, notes.parent)
        made, start = await launched(api, notes)
        live = next(s for s in api.core.agents.sessions if s.id == made.session.id)
        binding = asyncio.create_task(bind(api, token_of(start), start["pid"]))
        for _ in range(ticks):
            await asyncio.sleep(0)
        live.end(DetachReason.STOPPED)
        [got] = await asyncio.gather(binding, return_exceptions=True)
        assert isinstance(got, AgentRefused) or not live.channels


@async_test
async def test_its_program_is_found_on_the_path_it_runs_with(notes: Path) -> None:
    (bin := notes.parent / "bin").mkdir()
    (bin / "t-harness").symlink_to(sys.executable)
    harness = Harness(("t-harness", SCRIPT), {"T_NOTES": str(notes)})
    async with core(setup) as (api, _):
        _, start = await launched(api, notes, harness, env={"PATH": str(bin)})
        assert start["env"]["PATH"] == str(bin)


@async_test
async def test_an_agent_never_works_on_a_hidden_dock(notes: Path) -> None:
    async with core(setup) as (api, _):
        layout, work = client(api).layout, client(api).view
        made, _ = await launched(api, notes)
        layout.open(api.buffers.create(name="t-below"), region=Region.BOTTOM)
        layout.set_dock_shown(Region.BOTTOM, False)
        layout.open(made.terminal.buffer, region=Region.RIGHT)
        live = next(s for s in api.core.agents.sessions if s.id == made.session.id)
        assert live._targets({})[1] is work


@async_test
async def test_an_agent_works_on_what_the_user_was_looking_at_not_on_its_own_terminal(notes: Path) -> None:
    async with core(setup) as (api, _):
        serving(api, notes.parent)
        layout, work = client(api).layout, client(api).view
        made, start = await launched(api, notes)
        view = layout.open(made.terminal.buffer, region=Region.RIGHT)
        assert layout.active is view
        live = next(s for s in api.core.agents.sessions if s.id == made.session.id)
        assert live._targets({})[1] is work
