"""lsp answers ``ProviderGaps`` as the Provider ``lsp``: for each of the
Buffer's servers that can't answer the Request, why, with the commands
that may help; that no server is set for the Buffer's type; nothing for a
running server that offers it."""

from __future__ import annotations

from kelpye.interfaces.commands import workspace_trust
from kelpye.interfaces.hosts.workspace import TrustChoice
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye_core_plugins.lang.interfaces.commands import lang_definition_goto
from kelpye_core_plugins.lang.interfaces.requests import Declaration, Definition, Gap, ProviderGaps
from kelpye_core_plugins.lsp.interfaces import ServerSpec
from kelpye_core_plugins.lsp.interfaces.client import Clients
from kelpye_core_plugins.lsp.interfaces.commands import lsp_start
from tests.unit.fakes.lsp import SERVER, TEXT_SYNC, LspHost, ask, at, lsp_setup, opened
from tests.unit.interfaces.harness import Driver, async_test, core, view
from tests.unit.interfaces.ui.ui_helpers import client, until
from tests.unit.kelpye_core_plugins.lang.interfaces.lang_harness import notified

CAPS = {"textDocumentSync": TEXT_SYNC, "definitionProvider": True}


async def gaps(api: UserApi, b: Buffer, kind: type = Definition) -> tuple[Gap, ...] | None:
    return await ask(api, ProviderGaps(buffer=b, request=kind))


async def declined(api: UserApi, d: Driver) -> Buffer:
    """/ws/a.tl shown, and starting its server declined."""
    b = await api.buffers.open(at("/ws/a.tl"))
    view(api).show(b)
    prompt = client(api).prompt
    await until(lambda: prompt.active is not None)
    assert prompt.active is not None
    prompt.select([c.value for c in prompt.active.candidates].index(TrustChoice.DONT))
    await d.press("RET")
    await until(lambda: bool(api.service(Clients).explain(b)))
    return b


@async_test
async def test_running_server_gap_only_for_what_it_doesnt_offer() -> None:
    host = LspHost(capabilities=CAPS)
    async with core(lsp_setup(host), attach=False) as (api, _):
        b, _ = await opened(api, host)
        assert await gaps(api, b) is None
        assert await gaps(api, b, Declaration) == (Gap(SERVER, "is running but doesn't offer declaration"),)


@async_test
async def test_declined_names_root_and_commands() -> None:
    host = LspHost()
    async with core(lsp_setup(host, trusted=False)) as (api, d):
        assert d is not None
        b = await declined(api, d)
        assert await gaps(api, b) == (
            Gap(SERVER, "isn't running for fake:/ws: declined this session", (workspace_trust.name, lsp_start.name)),)


@async_test
async def test_declined_definition_says_why() -> None:
    host = LspHost()
    async with core(lsp_setup(host, trusted=False)) as (api, d):
        assert d is not None
        await declined(api, d)
        await api.commands.run(lang_definition_goto)
        assert notified(api)[-1] == (f"No definition: {SERVER} isn't running for fake:/ws: declined this session "
                                     f"(try {workspace_trust.name} or {lsp_start.name})")


@async_test
async def test_program_not_found() -> None:
    host = LspHost()
    spec = ServerSpec(("missing-ls",), (".git",), env={"PATH": "/usr/bin"})
    async with core(lsp_setup(host, spec), attach=False) as (api, _):
        b = await api.buffers.open(at("/ws/a.tl"))
        await until(lambda: bool(api.service(Clients).explain(b)))
        assert await gaps(api, b) == (Gap(SERVER, "isn't running for fake:/ws: missing-ls isn't on the Host"),)


@async_test
async def test_no_server_for_the_type() -> None:
    host = LspHost({"/": None, "/ws": None, "/ws/.git": None, "/ws/notes.txt": b"x\n"})
    async with core(lsp_setup(host), attach=False) as (api, _):
        b = await api.buffers.open(at("/ws/notes.txt"))
        assert await gaps(api, b) == (
            Gap("lsp", f"has no server for {b.type.label} Buffers (lsp.language_servers)"),)


LIBS = {"/": None, "/ws": None, "/ws/.git": None, "/ws/a.tl": b"a\n", "/lib": None, "/lib/x.tl": b"x\n"}


@async_test
async def test_an_adopted_buffer_running_with_its_referrers_server_has_no_gap() -> None:
    host = LspHost(LIBS, capabilities=CAPS)
    async with core(lsp_setup(host), attach=False) as (api, _):
        a, _ = await opened(api, host)
        x = await api.buffers.open(at("/lib/x.tl"), context=a)
        await until(lambda: bool(api.service(Clients).for_buffer(x)))
        assert await gaps(api, x) is None


@async_test
async def test_an_adopted_buffer_declined_with_its_referrer_offers_trusting_the_referrers_workspace() -> None:
    """workspace-trust without a root trusts this Buffer's effective
    Workspace, its referrer's, whose root the server runs at
    (test_workspace_commands)."""
    host = LspHost(LIBS)
    async with core(lsp_setup(host, trusted=False)) as (api, d):
        assert d is not None
        a = await declined(api, d)
        x = await api.buffers.open(at("/lib/x.tl"), context=a)
        await until(lambda: bool(api.service(Clients).explain(x)))
        assert await gaps(api, x) == (Gap(
            SERVER, "isn't running for fake:/ws: declined this session (adopted from fake:/ws/a.tl)",
            (workspace_trust.name, lsp_start.name)),)
