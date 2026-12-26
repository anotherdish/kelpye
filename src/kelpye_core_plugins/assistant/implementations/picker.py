"""The sessions picker: the live Agent Sessions, and each harness's own list of
earlier conversations. What an agent from outside says about itself is marked
so: any may call itself by the name of one of yours."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import ClassVar

from kelpye.interfaces.commands import session_log_show, session_stop
from kelpye.interfaces.hosts.location import where
from kelpye.interfaces.runtime.agent_sessions import AgentSessionInfo, SessionId, clean_title
from kelpye.interfaces.ui.prompt import Answerer
from kelpye_core_plugins.assistant.interfaces import HARNESSES
from kelpye_core_plugins.assistant.interfaces.commands import assistant, assistant_new, assistant_sessions_pick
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
class Resume:
    """The harness ``name``'s own list of earlier conversations."""

    name: str


type Value = SessionId | Resume


@dataclass(frozen=True)
class SessionsConfig(PickerConfig):
    keys: KeyTable = keys_field({NORMAL: {"c c": "stop", "g l": "log"}, INSERT: {"M-c": "stop", "M-l": "log"}})


class SessionsPicker(Picker[Value]):
    command = assistant_sessions_pick
    short: ClassVar[str] = "sessions"
    answerer: ClassVar[Answerer] = SOURCE  # a dispatcher (runtime/agent_permissions.py)
    Config: ClassVar[type[PickerConfig]] = SessionsConfig

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[Value]]:
        for s in reversed(ctx.api.agent_sessions.live()):
            how = state_of(s) if s.launched else "attached from outside"
            yield Entry(s.label, s.id, detail=clean_title(f"{how} · {where(s.directory)}"))
        for name, harness in ctx.api.settings.get(HARNESSES).items():
            if harness.resume is not None:
                yield Entry(f"resume from {name}…", Resume(name), detail=f"conversations {name} keeps itself")

    def preview(self, entry: Entry[Value], ctx: FindContext) -> Preview | None:
        info = ctx.api.agent_sessions.get(entry.value) if not isinstance(entry.value, Resume) else None
        return Preview(text="\n".join(described(info)) + "\n") if info is not None else None

    async def act(self, action: str, entries: Sequence[Entry[Value]], ctx: FindContext) -> bool:
        run, view = ctx.api.commands.run, ctx.need_view()
        for v in (e.value for e in entries):
            if isinstance(v, Resume):
                if action != "default":
                    raise ValueError(f"can't {action} that: it isn't running")
                await run(assistant_new.name, view=view, chosen=True, harness=v.name, resume=True)
                continue
            info = ctx.api.agent_sessions.get(v)
            if info is None:
                continue  # it ended while the picker was open
            match action:
                case "default":
                    command = assistant.name if info.launched else session_log_show.name
                case "stop":
                    command = session_stop.name
                case "log":
                    command = session_log_show.name
                case _:
                    raise ValueError(f"{self.name} can't {action}")
            await run(command, view=view, chosen=True, session=v)
        return action == "stop"


def state_of(info: AgentSessionInfo) -> str:
    return info.state.value.replace("-", " ") if info.state is not None else "running"


def described(info: AgentSessionInfo) -> list[str]:
    """What the preview says of ``info``."""
    outside = "" if info.launched else " (self-reported)"
    lines = [info.label, "", f"Name: {clean_title(info.name)}{outside}"]
    if not info.launched:
        lines.append(f"Version: {clean_title(info.version) or '-'}{outside}")
    else:
        lines.append(f"State: {state_of(info)}")
    lines.append(f"Directory: {clean_title(where(info.directory))}")
    if (peer := info.peer) is not None:
        lines.append(f"Pid: {peer.pid} (reported)")
        if peer.parent_command:
            lines.append(f"Parent command: {clean_title(' '.join(peer.parent_command))} (reported)")
    lines += [f"Live since: {datetime.fromtimestamp(info.attached_at).astimezone():%Y-%m-%d %H:%M:%S}",
              f"Permissions held: {', '.join(sorted(info.grants)) or 'none'}"]
    if info.mcp_servers:
        lines.append(f"Can also use: {', '.join(info.mcp_servers)}")
    if not info.launched:
        lines += ["", "Picking it shows its Agent Log. Stopping it disconnects it; its process goes on."]
    return lines


__all__ = ["Resume", "SessionsPicker", "Value"]
