"""A Client over a real Unix socket, whatever ``KELPYE_WIRE`` says: typing,
committed text, a Prompt answered with keys and cancelled with C-g, fed
keys, a clipboard read, and an Embed's asset download (ui/client.py
``serve`` and ``connect``).
"""

from __future__ import annotations

from kelpye.interfaces.ui.keymap import KeyBind

import asyncio
import hashlib
import shutil
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from kelpye.interfaces.runtime.command import CommandContext, command
from kelpye.interfaces.runtime.events import CommandFailed, CommandInvoked
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.client import (
    AssetChunk,
    AssetRequest,
    ClipboardRead,
    ClipboardText,
    EmbedOpen,
    OpenPage,
    TextInput,
    connect,
    serve,
    start_core,
)
from kelpye.interfaces.ui.embed import Asset, Page
from tests.unit.implementations.core.presentation_helpers import HELLO_EMBEDS, Recorder
from tests.unit.interfaces.harness import async_test, cmd, editing
from tests.unit.interfaces.ui.ui_helpers import client, start_prompt


@asynccontextmanager
async def over_socket() -> AsyncIterator[tuple[UserApi, Recorder]]:
    holder: dict[str, UserApi] = {}

    def init(api: UserApi) -> None:
        holder["api"] = api
        editing(api)

    d = Path(tempfile.mkdtemp(prefix="kelpye-", dir="/tmp"))
    core = await start_core(config_dir=None, init=init)
    server = await serve(core, d / "core.sock")
    remote = await connect(server.socket)
    rec = Recorder(await remote.attach(HELLO_EMBEDS))
    try:
        await rec.refresh()
        yield holder["api"], rec
    finally:
        await rec.close()
        await remote.close()
        await server.close()
        await core.close()
        shutil.rmtree(d, ignore_errors=True)


@async_test
async def test_typing() -> None:
    async with over_socket() as (api, d):
        await d.type("hello world")
        assert d.lines(client(api).view.id)[0] == "hello world"
        assert type(d.session).__module__ == "kelpye.implementations.wire.client"


@async_test
async def test_a_prompt_answered_with_keys() -> None:
    async with over_socket() as (api, d):
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Name: "))
        await d.type("ada")
        await d.press("RET")
        assert await asyncio.wait_for(task, 5) == "ada"


@async_test
async def test_reading_the_clipboard() -> None:
    async with over_socket() as (api, d):
        reading = asyncio.create_task(client(api).read_clipboard())
        await d.wait_for(lambda: bool(d.of(ClipboardRead)))
        await d.session.report(ClipboardText(d.of(ClipboardRead)[0].request, "pasted"))
        assert await asyncio.wait_for(reading, 5) == "pasted"


@async_test
async def test_downloading_an_embed_asset() -> None:
    data = bytes(range(256)) * 2048  # two chunks
    async with over_socket() as (api, d):
        e = api.embed(Page({"index.html": Asset(data, "text/html")}, "a page"))
        client(api).view.set_embed(e)
        await d.refresh()
        opened = d.of(EmbedOpen)[0]
        assert isinstance(opened.content, OpenPage)
        sha = opened.content.assets[0].sha256
        assert sha == hashlib.sha256(data).hexdigest()
        await d.session.report(AssetRequest(sha))
        await d.wait_for(lambda: sum(len(c.data) for c in d.of(AssetChunk)) >= len(data))
        assert b"".join(c.data for c in d.of(AssetChunk)) == data


@async_test
async def test_committed_text_of_one_code_point_runs_its_key_binding() -> None:
    async with over_socket() as (api, d):
        runs: list[str] = []

        def e_acute(ctx: CommandContext) -> None:
            runs.append(ctx.text or "")

        api.register_command(command("t-e-acute")(e_acute))
        api.keymap.bind(KeyBind("é", cmd("t-e-acute")))
        await d.send(TextInput("é"))
        assert runs == ["é"]


@async_test
async def test_c_g_cancels_a_command_parked_on_a_prompt_after_typing_into_it() -> None:
    async with over_socket() as (api, d):
        async def ask(ctx: CommandContext) -> None:
            await ctx.prompt.read_text("Name: ")

        api.register_command(command("t-ask")(ask))
        api.keymap.bind(KeyBind("C-c a", cmd("t-ask")))
        await d.press("C-c a")
        await d.type("abc")
        await d.press("C-g")
        failed = [r.event for r in api.events.recent(limit=10**6) if isinstance(r.event, CommandFailed)]
        assert [(f.command, f.cancelled) for f in failed] == [("t-ask", True)]


@async_test
async def test_fed_keys_are_attributed_to_the_feeding_child_in_the_event_log() -> None:
    async with over_socket() as (api, d):
        api.register_command(command("t-noop")(lambda: None))
        api.keymap.bind(KeyBind("C-c n", cmd("t-noop")))
        helper = api.child("helper", label="Helper")
        with helper.acting():
            await client(api).keyboard.feed("C-c n")
        invoked = [r for r in api.events.recent(limit=10**6)
                   if isinstance(r.event, CommandInvoked) and r.event.command == "t-noop"]
        assert [r.source for r in invoked] == ["user:helper"]
