"""The shells the Plugin runs in live terminals (``runtime/terminal.py``): what
to launch, per Host the login shell found there and the installed shell
integration, and what the Views showing them do.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator
from pathlib import PurePosixPath

from kelpye.interfaces.hosts.host import Host, HostError
from kelpye.interfaces.hosts.location import HostId, Location
from kelpye.interfaces.runtime.agent_sessions import AgentSessionInfo, SessionId
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.terminal import Launch, LiveTerminal, TerminalState, display
from kelpye.interfaces.text.buffer_type import HARNESS
from kelpye.interfaces.ui.console import Caret, Console
from kelpye.interfaces.ui.view import View
from kelpye.interfaces.ui.view_type import INPUT, LIVE_INPUT
from kelpye_core_plugins.evil.interfaces import NORMAL
from kelpye_core_plugins.terminal.implementations import copy_mode, shell
from kelpye_core_plugins.terminal.interfaces import SCROLLBACK_LINES, SHELL, SHELL_INTEGRATION
from kelpye_core_plugins.terminal.interfaces.environment import environment

log = logging.getLogger(__name__)

NAME = "*terminal*"


def shown_cwd(t: LiveTerminal) -> str:
    cwd = t.cwd or "?"
    home = str(t.home) if t.home is not None else None
    if home and home != "/" and (cwd == home or cwd.startswith(home + "/")):
        cwd = "~" + cwd[len(home):]
    return display(cwd, 1024)


def view_title(t: LiveTerminal) -> str:
    """``<host>:<cwd> · <who> — <program title>``. The program sets only
    the last part, so a long title can't push kelpye's out of view."""
    ours = f"{t.start.host}:{shown_cwd(t)} · {t.started_by or 'you'}"
    return f"{ours} — {t.title}" if t.title else ours


class Terminals(Console):
    def __init__(self, api: PluginApi) -> None:
        self.api = api
        self._logins: dict[HostId, shell.LoginShell] = {}
        self._installed: dict[HostId, PurePosixPath | None] = {}
        self._own: dict[SessionId, asyncio.Lock] = {}

    # --- what to launch ------------------------------------------------------------------------------

    async def _login(self, host: Host) -> shell.LoginShell:
        found = self._logins.get(host.id)
        if found is None:
            try:
                found = await shell.probe(host)
            except (OSError, HostError, ValueError):
                log.warning("couldn't ask %s for its login shell", host.id, exc_info=True)
                found = shell.LoginShell("/bin/sh", None)
            self._logins[host.id] = found
        return found

    async def _integration(self, host: Host) -> PurePosixPath | None:
        """The shell integration's directory on ``host``, written once per
        Host while the Plugin is loaded; None if it couldn't be."""
        if host.id not in self._installed:
            try:
                self._installed[host.id] = await shell.install(host)
            except (OSError, HostError, ValueError):
                log.warning("couldn't install shell integration on %s", host.id, exc_info=True)
                self._installed[host.id] = None
        return self._installed[host.id]

    async def _launch(self, start: Location) -> Launch:
        """The user's shell in ``start``, by the Settings there."""
        get = self.api.settings.get
        host = await self.api.host(start.host)
        configured = get(SHELL, start)
        kind = shell.shell_kind(configured) if configured else None
        login = await self._login(host) if not configured or kind == "zsh" else None
        if not configured and login is not None:
            kind = shell.shell_kind((login.path,))
        directory = await self._integration(host) if get(SHELL_INTEGRATION, start) and kind is not None else None
        argv, env, integrated = shell.wrapped(configured, login, environment(self.api, start), directory)
        return Launch(argv, start, env, get(SCROLLBACK_LINES, start), integrated)

    # --- terminals -----------------------------------------------------------------------------------

    def named(self, name: str) -> LiveTerminal:
        for t in self.api.terminals.all():
            if t.buffer.name == name:
                return t
        raise ValueError(f"no terminal named {name!r}")

    async def start(self, cwd: Location, size: tuple[int, int] | None = None, *, name: str | None = None,
                    root: Location | None = None, session: SessionId | None = None) -> LiveTerminal:
        """A new terminal running the shell in ``cwd``, named ``name`` (default: the next free ``*terminal<n>*``)."""
        launch = await self._launch(cwd)
        return await self.api.terminals.start(launch, name=name or self._free_name(), size=size, root=root,
                                              session=session)

    async def restart(self, t: LiveTerminal, cwd: PurePosixPath | None = None) -> None:
        """Start a new shell in an ended terminal, in ``cwd`` (None: the last directory
        the old one reported on its Host), its Views back from copy mode."""
        if cwd is None:
            cwd = PurePosixPath(t.cwd) if t.cwd and not t.elsewhere else t.start.path
        await t.restart(await self._launch(Location(t.start.host, cwd)))
        for v in self.views(t):
            if NORMAL in v.types:
                copy_mode.leave(t, v)

    def close_ended(self, t: LiveTerminal) -> bool:
        """Close a terminal whose shell exited, and say whether it did. One that was killed or
        lost, or that failed before anyone used it, stays to be read and restarted."""
        code = t.exit_code
        if t.buffer.type.is_a(HARNESS) or t.state is not TerminalState.ENDED or code is None or code < 0:
            return False
        if code != 0 and not t.used:
            return False
        self.api.buffers.close(t.buffer)
        return True

    def owned(self, session: AgentSessionInfo) -> LiveTerminal | None:
        """The Agent Session's own terminal, if it has a live one."""
        return next((t for t in self.api.terminals.all()
                     if t.session == session.id and not t.buffer.type.is_a(HARNESS) and t.state is not TerminalState.ENDED), None)

    async def own(self, session: AgentSessionInfo) -> LiveTerminal:
        """That one, started if need be."""
        async with self._own.setdefault(session.id, asyncio.Lock()):
            return self.owned(session) or await self.start(session.directory, session=session.id)

    def forget(self, session: SessionId) -> None:
        self._own.pop(session, None)

    def _free_name(self) -> str:
        """``*terminal*``, else ``*terminal<n>*`` for the lowest free n."""
        taken = {b.name for b in self.api.buffers.all()}
        n = 1
        while (name := NAME if n == 1 else f"*terminal<{n}>*") in taken:
            n += 1
        return name

    # --- Views ---------------------------------------------------------------------------------------

    def before_browse(self, view: View) -> None:
        copy_mode.prepare(self._shown(view), view)

    def before_type(self, view: View, at: Caret) -> None:
        copy_mode.check_live(self._shown(view))

    def _shown(self, view: View) -> LiveTerminal:
        t = self.api.terminals.get(view.buffer)
        if t is None:
            raise ValueError(f"{view.buffer.name} isn't a terminal")
        return t

    def views(self, t: LiveTerminal) -> Iterator[View]:
        for client in self.api.clients():
            for v in (*client.layout.views(), *client.layout.floats()):
                if v.buffer is t.buffer:
                    yield v

    def sync(self, view: View) -> None:
        """A View typing into an ended terminal goes to copy mode; one of a live
        terminal that a gone Plugin left with no ``INPUT`` type types again."""
        t = self.api.terminals.get(view.buffer)
        if t is None or view.prompt:
            return
        if t.state is TerminalState.ENDED:
            if LIVE_INPUT in view.types:
                copy_mode.enter(t, view)
        elif not any(v.is_a(INPUT) for v in view.types):
            view.enter(LIVE_INPUT)
