"""Visits (``ui/visit.py``): files opened in a Client from outside it, and
the waits that ``kelpye --wait`` and ``Hello.wait`` block on.

A wait binds ``visit.keys`` at each waited Buffer's Scope under its own
sub-owner of ``core``, so the keys show up, with their owner, wherever
bindings are described, and closing that owner unbinds them and drops its
subscriptions.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from kelpye.implementations.core.registrar import RegistrarImpl
from kelpye.interfaces import core_settings
from kelpye.interfaces.commands import files_visit
from kelpye.interfaces.config.scope import GLOBAL
from kelpye.interfaces.runtime.events import BufferClosed, EventRecord, ViewClosed
from kelpye.interfaces.text.buffer import Buffer, BufferId
from kelpye.interfaces.ui.agent import Peer
from kelpye.interfaces.ui.client import ClientId
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.notification import Level
from kelpye.interfaces.ui.view import ViewId
from kelpye.interfaces.ui.visit import Visit

if TYPE_CHECKING:
    from kelpye.implementations.core.buffer import BufferImpl
    from kelpye.implementations.core.clients import ClientState
    from kelpye.implementations.core.core import Core
    from kelpye.implementations.core.view import ViewImpl

log = logging.getLogger("kelpye.visits")

MAX_ORIGIN = 200


class Wait:
    """Waiting for ``buffers`` of one Visit in ``client``. ``view`` is the
    View the Visit opened, if it opened one. ``result`` resolves once.
    """

    def __init__(self, visits: Visits, client: ClientState, buffers: Sequence[BufferImpl],
                 view: ViewImpl | None) -> None:
        core = visits.core
        self._visits = visits
        self._client = client
        self._view = view
        self.pending: dict[BufferId, BufferImpl] = {b.id: b for b in buffers if not b.closed}
        self._ok = True
        self.result: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._owner = core.owner.instance("core:visit-wait")
        named = core.settings.get(core_settings.VISIT_KEYS)  # a config file's text
        keys = {chord: spec.command for chord, name in named.items() if (spec := core.commands.get(name)) is not None}
        for b in self.pending.values():
            keymap = RegistrarImpl(core, self._owner, b.scope).keymap
            for chord, command in keys.items():
                keymap.bind(KeyBind(chord, command))
        registrar = RegistrarImpl(core, self._owner, GLOBAL)
        registrar.subscribe(BufferClosed, self._buffer_closed)
        registrar.subscribe(ViewClosed, self._view_closed)
        if not self.pending:
            self._end(False)
            return
        hint = ", ".join(f"{k} {c.name}" for k, c in keys.items())
        client.notify(f"A Visit waits for this file (kelpye --wait): {hint}")
        if unknown := sorted(set(named.values()) - {c.name for c in keys.values()}):
            client.notify(f"visit.keys names no Command: {', '.join(unknown)}", Level.WARNING)

    def finish(self, buffer: Buffer, ok: bool) -> None:
        """``buffer`` is finished (ok) or aborted. Shows the next waiting
        Buffer in the Visit's View, or ends the wait after the last."""
        if self.pending.pop(buffer.id, None) is None:
            return
        self._ok = self._ok and ok
        if not self.pending:
            self._end(self._ok)
            return
        view = self._view
        if view is not None and not view.closed and view.buffer is buffer:
            with contextlib.suppress(ValueError):
                view.show(next(iter(self.pending.values())))

    def close(self) -> None:
        """Stop waiting, leaving the Buffers open."""
        self.pending.clear()
        self._end(False, close_view=False)

    def _end(self, ok: bool, *, close_view: bool = True) -> None:
        if self.result.done():
            return
        self.result.set_result(ok)
        self._visits.ended(self)
        self._owner.close()
        view = self._view
        if close_view and view is not None and not view.closed and view.client.layout.contains(view):
            with contextlib.suppress(ValueError):  # the last focusable View stays
                view.client.layout.close(view)

    def _buffer_closed(self, r: EventRecord[BufferClosed]) -> None:
        b = self.pending.get(r.event.buffer)
        if b is not None:
            self.finish(b, True)

    def _view_closed(self, r: EventRecord[ViewClosed]) -> None:
        if self._view is not None and r.event.view == self._view.id:
            self.pending.clear()
            self._end(self._ok, close_view=False)

    def detached(self, client: ClientState) -> None:
        if client is self._client:
            self.pending.clear()
            self._end(False, close_view=False)


