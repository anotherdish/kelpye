"""The ``agent-lsp-servers-list`` Agent Tool."""

from __future__ import annotations

from typing import ClassVar

from kelpye.interfaces.runtime.agent import AgentTool, ToolContext
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.ui.agent import Json, JsonObject, ToolResult
from kelpye_core_plugins.lsp.implementations.gaps import not_started
from kelpye_core_plugins.lsp.interfaces import AGENT_LSP_SERVERS
from kelpye_core_plugins.lsp.interfaces.client import ClientKey, Clients, ClientStatus


def listing(clients: Clients, buffer: Buffer | None) -> dict[str, Json]:
    """``buffer``'s servers (the client each is open with, or why not) and every client."""
    servers: list[Json] = []
    for entry in clients.explain(buffer) if buffer is not None else ():
        if isinstance(entry, ClientKey):
            servers.append({"server": entry.server, "client": _key(entry)})
        else:
            servers.append({"server": entry.server, "not_started": entry.reason.value, "detail": entry.detail,
                            "why": not_started(entry)})
    return {"buffer": buffer.name if buffer is not None else None, "servers": servers,
            "clients": [_status(s) for s in clients.all()]}


def _key(key: ClientKey) -> dict[str, Json]:
    return {"server": key.server, "host": key.host, "root": str(key.root.path)}


def _status(s: ClientStatus) -> dict[str, Json]:
    return {**_key(s.key), "state": s.state.value, "reason": s.reason, "pid": s.pid, "restarts": s.restarts,
            "documents": s.documents, "log": s.log, "command": list(s.command) if s.command is not None else None}


class ServersTool(AgentTool):
    name: ClassVar[str] = AGENT_LSP_SERVERS
    description: ClassVar[str] = (
        "List the language servers of the current Buffer (with why any isn't running) and every "
        "client: server, host, root, state, reason, resolved command, pid, restarts, documents and log Buffer.")
    read_only: ClassVar[bool] = True

    async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
        return ToolResult.json(listing(ctx.api.service(Clients), ctx.view.buffer if ctx.view is not None else None))
