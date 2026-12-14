"""``OtelTracer`` on its own. There is no Tracer contract yet; the full
behaviour is pinned through the core in tests/unit/interfaces/runtime/test_trace*.py.
"""

import asyncio

import pytest
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from kelpye.implementations.core.implementations.trace.otel import OtelTracer
from kelpye.interfaces.runtime.events import EventId


def test_shared_noop_while_off_and_checks_still_apply() -> None:
    t = OtelTracer()
    with t.span("a") as a, t.span("b") as b:
        assert a is b and not a.recording
        with pytest.raises(TypeError):
            a.set("k", "text")  # type: ignore[arg-type]
    for bad in ("Bad", "t a", "", "x" * 65):
        with pytest.raises(ValueError):
            t.span(bad)
    with pytest.raises(ValueError):
        t.span("a", k="text")
    with pytest.raises(ValueError):
        t.span("a", **{"kelpye.owner": "x"})
    assert t.context() is None and list(t.turns()) == []


def test_records_tree_owner_event_and_failure() -> None:
    t = OtelTracer(running_owner=lambda: "plug")
    t.start()
    with t.span("input", **{"kelpye.client": "c1"}):
        with t.span("command", owner="user", event=EventId(7)) as s:
            s.set("n", 2)
        with pytest.raises(RuntimeError), t.span("event.deliver"):
            raise RuntimeError("secret message")
    [root] = t.turns()
    tree = list(t.tree(root.id))
    assert [r.name for r in tree] == ["input", "command", "event.deliver"]
    assert all(r.parent == root.id for r in tree[1:])
    assert ("kelpye.client", "c1") in root.attrs and root.owner == "plug"
    assert tree[1].owner == "user" and tree[1].event == 7 and tree[1].attrs == (("n", 2),)
    assert tree[2].failed and not tree[1].failed
    assert [r.name for r in t.for_event(EventId(7))] == ["command"]
    assert {(c.name, c.count) for c in t.costs()} == {("input", 1), ("command", 1), ("event.deliver", 1)}


def test_ring_buffer_start_clears_stop_keeps() -> None:
    t = OtelTracer(max_spans=3)
    t.start()
    for _ in range(5):
        with t.span("a"):
            pass
    assert len(t.turns()) == 3
    t.stop()
    with t.span("a"):
        pass
    assert len(t.turns()) == 3
    t.start()
    assert list(t.turns()) == []


def test_suppressed_records_nothing() -> None:
    secret = [True]
    t = OtelTracer(suppressed=lambda: secret[0])
    t.start()
    with t.span("input"):
        pass
    assert list(t.turns()) == []


def test_resume_parents_on_the_captured_context_across_tasks() -> None:
    t = OtelTracer()
    t.start()

    async def go() -> None:
        with t.span("publish"):
            ctx = t.context()
        with t.resume(ctx), t.span("event.deliver"):
            await asyncio.create_task(inner())

    async def inner() -> None:
        with t.span("t.inner"):
            pass

    asyncio.run(go())
    [root] = t.turns()
    names = {r.name: r for r in t.tree(root.id)}
    assert names["event.deliver"].parent == root.id
    assert names["t.inner"].parent == names["event.deliver"].id


def test_exported_spans_carry_kelpye_ids() -> None:
    t = OtelTracer()
    exporter = InMemorySpanExporter()
    t.add_processor(SimpleSpanProcessor(exporter))
    t.start()
    with t.span("a", event=EventId(3)), t.span("b"):
        pass
    ours = {r.id: r for r in t.tree(t.turns()[0].id)}
    spans = exporter.get_finished_spans()
    assert {s.attributes["kelpye.span_id"] for s in spans} == set(ours)  # type: ignore[index]
    for s in spans:
        record = ours[s.attributes["kelpye.span_id"]]  # type: ignore[index]
        assert s.attributes["kelpye.owner"] == record.owner  # type: ignore[index]
        assert (s.parent.span_id if s.parent else None) == record.parent
    assert any(s.attributes.get("kelpye.event") == 3 for s in spans)  # type: ignore[union-attr]
