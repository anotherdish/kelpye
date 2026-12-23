"""The lsp Commands (lsp/interfaces/__init__.py). Each acts on the run's
View's Buffer; ``server`` narrows it to one of the Buffer's servers."""

from __future__ import annotations

from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.declaration import implements
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.notification import Level
from kelpye_core_plugins.lsp.implementations.gaps import not_started, served
from kelpye_core_plugins.lsp.implementations.log import clean
from kelpye_core_plugins.lsp.interfaces import LANGUAGE_SERVERS
from kelpye_core_plugins.lsp.interfaces import commands as declared
from kelpye_core_plugins.lsp.interfaces.client import ClientKey, Clients, NotStarted

LISTING = "*lsp-servers*"


def register(api: PluginApi, clients: Clients) -> None:
    def servers(buffer: Buffer, server: str | None) -> tuple[str, ...]:
        names = api.settings.get(LANGUAGE_SERVERS, buffer)
        if server is not None and server not in names:
            raise ValueError(f"{buffer.name} isn't opened with {server} (lsp.language_servers)")
        return names if server is None else (server,)

    def keys(buffer: Buffer, server: str | None) -> list[ClientKey]:
        wanted = servers(buffer, server)
        return [e for e in clients.explain(buffer) if isinstance(e, ClientKey) and e.server in wanted]

    @implements(declared.lsp_servers_show)
    def lsp_servers(ctx: CommandContext) -> str:
        buffer = ctx.view.buffer if ctx.has_client else None
        text = _render(clients, buffer)
        b = api.buffers.named(LISTING)
        if b is None:
            b = api.buffers.create(LISTING, text=text, read_only=True)
        else:
            last = b.text.line_count - 1
            b.apply([TextEdit(Range(Position(0, 0), Position(last, len(b.text.line(last)))), text)])
        if ctx.has_client and ctx.view.buffer is not b:
            ctx.view.show(b)
        return b.name

    @implements(declared.lsp_start)
    async def lsp_start(ctx: CommandContext, server: str | None) -> None:
        buffer = ctx.view.buffer
        refused = [r for name in servers(buffer, server)
                   if isinstance(r := await clients.start(name, buffer, ctx.view), NotStarted)]
        if refused:
            api.notifications.notify(clean("; ".join(f"{r.server} {not_started(r)}" for r in refused)),
                                     Level.WARNING, title="Language servers not started")

    @implements(declared.lsp_stop)
    async def lsp_stop(ctx: CommandContext, server: str | None) -> None:
        for key in keys(ctx.view.buffer, server):
            await clients.stop(key)

    @implements(declared.lsp_restart)
    async def lsp_restart(ctx: CommandContext, server: str | None) -> None:
        buffer = ctx.view.buffer
        running = {k.server: k for k in keys(buffer, server)}
        for name in servers(buffer, server):
            if name in running:
                await clients.restart(running[name])
            else:
                await clients.start(name, buffer, ctx.view)

    for fn in (lsp_servers, lsp_start, lsp_stop, lsp_restart):
        api.register_command(fn)


def _render(clients: Clients, buffer: Buffer | None) -> str:
    lines = ["No Buffer."] if buffer is None else [
        f"Buffer {buffer.name}:", *(_entry(buffer, e) for e in clients.explain(buffer))]
    statuses = clients.all()
    lines += ["", "Clients:" if statuses else "No clients."]
    for s in statuses:
        lines += [
            f"  {s.key.server} on {s.key.host} at {s.key.root.path}: {s.state.value}"
            + (f" ({s.reason})" if s.reason else ""),
            f"    command: {' '.join(s.command) if s.command is not None else 'not resolved'}",
            f"    pid {s.pid}, {s.restarts} restarts, {s.documents} documents, log {s.log}",
        ]
    return clean("\n".join(lines) + "\n")


def _entry(buffer: Buffer, e: ClientKey | NotStarted) -> str:
    if isinstance(e, NotStarted):
        return f"  {e.server} {not_started(e)}"
    why = served(buffer, e.root)
    return f"  {e.server}: open with the client at {e.root.path}" + (f" ({why})" if why else "")
