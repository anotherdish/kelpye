"""Notifications about linked harnesses: one that needs the user while they are
elsewhere, until they go to it, and one that finished where they couldn't see it.

A live notification is found by its key, so one from before a Reload is still
cleared, and not repeated."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from kelpye.interfaces.runtime.agent import AgentDetached, HarnessStateChanged
from kelpye.interfaces.runtime.agent_sessions import HarnessState, SessionId
from kelpye.interfaces.runtime.command import ClientContext
from kelpye.interfaces.runtime.events import EventRecord, ViewFocused, WindowFocusChanged
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.ui.notification import Ack, Level, Notification
from kelpye_core_plugins.assistant.interfaces import NOTIFY

SETTLE_SECONDS = 1.0
"""How long a state must last to be worth telling: agents pass through some."""


class Notices:
    def __init__(self, api: PluginApi) -> None:
        self.api = api
        self._settling: dict[SessionId, tuple[HarnessState | None, float]] = {}  # what to tell, and when
        api.subscribe(HarnessStateChanged, self._changed)
        api.subscribe(AgentDetached, lambda r: self._clear(r.event.session))
        api.subscribe(ViewFocused, self._looked)
        api.subscribe(WindowFocusChanged, self._looked)
        for s in api.agent_sessions.live():  # what a Reload missed
            waiting = [n for n in self._told(s.id) if n.ack is Ack.MANUAL]
            if s.state is not HarnessState.NEEDS_YOU:
                for n in waiting:
                    api.notifications.acknowledge(n.id)
            elif not waiting:
                self._settle(s.id, s.state)

    def _changed(self, record: EventRecord[HarnessStateChanged]) -> None:
        e = record.event
        if e.state is not HarnessState.NEEDS_YOU:
            self._clear(e.session)
        finished = e.state is HarnessState.IDLE and e.previous is not None
        self._settle(e.session, e.state if finished or e.state is HarnessState.NEEDS_YOU else None)

    def _settle(self, id: SessionId, state: HarnessState | None) -> None:
        """Tell of ``state`` once it has lasted; None is nothing to tell. One
        task a session, however often its state changes."""
        waiting = id in self._settling
        if waiting or state is not None:
            self._settling[id] = (state, time.monotonic() + SETTLE_SECONDS)
        if state is not None and not waiting:
            self.api.spawn_task(self._tell(id), name="assistant notice")

    async def _tell(self, id: SessionId) -> None:
        while (left := self._settling[id][1] - time.monotonic()) > 0:
            await asyncio.sleep(left)
        state, _ = self._settling.pop(id)
        if state is None or not self.api.settings.get(NOTIFY):
            return
        sessions = self.api.agent_sessions
        info, terminal = sessions.get(id), sessions.terminal(id)
        if info is None or terminal is None or info.state is not state:
            return
        if state is HarnessState.NEEDS_YOU:
            if not self._at(terminal.buffer):
                self.api.notifications.notify(f"{info.label} needs you", Level.WARNING, key=_key(id), ack=Ack.MANUAL)
        elif not self._in_sight(terminal.buffer):
            self.api.notifications.notify(f"{info.label} finished", Level.INFO, key=_key(id), ack=Ack.TIMED)

    def _looked(self, record: EventRecord[Any]) -> None:
        for s in self.api.agent_sessions.live():
            terminal = self.api.agent_sessions.terminal(s.id)
            if terminal is not None and self._at(terminal.buffer):
                self._clear(s.id)

    def _told(self, id: SessionId) -> list[Notification]:
        return [n for n in self.api.notifications.history(live=True) if n.key == _key(id)]

    def _clear(self, id: SessionId) -> None:
        for n in self._told(id):
            self.api.notifications.acknowledge(n.id)

    # The user is at the Client they used last: one left open elsewhere may not say its window lost the focus.

    def _at(self, buffer: Buffer) -> bool:
        """Whether the user is in ``buffer``: its View has the focus in a focused window."""
        c = self.api.active_client()
        return c is not None and c.window_focused and c.layout.active.buffer is buffer

    def _in_sight(self, buffer: Buffer) -> bool:
        c = self.api.active_client()
        return c is not None and c.window_focused and _drawn(c, buffer)


def _drawn(client: ClientContext, buffer: Buffer) -> bool:
    frame = client.frame
    shown = {v.view for v in (*frame.views, *frame.floats)} if frame is not None else set()
    return any(v.id in shown and v.buffer is buffer for v in (*client.layout.views(), *client.layout.floats()))


def _key(id: SessionId) -> str:
    return f"harness {id}"


__all__ = ["Notices"]
