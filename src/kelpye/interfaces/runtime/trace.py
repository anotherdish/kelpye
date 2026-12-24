"""Spans: optional timing of the work behind each input, for profiling and
provenance. Recording is off by default; while it is off, a span
costs one check and records nothing.

The core opens a span wherever it runs someone's code, so every command
run, middleware, Event callback, view decorator, code-only Setting and
Extension attach is timed and attributed to its owner without the owner
doing anything. A Plugin adds a span only around its own expensive work,
such as one language-server request (``Registrar.span``).

Events stay the provenance record (who caused what, always on). Spans add
cost to it and join it by ``EventId``: an Event's delivery is a span whose
parent is the span that published it, so the span tree follows the Causes.

Spans hold names, owners, ids, counts and durations, never content: no
Buffer text, keys, paths, command arguments or process arguments. A name
is recorded as a ``Label``, which can't hold prose, a path or a URL. Nothing
is recorded while a secret Prompt is active on any Client, since even key
timing can give a password away.

Core span names, each owned by the owner whose code ran (``"core"`` for the
core's own work):

- ``input``: the root of one Client input, from dispatch to the Frame sent.
- ``key.dispatch``: one key or text input through the keyboard, with the
  layer that decided it and what it did (never the key itself);
  ``key.feed``, owned by the feeding actor; ``transient.end``, owned by
  the Transient Keymap's owner, around its ``on_end``.
- ``command``, ``middleware``, ``prompt.wait`` (time spent waiting for the
  user, so it never counts as a command's cost).
- ``event.deliver``: one per Subscription an Event is delivered to.
- ``frame.build``, with ``view.decorate``, ``frame.mode-line``,
  ``frame.view-title`` and ``frame.layout`` under it.
- ``extension.attach``, ``plugin.activate``, ``save.transform``,
  ``prompt.rank``, ``indent``, ``embed.handle``.
- ``activity.begin`` and ``activity.end``, owned by the run's owner, with
  the Activity's name as the ``activity`` Label.
- ``engine.<seam>.<method>``, e.g. ``engine.storage.apply``, and
  ``host.<op>``, e.g. ``host.read``.
- ``client.send``.
- ``native.<engine>.<op>``, e.g. ``native.rope.apply``: work inside the
  Rust engines, owned by ``"core"``, under the Python span that called in
  (``engine.storage.apply``), with numbers, flags and Labels
  (native/src/interfaces/trace.rs ``LABEL_FIELDS``), such as the
  ``grammar`` of ``native.grammar.load``.
- On the socket (ui/client.py ``serve``): ``wire.handshake``, from
  accepting a connection to ``Welcome``; ``wire.connection``, an attached
  Client's whole connection; and ``wire.decode`` and ``wire.encode`` for
  each message, with its size in ``bytes``.

A Service call is a plain call that runs as its caller, so it gets no span
of its own and is timed inside the caller's.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import NewType, Protocol, final

from kelpye.interfaces.runtime.events import EventId

LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,47}")
"""What a ``Label`` may be: no spaces, slashes, colons or ``@``, so no prose,
path, URL or address fits, and short enough that little else does. The same
rule as ``is_label`` in native/src/interfaces/trace.rs."""


@final
class Label(str):
    """A short name recorded on a span, such as a theme's or a Grammar's.

    The only text a Plugin may record: ``Span.set`` refuses a plain ``str``,
    so text reaches a span only through a deliberate ``Label(...)``. Raises
    ValueError unless the text matches ``LABEL``; it is never truncated.
    Use ``Label.parse`` for a name the user chose, which may not fit.
    """

    __slots__ = ()

    def __new__(cls, value: str) -> Label:
        if not isinstance(value, str) or not LABEL.fullmatch(value):
            raise ValueError(f"not a span label (expected {LABEL.pattern}): {value!r:.40}")
        return super().__new__(cls, value)

    @classmethod
    def parse(cls, value: str) -> Label | None:
        """``Label(value)``, or None when it doesn't fit."""
        return cls(value) if isinstance(value, str) and LABEL.fullmatch(value) else None


type SpanValue = int | float | bool | Label
"""What a Plugin may record: numbers, flags and Labels."""

SpanId = NewType("SpanId", int)

