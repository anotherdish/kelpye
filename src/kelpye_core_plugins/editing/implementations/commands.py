"""The ``editing`` Plugin's commands: text, motion, undo, files,
Buffers, Views, arguments and prompts.

Every text command acts on each Selection of the target View in one batch
of edits against the text as it was before (TextEdit batch semantics),
overlapping ranges merged first, so it is one Edit Group and one undo step.
Arguments are explicit and typed, so agents need no keys; ``count`` comes
from Pending Arguments when a key runs the command.

A prompt's input is one line, so commands that add a line refuse in a
prompt View; case-change refuses on a secret prompt's masked input.
"""

from __future__ import annotations

import os
import posixpath
from collections.abc import Callable, Sequence
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Annotated, Any, Literal

from kelpye.interfaces import core_settings
from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.runtime.command import Ask, CommandContext, PendingArg, command
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.buffer_type import PROMPT
from kelpye.interfaces.text.selection import Selection, SelectionSet, map_position
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.notification import Level
from kelpye.interfaces.ui.prompt import Candidate
from kelpye.interfaces.ui.view import DOCKS, Axis, Direction, Region, View
from kelpye_core_plugins.editing.implementations import text as _text
from kelpye_core_plugins.editing.implementations.service import PROMPT_HISTORY
from kelpye_core_plugins.editing.interfaces import INDENT_UNIT, CannotMove, CannotResize, TextObject, Unit

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.plugin import PluginApi
    from kelpye_core_plugins.editing.implementations.service import EditingService

Count = Annotated[int | None, PendingArg()]


# --- helpers shared with help.py ------------------------------------------------------------


def after(pos: Position, text: str) -> Position:
    """Where the end of ``text`` lands when inserted at ``pos``."""
    *above, last = text.split("\n")
    return Position(pos.line + len(above), len(last)) if above else Position(pos.line, pos.col + len(last))


def disjoint(edits: Sequence[TextEdit]) -> list[TextEdit]:
    """Sort ``edits`` and merge overlapping ranges (keeping the first's text)."""
    out: list[TextEdit] = []
    for e in sorted(edits, key=lambda e: (e.range.start, e.range.end)):
        if out and e.range.start < out[-1].range.end:
            prev = out[-1]
            out[-1] = TextEdit(Range(prev.range.start, max(prev.range.end, e.range.end)), prev.text)
            continue
        out.append(e)
    return out


def apply_and_place(view: View, edits: Sequence[TextEdit], *, cursor: str = "after") -> None:
    """Apply one batch and put a cursor per edit: ``after`` its new text,
    or at its ``start``."""
    batch = disjoint(edits)
    if not batch:
        return
    view.buffer.apply(batch)
    cursors = []
    for e in batch:
        start = map_position(e.range.start, batch)
        cursors.append(after(start, e.text) if cursor == "after" else start)
    primary = min(view.selections.primary, len(cursors) - 1)
    view.select(SelectionSet.of([Selection(c, c) for c in cursors], primary))


def set_cursors(view: View, positions: Sequence[Position], *, anchors: Sequence[Position] | None = None) -> None:
    sels = [Selection(anchors[i] if anchors is not None else p, p) for i, p in enumerate(positions)]
    view.select(SelectionSet.of(sels, min(view.selections.primary, len(sels) - 1)))


def tab_width(api: PluginApi, view: View) -> int:
    return api.settings.get(core_settings.TAB_WIDTH, view)


def indent_of(line: str) -> str:
    return line[: _text.first_non_blank(line)]


def local_dir(buffer: Buffer) -> tuple[Any, str]:
    """The Host and directory a relative path in ``buffer`` starts from."""
    if buffer.location is not None:
        return buffer.location.host, str(buffer.location.path.parent)
    return LOCAL, os.getcwd()


def resolve_path(buffer: Buffer, path: str) -> Location:
    host, base = local_dir(buffer)
    path = path.strip()
    if not path:
        raise ValueError("no file name")
    if host == LOCAL and path.startswith("~"):
        path = os.path.expanduser(path)
    return Location(host, PurePosixPath(posixpath.normpath(posixpath.join(base, path))))


