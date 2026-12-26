"""Launching harnesses (``AgentSessions.launch``): a program in a live terminal,
bound to an Agent Session by a launch token.

Everything that may ask the user happens first, in the caller's task, before
anything exists. The rest runs in a task of the core's own, so a Reload or a
cancelled Command can't leave half a launch behind. From then on the session
and the program end together (``terminals.py``), and the launch's private
directory, which holds the token, goes with the session's owner.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import secrets
import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from kelpye.implementations.core.owners import Owner, actor
from kelpye.implementations.core.terminals import LiveTerminalImpl
from kelpye.interfaces.hosts.host import HostError
from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.hosts.programs import ResolvedProgram, resolve_program
from kelpye.interfaces.hosts.workspace import TrustChoice, Workspace
from kelpye.interfaces.runtime.agent import DetachReason
from kelpye.interfaces.runtime.agent_permissions import ATTACH
from kelpye.interfaces.runtime.agent_sessions import (
    BRIDGE_NAME,
    LaunchRefusal,
    LaunchRefused,
    McpServer,
    SessionId,
    bridge_server,
)
from kelpye.interfaces.runtime.harness import HARNESS_NAME, MAX_PROMPT, Harness, HarnessCommand, HarnessStart
from kelpye.interfaces.runtime.terminal import Launch, display
from kelpye.interfaces.text.buffer_type import HARNESS
from kelpye.interfaces.ui.agent import MAX_SESSIONS
from kelpye.interfaces.ui.notification import Level

if TYPE_CHECKING:
    from kelpye.implementations.core.agents import LiveSession
    from kelpye.implementations.core.core import Core

log = logging.getLogger("kelpye.agents")


def clean_prompt(text: str) -> str:
    """``text`` as ``HarnessStart.prompt`` is: harmless to a terminal, and
    neither an option nor a subcommand (``update``)."""
    return " " + display(text.replace("\r\n", "\n").strip(), MAX_PROMPT, keep="\n\t")


class HarnessLauncher:
    def __init__(self, core: Core) -> None:
        self.core = core

    async def launch(self, name: str, harness: Harness, *, directory: Location, prompt: str | None, resume: bool,
                     env: Mapping[str, str], scrollback_lines: int,
                     size: tuple[int, int] | None) -> tuple[LiveSession, LiveTerminalImpl]:
        if not HARNESS_NAME.fullmatch(name):
            raise ValueError(f"invalid harness name {name!r:.40}")
        if resume and harness.resume is None:
            raise ValueError(f"{name} has no list of earlier conversations to resume from")
        asker = actor()
        with self.core.tracer.span("agent.launch", owner="core", event=None,
                                   **{"kelpye.agent.permission": ATTACH.name}) as span:
            try:
                self._check(asker)
                if directory.host != LOCAL:
                    raise LaunchRefused(LaunchRefusal.NOT_LOCAL,
                                        f"{name} runs on this machine, and {directory.path} is on {directory.host}")
                program = await self._resolve(name, harness, {**env, **harness.env}, directory)
                self._check(asker)  # resolving may have asked the user, which takes a while
                # At once, so launches that waited together can't all fit under the limit.
                session = self.core.agents.start_launched(SessionId("s" + secrets.token_hex(6)), name, directory)
                launching = self.core.spawn_detached(
                    self._launch(session, name, harness, program, directory, clean_prompt(prompt) if prompt is not None else None,
                                 resume, env, scrollback_lines, size), name=f"launch {name}")
                found = await asyncio.shield(launching)
            except LaunchRefused as e:
                span.set_core("kelpye.agent.outcome", e.reason.value)
                raise
            span.set_core("kelpye.agent.outcome", "launched")
        return found

    def _check(self, asker: Owner | None) -> None:
        if asker is not None and asker.agent_session:
            raise LaunchRefused(LaunchRefusal.AGENT_ACTOR, "an Agent Session can't launch an agent")
        if self.core.agent_permissions.decide(ATTACH.name).policy == "deny":
            raise LaunchRefused(LaunchRefusal.ATTACH_DENIED, f"agent.permissions denies {ATTACH.name}")
        if len(self.core.agents.sessions) >= MAX_SESSIONS:
            raise LaunchRefused(LaunchRefusal.TOO_MANY_SESSIONS, f"{MAX_SESSIONS} Agent Sessions are already live")

    async def _resolve(self, name: str, harness: Harness, env: Mapping[str, str],
                       directory: Location) -> ResolvedProgram:
        """The program, never one an untrusted Workspace put on ``PATH`` unless
        the user agrees. They are also asked before any starts in one they
        haven't made the Current Workspace."""
        workspaces = self.core.workspaces
        with contextlib.suppress(HostError, OSError):
            await workspaces.discover(directory)
        workspace: Workspace | None = workspaces.workspace_of(directory)
        if workspace is not None and workspaces.is_trusted(workspace):
            workspace = None
        host = await self.core.hosts.get(directory.host)
        found = await resolve_program(host, harness.argv, env, workspace.root.path if workspace else None)
        if found is None:
            raise LaunchRefused(LaunchRefusal.NOT_FOUND, f"{harness.argv[0]} isn't installed, or not on PATH")
        client = self.core.clients.active()
        if workspace is not None and (found.inside or client is None or client.context.workspace != workspace):
            why = (f"{found.real} is inside the untrusted Workspace {workspace.root.path}" if found.inside
                   else f"it would run in the untrusted Workspace {workspace.root.path}")
            choice = None if client is None else await workspaces.ask_trust(client.prompt, name, workspace.root, found,
                                                                            workspace)
            if choice is None:
                raise LaunchRefused(LaunchRefusal.NO_CLIENT_TO_ASK, why)
            if choice is TrustChoice.DONT:
                raise LaunchRefused(LaunchRefusal.UNTRUSTED_DECLINED, why)
        return found

    async def _launch(self, session: LiveSession, name: str, harness: Harness, program: ResolvedProgram, directory: Location,
                      prompt: str | None, resume: bool, env: Mapping[str, str], scrollback_lines: int,
                      size: tuple[int, int] | None) -> tuple[LiveSession, LiveTerminalImpl]:
        core = self.core
        try:
            if session.closed:
                raise ValueError("its Agent Session has ended")
            servers, problems = self._servers(session)
            start = HarnessStart(self._private_dir(session), servers, prompt, resume)
            command = harness.command(start)
            _write(start.dir, command)
            assert session.link is not None
            session.link.linked = command.linked
            session.link.picking = resume
            session.mcp_servers = tuple(s.name for s in servers if s.name in command.servers and s.name != BRIDGE_NAME)
            launch = Launch((program.argv[0], *command.args), directory,
                            {**env, **harness.env, **command.env}, scrollback_lines)
            terminal = core.terminals.create(launch, name=session.label.removeprefix("agent:"), type=HARNESS, size=size,
                                             session=session.id, agent=None, harness=session)
            await terminal.launch(launch)
        except BaseException as e:
            stopped = session.closed
            session.end(DetachReason.LAUNCH_FAILED)
            if not isinstance(e, Exception):
                raise
            if stopped:
                raise LaunchRefused(LaunchRefusal.STOPPED, f"{name} was stopped while it started") from e
            log.warning("launching %s failed", name, exc_info=True)
            raise LaunchRefused(LaunchRefusal.FAILED, f"{name}: {e}") from e
        self._tell(session, servers, command, problems)
        return session, terminal

    def _servers(self, session: LiveSession) -> tuple[tuple[McpServer, ...], list[str]]:
        offered, problems = self.core.agent_sessions.offered()
        assert session.token is not None
        if self.core.socket is None:
            return tuple(offered), ["it can't use kelpye's tools: this kelpye isn't serving its socket", *problems]
        return (bridge_server(self.core.socket, session.token), *offered), problems

    def _private_dir(self, session: LiveSession) -> Path:
        base = self.core.socket.parent if self.core.socket is not None else None
        path = Path(tempfile.mkdtemp(prefix="agent-", dir=base))  # mode 0700
        session.owner.track(lambda: shutil.rmtree(path, ignore_errors=True))
        return path

    def _tell(self, session: LiveSession, servers: tuple[McpServer, ...], command: HarnessCommand,
              problems: list[str]) -> None:
        """Say what the harness has to do without."""
        for s in servers:
            if s.name not in command.servers:
                problems.append("kelpye can't hand it its tools: set it up to run `kelpye-core mcp` as an MCP server"
                                if s.name == BRIDGE_NAME else f"kelpye can't hand it the MCP server {s.name}")
        for problem in problems:
            session.log.note(problem)
            self.core.notifications.notify(self.core.owner, f"{session.label}: {problem}", Level.WARNING,
                                           key=f"harness {session.name} {problem}")


def _write(directory: Path, command: HarnessCommand) -> None:
    for name, data in command.files.items():
        *folders, last = name.split("/")
        if "\0" in name or any(part in ("", ".", "..") for part in (*folders, last)):
            raise ValueError(f"invalid file name {name!r:.80}")
        folder = directory
        for part in folders:  # made by us alone, in a directory only the user can write
            folder /= part
            folder.mkdir(0o700, exist_ok=True)
        fd = os.open(folder / last, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)


__all__ = ["HarnessLauncher", "clean_prompt"]
