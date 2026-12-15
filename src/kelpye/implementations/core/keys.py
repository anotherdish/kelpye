"""Keymaps and key resolution: layers by Scope and Key State,
each Keymap with a prefix index so ``resolve`` and ``describe`` never scan
every binding. Each layer's Keymaps are kept in owner order
(``KeyResolver.resolve``), fixed when a Keymap is made: an owner's Plugin
rank never changes while the owner lives.
"""

from __future__ import annotations

from bisect import insort
from collections.abc import Callable, Iterator, Sequence
from itertools import count
from typing import TYPE_CHECKING

from kelpye.implementations.core.owners import Owner, check_configuration_write, config_file
from kelpye.implementations.core.scopes import path_of_at
from kelpye.interfaces.config.scope import At, ScopeRef
from kelpye.interfaces.text.buffer_type import BufferType
from kelpye.interfaces.ui.keymap import (
    MAX_ARG_TEXT,
    ArgValue,
    Bound,
    BindingLayer,
    DefaultKeys,
    KeyBind,
    KeyChoice,
    KeyChord,
    KeyPrefix,
    KeyResolution,
    KeySequence,
    KeyState,
    KeymapInfo,
    Prefix,
    Unbound,
    command_name,
    format_keys,
    key_sequence,
)

if TYPE_CHECKING:
    from kelpye.implementations.core.core import Core
    from kelpye.interfaces.runtime.command import CommandSpec

_order = count()

type CommandLookup = Callable[[str], CommandSpec | None]


def bound_to(lookup: CommandLookup, command: str, args: tuple[tuple[str, ArgValue], ...] = (), *, owner: str, layer: BindingLayer,
             scope: ScopeRef | None = None, state: KeyState | None = None, file: str | None = None) -> Bound:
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

    def __init__(self, owner: Owner, scope: ScopeRef, state: KeyState | None, lookup: CommandLookup,
                 rank: tuple[int, ...]) -> None:
        self.owner = owner
        self.scope = scope
        self._state = state
        self._lookup = lookup
        self.order = next(_order)
        self.rank = (*rank, 0 if owner.parent is not None else 1, -self.order)
        """Where it sits in a layer (``KeyResolver.resolve``'s owner order): its
        Plugin's rank, then sub-owners before the Plugin's own, newest first."""
        self.bindings: dict[KeySequence, tuple[KeyBind, str | None]] = {}  # with the config file that bound it
        self.labels: dict[KeySequence, str] = {}
        self.default: str | None = None
        self.default_keys: DefaultKeys = "text"
        self._under: dict[KeySequence, int] = {}
        self._next: dict[KeySequence, set[KeyChord]] = {}

    @property
    def state(self) -> KeyState | None:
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
        file = config_file.get() if self.owner.plugin == "user" else None  # only the user's config files bind as the user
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

    def set_default(self, command: str | Callable[..., object] | None, *, keys: DefaultKeys = "text") -> None:
        check_configuration_write("set a Keymap default")
        if keys not in ("text", "all"):
            raise ValueError(f"a default takes \"text\" or \"all\" keys, not {keys!r:.40}")
        if keys == "all" and self._state is None:
            raise ValueError("only a Keymap with a Key State can have a default taking every key")
        self.default = None if command is None else command_name(command)
        self.default_keys = "text" if command is None else keys

    # --- for the resolver ----------------------------------------------------------

    def is_prefix(self, seq: KeySequence) -> bool:
        return seq in self._under

    def under(self, seq: KeySequence) -> int:
        return self._under.get(seq, 0)

    def after(self, prefix: KeySequence) -> set[KeyChord]:
        return self._next.get(prefix, set())

    def commands_under(self, prefix: KeySequence) -> Iterator[str]:
        """The command of each binding under ``prefix``, in time
        proportional to them (``_next``)."""
        for chord in self._next.get(prefix, ()):
            seq = (*prefix, chord)
            entry = self.bindings.get(seq)
            if entry is not None:
                yield entry[0].command
            else:
                yield from self.commands_under(seq)

    def bound(self, seq: KeySequence) -> Bound | None:
        entry = self.bindings.get(seq)
        if entry is None:
            return None
        kb, file = entry
        return bound_to(self._lookup, kb.command, kb.args, owner=self.owner.name, layer="keymap",
                        scope=self.scope, state=self._state, file=file)

    def takes(self, chord: KeyChord) -> bool:
        """Whether this Keymap's default takes the single chord ``chord``."""
        if self.default is None:
            return False
        return chord.printable or (self.default_keys == "all" and not chord.is_mouse)

    def default_bound(self) -> Bound | None:
        if self.default is None:
            return None
        return bound_to(self._lookup, self.default, owner=self.owner.name, layer="default",
                        scope=self.scope, state=self._state)