CORE_TEXT_ATTRS = frozenset(
    {
        "kelpye.client",  # ClientId
        "kelpye.input.kind",  # "key", "text", "mouse", "resize", "focus", "close", "visit" or "submit"
        "kelpye.command",  # a Command name
        "kelpye.agent.permission",  # an Agent Permission's name (runtime/agent_permissions.py)
        "kelpye.agent.policy",  # "allow", "prompt" or "deny"
        "kelpye.agent.key",  # the agent.permissions key that decided it
        "kelpye.agent.file",  # the config file that set that key
        "kelpye.agent.answer",  # "no", "once", "session", "held" or "none"
        "kelpye.agent.outcome",  # a launch's or bind's outcome: "launched", "bound" or why it was refused
        "kelpye.event.type",  # an Event class's qualified name
        "kelpye.host",  # a HostId
        "kelpye.message",  # a wire message's type name, e.g. "Frame"
        "kelpye.key.layer",  # which layer decided a key: "transient", "state", "keymap", "default", ...
        "kelpye.key.result",  # what it did: "run", "prefix", "unbound", "consumed" or "dropped"
        "kelpye.key.owner",  # the owner name of the binding that matched
        "kelpye.key.scope",  # the binding's Scope kind
        "kelpye.key.state",  # the binding's Key State name
        "kelpye.key.reason",  # why a Transient Keymap ended (keymap.EndReason)
        "kelpye.key.group",  # the name of the group a key crossed into
        "kelpye.reload.asked_by",  # the owner name that ran config-reload
        "kelpye.reload.approved_by",  # who allowed an Agent Session's config-reload
        "kelpye.visit.placement",  # a Visit's visit.placement value (ui/visit.py)
    }
)
"""The only attribute keys whose values may be ``str``. Each holds a name
the core already knows (an id, a Command name, a class name), never content.
Only the core sets them; every other attribute value is a ``SpanValue``.
"""


class Span(Protocol):
    @property
    def recording(self) -> bool:
        """False when profiling is off. Skip work done only to fill attributes."""
        ...

    def set(self, key: str, value: SpanValue) -> None:
        """Record a number, flag or ``Label`` on this span.

        Raises ValueError if ``key`` starts with ``kelpye.`` or isn't
        ``[a-z0-9_.]+``, and TypeError if ``value`` isn't an int, float,
        bool or ``Label`` (a plain ``str`` included). Both are checked even
        when not recording, so a mistake shows up without profiling turned
        on. A Label is recorded as a plain ``str``.
        """
        ...


@dataclass(frozen=True, slots=True)
class SpanRecord:
    """One finished span.

    - ``owner`` is the owner whose code ran, including a sub-owner from
      ``Registrar.child``, or ``"core"``.
    - ``event`` is the Event being delivered, or the ``CommandInvoked`` of
      a command run, so ``EventLog.get(event)`` gives its Cause and source.
    - ``start_ns`` is monotonic and only comparable within one process.
    - ``attrs``: a ``str`` value is under a key in ``CORE_TEXT_ATTRS``, or
      matches ``LABEL``.
    - ``failed`` is True when the work raised.
    """

    id: SpanId
    parent: SpanId | None
    name: str
    owner: str
    start_ns: int
    duration_ns: int
    event: EventId | None = None
    attrs: tuple[tuple[str, int | float | bool | str], ...] = ()
    failed: bool = False


@dataclass(frozen=True, slots=True)
class Cost:
    """Every recorded span with this ``(name, owner)``, summed."""

    name: str
    owner: str
    count: int
    total_ns: int
    max_ns: int


class Profile(Protocol):
    """Recording control and the questions asked of what was recorded.
    Starting and stopping from a key or an agent goes through the
    ``profile-start`` and ``profile-stop`` Commands, so an Agent Session's
    use is checked as their Agent Permissions.
    """

    @property
    def recording(self) -> bool: ...

    def start(self) -> None:
        """Clear what was recorded and begin recording into a ring buffer
        of ``profile.max_spans`` records. Starting while recording does nothing.
        """
        ...

    def stop(self) -> None:
        """Stop recording. What was recorded stays readable until the next ``start``."""
        ...

    def costs(self) -> Sequence[Cost]:
        """Largest ``total_ns`` first: the answer to "what was slow"."""
        ...

    def turns(self, limit: int = 50) -> Sequence[SpanRecord]:
        """Root spans, slowest first: one per Client input, or one per task
        step that started outside any input.
        """
        ...

    def tree(self, root: SpanId) -> Sequence[SpanRecord]:
        """``root`` and its descendants in start order. Empty once ``root`` is evicted."""
        ...

    def for_event(self, id: EventId) -> Sequence[SpanRecord]:
        """Spans whose ``event`` is ``id``: the deliveries of that Event, or
        the command run it started. This is the join from the event log to cost.
        """
        ...
