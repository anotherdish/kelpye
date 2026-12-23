"""Keymaps and key resolution: the stack by Scope, Layer and Key State,
each Keymap with a prefix index so ``resolve`` never scans every binding.
Keymaps are stored per (Scope, Key State, Keyspace): a Keyspace's are
stateless, and the root ones (Keyspace None) are what lookups start from.
The Keymaps at one such key are kept in stack order (Layer, then rank:
``SettingsStore.rank``), fixed when a Keymap is made: an owner's Layer and
Plugin rank never change while the owner lives.

A ``KeyMount`` is resolved when a key is pressed, never copied: the
Keyspace's Keymaps are looked up along the same Scope path, so a binding
added to a Keyspace later, or at a narrower Scope, applies under every
mount of it.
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
    Hidden,
    KeyBind,
    KeyChoice,
    KeyChord,
    KeyEntry,
    KeymapInfo,
    KeyMount,
    KeyResolution,
    KeySequence,
    Keyspace,
    KeyState,
    MountStep,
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
             layer: Layer | None = None, path: tuple[MountStep, ...] = (), offered_by: str | None = None) -> Bound:
    """A ``Bound`` for ``command``, with the label and the first doc line of
    the command registered under that name now."""
    spec = lookup(command)
    label, doc = (spec.label, spec.doc.partition("\n")[0][:MAX_ARG_TEXT]) if spec is not None else (None, "")
    return Bound(command, args, label, doc, owner, scope, state, via, site[0], layer, site[1], path, offered_by)


@dataclass(frozen=True, slots=True)
class _Entry:
    """A binding or mount as stored, with where config code bound it and
    whose ``KeyOffer`` it came from."""

    item: KeyEntry
    site: Site
    offered_by: str | None = None


@dataclass(frozen=True, slots=True)
class _AtMount:
    """The sequence is exactly a mount's keys: a Prefix, named by the mount."""

    mount: KeyMount


type _Found = Bound | _AtMount | Prefix | None
"""What one lookup found: None when nothing decided (Unbound so far)."""


