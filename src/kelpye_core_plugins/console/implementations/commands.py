"""The console Plugin's Commands."""

from __future__ import annotations

from typing import Annotated, Literal

from kelpye.interfaces.runtime.command import CommandContext, MouseRegion, PendingArg
from kelpye.interfaces.runtime.declaration import implements
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.selection import Selection, SelectionSet
from kelpye.interfaces.ui.console import Caret, Console, InputConsole
from kelpye.interfaces.ui.view import View
from kelpye.interfaces.ui.view_type import LIVE_INPUT
from kelpye_core_plugins.console.interfaces import commands as declared
from kelpye_core_plugins.editing.interfaces.commands import clipboard_paste
from kelpye_core_plugins.evil.interfaces import NORMAL
from kelpye_core_plugins.evil.interfaces.commands import evil_register_insert, evil_state_set


def register(api: PluginApi) -> None:
    async def browse(view: View) -> None:
        if LIVE_INPUT in view.types:
            api.service(Console, at=view).before_browse(view)
            view.enter(NORMAL)
        await api.commands.run(evil_state_set.with_args(state=NORMAL.name), view=view)

    def resume(view: View, at: Caret) -> None:
        if LIVE_INPUT not in view.types:
            api.service(Console, at=view).before_type(view, at)
            view.enter(LIVE_INPUT)

    @implements(declared.console_browse)
    async def console_browse(view: View) -> None:
        await browse(view)

    @implements(declared.console_type)
    def console_type(view: View, at: Caret) -> None:
        resume(view, at)

    @implements(declared.console_paste)
    async def console_paste(view: View, after: bool, clipboard: bool, count: Annotated[int | None, PendingArg()],
                            register: Annotated[str | None, PendingArg()]) -> None:
        if not isinstance(api.service(Console, at=view), InputConsole):
            raise ValueError(f"{view.buffer.name} has no input to paste in")
        resume(view, Caret.AFTER if after else Caret.HERE)  # first: the input is read-only while browsing
        paste = clipboard_paste if clipboard else evil_register_insert.with_args(name=register or '"')
        for _ in range(count or 1):
            await api.commands.run(paste, view=view)

    @implements(declared.console__mouse)
    async def console_mouse(ctx: CommandContext, action: Literal["click", "drag"]) -> None:
        hit = ctx.mouse
        if hit is None or hit.region is not MouseRegion.TEXT or hit.pos is None:
            return
        view, typing = hit.view, hit.view.buffer.editable_at(hit.pos)
        if action == "drag":
            if typing:
                view.select(SelectionSet((Selection(view.selections.main.anchor, hit.pos),)))
            return
        if not typing:
            await browse(view)
        view.select(SelectionSet.cursor(hit.pos))

    for fn in (console_browse, console_type, console_paste, console_mouse):
        api.register_command(fn)
