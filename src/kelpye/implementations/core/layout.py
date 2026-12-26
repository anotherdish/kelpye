"""One Client's Layout: MAIN's Container tree, the docks, floats, focus
history and the prompt View (WP5, clients and interaction)."""

from __future__ import annotations

import builtins
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace
from itertools import count
from typing import TYPE_CHECKING, Any

from kelpye.implementations.core import geometry
from kelpye.implementations.core.owners import running
from kelpye.implementations.core.view import ViewImpl
from kelpye.interfaces import core_settings
from kelpye.interfaces.runtime.events import ViewClosed, ViewCreated, ViewFocused, ZoomChanged
from kelpye.interfaces.ui.view import (
    DOCKS,
    Anchor,
    AtCenter,
    AtCorner,
    AtPosition,
    Axis,
    Beside,
    Cells,
    Container,
    Direction,
    Dock,
    Extent,
    Flex,
    LayoutNode,
    Leaf,
    Mode,
    Placement,
    Region,
)

if TYPE_CHECKING:
    from kelpye.implementations.core.buffer import BufferImpl
    from kelpye.implementations.core.clients import ClientState
    from kelpye.implementations.core.core import Core

_FOCUS_CLOCK = count(1)  # orders focus across Clients (``ViewImpl.focused_at``)

_AXIS = {
    Direction.LEFT: (Mode.SPLIT_H, Mode.TABBED),
    Direction.RIGHT: (Mode.SPLIT_H, Mode.TABBED),
    Direction.UP: (Mode.SPLIT_V, Mode.STACKED),
    Direction.DOWN: (Mode.SPLIT_V, Mode.STACKED),
}
_SPLITS = (Mode.SPLIT_H, Mode.SPLIT_V)
_ALONG = {Axis.WIDTH: Mode.SPLIT_H, Axis.HEIGHT: Mode.SPLIT_V}
_TINY = 1e-6  # the least grow a flexible child is given, so it stays flexible
_SIDES = {"right": Direction.RIGHT, "left": Direction.LEFT, "below": Direction.DOWN, "above": Direction.UP}
_DOCK_MODE = {Region.LEFT: Mode.SPLIT_V, Region.RIGHT: Mode.SPLIT_V, Region.BOTTOM: Mode.SPLIT_H}
_ACROSS: dict[Region, dict[Direction, Region]] = {  # the Region beyond each edge of a Region
    Region.MAIN: {Direction.LEFT: Region.LEFT, Direction.RIGHT: Region.RIGHT, Direction.DOWN: Region.BOTTOM},
    Region.LEFT: {Direction.RIGHT: Region.MAIN},
    Region.RIGHT: {Direction.LEFT: Region.MAIN},
    Region.BOTTOM: {Direction.UP: Region.MAIN, Direction.LEFT: Region.LEFT, Direction.RIGHT: Region.RIGHT},
}


@dataclass(eq=False)
class _Node:
    view: ViewImpl | None = None  # a leaf
    mode: Mode = Mode.SPLIT_H
    children: list[_Node] = field(default_factory=list)
    flex: list[Flex] = field(default_factory=list)
    focused: int = 0
    parent: _Node | None = None
    zoomed: bool = False

    def snapshot(self) -> LayoutNode:
        if self.view is not None:
            return Leaf(self.view.id)
        return Container(self.mode, tuple(c.snapshot() for c in self.children), tuple(self.flex), self.focused,
                         self.zoomed)

    def kept(self, i: int) -> bool:
        """Whether a zoomed split still lays out child ``i``: the focused one and dedicated leaves."""
        c = self.children[i]
        return i == self.focused or (c.view is not None and c.view.dedicated)

    def hides(self) -> bool:
        """Whether this zoomed Container hides something: siblings, or tab/title rows."""
        return self.zoomed and (self.mode not in _SPLITS or not all(map(self.kept, range(len(self.children)))))

    def flexible(self) -> list[int]:
        """The children with grow > 0."""
        return [i for i, f in enumerate(self.flex) if f.grow > 0]

    def set_grows(self, grows: dict[int, float]) -> None:
        """Set the grows of flexible children, then keep the flexible grows summing to 1."""
        for i, g in grows.items():
            self.flex[i] = replace(self.flex[i], grow=max(g, _TINY))
        self.normalize()

    def normalize(self) -> None:
        flexible = self.flexible()
        total = sum(self.flex[i].grow for i in flexible)
        for i in flexible:
            self.flex[i] = replace(self.flex[i], grow=self.flex[i].grow / total)

    def leaves(self) -> list[ViewImpl]:
        if self.view is not None:
            return [self.view]
        return [v for c in self.children for v in c.leaves()]