class KeymapImpl:
    """Implements ``Keymap``: one owner's bindings at one Scope, for one Key
    State or one Keyspace.

    ``_under[p]`` counts the bindings and mounts under each proper prefix
    ``p`` (``()`` included) and ``_next[p]`` holds the chords that follow
    it, both kept up to date by bind and unbind. A mount counts like a
    binding at its keys. Includes (``KeyMount`` with ``()`` keys) are kept
    apart, in bind order. Tombstones (``hide``) are in ``hidden``.
    """

    def __init__(self, registry: KeyRegistry, owner: Owner, scope: ScopeRef, state: KeyState | None,
                 keyspace: Keyspace | None, rank: tuple[int, ...]) -> None:
        self._registry = registry
        self.owner = owner
        self.scope = scope
        self._state = state
        self._keyspace = keyspace
        self.rank = rank
        """Its stack order among the Keymaps at its Scope, Key State and Keyspace (``SettingsStore.rank``)."""
        self.entries: dict[KeySequence, _Entry] = {}
        self.includes: list[_Entry] = []
        self.hidden: dict[KeySequence, Site] = {}
        self.default: CommandRef[..., Any] | None = None
        self.default_keys: DefaultKeys = "text"
        self.default_offered_by: str | None = None
        self._under: dict[KeySequence, int] = {}
        self._next: dict[KeySequence, dict[KeyChord, None]] = {}  # in the order bound

    @property
    def state(self) -> KeyState | None:
        return self._state

    @property
    def keyspace(self) -> Keyspace | None:
        return self._keyspace

    def bind(self, *items: KeyEntry) -> None:
        check_configuration_write("bind keys")
        self.bind_offered(None, items)

    def bind_offered(self, offered_by: str | None, items: Sequence[KeyEntry]) -> None:
        """``bind``, recording whose ``KeyOffer`` each item came from (``UserApi.bind_keys``)."""
        given: dict[KeySequence, KeyEntry] = {}
        includes: list[KeyMount] = []
        for item in items:
            if isinstance(item, KeyMount) and not item.keys:
                if self._keyspace is not None:
                    raise ValueError(f"a Keyspace can't include another: {item.keyspace.name} in {self._keyspace.name}")
                includes.append(item)
            elif isinstance(item, (KeyBind, KeyMount)):
                if given.get(item.keys, item) != item:
                    raise ValueError(f"{format_keys(item.keys)} is given twice in one bind")
                given[item.keys] = item
            else:
                raise TypeError(f"bind takes KeyBind and KeyMount, not {type(item).__name__}")
        # Check everything before changing anything.
        new_prefixes = {seq[:i] for seq in given for i in range(1, len(seq))}
        for seq in given:
            for i in range(1, len(seq)):
                p = seq[:i]
                if p in given or p in self.entries:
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
            self.entries[seq] = _Entry(item, site, offered_by)
            if isinstance(item, KeyMount):
                self._registry.mounted(self, item, replaced.item if replaced is not None else None)
        for mount in includes:
            if all(e.item != mount for e in self.includes):
                self.includes.append(_Entry(mount, site, offered_by))

    def unbind(self, keys: str | KeySequence) -> None:
        check_configuration_write("unbind keys")
        if keys == ():
            self.includes.clear()
            return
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
        if self._keyspace is not None:
            raise ValueError(f"the {self._keyspace.name} Keyspace has no default")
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

    def bound(self, seq: KeySequence, path: tuple[MountStep, ...] = ()) -> Bound | None:
        entry = self.entries.get(seq)
        if entry is None or not isinstance(entry.item, KeyBind):
            return None
        kb = entry.item
        return bound_to(self._registry.lookup, kb.command.name, kb.args, owner=self.owner.name, via="keymap",
                        scope=self.scope, state=self._state, site=entry.site, layer=self.owner.layer, path=path,
                        offered_by=entry.offered_by)

    def mount_at(self, seq: KeySequence) -> KeyMount | None:
        entry = self.entries.get(seq)
        return entry.item if entry is not None and isinstance(entry.item, KeyMount) else None

    def mount_over(self, seq: KeySequence) -> _Entry | None:
        """The mount at ``seq`` or a proper prefix of it, if any: one at most,
        since nothing is bound under a mount in the same Keymap."""
        for i in range(1, len(seq) + 1):
            entry = self.entries.get(seq[:i])
            if entry is not None:
                return entry if isinstance(entry.item, KeyMount) else None
        return None

    def mounts(self) -> Iterator[_Entry]:
        """Every mount, includes last."""
        yield from (e for e in self.entries.values() if isinstance(e.item, KeyMount))
        yield from self.includes

    def step(self, entry: _Entry, path: tuple[MountStep, ...]) -> tuple[MountStep, ...]:
        """``path`` with the step through ``entry``, one of this Keymap's mounts."""
        mount = entry.item
        assert isinstance(mount, KeyMount)
        return (*path, MountStep(mount.keys, mount.keyspace, self.owner.name, self.scope, self._state,
                                 self.owner.layer, *entry.site))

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
        binds = [(e.item, e) for e in self.entries.values() if isinstance(e.item, KeyBind)]
        return KeymapInfo(self.owner.name, self._state, tuple((kb, e.site[0]) for kb, e in binds),
                          tuple(e.item for e in self.mounts() if isinstance(e.item, KeyMount)),
                          None if self.default is None else self.default.name,
                          self.default_keys, tuple(self.tombstone(seq) for seq in self.hidden), self._keyspace,
                          tuple(e.offered_by for _, e in binds))


type _MapKey = tuple[ScopeRef, KeyState | None, Keyspace | None]