class KeyRegistry:
    """Implements ``KeyResolver`` and owns every Keymap."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self._maps: dict[tuple[ScopeRef, KeyState | None], list[KeymapImpl]] = {}  # each in owner order
        self._by_owner: dict[tuple[int, ScopeRef, KeyState | None], KeymapImpl] = {}
        self._states: dict[ScopeRef, set[KeyState | None]] = {}  # the states with Keymaps at each Scope

    def keymap(self, owner: Owner, scope: ScopeRef, state: KeyState | None = None) -> KeymapImpl:
        """Get or create ``owner``'s Keymap at ``scope`` for ``state``; removed with either."""
        if state is not None and not isinstance(state, KeyState):
            raise TypeError(f"a Key State is a KeyState value, not {type(state).__name__}")
        key = (id(owner), scope, state)
        existing = self._by_owner.get(key)
        if existing is not None and existing.owner is owner:
            return existing
        km = KeymapImpl(owner, scope, state, lambda name: self.core.commands.get(name),
                        self.core.plugins.rank(owner.plugin))
        maps = self._maps.setdefault((scope, state), [])
        insort(maps, km, key=lambda m: m.rank)
        self._by_owner[key] = km
        self._states.setdefault(scope, set()).add(state)

        def release() -> None:
            if km in maps:
                maps.remove(km)
            if not maps and self._maps.get((scope, state)) is maps:
                del self._maps[(scope, state)]
                states = self._states.get(scope)
                if states is not None:
                    states.discard(state)
                    if not states:
                        del self._states[scope]
            if self._by_owner.get(key) is km:
                del self._by_owner[key]

        self.core.scopes.own(owner, scope, release)
        return km

    def _layers(self, at: At, state: KeyState | None) -> Iterator[list[KeymapImpl]]:
        """Each layer's Keymaps in owner order, most specific layer first."""
        states = (state, None) if state is not None else (None,)
        for ref in path_of_at(at):
            for st in states:
                maps = self._maps.get((ref, st))
                if maps:
                    yield maps

    def resolve(self, seq: KeySequence, at: At, state: KeyState | None = None) -> KeyResolution:
        seq = tuple(seq)
        for maps in self._layers(at, state):
            for km in maps:
                bound = km.bound(seq)
                if bound is not None:
                    return bound
                if km.is_prefix(seq):
                    return Prefix()
            if len(seq) == 1:
                for km in maps:
                    if km.takes(seq[0]) and (d := km.default_bound()) is not None:
                        return d
        return Unbound()

    def default(self, at: At, state: KeyState | None = None) -> Bound | None:
        for maps in self._layers(at, state):
            for km in maps:
                d = km.default_bound()
                if d is not None:
                    return d
        return None

    def describe(self, prefix: KeySequence, at: At, state: KeyState | None = None) -> Sequence[KeyChoice]:
        prefix = tuple(prefix)
        if prefix and not isinstance(self.resolve(prefix, at, state), Prefix):
            return ()
        out: dict[KeyChord, KeyChoice] = {}
        seen: set[KeyChord] = set()  # decided by a layer, shown or not
        available: dict[str, bool] = {}

        def can(command: str) -> bool:  # Commands.unavailable, once per command
            if command not in available:
                available[command] = self.core.commands.available(command, at)
            return available[command]

        defaulted = False  # a more specific layer's default takes every unbound printable chord
        for maps in self._layers(at, state):
            for km in maps:
                for chord in km.after(prefix):
                    if chord in seen or (defaulted and chord.printable):
                        continue
                    seen.add(chord)
                    seq = (*prefix, chord)
                    bound = km.bound(seq)
                    if bound is not None:
                        if can(bound.command):
                            out[chord] = KeyChoice(chord, bound)
                    elif under := sum(1 for c in km.commands_under(seq) if can(c)):
                        label = next((m.labels[seq] for m in maps if seq in m.labels), None)
                        out[chord] = KeyChoice(chord, None, under, label)
            if not prefix and any(km.default is not None for km in maps):
                if any(km.default_keys == "all" for km in maps):
                    break  # it takes every chord a later layer could bind
                defaulted = True
        return tuple(out.values())

    def where_is(self, command: str, at: At, state: KeyState | None = None) -> Sequence[KeySequence]:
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

    def keymaps(self, scope: ScopeRef | BufferType) -> Sequence[KeymapInfo]:
        ref = scope.scope if isinstance(scope, BufferType) else scope
        states = sorted(self._states.get(ref, ()), key=lambda st: "" if st is None else "\0" + st.name)
        return [
            KeymapInfo(km.owner.name, km.state, tuple(km.bindings.values()),
                       tuple(KeyPrefix(seq, label) for seq, label in km.labels.items()), km.default,
                       km.default_keys)
            for st in states for km in self._maps.get((ref, st), ())
            if km.bindings or km.labels or km.default is not None
        ]

    def bindings(self, seq: KeySequence, at: At, state: KeyState | None = None) -> Sequence[Bound]:
        seq = tuple(seq)
        return [b for maps in self._layers(at, state) for km in maps if (b := km.bound(seq)) is not None]

    def _reachable(self, seq: KeySequence, at: At, state: KeyState | None) -> bool:
        return all(isinstance(self.resolve(seq[:i], at, state), Prefix) for i in range(1, len(seq)))
