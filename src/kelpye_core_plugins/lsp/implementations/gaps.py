"""lsp's answer to lang's ``ProviderGaps``: why each of a Buffer's servers
isn't answering a Request, and the commands that may help; and to the
core's ``WorkspaceTooling``: its clients for a Workspace or a Buffer. Also
how the lsp commands word a server that didn't start."""

from __future__ import annotations

from collections.abc import Mapping

from kelpye.interfaces.commands import workspace_trust
from kelpye.interfaces.hosts.host import HostUnavailable
from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.hosts.workspace import WorkspaceReasonKind, too_broad
from kelpye.interfaces.hosts.workspace_tooling import ToolStatus, WorkspaceTooling
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.provider import Handler
from kelpye.interfaces.text.buffer import Buffer
from kelpye_core_plugins.lang.interfaces.requests import Gap, ProviderGaps
from kelpye_core_plugins.lsp.interfaces import LANGUAGE_SERVERS, PLUGIN
from kelpye_core_plugins.lsp.interfaces.client import (
    ClientKey,
    Clients,
    ClientState,
    ClientStatus,
    NotStarted,
    NotStartedReason,
)
from kelpye_core_plugins.lsp.interfaces.commands import lsp_restart, lsp_start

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


def served(buffer: Buffer, root: Location) -> str | None:
    """Why ``buffer`` is with the client at ``root`` when that isn't its
    own Workspace's: ``adopted from /ws/foo.py``."""
    b = buffer.workspace_binding
    if b is None or b.kind is WorkspaceReasonKind.OWN or not root.is_within(b.workspace.root):
        return None
    if b.kind is WorkspaceReasonKind.CHOSEN:
        return f"chosen Workspace {where(b.workspace.root)}"
    return f"adopted from {where(b.referrer if b.referrer is not None else b.workspace.root)}"


def not_started(n: NotStarted) -> str:
    """``isn't running for /ws: declined this session``"""
    why = f"{n.detail} isn't on the Host" if n.reason is NotStartedReason.NOT_FOUND and n.detail else WHY[n.reason]
    return f"isn't running{f' for {where(n.root)}' if n.root is not None else ''}: {why}"


async def _not_started(api: PluginApi, n: NotStarted, buffer: Buffer) -> Gap:
    """Trust is the server root's: workspace-trust, whose default is this
    Buffer's effective Workspace (an adopted file's is the one it was reached
    from), helps when that Workspace covers the root and may be trusted."""
    trustable = False
    binding = buffer.workspace_binding
    if n.reason in _ASK_AGAIN and n.root is not None and binding is not None and n.root.is_within(binding.workspace.root):
        try:
            trustable = not too_broad(binding.workspace.root.path, (await api.host(n.root.host)).home)
        except HostUnavailable:
            pass
    hints = ((workspace_trust.name, lsp_start.name) if trustable else (lsp_start.name,)) if n.reason in _ASK_AGAIN else ()
    why = served(buffer, n.root) if n.root is not None else None
    return Gap(n.server, not_started(n) + (f" ({why})" if why else ""), hints)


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
            return Gap(server, "is starting", starting=True)
        case ClientState.STOPPING | ClientState.STOPPED:
            return Gap(server, f"is stopped{reason}", (lsp_start.name,))
        case ClientState.FAILED:
            return Gap(server, f"failed{reason}", (lsp_restart.name,))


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
                    out.append(Gap(server, "is waiting to start", starting=True))
                case NotStarted() as n:
                    out.append(await _not_started(api, n, buffer))
                case ClientKey() as key if (status := statuses.get(key)) is not None:
                    if (gap := _client(api, q, status)) is not None:
                        out.append(gap)
                case _:
                    pass
        return tuple(out) or None

    return ProviderGaps.answered_by(answer)


def tooling(clients: Clients) -> Handler[tuple[ToolStatus, ...]]:
    """``WorkspaceTooling``: the clients at or beneath the root, or, for a
    Buffer, each of its servers' client or why it has none."""

    async def answer(q: WorkspaceTooling) -> tuple[ToolStatus, ...] | None:
        statuses = {s.key: s for s in clients.all()}
        if q.buffer is None:
            out = [ToolStatus(s.key.server, s.key.root, s.state.value + (f" ({s.reason})" if s.reason else ""))
                   for s in statuses.values() if s.key.root.is_within(q.root)]
            return tuple(out) or None
        found: list[ToolStatus] = []
        for e in clients.explain(q.buffer):
            if isinstance(e, NotStarted):
                found.append(ToolStatus(e.server, e.root, not_started(e)))
            else:
                status = statuses.get(e)
                state = status.state.value if status is not None else "waiting to start"
                found.append(ToolStatus(e.server, e.root, state, served(q.buffer, e.root)))
        return tuple(found) or None

    return WorkspaceTooling.answered_by(answer)
