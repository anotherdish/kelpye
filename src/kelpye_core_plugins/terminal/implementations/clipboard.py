"""What programs may do with the clipboard: ``terminal.clipboard_write`` and
``terminal.clipboard_read``, read where the shell started. A question names the
Host, and only the user's own typing answers it."""

from __future__ import annotations

import time
from weakref import WeakKeyDictionary, WeakSet

from kelpye.interfaces.runtime.command import ClientContext
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.terminal import LiveTerminal, TerminalClipboard
from kelpye.interfaces.ui.prompt import USER, Candidate
from kelpye_core_plugins.terminal.interfaces import CLIPBOARD_READ, CLIPBOARD_WRITE, Permission

AGENT_READ_CLIPBOARD = "agent-read-clipboard"
"""The Agent Permission that caps clipboard reads in a terminal an agent drove."""
QUIET_SECONDS = 10.0  # after a refused ask, the terminal's next asks are refused unasked

_STRICTNESS: dict[Permission, int] = {"allow": 0, "prompt": 1, "deny": 2}


class Clipboard(TerminalClipboard):
    def __init__(self, api: PluginApi) -> None:
        self._api = api
        self._asking: WeakSet[LiveTerminal] = WeakSet()
        self._quiet_until: WeakKeyDictionary[LiveTerminal, float] = WeakKeyDictionary()

    async def write(self, terminal: LiveTerminal, text: str) -> None:
        rule = self._api.settings.get(CLIPBOARD_WRITE, terminal.start)
        client = self._api.active_client()
        if client is not None and await self._allowed(
                rule, client, terminal, f"A program in {terminal.buffer.name} on {terminal.start.host} wants to set "
                                        f"the clipboard ({len(text)} characters). Allow? "):
            client.set_clipboard(text)

    async def read(self, terminal: LiveTerminal) -> str | None:
        rule, driven = self._api.settings.get(CLIPBOARD_READ, terminal.start), ""
        if terminal.agents:  # what an agent ran could hand the clipboard to it: no more than it may read itself
            rule = max(rule, self._api.agent_permissions.decide(AGENT_READ_CLIPBOARD).policy, key=_STRICTNESS.__getitem__)
            driven = f" (a terminal {', '.join(sorted(terminal.agents))} typed into)"
        client = self._api.active_client()
        if client is not None and await self._allowed(
                rule, client, terminal, f"A program in {terminal.buffer.name}{driven} on {terminal.start.host} asks "
                                        "to read the clipboard. Allow? "):
            return await client.read_clipboard()
        return None

    async def _allowed(self, rule: Permission, client: ClientContext, t: LiveTerminal, label: str) -> bool:
        """The rule's answer, or the user's. The program chooses when the question
        appears, perhaps as the user presses RET or types "y" for it, so "no" is
        selected first and "allow" must be chosen. One question per terminal at a
        time; asks meanwhile are refused."""
        if rule != "prompt":
            return rule == "allow"
        if t in self._asking or time.monotonic() < self._quiet_until.get(t, 0.0):
            return False
        self._asking.add(t)
        try:
            ok = await client.prompt.choose(
                label, [Candidate("no", False), Candidate("allow", True)], answerer=USER) is True
        except Exception:  # noqa: BLE001 - cancelled, or another prompt is open: refused
            ok = False
        finally:
            self._asking.discard(t)
        if not ok:
            self._quiet_until[t] = time.monotonic() + QUIET_SECONDS  # a refused program can't ask again at once
        return ok
