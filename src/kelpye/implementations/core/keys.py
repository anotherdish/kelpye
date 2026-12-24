"""Keymaps and key resolution: the stack by Scope, Layer and Key State,
each Keymap with a prefix index so ``resolve`` never scans every binding.
Keymaps are stored per (Scope, Key State, KeyBindGroup): a group's are
stateless, and the root ones (group None) are what lookups start from.
The Keymaps at one such key are kept in stack order (Layer, then rank:
``SettingsStore.rank``), fixed when a Keymap is made: an owner's Layer and
Plugin rank never change while the owner lives.

A placed group is resolved when a key is pressed, never copied: its
Keymaps are looked up along the same Scope path, so a binding added to it
later, or at a narrower Scope, applies wherever it is placed.
"""

from __future__ import annotations

from bisect import insort
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import groupby
from typing import TYPE_CHECKING, Any

from kelpye.implementations.core.owners import Owner, check_configuration_write
from kelpye.implementations.core.scopes import path_of_at
from kelpye.interfaces.config.scope import At, Layer, ScopePath, ScopeRef
from kelpye.interfaces.runtime.declaration import CommandRef, NoArgs, bare
from kelpye.interfaces.text.buffer_type import BufferType
from kelpye.interfaces.ui.keymap import (
    MAX_ARG_TEXT,
    MAX_SEQUENCE,
    ArgValue,
    BindingVia,
    BindSite,
    Bound,
    DefaultKeys,
    GroupStep,
    Hidden,
    KeyBind,
    KeyBindGroup,
    KeyChoice,
    KeyChord,
    KeyEntry,
    KeymapInfo,
    KeyResolution,
    KeySequence,
    KeyState,
    Prefix,
    Unbound,
    format_keys,
    key_sequence,
)
from kelpye.interfaces.ui.notification import Level

if TYPE_CHECKING:
    from kelpye.implementations.core.core import Core
    from kelpye.interfaces.runtime.command import CommandSpec

type CommandLookup = Callable[[str], CommandSpec | None]


type Site = tuple[str | None, int | None]
"""Where the user's config code wrote something: ``Provenance.file`` and ``line``."""


def bound_to(lookup: CommandLookup, command: str, args: tuple[tuple[str, ArgValue], ...] = (), *, owner: str, via: BindingVia,
             scope: ScopeRef | None = None, state: KeyState | None = None, site: Site = (None, None),
             layer: Layer | None = None, path: tuple[GroupStep, ...] = (), offered_by: str | None = None) -> Bound:
    """A ``Bound`` for ``command``, with the label and the first doc line of
    the command registered under that name now."""
    spec = lookup(command)
    label, doc = (spec.label, spec.doc.partition("\n")[0][:MAX_ARG_TEXT]) if spec is not None else (None, "")
    return Bound(command, args, label, doc, owner, scope, state, via, site[0], layer, site[1], path, offered_by)


@dataclass(frozen=True, slots=True)
class _Run:
    """A binding that runs a Command, as stored, with where config code
    bound it and whose ``KeyOffer`` it came from."""

    bind: KeyBind
    site: Site
    offered_by: str | None = None


@dataclass(frozen=True, slots=True)
class _Place:
    """A group placed at ``keys``, ``()`` for an included one, and where
    config code placed it."""

    keys: KeySequence
    group: KeyBindGroup
    site: Site


@dataclass(frozen=True, slots=True)
class _AtGroup:
    """The sequence is exactly the keys that lead to ``group``: a Prefix."""

    group: KeyBindGroup


type _Found = Bound | _AtGroup | Prefix | None
"""What one lookup found: None when nothing decided (Unbound so far)."""


