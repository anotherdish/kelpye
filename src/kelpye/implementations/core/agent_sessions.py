"""``AgentSessions`` over the core's live sessions, and the MCP servers Plugins
offer those it launches."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import replace
from types import MappingProxyType
from typing import TYPE_CHECKING

from kelpye.implementations.core.harnesses import HarnessLauncher
from kelpye.implementations.core.owners import actor
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.agent import DetachReason
from kelpye.interfaces.runtime.agent_sessions import (
    AgentSessionInfo,
    AgentSessions,
    Delivery,
    HarnessSession,
    McpOffer,
    McpServer,
    McpUnavailable,
    SessionId,
)
from kelpye.interfaces.runtime.harness import Harness
from kelpye.interfaces.runtime.terminal import LiveTerminal

if TYPE_CHECKING:
    from kelpye.implementations.core.core import Core

log = logging.getLogger("kelpye.agents")


class AgentSessionsImpl(AgentSessions):
    def __init__(self, core: Core) -> None:
        self.core = core
        self._launcher = HarnessLauncher(core)
        self._offers: dict[str, McpOffer] = {}

    def live(self) -> list[AgentSessionInfo]:
        return [s.info for s in self.core.agents.sessions]

    def get(self, id: SessionId) -> AgentSessionInfo | None:
        return next((s.info for s in self.core.agents.sessions if s.id == id), None)

    def of_source(self, source: str) -> AgentSessionInfo | None:
        return next((s.info for s in self.core.agents.sessions
                     if source == s.owner.name or source.startswith(f"{s.owner.name}:")), None)

    def terminal(self, id: SessionId) -> LiveTerminal | None:
        return next((t for t in self.core.terminals.all() if t.harness is not None and t.harness.id == id), None)

    async def launch(self, name: str, harness: Harness, *, directory: Location, prompt: str | None = None,
                     resume: bool = False, env: Mapping[str, str] = MappingProxyType({}),
                     scrollback_lines: int = 10_000, size: tuple[int, int] | None = None) -> HarnessSession:
        session, terminal = await self._launcher.launch(
            name, harness, directory=directory, prompt=prompt, resume=resume, env=env,
            scrollback_lines=scrollback_lines, size=size)
        return HarnessSession(session.info, terminal)

    async def ask(self, id: SessionId, text: str) -> Delivery:
        found = next((s for s in self.core.agents.sessions if s.id == id and s.link is not None), None)
        if found is None or found.link is None:
            raise KeyError(f"no harness {id!r:.40} is running")
        who = actor()
        with self.core.tracer.span("agent.ask", owner="core", event=None) as span:
            # On its own, so a Reload or a cancelled Command can't lose a question half way.
            asking = self.core.spawn_detached(found.link.ask(text, direct=who is None or not who.agent_session),
                                              name=f"ask {found.label}")
            delivery: Delivery = await asyncio.shield(asking)
            span.set_core("kelpye.agent.outcome", delivery.value)
        return delivery

    async def stop(self, id: SessionId) -> None:
        who = actor()
        own = self.core.agents.session_of(who)
        if who is not None and who.agent_session and (own is None or own.id != id):
            raise PermissionError(f"{who.label or who.name} is an Agent Session and may stop only itself")
        found = next((s for s in self.core.agents.sessions if s.id == id), None)
        if found is None:
            raise KeyError(f"no Agent Session {id!r:.40}")
        found.end(DetachReason.STOPPED)

    # --- offers ----------------------------------------------------------------------------------------

    def offer(self, offer: McpOffer) -> Callable[[], None]:
        """``PluginApi.offer_mcp_server``; the result withdraws it."""
        if offer.name in self._offers:
            raise ValueError(f"an MCP server named {offer.name} is already offered")
        if self.core.settings.find(offer.gate.name) is not offer.gate:
            raise KeyError(f"declare {offer.gate.name} before offering {offer.name}")
        self._offers[offer.name] = offer

        def withdraw() -> None:
            if self._offers.get(offer.name) is offer:
                del self._offers[offer.name]

        return withdraw

    def offered(self) -> tuple[list[McpServer], list[str]]:
        """The servers now on, and why each other one that is on can't be used."""
        servers: list[McpServer] = []
        problems: list[str] = []
        for o in self._offers.values():
            if not self.core.settings.get(o.gate):
                continue
            try:
                servers.append(replace(o.server(), name=o.name))
            except McpUnavailable as e:
                problems.append(f"{o.name} isn't available to it: {e}")
            except Exception as e:  # a Plugin's own code never blocks a launch
                log.exception("the offered MCP server %s failed", o.name)
                problems.append(f"{o.name} isn't available to it: it failed with {e!r:.200}")
        return servers, problems


__all__ = ["AgentSessionsImpl"]
