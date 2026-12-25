"""The sessions picker: every Agent Session, live or kept, and, on demand, the
sessions each agent keeps itself for the search root (``AgentSessions.kept_by``),
one page per pick of its "more from" entry. Picking one opens its Buffer, or,
for one attached from outside, its Agent Log; picking an agent's own session
adopts it. What an agent says about itself is marked so: any may call itself
by the name of one of yours."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import ClassVar

from kelpye.interfaces.commands import session_log_show, session_stop
from kelpye.interfaces.hosts.location import Location, where
from kelpye.interfaces.runtime.agent_sessions import (
    AcpSessionInfo,
    AgentSessionInfo,
    LaunchRefused,
    SessionId,
    clean_title,
)
from kelpye.interfaces.ui.prompt import Answerer
from kelpye_core_plugins.assistant.implementations.asking import refusal
from kelpye_core_plugins.assistant.implementations.modeline import STATES
from kelpye_core_plugins.assistant.interfaces.commands import assistant, assistant_delete, assistant_sessions_pick
from kelpye_core_plugins.evil.interfaces import INSERT, NORMAL
from kelpye_core_plugins.findandpick.interfaces import (
    SOURCE,
    Entry,
    FindContext,
    KeyTable,
    Picker,
    PickerConfig,
    Preview,
    keys_field,
)


@dataclass(frozen=True, slots=True)
class More:
    """The next page of ``server``'s own sessions."""

    server: str


@dataclass(frozen=True, slots=True)
class Kept:
    """``server``'s own session ``acp_session``, not yet one here."""

    server: str
    acp_session: str


type Value = SessionId | More | Kept


@dataclass
class _Page:
    sessions: list[AcpSessionInfo] = field(default_factory=list)
    cursor: str | None = None


@dataclass(frozen=True)
class SessionsConfig(PickerConfig):
    keys: KeyTable = keys_field({NORMAL: {"d d": "delete", "c c": "stop", "g l": "log"},
                                 INSERT: {"M-d": "delete", "M-c": "stop", "M-l": "log"}})


class SessionsPicker(Picker[Value]):
    command = assistant_sessions_pick
    short: ClassVar[str] = "sessions"
    answerer: ClassVar[Answerer] = SOURCE  # a dispatcher (runtime/agent_permissions.py)
    Config: ClassVar[type[PickerConfig]] = SessionsConfig

    def __init__(self, config: PickerConfig) -> None:
        super().__init__(config)
        self.pages: dict[tuple[str, Location], _Page] = {}

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[Value]]:
        sessions = ctx.api.agent_sessions
        root = Location(ctx.host.id, ctx.root)
        known: set[tuple[str, str]] = set()
        for info in sessions.all():
            at = where(info.directory)
            if info.conversation is None:
                yield Entry(info.label, info.id, detail=clean_title(f"attached from outside · {at}"))
                continue
            known.update((info.name, s) for s in info.conversation.acp_sessions)
            yield Entry(info.title or "(untitled)", info.id,
                        detail=clean_title(f"{info.name} · {STATES[info.state]} · {at}"))
        for server in sessions.servers():
            page = self.pages.get((server, root))
            for s in page.sessions if page is not None else ():
                if (server, s.acp_session) not in known:
                    yield Entry(s.title or clean_title(s.acp_session), Kept(server, s.acp_session),
                                detail=clean_title(f"{server}'s session · {s.updated or ''}"))
            if page is None or page.cursor is not None:
                yield Entry(f"more from {server}…", More(server), detail=f"sessions {server} keeps for {ctx.root}")

    def preview(self, entry: Entry[Value], ctx: FindContext) -> Preview | None:
        if isinstance(entry.value, (More, Kept)):
            return None
        info = ctx.api.agent_sessions.get(entry.value)
        return Preview(text="\n".join(described(info)) + "\n") if info is not None else None

    async def act(self, action: str, entries: Sequence[Entry[Value]], ctx: FindContext) -> bool:
        sessions = ctx.api.agent_sessions
        root = Location(ctx.host.id, ctx.root)
        keep = False
        for e in entries:
            v = e.value
            try:
                if isinstance(v, More):
                    page = self.pages.setdefault((v.server, root), _Page())
                    got = await sessions.kept_by(v.server, directory=root, cursor=page.cursor)
                    page.sessions.extend(got.sessions)
                    page.cursor = got.cursor
                    keep = True
                elif isinstance(v, Kept):
                    info = await sessions.adopt(v.server, v.acp_session, directory=root)
                    await self._run(ctx, assistant.name, info.id)
                else:
                    outside = (info := sessions.get(v)) is not None and info.conversation is None
                    command = {"default": session_log_show.name if outside else assistant.name,
                               "stop": session_stop.name, "log": session_log_show.name,
                               "delete": assistant_delete.name}.get(action)
                    if command is None:
                        raise ValueError(f"{self.name} can't {action}")
                    if action == "stop" and info is not None and info.live is None:
                        await sessions.stop(v)  # it may be starting; session-stop knows only live ones
                    else:
                        await self._run(ctx, command, v)
                    keep = keep or action in ("stop", "delete")
            except LaunchRefused as refused:
                assert isinstance(v, (More, Kept))
                raise ValueError(refusal(v.server, refused)) from None
        return keep

    @staticmethod
    async def _run(ctx: FindContext, command: str, id: SessionId) -> None:
        await ctx.api.commands.run(command, view=ctx.need_view(), chosen=True, session=id)


def described(info: AgentSessionInfo) -> list[str]:
    """What the preview says of ``info``."""
    outside = info.conversation is None
    lines = [info.label, "", f"State: {STATES[info.state]}",
             f"Name: {clean_title(info.name)}{' (self-reported)' if outside else ''}"]
    if outside:
        lines.append(f"Version: {clean_title(info.version) or '-'} (self-reported)")
    elif info.title is not None:
        lines.append(f"Title: {info.title} (the agent's)")
    lines.append(f"Directory: {clean_title(where(info.directory))}")
    if info.live is not None:
        if (peer := info.live.peer) is not None:
            lines.append(f"Pid: {peer.pid} (reported)")
            if peer.parent_command:
                lines.append(f"Parent command: {clean_title(' '.join(peer.parent_command))} (reported)")
        lines += [f"Live since: {datetime.fromtimestamp(info.live.attached_at).astimezone():%Y-%m-%d %H:%M:%S}",
                  f"Permissions held: {', '.join(sorted(info.live.grants)) or 'none'}"]
    if outside:
        lines += ["", "Picking it shows its Agent Log. Stopping it disconnects it; its process goes on."]
    return lines


__all__ = ["Kept", "More", "SessionsPicker", "Value"]
