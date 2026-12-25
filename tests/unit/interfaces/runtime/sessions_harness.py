"""A core whose local Host launches ``ScriptedAgent``s (tests/unit/fakes/acp_agent.py)
for ``AgentSessions`` contract tests. The agent's ``CallKelpye`` binds to its
Agent Session with the launch token from its MCP Bridge entry, as the real
bridge would, from a peer descending from the agent's process."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from kelpye.implementations.core.hosts import LocalHost
from kelpye.interfaces.core_settings import AGENT_IDLE_SECONDS, AGENT_PERMISSIONS, AGENT_SERVERS
from kelpye.interfaces.hosts.location import LOCAL, HostId, Location
from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.runtime.agent_sessions import AgentServer, AgentSessions, SessionId, SessionState
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.agent import TOKEN_ENV, AgentHello, Peer, ToolResult
from kelpye.interfaces.ui.client import PROTOCOL_VERSION
from tests.unit.fakes.acp_agent import AgentProcess, Script, ScriptedAgent
from tests.unit.fakes.hosts import FakeHost
from tests.unit.interfaces.harness import Driver, allow_agents, core, tooled
from tests.unit.interfaces.harness import permissions as rules_of
from tests.unit.interfaces.ui.ui_helpers import until

PROGRAM = "/usr/bin/fake-acp"
SERVER = "fake"
CWD = Location.parse("/ws")
SOCKET = Path("/run/kelpye-test/core.sock")


class NamedHost(FakeHost):
    def __init__(self, id: HostId, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._id = id

    @property
    def id(self) -> HostId:
        return self._id


class DiskHost(LocalHost):
    """The local Host, but for ``PROGRAM``, the scripted agent, and its home directory."""

    launch: Callable[[], AgentProcess]
    home_dir: PurePosixPath

    @property
    def home(self) -> PurePosixPath:
        return self.home_dir

    async def which(self, name: str, *, env: Mapping[str, str] | None = None,
                    exclude: PurePosixPath | None = None) -> PurePosixPath | None:
        return PurePosixPath(PROGRAM) if name == "fake-acp" else await super().which(name, env=env, exclude=exclude)

    async def spawn(self, argv: Sequence[str], *, cwd: PurePosixPath | None = None,
                    env: Mapping[str, str] | None = None) -> Any:
        return self.launch() if argv[0] == PROGRAM else await super().spawn(argv, cwd=cwd, env=env)


@dataclass
class Sessions:
    api: UserApi
    driver: Driver | None
    host: FakeHost
    agents: list[ScriptedAgent] = field(default_factory=list)
    launch: Callable[[], AgentProcess] | None = None

    def install(self, program: str) -> None:
        """Make ``program`` (absolute) another path that launches the scripted agent."""
        path = PurePosixPath(program)
        for d in reversed(path.parents):
            self.host.tree.setdefault(d, None)
        self.host.tree[path] = b"elf"
        self.host.programs[program] = self.launch  # type: ignore[assignment]

    @property
    def sessions(self) -> AgentSessions:
        return self.api.agent_sessions

    @property
    def agent(self) -> ScriptedAgent:
        return self.agents[-1]

    @property
    def process(self) -> AgentProcess:
        process = self.agent.process
        assert process is not None
        return process

    async def until_state(self, id: SessionId, *states: SessionState) -> None:
        def reached() -> bool:
            got = self.sessions.read(id)
            return got is not None and got.info.state in states

        await until(reached)


def _bridge(api: UserApi, agent: ScriptedAgent) -> Callable[..., Any]:
    async def call(entry: Any, tool: str, args: Mapping[str, Any]) -> ToolResult:
        token = bytes.fromhex({e.name: e.value for e in entry.env}[TOKEN_ENV])
        assert agent.process is not None and agent.process.pid is not None
        channel = await api.core.attach_agent(AgentHello(PROTOCOL_VERSION, "fake-bridge", token=token),
                                              peer=Peer(99999, ancestors=(agent.process.pid, 1)))
        try:
            return await channel.call(tool, dict(args))
        finally:
            await channel.close()

    return call


@asynccontextmanager
async def sessions_core(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *scripts: Script, attach: bool = True,
    permissions: Mapping[str, Policy] | None = None, idle: int = 300, host: HostId = LOCAL,
    setup: Callable[[UserApi], None] | None = None, disk: bool = False,
) -> AsyncIterator[Sessions]:
    """Each launch plays the next of ``scripts`` (the last one repeats). With
    ``disk``, files and programs are real, and ``tmp_path/"home"`` is the home directory."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    queue = list(scripts) or [Script()]

    def init(api: UserApi) -> None:
        tooled(api)
        allow_agents(api)
        api.values.set(AGENT_SERVERS, {SERVER: AgentServer(("fake-acp",))})
        api.values.set(AGENT_IDLE_SECONDS, idle)
        api.values.update(AGENT_PERMISSIONS, rules_of({"agent-attach": "allow", **(permissions or {})}))
        if setup is not None:
            setup(api)

    async with core(init, attach=attach) as (api, driver):
        tree = {"/": None, "/usr": None, "/usr/bin": None, PROGRAM: b"elf", "/ws": None}
        fake = NamedHost(host, tree)
        t = Sessions(api, driver, fake)

        def launch() -> AgentProcess:
            script = queue.pop(0) if len(queue) > 1 else queue[0]
            agent = ScriptedAgent(script)
            agent.bridge = _bridge(api, agent)
            t.agents.append(agent)
            return AgentProcess(agent)

        t.launch = launch
        t.install(PROGRAM)
        api.core.hosts._hosts[host] = fake
        if disk:
            real = DiskHost(api.core)
            real.launch, real.home_dir = launch, PurePosixPath(tmp_path / "home")
            (tmp_path / "home").mkdir(exist_ok=True)
            api.core.hosts._hosts[host] = real
        api.core.socket = SOCKET
        yield t
