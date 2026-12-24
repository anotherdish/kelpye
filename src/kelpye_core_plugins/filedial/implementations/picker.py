"""The directory picker: what a directory holds, and a way to its parent."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import ClassVar

from kelpye.interfaces.config.scope import GLOBAL
from kelpye.interfaces.hosts.location import Location
from kelpye_core_plugins.filedial.interfaces.commands import filedial_dir_pick
from kelpye_core_plugins.findandpick.interfaces import (
    Entry,
    FindContext,
    KeyTable,
    Picker,
    PickerConfig,
    Reroot,
    keys_field,
)
from kelpye_core_plugins.findandpick.interfaces.files import FileIndex, Found

PARENT = "parent"


@dataclass(frozen=True)
class DirConfig(PickerConfig):
    keys: KeyTable = keys_field({GLOBAL: {"M--": PARENT}})  # noqa: RUF009 - a field()


class DirPicker(Picker[Found]):
    """Files and directories beneath the directory shown above them.
    Picking a directory moves there and clears the query; ``M--`` moves to
    the parent and keeps it."""

    command = filedial_dir_pick
    short: ClassVar[str] = "dirs"
    description: ClassVar[str] = "Files and directories beneath a directory; pick one to enter it, M-- its parent"
    show_root: ClassVar[bool] = True
    Config: ClassVar[type[PickerConfig]] = DirConfig

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[Found]]:
        async for f in ctx.api.service(FileIndex).browse(ctx):
            yield Entry(f.label, f, location=Location(ctx.host.id, f.path) if f.path is not None else None)

    async def act(self, action: str, entries: Sequence[Entry[Found]], ctx: FindContext) -> bool | Reroot:
        if action == PARENT:
            if ctx.root == ctx.root.parent:
                raise ValueError(f"{ctx.root} has no parent")
            return Reroot(Location(ctx.host.id, ctx.root.parent))
        if not any(e.value.directory for e in entries):
            return await super().act(action, entries, ctx)
        location = entries[0].location
        if len(entries) > 1 or action != "default" or location is None:
            raise ValueError("a directory can only be entered, one at a time")
        return Reroot(location, query="")
