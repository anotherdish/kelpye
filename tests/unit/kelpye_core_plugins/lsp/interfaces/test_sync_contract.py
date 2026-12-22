"""Document sync (lsp/interfaces/sync.py and the documents a client keeps
open): a server's copy of a document always becomes the Buffer's text,
checked against the fake server's own reference applier, which reads
positions and line breaks as the LSP spec does.
"""

from __future__ import annotations

import asyncio
from pathlib import PurePosixPath
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from lsprotocol.converters import get_converter

from kelpye._native import RopeStorage
from kelpye.interfaces.hosts.location import LOCAL, HostId, Location
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.buffer_type import TEXT
from kelpye.interfaces.text.text import Position, PositionEncoding, Range, TextEdit
from kelpye_core_plugins.lsp.interfaces.client import Clients
from kelpye_core_plugins.lsp.interfaces.sync import content_changes, location_of, uri_of
from tests.unit.fakes.lsp import HOST, FakeLanguageServer, LspHost, apply_change, at, lsp_setup, opened, uri
from tests.unit.interfaces.harness import core, run
from tests.unit.interfaces.ui.ui_helpers import until

CONVERTER = get_converter()
CHARS = st.sampled_from(["a", "b", " ", "\t", "é", "e\u0301", "😀", "中", "𝄞", "\n"])
TEXTS = st.lists(CHARS, max_size=24).map("".join)
INCREMENTAL, FULL, NONE = 2, 1, 0


def caps(change: int, *, include_text: bool = False) -> dict[str, Any]:
    return {"textDocumentSync": {"openClose": True, "change": change, "save": {"includeText": include_text}}}


@st.composite
def edited(draw: st.DrawFn) -> tuple[str, tuple[TextEdit, ...]]:
    """A text and a batch of non-overlapping edits to it, in any order."""
    text = draw(TEXTS)
    store = RopeStorage(text)
    cuts = sorted(draw(st.lists(st.integers(0, len(text)), max_size=6)))
    if len(cuts) % 2:
        cuts.append(len(text))
    edits = [TextEdit(Range(store.position_at(a), store.position_at(b)), draw(TEXTS))
             for a, b in zip(cuts[::2], cuts[1::2], strict=True)]
    return text, tuple(draw(st.permutations(edits)))


@pytest.mark.parametrize("encoding", list(PositionEncoding))
@settings(max_examples=300, deadline=None)
@given(case=edited())
def test_property_content_changes_match_reference(encoding: PositionEncoding,
                                                  case: tuple[str, tuple[TextEdit, ...]]) -> None:
    text, batch = case
    before = RopeStorage(text).snapshot()
    server_text = text
    for change in content_changes(before, batch, encoding):
        server_text = apply_change(server_text, CONVERTER.unstructure(change), encoding.value)
    assert server_text == str(before.applied(batch))


# --- through a running client -------------------------------------------------------------------


async def synced(server: FakeLanguageServer, b: Buffer, path: str = "/ws/a.tl") -> None:
    await server.until(lambda: server.text(uri(path)) == str(b.text))
    assert server.violations == []


OPS = st.lists(st.one_of(
    st.tuples(st.just("edit"), st.lists(st.tuples(st.floats(0, 1), st.integers(0, 3), TEXTS), min_size=1,
                                        max_size=3)),
    st.tuples(st.just("undo")), st.tuples(st.just("redo")),
), max_size=12)


def perform(b: Buffer, op: tuple[Any, ...]) -> None:
    if op[0] == "undo":
        b.undo()
    elif op[0] == "redo":
        b.redo()
    else:
        text, length, used = str(b.text), len(str(b.text)), set[int]()
        edits = []
        for frac, n, insert in op[1]:
            start = int(frac * length)
            end = min(start + n, length)
            if any(start <= u < max(end, start + 1) for u in used):
                continue
            used.update(range(start, max(end, start + 1)))
            edits.append(TextEdit(Range(b.text.position_at(start), b.text.position_at(end)), insert))
        if edits:
            b.apply(edits)
        assert len(text) == length


