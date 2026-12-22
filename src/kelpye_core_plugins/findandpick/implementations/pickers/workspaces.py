"""The Workspace pickers: known Workspaces (saved records, open ones), then
those ``Workspaces.scan`` finds beneath ``workspace.search_roots``; and the
favorites alone. Picking runs ``workspace-open``; the select, favorite, trust
and untrust actions run the core's Commands, each as a chosen run, so an Agent
Session driving the picker is checked by its Agent Permissions for each."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import ClassVar

from kelpye.interfaces import core_settings
from kelpye.interfaces.core_defaults import (
    LIST_FAVORITE_WORKSPACES,
    LIST_WORKSPACES,
    OPEN_WORKSPACE,
    SELECT_WORKSPACE,
    TOGGLE_FAVORITE_WORKSPACE,
    TRUST_WORKSPACE,
    UNTRUST_WORKSPACE,
)
from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.hosts.workspace import WorkspaceRecord
from kelpye.interfaces.ui.prompt import Answerer
from kelpye_core_plugins.evil.interfaces import INSERT, NORMAL
from kelpye_core_plugins.findandpick.implementations.search import clean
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

ACTIONS = {"favorite": TOGGLE_FAVORITE_WORKSPACE, "trust": TRUST_WORKSPACE, "untrust": UNTRUST_WORKSPACE}
"""The actions that keep the picker open, and the Command each runs with ``root=``."""
CLOSING = {"default": OPEN_WORKSPACE, "select": SELECT_WORKSPACE}
"""The actions that close it, likewise."""


def ago(when: datetime, now: datetime) -> str:
    seconds = max(0, int((now - when).total_seconds()))
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{seconds // size}{unit} ago"
    return "just now"


def shown(root: Location, home: PurePosixPath) -> str:
    """``~/src/a`` for a local root under home, ``host:/p`` for a remote one."""
    text = str(root.path)
    if root.path.is_relative_to(home) and root.path != home:
        text = "~/" + str(root.path.relative_to(home))
    elif root.path == home:
        text = "~"
    return text if root.host == LOCAL else f"{root.host}:{text}"


@dataclass(frozen=True)
class WorkspacesConfig(PickerConfig):
    keys: KeyTable = keys_field({NORMAL: {"s": "select", "f": "favorite", "t": "trust", "T": "untrust"},  # noqa: RUF009 - a field()
                                 INSERT: {"M-s": "select", "M-f": "favorite", "M-t": "trust",
                                          "M-u": "untrust"}})


class WorkspacesPicker(Picker[Location]):
    """Workspaces: favorites, trusted, recently visited and open ones first,
    then those found beneath ``workspace.search_roots``, each with its state
    (``★ trusted · 2d ago``). Picking one opens it (workspace-open); ``s``
    (normal state; ``M-s`` while typing) only makes it Current
    (workspace-select); ``f``, ``t`` and ``T`` (``M-f``, ``M-t``, ``M-u``)
    toggle favorite, trust and untrust it."""

    name: ClassVar[str] = LIST_WORKSPACES
    short: ClassVar[str] = "workspaces"
    description: ClassVar[str] = "Workspaces, known first then found; s select, f favorite, t trust, T untrust"
    answerer: ClassVar[Answerer] = SOURCE  # a dispatcher (runtime/agent_permissions.py)
    Config: ClassVar[type[PickerConfig]] = WorkspacesConfig
    favorites_only: ClassVar[bool] = False

    def _known(self, ctx: FindContext, records: Mapping[Location, WorkspaceRecord]) -> list[Location]:
        ws = ctx.api.workspaces
        epoch = datetime.min.replace(tzinfo=UTC)

        def order(root: Location) -> tuple[bool, bool, float]:
            r = records[root]
            return not r.favorite, r.trust is None, -(r.last_visited or epoch).timestamp()

        saved = sorted(records, key=order)
        if self.favorites_only:
            return [r for r in saved if records[r].favorite]
        current = [ctx.workspace.root] if ctx.workspace is not None else []
        return list(dict.fromkeys([*saved, *current, *(w.root for w in ws.all())]))

    def _detail(self, ctx: FindContext, root: Location, record: WorkspaceRecord | None, now: datetime) -> str:
        ws = ctx.api.workspaces
        trust = ws.trust_of(root)
        parts: list[str] = []
        if trust is not None:
            parts.append("trusted" if trust.root == root else f"trusted via {trust.root.path}")
        if ctx.workspace is not None and ctx.workspace.root == root:
            parts.append("current")
        elif any(w.root == root for w in ws.all()):
            parts.append("open")
        if record is not None and record.last_visited is not None:
            parts.append(ago(record.last_visited, now))
        star = "★ " if record is not None and record.favorite else ""
        return clean(star + " · ".join(parts))

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[Location]]:
        ws = ctx.api.workspaces
        now = datetime.now(UTC)
        home = ctx.host.home
        records = ws.records()
        seen: set[Location] = set()
        for root in self._known(ctx, records):
            seen.add(root)
            yield Entry(clean(shown(root, home)), root, detail=self._detail(ctx, root, records.get(root), now))
        if self.favorites_only:
            return
        settings = ctx.api.settings
        starts = [Location(ctx.host.id, home / s[2:] if s.startswith("~/") else home if s == "~" else PurePosixPath(s))
                  for s in settings.get(core_settings.WORKSPACE_SEARCH_ROOTS)]
        async for root in ws.scan(starts, settings.get(core_settings.WORKSPACE_SEARCH_DEPTH)):
            if root not in seen:
                seen.add(root)
                yield Entry(clean(shown(root, home)), root, detail=self._detail(ctx, root, None, now))

    def preview(self, entry: Entry[Location], ctx: FindContext) -> Preview | None:
        ws = ctx.api.workspaces
        root = entry.value
        record = ws.records().get(root)
        trust = ws.trust_of(root)
        lines = [str(root.path) if root.host == LOCAL else f"{root.host}:{root.path}", ""]
        if trust is None:
            lines.append("Untrusted: its config files' values wait and its programs ask before they start.")
        else:
            through = "" if trust.root == root else f" through {trust.root.path}"
            lines.append(f"Trusted{through} since {trust.since:%Y-%m-%d %H:%M} ({trust.source.value}).")
        if record is not None and record.favorite:
            lines.append("A favorite.")
        if record is not None and record.last_visited is not None:
            lines.append(f"Last visited {record.last_visited:%Y-%m-%d %H:%M}.")
        buffers = [b.name for b in ctx.api.buffers.all()
                   if b.workspace_binding is not None and b.workspace_binding.workspace.root == root]
        if buffers:
            lines += ["", "Buffers it serves: " + ", ".join(buffers)]
        return Preview(text="\n".join(lines) + "\n")

    async def act(self, action: str, entries: Sequence[Entry[Location]], ctx: FindContext) -> bool:
        view = ctx.need_view()
        run = ctx.api.commands.run
        if action in ACTIONS:
            for e in entries:
                await run(ACTIONS[action], view=view, chosen=True, root=e.value.uri())
            return True
        if action not in CLOSING or not entries:
            raise ValueError(f"{self.name} can't {action}")
        await run(CLOSING[action], view=view, chosen=True, root=entries[-1].value.uri())
        return False


class FavoriteWorkspacesPicker(WorkspacesPicker):
    """The favorite Workspaces, with the same actions."""

    name: ClassVar[str] = LIST_FAVORITE_WORKSPACES
    short: ClassVar[str] = "favorite-workspaces"
    description: ClassVar[str] = "Favorite Workspaces; s select, f unfavorite, t trust, T untrust"
    favorites_only: ClassVar[bool] = True
