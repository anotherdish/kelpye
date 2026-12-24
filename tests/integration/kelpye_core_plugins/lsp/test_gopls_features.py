"""The lsp Providers against a real gopls: every lang Request it answers,
with an astral character before the identifiers so positions must be
converted. Skipped when gopls or go isn't installed."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.hosts.workspace import TrustSource
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.runtime.provider import ProviderRef, Request
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye_core_plugins.lang.interfaces import FORMAT_ON_SAVE
from kelpye_core_plugins.lang.interfaces.buffer_types import GO
from kelpye_core_plugins.lang.interfaces.edits import EditOutcome, WorkspaceEdits, provider_root
from kelpye_core_plugins.lang.interfaces.requests import (
    CodeActionKind,
    CodeActions,
    Completions,
    Definition,
    Diagnostics,
    Format,
    FormatOptions,
    Hover,
    References,
    Rename,
    RunCodeAction,
    Symbols,
    Trigger,
    TriggerKind,
)
from kelpye_core_plugins.lsp import LspPlugin
from kelpye_core_plugins.lsp.interfaces import CATALOGUE, LANGUAGE_SERVERS, SERVERS
from kelpye_core_plugins.lsp.interfaces.client import Clients
from tests.unit.interfaces.harness import async_test, core
from tests.unit.interfaces.ui.ui_helpers import until

GOPLS = Path("/go/bin/gopls")
GO_BIN = Path("/usr/local/go/bin")
pytestmark = pytest.mark.skipif(not GOPLS.exists() or not (GO_BIN / "go").exists(), reason="gopls or go isn't installed")

MAIN = """package main

import (
\t"fmt"
\t"os"
)

var   y = 1