class KeyRegistry:
    """Implements ``KeyResolver`` and owns every Keymap."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self._maps: dict[_MapKey, list[KeymapImpl]] = {}  # each in stack order
        self._by_owner: dict[tuple[int, ScopeRef, KeyState | None, Keyspace | None], KeymapImpl] = {}
        self._kinds: dict[ScopeRef, set[tuple[KeyState | None, Keyspace | None]]] = {}  # what has Keymaps at each Scope

    def lookup(self, name: str) -> CommandSpec | None:
        return self.core.commands.get(name)

    def site(self, owner: Owner) -> Site:
        return self.core.plugins.config_site(owner)

    def keymap(self, owner: Owner, scope: ScopeRef, state: KeyState | None = None,
               keyspace: Keyspace | None = None) -> KeymapImpl:
        """Get or create ``owner``'s Keymap at ``scope`` for ``state`` or
        ``keyspace``; removed with either."""
        if state is not None and not isinstance(state, KeyState):
            raise TypeError(f"a Key State is a KeyState value, not {type(state).__name__}")
        if keyspace is not None and not isinstance(keyspace, Keyspace):
            raise TypeError(f"a Keyspace is a Keyspace value, not {type(keyspace).__name__}")
        if state is not None and keyspace is not None:
            raise ValueError("a Keyspace's Keymap is stateless: the Key State belongs to its mount")
        key = (id(owner), scope, state, keyspace)
        existing = self._by_owner.get(key)
        if existing is not None and existing.owner is owner:
            return existing
        km = KeymapImpl(self, owner, scope, state, keyspace, self.core.settings.rank(owner))
        map_key = (scope, state, keyspace)
        maps = self._maps.setdefault(map_key, [])
        insort(maps, km, key=lambda m: m.rank)
        self._by_owner[key] = km
        self._kinds.setdefault(scope, set()).add((state, keyspace))

        def release() -> None:
            if km in maps:
                maps.remove(km)
            if not maps and self._maps.get(map_key) is maps:
                del self._maps[map_key]
                kinds = self._kinds.get(scope)
                if kinds is not None:
                    kinds.discard((state, keyspace))
                    if not kinds:
                        del self._kinds[scope]
            if self._by_owner.get(key) is km:
                del self._by_owner[key]

        self.core.scopes.own(owner, scope, release)
        return km

    def mounted(self, km: KeymapImpl, mount: KeyMount, replaced: KeyEntry | None) -> None:
        """Warn when a new mount shadows a binding at the same Scope and Key
        State: its own Keymap's at the mount's keys, or another owner's at,
        under or over them."""
        seq = mount.keys
        shadowed = [km.owner.name] if isinstance(replaced, KeyBind) else []
        for other in self._maps.get((km.scope, km.state, km.keyspace), ()):
            if other is km:
                continue
            if any(seq[:i] in other.entries for i in range(1, len(seq) + 1)) or other.is_prefix(seq):
                shadowed.append(other.owner.name)
        if shadowed:
            where = f"{km.keyspace.name} Keyspace" if km.keyspace is not None else (
                f"{km.state.name} state" if km.state is not None else "every state")
            self.core.notifications.notify(
                km.owner, f"{format_keys(seq)} → {mount.keyspace.name} ({where}, {km.scope}) shadows keys bound "
                f"by {', '.join(dict.fromkeys(shadowed))}", Level.WARNING)

    # --- the stack ------------------------------------------------------------------

    def _positions(self, path: ScopePath, state: KeyState | None, keyspace: Keyspace | None) -> Iterator[list[KeymapImpl]]:
        """The Keymaps of each stack position in rank (``KeyResolver``):
        Scope by Scope, innermost first, then Layer by Layer, highest first;
        within a Layer, the Keymaps for ``state``, then the stateless ones,
        each a group of their own. A Keyspace's Keymaps are all stateless."""
        states = (state, None) if state is not None and keyspace is None else (None,)
        for ref in path:
            maps = [km for st in states for km in self._maps.get((ref, st, keyspace), ())]
            if not maps:
                continue
            maps.sort(key=lambda km: km.rank[0])  # stable: keeps state before stateless, then rank
            for _, group in groupby(maps, key=lambda km: (km.rank[0], km.state is None)):
                yield list(group)

    def _find(self, seq: KeySequence, path: ScopePath, state: KeyState | None, keyspace: Keyspace | None,
              steps: tuple[MountStep, ...], trace: bool) -> _Found:
        """What decides ``seq`` among the root Keymaps (``keyspace`` None)
        or one Keyspace's, crossing mounts; None for nothing (Unbound)."""
        for maps in self._positions(path, state, keyspace):
            hidden_at = len(maps)  # a tombstone stops the Keymaps ranked after it, defaults included
            for i, km in enumerate(maps):
                bound = km.bound(seq, steps)
                if bound is not None:
                    return bound
                mount = km.mount_at(seq)
                if mount is not None:
                    return _AtMount(mount)
                if km.is_prefix(seq):
                    return Prefix()
                if km.hides(seq):
                    hidden_at = i
                    break
                over = km.mount_over(seq)
                if over is not None:
                    found = self._cross(km, over, seq[len(over.item.keys):], path, steps, trace)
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

    def _cross(self, km: KeymapImpl, entry: _Entry, rest: KeySequence, path: ScopePath,
               steps: tuple[MountStep, ...], trace: bool) -> _Found:
        mount = entry.item
        assert isinstance(mount, KeyMount)
        if not trace:
            return self._find(rest, path, None, mount.keyspace, km.step(entry, steps), False)
        with self.core.tracer.span("key.mount", owner="core", **{"kelpye.key.keyspace": mount.keyspace.name}):
            return self._find(rest, path, None, mount.keyspace, km.step(entry, steps), True)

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

    def _candidates(self, seq: KeySequence, path: ScopePath, state: KeyState | None, keyspace: Keyspace | None,
                    out: dict[KeyChord, None]) -> None:
        """Every chord some Keymap reached from ``seq`` could take next, in
        stack order; ``resolve`` decides which of them stand."""
        for maps in self._positions(path, state, keyspace):
            for km in maps:
                out.update(km.after(seq))
                over = km.mount_over(seq)
                if over is not None:
                    mount = over.item
                    assert isinstance(mount, KeyMount)
                    self._candidates(seq[len(mount.keys):], path, None, mount.keyspace, out)
                for inc in km.includes:
                    assert isinstance(inc.item, KeyMount)
                    self._candidates(seq, path, None, inc.item.keyspace, out)

    def describe(self, prefix: KeySequence, at: At, state: KeyState | None = None) -> Sequence[KeyChoice]:
        prefix = tuple(prefix)
        path = path_of_at(at)
        if prefix and not isinstance(self._find(prefix, path, state, None, (), False), (Prefix, _AtMount)):
            return ()
        available: dict[str, bool] = {}

        def can(command: str) -> bool:  # Commands.unavailable, once per command
            if command not in available:
                available[command] = self.core.commands.available(command, at)
            return available[command]

        def under(seq: KeySequence) -> int:
            """The available bindings that stand under ``seq``."""
            nexts: dict[KeyChord, None] = {}
            self._candidates(seq, path, state, None, nexts)
            n = 0
            for chord in nexts:
                found = self._find((*seq, chord), path, state, None, (), False)
                if isinstance(found, Bound):
                    if found.via != "default" and can(found.command):
                        n += 1
                elif found is not None and len(seq) + 1 < MAX_SEQUENCE:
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
                mount = found.mount if isinstance(found, _AtMount) else None
                out.append(KeyChoice(chord, None, n, mount.label or mount.keyspace.label, mount.keyspace)
                           if mount is not None else KeyChoice(chord, None, n))
        return tuple(out)

    def where_is(self, command: str | CommandRef[..., Any], at: At, state: KeyState | None = None) -> Sequence[KeySequence]:
        name = command if isinstance(command, str) else command.name
        path = path_of_at(at)
        found: dict[KeySequence, None] = {}
        walked: set[tuple[Keyspace | None, KeySequence]] = set()

        def walk(prefix: KeySequence, st: KeyState | None, keyspace: Keyspace | None) -> None:
            if (keyspace, prefix) in walked:
                return
            walked.add((keyspace, prefix))
            for maps in self._positions(path, st, keyspace):
                for km in maps:
                    for seq, entry in km.entries.items():
                        keys = (*prefix, *seq)
                        if isinstance(entry.item, KeyBind):
                            if entry.item.command.name == name:
                                found[keys] = None
                        elif len(keys) < MAX_SEQUENCE:
                            walk(keys, None, entry.item.keyspace)
                    for inc in km.includes:
                        assert isinstance(inc.item, KeyMount)
                        walk(prefix, None, inc.item.keyspace)

        walk((), state, None)
        out: list[KeySequence] = []
        for seq in found:
            r = self._find(seq, path, state, None, (), False)
            if isinstance(r, Bound) and r.command == name and all(
                    isinstance(self._find(seq[:i], path, state, None, (), False), (Prefix, _AtMount))
                    for i in range(1, len(seq))):
                out.append(seq)
        return out

    def keymaps(self, scope: ScopeRef | BufferType) -> Sequence[KeymapInfo]:
        ref = scope.scope if isinstance(scope, BufferType) else scope

        def order(kind: tuple[KeyState | None, Keyspace | None]) -> tuple[int, str]:
            state, keyspace = kind
            if keyspace is not None:
                return (2, keyspace.name)
            return (0, "") if state is None else (1, state.name)

        return [km.info() for kind in sorted(self._kinds.get(ref, ()), key=order)
                for km in self._maps.get((ref, *kind), ()) if not km.empty]

    def bindings(self, seq: KeySequence, at: At, state: KeyState | None = None) -> Sequence[Bound | Hidden]:
        seq = tuple(seq)
        path = path_of_at(at)
        out: list[Bound | Hidden] = []

        def collect(rest: KeySequence, st: KeyState | None, keyspace: Keyspace | None,
                    steps: tuple[MountStep, ...]) -> None:
            for maps in self._positions(path, st, keyspace):
                for km in maps:
                    if (b := km.bound(rest, steps)) is not None:
                        out.append(b)
                    out.extend(km.hides(rest))
                    over = km.mount_over(rest)
                    if over is not None and len(over.item.keys) < len(rest):
                        assert isinstance(over.item, KeyMount)
                        collect(rest[len(over.item.keys):], None, over.item.keyspace, km.step(over, steps))
                    for inc in km.includes:
                        assert isinstance(inc.item, KeyMount)
                        collect(rest, None, inc.item.keyspace, km.step(inc, steps))

        collect(seq, state, None, ())
        return out

    def binds(self, command: str | CommandRef[..., Any]) -> Sequence[BindSite]:
        name = command if isinstance(command, str) else command.name
        return [BindSite(seq, km.owner.name, km.scope, km.state, km.keyspace, e.offered_by, *e.site)
                for maps in self._maps.values() for km in maps for seq, e in km.entries.items()
                if isinstance(e.item, KeyBind) and e.item.command.name == name]

    def unregistered(self) -> list[str]:
        """A line for each binding whose Command no enabled Plugin provides."""
        out = []
        for maps in self._maps.values():
            for km in maps:
                for seq, e in km.entries.items():
                    kb = e.item
                    if isinstance(kb, KeyBind) and self.core.commands.find(kb.command) is None:
                        at = f" ({e.site[0]}:{e.site[1]})" if e.site[0] else ""
                        out.append(f"{format_keys(seq)}{at} runs {kb.command.name}, which no enabled Plugin provides, "
                                   f"declared at {kb.command.defined_at}")
        return out

    def unplaced(self) -> list[Keyspace]:
        """Keyspaces something binds into that no mount reaches from a root
        Keymap, by name: their keys can't be typed."""
        bound: set[Keyspace] = set()
        mounts: dict[Keyspace | None, set[Keyspace]] = {}
        for (_, _, keyspace), maps in self._maps.items():
            for km in maps:
                if keyspace is not None and km.entries:
                    bound.add(keyspace)
                for e in km.mounts():
                    assert isinstance(e.item, KeyMount)
                    mounts.setdefault(keyspace, set()).add(e.item.keyspace)
        reached: set[Keyspace] = set()
        todo = list(mounts.get(None, ()))
        while todo:
            ks = todo.pop()
            if ks not in reached:
                reached.add(ks)
                todo.extend(mounts.get(ks, ()))
        return sorted(bound - reached, key=lambda ks: ks.name)
