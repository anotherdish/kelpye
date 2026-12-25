"""Shared setup for the llmcontext tests: a core running ``own_init`` (which
enables ``LLMContextPlugin``), a Workspace with a small Python file shown in
the active View, and an Agent Session's info to build for."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from kelpye.interfaces.core_settings import AGENT_PERMISSIONS
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.runtime.agent_sessions import AgentSessionInfo, Live, SessionId, SessionState
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.buffer import Buffer, BufferId
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.llmcontext.interfaces.models import (
    Entry,
    LLMContext,
    LLMContextItem,
    Priority,
    Question,
    Reason,
    Target,
)
from kelpye.interfaces.runtime.content import Capabilities
from kelpye_core_plugins.llmcontext.interfaces.service import LLMContextBuilder
from tests import own_init
from tests.unit.interfaces.harness import permissions as rules_of
from tests.unit.interfaces.harness import Driver, core, file, view, workspace

CODE = "def f(x):\n    return x\n\n\nclass A:\n    pass\n"


def _session(id: str, name: str, n: int) -> AgentSessionInfo:
    return AgentSessionInfo(SessionId(id), name, Location.parse("/t-work"), SessionState.ATTACHED, 0.0, 0.0,
                            version="1", live=Live(f"core:agent-{n}", f"agent:{name}#{n}", 0.0))


SESSION = _session("t-agent", "t", 901)
OTHER_SESSION = _session("t-agent-2", "u", 902)


def granted(*permissions: str) -> AgentSessionInfo:
    return replace(SESSION, live=replace(SESSION.need_live(), grants=frozenset(permissions)))


@dataclass
class Env:
    api: UserApi
    d: Driver
    root: Path
    buffer: Buffer
    view: View

    @property
    def builder(self) -> LLMContextBuilder:
        return self.api.service(LLMContextBuilder)

    async def settle(self) -> None:
        """Deliver the Events queued so far: handling a key drains the queue first."""
        await self.d.press("<escape>")

    async def build(self, text: str = "why?", session: AgentSessionInfo = SESSION, *,
                    capabilities: Capabilities = Capabilities(), **kw: Any) -> LLMContext:
        question = Question(text, self.view, self.api.active_client(), **kw)
        return await self.builder.build(question, session, capabilities)


def entries(context: LLMContext, reason: Reason | None = None) -> list[Entry]:
    return [e for e in context.entries if reason is None or e.reason is reason]


def item(title: str = "t", *, body: str | None = "text", permission: str | None = None,
         reason: Reason = Reason.OTHER, priority: Priority = Priority.NORMAL, buffer: Buffer | None = None,
         **kw: Any) -> LLMContextItem:
    target = Target.of(buffer) if buffer is not None else Target(buffer=BufferId("b1"))
    return LLMContextItem(reason=reason, priority=priority, title=title, target=target, permission=permission,
                          body=body, **kw)


@asynccontextmanager
async def env(tmp_path: Path, permissions: Mapping[str, Policy] | None = None,
              then: Callable[[UserApi], None] | None = None, settings_toml: str = "") -> AsyncIterator[Env]:
    root = workspace(tmp_path, settings_toml)
    location = file(root, "m.py", CODE)

    def setup(api: UserApi) -> None:
        own_init.activate(api)
        if permissions:
            api.values.update(AGENT_PERMISSIONS, rules_of(permissions))
        if then is not None:
            then(api)

    async with core(setup) as (api, d):
        assert d is not None
        b = await api.buffers.open(location)
        v = view(api)
        v.show(b)
        yield Env(api, d, root, b, v)