func main() {
\ts := "héllo🙂"; fmt.Println(s, greet())
\tfmt.Println(undefinedName)
}
"""
GREET = "package main\n\nfunc greet() string { return \"hi\" }\n"
CALL = 10  # the line calling Println and greet after the astral character
SLOW = 30.0


def col(line: str, word: str) -> int:
    return line.index(word) + 1  # inside the word, in code points


async def eventually(fn: Callable[[], Any], ok: Callable[[Any], bool] = bool, timeout: float = SLOW) -> Any:
    """Ask again until the answer is ``ok``: gopls answers null while it loads."""
    async def loop() -> Any:
        while True:
            value = await fn()
            if value is not None and ok(value):
                return value
            await asyncio.sleep(0.2)

    return await asyncio.wait_for(loop(), timeout)


async def ask(api: UserApi, request: Request[Any], timeout: float = SLOW) -> Any:
    async with api.ask(request, timeout=timeout) as asking:
        answer = await asking.first()
    return answer.value if answer is not None else None


def provider(api: UserApi, kind: type[Request[Any]], b: Buffer) -> ProviderRef:
    [ref] = [i.provider for i in api.describe_providers(kind, b) if i.rank is not None]
    return ref


@async_test
async def test_gopls_features(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    (root / ".git").mkdir(parents=True)  # a Workspace root, so trusting it covers the Buffers
    (root / "go.mod").write_text("module example.com/x\n\ngo 1.21\n")
    (root / "main.go").write_text(MAIN)
    (root / "greet.go").write_text(GREET)
    spec = dataclasses.replace(CATALOGUE["gopls"], command=(str(GOPLS),),
                               env={"PATH": f"{GO_BIN}:/usr/bin:/bin", "GOTOOLCHAIN": "local", "GOFLAGS": "-mod=mod"})

    async def setup(api: UserApi) -> None:
        api.enable(LspPlugin)
        api.values.set(SERVERS, {"gopls": spec})
        api.in_scope(GO).values.set(LANGUAGE_SERVERS, ("gopls",))
        api.in_scope(GO).values.set(FORMAT_ON_SAVE, True)
        await api.workspaces.trust(Location.parse(root.as_uri()), TrustSource.COMMAND)

    async with core(setup, attach=False) as (api, _):
        clients = api.service(Clients)
        b = await api.buffers.open(Location.parse((root / "main.go").as_uri()))
        await until(lambda: bool(clients.for_buffer(b)), timeout=SLOW)
        await until(lambda: bool(api.describe_providers(Hover, b)), timeout=SLOW)
        line = b.text.line(CALL)

        # diagnostics for the undefined name
        report = await eventually(lambda: ask(api, Diagnostics(buffer=b)),
                                  lambda r: any("undefinedName" in d.message for d in r.items))
        [bad] = [d for d in report.items if "undefinedName" in d.message]
        assert bad.range.start.line == CALL + 1

        # hover on Println, after the astral character
        doc = await eventually(lambda: ask(api, Hover(buffer=b, position=Position(CALL, col(line, "Println")))))
        assert "Println" in doc.doc.text

        # definition into GOROOT: outside the root, kept
        [target] = await eventually(lambda: ask(api, Definition(buffer=b, position=Position(CALL, col(line, "Println")))))
        assert target.location.path.name == "print.go" and not target.location.is_within(
            Location.parse(root.as_uri()))

        # references to greet: its definition in the unopened file and the call
        refs = await eventually(lambda: ask(api, References(buffer=b, position=Position(CALL, col(line, "greet")))))
        assert {r.location.path.name for r in refs} == {"main.go", "greet.go"}
        [call] = [r for r in refs if r.location.path.name == "main.go"]
        assert call.range.start.col == line.index("greet")

        # symbols
        symbols = await eventually(lambda: ask(api, Symbols(buffer=b)))
        assert {"main", "y"} <= {s.name for s in symbols}

        # organize imports, via a code action
        edits = api.service(WorkspaceEdits)
        everything = Range(Position(0, 0), Position(b.text.line_count - 1, 0))
        actions = await eventually(lambda: ask(api, CodeActions(
            buffer=b, range=everything, only=frozenset({CodeActionKind.SOURCE_ORGANIZE_IMPORTS}))))
        [organize] = [a for a in actions if a.kind is not None and a.kind.within(CodeActionKind.SOURCE_ORGANIZE_IMPORTS)]
        report = await api.ask_one(provider(api, CodeActions, b), RunCodeAction(action=organize, view=None),
                                   timeout=SLOW)
        assert report is not None and report.outcome is EditOutcome.APPLIED
        assert '"os"' not in str(b.text)

        # rename across two files: the unopened one is opened, edited and saved
        line = b.text.line(CALL - 1)
        assert "greet()" in line
        edit = await eventually(lambda: ask(api, Rename(buffer=b, position=Position(CALL - 1, col(line, "greet")),
                                                        new_name="welcome")))
        ref = provider(api, Rename, b)
        report = await edits.apply(edit, root=provider_root(ref, b), title="rename", confirm_in=None)
        assert report.outcome is EditOutcome.APPLIED, report.reason
        assert "welcome()" in str(b.text)
        assert "func welcome()" in (root / "greet.go").read_text()

        # formatting
        format_edits = await eventually(lambda: ask(api, Format(
            buffer=b, options=FormatOptions(tab_size=4, insert_spaces=False))))
        b.apply(format_edits)
        assert "var y = 1" in str(b.text)

        # completion offers Println
        inside = max(i for i in range(b.text.line_count) if b.text.line(i) == "}") - 1  # main's last line
        end = Position(inside, len(b.text.line(inside)))
        b.apply([TextEdit(Range(end, end), "\n\tfmt.Pri")])
        at = Position(end.line + 1, len("\tfmt.Pri"))
        found = await eventually(lambda: ask(api, Completions(buffer=b, position=at,
                                                              trigger=Trigger(TriggerKind.INVOKED))))
        assert "Println" in [i.label for i in found.items]
        b.apply([TextEdit(Range(end, at), "")])

        # format on save
        last = Position(b.text.line_count - 1, 0)
        b.apply([TextEdit(Range(last, last), "var   z = 2\n")])
        await asyncio.wait_for(api.buffers.save(b), SLOW)
        assert "var z = 2" in (root / "main.go").read_text()

        await clients.stop(clients.for_buffer(b)[0].key)
