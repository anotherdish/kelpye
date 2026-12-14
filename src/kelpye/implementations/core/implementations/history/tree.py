"""The Undo Tree as linked nodes."""

from __future__ import annotations

from collections.abc import Sequence

from kelpye.interfaces.text.undo import EditGroup


class _Node:
    __slots__ = ("_children", "group", "parent", "seq")

    def __init__(self, group: EditGroup | None, parent: _Node | None, seq: int) -> None:
        self.group = group
        self.parent = parent
        self.seq = seq
        self._children: list[_Node] = []

    @property
    def children(self) -> Sequence[_Node]:
        return tuple(self._children)


def _is_state(node: _Node) -> bool:
    """The root, or a node whose step no child continues."""
    if node.group is None or node.group.step is None:
        return True
    step = node.group.step
    return not any(c.group is not None and c.group.step == step for c in node._children)


class TreeHistory:
    def __init__(self) -> None:
        self._root = self._current = _Node(None, None, 0)
        self._nodes: list[_Node] = [self._root]  # in the order they were made
        self._next = 1

    @property
    def root(self) -> _Node:
        return self._root

    @property
    def current(self) -> _Node:
        return self._current

    def commit(self, group: EditGroup) -> _Node:
        node = _Node(group, self._current, self._next)
        self._next += 1
        self._current._children.append(node)
        self._nodes.append(node)
        self._current = node
        return node

    def undo(self) -> EditGroup | None:
        node = self._current
        if node.parent is None:
            return None
        self._current = node.parent
        return node.group

    def redo(self) -> EditGroup | None:
        if not self._current._children:
            return None
        self._current = self._current._children[-1]
        return self._current.group

    def retract(self) -> EditGroup | None:
        node = self._current
        if node.parent is None or node._children:
            return None
        node.parent._children.remove(node)
        self._nodes.remove(node)
        self._current = node.parent
        return node.group

    def travel(self, steps: int) -> Sequence[tuple[EditGroup, bool]]:
        states = [n for n in self._nodes if _is_state(n)]
        here = self._current
        # Where ``current`` sits among the states: the newest state made no later than it.
        index = max(i for i, n in enumerate(states) if n.seq <= here.seq)
        if steps < 0 and states[index] is not here:
            steps += 1  # inside a step: its start-of-step state is one step back
        target = states[min(max(index + steps, 0), len(states) - 1)]
        if target is here:
            return []
        up: list[_Node] = []
        ancestors = {}
        node: _Node | None = target
        while node is not None:
            ancestors[id(node)] = node
            node = node.parent
        node = here
        while id(node) not in ancestors:
            up.append(node)
            assert node.parent is not None
            node = node.parent
        common = node
        down: list[_Node] = []
        node = target
        while node is not common:
            down.append(node)
            assert node.parent is not None
            node = node.parent
        down.reverse()
        self._current = target
        out: list[tuple[EditGroup, bool]] = [(n.group, True) for n in up if n.group is not None]
        out += [(n.group, False) for n in down if n.group is not None]
        return out