ONE_LINE = "this input is one line"


def register(api: PluginApi, service: EditingService) -> None:
    def secret(view: View) -> bool:
        """``view`` is a prompt View asking for secret input, whose Buffer holds masks."""
        if not view.prompt:
            return False
        client = api.client_for(view)
        active = client.prompt.active if client is not None else None
        return active is not None and active.secret

    async def choose_buffer(ctx: CommandContext, label: str) -> str:
        names = [b.name for b in api.buffers.all() if b is not ctx.view.buffer] + [ctx.view.buffer.name]
        value = await ctx.prompt.choose(label, [Candidate(n, n) for n in names], require_match=False)
        return value

    async def choose_region(ctx: CommandContext, label: str, regions: Sequence[Region] = tuple(Region)) -> Region:
        return Region(await ctx.prompt.choose(label, [Candidate(r.value, r) for r in regions]))

    async def choose_dock(ctx: CommandContext, label: str) -> Region:
        return await choose_region(ctx, label, DOCKS)

    def show_in(ctx: CommandContext, view: View, buffer: Buffer) -> None:
        """Show ``buffer`` in ``view``; from a dock, a Buffer of another
        Region goes where ``Layout.show_buffer`` puts it (MAIN's
        ``recent_view``, or its own dock)."""
        region = ctx.layout.region_of(view) if ctx.has_client else None
        if region in DOCKS and api.settings.get(core_settings.REGION, buffer) is not region:
            ctx.layout.show_buffer(buffer, view=view)
        else:
            view.show(buffer)

    history: dict[str, list[str]] = {}
    browsing: dict[str, int] = {}  # prompt label: index into its history while walking it

    # --- text ---------------------------------------------------------------------------

    @command("text-insert", label="insert text")
    def insert_text(view: View, ctx: CommandContext, text: str | None = None) -> None:
        """Insert ``text`` (from a key: what it typed) at every cursor, replacing non-empty Selections."""
        if text is None:
            text = ctx.text
        if not text:
            return
        apply_and_place(view, [TextEdit(s.range, text) for s in view.selections.selections])

    @command("newline-insert", label="newline")
    def insert_newline(view: View, indent: bool = True) -> None:
        """Break the line at every cursor, copying the line's indentation."""
        if view.buffer.type.is_a(PROMPT):
            raise ValueError(ONE_LINE)
        text = view.buffer.text
        edits = []
        for s in view.selections.selections:
            pre = indent_of(text.line(s.range.start.line))[: s.range.start.col] if indent else ""
            edits.append(TextEdit(s.range, "\n" + pre))
        apply_and_place(view, edits)

    @command("indent-insert", label="insert tab")
    def insert_tab(view: View) -> None:
        """Insert one indentation unit (``editing.indent_unit``) at every cursor."""
        unit = api.settings.get(INDENT_UNIT, view)
        apply_and_place(view, [TextEdit(s.range, unit) for s in view.selections.selections])

    @command("line-open", label="open line")
    def open_line(view: View, above: bool = False, count: Count = None) -> None:
        """Open ``count`` new lines below (or above) each cursor's line, indented like it."""
        if view.buffer.type.is_a(PROMPT):
            raise ValueError(ONE_LINE)
        text = view.buffer.text
        n = max(count or 1, 1)
        edits, homes = [], []
        for s in view.selections.selections:
            line = s.head.line
            pre = indent_of(text.line(line))
            if above:
                at = Position(line, 0)
                edits.append(TextEdit(Range(at, at), (pre + "\n") * n))
            else:
                at = Position(line, len(text.line(line)))
                edits.append(TextEdit(Range(at, at), ("\n" + pre) * n))
            homes.append(pre)
        batch = disjoint(edits)
        view.buffer.apply(batch)
        cursors = []
        for e, pre in zip(batch, homes):
            start = map_position(e.range.start, batch)
            cursors.append(Position(start.line, len(pre)) if above else after(start, e.text))
        set_cursors(view, cursors)

    @command("delete", label="delete")
    def delete(view: View, unit: Unit, count: Count = None) -> None:
        """Delete each non-empty Selection, or from each cursor ``count`` ``unit``s on."""
        text = view.buffer.text
        n = count if count is not None else 1
        tab = tab_width(api, view)
        edits = []
        for s in view.selections.selections:
            if not s.range.empty:
                edits.append(TextEdit(s.range, ""))
                continue
            try:
                target = service.move(text, s.head, Unit(unit), n, tab=tab)
            except CannotMove:
                continue
            lo, hi = sorted((s.head, target))
            edits.append(TextEdit(Range(lo, hi), ""))
        if not edits:
            raise CannotMove("nothing to delete")
        apply_and_place(view, edits, cursor="start")

    @command("range-delete", label="delete range")
    def delete_range(view: View, ranges: list[Range] | None = None) -> None:
        """Delete ``ranges`` (default: the Selections), in one batch."""
        rs = ranges if ranges is not None else [s.range for s in view.selections.selections]
        apply_and_place(view, [TextEdit(r, "") for r in rs], cursor="start")

    @command("range-replace", label="replace range")
    def replace_range(view: View, range: Range, text: str) -> None:
        """Replace ``range`` with ``text``."""
        apply_and_place(view, [TextEdit(range, text)])

    @command("edits-apply", label="apply edits")
    def apply_edits(view: View, edits: list[TextEdit]) -> None:
        """Apply ``edits`` as one batch (ranges refer to the text before it)."""
        view.buffer.apply(list(edits))

    @command("case-change", label="change case")
    def change_case(view: View, mode: Literal["upper", "lower", "toggle"], ranges: list[Range] | None = None) -> None:
        """Upper-case, lower-case or toggle the case of ``ranges`` (default: the Selections)."""
        if secret(view):
            raise ValueError("can't change case in a secret prompt")
        text = view.buffer.text
        rs = ranges if ranges is not None else [s.range for s in view.selections.selections]
        convert: Callable[[str], str] = {"upper": str.upper, "lower": str.lower, "toggle": str.swapcase}[mode]
        edits = [TextEdit(r, convert(text.slice(r))) for r in rs if not r.empty]
        if edits:
            sels = view.selections
            view.buffer.apply(disjoint(edits))
            view.select(sels)

    @command("lines-shift", label="shift lines")
    def shift_lines(view: View, by: int, ranges: list[Range] | None = None) -> None:
        """Indent (``by`` > 0) or dedent the lines each range touches by ``by`` indentation units."""
        text = view.buffer.text
        unit = api.settings.get(INDENT_UNIT, view)
        rs = ranges if ranges is not None else [s.range for s in view.selections.selections]
        lines: set[int] = set()
        for r in rs:
            last = r.end.line - 1 if r.end.col == 0 and r.end.line > r.start.line else r.end.line
            lines.update(range(r.start.line, last + 1))
        edits = []
        for l in sorted(lines):
            line = text.line(l)
            if by > 0:
                if line:
                    edits.append(TextEdit(Range(Position(l, 0), Position(l, 0)), unit * by))
            else:
                pre = indent_of(line)
                width, cut = 0, 0
                for ch in pre:
                    if width >= len(unit) * -by:
                        break
                    width += len(unit) if ch == "\t" else 1
                    cut += 1
                if cut:
                    edits.append(TextEdit(Range(Position(l, 0), Position(l, cut)), ""))
        if edits:
            view.buffer.apply(edits)

    @command("lines-join", label="join lines")
    def join_lines(view: View, count: Count = None, spaces: bool = True) -> None:
        """Join each cursor's line with the ``count`` - 1 lines below it (at least one), vim J/gJ."""
        text = view.buffer.text
        n = max((count or 2) - 1, 1)
        edits, cursors = [], []
        done: set[int] = set()
        for s in view.selections.selections:
            first = s.range.start.line
            last_line = max(s.range.end.line, first + n) if not s.range.empty else first + n
            last_line = min(last_line, text.line_count - 1)
            for l in range(first, last_line):
                if l in done:
                    continue
                done.add(l)
                cur, nxt = text.line(l), text.line(l + 1)
                keep = cur if not spaces else cur.rstrip(" \t")
                strip = len(nxt) - len(nxt.lstrip(" \t")) if spaces else 0
                sep = "" if not spaces or not nxt.strip() or nxt.lstrip().startswith(")") or not keep else " "
                edits.append(TextEdit(Range(Position(l, len(keep)), Position(l + 1, strip)), sep))
        if not edits:
            raise CannotMove("no line to join")
        batch = disjoint(edits)
        view.buffer.apply(batch)
        last = batch[0]
        cursors.append(map_position(last.range.start, batch))
        set_cursors(view, cursors)

    @command("chars-transpose", label="transpose chars")
    def transpose_chars(view: View) -> None:
        """Swap the characters around each cursor (Emacs C-t)."""
        text = view.buffer.text
        edits = []
        for s in view.selections.selections:
            p = s.head
            line = text.line(p.line)
            if len(line) < 2:
                continue
            col = min(max(p.col, 1), len(line) - 1)
            edits.append(TextEdit(Range(Position(p.line, col - 1), Position(p.line, col + 1)),
                                  line[col] + line[col - 1]))
        apply_and_place(view, edits)

    # --- moving and selecting -------------------------------------------------------------

    @command("move", label="move")
    def move(view: View, unit: Unit, count: Count = None, char: str | None = None, extend: bool = False) -> None:
        """Move each cursor ``count`` ``unit``s; with ``extend``, keep each Selection's anchor."""
        text = view.buffer.text
        n = count if count is not None else 1
        tab = tab_width(api, view)
        unit = Unit(unit)
        sels = view.selections.selections
        goals = service.goals(view) if unit is Unit.LINE else None
        new, kept = [], []
        moved = False
        for i, s in enumerate(sels):
            goal = goals[i] if goals is not None and i < len(goals) else service.column(text, s.head, tab)
            try:
                target = service.move(text, s.head, unit, n, char=char, goal=goal, tab=tab)
                moved = True
            except CannotMove:
                target = s.head
            new.append(Selection(s.anchor if extend else target, target))
            kept.append(goal)
        if not moved:
            raise CannotMove("can't move")
        view.select(SelectionSet.of(new, view.selections.primary))
        if unit is Unit.LINE:
            service.keep_goals(view, kept)
        view.reveal(view.selections.main.head)

    @command("object-select", label="select object")
    def select_object(view: View, object: TextObject, inner: bool = False, count: Count = None,
                      char: str | None = None) -> None:
        """Select the text object around each cursor."""
        text = view.buffer.text
        new = []
        for s in view.selections.selections:
            r = service.object(text, s.head, TextObject(object), inner=inner, count=count or 1, char=char)
            new.append(Selection(r.start, r.end) if r is not None else s)
        view.select(SelectionSet.of(new, view.selections.primary))

    @command("ranges-select", label="select ranges")
    def select_ranges(view: View, ranges: list[Range], primary: int = 0) -> None:
        """Make ``ranges`` the Selections, each with its head at its end."""
        view.select(SelectionSet.of([Selection(r.start, r.end) for r in ranges], primary))

    @command("buffer-select", label="select all")
    def select_all(view: View) -> None:
        """Select the whole Buffer."""
        view.select(SelectionSet((Selection(Position(0, 0), _text.end_of(view.buffer.text)),)))

    @command("selections-collapse", label="collapse selections")
    def collapse_selections(view: View) -> None:
        """Keep one cursor, at the primary Selection's head."""
        view.select(SelectionSet.cursor(view.selections.main.head))

    @command("line-goto", label="go to line")
    def goto_line(view: View, line: Annotated[int, Ask("Go to line: ")]) -> None:
        """Move to the first non-blank of ``line`` (1-based, clamped)."""
        text = view.buffer.text
        l = min(max(line, 1), text.line_count) - 1
        pos = Position(l, _text.first_non_blank(text.line(l)))
        view.select(SelectionSet.cursor(pos))
        view.reveal(pos)

    @command("scroll", label="scroll")
    def scroll(view: View, rows: int) -> None:
        """Scroll ``rows`` rows (negative: up); cursors move only to stay visible."""
        view.scroll_rows(rows)
        service.keep_visible(view)

    @command("page-scroll", label="scroll page")
    def scroll_page(view: View, halves: int = 2) -> None:
        """Scroll by ``halves`` half screens (vim C-f/C-b are ±2, C-d/C-u ±1), moving the cursors with the page."""
        if halves == 0:
            return
        rows = max(max(view.height, 2) * abs(halves) // 2 - (2 if abs(halves) >= 2 else 0), 1)
        delta = rows if halves > 0 else -rows
        moved = view.scroll_rows(delta) or delta
        heads = [service.move_rows(view, s.head, moved) for s in view.selections.selections]
        view.select(SelectionSet.of([Selection(p, p) for p in heads], view.selections.primary))
        service.keep_visible(view)

    @command("recenter", label="recenter")
    def recenter(view: View, where: Literal["top", "center", "bottom"] = "center") -> None:
        """Scroll so the cursor's row is at the top, center or bottom of the View."""
        head = view.selections.main.head
        view.scroll_to(head.line, row=view.line_layout(head.line).x_of(head.col)[0])
        height = max(view.height, 1)
        if where != "top":
            view.scroll_rows(-(height // 2) if where == "center" else -(height - 1))

    # --- undo --------------------------------------------------------------------------------

    @command("undo", label="undo")
    def undo(view: View, count: Count = None) -> None:
        """Undo ``count`` steps."""
        for _ in range(max(count or 1, 1)):
            if not view.buffer.undo():
                raise CannotMove("no further undo information")

    @command("redo", label="redo")
    def redo(view: View, count: Count = None) -> None:
        """Redo ``count`` steps."""
        for _ in range(max(count or 1, 1)):
            if not view.buffer.redo():
                raise CannotMove("no further redo information")

    @command("undo-travel", label="undo history travel")
    def undo_travel(view: View, steps: int) -> None:
        """Move ``steps`` states through the whole Undo Tree in the order they were made (vim g-/g+)."""
        if not view.buffer.travel(steps):
            raise CannotMove("no older state" if steps < 0 else "no newer state")

    # --- files and Buffers ---------------------------------------------------------------

    async def read_path(ctx: CommandContext, label: str) -> str:
        _, base = local_dir(ctx.view.buffer)
        initial = base.rstrip("/") + "/"
        return await ctx.prompt.read_text(label, initial=initial)

    @command("file-open", label="find file")
    async def find_file(ctx: CommandContext, view: View,
                        path: Annotated[str, Ask("Find file: ", using=read_path)]) -> None:
        """Open ``path`` (relative to the Buffer's directory, on the same Host) in this View; a file lying in
        no Workspace adopts the Current one."""
        buffer = await api.buffers.open(resolve_path(view.buffer, path), context=ctx.workspace)
        show_in(ctx, view, buffer)

    @command("buffer-save", label="save buffer")
    async def save_buffer(ctx: CommandContext, buffer: Buffer, force: bool = False) -> None:
        """Save the Buffer to its file; ``force`` overwrites a file changed on disk."""
        if buffer.location is None:
            raise ValueError(f"{buffer.name} has no file; use buffer-write")
        await api.buffers.save(buffer, force=force)
        ctx.notify(f"Wrote {buffer.location.path}", Level.SUCCESS)

    @command("buffer-write", label="write file as")
    async def write_file(ctx: CommandContext, buffer: Buffer, path: Annotated[str, Ask("Write file: ", using=read_path)],
                         force: bool = False) -> None:
        """Save the Buffer under ``path``, which it then shows."""
        to = resolve_path(buffer, path)
        await api.buffers.save(buffer, to=to, force=force)
        ctx.notify(f"Wrote {to.path}", Level.SUCCESS)

    @command("buffers-save", label="save all buffers")
    async def save_all(ctx: CommandContext) -> None:
        """Save every modified Buffer that has a file."""
        n = 0
        for b in api.buffers.all():
            if b.modified and b.location is not None:
                await api.buffers.save(b)
                n += 1
        ctx.notify(f"Saved {n} buffer{'' if n == 1 else 's'}", Level.SUCCESS)

    @command("buffer-revert", label="revert buffer")
    async def revert_buffer(buffer: Buffer) -> None:
        """Reload the Buffer from its file, as one undoable step."""
        await api.buffers.revert(buffer)

    @command("buffer-switch", label="switch buffer")
    def switch_buffer(ctx: CommandContext, view: View,
                      name: Annotated[str, Ask("Switch to buffer: ", using=choose_buffer)]) -> None:
        """Show the Buffer named ``name`` in this View (from a dock, see ``show_in``)."""
        found = api.buffers.named(name)
        if found is None:
            raise ValueError(f"no buffer named {name!r}")
        show_in(ctx, view, found)

    @command("buffer-kill", label="kill buffer")
    async def kill_buffer(ctx: CommandContext, name: str | None = None, force: bool = False) -> None:
        """Close the Buffer ``name`` (default: this View's), first asking with
        its close reasons (unsaved changes, a running job) unless ``force``."""
        b = ctx.view.buffer if name is None else api.buffers.named(name)
        if b is None:
            raise ValueError(f"no buffer named {name!r}")
        if not force and (reasons := await api.buffers.close_reasons(b)):
            if not await ctx.prompt.confirm(f"{'; '.join(reasons)}. Close {b.name} anyway? "):
                return
        api.buffers.close(b)

    def _cycle(ctx: CommandContext, view: View, step: int) -> None:
        listed = list(api.buffers.all())
        if len(listed) < 2:
            raise CannotMove("no other buffer")
        ordered = sorted(listed, key=lambda b: b.name)
        i = next((k for k, b in enumerate(ordered) if b is view.buffer), 0)
        show_in(ctx, view, ordered[(i + step) % len(ordered)])

    @command("buffer-next", label="next buffer")
    def next_buffer(ctx: CommandContext, view: View) -> None:
        """Show the next Buffer, by name."""
        _cycle(ctx, view, 1)

    @command("buffer-previous", label="previous buffer")
    def previous_buffer(ctx: CommandContext, view: View) -> None:
        """Show the previous Buffer, by name."""
        _cycle(ctx, view, -1)

    # --- Views --------------------------------------------------------------------------------

    @command("view-split", label="split view")
    def split_view(ctx: CommandContext, side: Direction = Direction.RIGHT) -> None:
        """Split this View, showing the same Buffer on ``side``."""
        ctx.layout.split(ctx.view, Direction(side))

    @command("view-close", label="close view")
    def close_view(ctx: CommandContext) -> None:
        """Close this View."""
        ctx.layout.close(ctx.view)

    @command("view-others-close", label="close other views")
    def close_other_views(ctx: CommandContext) -> None:
        """Close every other View in this View's Region (main or a dock), except dedicated ones
        (``ui.dedicated``), such as a tab bar."""
        layout = ctx.layout
        region = layout.region_of(ctx.view) or Region.MAIN
        for v in list(layout.views()):
            if v is not ctx.view and layout.region_of(v) is region and not api.settings.get(core_settings.DEDICATED, v):
                layout.close(v)

    @command("view-zoom-toggle", label="toggle zoom view")
    def toggle_zoom_view(ctx: CommandContext, count: Count = None) -> None:
        """Unzoom this View's Containers, or if none is zoomed, show only this View (and dedicated ones,
        such as a tab bar) in its ``count`` nearest Containers, or all of them."""
        if not ctx.layout.unzoom(ctx.view):
            ctx.layout.zoom(ctx.view, count)

    @command("view-focus", label="focus view")
    def focus_view(ctx: CommandContext, direction: Direction) -> None:
        """Focus the View in ``direction``."""
        other = ctx.layout.neighbor(ctx.view, Direction(direction))
        if other is None:
            raise CannotMove(f"no View {direction}")
        ctx.layout.focus(other)

    @command("view-move", label="move view")
    def move_view(ctx: CommandContext, direction: Direction) -> None:
        """Move this View one step in ``direction``."""
        ctx.layout.move(ctx.view, Direction(direction))

    @command("view-resize", label="resize view")
    def resize_view(ctx: CommandContext, axis: Axis, by: int = 1, to: float | None = None,
                    count: Count = None) -> None:
        """Grow this View by ``by`` times ``count`` Cells along ``axis`` (shrink when negative), or with
        ``to`` make it that fraction (between 0 and 1) of its split's flexible space."""
        try:
            if to is not None:
                ctx.layout.resize_to(ctx.view, Axis(axis), to)
            else:
                ctx.layout.resize(ctx.view, Axis(axis), by * (count or 1))
        except ValueError as e:
            raise CannotResize(str(e)) from None

    @command("view-balance", label="balance views")
    def balance_views(ctx: CommandContext) -> None:
        """Give the flexible Views of every split an equal share."""
        ctx.layout.balance()

    @command("view-region-move", label="move view to region")
    def move_view_to_region(ctx: CommandContext,
                            region: Annotated[Region, Ask("Move View to: ", using=choose_region)]) -> None:
        """Move this View to ``region``: main, or the left, right or bottom dock."""
        ctx.layout.move_to_region(ctx.view, Region(region))

    @command("dock-toggle", label="toggle dock")
    def toggle_dock(ctx: CommandContext, region: Annotated[Region, Ask("Toggle dock: ", using=choose_dock)]) -> None:
        """Hide the dock at ``region`` (left, right or bottom), or show it again."""
        region = Region(region)
        dock = next((d for d in ctx.layout.docks() if d.region is region), None)
        if dock is None:
            raise CannotMove(f"no {region} dock")
        ctx.layout.set_dock_shown(region, not dock.shown)

    @command("dock-focus", label="focus dock")
    def focus_dock(ctx: CommandContext, region: Annotated[Region, Ask("Focus dock: ", using=choose_dock)]) -> None:
        """Focus the most recently active View of the dock at ``region``, showing it if hidden."""
        region = Region(region)
        if region not in DOCKS or all(d.region is not region for d in ctx.layout.docks()):
            raise CannotMove(f"no {region} dock")
        ctx.layout.focus(ctx.layout.recent_view(region))

    # --- arguments -----------------------------------------------------------------------------

    @command("argument-digit", label="digit argument")
    def digit_argument(ctx: CommandContext, digit: int) -> None:
        """Add ``digit`` to the count for the next command (Emacs M-0..M-9)."""
        prev = ctx.pending.get("count")
        base = prev if isinstance(prev, int) and "universal" not in ctx.pending else 0
        sign = -1 if base < 0 or ctx.pending.get("negative") is True else 1
        value = abs(base) * 10 + digit
        args = {k: v for k, v in ctx.pending.items() if k not in ("universal", "negative")}
        args["count"] = sign * value
        ctx.keyboard.pend(**args)

    @command("argument-negative", label="negative argument")
    def negative_argument(ctx: CommandContext) -> None:
        """Make the next command's count negative (Emacs M--)."""
        args = dict(ctx.pending)
        prev = args.get("count")
        args["count"] = -abs(prev) if isinstance(prev, int) and "universal" not in args else -1
        args["negative"] = True
        args.pop("universal", None)
        ctx.keyboard.pend(**args)

    @command("argument-universal", label="universal argument")
    def universal_argument(ctx: CommandContext) -> None:
        """C-u: multiply the next command's count by four."""
        args = dict(ctx.pending)
        presses = args.get("universal")
        n = presses + 1 if isinstance(presses, int) else 1
        args.update(universal=n, count=4**n)
        ctx.keyboard.pend(**args)

    # --- prompts ---------------------------------------------------------------------------------

    def _prompt(ctx: CommandContext) -> Any:
        active = ctx.prompt.active
        if active is None:
            raise ValueError("no prompt is active")
        return active

    def _set_input(active: Any, value: str) -> None:
        view = active.view
        text = view.buffer.text
        view.buffer.apply([TextEdit(Range(Position(0, 0), _text.end_of(text)), value)])
        end = _text.end_of(view.buffer.text)
        view.select(SelectionSet.cursor(end))

    @command("prompt-accept", label="accept")
    def prompt_accept(ctx: CommandContext) -> None:
        """Accept the prompt's selected candidate, or its input, remembering it for C-p."""
        active = _prompt(ctx)
        if not active.secret:
            value = str(active.view.buffer.text)
            if value:
                entries = history.setdefault(active.label, [])
                if value in entries:
                    entries.remove(value)
                entries.append(value)
                del entries[: max(len(entries) - api.settings.get(PROMPT_HISTORY), 0)]
                if len(history) > 50:
                    history.pop(next(iter(history)))
        browsing.pop(active.label, None)
        ctx.prompt.accept()

    @command("prompt-cancel", label="cancel")
    def prompt_cancel(ctx: CommandContext) -> None:
        """Cancel the prompt."""
        active = ctx.prompt.active
        if active is not None:
            browsing.pop(active.label, None)
        ctx.prompt.cancel()

    def _history_step(ctx: CommandContext, step: int) -> None:
        active = _prompt(ctx)
        if active.secret:
            return
        entries = history.get(active.label, [])
        if not entries:
            raise CannotMove("no history")
        i = browsing.get(active.label, len(entries)) + step
        if i < 0:
            raise CannotMove("beginning of history")
        if i >= len(entries):
            browsing.pop(active.label, None)
            _set_input(active, "")
            return
        browsing[active.label] = i
        _set_input(active, entries[i])

    @command("prompt-history-previous", label="previous history")
    def prompt_history_previous(ctx: CommandContext) -> None:
        """Put the previous input of this kind of prompt in the prompt."""
        _history_step(ctx, -1)

    @command("prompt-history-next", label="next history")
    def prompt_history_next(ctx: CommandContext) -> None:
        """Put the next input of this kind of prompt in the prompt."""
        _history_step(ctx, 1)

    @command("prompt-next", label="next candidate")
    def prompt_next(ctx: CommandContext, count: Count = None) -> None:
        """Select the ``count``-th next candidate, or, with none, the next history entry."""
        active = _prompt(ctx)
        if active.candidates:
            ctx.prompt.move(count or 1)
        else:
            _history_step(ctx, 1)

    @command("prompt-previous", label="previous candidate")
    def prompt_previous(ctx: CommandContext, count: Count = None) -> None:
        """Select the ``count``-th previous candidate, or, with none, the previous history entry."""
        active = _prompt(ctx)
        if active.candidates:
            ctx.prompt.move(-(count or 1))
        else:
            _history_step(ctx, -1)

    @command("prompt-select", label="select candidate")
    def prompt_select(ctx: CommandContext, index: int) -> None:
        """Select candidate ``index``, negative counting from the end (``gg``/``G``)."""
        _prompt(ctx)
        ctx.prompt.select(index)

    @command("prompt-mark-toggle", label="toggle mark")
    def prompt_toggle_mark(ctx: CommandContext) -> None:
        """Mark the selected candidate of a prompt that accepts several, or unmark it."""
        _prompt(ctx)
        ctx.prompt.toggle_mark()

    @command("ignore", label="ignore")
    def ignore() -> None:
        """Do nothing. Bound to shadow keys where they don't belong, such as the leader in a prompt."""

    for fn in (insert_text, insert_newline, insert_tab, open_line, delete, delete_range, replace_range, apply_edits,
               change_case, shift_lines, join_lines, transpose_chars, move, select_object, select_ranges, select_all,
               collapse_selections, goto_line, scroll, scroll_page, recenter, undo, redo, undo_travel, find_file,
               save_buffer, write_file, save_all, revert_buffer, switch_buffer, kill_buffer, next_buffer,
               previous_buffer, split_view, close_view, close_other_views, toggle_zoom_view, focus_view, move_view,
               resize_view, balance_views, move_view_to_region, toggle_dock, focus_dock,
               digit_argument, negative_argument, universal_argument, prompt_accept, prompt_cancel,
               prompt_history_previous, prompt_history_next, prompt_next, prompt_previous, prompt_select,
               prompt_toggle_mark, ignore):
        api.register_command(fn)
