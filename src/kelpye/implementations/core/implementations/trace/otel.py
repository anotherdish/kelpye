"""The Tracer, recording through the OpenTelemetry SDK.

OpenTelemetry is imported the first time recording starts or a processor is
added. Each kelpye span is one SDK span on a private ``TracerProvider``: the SDK
carries the parent context (through ``contextvars``, so into tasks) and feeds
any processors ``init.py`` attached, and each finished span becomes a
``SpanRecord`` in a ring buffer. Span ids are sequential, so the
``kelpye.span_id`` of an exported span is its SDK span id.

While recording, the native engines' spans (``native.py``) are drained into
the same provider when a root span closes, on ``stop`` and before every
Profile question.
"""

from __future__ import annotations

import re
import time
from collections import defaultdict, deque
from collections.abc import Callable, Generator, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from functools import lru_cache
from itertools import count
from typing import TYPE_CHECKING, Any, Self

from kelpye.implementations.core.implementations.trace import native
from kelpye.interfaces.runtime.events import EventId
from kelpye.interfaces.runtime.trace import (
    CORE_TEXT_ATTRS,
    LABEL,
    Cost,
    Label,
    SpanId,
    SpanRecord,
    SpanValue,
)

if TYPE_CHECKING:
    from opentelemetry.sdk.trace import ReadableSpan, TracerProvider

_NAME = re.compile(r"[a-z0-9._-]{1,64}")
_KEY = re.compile(r"[a-z0-9_.]+")
_OWNER, _SPAN_ID, _EVENT = "kelpye.owner", "kelpye.span_id", "kelpye.event"
_RESERVED = frozenset({_OWNER, _SPAN_ID, _EVENT})
_NULL = nullcontext()


@lru_cache(maxsize=4096)
def _check_name(name: str) -> None:
    if not _NAME.fullmatch(name):
        raise ValueError(f"bad span name {name!r}: expected [a-z0-9._-], at most 64 characters")


@lru_cache(maxsize=4096)
def _check_key(key: str) -> None:
    if not _KEY.fullmatch(key):
        raise ValueError(f"bad span attribute key {key!r}: expected [a-z0-9_.]")


def _check_value(key: str, value: object) -> None:
    if isinstance(value, Label):
        # Checked again: str.__new__(Label, ...) skips Label's own check.
        if not LABEL.fullmatch(value):
            raise ValueError(f"span attribute {key!r} isn't a valid Label")
    elif not isinstance(value, int | float):  # bool is an int
        raise TypeError(
            f"span attribute {key!r} must be an int, float, bool or Label, not {type(value).__name__}"
        )


def _plain(value: SpanValue | str) -> int | float | bool | str:
    """A Label as a plain str, so exporters and the Profile never see the subclass."""
    return str(value) if isinstance(value, str) else value


def check_attr(key: str, value: object) -> None:
    """The rule for an attribute a Plugin sets (``Span.set``, ``Registrar.span``)."""
    _check_key(key)
    if key.startswith("kelpye."):
        raise ValueError(f"span attribute keys starting with 'kelpye.' are the core's: {key!r}")
    _check_value(key, value)


def _check_core_attr(key: str, value: object) -> None:
    _check_key(key)
    if key in _RESERVED:
        raise ValueError(f"span attribute {key!r} is set by the tracer")
    if isinstance(value, str) and not isinstance(value, Label):
        if key not in CORE_TEXT_ATTRS:
            raise ValueError(f"span attribute {key!r} can't hold text")
    else:
        _check_value(key, value)


class _NoopSpan:
    """The one span handed out while not recording."""

    recording = False

    def set(self, key: str, value: SpanValue) -> None:
        check_attr(key, value)

    def set_core(self, key: str, value: SpanValue | str) -> None:
        _check_core_attr(key, value)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


_NOOP = _NoopSpan()


