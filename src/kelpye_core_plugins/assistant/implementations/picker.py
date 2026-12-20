"""The Threads picker: open and kept Threads, and, on demand, the sessions
each agent keeps for the search root (``AgentThreads.remote``), one page per
pick of its "more from" entry. Picking a Thread opens it; ``resume``,
``close`` and ``delete`` run those Commands; picking an agent's session
adopts it as a new Thread."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import ClassVar

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.agent_threads import LaunchRefused, RemoteSession, ThreadId, clean_title
from kelpye_core_plugins.assistant.implementations.modeline import STATES
from kelpye_core_plugins.assistant.interfaces import CLOSE, DELETE, OPEN, RESUME, THREADS
from kelpye_core_plugins.evil.interfaces import INSERT, NORMAL
from kelpye_core_plugins.findandpick.interfaces import Entry, FindContext, KeyTable, Picker, PickerConfig, keys_field


@dataclass(frozen=True, slots=True)
class More:
    """The next page of ``server``'s own sessions."""

    server: str


@dataclass(frozen=True, slots=True)
class Remote:
    """``server``'s session ``session``, not yet a Thread."""

    server: str
    session: str


type Value = ThreadId | More | Remote

ACTIONS = {"default": OPEN, "resume": RESUME, "close": CLOSE, "delete": DELETE}


@dataclass
class _Page:
    sessions: list[RemoteSession] = field(default_factory=list)
    cursor: str | None = None


@dataclass(frozen=True)
class ThreadsConfig(PickerConfig):
    keys: KeyTable = keys_field({NORMAL: {"d d": "delete", "c c": "close", "r r": "resume"},
                                 INSERT: {"M-d": "delete", "M-c": "close", "M-r": "resume"}})


class ThreadsPicker(Picker[Value]):
    name: ClassVar[str] = THREADS
    short: ClassVar[str] = "threads"
    description: ClassVar[str] = ("Assistant threads: RET opens, rr resumes, cc closes, dd deletes; "
                                  "more from an agent lists its own sessions to adopt")
    Config: ClassVar[type[PickerConfig]] = ThreadsConfig

    def __init__(self, config: PickerConfig) -> None:
        super().__init__(config)
        self.pages: dict[tuple[str, Location], _Page] = {}

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[Value]]:
        threads = ctx.api.agent_threads
        root = Location(ctx.host.id, ctx.root)
        known: set[tuple[str, str]] = set()
        for info in threads.threads():
            if info.acp_session is not None:
                known.add((info.server, info.acp_session))
            title = info.title or "(untitled)"
            yield Entry(title, info.id, detail=clean_title(f"{info.server} · {STATES[info.state]} · {info.cwd.path}"))
        for server in threads.servers():
            page = self.pages.get((server, root))
            for s in page.sessions if page is not None else ():
                if (server, s.acp_session) not in known:
                    yield Entry(s.title or clean_title(s.acp_session), Remote(server, s.acp_session),
                                detail=clean_title(f"{server}'s session · {s.updated or ''}"))
            if page is None or page.cursor is not None:
                yield Entry(f"more from {server}…", More(server), detail=f"sessions {server} keeps for {ctx.root}")

    async def act(self, action: str, entries: Sequence[Entry[Value]], ctx: FindContext) -> bool:
        api = ctx.api
        threads = api.agent_threads
        root = Location(ctx.host.id, ctx.root)
        keep = False
        for e in entries:
            v = e.value
            try:
                if isinstance(v, More):
                    page = self.pages.setdefault((v.server, root), _Page())
                    got = await threads.remote(v.server, cwd=root, cursor=page.cursor)
                    page.sessions.extend(got.sessions)
                    page.cursor = got.cursor
                    keep = True
                elif isinstance(v, Remote):
                    info = await threads.adopt(v.server, v.session, cwd=root)
                    await api.commands.run(OPEN, view=ctx.view, thread=info.id)
                else:
                    command = ACTIONS.get(action)
                    if command is None:
                        raise ValueError(f"{self.name} can't {action}")
                    await api.commands.run(command, view=ctx.view, thread=v)
                    keep = keep or action != "default"
            except LaunchRefused as refused:
                raise ValueError(str(refused)) from None
        return keep


__all__ = ["More", "Remote", "ThreadsPicker", "Value"]
