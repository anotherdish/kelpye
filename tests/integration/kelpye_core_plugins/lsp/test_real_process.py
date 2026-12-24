"""The lsp Plugin with a real server process on the local Host
(``fake_server.py``): stderr reaches the log, ``exit`` ends a cooperative
server, and a stubborn one is killed with its whole process group.
"""

from __future__ import annotations

import asyncio
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from lsprotocol.types import Hover, HoverParams, HoverResponse, TextDocumentIdentifier
from lsprotocol.types import Position as LspPosition

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.hosts.workspace import TrustSource
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye_core_plugins.lsp import LspPlugin
from kelpye_core_plugins.lsp.interfaces import LANGUAGE_SERVERS, SERVERS, ServerSpec
from kelpye_core_plugins.lsp.interfaces.client import (
    EXIT_SECONDS,
    SHUTDOWN_SECONDS,
    Clients,
    ClientState,
    Method,
)
from tests.unit.fakes.lsp import LANG
from tests.unit.interfaces.harness import async_test, core
from tests.unit.interfaces.ui.ui_helpers import until

FAKE_SERVER = Path(__file__).with_name("fake_server.py")
HOVER: Method[HoverParams, Hover | None] = Method("textDocument/hover", HoverResponse)


def alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (FileNotFoundError, ProcessLookupError):
        return False
    return state != "Z"


def setup(root: Path, *, stubborn: bool, child_pid: Path) -> Callable[[UserApi], Awaitable[None]]:
    env = {"FAKE_LS_CHILD_PID": str(child_pid), **({"FAKE_LS_STUBBORN": "1"} if stubborn else {})}

    async def init(api: UserApi) -> None:
        api.enable(LspPlugin)
        api.register_buffer_type(LANG)
        api.buffer_type_files(LANG, "*.tl")
        api.values.set(SERVERS, {"real": ServerSpec((sys.executable, str(FAKE_SERVER)), (".git",), env=env)})
        api.in_scope(LANG).values.set(LANGUAGE_SERVERS, ("real",))
        await api.workspaces.trust(Location.parse(root.as_uri()), TrustSource.COMMAND)

    return init


@pytest.mark.parametrize("stubborn", [False, True], ids=["cooperative", "stubborn"])
@async_test
async def test_real_process_stderr_kill_exit(tmp_path: Path, stubborn: bool) -> None:
    root = tmp_path / "ws"
    (root / ".git").mkdir(parents=True)
    (root / "a.tl").write_text("hello\n")
    child_pid = tmp_path / "child.pid"
    async with core(setup(root, stubborn=stubborn, child_pid=child_pid), attach=False) as (api, _):
        clients = api.service(Clients)
        b = await api.buffers.open(Location.parse((root / "a.tl").as_uri()))
        await until(lambda: bool(clients.for_buffer(b)))
        [c] = clients.for_buffer(b)
        pid = c.status.pid
        assert pid is not None and alive(pid)
        log = api.buffers.named(c.status.log)
        assert log is not None
        await until(lambda: "fake-server started" in str(log.text))
        params = HoverParams(text_document=TextDocumentIdentifier(uri=(root / "a.tl").as_uri()),
                             position=LspPosition(line=0, character=0))
        result = await c.request(HOVER, params, flush=b)
        assert isinstance(result, Hover) and result.contents == "real hover"
        await until(lambda: child_pid.exists() and child_pid.read_text().strip() != "")
        grandchild = int(child_pid.read_text())

        started = time.monotonic()
        await asyncio.wait_for(clients.stop(c.key), SHUTDOWN_SECONDS + EXIT_SECONDS + 3)
        took = time.monotonic() - started
        assert clients.all()[0].state is ClientState.STOPPED
        await until(lambda: not alive(pid), timeout=2)
        await until(lambda: not alive(grandchild), timeout=2)  # the whole process group goes
        if stubborn:
            assert took >= SHUTDOWN_SECONDS + EXIT_SECONDS - 0.1
        else:
            assert took < SHUTDOWN_SECONDS
