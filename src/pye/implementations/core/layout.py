"""One Client's Layout: the Container tree, floats, focus history and the
prompt View (WP5, clients and interaction).

Status: implemented.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pye.implementations.core.owners import running
from pye.implementations.core.view import ViewImpl
from pye.interfaces.runtime.events import ViewClosed, ViewCreated, ViewFocused
from pye.interfaces.ui.view import (
    Anchor,
    AtCenter,
    AtCorner,
    AtPosition,
    Container,
    Extent,
    Direction,
    Leaf,
    LayoutNode,
    Mode,
    Share,
    Size,
)

if TYPE_CHECKING:
    from pye.implementations.core.buffer import BufferImpl
    from pye.implementations.core.clients import ClientState
    from pye.implementations.core.core import Core

_AXIS = {
    Direction.LEFT: (Mode.SPLIT_H, Mode.TABBED),
    Direction.RIGHT: (Mode.SPLIT_H, Mode.TABBED),
    Direction.UP: (Mode.SPLIT_V, Mode.STACKED),
    Direction.DOWN: (Mode.SPLIT_V, Mode.STACKED),
}


@dataclass(eq=False)
class _Node:
    view: ViewImpl | None = None  # a leaf
    mode: Mode = Mode.SPLIT_H
    children: list[_Node] = field(default_factory=list)
    sizes: list[Size] = field(default_factory=list)
    focused: int = 0
    parent: _Node | None = None

    def snapshot(self) -> LayoutNode:
        if self.view is not None:
            return Leaf(self.view.id)
        return Container(self.mode, tuple(c.snapshot() for c in self.children), tuple(self.sizes), self.focused)

    def leaves(self) -> list[ViewImpl]:
        if self.view is not None:
            return [self.view]
        return [v for c in self.children for v in c.leaves()]


class LayoutImpl:
    """Implements ``Layout``."""

    def __init__(self, core: Core, client: ClientState) -> None:
        self.core = core
        self.client = client
        self._root: _Node | None = None
        self._leaf: dict[ViewImpl, _Node] = {}
        self._floats: list[ViewImpl] = []
        self.prompt_view: ViewImpl | None = None
        self._active: ViewImpl | None = None
        self._history: list[ViewImpl] = []  # most recently active first

    # --- reading -----------------------------------------------------------------

    @property
    def root(self) -> LayoutNode:
        assert self._root is not None
        return self._root.snapshot()

    @property
    def root_node(self) -> _Node:
        assert self._root is not None
        return self._root

    @property
    def active(self) -> ViewImpl:
        assert self._active is not None
        return self._active

    def views(self) -> Sequence[ViewImpl]:
        return self._root.leaves() if self._root is not None else []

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
        self.core.scopes.open(view.ref, lambda: view.scope)
        if opener is not None and not kw.get("prompt"):
            view.untrack_opener = opener.track(lambda: self._owner_gone(view))
        if not view.is_prompt:
            self.core.buffers.touch(buffer)
        if not silent:
            self.core.publish(ViewCreated(scope=view.scope, view=view.id))
        self.core.extensions.reconcile(view)
        return view

    def init(self, buffer: BufferImpl, prompt_buffer: BufferImpl) -> ViewImpl:
        """The first View (publishing ``ViewCreated`` and ``ViewFocused``) and
        the prompt View (silently).
        """
        self.prompt_view = self._new_view(prompt_buffer, silent=True, prompt=True)
        first = self._new_view(buffer)
        self._root = _Node(view=first)
        self._leaf[first] = self._root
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
        beside: Any = None,
        side: Direction = Direction.RIGHT,
        size: Size | None = None,
        focus: bool = True,
    ) -> ViewImpl:
        b = self._check_buffer(buffer)
        if beside is not None and (beside not in self._leaf or beside.closed):
            raise ValueError("beside must be a View in this Layout's tree")
        view = self._new_view(b)
        self._insert(view, beside, side, size or Share())
        if focus:
            self.focus(view)
        self.core.invalidate()
        return view

    def _insert(self, view: ViewImpl, beside: ViewImpl | None, side: Direction, size: Size) -> None:
        assert self._root is not None
        leaf = _Node(view=view)
        self._leaf[view] = leaf
        after = side in (Direction.RIGHT, Direction.DOWN)
        target = self._leaf[beside] if beside is not None else self._root
        parent = target.parent
        if parent is not None and parent.mode in _AXIS[side]:
            i = parent.children.index(target) + (1 if after else 0)
            parent.children.insert(i, leaf)
            parent.sizes.insert(i, size)
            leaf.parent = parent
            return
        mode = _AXIS[side][0]
        wrapper = _Node(mode=mode, parent=parent)
        if parent is not None:
            parent.children[parent.children.index(target)] = wrapper
        else:
            self._root = wrapper
        wrapper.children = [target, leaf] if after else [leaf, target]
        wrapper.sizes = [Share(), size] if after else [size, Share()]
        target.parent = wrapper
        leaf.parent = wrapper

    def split(self, view: Any, side: Direction = Direction.RIGHT, *, focus: bool = True) -> ViewImpl:
        new = self.open(view.buffer, beside=view, side=side, focus=False)
        new.set_selections_silently(view.selections)
        if focus:
            self.focus(new)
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
        view = self._new_view(b, is_float=True, anchor=anchor, fixed_width=width, fixed_height=height,
                              max_width=max_width, max_height=max_height, face=face)
        self._floats.append(view)
        if focus:
            self.focus(view)
        self.core.invalidate()
        return view

    def _check_anchor(self, anchor: Anchor) -> None:
        if not isinstance(anchor, (AtPosition, AtCorner, AtCenter)):
            raise TypeError(f"not an Anchor: {anchor!r}")
        target = anchor.view
        if target is None:
            return
        view = self.core.clients.view(target)
        if view is None or not self.contains(view):
            raise ValueError(f"anchor View {target} isn't in this Layout")

    def place(
        self,
        view: Any,
        anchor: Anchor,
        *,
        width: Extent | None = None,
        height: Extent | None = None,
        max_width: int | None = None,
        max_height: int | None = None,
    ) -> None:
        if view not in self._floats:
            raise ValueError("not a float of this Layout")
        _check_axis("width", width, max_width)
        _check_axis("height", height, max_height)
        self._check_anchor(anchor)
        view.anchor = anchor
        if width is not None or max_width is not None:
            view.fixed_width, view.max_width = width, max_width
        if height is not None or max_height is not None:
            view.fixed_height, view.max_height = height, max_height
        self.core.invalidate()

    # --- focus -----------------------------------------------------------------------

    def focus(self, view: Any) -> None:
        if not self.contains(view):
            raise ValueError("not a View of this Layout")
        self._set_active(view)

    def _set_active(self, view: ViewImpl, *, silent: bool = False) -> None:
        if view in self._history:
            self._history.remove(view)
        self._history.insert(0, view)
        self._mark_focused(view)
        changed = view is not self._active
        self._active = view
        if changed:
            keyboard = getattr(self.client, "keyboard", None)  # None while the Client is being built
            if keyboard is not None:
                keyboard.focus_changed(view)
            if not silent:
                self.core.publish(ViewFocused(scope=view.scope, view=view.id))
        self.core.invalidate()

    def _mark_focused(self, view: ViewImpl) -> None:
        """Point every Container on ``view``'s path at it."""
        node = self._leaf.get(view)
        while node is not None and node.parent is not None:
            node.parent.focused = node.parent.children.index(node)
            node = node.parent

    def focus_prompt(self) -> ViewImpl | None:
        """Focus the prompt View; returns the View that was active."""
        before = self._active
        assert self.prompt_view is not None
        self._set_active(self.prompt_view)
        return before

    def restore_focus(self, view: ViewImpl | None) -> None:
        if view is not None and self.contains(view):
            self._set_active(view)
        elif self._active is self.prompt_view:
            self._set_active(self._history_view())

    def _history_view(self) -> ViewImpl:
        for v in self._history:
            if v in self._leaf and not v.closed:
                return v
        return self.views()[0]

    # --- arranging ----------------------------------------------------------------------

    def set_mode(self, view: Any, mode: Mode) -> None:
        leaf = self._leaf.get(view)
        if leaf is None:
            raise ValueError("not a View of this Layout's tree")
        if leaf.parent is None:
            wrapper = _Node(mode=mode, children=[leaf], sizes=[Share()])
            leaf.parent = wrapper
            self._root = wrapper
        else:
            leaf.parent.mode = mode
        self.core.invalidate()

    def resize(self, view: Any, size: Size) -> None:
        leaf = self._leaf.get(view)
        if leaf is None:
            raise ValueError("not a View of this Layout's tree")
        parent = leaf.parent
        if parent is None:
            return
        if parent.mode in (Mode.TABBED, Mode.STACKED):
            raise ValueError("Views in a TABBED or STACKED Container have no size")
        parent.sizes[parent.children.index(leaf)] = size
        self.core.invalidate()

    def _tree_leaf(self, view: Any) -> _Node:
        leaf = self._leaf.get(view)
        if leaf is None:
            raise ValueError("not a View of this Layout's tree")
        return leaf

    def neighbor(self, view: Any, direction: Direction) -> ViewImpl | None:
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
                    parent.sizes[i], parent.sizes[j] = parent.sizes[j], parent.sizes[i]
                    break
                if node is not leaf:
                    # Out of its Container, beside the ancestor that holds it.
                    # Detaching only collapses inside ``node``, so ``i`` stays valid.
                    self._detach(leaf)
                    k = i + (1 if step > 0 else 0)
                    parent.children.insert(k, leaf)
                    parent.sizes.insert(k, Share())
                    leaf.parent = parent
                    break
            node = parent
        else:
            return  # the edge of the tree
        if self._active is not None:
            self._mark_focused(self._active)
        self.core.invalidate()

    # --- closing ---------------------------------------------------------------------------

    def close(self, view: Any) -> None:
        if view is self.prompt_view:
            raise ValueError("the prompt View can't be closed")
        if not self.contains(view):
            raise ValueError("not a View of this Layout")
        if view in self._leaf and len(self._leaf) == 1:
            raise ValueError("the only View in the tree can't be closed")
        self._remove(view)

    def _remove(self, view: ViewImpl) -> None:
        if view in self._floats:
            self._floats.remove(view)
        else:
            self._detach(self._leaf.pop(view))
        if view in self._history:
            self._history.remove(view)
        for f in [f for f in self._floats if f.anchor is not None and f.anchor.view == view.id]:
            self._remove(f)
        was_active = view is self._active
        self.client.keyboard.view_closing(view)
        view.untrack_opener()
        view.detach_buffer()
        self.core.scopes.close(view.ref)
        self.core.publish(ViewClosed(scope=view.scope, view=view.id))
        if was_active and self._leaf:
            self._set_active(self._history_view())
        self.core.invalidate()

    def _detach(self, leaf: _Node) -> None:
        """Take ``leaf`` out of its Container, collapsing a Container left
        with one child into that child.
        """
        parent = leaf.parent
        if parent is None:
            return
        i = parent.children.index(leaf)
        del parent.children[i]
        del parent.sizes[i]
        leaf.parent = None
        if parent.focused > i:
            parent.focused -= 1
        parent.focused = min(parent.focused, len(parent.children) - 1)
        if len(parent.children) == 1:
            only = parent.children[0]
            grand = parent.parent
            only.parent = grand
            if grand is None:
                self._root = only
            else:
                grand.children[grand.children.index(parent)] = only

    def _owner_gone(self, view: ViewImpl) -> None:
        """The View's opener went away: close it, or, as the last View in
        the tree, switch it to another Buffer.
        """
        if view.closed:
            return
        if view in self._leaf and len(self._leaf) == 1:
            self.client.show_other(view, excluding=None)
            return
        self._remove(view)

    def buffer_closing(self, buffer: BufferImpl) -> None:
        for f in [f for f in self._floats if f.buffer is buffer]:
            self._remove(f)
        for v in [v for v in self._leaf if v.buffer is buffer]:
            self.client.show_other(v, excluding=buffer)

    def close_all(self) -> None:
        for v in [*self._floats, *self._leaf]:
            v.untrack_opener()
            v.detach_buffer()
            self.core.scopes.close(v.ref)
            self.core.publish(ViewClosed(scope=v.scope, view=v.id))
        self._floats.clear()
        self._leaf.clear()
        if self.prompt_view is not None:
            self.prompt_view.detach_buffer()
            self.core.scopes.close(self.prompt_view.ref)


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
