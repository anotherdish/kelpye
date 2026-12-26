"""Requirements (runtime/requirement.py): what Plugins need, reconciled in
the background with the user's consent. npm is a fake on PATH."""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

import pytest

from kelpye.interfaces.commands import requirements_list, requirements_review
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.core_defaults import CORE_AGENT_PERMISSIONS
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS, PLUGINS_UPDATES, WORKSPACE_MARKERS
from kelpye.interfaces.runtime.events import LoadEnded
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.runtime.requirement import (
    GlobalSettings,
    NpmPackage,
    Program,
    Requirement,
    RequirementChanged,
    RequirementNotReady,
    RequirementPhase,
    RequirementStatus,
    UpdatePolicy,
)
from tests.unit.fakes.npm import FakeNpm
from tests.unit.interfaces.harness import (
    Driver,
    agent,
    allow_agents,
    async_test,
    core,
    editing,
    file,
    logged,
    prompted,
    tooled,
    workspace,
)

WANTED: Setting[bool] = Setting("t.wanted", bool, True, "", read_at="global")
LOCAL: Setting[bool] = Setting("t.local", bool, True, "", read_at="buffer")
TOOL = NpmPackage("@t/tool", "tool", "runs the tool")
NODE = Program("node", "runs the tool")

type Find = Callable[[RequirementStatus], bool]


class Tool(Plugin):
    name: ClassVar[str] = "t"

    @classmethod
    def requirements(cls, settings: GlobalSettings) -> Sequence[Requirement]:
        return (NODE, TOOL) if settings.get(WANTED) else ()

    def activate(self, api: PluginApi) -> None:
        api.declare_setting(WANTED)
        api.declare_setting(LOCAL)


def setup(api: UserApi) -> None:
    editing(api)
    api.enable(Tool)


def auto(api: UserApi) -> None:
    setup(api)
    api.values.set(PLUGINS_UPDATES, UpdatePolicy.AUTO)


@pytest.fixture
def npm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeNpm:
    fake = FakeNpm(tmp_path / "npm")
    monkeypatch.setenv("PATH", str(fake.bin))
    monkeypatch.delenv("KELPYE_OFFLINE")
    return fake


def of(api: PluginApi, requirement: Requirement = TOOL) -> RequirementStatus | None:
    return next((s for s in api.requirements.status() if s.requirement == requirement), None)


async def reach(api: PluginApi, phase: RequirementPhase, requirement: Requirement = TOOL) -> RequirementStatus:
    async def poll() -> RequirementStatus:
        while (s := of(api, requirement)) is None or s.phase is not phase:
            await asyncio.sleep(0.002)
        return s

    try:
        return await asyncio.wait_for(poll(), 5)
    except TimeoutError:
        raise AssertionError(f"never {phase}: {of(api, requirement)}") from None


async def answer(api: UserApi, driver: Driver, what: str) -> None:
    """Review the first package as the user: ``approve`` or ``deny`` it."""
    review = asyncio.create_task(api.commands.run(requirements_review))
    await prompted(api)
    await driver.press("RET")
    await prompted(api)
    await driver.type(what)
    await driver.press("RET")
    await asyncio.wait_for(review, 5)


async def install(api: UserApi, driver: Driver | None) -> None:
    assert driver is not None
    await reach(api, RequirementPhase.AWAITING_APPROVAL)
    await answer(api, driver, "approve")
    await reach(api, RequirementPhase.IDLE)


def output(argv: Sequence[str]) -> str:
    return subprocess.run(argv, capture_output=True, text=True, timeout=5, check=True).stdout.strip()


# --- declarations ---------------------------------------------------------------


@pytest.mark.security
@pytest.mark.parametrize("name", ["", "-g", "../x", "a/b/c", "x@latest", "https://e/x.tgz", "file:x", "X", "x\n"])
def test_a_package_is_only_a_registry_name(name: str) -> None:
    with pytest.raises(ValueError):
        NpmPackage(name, "x", "")