class _LiveSpan:
    __slots__ = ("_span",)
    recording = True

    def __init__(self, span: Any) -> None:
        self._span = span

    def set(self, key: str, value: SpanValue) -> None:
        check_attr(key, value)
        self._span.set_attribute(key, _plain(value))

    def set_core(self, key: str, value: SpanValue | str) -> None:
        """An attribute only the core sets (``CORE_TEXT_ATTRS`` may hold text)."""
        _check_core_attr(key, value)
        self._span.set_attribute(key, _plain(value))


class OtelTracer:
    """``max_spans`` is read at each ``start``. ``running_owner`` gives the
    default span owner (else ``"core"``); while ``suppressed`` returns True
    (a secret Prompt is active) nothing is recorded.
    """

    def __init__(
        self,
        *,
        max_spans: int | Callable[[], int] = 100_000,
        running_owner: Callable[[], str] | None = None,
        suppressed: Callable[[], bool] | None = None,
    ) -> None:
        self._max_spans = max_spans if callable(max_spans) else lambda: max_spans
        self._running_owner = running_owner
        self._suppressed = suppressed
        self._recording = False
        self._generation = 0  # spans opened before the latest start aren't kept
        self._records: deque[SpanRecord] = deque(maxlen=0)
        self._provider: TracerProvider | None = None
        self._otel: Any = None
        self._offset = 0  # the tracer's clock minus time.monotonic_ns
        self._now: Callable[[], int] = time.monotonic_ns

    # --- Tracer ------------------------------------------------------------

    @property
    def recording(self) -> bool:
        return self._recording

    def span(
        self,
        name: str,
        *,
        owner: str | None = None,
        event: EventId | None = None,
        **attrs: SpanValue | str,
    ) -> AbstractContextManager[Any]:
        _check_name(name)
        for key, value in attrs.items():
            _check_core_attr(key, value)
        if not self._recording or (self._suppressed is not None and self._suppressed()):
            return _NOOP
        if owner is None:
            owner = self._running_owner() if self._running_owner is not None else "core"
        return self._open(name, owner, event, attrs)

    def context(self) -> object | None:
        if not self._recording:
            return None
        from opentelemetry import context

        return context.get_current()

    def traceparent(self) -> str | None:
        """The W3C ``traceparent`` of the span open now, while recording."""
        if not self._recording:
            return None
        from opentelemetry import trace

        ctx = trace.get_current_span().get_span_context()
        return f"00-{ctx.trace_id:032x}-{ctx.span_id:016x}-{ctx.trace_flags:02x}" if ctx.is_valid else None

    def resume(self, ctx: object | None) -> AbstractContextManager[None]:
        return _NULL if ctx is None else self._attached(ctx)

    def add_processor(self, processor: Any) -> None:
        self._get_provider().add_span_processor(processor)

    # --- Profile -----------------------------------------------------------

    def start(self) -> None:
        if self._recording:
            return
        self._get_provider()
        max_spans = self._max_spans()
        self._records = deque(maxlen=max_spans)
        self._generation += 1
        self._recording = True
        native.start(self, max_spans, self._native_anchor)

    def stop(self) -> None:
        if self._recording:
            native.stop(self)
            self._drain_native()
        self._recording = False

    def costs(self) -> Sequence[Cost]:
        self._drain_native()
        totals: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0, 0])
        for r in self._records:
            t = totals[r.name, r.owner]
            t[0] += 1
            t[1] += r.duration_ns
            t[2] = max(t[2], r.duration_ns)
        costs = [Cost(name, owner, n, total, most) for (name, owner), (n, total, most) in totals.items()]
        return sorted(costs, key=lambda c: c.total_ns, reverse=True)

    def turns(self, limit: int = 50) -> Sequence[SpanRecord]:
        self._drain_native()
        roots = [r for r in self._records if r.parent is None]
        return sorted(roots, key=lambda r: r.duration_ns, reverse=True)[:limit]

    def tree(self, root: SpanId) -> Sequence[SpanRecord]:
        self._drain_native()
        children: dict[SpanId | None, list[SpanRecord]] = defaultdict(list)
        top = None
        for r in self._records:
            children[r.parent].append(r)
            if r.id == root:
                top = r
        if top is None:
            return []
        out, todo = [], [top]
        while todo:
            r = todo.pop()
            out.append(r)
            todo.extend(children[r.id])
        return sorted(out, key=lambda r: r.start_ns)

    def for_event(self, id: EventId) -> Sequence[SpanRecord]:
        self._drain_native()
        return sorted((r for r in self._records if r.event == id), key=lambda r: r.start_ns)

    # --- internals ---------------------------------------------------------

    @contextmanager
    def _open(
        self, name: str, owner: str, event: EventId | None, attrs: dict[str, SpanValue | str]
    ) -> Generator[_LiveSpan]:
        from opentelemetry import context, trace
        from opentelemetry.trace import Status, StatusCode

        generation = self._generation
        attributes: dict[str, Any] = {_OWNER: owner, **{k: _plain(v) for k, v in attrs.items()}}
        if event is not None:
            attributes[_EVENT] = event
        span = self._otel.start_span(name, attributes=attributes, start_time=self._now())
        span.set_attribute(_SPAN_ID, span.get_span_context().span_id)
        token = context.attach(trace.set_span_in_context(span))
        try:
            yield _LiveSpan(span)
        except BaseException:
            # No description: an exception message is content.
            span.set_status(Status(StatusCode.ERROR))
            raise
        finally:
            context.detach(token)
            span.end(end_time=self._now())
            if self._recording and generation == self._generation:
                self._records.append(_record(span))
                if span.parent is None:
                    self._drain_native()

    @contextmanager
    def _attached(self, ctx: Any) -> Generator[None]:
        from opentelemetry import context

        token = context.attach(ctx)
        try:
            yield
        finally:
            context.detach(token)

    def _native_anchor(self) -> tuple[int, int] | None:
        """The span native spans hang under: the active one, unless nothing
        may be recorded."""
        if not self._recording or (self._suppressed is not None and self._suppressed()):
            return None
        from opentelemetry import trace

        ctx = trace.get_current_span().get_span_context()
        return (ctx.trace_id, ctx.span_id) if ctx.is_valid else None

    def _drain_native(self) -> None:
        spans = native.drain(self)
        if not spans:
            return
        for span in native.to_otel(spans, self._otel, self._offset, _OWNER, _SPAN_ID):
            if self._recording:
                self._records.append(_record(span))

    def _get_provider(self) -> TracerProvider:
        if self._provider is None:
            self._provider = _make_provider()
            self._otel = self._provider.get_tracer("kelpye")
            # Monotonic times for the records, anchored to the wall clock for exporters.
            offset = self._offset = time.time_ns() - time.monotonic_ns()
            self._now = lambda: offset + time.monotonic_ns()
        return self._provider


