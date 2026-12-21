"""Every terminal of the Plugin, by Buffer, and what they share per Host:
the login shell found there and the installed shell integration.

A View showing a terminal draws its Embed while in the ``TERMINAL`` Key
State, and its Buffer text in copy mode; ``sync`` puts that right whenever
a View's state or Buffer changes.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Iterable
from pathlib import PurePosixPath
from kelpye.interfaces.hosts.host import Host, HostError
from kelpye.interfaces.hosts.location import LOCAL, HostId
from kelpye_core_plugins.terminal.interfaces import TERMINAL, TERMINAL_TYPE, CommandOutput, CommandSpan
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer, BufferId
from kelpye.interfaces.ui.decoration import Decoration
from kelpye.interfaces.ui.view import View, ViewId
from kelpye_core_plugins.terminal.implementations import shell
from kelpye_core_plugins.terminal.implementations.session import DEFAULT_SIZE, Session
from kelpye_core_plugins.terminal.interfaces.engine import EngineFactory

log = logging.getLogger(__name__)

NAME = "*terminal*"


class Terminals:
    def __init__(self, api: PluginApi, factory: EngineFactory) -> None:
        self.api = api
        self.factory = factory
        self.sessions: dict[BufferId, Session] = {}
        self.agent_terminals: dict[str, BufferId] = {}  # Agent Session owner -> its own terminal
        self._logins: dict[HostId, shell.LoginShell] = {}
        self._installed: dict[HostId, PurePosixPath | None] = {}
        self._syncing: set[ViewId] = set()

    # --- per Host ------------------------------------------------------------------------------------

    async def login(self, host: Host) -> shell.LoginShell:
        found = self._logins.get(host.id)
        if found is None:
            try:
                found = await shell.probe(host)
            except (OSError, HostError, ValueError):
                log.warning("couldn't ask %s for its login shell", host.id, exc_info=True)
                found = shell.LoginShell("/bin/sh", None)
            self._logins[host.id] = found
        return found

    async def integration(self, host: Host) -> PurePosixPath | None:
        """The shell integration's directory on ``host``, written once per
        Host while the Plugin is loaded; None if it couldn't be."""
        if host.id not in self._installed:
            try:
                self._installed[host.id] = await shell.install(host)
            except (OSError, HostError, ValueError):
                log.warning("couldn't install shell integration on %s", host.id, exc_info=True)
                self._installed[host.id] = None
        return self._installed[host.id]

    # --- terminals -----------------------------------------------------------------------------------

    def of(self, buffer: Buffer) -> Session | None:
        return self.sessions.get(buffer.id)

    async def command_output(self, request: CommandOutput) -> CommandSpan | None:
        """Answers ``CommandOutput``."""
        s = self.sessions.get(request.buffer.id)
        r = next((r for r in s.records if r.id == request.command), None) if s is not None else None
        if s is None or r is None:
            return None
        return CommandSpan(s.record(r), s.output_range(r))

    def named(self, name: str) -> Session:
        for s in self.sessions.values():
            if s.buffer.name == name:
                return s
        raise ValueError(f"no terminal named {name!r}")

    async def start(self, host: HostId, cwd: PurePosixPath | None, agent: str | None,
                    size: tuple[int, int] | None = None, name: str | None = None) -> Session:
        """A new terminal Buffer running the shell, for ``agent`` (an Agent
        Session's label) or the user (None), named ``name`` (default: the
        next free ``*terminal<n>*``). Runs as the Plugin, so the Buffer is
        the Plugin's whoever asked. If a terminal named ``name`` exists by
        then, returns it instead; raises ValueError if another Buffer has
        that name."""
        return await self.as_plugin(self._start(host, cwd, agent, size, name))

    async def _start(self, host: HostId, cwd: PurePosixPath | None, agent: str | None,
                     size: tuple[int, int] | None, name: str | None) -> Session:
        if name is not None and (taken := self.api.buffers.named(name)) is not None:
            if (existing := self.of(taken)) is not None:
                return existing  # started while this one awaited its directory
            raise ValueError(f"{name!r:.80} is open and isn't a terminal")
        b = self.api.buffers.create(name or self._free_name(), type=TERMINAL_TYPE, read_only=True)
        s = Session(self, b, host, agent, size or DEFAULT_SIZE)
        self.sessions[b.id] = s
        self.api.buffers.guard_close(b, s.close_reason)
        try:
            await s.start(cwd)
        except BaseException:
            self.api.buffers.close(b)
            raise
        return s

    def _free_name(self) -> str:
        """``*terminal*``, else ``*terminal<n>*`` for the lowest free n."""
        taken = {b.name for b in self.api.buffers.all()} | {s.buffer.name for s in self.sessions.values()}
        n = 1
        while (name := NAME if n == 1 else f"*terminal<{n}>*") in taken:
            n += 1
        return name

    async def as_plugin[T](self, coro: Awaitable[T]) -> T:
        """Run ``coro`` as the Plugin's own code (owning what it creates)."""
        done: asyncio.Future[T] = asyncio.get_running_loop().create_future()

        async def body() -> None:
            try:
                done.set_result(await coro)
            except BaseException as e:  # noqa: BLE001 - handed to the caller
                if not done.done():
                    done.set_exception(e)
                if isinstance(e, asyncio.CancelledError):
                    raise

        self.api.spawn_task(body(), name="terminal start")
        return await done

    def closed(self, buffer: BufferId) -> None:
        s = self.sessions.pop(buffer, None)
        if s is not None:
            s.close()
        for owner, b in list(self.agent_terminals.items()):
            if b == buffer:
                del self.agent_terminals[owner]

    def agent_gone(self, owner: str) -> None:
        b = self.agent_terminals.pop(owner, None)
        s = self.sessions.get(b) if b is not None else None
        if s is not None:
            s.kill()

    # --- Views ---------------------------------------------------------------------------------------

    def sync(self, view: View) -> None:
        """A View in ``TERMINAL`` draws the Embed; one on an ended shell goes to copy mode."""
        s = self.sessions.get(view.buffer.id)
        if s is None or view.prompt or view.key_state != TERMINAL:
            return
        if s.state == "ended":
            s.enter_copy(view)
        elif view.embed is not s.embed:
            view.set_embed(s.embed)

    def decorate(self, view: View, first: int, last: int) -> Iterable[Decoration]:
        """A View decorator at ``TERMINAL_TYPE``: notices a View that needs
        ``sync`` (e.g. one switched from one terminal to another) and syncs
        it as the Plugin, outside the Frame being built."""
        s = self.sessions.get(view.buffer.id)
        if (s is not None and view.key_state == TERMINAL and view.embed is not s.embed
                and view.id not in self._syncing):
            self._syncing.add(view.id)

            async def later() -> None:
                self._syncing.discard(view.id)
                current = self.api.view(view.id)
                if current is not None:
                    self.sync(current)

            self.api.spawn_task(later(), name="terminal sync")
        return ()

    def default_host(self, view: View | None) -> HostId:
        return view.buffer.directory.host if view is not None else LOCAL

    async def default_cwd(self, host: HostId, view: View | None) -> PurePosixPath | None:
        """The Workspace root, else the Buffer's directory, else None (home).
        A Buffer without a Location still at its Host's root, where
        ``Buffers.create`` puts it by default, counts as having none."""
        if view is None:
            return None
        b = view.buffer
        if b.containing_workspace is not None and b.containing_workspace.root.host == host:
            return b.containing_workspace.root.path
        d = b.directory
        if d.host != host or (b.location is None and d.path == d.path.parent):
            return None
        return d.path

    def agent(self, source: str | None) -> str | None:
        """The label of the Agent Session ``source`` acts for, else None."""
        if source:
            for info in self.api.agent_sessions():
                if source == info.owner or source.startswith(info.owner + ":"):
                    return info.label
        return None