@pytest.mark.security
@pytest.mark.parametrize("name", ["", "-x", "/bin/sh", "..", "a b", "x\n"])
def test_a_program_or_bin_is_only_a_file_name(name: str) -> None:
    with pytest.raises(ValueError):
        Program(name, "")
    with pytest.raises(ValueError):
        NpmPackage("x", name, "")


def test_the_reason_is_not_part_of_the_identity() -> None:
    assert NpmPackage("x", "x", "one") == NpmPackage("x", "x", "two")


# --- what is wanted -----------------------------------------------------------------


@async_test
async def test_status_says_who_wants_what_and_why(npm: FakeNpm, tmp_path: Path) -> None:
    npm.publish(TOOL.name, "1.0.0")
    async with core(setup, state_dir=tmp_path / "state") as (api, _):
        s = await reach(api, RequirementPhase.AWAITING_APPROVAL)
        assert [(w.plugin, w.reason) for w in s.wanted_by] == [("t", "runs the tool")]
        assert not s.ready and s.installed is None
        assert s.candidate is not None and s.candidate.version == "1.0.0"
        node = of(api, NODE)
        assert node is not None and node.ready and node.phase is RequirementPhase.IDLE
        assert api.requirements.command(NODE, "x") == (str(npm.bin / "node"), "x")


@async_test
async def test_a_setting_adds_and_drops_requirements(npm: FakeNpm, tmp_path: Path) -> None:
    npm.publish(TOOL.name, "1.0.0")
    async with core(setup, state_dir=tmp_path / "state") as (api, _):
        await reach(api, RequirementPhase.AWAITING_APPROVAL)
        api.values.set(WANTED, False)
        async with asyncio.timeout(5):
            while api.requirements.status():
                await asyncio.sleep(0.002)
        assert logged(api, RequirementChanged)[-1].event.status is None
        with pytest.raises(RequirementNotReady) as e:
            api.requirements.command(TOOL)
        assert e.value.status is None
        api.values.set(WANTED, True)
        await reach(api, RequirementPhase.AWAITING_APPROVAL)


@async_test
async def test_a_raising_plugin_keeps_its_previous_answer(npm: FakeNpm, tmp_path: Path) -> None:
    broken = False

    class Fragile(Tool):
        @classmethod
        def requirements(cls, settings: GlobalSettings) -> Sequence[Requirement]:
            if broken:
                raise RuntimeError("oops")
            return (NODE,)

    async with core(lambda api: api.enable(Fragile), state_dir=tmp_path / "state") as (api, _):
        broken = True
        api.values.set(WANTED, False)
        await asyncio.sleep(0.05)
        assert of(api, NODE) is not None
        assert any("oops" in str(n.body) for n in api.notifications.history())


@pytest.mark.security
@async_test
async def test_a_plugin_reads_only_global_settings(npm: FakeNpm, tmp_path: Path) -> None:
    refused: list[Exception] = []

    class Nosy(Tool):
        @classmethod
        def requirements(cls, settings: GlobalSettings) -> Sequence[Requirement]:
            try:
                settings.get(LOCAL)
            except ValueError as e:
                refused.append(e)
            return ()

    async with core(lambda api: api.enable(Nosy), state_dir=tmp_path / "state"):
        assert refused


@pytest.mark.security
@async_test
async def test_directory_config_changes_nothing(npm: FakeNpm, tmp_path: Path) -> None:
    root = workspace(tmp_path, '"t.wanted" = true\n"plugins.updates" = "auto"\n')

    def off(api: UserApi) -> None:
        setup(api)
        api.values.set(WORKSPACE_MARKERS, (".git",))
        api.values.set(WANTED, False)

    async with core(off, state_dir=tmp_path / "state") as (api, _):
        b = await api.buffers.open(file(root, "a.txt"))
        assert api.settings.get(WANTED, b) is False
        assert api.settings.get(PLUGINS_UPDATES, b) is UpdatePolicy.ASK
        assert api.requirements.status() == [] and npm.calls() == []


@async_test
async def test_a_missing_program_says_so(npm: FakeNpm, tmp_path: Path) -> None:
    (npm.bin / "node").unlink()
    async with core(setup, state_dir=tmp_path / "state") as (api, _):
        s = await reach(api, RequirementPhase.MISSING, NODE)
        assert not s.ready
        with pytest.raises(RequirementNotReady):
            api.requirements.command(NODE)


