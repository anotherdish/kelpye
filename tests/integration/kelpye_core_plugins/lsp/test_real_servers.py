"""Smoke tests against real language servers from the catalogue, each
skipped when its program isn't installed: the server starts, opens the
Buffer, and answers a hover."""

from __future__ import annotations

import asyncio
import dataclasses
import os
import shutil
from pathlib import Path

import pytest
from lsprotocol.types import Hover, HoverParams, HoverResponse, TextDocumentIdentifier
from lsprotocol.types import Position as LspPosition

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.hosts.workspace import Workspace
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.buffer_type import BufferType
from kelpye_core_plugins.lang.interfaces.buffer_types import GO, PYTHON, C
from kelpye_core_plugins.lsp import LspPlugin
from kelpye_core_plugins.lsp.interfaces import CATALOGUE, LANGUAGE_SERVERS, SERVERS
from kelpye_core_plugins.lsp.interfaces.client import Clients, ClientState, Method
from tests.unit.interfaces.harness import async_test, core
from tests.unit.interfaces.ui.ui_helpers import until

HOVER: Method[HoverParams, Hover | None] = Method("textDocument/hover", HoverResponse)
SEARCH = os.pathsep.join((os.environ.get("PATH", ""), "/go/bin", str(Path.home() / "go" / "bin")))


@dataclasses.dataclass(frozen=True)
class Case:
    server: str
    type: BufferType  # lang's, chosen by the file's name
    files: dict[str, str]
    open: str
    hover: tuple[int, int]  # a position with something to say about


CASES = [
    Case("gopls", GO, {"go.mod": "module example.com/x\n\ngo 1.21\n",
                         "main.go": 'package main\n\nimport "fmt"\n\nfunc main() {\n\tfmt.Println("hi")\n}\n'},
         "main.go", (5, 6)),
    Case("pyright", PYTHON, {"pyproject.toml": "", "a.py": "import os\n\nos.getcwd()\n"}, "a.py", (2, 4)),
    Case("clangd", C, {"compile_flags.txt": "", "a.c": "int add(int a, int b) { return a + b; }\n"
                                                          "int main(void) { return add(1, 2); }\n"},
         "a.c", (1, 25)),
]


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.server)
@async_test
async def test_real_server_smoke(tmp_path: Path, case: Case) -> None:
    program = shutil.which(CATALOGUE[case.server].command[0], path=SEARCH)
    if program is None:
        pytest.skip(f"{CATALOGUE[case.server].command[0]} isn't installed")
    spec = dataclasses.replace(CATALOGUE[case.server], command=(program, *CATALOGUE[case.server].command[1:]))
    root = tmp_path / "ws"
    (root / ".git").mkdir(parents=True)  # a Workspace root, so trusting it covers the Buffer
    for name, text in case.files.items():
        (root / name).write_text(text)

    def setup(api: UserApi) -> None:
        api.enable(LspPlugin)
        api.values.set(SERVERS, {case.server: spec})
        api.at(case.type).values.set(LANGUAGE_SERVERS, (case.server,))
        api.workspaces.trust(Workspace(Location.parse(root.as_uri())), True)

    async with core(setup, attach=False) as (api, _):
        clients = api.service(Clients)
        b = await api.buffers.open(Location.parse((root / case.open).as_uri()))
        await until(lambda: bool(clients.for_buffer(b)), timeout=8)
        [c] = clients.for_buffer(b)
        params = HoverParams(text_document=TextDocumentIdentifier(uri=(root / case.open).as_uri()),
                             position=LspPosition(line=case.hover[0], character=case.hover[1]))
        result = None
        for _ in range(10):  # some servers answer null until they have loaded the project
            result = await c.request(HOVER, params, flush=b)
            if result is not None:
                break
            await asyncio.sleep(0.3)
        assert isinstance(result, Hover)
        await clients.stop(c.key)
        assert clients.all()[0].state is ClientState.STOPPED
