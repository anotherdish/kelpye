"""The bufferline Commands and the ``agent-bufferline-list`` Agent Tool
(``plugins/bufferline.py``). Each Command acts on its run's target View and
that View's Buffer's place in the strip; a Buffer with no tab counts as
before the first tab.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict
from typing import Annotated, ClassVar

from kelpye_core_plugins.bufferline.interfaces import AGENT_LIST, Tab
from kelpye_core_plugins.editing.interfaces import CannotMove
from kelpye_core_plugins.editing.interfaces.commands import buffer_next, buffer_previous
from kelpye.interfaces.runtime.agent import AgentTool, ToolContext
from kelpye.interfaces.runtime.command import Ask, CommandContext, Unattended
from kelpye.interfaces.runtime.declaration import implements
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.ui.agent import JsonObject, ToolResult
from kelpye.interfaces.ui.view import Direction, View
from kelpye_core_plugins.bufferline.implementations.bars import Bars
from kelpye_core_plugins.bufferline.interfaces import commands as declared


def register(api: PluginApi, bars: Bars) -> None:
    strip = bars.strip

    def place(view: View) -> tuple[list[Buffer], int | None]:
        tabs = strip.tabs()
        return tabs, next((i for i, b in enumerate(tabs) if b is view.buffer), None)

    def step(view: View, by: int) -> None:
        tabs, i = place(view)
        if not tabs or (i is not None and len(tabs) < 2):
            raise CannotMove("no other tab")
        if i is None:
            view.show(tabs[0] if by > 0 else tabs[-1])
        else:
            view.show(tabs[(i + by) % len(tabs)])

    def move(view: View, by: int) -> None:
        tabs, i = place(view)
        if i is not None and 0 <= i + by < len(tabs):
            strip.swap(tabs[i].id, tabs[i + by].id)

    async def close(ctx: CommandContext, buffers: Sequence[Buffer], force: bool) -> None:
        """Close ``buffers``, first asking about each with close reasons, in
        order; "no" keeps that one."""
        closing: list[Buffer] = []
        for b in buffers:
            if not force and (reasons := await api.buffers.close_reasons(b)):
                if not await ctx.prompt.confirm(f"{'; '.join(reasons)}. Close {b.name} anyway? "):
                    continue
            closing.append(b)
        for b in closing:
            if api.buffers.get(b.id) is b:
                api.buffers.close(b)

    def others(view: View, side: int) -> list[Buffer]:
        """The tabs left (-1) or right (1) of the View's, or every other (0)."""
        tabs, i = place(view)
        if i is None:
            return tabs if side >= 0 else []
        if side < 0:
            return tabs[:i]
        return tabs[i + 1:] if side > 0 else tabs[:i] + tabs[i + 1:]

    @implements(buffer_next)
    def next_buffer(view: View) -> None:
        step(view, 1)

    @implements(buffer_previous)
    def previous_buffer(view: View) -> None:
        step(view, -1)

    @implements(declared.bufferline_goto)
    def goto(view: View, n: Annotated[int, Ask("Go to tab: ")]) -> None:
        tabs = strip.tabs()
        if not 1 <= n <= len(tabs):
            raise ValueError(f"no tab {n}: there are {len(tabs)}")
        view.show(tabs[n - 1])

    @implements(declared.bufferline_move)
    def move_tab(view: View, direction: Direction) -> None:
        steps = {Direction.LEFT: -1, Direction.RIGHT: 1}
        if (by := steps.get(Direction(direction))) is None:
            raise ValueError(f"a tab moves left or right, not {direction}")
        move(view, by)

    @implements(declared.bufferline_pick)
    async def pick(ctx: CommandContext) -> None:
        if ctx.unattended:
            raise Unattended(f"{declared.bufferline_pick.name} reads a key; use {declared.bufferline_goto.name}")
        client = ctx.client_id
        bar = bars.bar(ctx)
        if bar is None:
            raise ValueError("the bufferline isn't shown")
        bars.picking.add(client)
        try:
            ctx.notify("Pick a tab")  # also draws the letters now
            key = await ctx.keyboard.read_key()
        finally:
            bars.picking.discard(client)
        drawn = bars.drawn.get(bar.id)
        target = drawn.letters.get(key.text or "") if drawn is not None else None
        b = api.buffers.get(target) if target is not None else None
        if b is not None:
            ctx.view.show(b)

    @implements(declared.bufferline_others_close)
    async def close_others(ctx: CommandContext, force: bool) -> None:
        await close(ctx, others(ctx.view, 0), force)

    @implements(declared.bufferline_left_close)
    async def close_left(ctx: CommandContext, force: bool) -> None:
        await close(ctx, others(ctx.view, -1), force)

    @implements(declared.bufferline_right_close)
    async def close_right(ctx: CommandContext, force: bool) -> None:
        await close(ctx, others(ctx.view, 1), force)

    @implements(declared.bufferline_toggle)
    def toggle(ctx: CommandContext, show: bool | None) -> None:
        client = ctx.client_id
        bars.shown[client] = not bars.shown.get(client, True) if show is None else show
        bars.sync()

    def clicked(ctx: CommandContext) -> Buffer | None:
        mouse = ctx.mouse
        if mouse is None:
            raise ValueError(f"{declared.bufferline__click.name} and {declared.bufferline__close_click.name} are for mouse keys on the bufferline")
        drawn = bars.drawn.get(mouse.view.id)
        target = drawn.at(mouse.col) if drawn is not None else None
        return api.buffers.get(target) if target is not None else None

    @implements(declared.bufferline__click)
    def click(ctx: CommandContext) -> None:
        if (b := clicked(ctx)) is not None:
            ctx.view.show(b)

    @implements(declared.bufferline__close_click)
    async def close_click(ctx: CommandContext) -> None:
        if (b := clicked(ctx)) is not None:
            await close(ctx, [b], False)

    for fn in (next_buffer, previous_buffer, goto, move_tab, pick, close_others, close_left,
               close_right, toggle, click, close_click):
        api.register_command(fn)

    class ListTabs(AgentTool):
        name: ClassVar[str] = AGENT_LIST
        description: ClassVar[str] = (
            "The bufferline's tabs in order, as {tabs: [{id, name, ordinal, modified, state}], shown}. state is "
            "active, visible (shown in another View) or hidden, for the target Client; shown is whether that "
            f"Client's bar is toggled on. Show a tab with {declared.bufferline_goto.name} n=<ordinal>.")
        read_only: ClassVar[bool] = True

        async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
            tabs = [asdict(Tab(c.buffer, c.name, c.ordinal, c.modified, c.state)) for c in bars.cells(ctx.client)]
            return ToolResult.json({"tabs": [{**t, "id": str(t["id"])} for t in tabs],
                                    "shown": bars.is_shown(ctx.client)})

    api.register_extension(ListTabs)
