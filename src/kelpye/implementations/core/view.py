"""Views.

Scrolling counts rows: a line's text rows (``geometry.layout_line``) and
then the rows its EmbedBlocks reserve (``geometry.walk``), so ``top_row``
is clamped to ``top_line``'s rows. Horizontal positions are in cells, after
tab expansion and unsafe-character rendering; a wrapping View doesn't
scroll horizontally (``left_col`` keeps its value for when it stops).
"""

from __future__ import annotations

from collections.abc import Callable
from itertools import count
from typing import TYPE_CHECKING, Any

from kelpye.implementations.core.edits import current_edit_scope
from kelpye.implementations.core.owners import Owner, actor
from kelpye.interfaces import core_settings
from kelpye.interfaces.config.scope import ScopePath, ViewScope
from kelpye.interfaces.runtime.events import SelectionChanged, ViewSwitched, ViewTypesChanged
from kelpye.interfaces.text.buffer import BufferId
from kelpye.interfaces.text.selection import Selection, SelectionSet, map_position
from kelpye.interfaces.text.text import Position, Range
from kelpye.interfaces.text.undo import Batch
from kelpye.interfaces.ui.view import Anchor, AtPosition, Extent, ViewDedicated, ViewId, Wrap
from kelpye.interfaces.ui.view_type import ViewType

if TYPE_CHECKING:
    from kelpye.implementations.core.buffer import BufferImpl
    from kelpye.implementations.core.clients import ClientState
    from kelpye.implementations.core.core import Core
    from kelpye.implementations.core.embeds import EmbedImpl
    from kelpye.implementations.core.geometry import LaidLine
    from kelpye.implementations.core.peek import PeekImpl

_ids = count(1)
ORIGIN = Position(0, 0)


def clamp_selections(sels: SelectionSet, buffer: BufferImpl) -> SelectionSet:
    text = buffer.text
    return SelectionSet.of(
        [Selection(text.clamp(s.anchor), text.clamp(s.head)) for s in sels.selections], sels.primary
    )


def _after(pos: Position, text: str) -> Position:
    *above, last = text.split("\n")
    return Position(pos.line + len(above), len(last)) if above else Position(pos.line, pos.col + len(last))


def _map_typed(sels: SelectionSet, batch: Batch) -> SelectionSet:
    """Map the Selections of the View whose run made the edits: a cursor at
    an insertion point ends up after the inserted text, as when typing.
    Other Views follow ``map_position``, which keeps it before.
    """

    def move(p: Position) -> Position:
        inserted = "".join(e.text for e in batch if e.range.start == p == e.range.end)
        return _after(map_position(p, batch), inserted)

    return SelectionSet.of([Selection(move(s.anchor), move(s.head)) for s in sels.selections], sels.primary)


