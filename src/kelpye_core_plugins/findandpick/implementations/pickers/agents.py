"""The Agent Scopes picker: every Agent Scope (runtime/agent_scopes.py) with
its policy, the ``agent.scopes`` key and file that decided it, and the
Agent Sessions holding it for the session."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import ClassVar

from kelpye.interfaces.plugins.findandpick import Entry, FindContext, Picker, Preview
from kelpye.interfaces.runtime.agent_scopes import Decision
from kelpye.interfaces.ui.prompt import USER, Answerer
from kelpye_core_plugins.findandpick.implementations.search import clean


def _decided(d: Decision) -> str:
    if d.key is None:
        return f"{d.policy} (no agent.scopes key matches)"
    p = d.provenance
    where = "" if p is None else f" in {p.file}" if p.file else f" by {p.source}"
    return f"{d.policy} by {d.key!r}{where}"


class AgentScopesPicker(Picker[str]):
    """Each Agent Scope with how it is decided and who holds it; picking
    one revokes it from every session holding it. Only the user's typing
    answers its prompt, and revoking goes through ``PluginApi.revoke``,
    which refuses an Agent Session."""

    name: ClassVar[str] = "findandpick-agent-scopes"
    description: ClassVar[str] = "Agent Scopes: policy, deciding key and file, holders; picking one revokes it"
    answerer: ClassVar[Answerer] = USER

    def _holders(self, ctx: FindContext, scope: str) -> list[tuple[str, str]]:
        return [(s.owner, s.label) for s in ctx.api.agent_sessions() if scope in s.grants]

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[str]]:
        scopes = ctx.api.agent_scopes
        for info in sorted(scopes.all(), key=lambda s: s.name):
            held = self._holders(ctx, info.name)
            holders = f"  held by {', '.join(label for _, label in held)}" if held else ""
            yield Entry(info.name, info.name, detail=clean(f"{_decided(scopes.decide(info.name))}{holders}"))

    def preview(self, entry: Entry[str], ctx: FindContext) -> Preview | None:
        scopes = ctx.api.agent_scopes
        info = next((s for s in scopes.all() if s.name == entry.value), None)
        if info is None:
            return None
        held = self._holders(ctx, info.name)
        lines = [info.name, "", f"A {info.kind} provided by {info.provenance.source}: {info.consequence}",
                 f"Policy: {_decided(scopes.decide(info.name))}",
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