class KeymapImpl:
    """Implements ``Keymap``: one owner's bindings at one Scope, for one Key
    State or one group.

    ``_under[p]`` counts the bindings under each proper prefix ``p`` (``()``
    included), ones that lead to a group too, and ``_next[p]`` holds the
    chords that follow it, both kept up to date by bind and unbind.
    Included groups are kept apart, in order. Tombstones (``hide``) are in
    ``hidden``.
    """

    def __init__(self, registry: KeyRegistry, owner: Owner, scope: ScopeRef, state: KeyState | None,
                 group: KeyBindGroup | None, rank: tuple[int, ...]) -> None:
        self._registry = registry
        self.owner = owner
        self.scope = scope
        self._state = state
        self.of_group = group
        """The group it binds into, None for a root Keymap."""
        self.rank = rank
        """Its stack order among the Keymaps at its Scope, Key State and group (``SettingsStore.rank``)."""
        self.entries: dict[KeySequence, _Run | _Place] = {}
        self.includes: list[_Place] = []
        self.hidden: dict[KeySequence, Site] = {}
        self.default: CommandRef[..., Any] | None = None
        self.default_keys: DefaultKeys = "text"
        self.default_offered_by: str | None = None
        self._under: dict[KeySequence, int] = {}
        self._next: dict[KeySequence, dict[KeyChord, None]] = {}  # in the order bound

    @property
    def state(self) -> KeyState | None:
        return self._state

    def bind(self, *items: KeyEntry) -> None:
        check_configuration_write("bind keys")
        self.bind_offered(None, items)

    def bind_offered(self, offered_by: str | None, items: Sequence[KeyEntry]) -> None:
        """``bind``, recording whose ``KeyOffer`` each item came from (``UserApi.bind_keys``)."""
        given: dict[KeySequence, KeyEntry] = {}
        for item in items:
            if not isinstance(item, KeyBind):
                raise TypeError(f"bind takes KeyBinds, not {type(item).__name__}")
            if given.get(item.keys, item) != item:
                raise ValueError(f"{format_keys(item.keys)} is given twice in one bind")
            given[item.keys] = item
            if isinstance(item.target, KeyBindGroup):
                self._check_placing(item.target)
        # Check everything before changing anything.
        new_prefixes = {seq[:i] for seq in given for i in range(1, len(seq))}
        for seq in given:
            for i in range(1, len(seq)):
                p = seq[:i]
                there = self.entries.get(p)
                if isinstance(there, _Place):
                    raise ValueError(f"{format_keys(p)} leads to the {there.group.name} group: bind "
                                     f"{format_keys(seq[i:])} in that group instead of {format_keys(seq)} here")
                if p in given or there is not None:
                    raise ValueError(f"{format_keys(p)} is already bound, so it can't be a prefix")
            if self._under.get(seq, 0) or seq in new_prefixes:
                raise ValueError(f"{format_keys(seq)} is a prefix of a longer binding")
        site = self._registry.site(self.owner)
        for seq, item in given.items():
            replaced = self.entries.get(seq)
            self.hidden.pop(seq, None)
            if replaced is None:
                for i in range(len(seq)):
                    p = seq[:i]
                    self._under[p] = self._under.get(p, 0) + 1
                    self._next.setdefault(p, {})[seq[i]] = None
            if isinstance(item.target, KeyBindGroup):
                place = self.entries[seq] = _Place(seq, item.target, site)
                self._registry.placed(self, place, replaced)
            else:
                self.entries[seq] = _Run(item, site, offered_by)

    def group(self, keys: str | KeyChord | KeySequence, group: KeyBindGroup) -> KeymapImpl:
        check_configuration_write("place a group")
        if not isinstance(group, KeyBindGroup):
            raise TypeError(f"group takes a KeyBindGroup, not {type(group).__name__}")
        self.bind(KeyBind(keys, group))
        return self._registry.keymap(self.owner, self.scope, None, group)

    def include(self, group: KeyBindGroup) -> None:
        check_configuration_write("include a group")
        if not isinstance(group, KeyBindGroup):
            raise TypeError(f"include takes a KeyBindGroup, not {type(group).__name__}")
        if self.of_group is not None:
            raise ValueError(f"a group can't include another: {group.name} in {self.of_group.name}")
        self._check_placing(group)
        if all(p.group != group for p in self.includes):
            self.includes.append(_Place((), group, self._registry.site(self.owner)))

    def _check_placing(self, group: KeyBindGroup) -> None:
        """Whether this Keymap may place ``group``: it is the user's own, and
        ``group`` doesn't lead back to the group this Keymap is for."""
        if self.owner.layer != "user":
            raise PermissionError(f"{self.owner.name} can't place the {group.name} group: only the user's config "
                                  "says where groups are reached from. Offer keys into a group instead (Plugin.keys)")
        if self.of_group is not None and (loop := self._registry.route(group, self.of_group)) is not None:
            raise ValueError("a group can't lead back to itself: "
                             + " → ".join(g.name for g in (self.of_group, *loop)))

    def unbind(self, keys: str | KeySequence) -> None:
        check_configuration_write("unbind keys")
        seq = key_sequence(keys)
        self.hidden.pop(seq, None)
        self._remove(seq)

    def hide(self, *keys: str | KeySequence) -> None:
        check_configuration_write("hide keys")
        seqs = [key_sequence(k) for k in keys]
        for seq in seqs:  # all or none
            if any(seq[:i] in self.entries for i in range(1, len(seq))):
                raise ValueError(f"{format_keys(seq)} is under a binding of this Keymap, so it can't be hidden")
            if seq in self._under:
                raise ValueError(f"{format_keys(seq)} is a prefix of a binding of this Keymap; unbind that first")
        site = self._registry.site(self.owner)
        for seq in seqs:
            self._remove(seq)
            self.hidden[seq] = site

    def _remove(self, seq: KeySequence) -> None:
        if self.entries.pop(seq, None) is None:
            return
        for i in range(len(seq) - 1, -1, -1):
            p = seq[:i]
            self._under[p] -= 1
            if not self._under[p]:
                del self._under[p]
            child = seq[: i + 1]
            if child not in self.entries and child not in self._under:
                self._next[p].pop(seq[i], None)
                if not self._next[p]:
                    del self._next[p]

    def set_default(self, command: NoArgs[Any] | None, *, keys: DefaultKeys = "text") -> None:
        check_configuration_write("set a Keymap default")
        self.set_default_offered(None, command, keys)

    def set_default_offered(self, offered_by: str | None, command: NoArgs[Any] | None,
                            keys: DefaultKeys = "text") -> None:
        if self.of_group is not None:
            raise ValueError(f"a group has no default command ({self.of_group.name})")
        if keys not in ("text", "all"):
            raise ValueError(f"a default takes \"text\" or \"all\" keys, not {keys!r:.40}")
        if keys == "all" and self._state is None:
            raise ValueError("only a Keymap with a Key State can have a default taking every key")
        self.default = None if command is None else bare(command)
        self.default_keys = "text" if command is None else keys
        self.default_offered_by = None if command is None else offered_by

    # --- for the resolver ----------------------------------------------------------

    @property
    def empty(self) -> bool:
        return not (self.entries or self.includes or self.hidden or self.default is not None)

    def is_prefix(self, seq: KeySequence) -> bool:
        return seq in self._under

    def after(self, prefix: KeySequence) -> Mapping[KeyChord, None]:
        """The chords that can follow ``prefix``, in the order they were bound."""
        return self._next.get(prefix, {})

    def bound(self, seq: KeySequence, path: tuple[GroupStep, ...] = ()) -> Bound | None:
        entry = self.entries.get(seq)
        if not isinstance(entry, _Run):
            return None
        call = entry.bind.target
        return bound_to(self._registry.lookup, call.command.name, call.args, owner=self.owner.name, via="keymap",
                        scope=self.scope, state=self._state, site=entry.site, layer=self.owner.layer, path=path,
                        offered_by=entry.offered_by)

    def place_over(self, seq: KeySequence) -> _Place | None:
        """The group placed at ``seq`` or a proper prefix of it, if any: one at
        most, since a Keymap binds nothing under the keys that lead to a group."""
        for i in range(1, len(seq) + 1):
            entry = self.entries.get(seq[:i])
            if entry is not None:
                return entry if isinstance(entry, _Place) else None
        return None

    def places(self) -> Iterator[_Place]:
        """Every group it places, included ones last."""
        yield from (e for e in self.entries.values() if isinstance(e, _Place))
        yield from self.includes

    def step(self, place: _Place, path: tuple[GroupStep, ...]) -> tuple[GroupStep, ...]:
        """``path`` with the step into ``place``, one of this Keymap's."""
        return (*path, GroupStep(place.keys, place.group, self.owner.name, self.scope, self._state,
                                 self.owner.layer, *place.site))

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
        return bound_to(self._registry.lookup, self.default.name, owner=self.owner.name, via="default",
                        scope=self.scope, state=self._state, layer=self.owner.layer,
                        offered_by=self.default_offered_by)

    def info(self) -> KeymapInfo:
        runs = [e for e in self.entries.values() if isinstance(e, _Run)]
        return KeymapInfo(
            self.owner.name, self._state, tuple((e.bind, e.site[0]) for e in runs),
            placed=tuple(KeyBind(e.keys, e.group) for e in self.entries.values() if isinstance(e, _Place)),
            includes=tuple(p.group for p in self.includes),
            default=None if self.default is None else self.default.name, default_keys=self.default_keys,
            hidden=tuple(self.tombstone(seq) for seq in self.hidden), group=self.of_group,
            offered=tuple(e.offered_by for e in runs))