def _make_provider() -> TracerProvider:
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.id_generator import RandomIdGenerator
    from opentelemetry.sdk.trace.sampling import ALWAYS_ON

    class SequentialIds(RandomIdGenerator):
        """Small span ids that read well in a Profile; trace ids stay random."""

        def __init__(self) -> None:
            self._next = count(1).__next__

        def generate_span_id(self) -> int:
            return self._next()

    return TracerProvider(
        sampler=ALWAYS_ON,
        resource=Resource.create({"service.name": "kelpye"}),
        id_generator=SequentialIds(),
        shutdown_on_exit=False,
    )


def _record(span: ReadableSpan) -> SpanRecord:
    from opentelemetry.trace import StatusCode

    attributes = span.attributes or {}
    event = attributes.get(_EVENT)
    assert span.context is not None and span.start_time is not None and span.end_time is not None
    return SpanRecord(
        id=SpanId(span.context.span_id),
        parent=SpanId(span.parent.span_id) if span.parent is not None else None,
        name=span.name,
        owner=str(attributes[_OWNER]),
        start_ns=span.start_time,
        duration_ns=span.end_time - span.start_time,
        event=EventId(event) if isinstance(event, int) else None,
        attrs=tuple((k, v) for k, v in attributes.items() if k not in _RESERVED),  # type: ignore[misc]
        failed=span.status.status_code is StatusCode.ERROR,
    )
