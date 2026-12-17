"""Keymaps and key resolution: the stack by Scope, Layer and Key State,
each Keymap with a prefix index so ``resolve`` and ``describe`` never scan
every binding. The Keymaps at one Scope and Key State are kept in stack
order (Layer, then rank: ``SettingsStore.rank``), fixed when a Keymap is
made: an owner's Layer and Plugin rank never change while the owner lives.
"""

from __future__ import annotations

from bisect import insort
from collections.abc import Callable, Iterator, Sequence
from itertools import groupby
from typing import TYPE_CHECKING

from kelpye.implementations.core.owners import Owner, check_configuration_write
from kelpye.implementations.core.scopes import path_of_at
from kelpye.interfaces.config.scope import At, Layer, ScopeRef
from kelpye.interfaces.text.buffer_type import BufferType
from kelpye.interfaces.ui.keymap import (
    MAX_ARG_TEXT,
    ArgValue,
    Bound,
    BindingVia,
    DefaultKeys,
    Hidden,
    KeyBind,
    KeyChoice,
    KeyChord,
    KeyEntry,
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

type CommandLookup = Callable[[str], CommandSpec | None]


type Site = tuple[str | None, int | None]
"""Where the user's config code wrote something: ``Provenance.file`` and ``line``."""


def bound_to(lookup: CommandLookup, command: str, args: tuple[tuple[str, ArgValue], ...] = (), *, owner: str, via: BindingVia,
             scope: ScopeRef | None = None, state: KeyState | None = None, site: Site = (None, None),
             layer: Layer | None = None) -> Bound:
    """A ``Bound`` for ``command``, with the label and the first doc line of
    the command registered under that name now."""
    spec = lookup(command)
    label, doc = (spec.label, spec.doc.partition("\n")[0][:MAX_ARG_TEXT]) if spec is not None else (None, "")
    return Bound(command, args, label, doc, owner, scope, state, via, site[0], layer, site[1])


class KeymapImpl:
    """Implements ``Keymap``: one owner's bindings at one Scope and Key State.

    ``_under[p]`` counts the bindings under each proper prefix ``p`` (``()``
    included) and ``_next[p]`` holds the chords that follow it, both kept
    up to date by bind and unbind. Tombstones (``hide``) are in ``hidden``.
    """

    def __init__(self, owner: Owner, scope: ScopeRef, state: KeyState | None, lookup: CommandLookup,
                 rank: tuple[int, ...], site: Callable[[], Site]) -> None:
        self.owner = owner
        self.scope = scope
        self._state = state
        self._lookup = lookup
        self._site = site
        self.rank = rank
        """Its stack order among the Keymaps at its Scope and Key State (``SettingsStore.rank``)."""
        self.bindings: dict[KeySequence, tuple[KeyBind, Site]] = {}  # with where the user's config code bound it
        self.hidden: dict[KeySequence, Site] = {}
        self.labels: dict[KeySequence, str] = {}
        self.default: str | None = None
        self.default_keys: DefaultKeys = "text"
        self._under: dict[KeySequence, int] = {}
        self._next: dict[KeySequence, set[KeyChord]] = {}

    @property
    def state(self) -> KeyState | None:
        return self._state

    def bind(self, *items: KeyEntry) -> None:
        check_configuration_write("bind keys")
        binds: dict[KeySequence, KeyBind] = {}
        labels: dict[KeySequence, str] = {}
        for item in items:
            if isinstance(item, KeyBind):
                if binds.get(item.keys, item) != item or item.keys in labels:
                    raise ValueError(f"{format_keys(item.keys)} is given twice in one bind")
                binds[item.keys] = item
            elif isinstance(item, KeyPrefix):
                label = labels.get(item.keys, self.labels.get(item.keys, item.label))
                if label != item.label:
                    raise ValueError(f"{format_keys(item.keys)} is already named {label!r}, not {item.label!r}")
                if item.keys in binds:
                    raise ValueError(f"{format_keys(item.keys)} is given twice in one bind")
                labels[item.keys] = item.label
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
        site = self._site()
        for seq in removed:
            self._remove(seq)
        self.labels.update(labels)
        for seq, kb in binds.items():
            self.labels.pop(seq, None)
            self.hidden.pop(seq, None)
            if seq not in self.bindings:
                for i in range(len(seq)):
                    p = seq[:i]
                    self._under[p] = self._under.get(p, 0) + 1
                    self._next.setdefault(p, set()).add(seq[i])
            self.bindings[seq] = (kb, site)

    def unbind(self, keys: str | KeySequence) -> None:
        check_configuration_write("unbind keys")
        seq = key_sequence(keys)
        self.labels.pop(seq, None)
        self.hidden.pop(seq, None)
        self._remove(seq)

    def hide(self, *keys: str | KeySequence) -> None:
        check_configuration_write("hide keys")
        seqs = [key_sequence(k) for k in keys]
        for seq in seqs:  # all or none
            if any(seq[:i] in self.bindings for i in range(1, len(seq))):
                raise ValueError(f"{format_keys(seq)} is under a binding of this Keymap, so it can't be hidden")
            if seq in self._under:
                raise ValueError(f"{format_keys(seq)} is a prefix of a binding of this Keymap; unbind that first")
        site = self._site()
        for seq in seqs:
            self._remove(seq)
            self.hidden[seq] = site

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
        kb, site = entry
        return bound_to(self._lookup, kb.command, kb.args, owner=self.owner.name, via="keymap",
                        scope=self.scope, state=self._state, site=site, layer=self.owner.layer)

    def hides(self, seq: KeySequence) -> list[Hidden]:
        """Its tombstones at ``seq`` or a proper prefix of it, shortest first."""
        if not self.hidden:
            return []
        return [self.tombstone(seq[:i]) for i in range(1, len(seq) + 1) if seq[:i] in self.hidden]

    def tombstone(self, seq: KeySequence) -> Hidden:
        file, line = self.hidden[seq]
        return Hidden(seq, self.owner.name, self.scope, self._state, self.owner.layer, file, line)

    def takes(self, chord: KeyChord) -> bool:
        """Whether this Keymap's default takes the single chord ``chord``."""
        if self.default is None:
            return False
        return chord.printable or (self.default_keys == "all" and not chord.is_mouse)

    def default_bound(self) -> Bound | None:
        if self.default is None:
            return None
        return bound_to(self._lookup, self.default, owner=self.owner.name, via="default",
                        scope=self.scope, state=self._state, layer=self.owner.layer)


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
                        self.core.settings.rank(owner), lambda: self.core.plugins.config_site(owner))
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
        """The Keymaps of each stack position in rank (``KeyResolver``):
        Scope by Scope, innermost first, then Layer by Layer, highest first;
        within a Layer, the Keymaps for ``state``, then the stateless ones,
        each a group of their own."""
        states = (state, None) if state is not None else (None,)
        for ref in path_of_at(at):
            maps = [km for st in states for km in self._maps.get((ref, st), ())]
            maps.sort(key=lambda km: km.rank[0])  # stable: keeps state before stateless, then rank
            for _, group in groupby(maps, key=lambda km: (km.rank[0], km.state is None)):
                yield list(group)

    def resolve(self, seq: KeySequence, at: At, state: KeyState | None = None) -> KeyResolution:
        seq = tuple(seq)
        for maps in self._layers(at, state):
            hidden_at = len(maps)  # a tombstone stops the Keymaps ranked after it, defaults included
            for i, km in enumerate(maps):
                bound = km.bound(seq)
                if bound is not None:
                    return bound
                if km.is_prefix(seq):
                    return Prefix()
                if km.hides(seq):
                    hidden_at = i
                    break
            if len(seq) == 1:
                for km in maps[:hidden_at]:
                    if km.takes(seq[0]) and (d := km.default_bound()) is not None:
                        return d
            if hidden_at < len(maps):
                return Unbound()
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
                if prefix and km.hides(prefix):
                    return tuple(out.values())  # everything below is hidden
                for seq in km.hidden:
                    if len(seq) == len(prefix) + 1 and seq[:-1] == prefix:
                        seen.add(seq[-1])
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
            KeymapInfo(km.owner.name, km.state, tuple((kb, site[0]) for kb, site in km.bindings.values()),
                       tuple(KeyPrefix(seq, label) for seq, label in km.labels.items()), km.default,
                       km.default_keys, tuple(km.tombstone(seq) for seq in km.hidden))
            for st in states for km in self._maps.get((ref, st), ())
            if km.bindings or km.labels or km.default is not None or km.hidden
        ]

    def bindings(self, seq: KeySequence, at: At, state: KeyState | None = None) -> Sequence[Bound | Hidden]:
        seq = tuple(seq)
        out: list[Bound | Hidden] = []
        for maps in self._layers(at, state):
            for km in maps:
                if (b := km.bound(seq)) is not None:
                    out.append(b)
                out.extend(km.hides(seq))
        return out

    def _reachable(self, seq: KeySequence, at: At, state: KeyState | None) -> bool:
        return all(isinstance(self.resolve(seq[:i], at, state), Prefix) for i in range(1, len(seq)))
