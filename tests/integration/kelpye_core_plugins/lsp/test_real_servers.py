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
from kelpye.interfaces.hosts.workspace import TrustSource
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.buffer_type import BufferType
from kelpye_core_plugins.lang.interfaces.buffer_types import GO, PROTO, PYTHON, C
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
    Case("buf", PROTO, {"buf.yaml": "version: v2\n",
                        "a.proto": 'syntax = "proto3";\n\npackage a.v1;\n\nmessage Thing {\n  string name = 1;\n}\n\n'
                                   "message Box {\n  Thing thing = 1;\n}\n"},
         "a.proto", (5, 3)),  # the builtin string; buf says nothing of an undocumented message
]


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.server)
@async_test
async def test_real_server_smoke(tmp_path: Path, case: Case) -> None:
    program = shutil.which(CATALOGUE[case.server].command[0], path=SEARCH)
    if program is None:
        pytest.skip(f"{CATALOGUE[case.server].command[0]} isn't installed")
    spec = dataclasses.replace(CATALOGUE[case.server], command=(program, *CATALOGUE[case.server].command[1:]))
    root = tmp_path / "ws"
    (root / ".git").mkdir(parents=True)  # a Workspace root
    for name, text in case.files.items():
        (root / name).write_text(text)

    async def setup(api: UserApi) -> None:
        api.enable(LspPlugin)
        api.values.set(SERVERS, {case.server: spec})
        api.in_scope(case.type).values.set(LANGUAGE_SERVERS, (case.server,))
        await api.workspaces.trust(Location.parse(root.as_uri()), TrustSource.COMMAND)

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


@dataclasses.dataclass(frozen=True)
class Library:
    """``g d`` from ``source`` (in the Workspace) at ``word`` lands in a file
    outside the root; ``g d`` there at ``then`` lands on ``lands``."""

    server: str
    type: BufferType
    files: dict[str, str]  # under tmp_path; ws/ is the Workspace root
    source: str
    word: str
    then: tuple[str, str]  # in the library file: a line holding the first, the word to ask at
    lands: str
    env: dict[str, str] = dataclasses.field(default_factory=dict)


GO_BIN = shutil.which("go", path=SEARCH)
LIBRARIES = [
    Library("pyright", PYTHON, {
        "ws/pyproject.toml": '[tool.pyright]\nextraPaths = ["../site"]\n',
        "ws/a.py": "from lib1 import f\n\nf()\n",
        "site/lib1.py": "from lib2 import g\n\n\ndef f():\n    return g()\n",
        "site/lib2.py": "def g():\n    return 1\n"}, "ws/a.py", "f()", ("return g()", "g()"), "lib2.py"),
    Library("gopls", GO, {
        "ws/go.mod": "module example.com/x\n\ngo 1.21\n",
        "ws/main.go": 'package main\n\nimport "fmt"\n\nfunc main() {\n\tfmt.Println("hi")\n}\n'},
        "ws/main.go", "Println", ("return Fprintln(", "Fprintln"), "print.go",
        {"PATH": f"{Path(GO_BIN).parent}:/usr/bin:/bin" if GO_BIN else "/usr/bin:/bin", "GOTOOLCHAIN": "local"}),
]


@pytest.mark.parametrize("case", LIBRARIES, ids=lambda c: c.server)
@async_test
async def test_definition_into_a_library_is_served_by_the_same_server(tmp_path: Path, case: Library) -> None:
    """The library file lies in no Workspace: it is adopted from the file
    it was reached from, opened with that file's running server, and
    navigation works again from inside it."""
    from kelpye.interfaces.text.text import Position
    from kelpye_core_plugins.lang.interfaces.requests import Definition

    program = shutil.which(CATALOGUE[case.server].command[0], path=SEARCH)
    if program is None or (case.server == "gopls" and GO_BIN is None):
        pytest.skip(f"{CATALOGUE[case.server].command[0]} isn't installed")
    spec = dataclasses.replace(CATALOGUE[case.server], command=(program, *CATALOGUE[case.server].command[1:]),
                               env=case.env)
    root = tmp_path / "ws"
    (root / ".git").mkdir(parents=True)
    for name, text in case.files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)

    async def setup(api: UserApi) -> None:
        api.enable(LspPlugin)
        api.values.set(SERVERS, {case.server: spec})
        api.in_scope(case.type).values.set(LANGUAGE_SERVERS, (case.server,))
        await api.workspaces.trust(Location.parse(root.as_uri()), TrustSource.COMMAND)

    async def definition(b: Buffer, line: int, word: str) -> Location:
        position = Position(line, b.text.line(line).index(word))
        for _ in range(60):  # null until the project is loaded
            async with api.ask(Definition(buffer=b, position=position), timeout=10) as asking:
                answer = await asking.first()
            if answer is not None and answer.value:
                return answer.value[0].location
            await asyncio.sleep(0.5)
        pytest.fail(f"no definition of {word}")

    async with core(setup, attach=False) as (api, _):
        clients = api.service(Clients)
        source = await api.buffers.open(Location.parse((tmp_path / case.source).as_uri()))
        await until(lambda: bool(clients.for_buffer(source)), timeout=30)
        line = next(i for i in range(source.text.line_count) if case.word in source.text.line(i))
        target = await definition(source, line, case.word)
        assert not target.is_within(Location.parse(root.as_uri()))
        library = await api.buffers.open(target, context=source)
        assert library.containing_workspace is None
        await until(lambda: bool(clients.for_buffer(library)), timeout=30)
        assert [c.key for c in clients.for_buffer(library)] == [c.key for c in clients.for_buffer(source)]
        assert len(clients.all()) == 1
        holding, word = case.then
        line = next(i for i in range(library.text.line_count) if holding in library.text.line(i))
        assert (await definition(library, line, word)).path.name == case.lands
        await clients.stop(clients.all()[0].key)
