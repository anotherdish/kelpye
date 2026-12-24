"""The agents picker: the attached Agent Sessions kelpye didn't launch (the
assistant's Threads picker has those). The Agent Permissions picker: every
Agent Permission (runtime/agent_permissions.py) with its policy, the
``agent.permissions`` key and file that decided it, and the Agent Sessions
holding it for the session."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from typing import ClassVar

from kelpye.interfaces.commands import session_log_show
from kelpye.interfaces.runtime.agent import AgentSessionInfo
from kelpye_core_plugins.findandpick.interfaces import SOURCE, Entry, FindContext, Picker, Preview
from kelpye.interfaces.runtime.agent_permissions import Decision, PermissionKind
from kelpye.interfaces.ui.prompt import USER, Answerer
from kelpye_core_plugins.findandpick.implementations.pickers.workspaces import ago
from kelpye_core_plugins.findandpick.implementations.search import clean
from kelpye_core_plugins.findandpick.interfaces.commands import findandpick_agent_permissions, findandpick_agents

MAX_FACT_CHARS = 200
"""How much of a fact the agent or its process controls is shown."""


def _fact(value: object) -> str:
    return clean(str(value)[:MAX_FACT_CHARS])


class AgentsPicker(Picker[str]):
    """Each attached Agent Session kelpye didn't launch, by its label;
    picking one runs ``session-log-show``."""

    command = findandpick_agents
    short: ClassVar[str] = "agents"
    answerer: ClassVar[Answerer] = SOURCE  # a dispatcher (runtime/agent_permissions.py)

    def _sessions(self, ctx: FindContext) -> list[AgentSessionInfo]:
        return [s for s in ctx.api.agent_sessions() if s.thread is None]

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[str]]:
        now = datetime.now(UTC)
        for s in self._sessions(ctx):
            attached = f"attached {ago(datetime.fromtimestamp(s.attached_at, UTC), now)}"
            cwd = s.peer.cwd if s.peer is not None else None
            yield Entry(s.label, s.label, detail=f"{_fact(cwd)} · {attached}" if cwd else attached, match_detail=True)

    def preview(self, entry: Entry[str], ctx: FindContext) -> Preview | None:
        s = next((s for s in self._sessions(ctx) if s.label == entry.value), None)
        if s is None:
            return None
        lines = [s.label, "", f"Name: {_fact(s.name)} (self-reported)",
                 f"Version: {_fact(s.version or '-')} (self-reported)"]
        if s.peer is not None:
            lines.append(f"Pid: {s.peer.pid} (reported)")
            if s.peer.cwd:
                lines.append(f"Directory: {_fact(s.peer.cwd)} (reported)")
            if s.peer.parent_command:
                lines.append(f"Parent command: {_fact(' '.join(s.peer.parent_command))} (reported)")
        lines += [f"Attached: {datetime.fromtimestamp(s.attached_at).astimezone():%Y-%m-%d %H:%M:%S}",
                  f"Permissions held for the session: {', '.join(sorted(s.grants)) or 'none'}",
                  "", "Picking it shows its Agent Log."]
        return Preview(text="\n".join(lines) + "\n")

    async def act(self, action: str, entries: Sequence[Entry[str]], ctx: FindContext) -> bool:
        if action != "default":
            raise ValueError(f"{self.name} can't {action}")
        for e in entries:
            await ctx.api.commands.run(session_log_show.name, view=ctx.need_view(), chosen=True, session=e.value)
        return False


def _decided(d: Decision) -> str:
    if d.key is None:
        return f"{d.policy} (no agent.permissions key matches)"
    p = d.provenance
    where = "" if p is None else f" in {p.file}" if p.file else f" by {p.source}"
    return f"{d.policy} by {d.key!r}{where}"


_KINDS = {PermissionKind.COMMAND: "A Command", PermissionKind.TOOL: "An Agent Tool",
          PermissionKind.ACP: "A launched agent's own tool kind (advisory)"}


class AgentPermissionsPicker(Picker[str]):
    """Each Agent Permission with how it is decided and who holds it; picking
    one revokes it from every session holding it. Only the user's typing
    answers its prompt, and revoking goes through ``PluginApi.revoke``,
    which refuses an Agent Session."""

    command = findandpick_agent_permissions
    short: ClassVar[str] = "agent-permissions"
    answerer: ClassVar[Answerer] = USER

    def _holders(self, ctx: FindContext, permission: str) -> list[tuple[str, str]]:
        return [(s.owner, s.label) for s in ctx.api.agent_sessions() if permission in s.grants]

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[str]]:
        permissions = ctx.api.agent_permissions
        for info in sorted(permissions.all(), key=lambda s: s.name):
            held = self._holders(ctx, info.name)
            holders = f"  held by {', '.join(label for _, label in held)}" if held else ""
            yield Entry(info.name, info.name, detail=clean(f"{_decided(permissions.decide(info.name))}{holders}"))

    def preview(self, entry: Entry[str], ctx: FindContext) -> Preview | None:
        permissions = ctx.api.agent_permissions
        info = next((s for s in permissions.all() if s.name == entry.value), None)
        if info is None:
            return None
        held = self._holders(ctx, info.name)
        lines = [info.name, "", f"{_KINDS[info.kind]} provided by {info.provenance.source}: {info.consequence}",
                 f"Policy: {_decided(permissions.decide(info.name))}",
                 "Held for the session by: " + (", ".join(label for _, label in held) or "none")]
        if held:
            lines += ["", "Picking it revokes it from them; their later uses are checked again."]
        return Preview(text="\n".join(lines) + "\n")

    async def act(self, action: str, entries: Sequence[Entry[str]], ctx: FindContext) -> bool:
        if action != "default":
            raise ValueError(f"{self.name} can't {action}")
        for e in entries:
            for owner, _ in self._holders(ctx, e.value):
                try:
                    ctx.api.revoke(owner, e.value)
                except KeyError:
                    continue  # the session ended meanwhile
        return True