type _MapKey = tuple[ScopeRef, KeyState | None, KeyBindGroup | None]


class KeyRegistry:
    """Implements ``KeyResolver`` and owns every Keymap."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self._maps: dict[_MapKey, list[KeymapImpl]] = {}  # each in stack order
        self._by_owner: dict[tuple[int, ScopeRef, KeyState | None, KeyBindGroup | None], KeymapImpl] = {}
        self._kinds: dict[ScopeRef, set[tuple[KeyState | None, KeyBindGroup | None]]] = {}  # what has Keymaps at each Scope

    def lookup(self, name: str) -> CommandSpec | None:
        return self.core.commands.get(name)

    def site(self, owner: Owner) -> Site:
        return self.core.plugins.config_site(owner)

    def keymap(self, owner: Owner, scope: ScopeRef, state: KeyState | None = None,
               group: KeyBindGroup | None = None) -> KeymapImpl:
        """Get or create ``owner``'s Keymap at ``scope`` for ``state`` or
        ``group``; removed with either."""
        if state is not None and not isinstance(state, KeyState):
            raise TypeError(f"a Key State is a KeyState value, not {type(state).__name__}")
        if group is not None and not isinstance(group, KeyBindGroup):
            raise TypeError(f"a group is a KeyBindGroup, not {type(group).__name__}")
        if state is not None and group is not None:
            raise ValueError("a group's Keymap is stateless: a Key State limits where it is placed")
        key = (id(owner), scope, state, group)
        existing = self._by_owner.get(key)
        if existing is not None and existing.owner is owner:
            return existing
        km = KeymapImpl(self, owner, scope, state, group, self.core.settings.rank(owner))
        map_key = (scope, state, group)
        maps = self._maps.setdefault(map_key, [])
        insort(maps, km, key=lambda m: m.rank)
        self._by_owner[key] = km
        self._kinds.setdefault(scope, set()).add((state, group))

        def release() -> None:
            if km in maps:
                maps.remove(km)
            if not maps and self._maps.get(map_key) is maps:
                del self._maps[map_key]
                kinds = self._kinds.get(scope)
                if kinds is not None:
                    kinds.discard((state, group))
                    if not kinds:
                        del self._kinds[scope]
            if self._by_owner.get(key) is km:
                del self._by_owner[key]

        self.core.scopes.own(owner, scope, release)
        return km

    def placed(self, km: KeymapImpl, place: _Place, replaced: _Run | _Place | None) -> None:
        """Warn when a newly placed group shadows a binding at the same Scope
        and Key State: its own Keymap's at the same keys, or another owner's
        at, under or over them."""
        seq = place.keys
        shadowed = [km.owner.name] if isinstance(replaced, _Run) else []
        for other in self._maps.get((km.scope, km.state, km.of_group), ()):
            if other is km:
                continue
            if any(seq[:i] in other.entries for i in range(1, len(seq) + 1)) or other.is_prefix(seq):
                shadowed.append(other.owner.name)
        if shadowed:
            where = f"{km.of_group.name} group" if km.of_group is not None else (
                f"{km.state.name} state" if km.state is not None else "every state")
            self.core.notifications.notify(
                km.owner, f"{format_keys(seq)} → {place.group.name} ({where}, {km.scope}) shadows keys bound "
                f"by {', '.join(dict.fromkeys(shadowed))}", Level.WARNING)

    def _placements(self) -> dict[KeyBindGroup | None, dict[KeyBindGroup, None]]:
        """The groups each group's Keymaps place, at any Scope; under None,
        the root Keymaps'."""
        out: dict[KeyBindGroup | None, dict[KeyBindGroup, None]] = {}
        for (_, _, group), maps in self._maps.items():
            for km in maps:
                for place in km.places():
                    out.setdefault(group, {})[place.group] = None
        return out

    def route(self, start: KeyBindGroup, end: KeyBindGroup) -> tuple[KeyBindGroup, ...] | None:
        """The groups keys cross from ``start`` to ``end``, both included, if any do."""
        placements = self._placements()
        came: dict[KeyBindGroup, KeyBindGroup | None] = {start: None}
        todo = [start]
        while todo:
            group = todo.pop()
            if group == end:
                route = [group]
                while (before := came[route[-1]]) is not None:
                    route.append(before)
                return tuple(reversed(route))
            for placed in placements.get(group, ()):
                if placed not in came:
                    came[placed] = group
                    todo.append(placed)
        return None

    # --- the stack ------------------------------------------------------------------

    def _positions(self, path: ScopePath, state: KeyState | None, group: KeyBindGroup | None) -> Iterator[list[KeymapImpl]]:
        """The Keymaps of each stack position in rank (``KeyResolver``):
        Scope by Scope, innermost first, then Layer by Layer, highest first;
        within a Layer, the Keymaps for ``state``, then the stateless ones,
        each a group of their own. A group's Keymaps are all stateless."""
        states = (state, None) if state is not None and group is None else (None,)
        for ref in path:
            maps = [km for st in states for km in self._maps.get((ref, st, group), ())]
            if not maps:
                continue
            maps.sort(key=lambda km: km.rank[0])  # stable: keeps state before stateless, then rank
            for _, ranked in groupby(maps, key=lambda km: (km.rank[0], km.state is None)):
                yield list(ranked)

    def _find(self, seq: KeySequence, path: ScopePath, state: KeyState | None, group: KeyBindGroup | None,
              steps: tuple[GroupStep, ...], trace: bool) -> _Found:
        """What decides ``seq`` among the root Keymaps (``group`` None)
        or one group's, crossing into those they place; None for nothing (Unbound)."""
        for maps in self._positions(path, state, group):
            hidden_at = len(maps)  # a tombstone stops the Keymaps ranked after it, defaults included
            for i, km in enumerate(maps):
                bound = km.bound(seq, steps)
                if bound is not None:
                    return bound
                over = km.place_over(seq)
                if over is not None and over.keys == seq:
                    return _AtGroup(over.group)
                if km.is_prefix(seq):
                    return Prefix()
                if km.hides(seq):
                    hidden_at = i
                    break
                if over is not None:
                    found = self._cross(km, over, seq[len(over.keys):], path, steps, trace)
                    if found is not None:
                        return found
                for inc in km.includes:
                    found = self._cross(km, inc, seq, path, steps, trace)
                    if found is not None:
                        return found
            if len(seq) == 1:
                for km in maps[:hidden_at]:
                    if km.takes(seq[0]) and (d := km.default_bound()) is not None:
                        return d
            if hidden_at < len(maps):
                return None
        return None

    def _cross(self, km: KeymapImpl, place: _Place, rest: KeySequence, path: ScopePath,
               steps: tuple[GroupStep, ...], trace: bool) -> _Found:
        if not trace:
            return self._find(rest, path, None, place.group, km.step(place, steps), False)
        with self.core.tracer.span("key.group", owner="core", **{"kelpye.key.group": place.group.name}):
            return self._find(rest, path, None, place.group, km.step(place, steps), True)

    def resolve(self, seq: KeySequence, at: At, state: KeyState | None = None) -> KeyResolution:
        found = self._find(tuple(seq), path_of_at(at), state, None, (), True)
        if isinstance(found, Bound):
            return found
        return Unbound() if found is None else Prefix()

    def default(self, at: At, state: KeyState | None = None) -> Bound | None:
        for maps in self._positions(path_of_at(at), state, None):
            for km in maps:
                d = km.default_bound()
                if d is not None:
                    return d
        return None

    def _candidates(self, seq: KeySequence, path: ScopePath, state: KeyState | None, group: KeyBindGroup | None,
                    out: dict[KeyChord, None]) -> None:
        """Every chord some Keymap reached from ``seq`` could take next, in
        stack order; ``resolve`` decides which of them stand."""
        for maps in self._positions(path, state, group):
            for km in maps:
                out.update(km.after(seq))
                over = km.place_over(seq)
                if over is not None:
                    self._candidates(seq[len(over.keys):], path, None, over.group, out)
                for inc in km.includes:
                    self._candidates(seq, path, None, inc.group, out)

    def describe(self, prefix: KeySequence, at: At, state: KeyState | None = None) -> Sequence[KeyChoice]:
        prefix = tuple(prefix)
        path = path_of_at(at)
        if len(prefix) >= MAX_SEQUENCE:  # nothing longer can be typed
            return ()
        if prefix and not isinstance(self._find(prefix, path, state, None, (), False), (Prefix, _AtGroup)):
            return ()
        available: dict[str, bool] = {}

        def can(command: str) -> bool:  # Commands.unavailable, once per command
            if command not in available:
                available[command] = self.core.commands.available(command, at)
            return available[command]

        def under(seq: KeySequence) -> int:
            """The available bindings that stand under ``seq``, as far as keys can be typed."""
            if len(seq) >= MAX_SEQUENCE:
                return 0
            nexts: dict[KeyChord, None] = {}
            self._candidates(seq, path, state, None, nexts)
            n = 0
            for chord in nexts:
                found = self._find((*seq, chord), path, state, None, (), False)
                if isinstance(found, Bound):
                    if found.via != "default" and can(found.command):
                        n += 1
                elif found is not None:
                    n += under((*seq, chord))
            return n

        chords: dict[KeyChord, None] = {}
        self._candidates(prefix, path, state, None, chords)
        out: list[KeyChoice] = []
        for chord in chords:
            seq = (*prefix, chord)
            found = self._find(seq, path, state, None, (), False)
            if isinstance(found, Bound):
                if found.via != "default" and can(found.command):  # a default isn't a key to list
                    out.append(KeyChoice(chord, found))
            elif found is not None and (n := under(seq)):
                out.append(KeyChoice(chord, None, n, found.group if isinstance(found, _AtGroup) else None))
        return tuple(out)

    def where_is(self, command: str | CommandRef[..., Any], at: At, state: KeyState | None = None) -> Sequence[KeySequence]:
        name = command if isinstance(command, str) else command.name
        path = path_of_at(at)
        found: dict[KeySequence, None] = {}
        walked: set[tuple[KeyBindGroup | None, KeySequence]] = set()

        def walk(prefix: KeySequence, st: KeyState | None, group: KeyBindGroup | None) -> None:
            if (group, prefix) in walked:
                return
            walked.add((group, prefix))
            for maps in self._positions(path, st, group):
                for km in maps:
                    for seq, entry in km.entries.items():
                        keys = (*prefix, *seq)
                        if len(keys) > MAX_SEQUENCE:
                            continue
                        if isinstance(entry, _Place):
                            walk(keys, None, entry.group)
                        elif entry.bind.target.command.name == name:
                            found[keys] = None
                    for inc in km.includes:
                        walk(prefix, None, inc.group)

        walk((), state, None)
        out: list[KeySequence] = []
        for seq in found:
            r = self._find(seq, path, state, None, (), False)
            if isinstance(r, Bound) and r.command == name and all(
                    isinstance(self._find(seq[:i], path, state, None, (), False), (Prefix, _AtGroup))
                    for i in range(1, len(seq))):
                out.append(seq)
        return out

    def keymaps(self, scope: ScopeRef | BufferType) -> Sequence[KeymapInfo]:
        ref = scope.scope if isinstance(scope, BufferType) else scope

        def order(kind: tuple[KeyState | None, KeyBindGroup | None]) -> tuple[int, str]:
            state, group = kind
            if group is not None:
                return (2, group.name)
            return (0, "") if state is None else (1, state.name)

        return [km.info() for kind in sorted(self._kinds.get(ref, ()), key=order)
                for km in self._maps.get((ref, *kind), ()) if not km.empty]

    def bindings(self, seq: KeySequence, at: At, state: KeyState | None = None) -> Sequence[Bound | Hidden]:
        seq = tuple(seq)
        path = path_of_at(at)
        out: list[Bound | Hidden] = []

        def collect(rest: KeySequence, st: KeyState | None, group: KeyBindGroup | None,
                    steps: tuple[GroupStep, ...]) -> None:
            for maps in self._positions(path, st, group):
                for km in maps:
                    if (b := km.bound(rest, steps)) is not None:
                        out.append(b)
                    out.extend(km.hides(rest))
                    over = km.place_over(rest)
                    if over is not None and len(over.keys) < len(rest):
                        collect(rest[len(over.keys):], None, over.group, km.step(over, steps))
                    for inc in km.includes:
                        collect(rest, None, inc.group, km.step(inc, steps))

        collect(seq, state, None, ())
        return out

    def binds(self, command: str | CommandRef[..., Any]) -> Sequence[BindSite]:
        name = command if isinstance(command, str) else command.name
        return [BindSite(seq, km.owner.name, km.scope, km.state, km.of_group, e.offered_by, *e.site)
                for maps in self._maps.values() for km in maps for seq, e in km.entries.items()
                if isinstance(e, _Run) and e.bind.target.command.name == name]

    def unregistered(self) -> list[str]:
        """A line for each binding whose Command no enabled Plugin provides."""
        out = []
        for maps in self._maps.values():
            for km in maps:
                for seq, e in km.entries.items():
                    if isinstance(e, _Run) and self.core.commands.find(command := e.bind.target.command) is None:
                        at = f" ({e.site[0]}:{e.site[1]})" if e.site[0] else ""
                        out.append(f"{format_keys(seq)}{at} runs {command.name}, which no enabled Plugin provides, "
                                   f"declared at {command.defined_at}")
        return out

    def unplaced(self) -> list[KeyBindGroup]:
        """Groups something binds into that no root Keymap leads to, by name:
        their keys can't be typed."""
        bound = {km.of_group for maps in self._maps.values() for km in maps if km.of_group is not None and km.entries}
        placements = self._placements()
        reached: set[KeyBindGroup] = set()
        todo = list(placements.get(None, ()))
        while todo:
            group = todo.pop()
            if group not in reached:
                reached.add(group)
                todo.extend(placements.get(group, ()))
        return sorted(bound - reached, key=lambda g: g.name)