@pytest.mark.parametrize("change", [INCREMENTAL, FULL], ids=["incremental", "full"])
@pytest.mark.parametrize("encodings", [("utf-32",), ("utf-8",), None], ids=["utf-32", "utf-8", "utf-16"])
@settings(max_examples=6, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(initial=TEXTS, ops=OPS)
def test_property_server_text_equals_buffer(change: int, encodings: tuple[str, ...] | None, initial: str,
                                            ops: list[tuple[Any, ...]]) -> None:
    async def scenario() -> None:
        host = LspHost({"/": None, "/ws": None, "/ws/.git": None, "/ws/a.tl": initial.encode()},
                       encodings=encodings, capabilities=caps(change))
        async with core(lsp_setup(host), attach=False) as (api, _):
            b, server = await opened(api, host)
            assert server.text(uri("/ws/a.tl")) == str(b.text)
            for op in ops:
                perform(b, op)
                await asyncio.sleep(0)
            await synced(server, b)
            changes = [c for m in server.messages("textDocument/didChange") for c in m["params"]["contentChanges"]]
            if change == FULL:
                assert all("range" not in c for c in changes)
            elif changes:
                assert any("range" in c for c in changes)

    run(scenario())


def test_crlf_file_reaches_the_server_as_the_buffer_text() -> None:
    async def scenario() -> None:
        host = LspHost({"/": None, "/ws": None, "/ws/.git": None, "/ws/a.tl": "a😀\r\nb\r\n".encode()})
        async with core(lsp_setup(host), attach=False) as (api, _):
            b, server = await opened(api, host)
            assert server.text(uri("/ws/a.tl")) == str(b.text) == "a😀\nb\n"
            b.apply([TextEdit(Range(Position(1, 0), Position(1, 1)), "c")])
            await synced(server, b)

    run(scenario())


def test_edits_since_unavailable_falls_back_to_full() -> None:
    async def scenario() -> None:
        host = LspHost(capabilities=caps(INCREMENTAL))
        async with core(lsp_setup(host), attach=False) as (api, _):
            b, server = await opened(api, host)
            for _ in range(1100):  # past what the Buffer keeps, before the flush can run
                b.apply([TextEdit(Range(Position(0, 0), Position(0, 0)), "x")])
            assert b.edits_since(b.version - 1100) is None
            await synced(server, b)
            last = server.messages("textDocument/didChange")[-1]["params"]["contentChanges"]
            assert last[-1] == {"text": str(b.text)}

    run(scenario())


def test_sync_none_sends_no_changes() -> None:
    async def scenario() -> None:
        host = LspHost(capabilities=caps(NONE))
        async with core(lsp_setup(host), attach=False) as (api, _):
            b, server = await opened(api, host)
            b.apply([TextEdit(Range(Position(0, 0), Position(0, 0)), "x")])
            await asyncio.sleep(0.2)
            api.buffers.close(b)
            await server.wait_for("textDocument/didClose")
            assert server.messages("textDocument/didChange") == []

    run(scenario())


def test_versions_strictly_increase() -> None:
    async def scenario() -> None:
        host = LspHost(capabilities=caps(INCREMENTAL))
        async with core(lsp_setup(host), attach=False) as (api, _):
            b, server = await opened(api, host)
            for i in range(20):
                b.apply([TextEdit(Range(Position(0, 0), Position(0, 0)), str(i))])
                if i % 3 == 0:
                    b.undo()
                await asyncio.sleep(0.01 if i % 2 else 0)
            await synced(server, b)
            versions = [server.opened[0].version] + [
                m["params"]["textDocument"]["version"] for m in server.messages("textDocument/didChange")]
            assert versions == sorted(set(versions))

    run(scenario())


@pytest.mark.parametrize("include_text", [True, False])
def test_didSave_includeText_honoured(include_text: bool) -> None:
    async def scenario() -> None:
        host = LspHost(capabilities=caps(INCREMENTAL, include_text=include_text))
        async with core(lsp_setup(host), attach=False) as (api, _):
            b, server = await opened(api, host)
            b.apply([TextEdit(Range(Position(0, 0), Position(0, 0)), "saved ")])
            await api.buffers.save(b)
            [saved] = await server.wait_for("textDocument/didSave")
            assert saved["params"]["textDocument"]["uri"] == uri("/ws/a.tl")
            assert saved["params"].get("text") == (str(b.text) if include_text else None)
            assert server.text(uri("/ws/a.tl")) == str(b.text)  # changes were flushed before the save

    run(scenario())


def test_moved_buffer_close_open_new_uri() -> None:
    async def scenario() -> None:
        host = LspHost()
        async with core(lsp_setup(host), attach=False) as (api, _):
            b, server = await opened(api, host)
            b.apply([TextEdit(Range(Position(0, 0), Position(0, 0)), "moved ")])
            await api.buffers.move(at("/ws/a.tl"), at("/ws/c.tl"))
            await server.until(lambda: uri("/ws/c.tl") in server.documents)
            [closed] = server.messages("textDocument/didClose")
            assert closed["params"]["textDocument"]["uri"] == uri("/ws/a.tl")
            assert uri("/ws/a.tl") not in server.documents
            assert server.text(uri("/ws/c.tl")) == str(b.text)
            assert len(host.servers) == 1

    run(scenario())


def test_type_change_closes() -> None:
    async def scenario() -> None:
        host = LspHost()
        async with core(lsp_setup(host), attach=False) as (api, _):
            b, server = await opened(api, host)
            api.buffers.set_type(b, TEXT)
            await server.wait_for("textDocument/didClose")
            assert server.documents == {}
            assert api.service(Clients).for_buffer(b) == [] and api.service(Clients).explain(b) == []
            await until(lambda: all(s.documents == 0 for s in api.service(Clients).all()))

    run(scenario())


# --- URIs ------------------------------------------------------------------------------------------

NAMES = ["/ws/a.tl", "/ws/a b/ä#?%.tl", "/ws/[x]+&=;,@!$'()*.tl", "/😀/中"]


@pytest.mark.parametrize("path", NAMES)
@pytest.mark.parametrize("host", [LOCAL, HOST])
def test_uri_roundtrip_percent_encoding(path: str, host: HostId) -> None:
    location = Location(host, PurePosixPath(path))
    u = uri_of(location)
    assert u == uri(path)
    assert u.startswith("file:///") and " " not in u and "#" not in u[7:] and "?" not in u
    assert location_of(u, host) == location
    lower = u.replace("%C3%A4", "%c3%a4")
    assert location_of(lower, host) == location


@pytest.mark.security
@pytest.mark.parametrize("text", [
    "https://example.com/a.tl",
    "untitled:Untitled-1",
    "file:a.tl",
    "a.tl",
    "/ws/a.tl",
    "file://other/ws/a.tl",
    "file:///ws/%2E%2E/etc/passwd",
    "file:///ws/a%00b",
    "file:///ws/bad%zz",
    "file:///ws/a.tl?x=1",
    "file:///ws/a.tl#frag",
    "file:///ws/%FF",
    "",
], ids=lambda t: t or "empty")
def test_location_of_rejects_non_file_and_relative(text: str) -> None:
    assert location_of(text, HOST) is None


def test_location_of_accepts_localhost_authority() -> None:
    assert location_of("file://localhost/ws/a.tl", HOST) == at("/ws/a.tl")
