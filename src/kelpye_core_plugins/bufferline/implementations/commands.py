"""The bufferline Commands and the ``agent-bufferline-list`` Agent Tool
(``plugins/bufferline.py``). Each Command acts on its run's target View and
that View's Buffer's place in the strip; a Buffer with no tab counts as
before the first tab.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict
from typing import Annotated, ClassVar

from kelpye_core_plugins.bufferline.interfaces import (
    AGENT_LIST,
    BUFFERLINE,
    CLICK,
    CLOSE_CLICK,
    CLOSE_LEFT,
    CLOSE_OTHERS,
    CLOSE_RIGHT,
    GOTO,
    MOVE,
    NEXT,
    PICK,
    PREVIOUS,
    TOGGLE,
    Tab,
)
from kelpye_core_plugins.editing.interfaces import CannotMove
from kelpye.interfaces.runtime.agent import AgentTool, ToolContext
from kelpye.interfaces.runtime.command import Ask, CommandContext, Unattended, command
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.ui.agent import JsonObject, ToolResult
from kelpye.interfaces.ui.view import Direction, View
from kelpye_core_plugins.bufferline.implementations.bars import Bars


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

    @command(NEXT, label="next buffer")
    def next_buffer(view: View) -> None:
        """Show the next tab's Buffer, wrapping (bufferline's order)."""
        step(view, 1)

    @command(PREVIOUS, label="previous buffer")
    def previous_buffer(view: View) -> None:
        """Show the previous tab's Buffer, wrapping (bufferline's order)."""
        step(view, -1)

    @command(GOTO, label="go to tab")
    def goto(view: View, n: Annotated[int, Ask("Go to tab: ")]) -> None:
        """Show tab ``n`` (1-based)."""
        tabs = strip.tabs()
        if not 1 <= n <= len(tabs):
            raise ValueError(f"no tab {n}: there are {len(tabs)}")
        view.show(tabs[n - 1])

    @command(MOVE, label="move tab")
    def move_tab(view: View, direction: Direction) -> None:
        """Swap this View's tab with its neighbour in ``direction`` (left or right)."""
        steps = {Direction.LEFT: -1, Direction.RIGHT: 1}
        if (by := steps.get(Direction(direction))) is None:
            raise ValueError(f"a tab moves left or right, not {direction}")
        move(view, by)

    @command(PICK, label="pick tab")
    async def pick(ctx: CommandContext) -> None:
        """Letter the drawn tabs, then show the one whose letter is typed (C-g cancels)."""
        if ctx.unattended:
            raise Unattended(f"{PICK} reads a key; use {GOTO}")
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

    @command(CLOSE_OTHERS, label="close other tabs")
    async def close_others(ctx: CommandContext, force: bool = False) -> None:
        """Close every other tab's Buffer, asking about each with unsaved changes or a running job unless ``force``."""
        await close(ctx, others(ctx.view, 0), force)

    @command(CLOSE_LEFT, label="close tabs to the left")
    async def close_left(ctx: CommandContext, force: bool = False) -> None:
        """Close the Buffers of the tabs left of this View's, asking like close-others."""
        await close(ctx, others(ctx.view, -1), force)

    @command(CLOSE_RIGHT, label="close tabs to the right")
    async def close_right(ctx: CommandContext, force: bool = False) -> None:
        """Close the Buffers of the tabs right of this View's, asking like close-others."""
        await close(ctx, others(ctx.view, 1), force)

    @command(TOGGLE, label="toggle bufferline")
    def toggle(ctx: CommandContext, show: bool | None = None) -> None:
        """Hide or show this Client's bufferline (``show``: set it instead). Not saved."""
        client = ctx.client_id
        bars.shown[client] = not bars.shown.get(client, True) if show is None else show
        bars.sync()

    def clicked(ctx: CommandContext) -> Buffer | None:
        mouse = ctx.mouse
        if mouse is None:
            raise ValueError(f"{CLICK} and {CLOSE_CLICK} are for mouse keys on the bufferline")
        drawn = bars.drawn.get(mouse.view.id)
        target = drawn.at(mouse.col) if drawn is not None else None
        return api.buffers.get(target) if target is not None else None

    @command(CLICK, label="show clicked tab", applies_to=BUFFERLINE, internal=True)
    def click(ctx: CommandContext) -> None:
        """Show the clicked tab's Buffer in the active View; on an overflow count, the nearest tab left out."""
        if (b := clicked(ctx)) is not None:
            ctx.view.show(b)

    @command(CLOSE_CLICK, label="close clicked tab", applies_to=BUFFERLINE, internal=True)
    async def close_click(ctx: CommandContext) -> None:
        """Close the clicked tab's Buffer, asking like close-others."""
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
            f"Client's bar is toggled on. Show a tab with {GOTO} n=<ordinal>.")
        read_only: ClassVar[bool] = True

        async def call(self, args: JsonObject, ctx: ToolContext) -> ToolResult:
            tabs = [asdict(Tab(c.buffer, c.name, c.ordinal, c.modified, c.state)) for c in bars.cells(ctx.client)]
            return ToolResult.json({"tabs": [{**t, "id": str(t["id"])} for t in tabs],
                                    "shown": bars.is_shown(ctx.client)})

    api.register_extension(ListTabs)