class ViewImpl:
    """Implements ``View``."""

    def __init__(
        self,
        core: Core,
        client: ClientState,
        buffer: BufferImpl,
        *,
        opener: Owner | None,
        prompt: bool = False,
        anchor: Anchor | None = None,
        face: str = "float",
    ) -> None:
        self.core = core
        self.client = client
        self._id = ViewId(f"v{next(_ids)}")
        self.opener = opener
        self.is_prompt = prompt
        self.anchor = anchor
        self._unlisten_anchor: Callable[[], None] = lambda: None
        # A float's size on each axis: fixed (``width``/``height``), or fitting
        # its content up to ``max_*`` (None: the screen). See ``Layout.float``.
        self.fixed_width: Extent | None = None
        self.fixed_height: Extent | None = None
        self.max_width: int | None = None
        self.max_height: int | None = None
        self.face = face
        self.closed = False
        self.untrack_opener: Callable[[], None] = lambda: None
        self._buffer = buffer
        self._selections = SelectionSet.cursor(ORIGIN)
        self._saved: dict[BufferId, SelectionSet] = {}
        self._top_line = 0
        self._top_row = 0
        self._left_col = 0
        self._embed: EmbedImpl | None = None
        self._peek: PeekImpl | None = None
        self.gutter_width = 0  # what its GutterMarks want, from the latest Frame (see geometry)
        # Each line's inline Virtual Text as ``(col, cells)``, from the latest Frame (see ``geometry.layouter``).
        self.inline_cells: dict[int, tuple[tuple[int, int], ...]] = {}
        self.laid: tuple[Wrap, int] | None = None  # the ``ui.wrap`` and text width the latest Frame laid lines out at
        self.focused_at = 0  # when it was last made active, on a clock shared by all Clients (0: never)
        self._unlisten = buffer.add_listener(self._edited)
        self._types: tuple[ViewType, ...] = ()
        if not prompt:
            self._types = self._with_initial()

    # --- identity ------------------------------------------------------------------

    @property
    def id(self) -> ViewId:
        return self._id

    @property
    def scope(self) -> ViewScope:
        return ViewScope(self._id)

    @property
    def buffer(self) -> BufferImpl:
        return self._buffer

    @property
    def scope_path(self) -> ScopePath:
        *buffer, last = self._buffer.scope_path  # last: GLOBAL
        return (self.scope, *buffer, *self.core.activities.scopes(), *(s for t in self._types for s in t.lineage), last)

    @property
    def prompt(self) -> bool:
        return self.is_prompt

    def __repr__(self) -> str:
        return f"<View {self._id} of {self._buffer.name!r}>"

    # --- Selections ----------------------------------------------------------------

    @property
    def selections(self) -> SelectionSet:
        return self._selections

    def select(self, selections: SelectionSet) -> None:
        clamped = clamp_selections(selections, self._buffer)
        if clamped == self._selections:
            return
        self._selections = clamped
        self.core.publish(SelectionChanged(scope=self.scope_path, view=self._id, selections=clamped))

    def set_selections_silently(self, s: SelectionSet) -> None:
        """Set Selections without ``SelectionChanged`` (undo, edits)."""
        self._selections = clamp_selections(s, self._buffer)
        self.core.invalidate()

    def set_anchor(self, anchor: Anchor, target: ViewImpl | None) -> None:
        """Float at ``anchor``; an ``AtPosition`` follows edits to the Buffer
        of ``target``, its View, which closes this float before showing
        another Buffer (``Layout.close_positioned_at``)."""
        self._unlisten_anchor()
        self._unlisten_anchor = lambda: None
        self.anchor = anchor
        if isinstance(anchor, AtPosition) and target is not None:
            buffer = target.buffer

            def edited(batch: Batch) -> None:
                a = self.anchor
                if isinstance(a, AtPosition):
                    try:
                        moved = map_position(a.position, batch)
                    except ValueError:
                        moved = a.position
                    self.anchor = AtPosition(a.view, buffer.text.clamp(moved), a.side)

            self._unlisten_anchor = buffer.add_listener(edited)

    def _edited(self, batch: Batch) -> None:
        scope = current_edit_scope()
        typing = scope is not None and scope.view is self
        try:
            mapped = _map_typed(self._selections, batch) if typing else self._selections.map_through(batch)
        except ValueError:
            mapped = self._selections
        self._selections = clamp_selections(mapped, self._buffer)
        last = self._buffer.text.line_count - 1
        if self._top_line > last:
            self._top_line, self._top_row = last, 0

    # --- scrolling --------------------------------------------------------------------

    @property
    def top_line(self) -> int:
        return self._top_line

    @property
    def top_row(self) -> int:
        return self._top_row

    @property
    def left_col(self) -> int:
        return 0 if self.wraps else self._left_col

    @property
    def wraps(self) -> bool:
        from kelpye.implementations.core.geometry import wrap_of

        return wrap_of(self) is not Wrap.OFF

    def _box(self) -> Any:
        from kelpye.implementations.core.geometry import compute

        return compute(self.client).views.get(self._id)

    @property
    def height(self) -> int:
        box = self._box()
        return box.text.height if box is not None else 0

    @property
    def width(self) -> int:
        box = self._box()
        return max(box.text.width - box.gutter_width, 0) if box is not None else 0

    def _layouter(self) -> Callable[[int], LaidLine]:
        from kelpye.implementations.core.geometry import layouter

        return layouter(self, max(self.width, 1))

    def line_layout(self, line: int) -> LaidLine:
        return self._layouter()(line)

    def _rows_of(self) -> Callable[[int], int]:
        """Each line's rows: its text rows, then its EmbedBlocks'."""
        from kelpye.implementations.core.geometry import reserved

        lay, blocks = self._layouter(), self.core.decorations.blocks(self)
        return lambda line: lay(line).rows + reserved(blocks, line)

    def scroll_to(self, line: int, left_col: int | None = None, *, row: int = 0) -> None:
        self._top_line = min(max(line, 0), self._buffer.text.line_count - 1)
        self._top_row = min(max(row, 0), self._rows_of()(self._top_line) - 1)
        if left_col is not None and not self.wraps:
            self._left_col = max(left_col, 0)
        self.core.invalidate()

    def scroll_rows(self, rows: int) -> int:
        if self._peek is not None:
            return self._peek.scroll_rows(rows)
        total = self._rows_of()
        line, row = self._top_line, min(self._top_row, total(self._top_line) - 1)
        last, moved = self._buffer.text.line_count - 1, 0
        while moved < rows:  # down
            step = min(rows - moved, total(line) - 1 - row)
            row, moved = row + step, moved + step
            if moved == rows or line == last:
                break
            line, row, moved = line + 1, 0, moved + 1
        while moved > rows:  # up
            step = min(moved - rows, row)
            row, moved = row - step, moved - step
            if moved == rows or line == 0:
                break
            line, moved = line - 1, moved - 1
            row = total(line) - 1
        if (line, row) != (self._top_line, self._top_row):
            self._top_line, self._top_row = line, row
            self.core.invalidate()
        return moved

    def visible_rows(self) -> tuple[Range, ...]:
        from kelpye.implementations.core.geometry import walk

        lay = self._layouter()
        rows = walk(self, self.core.decorations.blocks(self), self.height, lay)
        spans = ((r.line, lay(r.line).span(r.offset)) for r in rows if r.block is None)
        return tuple(Range(Position(line, a), Position(line, b)) for line, (a, b) in spans)

    def reveal(self, pos: Position) -> None:
        self._reveal(pos, max(self.height, 1), max(self.width, 1))

    def _reveal(self, pos: Position, height: int, width: int) -> None:
        """``reveal`` in a text area ``height`` rows by ``width`` cells."""
        from kelpye.implementations.core.geometry import layouter, reserved

        pos = self._buffer.text.clamp(pos)
        lay, blocks = layouter(self, width), self.core.decorations.blocks(self)
        laid = lay(pos.line)
        row, x = laid.x_of(pos.col)
        top = (self._top_line, min(self._top_row, lay(self._top_line).rows + reserved(blocks, self._top_line) - 1))
        if (pos.line, row) < top:
            top = (pos.line, row)
        elif pos.line - top[0] >= height or self._rows_between(lay, blocks, top, pos.line, row, height) > height:
            top = self._back(lay, blocks, pos.line, row, height - 1)
        left = self._left_col
        if not laid.wraps:
            if x < left:
                left = x
            elif x >= left + width:
                left = x - width + 1
        if (*top, left) != (self._top_line, self._top_row, self._left_col):
            (self._top_line, self._top_row), self._left_col = top, left
            self.core.invalidate()

    @staticmethod
    def _rows_between(lay: Callable[[int], LaidLine], blocks: dict[int, Any], top: tuple[int, int], line: int,
                      row: int, cap: int) -> int:
        """Rows from ``top`` down to and including ``line``'s text row
        ``row``, counting no further than past ``cap``."""
        from kelpye.implementations.core.geometry import reserved

        if line == top[0]:
            return row - top[1] + 1
        n = lay(top[0]).rows + reserved(blocks, top[0]) - top[1]
        for l in range(top[0] + 1, line):
            if n > cap:
                return n
            n += lay(l).rows + reserved(blocks, l)
        return n + row + 1

    @staticmethod
    def _back(lay: Callable[[int], LaidLine], blocks: dict[int, Any], line: int, row: int,
              rows: int) -> tuple[int, int]:
        """The ``(line, row)`` ``rows`` rows above ``line``'s ``row``, or the first."""
        from kelpye.implementations.core.geometry import reserved

        if row >= rows:
            return line, row - rows
        rows -= row
        while rows > 0 and line > 0:
            line -= 1
            total = lay(line).rows + reserved(blocks, line)
            if total >= rows:
                return line, total - rows
            rows -= total
        return line, 0

    # --- Buffer and Embed ----------------------------------------------------------------

    def show(self, buffer: Any) -> None:
        b = self.core.buffers.get(buffer.id)
        if b is None or b is not buffer:
            raise ValueError(f"{buffer.name} is closed")
        if b is not self._buffer and self.dedicated:
            raise ViewDedicated(self.id, self.core.settings.resolve(core_settings.DEDICATED, self).provenance)
        self.switch(b)

    @property
    def focusable(self) -> bool:
        """``ui.focusable``; the prompt View is focusable while a prompt is active."""
        if self.is_prompt:
            prompt = getattr(self.client, "prompt", None)  # None while the Client is being built
            return prompt is not None and prompt.active is not None
        return self.core.settings.get(core_settings.FOCUSABLE, self)

    @property
    def dedicated(self) -> bool:
        """``ui.dedicated``, which the prompt View ignores."""
        return not self.is_prompt and self.core.settings.get(core_settings.DEDICATED, self)

    @property
    def zoomed(self) -> bool:
        return not self.is_prompt and self.client.layout.zoomed_for(self)

    def switch(self, buffer: BufferImpl) -> None:
        """Show ``buffer``, dedicated or not (also used when the shown
        Buffer closes). Publishes ``ViewSwitched`` except for the prompt View."""
        if buffer is self._buffer:
            return
        if self._peek is not None:
            self._peek.close()
        self.client.layout.close_positioned_at(self)
        previous = self._buffer
        self._saved[self._buffer.id] = self._selections
        self._unlisten()
        self._buffer = buffer
        self._unlisten = buffer.add_listener(self._edited)
        saved = self._saved.pop(buffer.id, None)
        self._selections = clamp_selections(saved, buffer) if saved is not None else SelectionSet.cursor(ORIGIN)
        self._top_line = self._top_row = self._left_col = 0
        self.inline_cells = {}
        self.set_embed_unchecked(None)
        if not self.is_prompt:
            self.core.buffers.touch(buffer)
        self.core.extensions.reconcile(self)
        if not self.is_prompt:
            self.take_initial_types()
            self.core.terminals.sync(self)
            self.core.publish(ViewSwitched(scope=self.scope_path, view=self.id, previous=previous.id, buffer=buffer.id))
            self.client.layout.recheck_focus()
            if self.client.layout.active is self:
                self.client.focused(buffer)
        self.core.invalidate()

    @property
    def peeking(self) -> PeekImpl | None:
        return self._peek

    @property
    def drawn(self) -> ViewImpl:
        """The View whose Buffer, Embed and scrolling the Frame draws here."""
        return self._peek or self

    def peek(self, buffer: Any, *, at: Position | None = None) -> PeekImpl:
        from kelpye.implementations.core.peek import PeekImpl

        b = self.core.buffers.get(buffer.id)
        if b is None or b is not buffer:
            raise ValueError(f"{buffer.name} is closed")
        if self.is_prompt or self.closed:
            raise ValueError("the prompt View or a closed one can't peek")
        peek = PeekImpl(self, b, at)
        if self._peek is not None:
            self._peek.close()
        self._peek = None if peek.closed else peek  # closed: its owner is gone
        self.core.invalidate()
        return peek

    def peek_closed(self, peek: PeekImpl) -> None:
        if self._peek is peek:
            self._peek = None
            self.core.invalidate()

    @property
    def embed(self) -> EmbedImpl | None:
        return self._embed

    def set_embed(self, embed: Any) -> None:
        if self.is_prompt:
            raise ValueError("the prompt View can't show an Embed")
        if embed is not None and (getattr(embed, "closed", True) or self.core.embeds.get(embed.id) is not embed):
            raise ValueError("the Embed is closed")
        self.set_embed_unchecked(embed)

    def set_embed_unchecked(self, embed: EmbedImpl | None) -> None:
        if embed is self._embed:
            return
        self._embed = embed
        self.core.invalidate()

    # --- View Types ----------------------------------------------------------------

    @property
    def types(self) -> tuple[ViewType, ...]:
        return self._types

    def active(self, type: ViewType) -> ViewType | None:
        return next((t for t in self._types if t.is_a(type)), None)

    def enter(self, *types: ViewType) -> None:
        self._check_not_secret()
        given = [self.core.view_types.given(t) for t in types]
        families = [t.family for t in given]
        if len(set(families)) != len(families):
            raise ValueError(f"a View is in one type of a family: {', '.join(t.name for t in given)}")
        now = self._types
        for t in reversed(given):  # the first one given goes first
            now = _in_family(now, t.family, t)
        self.set_types(now)

    def leave(self, type: ViewType) -> None:
        self._check_not_secret()
        t = self.active(self.core.view_types.given(type))
        if t is not None:
            self.set_types(_in_family(self._types, t.family, None))

    def _check_not_secret(self) -> None:
        """Redaction (runtime/agent.py): the types decide where the user's next
        keys go, so an Agent Session can't change them where a secret is typed."""
        a = actor()
        if self.is_prompt and a is not None and a.agent_session and self.client.secret_active:
            raise PermissionError("an Agent Session can't change a secret prompt's View Types")

    def _initial(self) -> dict[ViewType, ViewType | None]:
        """``ui.initial_view_types`` here, with None for a type that isn't registered."""
        return {family: t and self.core.view_types.get(t.name)
                for family, t in self.core.settings.get(core_settings.INITIAL_VIEW_TYPES, self).items()}

    def _with_initial(self) -> tuple[ViewType, ...]:
        now = self._types
        for family, t in reversed(self._initial().items()):  # the narrowest Scope's go first
            now = _in_family(now, family, t)
        return now

    def take_initial_types(self) -> None:
        self.set_types(self._with_initial())
        self.core.view_types.took_initial(self)

    def refresh_types(self) -> None:
        """The registered types changed (``ViewTypesImpl.refresh``)."""
        out: list[ViewType] = []
        for t in self._types:
            now = self.core.view_types.get(t.name) or self._initial().get(t.family)
            if now is not None and all(now.family != x.family for x in out):
                out.append(now)
        self.set_types(tuple(out))

    def set_types(self, types: tuple[ViewType, ...]) -> None:
        """Be in exactly ``types``, registered ones."""
        if self.closed:
            return
        previous, self._types = self._types, types
        if types == previous:  # by name; a label may have changed
            return
        self.client.keyboard.types_changed(self)
        self.core.terminals.sync(self)
        self.core.publish(ViewTypesChanged(scope=self.scope_path, view=self._id, types=types,
                                           entered=tuple(t for t in types if t not in previous),
                                           left=tuple(t for t in previous if t not in types)))
        if not self.is_prompt:
            self.client.layout.recheck_focus()  # ui.focusable may differ here
        self.core.invalidate()

    def detach_buffer(self) -> None:
        """Stop following the Buffer (the View closed)."""
        if self._peek is not None:
            self._peek.close()
        self._unlisten()
        self._unlisten_anchor()
        self.closed = True


def _in_family(types: tuple[ViewType, ...], family: ViewType, type: ViewType | None) -> tuple[ViewType, ...]:
    """``types`` with ``type`` as the one of ``family``: in its place, or first if there was none."""
    if all(t.family != family for t in types):
        return (type, *types) if type is not None else types
    return tuple(t for t in (type if x.family == family else x for x in types) if t is not None)
