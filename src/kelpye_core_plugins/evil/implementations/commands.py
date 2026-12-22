"""evil's commands: typed, so agents drive them without keys.
Keys reach them through the state Keymaps of ``keymaps.py`` and Pending
Arguments (``count``, ``register``, ``operator``, ``operator_count``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, Literal

from kelpye_core_plugins.evil.implementations import motions as m
from kelpye_core_plugins.evil.implementations.state import (
    EvilState,
    Spot,
    Visual,
    actor,
)
from kelpye_core_plugins.editing.interfaces import CannotMove
from kelpye_core_plugins.evil.interfaces import INSERT, NORMAL, OPERATOR_PENDING, STATES, VISUAL, MotionKind, RegisterValue
from kelpye.interfaces.runtime.command import CommandContext, PendingArg, MouseRegion, command
from kelpye.interfaces.text.selection import Selection, SelectionSet, map_position
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.keymap import KeyState
from kelpye.interfaces.ui.view import View

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.plugin import PluginApi

Count = Annotated[int | None, PendingArg()]
Register = Annotated[str | None, PendingArg()]
OPERATORS = ("delete", "yank", "change", "shift-right", "shift-left", "toggle-case", "lower", "upper")
EDIT_OPERATORS = frozenset(OPERATORS) - {"yank"}
CASE_OPERATORS = frozenset({"toggle-case", "lower", "upper"})
SECRET_CASE = "can't change case in a secret prompt"
"""A secret prompt's Buffer holds masks: changing their case would write masks into the input."""
type Operator = Literal["delete", "yank", "change", "shift-right", "shift-left", "toggle-case", "lower", "upper"]


async def read_char(ctx: CommandContext) -> str:
    """One typed character (RET is a newline); ESC gives up."""
    key = await ctx.keyboard.read_key()
    if key.chord.key == "escape":
        raise CannotMove("cancelled")
    if key.chord.key == "return":
        return "\n"
    if key.chord.key == "tab":
        return "\t"
    if key.text:
        return key.text
    if len(key.chord.key) == 1 and not key.chord.mods:
        return key.chord.key
    raise CannotMove(f"not a character: {key.chord.key}")


def _line_indent(line: str) -> str:
    return line[: len(line) - len(line.lstrip(" \t"))]


def editable(view: View) -> bool:
    return all(view.buffer.editable_at(s.range.start) for s in view.selections.selections)


