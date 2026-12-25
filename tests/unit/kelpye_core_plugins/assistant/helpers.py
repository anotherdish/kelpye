"""Shared setup for the assistant tests: ``own_init`` (which enables the
assistant Plugin) on a core whose local Host launches ``ScriptedAgent``s
(``sessions_harness``), with ``/ws/m.py`` shown in the active View and
``/ws`` the Current Workspace."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from kelpye.interfaces.ui.view_type import LIVE_INPUT
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS
from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.runtime.agent_sessions import AgentSessions, SessionId, AgentSessionInfo, SessionState
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.assistant.interfaces import AssistantSessions
from kelpye_core_plugins.assistant.interfaces.commands import assistant_new
from tests import own_init
from tests.unit.fakes.acp_agent import Script
from tests.unit.interfaces.harness import permissions as rules_of
from tests.unit.interfaces.harness import Driver
from tests.unit.interfaces.runtime.sessions_harness import SERVER, Sessions, sessions_core
from tests.unit.interfaces.ui.ui_helpers import client, until

CODE = Location.parse("/ws/m.py")
CODE_TEXT = "def f(x):\n    return x\n"


@dataclass
class Env:
    t: Sessions
    code: View  # the View questions are asked from

    @property
    def api(self) -> UserApi:
        return self.t.api

    @property
    def d(self) -> Driver:
        assert self.t.driver is not None
        return self.t.driver

    @property
    def sessions(self) -> AgentSessions:
        return self.api.agent_sessions

    @property
    def assistant(self) -> AssistantSessions:
        return self.api.service(AssistantSessions)

    def info(self, id: SessionId) -> AgentSessionInfo:
        got = self.sessions.read(id)
        assert got is not None
        return got.info

    async def run(self, name: str, view: View | None = None, **args: Any) -> Any:
        return await self.api.commands.run(name, view=view or client(self.api).layout.active, **args)

    async def new(self, agent: str = SERVER) -> SessionId:
        """``assistant-new`` from the code View; returns the Thread once idle."""
        before = {i.id for i in self.sessions.all()}
        await self.run(assistant_new.name, self.code, agent=agent)
        [info] = [i for i in self.sessions.all() if i.id not in before]
        await self.t.until_state(info.id, SessionState.IDLE)
        return info.id

    def buffer(self, id: SessionId) -> Buffer:
        b = self.assistant.buffer_of(id)
        assert b is not None, "the Thread has no open Buffer"
        return b

    def view_of(self, id: SessionId) -> View:
        b = self.buffer(id)
        return next(v for v in client(self.api).layout.views() if v.buffer.id == b.id)

    def text(self, id: SessionId) -> str:
        return str(self.buffer(id).text)

    async def shows(self, id: SessionId, needle: str) -> None:
        await until(lambda: self.assistant.buffer_of(id) is not None and needle in self.text(id))

    async def type_input(self, id: SessionId, text: str) -> None:
        """Focus the Thread's View, go to the end of its input and type ``text``."""
        v = self.view_of(id)
        client(self.api).layout.focus(v)
        await self.d.press("C-e" if LIVE_INPUT in v.types else "A")
        await self.d.type(text)


@asynccontextmanager
async def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *scripts: Script,
              permissions: Mapping[str, Policy] | None = None,
              then: Callable[[UserApi], None] | None = None, disk: bool = False) -> AsyncIterator[Env]:
    def setup(api: UserApi) -> None:
        api.keymap.set_default(None)  # sessions_core's stand-in self-insert would beat evil's states
        own_init.activate(api)
        api.values.update(AGENT_PERMISSIONS, rules_of({"agent-attach": "allow", **(permissions or {})}))
        if then is not None:
            then(api)

    async with sessions_core(monkeypatch, tmp_path, *scripts, setup=setup, disk=disk) as t:
        code = CODE
        if disk:  # tmp_path/"ws" stands for /ws
            path = tmp_path / "ws" / "m.py"
            path.parent.mkdir(exist_ok=True)
            path.write_text(CODE_TEXT)
            code = Location(LOCAL, PurePosixPath(path))
        else:
            t.host.tree[PurePosixPath(CODE.path)] = CODE_TEXT.encode()
        await t.api.workspaces.open(code.parent)  # shown, it is the Current Workspace, where Threads start
        b = await t.api.buffers.open(code)
        v = client(t.api).layout.active
        v.show(b)
        yield Env(t, v)
