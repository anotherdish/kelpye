"""Native spans (native/src/interfaces/trace.rs) as OpenTelemetry spans.

The Rust recorder is process-wide, so one ``OtelTracer`` at a time drives
it: the latest to start recording. Drained spans become SDK spans owned by
``"core"``, parented on the Python span that called into Rust (the anchor)
or on their native parent, so they reach the Profile and every processor
like any other span.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from kelpye import _native
from kelpye.interfaces.runtime.trace import LABEL

if TYPE_CHECKING:
    from kelpye._native import NativeSpan

_KEY = re.compile(r"[a-z0-9_.]+")
_NAME = re.compile(r"native\.[a-z0-9._-]{1,57}")

_driver: object | None = None  # the tracer recording native spans, if any


def start(driver: object, max_spans: int, anchor: Callable[[], tuple[int, int] | None]) -> None:
    """Clear and start recording for ``driver``, taking the recorder over
    from any other driver."""
    global _driver
    _driver = driver
    _native.trace_start(time.monotonic_ns(), max_spans, anchor)


def stop(driver: object) -> None:
    global _driver
    if _driver is driver:
        _native.trace_stop()
        _driver = None


def drain(driver: object) -> list[NativeSpan]:
    return _native.drain_spans() if _driver is driver else []


def to_otel(spans: Sequence[NativeSpan], tracer: Any, offset_ns: int, owner_key: str, id_key: str) -> list[Any]:
    """Start and end one SDK span per native span, in the order given (the
    order they finished), and return them. ``offset_ns`` turns the native
    monotonic times into the tracer's clock. Spans with a name outside
    ``native.*`` are skipped, and so are attributes whose key the core's
    span rules wouldn't accept, or whose text isn't a Label.
    """
    from opentelemetry import trace
    from opentelemetry.trace import NonRecordingSpan, SpanContext, Status, StatusCode, TraceFlags

    by_id = {s[0]: s for s in spans if _NAME.fullmatch(s[4])}
    made: dict[int, Any] = {}

    def make(s: NativeSpan) -> Any:
        id, parent, trace_id, span_id, name, start_ns, _, attrs, failed = s
        if id in made:
            return made[id]
        if parent is not None and parent in by_id:
            under = make(by_id[parent])
        else:  # directly under the anchor, or a parent drained earlier
            under = NonRecordingSpan(
                SpanContext(trace_id, span_id, is_remote=False, trace_flags=TraceFlags(TraceFlags.SAMPLED))
            )
        attributes: dict[str, Any] = {
            k: v
            for k, v in attrs
            if _KEY.fullmatch(k) and not k.startswith("kelpye.") and (not isinstance(v, str) or LABEL.fullmatch(v))
        }
        attributes[owner_key] = "core"
        span = tracer.start_span(
            name, context=trace.set_span_in_context(under), attributes=attributes, start_time=offset_ns + start_ns
        )
        span.set_attribute(id_key, span.get_span_context().span_id)
        if failed:
            span.set_status(Status(StatusCode.ERROR))
        made[id] = span
        return span

    out = []
    for s in spans:
        if s[0] in by_id:
            span = make(s)
            span.end(end_time=offset_ns + s[5] + s[6])
            out.append(span)
    return out