def register(api: PluginApi, ev: EvilState) -> None:
    # --- states ------------------------------------------------------------------------------

    @command("evil-state-set", label="set state")
    def evil_set_state(view: View, state: str) -> None:
        """Put the View in a Key State: normal, insert, visual, operator-pending or emacs."""
        key_state = KeyState(state)
        if key_state not in STATES:
            raise ValueError(f"not an evil state: {state!r}")
        if key_state == INSERT:
            ev.start_session(view)
        elif key_state == VISUAL:
            enter_visual(view, "char")
        else:
            ev.set_state(view, key_state)

    @command("evil-normal", label="normal state")
    async def evil_normal_state(view: View) -> None:
        """Leave insert state (ESC): repeat the insert for its count and step left."""
        await ev.finish_insert(view)

    @command("evil--normal-escape", label="keep primary cursor", internal=True)
    def evil_normal_escape(view: View) -> None:
        """ESC in normal state: keep only the primary cursor."""
        ev.cursors(view, [view.selections.main.head], 0)
        ev.clamp(view)

    # --- prefix arguments --------------------------------------------------------------------

    @command("evil-argument-digit", label="count")
    async def evil_digit_argument(ctx: CommandContext, view: View, digit: int) -> None:
        """Add a digit to the pending count; 0 with no count moves to the line's start."""
        pending = dict(ctx.pending)
        count = pending.get("count")
        if digit == 0 and not isinstance(count, int):
            if view.key_state == OPERATOR_PENDING:
                await run_operator(ctx, view, pending.get("operator"), motion="line-start", count=None,
                                   operator_count=pending.get("operator_count"), register=pending.get("register"))
            else:
                await move_selections(ctx, view, "line-start", None, None, view.key_state == VISUAL)
            return
        pending["count"] = (count if isinstance(count, int) else 0) * 10 + digit
        if pending["count"] > 999_999:
            raise ValueError("count too large")
        ctx.keyboard.pend(**pending)

    @command("evil-register-use", label="use register")
    async def evil_use_register(ctx: CommandContext, name: str | None = None) -> None:
        """Name the register for the next command (vim's ``"``)."""
        if name is None:
            name = await read_char(ctx)
        from kelpye_core_plugins.evil.implementations.registers import check_name

        check_name(name)
        ctx.keyboard.pend(**{**ctx.pending, "register": name})

    # --- motions -----------------------------------------------------------------------------

    async def target(ctx: CommandContext | None, view: View, pos: Position, motion: str, count: int | None,
                     char: str | None, goal: int | None, operator: bool) -> Position:
        text = view.buffer.text
        n = count or 1
        match motion:
            case "repeat-find" | "reverse-find":
                if ev.last_find is None:
                    raise CannotMove("no previous find")
                name, ch = ev.last_find
                if motion == "reverse-find":
                    name = {"find": "back-find", "back-find": "find", "till": "back-till", "back-till": "till"}[name]
                if name in ("till", "back-till"):
                    # Repeating a till that stands next to its char looks past it (vim's cpo without ;).
                    step = 1 if name == "till" else -1
                    nxt = Position(pos.line, max(pos.col + step, 0))
                    try:
                        return m.basic_motion(ev.ed, text, nxt, name, count, char=ch, operator=operator)
                    except CannotMove:
                        pass
                return m.basic_motion(ev.ed, text, pos, name, count, char=ch, operator=operator)
            case "view-top" | "view-middle" | "view-bottom":
                shown = view.visible_rows()
                if not shown:
                    return m.first_non_blank(text, view.top_line)
                k = {"view-top": min(n - 1, len(shown) - 1), "view-bottom": max(len(shown) - n, 0),
                     "view-middle": (len(shown) - 1) // 2}[motion]
                start = shown[k].start
                return m.first_non_blank(text, start.line) if start.col == 0 else start
            case "row-start" | "row-end":
                laid = view.line_layout(pos.line)
                row = laid.x_of(pos.col)[0]
                if motion == "row-start":
                    return Position(pos.line, laid.span(row)[0])
                col = laid.col_at(row, 1 << 30)
                return Position(pos.line, col if row + 1 < laid.rows else max(col - 1, laid.span(row)[0]))
            case "half-page-down" | "half-page-up" | "page-down" | "page-up":
                rows = max(view.height // (2 if motion.startswith("half") else 1), 1)
                line = pos.line + rows * n * (1 if motion.endswith("down") else -1)
                return m.first_non_blank(text, min(max(line, 0), text.line_count - 1))
            case "mark" | "mark-line":
                found = ev.mark(view, char or "")
                if found is None:
                    raise CannotMove(f"mark not set: {char}")
                found = text.clamp(found)
                return m.first_non_blank(text, found.line) if motion == "mark-line" else found
            case "search-next" | "search-prev" | "search-word" | "back-search-word" \
                    | "search-word-part" | "back-search-word-part":
                from kelpye_core_plugins.evil.implementations import search

                return await search.motion(ev, ctx, view, pos, motion, n)
        if motion in m.FIND_MOTIONS:
            if not char:
                raise ValueError(f"{motion} needs a char")
            ev.last_find = (motion, char)
        return m.basic_motion(ev.ed, text, pos, motion, count, char=char, goal=goal, tab=ev.tab(view),
                              operator=operator)

    async def motion_char(ctx: CommandContext, motion: str, char: str | None) -> str | None:
        if char is None and m.MOTIONS[motion].needs_char:
            return await read_char(ctx)
        return char

    async def move_selections(ctx: CommandContext, view: View, motion: str, count: int | None, char: str | None,
                              extend: bool) -> None:
        if motion not in m.MOTIONS:
            raise ValueError(f"unknown motion {motion!r}")
        char = await motion_char(ctx, motion, char)
        text = view.buffer.text
        info = m.MOTIONS[motion]
        if info.jump:
            ev.push_jump(view)
        vertical = motion in ("down", "up", "line-down", "line-up")
        screen = motion in ("down", "up") and count is None and view.wraps
        goals = ev.ed.goals(view, rows=screen) if vertical else None
        tab = ev.tab(view)
        visual = view.key_state == VISUAL
        kind, vims = ev.vim_selections(view) if visual else ("char", [])
        heads = [v.head for v in vims] if visual else [s.head for s in view.selections.selections]
        new: list[Position] = []
        kept: list[int] = []
        moved = False
        for i, head in enumerate(heads):
            if goals is not None and i < len(goals):
                goal = goals[i]
            else:
                goal = view.line_layout(head.line).x_of(head.col)[1] if screen else ev.ed.column(text, head, tab)
            try:
                if screen:
                    p = screen_row(view, head, 1 if motion == "down" else -1, goal)
                else:
                    p = await target(ctx, view, head, motion, count, char, goal, operator=False)
                moved = True
            except CannotMove:
                if len(heads) == 1:
                    raise
                p = head
            if motion in ("line-end",) and count is None:
                goal = 1 << 30  # $ sticks to line ends on j/k
            new.append(p if visual or view.key_state == INSERT else m.clamp_normal(text, p))
            kept.append(goal)
        if not moved:
            raise CannotMove("can't move")
        if visual:
            ev.show_visual(view, kind, [m.VimSel(v.anchor, h) for v, h in zip(vims, new)])
        elif extend:
            sels = [Selection(s.anchor, p) for s, p in zip(view.selections.selections, new)]
            view.select(SelectionSet.of(sels, view.selections.primary))
        else:
            ev.cursors(view, new)
        if vertical:
            ev.ed.keep_goals(view, kept, rows=screen)
        elif motion == "line-end":
            ev.ed.keep_goals(view, kept, rows=view.wraps)  # the goal past any end sticks for j/k either way
        view.reveal(view.selections.main.head)

    def screen_row(view: View, pos: Position, step: int, goal: int) -> Position:
        """``pos`` moved ``step`` (±1) screen rows, to cell ``goal`` of the row."""
        p = ev.ed.move_rows(view, pos, step, goal=goal)
        laid = view.line_layout(pos.line)
        if p.line == pos.line and laid.x_of(p.col)[0] == laid.x_of(pos.col)[0]:
            raise CannotMove("last row" if step > 0 else "first row")
        return p

    @command("evil-move", label="motion")
    async def evil_move(ctx: CommandContext, view: View, motion: str, count: Count = None, char: str | None = None,
                        extend: bool = False) -> None:
        """Move every cursor by a vim motion (``word``, ``line-end``, ``find`` ...); in visual state, extend."""
        await move_selections(ctx, view, motion, count, char, extend)

    # --- operators ---------------------------------------------------------------------------

    @command("evil-operator-start", label="operator")
    async def evil_operator_start(ctx: CommandContext, view: View, operator: str, count: Count = None,
                                  register: Register = None) -> None:
        """Wait for a motion or text object for ``operator`` (d, c, y ...); in visual state, apply it to the
        selection."""
        if operator not in OPERATORS:
            raise ValueError(f"unknown operator {operator!r}")
        if view.key_state == VISUAL:
            await run_operator(ctx, view, operator, motion="selection", count=count, register=register)
            return
        args: dict[str, Any] = {"operator": operator}
        if count is not None:
            args["operator_count"] = count
        if register is not None:
            args["register"] = register
        ev.set_state(view, OPERATOR_PENDING)
        ctx.keyboard.pend(**args)

    @command("evil-operator-apply", label="operator")
    async def evil_operator(ctx: CommandContext, view: View, operator: Annotated[str | None, PendingArg()] = None,
                            motion: str | None = None, object: str | None = None, inner: bool = False,
                            char: str | None = None, count: Count = None,
                            operator_count: Annotated[int | None, PendingArg()] = None,
                            register: Register = None) -> None:
        """Apply ``operator`` over a ``motion`` (or ``line``, ``selection``) or a text ``object``,
        at every Selection, as one change."""
        await run_operator(ctx, view, operator, motion=motion, object=object, inner=inner, char=char, count=count,
                           operator_count=operator_count, register=register)

    async def run_operator(ctx: CommandContext, view: View, operator: Any, *, motion: str | None = None,
                           object: str | None = None, inner: bool = False, char: str | None = None,
                           count: Any = None, operator_count: Any = None, register: Any = None) -> None:
        if operator not in OPERATORS:
            ev.set_state(view, NORMAL)
            raise ValueError("no operator is pending")
        if (motion is None) == (object is None):
            raise ValueError("give exactly one of motion and object")
        if operator != "yank" and not editable(view):
            ev.set_state(view, NORMAL)
            raise ValueError(f"{view.buffer.name} is read-only")
        if operator in CASE_OPERATORS and ev.secret(view):
            ev.set_state(view, NORMAL)
            raise ValueError(SECRET_CASE)
        n = (count or 1) * (operator_count or 1) if (count or operator_count) else None
        if motion is not None and motion not in ("line", "selection", "selection-lines"):
            if motion not in m.MOTIONS:
                raise ValueError(f"unknown motion {motion!r}")
            char = await motion_char(ctx, motion, char)
        if object is not None and object not in m.OBJECTS:
            raise ValueError(f"unknown text object {object!r}")
        text = view.buffer.text
        was_visual = view.key_state == VISUAL
        ranges: list[m.OpRange] = []
        if motion in ("selection", "selection-lines"):
            kind = ev.visual.get(view.id, Visual("char")).kind if was_visual else "char"
            if motion == "selection-lines":
                kind = "line"
            ranges = m.selection_ranges(text, view.selections.selections, kind)
        else:
            for s in view.selections.selections:
                cur = s.head
                r = await operator_range(ctx, view, cur, operator, motion, object, inner, char, n)
                if r is not None:
                    ranges.append(r)
        if not ranges:
            ev.set_state(view, NORMAL)
            raise CannotMove("nothing to operate on")
        with api.span("evil.operator", selections=len(ranges)):
            if operator == "change":
                record = None
                if not was_visual:
                    record = ev.record(view, "evil-operator-apply", {
                        "operator": operator, "motion": motion, "object": object, "inner": inner, "char": char,
                        "count": n, "register": register})
                ev.visual.pop(view.id, None)
                ev.start_session(view, 1, record)
                apply_change(view, ranges, register)
                return
            if operator in EDIT_OPERATORS and not was_visual:
                ev.record(view, "evil-operator-apply", {"operator": operator, "motion": motion, "object": object,
                                                  "inner": inner, "char": char, "count": n, "register": register})
            if was_visual:
                visual = ev.visual.pop(view.id, Visual("char"))
                r0 = view.selections.main.range
                ev.put_mark(view.buffer, "<", r0.start)
                ev.put_mark(view.buffer, ">", r0.end)
                ev.last_visual[view.buffer.id] = (view.selections, visual.kind)
            apply_operator(view, operator, ranges, register)
        view.set_key_state(NORMAL)
        ev.clamp(view)

    async def operator_range(ctx: CommandContext, view: View, cur: Position, operator: str, motion: str | None,
                             object: str | None, inner: bool, char: str | None, n: int | None) -> m.OpRange | None:
        text = view.buffer.text
        if object is not None:
            return m.object_range(ev.ed, text, cur, object, inner, n or 1, char)
        assert motion is not None
        if motion == "line":
            last = min(cur.line + (n or 1) - 1, text.line_count - 1)
            return m.OpRange(m.whole_lines(text, cur.line, last), True)
        kind = m.MOTIONS[motion].kind
        if operator == "change" and motion in ("word", "big-word"):
            end = m.change_word_target(ev.ed, text, cur, n or 1, motion == "big-word")
            if end is not None:
                return m.motion_range(text, cur, end, MotionKind.INCLUSIVE)
        if m.MOTIONS[motion].jump:
            ev.push_jump(view)
        try:
            end = await target(ctx, view, cur, motion, n, char, None, operator=True)
        except CannotMove:
            if motion in ("word", "big-word"):  # dw on the last word deletes to the end
                end = Position(text.line_count - 1, len(text.line(text.line_count - 1)))
            else:
                raise
        if motion in ("line-end",):
            end = Position(end.line, len(text.line(end.line)))
            kind = MotionKind.EXCLUSIVE
        return m.motion_range(text, cur, end, kind, word_motion=motion in ("word", "big-word"))

    def take_texts(view: View, ranges: list[m.OpRange]) -> RegisterValue:
        text = view.buffer.text
        linewise = all(r.linewise for r in ranges)
        texts = []
        for r in ranges:
            t = text.slice(r.range)
            if linewise:
                # A whole-lines range holds its trailing newline, or on the last line the one before.
                if t.endswith("\n"):
                    t = t[:-1]
                elif t.startswith("\n"):
                    t = t[1:]
            texts.append(t)
        return RegisterValue(tuple(texts), "line" if linewise else "char", actor.get(), "yank")

    def store(view: View, value: RegisterValue, register: Any, origin: str) -> None:
        v = RegisterValue(value.texts, value.kind, value.writer, origin)  # type: ignore[arg-type]
        ev.write_register(view, register if isinstance(register, str) else None, v)

    def apply_operator(view: View, operator: str, ranges: list[m.OpRange], register: Any) -> None:
        text = view.buffer.text
        buffer = view.buffer
        ordered = sorted(ranges, key=lambda r: r.range.start)
        lo = ordered[0].range.start
        if operator == "yank":
            store(view, take_texts(view, ranges), register, "yank")
            ev.put_mark(buffer, "[", lo)
            ev.put_mark(buffer, "]", ordered[-1].range.end)
            heads = [s.head for s in view.selections.selections]
            if view.key_state == VISUAL or len(heads) != len(ordered):
                ev.cursors(view, [r.range.start for r in ordered])
                return
            cursors = []
            for r, h in zip(ordered, heads):
                if r.linewise:
                    first = r.range.start.line + (1 if r.range.start.col > 0 else 0)
                    cursors.append(Position(first, h.col) if first < h.line else h)
                else:
                    cursors.append(min(r.range.start, h))
            ev.cursors(view, [m.clamp_normal(text, c) for c in cursors])
            return
        if operator == "delete":
            store(view, take_texts(view, ranges), register, "delete")
            edits = merge([TextEdit(r.range, "") for r in ordered])
            buffer.apply(edits)
            new = buffer.text
            cursors = []
            for r in ordered:
                p = map_position(r.range.start, edits)
                if r.linewise:
                    line = p.line + 1 if p.col > 0 else p.line
                    p = m.first_non_blank(new, min(line, new.line_count - 1))
                cursors.append(p)
            ev.cursors(view, cursors)
            ev.put_mark(buffer, ".", cursors[0])
            return
        if operator in ("shift-right", "shift-left"):
            indent = ev.api.settings.find("editing.indent_unit")
            unit = ev.api.settings.get(indent, view) if indent is not None else "    "
            lines: set[int] = set()
            for r in ordered:
                rr = r.range
                last = rr.end.line - 1 if rr.end.col == 0 and rr.end.line > rr.start.line else rr.end.line
                lines.update(range(rr.start.line, last + 1))
            edits = []
            for ln in sorted(lines):
                s = text.line(ln)
                if operator == "shift-right":
                    if s:
                        edits.append(TextEdit(Range(Position(ln, 0), Position(ln, 0)), unit))
                else:
                    cut, width = 0, 0
                    while cut < len(s) and s[cut] in " \t" and width < len(unit):
                        width += len(unit) if s[cut] == "\t" else 1
                        cut += 1
                    if cut:
                        edits.append(TextEdit(Range(Position(ln, 0), Position(ln, cut)), ""))
            if edits:
                buffer.apply(edits)
            first = min(lines)
            ev.cursors(view, [m.first_non_blank(buffer.text, first)])
            return
        convert = {"toggle-case": str.swapcase, "lower": str.lower, "upper": str.upper}[operator]
        edits = merge([TextEdit(r.range, convert(text.slice(r.range))) for r in ordered if not r.range.empty])
        if edits:
            buffer.apply(edits)
        ev.cursors(view, [r.range.start for r in ordered])

    def apply_change(view: View, ranges: list[m.OpRange], register: Any) -> None:
        text = view.buffer.text
        store(view, take_texts(view, ranges), register, "delete")
        edits = []
        homes: list[str] = []
        for r in sorted(ranges, key=lambda r: r.range.start):
            if r.linewise:
                rr = r.range
                first = rr.start.line if rr.start.col == 0 else rr.start.line + 1
                last = rr.end.line - 1 if rr.end.col == 0 and rr.end.line > first else rr.end.line
                last = max(last, first)
                indent = _line_indent(text.line(first))
                edits.append(TextEdit(Range(Position(first, 0), Position(last, len(text.line(last)))), indent))
                homes.append(indent)
            else:
                edits.append(TextEdit(r.range, ""))
                homes.append("")
        batch = merge(edits)
        view.buffer.apply(batch)
        cursors = []
        for e in batch:
            p = map_position(e.range.start, batch)
            cursors.append(Position(p.line, p.col + len(e.text)))
        ev.cursors(view, cursors)

    def merge(edits: list[TextEdit]) -> list[TextEdit]:
        out: list[TextEdit] = []
        for e in sorted(edits, key=lambda e: (e.range.start, e.range.end)):
            if out and e.range.start < out[-1].range.end:
                prev = out[-1]
                out[-1] = TextEdit(Range(prev.range.start, max(prev.range.end, e.range.end)), prev.text)
            else:
                out.append(e)
        return out

    # --- visual ------------------------------------------------------------------------------

    def enter_visual(view: View, kind: str) -> None:
        text = view.buffer.text
        if view.key_state == INSERT:
            ev.end_session(view)
        heads = [m.clamp_normal(text, s.head) for s in view.selections.selections]
        view.set_key_state(VISUAL)
        ev.show_visual(view, kind, [m.VimSel(h, h) for h in heads])

    @command("evil-visual", label="visual")
    def evil_visual(view: View, kind: Literal["char", "line"] = "char") -> None:
        """Start visual state (``v``/``V``); the same key again leaves it, the other switches kind."""
        if view.key_state != VISUAL:
            enter_visual(view, kind)
            return
        current, vims = ev.vim_selections(view)
        if current == kind:
            ev.set_state(view, NORMAL)
        else:
            ev.show_visual(view, kind, vims)

    @command("evil-visual-restore", label="reselect visual")
    def evil_visual_restore(view: View) -> None:
        """Select the last visual Selections of this Buffer again (``gv``)."""
        last = ev.last_visual.get(view.buffer.id)
        if last is None:
            raise CannotMove("no previous visual selection")
        sels, kind = last
        text = view.buffer.text
        clamped = SelectionSet.of([Selection(text.clamp(s.anchor), text.clamp(s.head)) for s in sels.selections],
                                  sels.primary)
        view.set_key_state(VISUAL)
        view.select(clamped)
        ev.visual[view.id] = Visual(kind)

    @command("evil-visual-exchange", label="swap selection ends")
    def evil_visual_exchange(view: View) -> None:
        """Swap each visual Selection's ends (``o``)."""
        kind, vims = ev.vim_selections(view)
        ev.show_visual(view, kind, [m.VimSel(v.head, v.anchor) for v in vims])

    @command("evil-visual-object-select", label="text object")
    def evil_visual_object(view: View, object: str, inner: bool = False, count: Count = None,
                           char: str | None = None) -> None:
        """Select a text object around each Selection (``viw``, ``va(`` ...)."""
        text = view.buffer.text
        kind, vims = ev.vim_selections(view)
        out = []
        for v in vims:
            r = m.object_range(ev.ed, text, v.head, object, inner, count or 1, char)
            if r is None or r.range.empty:
                out.append(v)
                continue
            out.append(m.VimSel(r.range.start, m.char_before(text, r.range.end)))
            if r.linewise:
                kind = "line"
        ev.show_visual(view, kind, out)

    @command("evil-visual-insert", label="insert at selection")
    def evil_visual_insert(view: View, at: Literal["start", "end"]) -> None:
        """Insert at the start or end of each visual Selection (``I``/``A``)."""
        sels = view.selections.selections
        positions = [s.range.start if at == "start" else s.range.end for s in sels]
        ev.visual.pop(view.id, None)
        view.set_key_state(NORMAL)
        ev.cursors(view, positions)
        ev.start_session(view)

    # --- inserting -------------------------------------------------------------------------

    @command("evil-insert", label="insert")
    def evil_insert(view: View, at: Literal["here", "after", "indent", "line-end", "line-start", "last-insert"] = "here",
                    count: Count = None) -> None:
        """Enter insert state at a place relative to each cursor (``i a I A gI gi``)."""
        if not editable(view):
            raise ValueError(f"{view.buffer.name} is read-only")
        text = view.buffer.text
        positions = []
        for s in view.selections.selections:
            p = s.head
            line = text.line(p.line)
            match at:
                case "after":
                    p = Position(p.line, min(p.col + 1, len(line)))
                case "indent":
                    p = m.first_non_blank(text, p.line)
                case "line-end":
                    p = Position(p.line, len(line))
                case "line-start":
                    p = Position(p.line, 0)
                case "last-insert":
                    p = text.clamp(ev.mark(view, "^") or p)
                case "here":
                    pass
            positions.append(p)
        ev.cursors(view, positions)
        rec = ev.record(view, "evil-insert", {"at": at if at != "last-insert" else "here", "count": count})
        ev.start_session(view, count or 1, rec)

    @command("evil-line-open", label="open line")
    async def evil_open_line(view: View, above: bool = False, count: Count = None) -> None:
        """Open a line below (``o``) or above (``O``) and insert there."""
        if not editable(view):
            raise ValueError(f"{view.buffer.name} is read-only")
        rec = ev.record(view, "evil-line-open", {"above": above, "count": count})
        ev.start_session(view, count or 1, rec)
        await api.commands.run("line-open", view=view, above=above)

    @command("evil-normal-once", label="one normal command")
    def evil_insert_one_command(ctx: CommandContext, view: View) -> None:
        """Run one normal-state command, then return to insert state (``C-o``)."""
        session = ev.sessions.get(view.id)
        if session is None:
            raise ValueError("not in insert state")
        session.hold.split()
        session.one_command = ctx.invocation
        view.set_key_state(NORMAL)

    @command("evil-register-insert", label="insert register")
    async def evil_insert_register(ctx: CommandContext, view: View, name: str | None = None) -> None:
        """Insert a register's text at every cursor (``C-r``)."""
        active = ctx.prompt.active
        if active is not None and active.view is view and active.secret:
            raise ValueError("registers can't be inserted into a secret prompt")
        if name is None:
            name = await read_char(ctx)
        value = await ev.read_register(ctx, view, name)
        if value is None:
            raise ValueError(f"register {name} is empty")
        await api.commands.run("text-insert", view=view, text=value.text + ("\n" if value.kind == "line" else ""))
        session = ev.sessions.get(view.id)
        if session is not None:
            session.runs.append(("text-insert", {"text": value.text}))

    @command("evil-to-indent-delete", label="delete to indent")
    def evil_delete_to_indent(view: View) -> None:
        """Delete back to the line's first non-blank, or to its start (``C-u`` in insert)."""
        text = view.buffer.text
        edits = []
        for s in view.selections.selections:
            p = s.head
            fnb = m.first_non_blank(text, p.line)
            start = fnb if p.col > fnb.col else Position(p.line, 0)
            if start < p:
                edits.append(TextEdit(Range(start, p), ""))
        if edits:
            view.buffer.apply(merge(edits))

    # --- small changes ----------------------------------------------------------------------

    @command("evil-char-replace", label="replace char")
    async def evil_replace_char(ctx: CommandContext, view: View, char: str | None = None, count: Count = None) -> None:
        """Replace ``count`` characters under each cursor with ``char`` (``r``)."""
        if char is None:
            char = await read_char(ctx)
        n = count or 1
        text = view.buffer.text
        if view.key_state == VISUAL:
            edits = []
            for s in view.selections.selections:
                piece = text.slice(s.range)
                edits.append(TextEdit(s.range, "".join(c if c == "\n" else char for c in piece)))
            view.buffer.apply(merge(edits))
            ev.set_state(view, NORMAL)
            return
        edits, cursors = [], []
        for s in view.selections.selections:
            p = s.head
            if p.col + n > len(text.line(p.line)):
                continue
            edits.append(TextEdit(Range(p, Position(p.line, p.col + n)), "\n" if char == "\n" else char * n))
            cursors.append(p)
        if not edits:
            raise CannotMove("not enough characters")
        ev.record(view, "evil-char-replace", {"char": char, "count": count})
        batch = merge(edits)
        view.buffer.apply(batch)
        new = view.buffer.text
        out = []
        for e in batch:
            p = map_position(e.range.start, batch)
            out.append(Position(p.line + 1, 0) if char == "\n" else Position(p.line, p.col + n - 1))
        ev.cursors(view, [m.clamp_normal(new, p) for p in out])

    @command("evil-char-case-toggle", label="toggle case")
    def evil_toggle_case_char(view: View, count: Count = None) -> None:
        """Toggle the case of ``count`` characters and move past them (``~``)."""
        if ev.secret(view):
            raise ValueError(SECRET_CASE)
        n = count or 1
        text = view.buffer.text
        edits, cursors = [], []
        for s in view.selections.selections:
            p = s.head
            line = text.line(p.line)
            end = min(p.col + n, len(line))
            if end > p.col:
                edits.append(TextEdit(Range(p, Position(p.line, end)), line[p.col:end].swapcase()))
            cursors.append(m.clamp_normal(text, Position(p.line, end)))
        ev.record(view, "evil-char-case-toggle", {"count": count})
        if edits:
            view.buffer.apply(merge(edits))
        ev.cursors(view, cursors)

    @command("evil-lines-join", label="join lines")
    async def evil_join(view: View, spaces: bool = True, count: Count = None) -> None:
        """Join lines (``J``, ``gJ``)."""
        if view.key_state != VISUAL:
            ev.record(view, "evil-lines-join", {"spaces": spaces, "count": count})
        await api.commands.run("lines-join", view=view, count=count, spaces=spaces)
        if view.key_state == VISUAL:
            ev.visual.pop(view.id, None)
            view.set_key_state(NORMAL)
        ev.clamp(view)

    @command("evil-paste", label="paste")
    async def evil_paste(ctx: CommandContext, view: View, after: bool = True, count: Count = None,
                         register: Register = None) -> None:
        """Paste a register after (``p``) or before (``P``) each cursor, or over a visual Selection."""
        if ev.secret(view):
            raise ValueError("registers can't be pasted into a secret prompt")
        name = register or '"'
        value = await ev.read_register(ctx, view, name)
        if value is None or not value.texts:
            raise ValueError(f"register {name} is empty")
        n = count or 1
        text = view.buffer.text
        sels = view.selections.selections
        per = len(value.texts) == len(sels)
        visual = view.key_state == VISUAL
        if not visual:
            ev.record(view, "evil-paste", {"after": after, "count": count, "register": register})
        edits, firsts = [], []
        replaced = None
        if visual:
            kind = ev.visual.get(view.id, Visual("char")).kind
            ranges = m.selection_ranges(text, sels, kind)
            replaced = take_texts(view, ranges)
        for i, s in enumerate(sels):
            piece = value.texts[i] if per else value.text
            if value.kind == "line":
                block = "\n".join([piece] * n)
                if visual:
                    r = ranges[i].range  # type: ignore[possibly-undefined]
                    if ranges[i].linewise:  # type: ignore[possibly-undefined]
                        new_text = block + "\n" if r.end.col == 0 else ("\n" + block if r.start.col > 0 else block)
                    else:
                        new_text = "\n" + block + "\n"
                    edits.append(TextEdit(r, new_text))
                    firsts.append(("line", r.start, new_text))
                elif after:
                    end = Position(s.head.line, len(text.line(s.head.line)))
                    edits.append(TextEdit(Range(end, end), "\n" + block))
                    firsts.append(("line-after", end, block))
                else:
                    start = Position(s.head.line, 0)
                    edits.append(TextEdit(Range(start, start), block + "\n"))
                    firsts.append(("line", start, block))
            else:
                block = piece * n
                if visual:
                    r = ranges[i].range  # type: ignore[possibly-undefined]
                    edits.append(TextEdit(r, block))
                    firsts.append(("char", r.start, block))
                else:
                    line = text.line(s.head.line)
                    at = Position(s.head.line, min(s.head.col + 1, len(line))) if after and line else s.head
                    edits.append(TextEdit(Range(at, at), block))
                    firsts.append(("char", at, block))
        batch = merge(edits)
        view.buffer.apply(batch)
        new = view.buffer.text
        cursors = []
        for kind_, at, block in firsts:
            p = map_position(at, batch)
            if kind_ == "line-after":
                cursors.append(m.first_non_blank(new, min(p.line + 1, new.line_count - 1)))
            elif kind_ == "line":
                line = p.line + (1 if p.col > 0 else 0)
                cursors.append(m.first_non_blank(new, min(line, new.line_count - 1)))
            else:
                *above, last = block.split("\n")
                end = Position(p.line + len(above), (len(last) if above else p.col + len(last)))
                cursors.append(m.char_before(new, end) if end.col > 0 else end)
        if visual:
            ev.visual.pop(view.id, None)
            view.set_key_state(NORMAL)
            if replaced is not None and name == '"':
                store(view, replaced, None, "delete")
        ev.cursors(view, [m.clamp_normal(new, p) for p in cursors])

    # --- repeat ------------------------------------------------------------------------------

    @command("evil-repeat", label="repeat")
    async def evil_repeat(view: View, count: Count = None) -> None:
        """Repeat the last change made by this actor (``.``), with a new count if given."""
        rec = ev.records.get(actor.get())
        if rec is None:
            raise CannotMove("no change to repeat")
        args = dict(rec.args)
        if count is not None:
            args["count"] = count
        with api.span("evil.repeat", runs=len(rec.runs)):
            ev.replaying = True
            try:
                await api.commands.run(rec.command, view=view, chosen=True, **args)  # a dispatcher
                if view.key_state == INSERT:
                    session = ev.sessions.get(view.id)
                    await ev.replay_runs(view, rec.runs)
                    if session is not None:
                        session.runs = list(rec.runs)
                    await ev.finish_insert(view)
            finally:
                ev.replaying = False

    @command("evil-undo-boundary-set", label="undo boundary")
    def evil_undo_boundary(view: View) -> None:
        """Start a new undo step inside the current insert session (vim's ``C-g u``)."""
        session = ev.sessions.get(view.id)
        if session is not None:
            session.hold.split()

    # --- marks and jumps ------------------------------------------------------------------

    @command("evil-mark-set", label="set mark")
    async def evil_set_mark(ctx: CommandContext, view: View, name: str | None = None) -> None:
        """Set mark ``name`` (a-z in this Buffer, A-Z across Buffers) at the cursor (``m``)."""
        if name is None:
            name = await read_char(ctx)
        ev.set_mark(view, name, view.selections.main.head)

    @command("evil-marks-list", label="list marks")
    def evil_marks(view: View) -> dict[str, list[int]]:
        """This Buffer's marks and the global marks set in it, as [line, col] (0-based)."""
        out = {k: [s.pos.line, s.pos.col] for k, s in ev.marks.get(view.buffer.id, {}).items()}
        out.update({k: [s.pos.line, s.pos.col] for k, (b, s) in ev.global_marks.items() if b == view.buffer.id})
        return out

    @command("evil-jump", label="jump list")
    def evil_jump(view: View, steps: int = -1) -> None:
        """Move through this View's jump list (``C-o`` back, ``TAB`` forward)."""
        entries, i = ev.jumps.get(view.id, ([], 0))
        if steps < 0 and i == len(entries):
            head = view.selections.main.head
            if not entries or (entries[-1][0], entries[-1][1].pos) != (view.buffer.id, head):
                entries = entries + [(view.buffer.id, Spot(head, view.buffer.version))]
        j = i + steps
        if not 0 <= j < len(entries):
            raise CannotMove("at the end of the jump list")
        ev.jumps[view.id] = (entries, j)
        buffer_id, pos = entries[j][0], entries[j][1].pos
        if buffer_id != view.buffer.id:
            b = api.buffers.get(buffer_id)
            if b is None:
                raise CannotMove("that buffer is closed")
            view.show(b)
        text = view.buffer.text
        ev.cursors(view, [m.clamp_normal(text, text.clamp(pos))], 0)
        view.reveal(view.selections.main.head)

    # --- emacs state ---------------------------------------------------------------------

    @command("evil-line-cut", label="kill line")
    def evil_kill_line(view: View) -> None:
        """Delete to the end of the line, or the line break at its end, into the unnamed register (Emacs C-k)."""
        text = view.buffer.text
        ranges = []
        for s in view.selections.selections:
            p = s.head
            line = text.line(p.line)
            end = Position(p.line, len(line)) if line[p.col:].strip() else m.char_after(text, Position(p.line, len(line)))
            if end > p:
                ranges.append(m.OpRange(Range(p, end), False))
        if ranges:
            store(view, take_texts(view, ranges), None, "delete")
            view.buffer.apply(merge([TextEdit(r.range, "") for r in ranges]))

    @command("evil-anchor-set", label="set anchor")
    def evil_set_anchor(view: View) -> None:
        """Start a Selection at each cursor (Emacs C-SPC); motions with extend grow it."""
        ev.cursors(view, [s.head for s in view.selections.selections])

    @command("evil-region-cut", label="kill region")
    def evil_kill_region(view: View, keep: bool = False) -> None:
        """Copy (``keep``) or cut each Selection into the unnamed register (Emacs M-w, C-w)."""
        ranges = [m.OpRange(s.range, False) for s in view.selections.selections if not s.range.empty]
        if not ranges:
            raise CannotMove("no selection")
        store(view, take_texts(view, ranges), None, "yank" if keep else "delete")
        if keep:
            ev.cursors(view, [s.head for s in view.selections.selections])
        else:
            view.buffer.apply(merge([TextEdit(r.range, "") for r in ranges]))

    # --- mouse ---------------------------------------------------------------------------

    @command("evil--mouse", label="mouse", internal=True)
    def evil_mouse(ctx: CommandContext, action: Literal["click", "drag", "word", "line", "wheel-up", "wheel-down"]
                   ) -> None:
        """Mouse input in evil's states: click moves the cursor, drag and double/triple click select."""
        target_ = ctx.mouse
        if target_ is None:
            return
        view = target_.view
        if action in ("wheel-up", "wheel-down"):
            view.scroll_rows(3 if action == "wheel-down" else -3)
            ev.ed.keep_visible(view)
            if view.key_state == NORMAL:
                ev.clamp(view)
            return
        if target_.region is not MouseRegion.TEXT or target_.pos is None:
            return
        pos = target_.pos
        text = view.buffer.text
        state = view.key_state
        modal = state in (NORMAL, VISUAL, OPERATOR_PENDING)
        if action == "click":
            if state == VISUAL:
                ev.set_state(view, NORMAL)
            ev.cursors(view, [m.clamp_normal(text, pos) if modal else pos], 0)
            return
        if action == "drag":
            if modal:
                if state != VISUAL:
                    anchor = m.clamp_normal(text, view.selections.main.head)
                    view.set_key_state(VISUAL)
                    ev.visual[view.id] = Visual("char")
                else:
                    _, vims = ev.vim_selections(view)
                    anchor = vims[0].anchor if vims else pos
                ev.show_visual(view, ev.visual[view.id].kind, [m.VimSel(anchor, m.clamp_normal(text, pos))], 0)
            else:
                view.select(SelectionSet((Selection(view.selections.main.anchor, pos),)))
            return
        if action == "word":
            r = ev.ed.word_at(text, pos) or Range(pos, pos)
        else:
            r = Range(Position(pos.line, 0), m.line_start_after(text, pos.line))
        if modal:
            if r.empty:
                return
            view.set_key_state(VISUAL)
            kind = "line" if action == "line" else "char"
            ev.show_visual(view, kind, [m.VimSel(r.start, m.char_before(text, r.end) if kind == "char" else r.start)], 0)
        else:
            view.select(SelectionSet((Selection(r.start, r.end),)))

    for fn in (evil_set_state, evil_normal_state, evil_normal_escape, evil_digit_argument, evil_use_register,
               evil_move, evil_operator_start, evil_operator, evil_visual, evil_visual_restore, evil_visual_exchange,
               evil_visual_object, evil_visual_insert, evil_insert, evil_open_line,
               evil_insert_one_command, evil_insert_register, evil_delete_to_indent, evil_replace_char,
               evil_toggle_case_char, evil_join, evil_paste, evil_repeat, evil_undo_boundary, evil_set_mark,
               evil_marks, evil_jump, evil_kill_line, evil_set_anchor, evil_kill_region, evil_mouse):
        api.register_command(fn)
