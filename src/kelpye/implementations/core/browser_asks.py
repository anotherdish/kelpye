"""Browser asks, core side: downloads and permission requests from a
Browser instance, answered by the user through the core's Prompt
(ui/client.py ``BrowserAsk``, ui/embed.py ``Browser``).

The rules protect the user from pages:

- Refused at once: an origin that isn't http or https, a permission
  outside ``BROWSER_PERMISSIONS``, more than ``MAX_ASKS_PER_INSTANCE`` or
  ``MAX_ASKS_PER_CLIENT`` waiting, or the same question refused or timed
  out within ``MUTE_SECONDS``.
- Asks wait in a per-Client queue, shown one at a time, and only while
  the asking instance's View is the Client's active View and no other
  prompt is active (``pump``, run from ``EmbedRegistry.sync`` before every
  Frame). Until then the Browser's address row counts them (``waiting``).
- The prompt offers "deny" first and accepts only ``ACCEPT_DELAY``
  seconds after it appears or changes. A command's own prompt preempts it;
  the ask goes back to the front of the queue.
- An ask is refused when ``BROWSER_ASK_SECONDS`` pass from its arrival,
  shown or not, and when its instance goes away.

The question is worded by the core from ``safe_origin`` and
``safe_file_name``; no other page text reaches it. Spans
(``browser.ask``) record only whether it was a download and the answer.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import time
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from kelpye.implementations.core.prompt import Preempted
from kelpye.implementations.textsafe import units
from kelpye.interfaces.ui import client as contract
from kelpye.interfaces.ui.client import BROWSER_PERMISSIONS, BrowserAnswer, BrowserAsk, BrowserAskKind
from kelpye.interfaces.ui.embed import EmbedId
from kelpye.interfaces.ui.prompt import Candidate, PromptCancelled
from kelpye.interfaces.ui.view import ViewId

if TYPE_CHECKING:
    from kelpye.implementations.core.clients import ClientState
    from kelpye.implementations.core.core import Core
    from kelpye.implementations.core.embeds import _Instance


MAX_ASKS_PER_INSTANCE = 2
MAX_ASKS_PER_CLIENT = 8
MUTE_SECONDS = 60.0
ACCEPT_DELAY = 1.0
MAX_ORIGIN_CHARS = 2048
FILE_NAME_CELLS = 80

_PHRASES = {
    "camera": "use your camera",
    "microphone": "use your microphone",
    "camera-and-microphone": "use your camera and microphone",
    "location": "know your location",
    "notifications": "show notifications",
    "clipboard-read": "read your clipboard",
    "screen-capture": "capture your screen",
}
assert set(_PHRASES) == BROWSER_PERMISSIONS

_HOST = re.compile(r"[a-z0-9_-]+(\.[a-z0-9_-]+)*\.?")
_DEFAULT_PORT = {"http": 80, "https": 443}


def safe_origin(origin: Any) -> str | None:
    """``scheme://host[:port]`` for an http or https origin, with the host
    in punycode and any userinfo, path, query or fragment dropped, or
    None if it isn't one.
    """
    if not isinstance(origin, str) or not origin or len(origin) > MAX_ORIGIN_CHARS:
        return None
    try:
        parts = urlsplit(origin.strip())
        scheme = parts.scheme.lower()
        host = parts.hostname
        port = parts.port
    except ValueError:
        return None
    if scheme not in _DEFAULT_PORT or not host:
        return None
    if ":" in host:
        try:
            shown = f"[{ipaddress.IPv6Address(host).compressed}]"
        except ValueError:
            return None
    else:
        try:
            shown = host.encode("idna").decode("ascii").lower()
        except UnicodeError:
            return None
        if not _HOST.fullmatch(shown):
            return None
    if port is not None and port != _DEFAULT_PORT[scheme]:
        shown += f":{port}"
    return f"{scheme}://{shown}"


def safe_file_name(name: Any, width: int = FILE_NAME_CELLS) -> str:
    """The last path component of ``name``, with whitespace collapsed and
    unsafe characters shown visibly, elided in the middle to ``width``
    cells keeping its end (and so its extension). ``(unnamed)`` if empty.
    """
    base = re.split(r"[/\\]", name)[-1] if isinstance(name, str) else ""
    base = " ".join(base.split())
    if not base or base in (".", ".."):
        return "(unnamed)"
    drawn = units(base, False)  # whitespace is collapsed, so no tabs
    tokens = [u.text for u in drawn]
    cells = [u.width for u in drawn]
    if sum(cells) <= width:
        return "".join(tokens)
    dot = base.rfind(".")
    keep_end = min(max(len(base) - dot, 8) if dot > 0 else 8, width // 2)
    tail, used = [], 0
    for t, c in zip(reversed(tokens), reversed(cells)):
        if len(tail) >= keep_end or used + c > width // 2:
            break
        tail.append(t)
        used += c
    head, room = [], width - 1 - used
    for t, c in zip(tokens, cells):
        if c > room:
            break
        head.append(t)
        room -= c
    return "".join(head) + "…" + "".join(reversed(tail))


@dataclass(eq=False)
class _Ask:
    client: ClientState
    inst: _Instance
    request: int
    download: bool
    key: tuple[Any, ...]
    label: str
    timer: asyncio.TimerHandle | None = None
    shown: asyncio.Task[Any] | None = None


@dataclass(eq=False)
class _ClientAsks:
    queue: deque[_Ask] = field(default_factory=deque)
    muted: dict[tuple[Any, ...], float] = field(default_factory=dict)


class BrowserAsks:
    def __init__(self, core: Core) -> None:
        self.core = core
        self._clients: dict[str, _ClientAsks] = {}

    def _state(self, client: ClientState) -> _ClientAsks:
        state = self._clients.get(client.id)
        if state is None:
            state = self._clients[client.id] = _ClientAsks()
        return state

    def ask(self, client: ClientState, inst: _Instance, report: BrowserAsk) -> None:
        """A checked instance's ``BrowserAsk``: refuse it at once, or queue it."""
        from kelpye.implementations.core.embeds import BrowserEmbedImpl

        request = report.request
        if not isinstance(request, int) or isinstance(request, bool) or request < 0:
            return
        state = self._state(client)
        if any(a.inst is inst and a.request == request for a in state.queue):
            return  # already waiting
        label = self._label(report) if isinstance(inst.embed, BrowserEmbedImpl) else None
        key = (inst.embed.id, inst.view.id, report.kind, report.origin, report.detail)
        now = time.monotonic()
        state.muted = {k: t for k, t in state.muted.items() if t > now}
        if (label is None or key in state.muted or len(state.queue) >= MAX_ASKS_PER_CLIENT
                or sum(a.inst is inst for a in state.queue) >= MAX_ASKS_PER_INSTANCE):
            client.output(BrowserAnswer(request, False))
            return
        ask = _Ask(client, inst, request, report.kind is BrowserAskKind.DOWNLOAD, key, label)
        ask.timer = asyncio.get_running_loop().call_later(contract.BROWSER_ASK_SECONDS, self._expire, ask)
        state.queue.append(ask)
        self.core.invalidate()

    @staticmethod
    def _label(report: BrowserAsk) -> str | None:
        origin = safe_origin(report.origin)
        if origin is None:
            return None
        if report.kind is BrowserAskKind.DOWNLOAD:
            return f"{origin} wants to download {safe_file_name(report.detail)}. "
        if report.kind is BrowserAskKind.PERMISSION and report.detail in BROWSER_PERMISSIONS:
            return f"{origin} wants to {_PHRASES[report.detail]}. "
        return None

    def waiting(self, embed: EmbedId, view: ViewId) -> int:
        """Asks from this instance not being shown (for the address row)."""
        return sum(1 for s in self._clients.values() for a in s.queue
                   if a.shown is None and a.inst.embed.id == embed and a.inst.view.id == view)

    def pump(self, client: ClientState) -> None:
        """Show the oldest ask whose View is active, if the prompt is free."""
        state = self._clients.get(client.id)
        if state is None or not state.queue or client.closed:
            return
        if any(a.shown is not None for a in state.queue) or not client.prompt.free or client.parked:
            return
        active = client.layout.active
        for ask in state.queue:
            if ask.inst.view is active and not ask.inst.gone:
                ask.shown = self.core.spawn_detached(self._show(ask), name=f"browser ask of {client.id}")
                return

    async def _show(self, ask: _Ask) -> None:
        with self.core.tracer.span("browser.ask", owner="core", **{"kelpye.client": str(ask.client.id)}) as span:
            span.set("download", ask.download)
            try:
                allow = await ask.client.prompt.ask_yielding(
                    ask.label, [Candidate("deny", False), Candidate("allow", True)], accept_delay=ACCEPT_DELAY)
            except Preempted:
                ask.shown = None  # back to waiting, still first in the queue
                self.core.invalidate()
                return
            except (PromptCancelled, RuntimeError):
                allow = False
            span.set("allow", allow is True)
            self._answer(ask, allow is True)

    def _remove(self, ask: _Ask) -> bool:
        state = self._clients.get(ask.client.id)
        if state is None or ask not in state.queue:
            return False
        state.queue.remove(ask)
        if ask.timer is not None:
            ask.timer.cancel()
        if ask.shown is not None and ask.shown is not asyncio.current_task():
            ask.shown.cancel()
        self.core.invalidate()
        return True

    def _answer(self, ask: _Ask, allow: bool) -> None:
        if not self._remove(ask):
            return
        if not allow:
            self._state(ask.client).muted[ask.key] = time.monotonic() + MUTE_SECONDS
        ask.client.output(BrowserAnswer(ask.request, allow))

    def _expire(self, ask: _Ask) -> None:
        self._answer(ask, False)

    def instance_gone(self, inst: _Instance) -> None:
        state = self._clients.get(inst.client.id)
        if state is None:
            return
        for ask in [a for a in state.queue if a.inst is inst]:
            if self._remove(ask):
                ask.client.output(BrowserAnswer(ask.request, False))

    def detached(self, client: ClientState) -> None:
        state = self._clients.pop(client.id, None)
        if state is not None:
            for ask in list(state.queue):
                if ask.timer is not None:
                    ask.timer.cancel()
                if ask.shown is not None:
                    ask.shown.cancel()