class VisitingImpl:
    """Implements ``visit.Visiting``."""

    def __init__(self, client: ClientId | None, wait: Wait | None) -> None:
        self._client = client
        self._wait = wait

    @property
    def client(self) -> ClientId | None:
        return self._client

    async def wait(self) -> bool:
        if self._wait is None:
            raise ValueError("this Visit doesn't wait")
        return await asyncio.shield(self._wait.result)

    async def close(self) -> None:
        if self._wait is not None:
            self._wait.close()


class Visits:
    def __init__(self, core: Core) -> None:
        self.core = core
        self._waits: list[Wait] = []

    async def visit(self, request: Visit, peer: Peer | None) -> VisitingImpl:
        core = self.core
        client, anchor, terminal = self._target(request.terminal)
        attrs: dict[str, Any] = {"files": len(request.files), "wait": request.wait, "terminal_found": terminal is not None,
                                 "peer_pid": peer.pid if peer is not None else 0}
        if client is None or anchor is None:
            with core.tracer.span("visit", owner="core", **attrs):
                return VisitingImpl(None, None)
        placement = core.settings.get(core_settings.VISIT_PLACEMENT, anchor)
        attrs |= {"kelpye.client": str(client.id), "kelpye.visit.placement": placement}
        with core.tracer.span("visit", owner="core", **attrs):
            args: dict[str, Any] = {"paths": list(request.files), "cwd": request.cwd, "placement": placement,
                                    "origin": _origin(terminal, peer)}
            outcome = await client.context.submit(files_visit.with_args(**args), view=anchor)
            opened = await outcome
            wait = self.wait(client, opened) if request.wait else None
            return VisitingImpl(client.id, wait)

    def _target(self, hint: str | None) -> tuple[ClientState | None, ViewImpl | None, BufferImpl | None]:
        """The Client and View a Visit opens beside, and the terminal Buffer if ``hint`` named one."""
        clients = self.core.clients
        terminal = self.core.buffers.get(BufferId(hint)) if hint else None
        if terminal is not None:
            for client in clients.all():  # most recently active first
                showing = [v for v in client.layout.views() if v.buffer is terminal and not v.closed]
                if showing:
                    return client, max(showing, key=lambda v: v.focused_at), terminal
        client = clients.active()
        if client is None:
            return None, None, terminal
        return client, client.layout.recent_view(), terminal

    def wait(self, client: ClientState, opened: Any) -> Wait:
        """Start waiting for what ``files-visit`` returned (``opened``)."""
        buffers = [b for id in opened.get("buffers", ()) if (b := self.core.buffers.get(BufferId(id))) is not None]
        view_id = opened.get("view")
        view = self.core.clients.view(ViewId(view_id)) if view_id else None
        wait = Wait(self, client, buffers, view)
        if not wait.result.done():
            self._waits.append(wait)
        return wait

    def ended(self, wait: Wait) -> None:
        if wait in self._waits:
            self._waits.remove(wait)

    def waiting(self, buffer: Buffer) -> bool:
        return any(buffer.id in w.pending for w in self._waits)

    def finish(self, buffer: Buffer, ok: bool) -> None:
        for w in list(self._waits):
            w.finish(buffer, ok)

    def detached(self, client: ClientState) -> None:
        for w in list(self._waits):
            w.detached(client)

    def close(self) -> None:
        for w in list(self._waits):
            w.close()


def _origin(terminal: BufferImpl | None, peer: Peer | None) -> str:
    """Where a Visit came from, for ``files-visit``' args: e.g.
    ``terminal *terminal<2>*, git (pid 4121)``."""
    parts = []
    if terminal is not None:
        parts.append(f"terminal {terminal.name}")
    if peer is not None:
        program = os.path.basename(peer.parent_command[0]) if peer.parent_command else ""
        parts.append(f"{program} (pid {peer.pid})" if program else f"pid {peer.pid}")
    return ", ".join(parts)[:MAX_ORIGIN]
