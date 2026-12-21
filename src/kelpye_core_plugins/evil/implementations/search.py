"""``/ ? n N * #``: Python regular expressions through the ``editing``
Service (timeout, off the event loop), with an incremental preview while
the pattern is typed and a highlight layer per View.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import regex

from kelpye_core_plugins.evil.implementations import motions as m
from kelpye_core_plugins.evil.implementations.state import (
    SEARCH_CASE,
    SEARCH_HIGHLIGHT,
    SEARCH_MAX_HIGHLIGHTS,
    SEARCH_WRAP,
    EvilState,
)
from kelpye_core_plugins.editing.interfaces import CannotMove
from kelpye_core_plugins.evil.interfaces import NORMAL, VISUAL, SearchChanged
from kelpye.interfaces.runtime.command import CommandContext, PendingArg, command
from kelpye.interfaces.runtime.events import BufferChanged
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.decoration import Span
from kelpye.interfaces.ui.prompt import PromptCancelled
from kelpye.interfaces.ui.view import View
from kelpye.interfaces.ui.notification import Ack, Level

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.plugin import PluginApi

LAYER = "evil-search"
PRIORITY = 50


async def find(ev: EvilState, ctx: CommandContext | None, view: View, pattern: str, start: Position, *,
               backward: bool, count: int) -> Position:
    """The start of the ``count``-th match from ``start``; says when it wrapped."""
    text = view.buffer.text
    result = await ev.ed.search(text, pattern, start, backward=backward, count=count,
                                wrap=ev.setting(SEARCH_WRAP, view), case=ev.setting(SEARCH_CASE, view))  # type: ignore[arg-type]
    if result.timed_out:
        raise CannotMove("search timed out")
    if result.range is None:
        raise CannotMove(f"pattern not found: {pattern}")
    if result.wrapped and ctx is not None:
        ctx.notify("search hit TOP, continuing at BOTTOM" if backward else "search hit BOTTOM, continuing at TOP",
                   Level.WARNING, ack=Ack.TRANSIENT)
    return result.range.start


def word_pattern(view: View, ev: EvilState, pos: Position, whole: bool) -> str:
    r = ev.ed.word_at(view.buffer.text, pos)
    if r is None:
        raise CannotMove("no word under the cursor")
    word = regex.escape(view.buffer.text.slice(r))
    return rf"\b{word}\b" if whole else word


async def motion(ev: EvilState, ctx: CommandContext | None, view: View, pos: Position, name: str, n: int) -> Position:
    if name in ("search-next", "search-prev"):
        if ev.last_search is None:
            raise CannotMove("no previous search")
        pattern, backward = ev.last_search
        if name == "search-prev":
            backward = not backward
        found = await find(ev, ctx, view, pattern, pos, backward=backward, count=n)
        await highlight(ev, view, pattern)
        return found
    backward = name.startswith("back-")
    pattern = word_pattern(view, ev, pos, whole=not name.endswith("-part"))
    ev.last_search = (pattern, backward)
    # Start from the word's start so a backward search skips the word under the cursor.
    r = ev.ed.word_at(view.buffer.text, pos)
    origin = r.start if r is not None else pos
    found = await find(ev, ctx, view, pattern, origin, backward=backward, count=n)
    await highlight(ev, view, pattern)
    return found


_highlighted: dict[str, Any] = {}  # View id -> its highlight layer's Subscription


async def highlight(ev: EvilState, view: View, pattern: str | None) -> None:
    """Show every match of ``pattern`` in ``view`` (None clears)."""
    api = ev.api
    layer = api.decoration_layer(view.buffer, LAYER, view=view, priority=PRIORITY)
    if pattern is None or not ev.setting(SEARCH_HIGHLIGHT, view):
        layer.replace([], version=view.buffer.version)
        if _highlighted.pop(view.id, None) is not None:
            api.emit(SearchChanged(scope=view.scope, view=view.id, active=False))
        return
    text, version = view.buffer.text, view.buffer.version
    try:
        found = await ev.ed.find_all(text, pattern, limit=ev.setting(SEARCH_MAX_HIGHLIGHTS, view),
                                     case=ev.setting(SEARCH_CASE, view))  # type: ignore[arg-type]
    except ValueError:
        return
    layer.replace([Span(r, "search-match") for r in found.ranges], version=version)
    if view.id not in _highlighted:
        _highlighted[view.id] = True
        api.emit(SearchChanged(scope=view.scope, view=view.id, active=True))


def register(api: PluginApi, ev: EvilState) -> None:
    from typing import Annotated

    Count = Annotated[int | None, PendingArg()]

    async def read_pattern(ctx: CommandContext, view: View, backward: bool) -> str:
        """Read a pattern, moving the cursor to the first match as it's typed;
        ESC or C-g puts the cursor and scroll back."""
        origin, scrolled = view.selections, (view.top_line, view.left_col, view.top_row)
        generation = [0]

        async def preview(prompt_text: str) -> None:
            generation[0] += 1
            mine = generation[0]
            if not prompt_text:
                view.select(origin)
                return
            try:
                p = await find(ev, None, view, prompt_text, origin.main.head, backward=backward, count=1)
            except (CannotMove, ValueError):
                return
            if mine == generation[0] and ctx.prompt.active is not None:
                ev.cursors(view, [p], 0)
                view.reveal(p)
                await highlight(ev, view, prompt_text)

        def on_change(rec: Any) -> None:
            active = ctx.prompt.active
            if active is None or rec.event.buffer != active.view.buffer.id:
                return
            api.spawn_task(preview(str(active.view.buffer.text)), name="evil-search-preview")

        sub = api.subscribe(BufferChanged, on_change)
        try:
            return await ctx.prompt.read_text("?" if backward else "/")
        except PromptCancelled:
            view.select(origin)
            top, left, row = scrolled
            view.scroll_to(top, left, row=row)
            await highlight(ev, view, ev.last_search[0] if ev.last_search else None)
            raise
        finally:
            sub.cancel()

    @command("evil-search", label="search")
    async def evil_search(ctx: CommandContext, view: View, pattern: str | None = None, backward: bool = False,
                          count: Count = None) -> None:
        """Search forward (``/``) or backward (``?``) for a Python regular expression."""
        origin = view.selections
        if pattern is None:
            pattern = await read_pattern(ctx, view, backward)
            view.select(origin)
        if not pattern:
            if ev.last_search is None:
                raise CannotMove("no previous search")
            pattern = ev.last_search[0]
        ev.last_search = (pattern, backward)
        ev.push_jump(view)
        p = await find(ev, ctx, view, pattern, origin.main.head, backward=backward, count=count or 1)
        await move_to(view, p)
        await highlight(ev, view, pattern)

    async def move_to(view: View, p: Position) -> None:
        text = view.buffer.text
        if view.key_state == VISUAL:
            kind, vims = ev.vim_selections(view)
            ev.show_visual(view, kind, [m.VimSel(vims[0].anchor, p)], 0)
        else:
            ev.cursors(view, [m.clamp_normal(text, p)], 0)
        view.reveal(p)

    @command("evil-selection-search", label="search selection")
    async def evil_search_selection(ctx: CommandContext, view: View, backward: bool = False) -> None:
        """Search for the selected text (``*``/``#`` in visual state)."""
        text = view.buffer.text
        r = view.selections.main.range
        pattern = regex.escape(text.slice(r))
        if not pattern:
            raise CannotMove("nothing selected")
        ev.last_search = (pattern, backward)
        ev.set_state(view, NORMAL)
        p = await find(ev, ctx, view, pattern, r.start, backward=backward, count=1)
        ev.cursors(view, [p], 0)
        view.reveal(p)
        await highlight(ev, view, pattern)

    @command("evil-search-clear", label="clear search")
    async def evil_search_clear(view: View) -> None:
        """Clear search highlights (``:noh``)."""
        await highlight(ev, view, None)

    for fn in (evil_search, evil_search_selection, evil_search_clear):
        api.register_command(fn)