# --- in the background -----------------------------------------------------------------


@async_test
async def test_startup_does_not_wait(npm: FakeNpm, tmp_path: Path) -> None:
    npm.publish(TOOL.name, "1.0.0")
    npm.switch("blocked")
    async with core(setup, state_dir=tmp_path / "state") as (api, _):
        assert logged(api, LoadEnded)
        await reach(api, RequirementPhase.CHECKING)
        npm.switch("blocked", False)
        await reach(api, RequirementPhase.AWAITING_APPROVAL)


@async_test
async def test_without_a_state_directory_nothing_is_installed(npm: FakeNpm) -> None:
    npm.publish(TOOL.name, "1.0.0")
    async with core(setup) as (api, _):
        s = await reach(api, RequirementPhase.FAILED)
        assert not s.ready and npm.calls() == []


@async_test
async def test_offline_downloads_nothing_and_keeps_what_is_installed(
        npm: FakeNpm, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    npm.publish(TOOL.name, "1.0.0")
    monkeypatch.setenv("KELPYE_OFFLINE", "1")
    async with core(setup, state_dir=tmp_path / "state") as (api, _):
        await reach(api, RequirementPhase.FAILED)
        assert npm.calls() == []
    monkeypatch.delenv("KELPYE_OFFLINE")
    async with core(setup, state_dir=tmp_path / "state") as (api, driver):
        await install(api, driver)
    monkeypatch.setenv("KELPYE_OFFLINE", "1")
    async with core(setup, state_dir=tmp_path / "state") as (api, _):
        assert (await reach(api, RequirementPhase.IDLE)).ready


# --- consent -------------------------------------------------------------------------


@async_test
async def test_an_approved_package_runs(npm: FakeNpm, tmp_path: Path) -> None:
    npm.publish(TOOL.name, "1.0.0")
    async with core(setup, state_dir=tmp_path / "state") as (api, driver):
        await install(api, driver)
        s = of(api)
        assert s is not None and s.ready and s.installed is not None and s.installed.version == "1.0.0"
        argv = api.requirements.command(TOOL, "a b", "--c")
        assert Path(argv[0]).is_absolute()
        assert output(argv) == "1.0.0 a b --c"


@pytest.mark.security
@pytest.mark.parametrize("init", [setup, auto])
@async_test
async def test_a_first_install_always_asks(npm: FakeNpm, tmp_path: Path, init: Callable[[UserApi], None]) -> None:
    npm.publish(TOOL.name, "1.0.0")
    async with core(init, state_dir=tmp_path / "state") as (api, _):
        await reach(api, RequirementPhase.AWAITING_APPROVAL)
        assert npm.installs() == 0
        assert any(TOOL.name in str(n.body) for n in api.notifications.history(live=True))


@async_test
async def test_a_denied_package_is_not_offered_again_but_can_be_approved(npm: FakeNpm, tmp_path: Path) -> None:
    npm.publish(TOOL.name, "1.0.0")
    async with core(setup, state_dir=tmp_path / "state") as (api, driver):
        assert driver is not None
        await reach(api, RequirementPhase.AWAITING_APPROVAL)
        await answer(api, driver, "deny")
        await reach(api, RequirementPhase.DENIED)
    npm.publish(TOOL.name, "2.0.0")
    async with core(setup, state_dir=tmp_path / "state") as (api, driver):
        assert driver is not None
        await reach(api, RequirementPhase.DENIED)
        assert not api.notifications.history(live=True)
        await answer(api, driver, "approve")
        assert (await reach(api, RequirementPhase.IDLE)).ready


@pytest.mark.security
@async_test
async def test_by_default_agents_may_list_but_not_review() -> None:
    async with core(lambda api: api.values.update(AGENT_PERMISSIONS, CORE_AGENT_PERMISSIONS)) as (api, _):
        assert api.agent_permissions.decide(requirements_list.name).policy == "allow"
        assert api.agent_permissions.decide(requirements_review.name).policy == "deny"


@pytest.mark.security
@async_test
async def test_an_agent_session_cannot_approve_even_when_allowed(npm: FakeNpm, tmp_path: Path) -> None:
    npm.publish(TOOL.name, "1.0.0")

    def init(api: UserApi) -> None:
        tooled(api)
        api.enable(Tool)
        allow_agents(api, requirements_review, requirements_list)

    from kelpye_core_plugins.agent import AgentPlugin

    def with_agent(api: UserApi) -> None:
        init(api)
        api.enable(AgentPlugin)

    async with core(with_agent, state_dir=tmp_path / "state") as (api, driver):
        assert driver is not None
        await reach(api, RequirementPhase.AWAITING_APPROVAL)
        channel = await agent(api, driver)
        listed = await channel.call("agent-command-run", {"command": "requirements-list", "args": {}})
        assert not listed.is_error and TOOL.name in str(listed)
        refused = await channel.call("agent-command-run", {"command": "requirements-review", "args": {}})
        assert '"outcome":"failed"' in str(refused) and "is an Agent Session" in str(refused)
        await reach(api, RequirementPhase.AWAITING_APPROVAL)
        assert npm.installs() == 0
        await channel.close()


@pytest.mark.security
@pytest.mark.parametrize("entry", [
    {"resolved": "https://evil.example/x.tgz"},
    {"resolved": "git+ssh://git@github.com/x/x.git#abc"},
    {"integrity": "sha1-abc"},
    {"integrity": None},
    {"link": True},
    {"hasShrinkwrap": True},
    {"bin": {"tool": "../../../x"}},
    {"bin": {"other": "cli.js"}},
])
@async_test
async def test_an_unverifiable_tree_is_never_offered(npm: FakeNpm, tmp_path: Path, entry: dict[str, Any]) -> None:
    npm.publish(TOOL.name, "1.0.0", **entry)
    async with core(setup, state_dir=tmp_path / "state") as (api, _):
        s = await reach(api, RequirementPhase.FAILED)
        assert s.candidate is None and not s.ready and s.detail


@pytest.mark.security
@async_test
async def test_npm_gets_no_outside_configuration_and_runs_no_scripts(
        npm: FakeNpm, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("npm_config_registry", "https://evil.example/")
    monkeypatch.setenv("NODE_OPTIONS", "--require=/evil.js")
    monkeypatch.setenv("SECRET_TOKEN", "x")
    npm.publish(TOOL.name, "1.0.0")
    async with core(setup, state_dir=tmp_path / "state") as (api, driver):
        await install(api, driver)
    assert len(npm.calls()) == 2
    for call in npm.calls():
        assert not {"npm_config_registry", "NODE_OPTIONS", "SECRET_TOKEN"} & call["env"].keys()
        assert "--ignore-scripts" in call["args"]
        assert "--registry=https://registry.npmjs.org/" in call["args"]


# --- updates ------------------------------------------------------------------------------


@async_test
async def test_an_update_asks_and_the_installed_version_keeps_running(npm: FakeNpm, tmp_path: Path) -> None:
    npm.publish(TOOL.name, "1.0.0")
    async with core(setup, state_dir=tmp_path / "state") as (api, driver):
        await install(api, driver)
    npm.publish(TOOL.name, "1.1.0")
    async with core(setup, state_dir=tmp_path / "state") as (api, driver):
        s = await reach(api, RequirementPhase.AWAITING_APPROVAL)
        assert s.ready and s.candidate is not None and s.candidate.version == "1.1.0"
        assert output(api.requirements.command(TOOL)) == "1.0.0"
        await install(api, driver)
        assert output(api.requirements.command(TOOL)) == "1.1.0"


@async_test
async def test_a_denied_update_asks_again_only_for_a_newer_version(npm: FakeNpm, tmp_path: Path) -> None:
    npm.publish(TOOL.name, "1.0.0")
    async with core(setup, state_dir=tmp_path / "state") as (api, driver):
        await install(api, driver)
    npm.publish(TOOL.name, "1.1.0")
    async with core(setup, state_dir=tmp_path / "state") as (api, driver):
        assert driver is not None
        await reach(api, RequirementPhase.AWAITING_APPROVAL)
        await answer(api, driver, "deny")
        assert (await reach(api, RequirementPhase.DENIED)).ready
    async with core(setup, state_dir=tmp_path / "state") as (api, _):
        assert (await reach(api, RequirementPhase.DENIED)).ready
    npm.publish(TOOL.name, "1.2.0")
    async with core(setup, state_dir=tmp_path / "state") as (api, _):
        await reach(api, RequirementPhase.AWAITING_APPROVAL)


@async_test
async def test_auto_takes_only_versions_a_week_old(npm: FakeNpm, tmp_path: Path) -> None:
    npm.publish(TOOL.name, "1.0.0")
    async with core(auto, state_dir=tmp_path / "state") as (api, driver):
        await install(api, driver)
    npm.publish(TOOL.name, "1.1.0")
    npm.publish(TOOL.name, "1.2.0", published=datetime.now(UTC).isoformat())
    async with core(auto, state_dir=tmp_path / "state") as (api, _):
        async with asyncio.timeout(5):
            while (s := of(api)) is None or s.installed is None or s.installed.version == "1.0.0":
                await asyncio.sleep(0.002)
        assert s.installed.version == "1.1.0"


@async_test
async def test_auto_never_goes_back_to_an_older_version(npm: FakeNpm, tmp_path: Path) -> None:
    npm.publish(TOOL.name, "1.9.0")
    npm.publish(TOOL.name, "1.10.0", published=datetime.now(UTC).isoformat())
    async with core(setup, state_dir=tmp_path / "state") as (api, driver):
        await install(api, driver)
    async with core(auto, state_dir=tmp_path / "state") as (api, _):
        s = await reach(api, RequirementPhase.IDLE)
        assert s.installed is not None and s.installed.version == "1.10.0" and npm.installs() == 1


@async_test
async def test_a_failed_update_keeps_the_installed_version_and_is_tried_again(npm: FakeNpm, tmp_path: Path) -> None:
    npm.publish(TOOL.name, "1.0.0")
    async with core(setup, state_dir=tmp_path / "state") as (api, driver):
        await install(api, driver)
    npm.publish(TOOL.name, "1.1.0")
    npm.switch("broken")
    async with core(setup, state_dir=tmp_path / "state") as (api, driver):
        assert driver is not None
        await reach(api, RequirementPhase.AWAITING_APPROVAL)
        await answer(api, driver, "approve")
        assert (await reach(api, RequirementPhase.FAILED)).ready
        assert output(api.requirements.command(TOOL)) == "1.0.0"
    npm.switch("broken", False)
    async with core(setup, state_dir=tmp_path / "state") as (api, _):  # already approved
        s = await reach(api, RequirementPhase.IDLE)
        assert s.installed is not None and s.installed.version == "1.1.0"


@async_test
async def test_a_running_process_keeps_the_version_it_started_with(npm: FakeNpm, tmp_path: Path) -> None:
    npm.publish(TOOL.name, "1.0.0")
    async with core(setup, state_dir=tmp_path / "state") as (api, driver):
        await install(api, driver)
        p = await asyncio.create_subprocess_exec(*api.requirements.command(TOOL, "hold"),
                                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            assert p.stdout is not None and (await p.stdout.readline()).startswith(b"1.0.0")
            npm.publish(TOOL.name, "1.1.0")
            async with core(setup, state_dir=tmp_path / "state") as (other, driver2):
                await install(other, driver2)
                assert len(list((tmp_path / "state").rglob("cli.js"))) == 2  # both versions' files
        finally:
            await p.communicate()
    async with core(setup, state_dir=tmp_path / "state") as (api, _):
        await reach(api, RequirementPhase.IDLE)
        async with asyncio.timeout(5):
            while len(list((tmp_path / "state").rglob("cli.js"))) != 1:
                await asyncio.sleep(0.01)
        assert output(api.requirements.command(TOOL)) == "1.1.0"
