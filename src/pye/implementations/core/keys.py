"""Keymaps and key resolution (ADR 0015): layers by Scope and Key State,
each Keymap with a prefix index so ``resolve`` and ``describe`` never scan
every binding.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from itertools import count
from typing import TYPE_CHECKING

from pye.implementations.core.owners import Owner, check_configuration_write, config_file
from pye.interfaces.config.scope import ScopePath, ScopeRef
from pye.interfaces.ui.keymap import (
    MAX_ARG_TEXT,
    ArgValue,
    Bound,
    BindingLayer,
    KeyBind,
    KeyChoice,
    KeyChord,
    KeyPrefix,
    KeyResolution,
    KeySequence,
    Prefix,
    Unbound,
    command_name,
    format_keys,
    key_sequence,
)

if TYPE_CHECKING:
    from pye.implementations.core.core import Core
    from pye.interfaces.runtime.command import CommandSpec

_order = count()

type CommandLookup = Callable[[str], CommandSpec | None]


def bound_to(lookup: CommandLookup, command: str, args: tuple[tuple[str, ArgValue], ...] = (), *, owner: str, layer: BindingLayer,
             scope: ScopeRef | None = None, state: str | None = None, file: str | None = None) -> Bound:
    """A ``Bound`` for ``command``, with the label and the first doc line of
    the command registered under that name now (ADR 0019)."""
    spec = lookup(command)
    label, doc = (spec.label, spec.doc.partition("\n")[0][:MAX_ARG_TEXT]) if spec is not None else (None, "")
    return Bound(command, args, label, doc, owner, scope, state, layer, file)


class KeymapImpl:
    """Implements ``Keymap``: one owner's bindings at one Scope and Key State.

    ``_under[p]`` counts the bindings under each proper prefix ``p`` (``()``
    included) and ``_next[p]`` holds the chords that follow it, both kept
    up to date by bind and unbind.
    """

    def __init__(self, owner: Owner, scope: ScopeRef, state: str | None, lookup: CommandLookup) -> None:
        self.owner = owner
        self.scope = scope
        self._state = state
        self._lookup = lookup
        self.order = next(_order)
        self.bindings: dict[KeySequence, tuple[KeyBind, str | None]] = {}  # with the config file that bound it
        self.labels: dict[KeySequence, str] = {}
        self.default: str | None = None
        self._under: dict[KeySequence, int] = {}
        self._next: dict[KeySequence, set[KeyChord]] = {}

    @property
    def state(self) -> str | None:
        return self._state

    def bind(self, *items: KeyBind | KeyPrefix) -> None:
        check_configuration_write("bind keys")
        # The call's final word per key sequence: a binding or a prefix name.
        binds: dict[KeySequence, KeyBind] = {}
        labels: dict[KeySequence, str] = {}
        for item in items:
            if isinstance(item, KeyBind):
                binds[item.keys] = item
                labels.pop(item.keys, None)
            elif isinstance(item, KeyPrefix):
                labels[item.keys] = item.label
                binds.pop(item.keys, None)
            else:
                raise TypeError(f"bind takes KeyBind and KeyPrefix, not {type(item).__name__}")
        # Check everything before changing anything.
        removed = [seq for seq in labels if seq in self.bindings]  # bindings a prefix name replaces
        new_prefixes = {seq[:i] for seq in binds for i in range(1, len(seq))}
        for seq in binds:
            for i in range(1, len(seq)):
                p = seq[:i]
                if p in binds or (p in self.bindings and p not in labels):
                    raise ValueError(f"{format_keys(p)} is already bound, so it can't be a prefix")
            under = self._under.get(seq, 0) - sum(1 for r in removed if len(r) > len(seq) and r[: len(seq)] == seq)
            if under or seq in new_prefixes:
                raise ValueError(f"{format_keys(seq)} is a prefix of a longer binding")
        file = config_file.get()
        for seq in removed:
            self._remove(seq)
        self.labels.update(labels)
        for seq, kb in binds.items():
            self.labels.pop(seq, None)
            if seq not in self.bindings:
                for i in range(len(seq)):
                    p = seq[:i]
                    self._under[p] = self._under.get(p, 0) + 1
                    self._next.setdefault(p, set()).add(seq[i])
            self.bindings[seq] = (kb, file)

    def unbind(self, keys: str | KeySequence) -> None:
        check_configuration_write("unbind keys")
        seq = key_sequence(keys)
        self.labels.pop(seq, None)
        self._remove(seq)

    def _remove(self, seq: KeySequence) -> None:
        if self.bindings.pop(seq, None) is None:
            return
        for i in range(len(seq) - 1, -1, -1):
            p = seq[:i]
            self._under[p] -= 1
            if not self._under[p]:
                del self._under[p]
            child = seq[: i + 1]
            if child not in self.bindings and child not in self._under:
                self._next[p].discard(seq[i])
                if not self._next[p]:
                    del self._next[p]

    def set_default(self, command: str | Callable[..., object] | None) -> None:
        check_configuration_write("set a Keymap default")
        self.default = None if command is None else command_name(command)

    # --- for the resolver ----------------------------------------------------------

    def is_prefix(self, seq: KeySequence) -> bool:
        return seq in self._under

    def under(self, seq: KeySequence) -> int:
        return self._under.get(seq, 0)

    def after(self, prefix: KeySequence) -> set[KeyChord]:
        return self._next.get(prefix, set())

    def bound(self, seq: KeySequence) -> Bound | None:
        entry = self.bindings.get(seq)
        if entry is None:
            return None
        kb, file = entry
        return bound_to(self._lookup, kb.command, kb.args, owner=self.owner.name, layer="keymap",
                        scope=self.scope, state=self._state, file=file)

    def default_bound(self) -> Bound | None:
        if self.default is None:
            return None
        return bound_to(self._lookup, self.default, owner=self.owner.name, layer="default",
                        scope=self.scope, state=self._state)


class KeyRegistry:
    """Implements ``KeyResolver`` and owns every Keymap."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self._maps: dict[tuple[ScopeRef, str | None], list[KeymapImpl]] = {}
        self._by_owner: dict[tuple[int, ScopeRef, str | None], KeymapImpl] = {}

    def keymap(self, owner: Owner, scope: ScopeRef, state: str | None = None) -> KeymapImpl:
        """Get or create ``owner``'s Keymap at ``scope`` for ``state``; removed with either."""
        key = (id(owner), scope, state)
        existing = self._by_owner.get(key)
        if existing is not None and existing.owner is owner:
            return existing
        km = KeymapImpl(owner, scope, state, lambda name: self.core.commands.get(name))
        maps = self._maps.setdefault((scope, state), [])
        maps.append(km)
        self._by_owner[key] = km

        def release() -> None:
            if km in maps:
                maps.remove(km)
            if self._by_owner.get(key) is km:
                del self._by_owner[key]

        self.core.scopes.own(owner, scope, release)
        return km

    def _layers(self, at: ScopePath, state: str | None) -> Iterator[list[KeymapImpl]]:
        """Each layer's Keymaps, newest first, most specific layer first."""
        states = (state, None) if state is not None else (None,)
        for ref in at:
            for st in states:
                maps = self._maps.get((ref, st))
                if maps:
                    yield maps[::-1]

    def resolve(self, seq: KeySequence, at: ScopePath, state: str | None = None) -> KeyResolution:
        seq = tuple(seq)
        single = len(seq) == 1 and seq[0].printable
        for maps in self._layers(at, state):
            for km in maps:
                bound = km.bound(seq)
                if bound is not None:
                    return bound
                if km.is_prefix(seq):
                    return Prefix()
            if single:
                for km in maps:
                    d = km.default_bound()
                    if d is not None:
                        return d
        return Unbound()

    def default(self, at: ScopePath, state: str | None = None) -> Bound | None:
        for maps in self._layers(at, state):
            for km in maps:
                d = km.default_bound()
                if d is not None:
                    return d
        return None

    def describe(self, prefix: KeySequence, at: ScopePath, state: str | None = None) -> Sequence[KeyChoice]:
        prefix = tuple(prefix)
        if prefix and not isinstance(self.resolve(prefix, at, state), Prefix):
            return ()
        out: dict[KeyChord, KeyChoice] = {}
        defaulted = False  # a more specific layer's default takes every unbound printable chord
        for maps in self._layers(at, state):
            for km in maps:
                for chord in km.after(prefix):
                    if chord in out or (defaulted and chord.printable):
                        continue
                    seq = (*prefix, chord)
                    bound = km.bound(seq)
                    if bound is not None:
                        out[chord] = KeyChoice(chord, bound)
                    else:
                        label = next((m.labels[seq] for m in maps if seq in m.labels), None)
                        out[chord] = KeyChoice(chord, None, km.under(seq), label)
            if not prefix and any(km.default is not None for km in maps):
                defaulted = True
        return tuple(out.values())

    def where_is(self, command: str, at: ScopePath, state: str | None = None) -> Sequence[KeySequence]:
        seen: set[KeySequence] = set()
        out: list[KeySequence] = []
        for maps in self._layers(at, state):
            for km in maps:
                for seq, (kb, _) in km.bindings.items():
                    if kb.command != command or seq in seen:
                        continue
                    seen.add(seq)
                    r = self.resolve(seq, at, state)
                    if isinstance(r, Bound) and r.command == command and self._reachable(seq, at, state):
                        out.append(seq)
        return out

    def _reachable(self, seq: KeySequence, at: ScopePath, state: str | None) -> bool:
        return all(isinstance(self.resolve(seq[:i], at, state), Prefix) for i in range(1, len(seq)))
