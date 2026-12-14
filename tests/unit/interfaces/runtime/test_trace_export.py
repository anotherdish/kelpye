"""Interface contract for exporting Spans through OpenTelemetry (ADR 0012).

``init.py`` attaches an OpenTelemetry ``SpanProcessor`` through
``UserApi.core.tracer``. What it receives has to agree with ``api.profile``
and carry no more than the Profile does.
"""

from __future__ import annotations

from typing import Annotated

import pytest
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from kelpye.interfaces.runtime.command import Ask, command
from kelpye.interfaces.runtime.plugin import UserApi

from tests.unit.interfaces.runtime.trace_harness import core, records, run


def exporting(api: UserApi) -> InMemorySpanExporter:
    exporter = InMemorySpanExporter()
    api.core.tracer.add_processor(SimpleSpanProcessor(exporter))
    return exporter


def test_exported_spans_match_the_profile() -> None:
    async def go() -> None:
        def setup(api: UserApi) -> None:
            @command("t-noop")
            def fn() -> None:
                pass

            api.register_command(fn)

        async with core(setup) as (api, _):
            exporter = exporting(api)
            api.profile.start()
            await api.commands.run("t-noop")
            api.profile.stop()

            ours = {r.id: r for r in records(api)}
            spans = exporter.get_finished_spans()
            assert {s.attributes["kelpye.span_id"] for s in spans} == set(ours)
            by_otel_id = {s.context.span_id: s.attributes["kelpye.span_id"] for s in spans}
            for span in spans:
                record = ours[span.attributes["kelpye.span_id"]]
                assert span.name == record.name
                assert span.attributes["kelpye.owner"] == record.owner
                parent = by_otel_id.get(span.parent.span_id) if span.parent else None
                assert parent == record.parent
                if record.event is not None:
                    assert span.attributes["kelpye.event"] == record.event

    run(go())


@pytest.mark.security
def test_secrets_never_reach_an_exporter() -> None:
    secret = "hunter2-e41a-exported"

    async def go() -> None:
        def setup(api: UserApi) -> None:
            @command("t-login")
            def fn(password: Annotated[str, Ask("Password: ", secret=True)]) -> None:
                pass

            api.register_command(fn)

        async with core(setup) as (api, _):
            exporter = exporting(api)
            api.profile.start()
            await api.commands.run("t-login", password=secret)
            spans = exporter.get_finished_spans()
            assert spans
            for span in spans:
                assert secret not in span.to_json()

    run(go())
