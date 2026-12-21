"""lsp's answer to lang's ``ProviderGaps``: why each of a Buffer's servers
isn't answering a Request, and the commands that may help. Also how the
lsp commands word a server that didn't start."""

from __future__ import annotations

from collections.abc import Mapping

from kelpye.interfaces.core_defaults import TRUST_WORKSPACE
from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.provider import Handler
from kelpye.interfaces.text.buffer import Buffer
from kelpye_core_plugins.lang.interfaces.requests import Gap, ProviderGaps
from kelpye_core_plugins.lsp.interfaces import LANGUAGE_SERVERS, LSP_RESTART, LSP_START, PLUGIN
from kelpye_core_plugins.lsp.interfaces.client import (
    ClientKey,
    Clients,
    ClientState,
    ClientStatus,
    NotStarted,
    NotStartedReason,
)

WHY: Mapping[NotStartedReason, str] = {
    NotStartedReason.NO_ROOT: "no root (no root marker or Workspace, and it isn't single_file)",
    NotStartedReason.UNTRUSTED_DECLINED: "declined this session",
    NotStartedReason.NO_CLIENT_TO_ASK: "its Workspace isn't trusted and no Client showed the Buffer to ask in",
    NotStartedReason.UNKNOWN_SERVER: "not in lsp.servers",
    NotStartedReason.NOT_FOUND: "its program isn't on the Host",
    NotStartedReason.EXCLUDED_TYPE: "it doesn't open this Buffer Type",
    NotStartedReason.MASKED: "it never opens a secret's Buffer",
    NotStartedReason.NO_LOCATION: "the Buffer isn't a file's",
    NotStartedReason.LONE_CR: "the text holds a lone \\r, which servers read as a line break",
}
_ASK_AGAIN = (NotStartedReason.UNTRUSTED_DECLINED, NotStartedReason.NO_CLIENT_TO_ASK)


def where(root: Location) -> str:
    return str(root.path) if root.host == LOCAL else f"{root.host}:{root.path}"


def not_started(n: NotStarted) -> str:
    """``isn't running for /ws: declined this session``"""
    why = f"{n.detail} isn't on the Host" if n.reason is NotStartedReason.NOT_FOUND and n.detail else WHY[n.reason]
    return f"isn't running{f' for {where(n.root)}' if n.root is not None else ''}: {why}"


def _not_started(api: PluginApi, n: NotStarted, buffer: Buffer) -> Gap:
    trustable = api.workspaces.workspace_of(buffer.directory) is not None  # what workspace-trust trusts
    hints = ((TRUST_WORKSPACE, LSP_START) if trustable else (LSP_START,)) if n.reason in _ASK_AGAIN else ()
    return Gap(n.server, not_started(n), hints)


def _client(api: PluginApi, q: ProviderGaps, status: ClientStatus) -> Gap | None:
    server, reason = status.key.server, f" ({status.reason})" if status.reason else ""
    match status.state:
        case ClientState.RUNNING:
            info = next((i for i in api.describe_providers(q.request, q.buffer) if i.provider.name == server), None)
            if info is None:
                return Gap(server, f"is running but doesn't offer {q.request.name}")
            if info.excluded is not None:
                return Gap(server, f"is running but isn't asked for {q.request.name} ({info.excluded.value})")
            return None
        case ClientState.STARTING:
            return Gap(server, "is starting")
        case ClientState.STOPPING | ClientState.STOPPED:
            return Gap(server, f"is stopped{reason}", (LSP_START,))
        case ClientState.FAILED:
            return Gap(server, f"failed{reason}", (LSP_RESTART,))


def gaps(api: PluginApi, clients: Clients) -> Handler[tuple[Gap, ...]]:
    async def answer(q: ProviderGaps) -> tuple[Gap, ...] | None:
        buffer = q.buffer
        servers = api.settings.get(LANGUAGE_SERVERS, buffer)
        if not servers:
            return (Gap(PLUGIN, f"has no server for {buffer.type.label} Buffers ({LANGUAGE_SERVERS.name})"),)
        statuses = {s.key: s for s in clients.all()}
        explained: dict[str, ClientKey | NotStarted] = {e.server: e for e in clients.explain(buffer)}
        out: list[Gap] = []
        for server in servers:
            match explained.get(server):
                case None:
                    out.append(Gap(server, "is waiting to start"))
                case NotStarted() as n:
                    out.append(_not_started(api, n, buffer))
                case ClientKey() as key if (status := statuses.get(key)) is not None:
                    if (gap := _client(api, q, status)) is not None:
                        out.append(gap)
                case _:
                    pass
        return tuple(out) or None

    return ProviderGaps.answered_by(answer)