class LayoutImpl:
    """Implements ``Layout``."""

    def __init__(self, core: Core, client: ClientState) -> None:
        self.core = core
        self.client = client
        self._roots: dict[Region, _Node] = {}  # MAIN's tree, and each dock's flat Container
        self._hidden: set[Region] = set()  # docks that exist but aren't drawn
        self._leaf: dict[ViewImpl, _Node] = {}
        self._floats: list[ViewImpl] = []
        self.prompt_view: ViewImpl | None = None
        self._active: ViewImpl | None = None
        self._history: list[ViewImpl] = []  # most recently active first

    # --- reading -----------------------------------------------------------------

    @property
    def root(self) -> LayoutNode:
        return self._main.snapshot()

    @property
    def _main(self) -> _Node:
        return self._roots[Region.MAIN]

    def shown_roots(self) -> dict[Region, _Node]:
        """Each drawn Region's root (MAIN, and the docks not hidden)."""
        return {r: n for r, n in self._roots.items() if r not in self._hidden}

    @property
    def active(self) -> ViewImpl:
        assert self._active is not None
        return self._active

    def views(self) -> Sequence[ViewImpl]:
        return [v for r in Region if (n := self._roots.get(r)) is not None for v in n.leaves()]

    def docks(self) -> Sequence[Dock]:
        settings = self.core.settings
        return [Dock(r, Cells(settings.get(core_settings.DOCK_SIZE[r])), r not in self._hidden, n.snapshot())
                for r in DOCKS if (n := self._roots.get(r)) is not None]

    def region_of(self, view: Any) -> Region | None:
        node = self._leaf.get(view)
        if node is None:
            return None
        while node.parent is not None:
            node = node.parent
        return next(r for r, n in self._roots.items() if n is node)

    def _region_for(self, buffer: BufferImpl) -> Region:
        """Where a new View of ``buffer`` opens (``ui.region``)."""
        return self.core.settings.get(core_settings.REGION, buffer)

    def floats(self) -> Sequence[ViewImpl]:
        return list(self._floats)

    def all_views(self) -> list[ViewImpl]:
        out = [*self.views(), *self._floats]
        if self.prompt_view is not None:
            out.append(self.prompt_view)
        return out

    def contains(self, view: Any) -> bool:
        return isinstance(view, ViewImpl) and not view.closed and view.client is self.client and (
            view in self._leaf or view in self._floats or view is self.prompt_view
        )

    # --- creation --------------------------------------------------------------------

    def _new_view(self, buffer: BufferImpl, *, silent: bool = False, **kw: Any) -> ViewImpl:
        opener = running()
        view = ViewImpl(self.core, self.client, buffer, opener=opener, **kw)
        self.core.scopes.open(view.scope, lambda: view.scope_path)
        if opener is not None and not kw.get("prompt"):
            view.untrack_opener = opener.track(lambda: self._owner_gone(view))
        if not view.is_prompt:
            self.core.buffers.touch(buffer)
        self.core.terminals.sync(view)
        if not silent:
            self.core.publish(ViewCreated(scope=view.scope_path, view=view.id))
        self.core.extensions.reconcile(view)
        return view

    def init(self, buffer: BufferImpl, prompt_buffer: BufferImpl) -> ViewImpl:
        """The first View (publishing ``ViewCreated`` and ``ViewFocused``) and
        the prompt View (silently).
        """
        self.prompt_view = self._new_view(prompt_buffer, silent=True, prompt=True)
        first = self._new_view(buffer)
        self._roots[Region.MAIN] = self._leaf[first] = _Node(view=first)
        self._set_active(first)
        return first

    def _check_buffer(self, buffer: Any) -> BufferImpl:
        b = self.core.buffers.get(buffer.id)
        if b is None or b is not buffer:
            raise ValueError(f"{buffer.name} isn't open")
        return b

    def open(
        self,
        buffer: Any,
        *,
        region: Region | None = None,
        beside: Any = None,
        side: Direction = Direction.RIGHT,
        size: Flex | None = None,
        focus: bool = True,
    ) -> ViewImpl:
        return self._open(buffer, region, beside, side, size, focus=focus)

    def open_tab(self, buffer: Any, *, beside: Any, focus: bool = True) -> ViewImpl:
        if beside is None:
            raise ValueError("beside must be a View in this Layout's tree")
        if self.region_of(beside) in DOCKS:
            raise ValueError("a dock has no tabs")
        return self._open(buffer, Region.MAIN, beside, Direction.RIGHT, None, focus=focus, tab=True)

    def _open(self, buffer: Any, region: Region | None, beside: Any, side: Direction, size: Flex | None, *,
              focus: bool, tab: bool = False) -> ViewImpl:
        b = self._check_buffer(buffer)
        if beside is not None and (beside not in self._leaf or beside.closed):
            raise ValueError("beside must be a View in this Layout's tree")
        target = Region(region) if region is not None else self._region_for(b)
        if beside is not None and self.region_of(beside) is not target:
            beside = self.recent_view() if target is Region.MAIN else None
        view = self._new_view(b)
        if target is Region.MAIN:
            self._insert(view, beside, side, size, tab=tab)
        else:
            self._dock_insert(view, target, beside, side, size)
        self._hidden.discard(target)
        self._set_zoom(self._hiding(view), False, view)
        if focus and view.focusable:
            self._set_active(view)
        self.core.invalidate()
        return view

    def _insert(self, view: ViewImpl, beside: ViewImpl | None, side: Direction, size: Flex | None,
                *, tab: bool = False) -> None:
        """Put ``view``'s leaf in MAIN on ``side`` of ``beside`` (the whole
        tree if None): into ``beside``'s Container if it runs along that
        axis, else in a new Container wrapping ``beside`` alone. With
        ``tab`` the Container is TABBED and the leaf goes right after
        ``beside``.
        """
        leaf = _Node(view=view)
        self._leaf[view] = leaf
        after = tab or side in (Direction.RIGHT, Direction.DOWN)
        target = self._leaf[beside] if beside is not None else self._main
        parent = target.parent
        joins = parent is not None and (parent.mode == Mode.TABBED if tab else parent.mode in _AXIS[side])
        mode = Mode.TABBED if tab else _AXIS[side][0]
        if parent is not None and joins:
            donor = parent.children.index(target)
            i = donor + (1 if after else 0)
            parent.children.insert(i, leaf)
            parent.flex.insert(i, self._new_flex(parent, donor, size))
            if parent.focused >= i:
                parent.focused += 1  # the shown child stays shown
            leaf.parent = parent
            parent.normalize()
            return
        wrapper = _Node(mode=mode, parent=parent)
        if parent is not None:
            parent.children[parent.children.index(target)] = wrapper
        else:
            self._roots[Region.MAIN] = wrapper
        wrapper.children = [target, leaf] if after else [leaf, target]
        wrapper.flex = [Flex(), Flex()]
        donor = 0 if after else 1
        wrapper.flex[1 - donor] = self._new_flex(wrapper, donor, size)
        target.parent = wrapper
        leaf.parent = wrapper
        wrapper.normalize()

    def _dock_insert(self, view: ViewImpl, region: Region, beside: ViewImpl | None, side: Direction,
                     size: Flex | None) -> None:
        """Put ``view``'s leaf in the dock at ``region``, making the dock:
        after ``beside`` (before it on LEFT or UP), else last."""
        root = self._roots.get(region)
        if root is None:
            root = self._roots[region] = _Node(mode=_DOCK_MODE[region])
        leaf = self._leaf[view] = _Node(view=view, parent=root)
        before = side in (Direction.LEFT, Direction.UP)
        i = len(root.children) if beside is None else root.children.index(self._leaf[beside]) + (0 if before else 1)
        flexible = root.flexible()
        grow = sum(root.flex[k].grow for k in flexible) / len(flexible) if flexible else 1.0
        root.children.insert(i, leaf)
        root.flex.insert(i, size if size is not None else Flex(grow))
        if len(root.children) > 1 and root.focused >= i:
            root.focused += 1
        root.normalize()

    @staticmethod
    def _new_flex(parent: _Node, donor: int, size: Flex | None) -> Flex:
        """The new child's Flex, beside ``parent``'s child ``donor``: a Flex
        as given, else half of the donor's grow (which it gives up). A
        fixed donor has none to give: the new child gets the mean grow of
        the flexible ones."""
        if size is not None:
            return size
        given = parent.flex[donor]
        if given.grow <= 0:
            flexible = parent.flexible()
            return Flex(sum(parent.flex[i].grow for i in flexible) / len(flexible) if flexible else 1.0)
        parent.flex[donor] = replace(given, grow=given.grow / 2)
        return Flex(given.grow / 2)

    def place(self, buffer: Any, placement: Placement, *, beside: Any) -> ViewImpl:
        b = self._check_buffer(buffer)
        if beside not in self._leaf or beside.closed:
            raise ValueError("beside must be a View in this Layout's tree")
        shown = [v for v in self.views() if v.buffer is b and v.focusable and not v.closed]
        if shown:
            target = max(shown, key=lambda v: v.focused_at)
        elif (region := self._region_for(b)) is not Region.MAIN:
            return self.open(b, region=region)
        else:
            if self.region_of(beside) is not Region.MAIN:
                beside = self.recent_view()
            return self._place_in_main(b, placement, beside)
        if target.focusable:
            self._set_active(target)
        return target

    def _place_in_main(self, b: BufferImpl, placement: Placement, beside: ViewImpl) -> ViewImpl:
        if placement == "tab":
            return self.open_tab(b, beside=beside)
        elif placement in _SIDES:
            return self.open(b, region=Region.MAIN, beside=beside, side=_SIDES[placement])
        elif placement == "replace" and not beside.dedicated:
            target = beside
            target.show(b)
        else:
            main = self._main.leaves()
            target = next((v for v in [*self._history, *main] if v is not beside and v in main and not v.closed
                           and v.focusable and not v.dedicated), None)
            if target is None:
                return self.open(b, region=Region.MAIN, beside=beside, side=Direction.RIGHT)
            target.show(b)
        if target.focusable:
            self._set_active(target)
        return target

    def split(self, view: Any, side: Direction = Direction.RIGHT, *, focus: bool = True) -> ViewImpl:
        new = self.open(view.buffer, region=self.region_of(view), beside=view, side=side, focus=False)
        new.set_selections_silently(view.selections)
        if focus and new.focusable:
            self._set_active(new)
        return new

    def float(
        self,
        buffer: Any,
        anchor: Anchor,
        *,
        width: Extent | None = None,
        height: Extent | None = None,
        max_width: int | None = None,
        max_height: int | None = None,
        face: str = "float",
        focus: bool = False,
    ) -> ViewImpl:
        _check_axis("width", width, max_width)
        _check_axis("height", height, max_height)
        self._check_anchor(anchor)
        b = self._check_buffer(buffer)
        view = next((f for f in reversed(self._floats) if f.buffer is b), None)
        if view is None:
            view = self._new_view(b, anchor=anchor, face=face)
            self._floats.append(view)
        view.set_anchor(anchor, self.core.clients.view(anchor.view) if anchor.view is not None else None)
        view.face = face
        view.fixed_width, view.fixed_height = width, height
        view.max_width, view.max_height = max_width, max_height
        if focus and view.focusable:
            self._set_active(view)
        self.core.invalidate()
        return view

    def close_positioned_at(self, view: ViewImpl) -> None:
        """``view`` is about to show another Buffer: close the floats
        ``AtPosition`` in it, whose position belongs to the old one."""
        for f in [f for f in self._floats if isinstance(f.anchor, AtPosition) and f.anchor.view == view.id]:
            self._remove(f)

    def _check_anchor(self, anchor: Anchor) -> None:
        if not isinstance(anchor, (AtCorner, AtCenter, AtPosition, Beside)):
            raise TypeError(f"not an Anchor: {anchor!r}")
        target = anchor.view
        if target is None:
            return
        view = self.core.clients.view(target)
        if view is None or not self.contains(view):
            raise ValueError(f"anchor View {target} isn't in this Layout")

    # --- focus -----------------------------------------------------------------------

    def focus(self, view: Any) -> None:
        if not self.contains(view):
            raise ValueError("not a View of this Layout")
        if not view.focusable:
            raise ValueError(f"View {view.id} isn't focusable (ui.focusable)")
        self._set_active(view)

    def show_buffer(self, buffer: Any, *, view: Any = None) -> ViewImpl:
        showing = [v for v in (*self.views(), *self._floats) if v.buffer is buffer and v.focusable and not v.closed]
        if showing:
            target = max(showing, key=lambda v: v.focused_at)
            if target in self._floats:  # drawn last is on top
                self._floats.remove(target)
                self._floats.append(target)
        elif (region := self._region_for(buffer)) is not Region.MAIN:
            return self.open(buffer, region=region)
        else:
            in_main = view is not None and view is not self.prompt_view and self.region_of(view) not in DOCKS
            target = view if in_main else self.recent_view()
            target.show(buffer)
        self.focus(target)
        return target

    def recheck_focus(self) -> None:
        """If the active View has become unfocusable, make the most recently
        active focusable tree View active (``ui.focusable``)."""
        active = self._active
        if active is None or active.closed or active.focusable:
            return
        target = self._history_view()
        if target is not active and target.focusable:
            self._set_active(target)

    def _set_active(self, view: ViewImpl) -> None:
        if (region := self.region_of(view)) in self._hidden:
            self._hidden.discard(region)
        if view in self._history:
            self._history.remove(view)
        self._history.insert(0, view)
        view.focused_at = next(_FOCUS_CLOCK)
        hiding = self._hiding(view)
        self._mark_focused(view)
        changed = view is not self._active
        self._active = view
        if changed:
            keyboard = getattr(self.client, "keyboard", None)  # None while the Client is being built
            if keyboard is not None:
                keyboard.focus_changed(view)
            self.core.publish(ViewFocused(scope=view.scope_path, view=view.id))
        self.client.focused(view.buffer)
        self._set_zoom(hiding, False, view)
        self.core.invalidate()

    def _mark_focused(self, view: ViewImpl) -> None:
        """Point every Container on ``view``'s path at it."""
        for parent, i in self._path(self._leaf.get(view)):
            parent.focused = i

    def focus_prompt(self) -> ViewImpl | None:
        """Focus the prompt View; returns the View that was active."""
        before = self._active
        assert self.prompt_view is not None
        self._set_active(self.prompt_view)
        return before

    def restore_focus(self, view: ViewImpl | None) -> None:
        """A prompt ended: give focus back to ``view``, unless it already left the prompt View."""
        if self._active is not self.prompt_view:
            return
        if view is not None and self.contains(view) and view.focusable and self.region_of(view) not in self._hidden:
            self._set_active(view)
        elif self._active is self.prompt_view:
            self._set_active(self._history_view())

    def recent_view(self, region: Region = Region.MAIN) -> ViewImpl:
        root = self._roots.get(Region(region))
        if root is None:
            raise ValueError(f"there is no {region} dock")
        views = root.leaves()
        found = next((v for v in self._history if v in views and not v.closed and v.focusable), None)
        return found or next((v for v in views if v.focusable), views[0])

    def recent(self) -> list[ViewImpl]:
        """The open focusable tree Views outside hidden docks, most recently active first."""
        return [v for v in self._history if v in self._leaf and not v.closed and v.focusable
                and self.region_of(v) not in self._hidden]

    def _history_view(self) -> ViewImpl:
        """The most recently active focusable tree View outside hidden
        docks; else ``recent_view()``."""
        return next(iter(self.recent()), None) or self.recent_view()

    # --- arranging ----------------------------------------------------------------------

    def set_mode(self, view: Any, mode: Mode) -> None:
        leaf = self._tree_leaf(view)
        if self.region_of(view) is not Region.MAIN:
            raise ValueError("a dock's Views are always split, never tabbed or stacked")
        if leaf.parent is None:
            wrapper = _Node(mode=mode, children=[leaf], flex=[Flex()])
            leaf.parent = wrapper
            self._roots[Region.MAIN] = wrapper
        else:
            leaf.parent.mode = mode
        self.core.invalidate()

    def resize(self, view: Any, axis: Axis, cells: int) -> None:
        parent, i, j = self._resizing(view, axis)
        area = geometry.compute(self.client).areas
        if any(c not in area for c in parent.children):
            raise ValueError("the View's split isn't shown")
        lengths = {k: (area[c].width if axis is Axis.WIDTH else area[c].height) - parent.flex[k].basis.n
                   for k, c in enumerate(parent.children) if parent.flex[k].grow > 0}
        lo, hi = 1 - lengths[i], lengths[j] - 1  # neither goes below 1 Cell
        d = min(max(cells, lo), hi) if lo <= hi else 0
        lengths[i] += d
        lengths[j] -= d
        total = sum(max(n, 0) for n in lengths.values())
        if total > 0:
            parent.set_grows({k: max(n, 0) / total for k, n in lengths.items()})
        self.core.invalidate()

    def resize_to(self, view: Any, axis: Axis, fraction: builtins.float) -> None:
        if isinstance(fraction, bool) or not isinstance(fraction, (int, float)) or not 0 < fraction < 1:
            raise ValueError(f"a fraction is between 0 and 1, not {fraction!r}")
        parent, i, _ = self._resizing(view, axis)
        others = [k for k in parent.flexible() if k != i]
        total = sum(parent.flex[k].grow for k in others)
        grows = {k: (1 - fraction) * (parent.flex[k].grow / total if total > 0 else 1 / len(others)) for k in others}
        parent.set_grows({i: fraction, **grows})
        self.core.invalidate()

    def _resizing(self, view: Any, axis: Axis) -> tuple[_Node, int, int]:
        """The split ``resize`` acts in, the index of the child holding
        ``view``, and of the flexible sibling it trades space with."""
        mode = _ALONG[axis]
        for parent, i in self._path(self._tree_leaf(view)):
            flexible = parent.flexible()
            if parent.mode is not mode or parent.zoomed or i not in flexible or len(flexible) < 2:
                continue
            after = [k for k in flexible if k > i]
            return parent, i, after[0] if after else max(k for k in flexible if k < i)
        raise ValueError(f"no split holding the View can change its {axis}")

    def balance(self) -> None:
        def even(node: _Node) -> None:
            if node.mode in _SPLITS:
                node.set_grows(dict.fromkeys(node.flexible(), 1.0))
            for c in node.children:
                even(c)

        even(self._main)
        self.core.invalidate()

    def _tree_leaf(self, view: Any) -> _Node:
        leaf = self._leaf.get(view)
        if leaf is None:
            raise ValueError("not a View of this Layout's tree")
        return leaf

    # --- zoom ------------------------------------------------------------------------------

    @staticmethod
    def _path(leaf: _Node | None) -> Iterator[tuple[_Node, int]]:
        """The Containers holding ``leaf``, nearest first, each with the index of the child on the path."""
        node = leaf
        while node is not None and (parent := node.parent) is not None:
            yield parent, parent.children.index(node)
            node = parent

    def _hiding(self, view: ViewImpl) -> list[_Node]:
        """The zoomed splits on ``view``'s path that hide it."""
        return [p for p, i in self._path(self._leaf.get(view)) if p.zoomed and p.mode in _SPLITS and not p.kept(i)]

    def _set_zoom(self, nodes: list[_Node], value: bool, view: ViewImpl) -> None:
        changed = [n for n in nodes if n.zoomed != value]
        for n in changed:
            n.zoomed = value
        if changed:
            self.core.publish(ZoomChanged(scope=view.scope_path, view=view.id, zoomed=value))
            self.core.invalidate()

    def zoomed_for(self, view: ViewImpl) -> bool:
        """``View.zoomed``."""
        return any(p.hides() for p, _ in self._path(self._leaf.get(view)))

    def zoom(self, view: Any, levels: int | None = None) -> None:
        leaf = self._tree_leaf(view)
        if levels is not None and levels < 1:
            raise ValueError("levels is at least 1")
        self.focus(view)
        self._set_zoom([p for p, _ in self._path(leaf)][:levels], True, view)

    def unzoom(self, view: Any) -> bool:
        zoomed = [p for p, _ in self._path(self._tree_leaf(view)) if p.zoomed]
        self._set_zoom(zoomed, False, view)
        return bool(zoomed)

    def _zoom_lost(self, leaf: _Node) -> list[_Node]:
        """Zoomed Containers that closing ``leaf`` unzooms: those showing it, and its own if it collapses."""
        out: list[_Node] = []
        node = leaf
        while (p := node.parent) is not None and p.children[p.focused] is node:
            if p.zoomed:
                out.append(p)
            node = p
        p = leaf.parent
        if p is not None and p.zoomed and len(p.children) == 2 and p not in out:
            out.append(p)
        return out

    def neighbor(self, view: Any, direction: Direction) -> ViewImpl | None:
        if view is self.prompt_view:
            return self._history_view() if direction is Direction.UP else None
        if view in self._floats:
            return self._history_view()
        found = self._next_leaf(view, direction)
        while found is not None and not found.focusable:
            found = self._next_leaf(found, direction)
        if found is None:
            found = self._across(self.region_of(view), direction)
        if found is None and direction is Direction.DOWN and self.prompt_view is not None and self.prompt_view.focusable:
            return self.prompt_view
        return found

    def _across(self, region: Region | None, direction: Direction) -> ViewImpl | None:
        """The View focus crosses to from ``region``'s edge in ``direction``, if any."""
        beyond = _ACROSS[region].get(direction) if region is not None else None
        if beyond is None or beyond not in self._roots or beyond in self._hidden:
            return None
        found = self.recent_view(beyond)
        return found if found.focusable else None

    def _next_leaf(self, view: ViewImpl, direction: Direction) -> ViewImpl | None:
        step = 1 if direction in (Direction.RIGHT, Direction.DOWN) else -1
        node = self._tree_leaf(view)
        while node.parent is not None:
            parent = node.parent
            j = parent.children.index(node) + step
            if parent.mode in _AXIS[direction] and 0 <= j < len(parent.children):
                target = parent.children[j]
                while target.view is None:  # descend to the Container's focused leaf
                    target = target.children[target.focused]
                return target.view
            node = parent
        return None

    def move(self, view: Any, direction: Direction) -> None:
        step = 1 if direction in (Direction.RIGHT, Direction.DOWN) else -1
        leaf = self._tree_leaf(view)
        node = leaf
        while node.parent is not None:
            parent = node.parent
            i = parent.children.index(node)
            if parent.mode in _AXIS[direction]:
                if node is leaf and 0 <= i + step < len(parent.children):
                    j = i + step
                    parent.children[i], parent.children[j] = parent.children[j], parent.children[i]
                    parent.flex[i], parent.flex[j] = parent.flex[j], parent.flex[i]
                    break
                if node is not leaf:
                    # Out of its Container, beside the ancestor that holds it.
                    # Detaching only collapses inside ``node``, so ``i`` stays valid.
                    self._detach(leaf)
                    k = i + (1 if step > 0 else 0)
                    flexible = parent.flexible()
                    grow = sum(parent.flex[f].grow for f in flexible) / len(flexible) if flexible else 1.0
                    parent.children.insert(k, leaf)
                    parent.flex.insert(k, Flex(grow))
                    leaf.parent = parent
                    parent.normalize()
                    break
            node = parent
        else:
            return  # the edge of its Region
        if self._active is not None:
            self._mark_focused(self._active)
        self.core.invalidate()

    def move_to_region(self, view: Any, region: Region) -> None:
        region = Region(region)
        leaf = self._tree_leaf(view)
        if self.region_of(view) is region:
            return
        if not self._closable(view):
            raise ValueError("moving it would leave MAIN without a focusable View")
        self._set_zoom(self._zoom_lost(leaf), False, view)
        self._detach(leaf)
        del self._leaf[view]
        if region is Region.MAIN:
            self._insert(view, self.recent_view(), Direction.RIGHT, None)
        else:
            self._dock_insert(view, region, None, Direction.RIGHT, None)
        self._hidden.discard(region)
        if self._active is view:
            self._set_active(view)
        self.core.invalidate()

    def set_dock_shown(self, region: Region, shown: bool) -> None:
        region = Region(region)
        root = self._roots.get(region) if region is not Region.MAIN else None
        if root is None:
            raise ValueError(f"there is no {region} dock")
        if shown is (region not in self._hidden):
            return
        if shown:
            self._hidden.discard(region)
            self.core.invalidate()
            return
        self._hidden.add(region)
        views = root.leaves()
        ids = {v.id for v in views}
        for f in [f for f in self._floats if isinstance(f.anchor, (AtPosition, Beside)) and f.anchor.view in ids]:
            self._remove(f)
        if self._active in views:
            self._set_active(self.recent_view())
        self.core.invalidate()

    # --- closing ---------------------------------------------------------------------------

    def close(self, view: Any) -> None:
        if view is self.prompt_view:
            raise ValueError("the prompt View can't be closed")
        if not self.contains(view):
            raise ValueError("not a View of this Layout")
        if not self._closable(view):
            raise ValueError("closing it would leave the tree without a focusable View")
        self._remove(view)

    def _closable(self, view: ViewImpl) -> bool:
        """Whether removing ``view`` keeps a View in MAIN, and a focusable
        one if it is one."""
        if self.region_of(view) is not Region.MAIN:
            return True
        others = [v for v in self._main.leaves() if v is not view]
        return bool(others) and (not view.focusable or any(v.focusable for v in others))

    def _remove(self, view: ViewImpl) -> None:
        if view in self._floats:
            self._floats.remove(view)
        else:
            leaf = self._leaf.pop(view)
            self._set_zoom(self._zoom_lost(leaf), False, view)
            self._detach(leaf)
        if view in self._history:
            self._history.remove(view)
        for f in [f for f in self._floats if f.anchor is not None and f.anchor.view == view.id]:
            self._remove(f)
        was_active = view is self._active
        self.client.keyboard.view_closing(view)
        view.untrack_opener()
        view.detach_buffer()
        self.core.scopes.close(view.scope)
        self.core.publish(ViewClosed(scope=view.scope_path, view=view.id))
        if was_active and self._leaf:
            self._set_active(self._history_view())
        self.core.invalidate()

    def _detach(self, leaf: _Node) -> None:
        """Take ``leaf`` out of its Container: in MAIN, collapsing a
        Container left with one child into that child; a dock left empty
        goes.
        """
        parent = leaf.parent
        if parent is None:
            return
        i = parent.children.index(leaf)
        del parent.children[i]
        del parent.flex[i]
        parent.normalize()
        leaf.parent = None
        if parent.focused > i:
            parent.focused -= 1
        parent.focused = max(min(parent.focused, len(parent.children) - 1), 0)
        dock = next((r for r in DOCKS if self._roots.get(r) is parent), None)
        if dock is not None:
            if not parent.children:
                del self._roots[dock]
                self._hidden.discard(dock)
            return
        if len(parent.children) == 1:
            only = parent.children[0]
            grand = parent.parent
            only.parent = grand
            if grand is None:
                self._roots[Region.MAIN] = only
            else:
                grand.children[grand.children.index(parent)] = only

    def _owner_gone(self, view: ViewImpl) -> None:
        """The View's opener went away: close it, or, as the last View in
        the tree, switch it to another Buffer. One of a live terminal stays,
        as the terminal does, unless it floats.
        """
        if view.closed or (view in self._leaf and self.core.terminals.keeps(view)):
            return
        if not self._closable(view):
            self.client.show_other(view, excluding=None)
            return
        self._remove(view)

    def buffer_closing(self, buffer: BufferImpl) -> None:
        for f in [f for f in self._floats if f.buffer is buffer]:
            self._remove(f)
        for v in [v for v in self._leaf if v.buffer is buffer]:
            if self.region_of(v) is not Region.MAIN or (v.dedicated and self._closable(v)):
                self._remove(v)
            else:
                self.client.show_other(v, excluding=buffer)

    def close_all(self) -> None:
        for v in [*self._floats, *self._leaf]:
            v.untrack_opener()
            v.detach_buffer()
            self.core.scopes.close(v.scope)
            self.core.publish(ViewClosed(scope=v.scope_path, view=v.id))
        self._floats.clear()
        self._leaf.clear()
        if self.prompt_view is not None:
            self.prompt_view.detach_buffer()
            self.core.scopes.close(self.prompt_view.scope)


def _check_axis(name: str, size: Extent | None, maximum: int | None) -> None:
    """``Layout.float``'s rules for one axis's fixed size and maximum."""
    if size is not None and maximum is not None:
        raise ValueError(f"a float's {name} is either fixed or has a maximum, not both")
    if maximum is not None and (isinstance(maximum, bool) or not isinstance(maximum, int) or maximum < 1):
        raise ValueError(f"a float's maximum {name} is an int of at least 1")
    if size is None:
        return
    if isinstance(size, bool) or not isinstance(size, (int, float)):
        raise ValueError(f"a float's {name} is a number of cells or a fraction")
    if isinstance(size, int):
        if size < 1:
            raise ValueError(f"a float's {name} is at least 1 cell")
    elif not 0 < size <= 1:
        raise ValueError(f"a float's {name} as a fraction is in (0, 1]")
