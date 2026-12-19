"""Diagnostics from ``textDocument/publishDiagnostics``: the Provider comes
with the first publish; each is converted against the text sent as its
version; an empty publish forgets the file; files not open are kept only
under the root, for WorkspaceDiagnostics; DiagnosticsChanged is emitted
for the files published."""

from __future__ import annotations

from typing import Any

from kelpye.interfaces.text.text import Position, Range
from kelpye_core_plugins.lang.interfaces.requests import (
    DiagnosticReport,
    Diagnostics,
    DiagnosticsChanged,
    Severity,
    WorkspaceDiagnostics,
)
from tests.unit.fakes.lsp import (
    ROOT,
    TEXT_SYNC,
    FakeLanguageServer,
    LspHost,
    answering,
    ask,
    at,
    lsp_range,
    lsp_setup,
    opened,
    provided,
    uri,
)
from tests.unit.interfaces.harness import async_test, core, edit, logged
from tests.unit.interfaces.ui.ui_helpers import until

TREE = {"/": None, "/ws": None, "/ws/.git": None, "/ws/a.tl": "🙂 bad\n".encode(), "/ws/b.tl": b"b\n",
        "/other": None, "/other/c.tl": b"c\n"}
CAPS = {"textDocumentSync": TEXT_SYNC}


def publish(server: FakeLanguageServer, path: str, *diagnostics: Any, version: int | None = None) -> None:
    params: dict[str, Any] = {"uri": uri(path), "diagnostics": list(diagnostics)}
    if version is not None:
        params["version"] = version
    server.notify("textDocument/publishDiagnostics", params)


def bad(sl: int = 0, sc: int = 3, el: int = 0, ec: int = 6) -> dict[str, Any]:
    return {"range": lsp_range(sl, sc, el, ec), "message": "bad", "severity": 2, "code": 42}


@async_test
async def test_publish_registers_and_converts_against_the_sent_version() -> None:
    host = LspHost(TREE, encodings=("utf-16",), capabilities=CAPS)
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host)
        assert answering(api, Diagnostics, a) == []
        version = a.version
        edit(a, Position(0, 0), "x")  # the server's diagnostics are still about the version before
        await server.until(lambda: server.documents[uri("/ws/a.tl")].version == a.version)
        publish(server, "/ws/a.tl", bad(), version=version)
        await provided(api, Diagnostics, a)
        report = await ask(api, Diagnostics(buffer=a))
        assert isinstance(report, DiagnosticReport) and report.version == version
        [d] = report.items
        assert (d.range, d.severity, d.message, d.code) == (
            Range(Position(0, 2), Position(0, 5)), Severity.WARNING, "bad", "42")
        await until(lambda: any(r.event.locations == frozenset({at("/ws/a.tl")})
                                for r in logged(api, DiagnosticsChanged)))

        publish(server, "/ws/a.tl")  # empty: forgotten
        await until(lambda: len(logged(api, DiagnosticsChanged)) == 2)
        assert await ask(api, Diagnostics(buffer=a)) is None


@async_test
async def test_too_old_version_dropped() -> None:
    host = LspHost(TREE, capabilities=CAPS)
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, server = await opened(api, host)
        publish(server, "/ws/b.tl", bad(0, 0, 0, 1))  # registers the Provider
        await provided(api, Diagnostics, a)
        publish(server, "/ws/a.tl", bad(), version=a.version + 1000)
        publish(server, "/ws/b.tl", bad(0, 0, 0, 1))
        await until(lambda: len(logged(api, DiagnosticsChanged)) == 2)
        assert await ask(api, Diagnostics(buffer=a)) is None


@async_test
async def test_unopened_files_under_the_root_only() -> None:
    host = LspHost(TREE, capabilities=CAPS)
    async with core(lsp_setup(host), attach=False) as (api, _):
        _, server = await opened(api, host)
        publish(server, "/ws/b.tl", bad(0, 0, 0, 1))
        publish(server, "/other/c.tl", bad(0, 0, 0, 1))
        publish(server, "/ws/a.tl", {"range": lsp_range(0, 0, 0, 1), "message": "m"})
        await provided(api, WorkspaceDiagnostics, ROOT)
        files = await ask(api, WorkspaceDiagnostics(within=ROOT), at=ROOT)
        assert sorted(str(f.location.path) for f in files) == ["/ws/a.tl", "/ws/b.tl"]
        [a] = [f for f in files if f.location == at("/ws/a.tl")]
        assert a.items[0].severity is Severity.ERROR  # none given
