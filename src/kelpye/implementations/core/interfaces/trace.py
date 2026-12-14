"""The one place spans are opened. Implementations of every other core seam
call it; what spans mean is documented in ``kelpye.interfaces.runtime.trace``.

Recording uses the OpenTelemetry SDK, imported the first time recording
starts (ADR 0012). Nothing outside this seam imports OpenTelemetry.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from typing import Any, Protocol

from kelpye.interfaces.runtime.events import EventId
from kelpye.interfaces.runtime.trace import Profile, Span, SpanValue


class CoreSpan(Span, Protocol):
    def set_core(self, key: str, value: SpanValue | str) -> None:
        """Set an attribute after the span opened, under the rules of ``span``'s ``attrs``."""
        ...


class Tracer(Profile, Protocol):
    def span(
        self,
        name: str,
        *,
        owner: str | None = None,
        event: EventId | None = None,
        **attrs: SpanValue | str,
    ) -> AbstractContextManager[CoreSpan]:
        """Open a span under the current one. ``owner`` defaults to the
        running owner. A ``str`` attribute is allowed only under a key in
        ``CORE_TEXT_ATTRS`` (ValueError otherwise).

        While not recording, this returns one shared no-op context manager
        and allocates nothing. Hot paths may check ``recording`` first.
        """
        ...

    def context(self) -> object | None:
        """The current span's context, or None if not recording. The event
        bus keeps it with each queued Event and passes it to ``resume`` when
        delivering, which parents each delivery span on its publisher.
        """
        ...

    def resume(self, ctx: object | None) -> AbstractContextManager[None]:
        """Make ``ctx`` the current span context for the enclosed code. None does nothing."""
        ...

    def add_processor(self, processor: Any) -> None:
        """Attach an OpenTelemetry ``SpanProcessor``, e.g. a
        ``SimpleSpanProcessor`` around an OTLP exporter. Each exported span
        carries ``kelpye.owner``, ``kelpye.span_id`` and, when set, ``kelpye.event``.

        Reachable only from ``init.py``, through ``UserApi.core``: sending
        spans out of the process is the user's decision, never a Plugin's.
        """
        ...
