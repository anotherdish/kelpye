"""``filedial-file-move`` and ``filedial-dir-pick``."""

from __future__ import annotations

import asyncio
from pathlib import PurePosixPath
from typing import Any

from kelpye.interfaces.hosts.host import HostError
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.command import CommandContext, command
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.ui.notification import Level
from kelpye.interfaces.ui.prompt import USER, Candidate, PromptCancelled
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.filedial.implementations.move import Moved, Mover, Plan, shown
from kelpye_core_plugins.filedial.implementations.path_float import PathFloats
from kelpye_core_plugins.filedial.implementations.picker import DirPicker
from kelpye_core_plugins.filedial.interfaces import DIR_PICK, FILE_MOVE, MOVE_FINISH
from kelpye_core_plugins.findandpick.interfaces import DEFAULT_LIMIT, Pickers

LISTED = 5
"""The most files the prompt names; the rest are counted."""


def _files(n: int) -> str:
    return f"{n} file{'' if n == 1 else 's'}"


def _names(plan: Plan) -> str:
    names = list(dict.fromkeys(shown(e.location.path.relative_to(i.root.path)) for i in plan.imports for e in i.edits))
    more = len(names) - LISTED
    return ", ".join(names[:LISTED]) + (f" and {more} more" if more > 0 else "")


async def _confirm(ctx: CommandContext, plan: Plan) -> bool | None:
    """Ask once for all ``plan`` needs: whether to update imports, or None
    not to move. Nothing to ask is a yes."""
    if plan.replaces is None and not plan.missing and not plan.imports and not plan.trouble:
        return False
    target = shown(plan.target.path)
    notes = [f"{shown(PurePosixPath(plan.target.path.name))} exists" if plan.replaces is not None else "",
             "Its directory doesn't exist" if plan.missing else "",
             "Not every import can be updated" if plan.trouble else ""]
    verb = "Overwrite" if plan.replaces is not None else "Create the directory and move" if plan.missing else "Move"
    choices: list[Candidate[bool | None]] = []
    if plan.imports:
        choices.append(Candidate(f"{verb} and update imports in {_files(len(plan.files))}", True, _names(plan)))
    choices += [Candidate(f"{verb} only" if plan.imports or plan.trouble else verb, False, "; ".join(plan.trouble) or target),
                Candidate("Cancel", None)]
    label = ". ".join(n for n in notes if n) or "Imports of this file change"
    try:
        answer = await ctx.prompt.choose(f"{label}: ", choices,
                                         answerer=USER if plan.replaces is not None else "anyone")
    except PromptCancelled:
        return None
    assert not isinstance(answer, str)  # require_match
    return answer


def _unattended(plan: Plan, create_dirs: bool) -> bool:
    """``_confirm`` with nobody to ask: whether to update imports."""
    if plan.replaces is not None:
        raise ValueError(f"{shown(plan.target.path)} exists; only the user may overwrite it")
    if plan.missing and not create_dirs:
        raise ValueError(f"{shown(plan.target.path.parent)} doesn't exist; pass create_dirs to create it")
    if plan.trouble:
        raise ValueError(f"imports can't all be updated: {'; '.join(plan.trouble)}; pass imports=false to only move")
    return bool(plan.imports)


def register(api: PluginApi) -> None:
    floats = PathFloats(api)
    mover = Mover(api)

    async def pick(ctx: CommandContext, query: str = "", cwd: str = "", limit: int = DEFAULT_LIMIT) -> Any:
        at = ctx.view.buffer.location if not cwd and ctx.has_client else None
        start: str | Location = Location(at.host, at.path.parent) if at is not None else cwd
        return await api.service(Pickers).run(ctx, DirPicker, query=query, cwd=start, limit=limit)

    @command(DIR_PICK, label="browse directory")
    async def dir_pick(ctx: CommandContext, query: str = "", cwd: str = "", limit: int = DEFAULT_LIMIT) -> Any:
        """Pick from the files and directories beside this file, or beneath ``cwd``. Without a file it
        starts at the working directory. Picking a directory enters it; ``M--`` goes to the parent."""
        return await pick(ctx, query, cwd, limit)

    def report(ctx: CommandContext, moved: Moved, plan: Plan) -> dict[str, Any]:
        text = f"Moved to {shown(moved.target.path)}"
        if moved.updated or moved.problem:
            text += f"; imports updated in {len(moved.updated)} of {_files(len(plan.files))}"
        if ctx.has_client:
            ctx.notify(f"{text}: {moved.problem}" if moved.problem else text,
                       Level.WARNING if moved.problem else Level.SUCCESS)
        return {"path": str(moved.target.path), "imports_updated": [str(u.path) for u in moved.updated],
                "problem": moved.problem}

    async def finish(ctx: CommandContext, buffer: Buffer, plan: Plan, imports: bool) -> dict[str, Any]:
        """Carry ``plan`` out to its end, even if the run is cancelled: half of it is worse."""
        moved = await asyncio.shield(mover.carry_out(buffer, plan, imports=imports))
        return report(ctx, moved, plan)

    async def edited(ctx: CommandContext, buffer: Buffer, source: Location) -> dict[str, Any] | None:
        path = str(source.path)
        if "\n" in path or not _is_text(path):
            raise ValueError("this file's name can't be edited as one line of text; pass the path as an argument")
        with floats.edit(ctx, path, len(path) - len(source.path.name)) as shown_path:
            ctx.notify("RET moves the file, ESC cancels")
            while (text := await shown_path.read()) is not None:
                try:
                    plan = await mover.plan(buffer, text)
                    if plan is None:
                        return None
                    if (imports := await _confirm(ctx, plan)) is not None:
                        return await finish(ctx, buffer, plan, imports)
                except (ValueError, OSError, HostError) as e:
                    ctx.notify(str(e), Level.ERROR)
        return None

    @command(FILE_MOVE, label="move file")
    async def file_move(ctx: CommandContext, buffer: Buffer, to: str | None = None, create_dirs: bool = False,
                        imports: bool = True) -> Any:
        """Move or rename this Buffer's file, the Buffer with it, unsaved changes and undo history kept, and
        update the imports of it that its language servers know of. Without ``to``, edit the path in a float.
        ``to`` may be relative to the file's directory, start with ``~``, or name a directory to move into.
        Unattended, missing directories need ``create_dirs`` and nothing is overwritten; ``imports=false``
        only moves."""
        if buffer.location is None:
            if to is not None or ctx.unattended:
                raise ValueError(f"{buffer.name} has no file")
            return await pick(ctx)
        if to is None:
            if ctx.unattended:
                raise ValueError("pass to, the path to move to")
            return await edited(ctx, buffer, buffer.location)
        plan = await mover.plan(buffer, to, imports=imports)
        if plan is None:
            raise ValueError(f"{shown(buffer.location.path)} is there already")
        if ctx.unattended or not ctx.has_client:
            return await finish(ctx, buffer, plan, _unattended(plan, create_dirs))
        update = await _confirm(ctx, plan)
        return await finish(ctx, buffer, plan, update) if update is not None else None

    @command(MOVE_FINISH, label="finish path", internal=True)
    def move_finish(view: View, accept: bool = True) -> None:
        """Move to the path edited here, or with ``accept=false`` don't."""
        floats.finish(view, accept)

    for fn in (dir_pick, file_move, move_finish):
        api.register_command(fn)


def _is_text(path: str) -> bool:
    try:
        path.encode()
    except UnicodeEncodeError:
        return False
    return True
