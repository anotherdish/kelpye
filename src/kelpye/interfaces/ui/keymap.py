"""Keys, Keymaps and per-Client keyboard input (CONTEXT.md).

``parse_keys`` and ``format_keys`` are shared value behaviour, implemented in
this module.

One path for every input. Each Client has one ordered input queue; keys,
mouse keys and committed text all go through its ``Keyboard``, in this order:

0. Pass-through: a mouse press in the passing View is the Embed's; an escape
   chord (C-g always among them) ends it; other keys are dropped.
1. C-g, which can't be bound: it clears Pending input and ends the newest
   Transient Keymap; failing that, it cancels the active prompt; failing
   that, the newest command run from input.
2. A mouse key: Transient Keymaps' explicit bindings, then the Scope chain
   of the View it targets (``MouseTarget.view``): the View under the pointer, or for a drag or release the View its
   button's press hit. A mouse-1 press has already focused that View if it
   is focusable (``ui.focusable``). Mouse keys never join a pending
   sequence, and an unbound one does nothing.
3. Keys from a different actor than the pending keys' clear them first.
4. Transient Keymaps, newest first, when no keys are pending.
5. Committed text of more than one code point goes to Keymap defaults.
   Text of one code point is handled exactly like the key that types it.
6. The Scope chain of the active View (``KeyResolver``);
   an unbound key falls back through ``KEY_FALLBACKS``. Unbound
   ``core_settings.PREFIX_HELP_KEY`` (C-h) after a prefix runs
   ``core_defaults.SHOW_KEYS`` for that prefix; any other unbound key is
   reported. A Keymap whose default takes every key
   (``set_default(..., keys="all")``) decides every chord, so nothing at a
   later stack position is reached: how a terminal sends keys to its program.

A command started from input runs as its own task with the input's actor as
its source, takes the Pending Arguments for its View, and the queue waits
until it finishes or waits for the user before the next input.

Conventional Pending Argument names, not enforced: ``count: int`` (vim
counts and C-u share it), ``register: str`` and ``universal: int`` (the
number of C-u presses, absent when digits were typed).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import IntFlag, StrEnum
from typing import TYPE_CHECKING, Any, Literal, Protocol, overload

from kelpye.interfaces.config.scope import GLOBAL, At, Layer, Scope, ScopePath
from kelpye.interfaces.runtime.declaration import CommandCall, CommandRef, NoArgs, Runnable, as_call
from kelpye.interfaces.ui.view import ViewId

if TYPE_CHECKING:
    from kelpye.interfaces.ui.embed import EmbedInstance
    from kelpye.interfaces.ui.view_type import ViewType


_NAMED_KEY = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_MOUSE_KEY = re.compile(r"(double-|triple-)?mouse-[0-9]+|mouse-[0-9]+-(release|drag)|wheel-(up|down|left|right)")

MAX_KEY_NAME = 32
"""Characters in a named key."""
MAX_KEY_TEXT = 16
"""Code points in ``Key.text``."""
MAX_SEQUENCE = 8
"""Chords in a binding or in pending keys."""
MAX_TRANSIENT_DEPTH = 16
"""Transient Keymaps active on one Client at once."""
MAX_GROUP_NAME = 32
"""Characters in a Key Bind Group's name."""
MAX_PENDING_ARGS = 16
"""Pending Arguments held at once."""
MAX_ARG_TEXT = 256
"""Characters in a ``str`` ArgValue."""
MAX_BINDING_ARGS = 8
"""Fixed arguments one binding carries."""
MAX_FEED = 1024
"""Keys per ``Keyboard.feed`` call."""
MAX_LABEL = 32
"""Characters in any label: a command's, a ``KeyBindGroup``'s or a Transient Keymap's."""

type ArgValue = str | int | bool
"""A binding argument or Pending Argument: scalars only."""

type EndReason = Literal["ended", "other-key", "used", "quit", "focus", "owner-gone", "client-gone"]
"""Why a Transient Keymap ended: ``end()``, a key it didn't handle, its one
use, C-g, a focus change, its owner going away, or its Client detaching."""

_ARG_NAME = re.compile(r"[a-z][a-z0-9_]*")


class Mod(IntFlag):
    NONE = 0
    SHIFT = 1
    CTRL = 2
    META = 4  # Alt and Meta are the same thing, as in Emacs
    SUPER = 8
    HYPER = 16


@dataclass(frozen=True, slots=True)
class KeyChord:
    """``key`` is one character (e.g. ``"x"``, ``"X"``) or a named key
    (e.g. ``"tab"``, ``"return"``, ``"f5"``, ``"left"``).

    For characters, SHIFT is folded into ``key`` ("X", not shift+x), so
    SHIFT appears only with named keys. ``C-i`` and ``tab`` are distinct
    chords.

    Raises ValueError for an empty key, a control character, SHIFT with a
    single-character key, or a named key that isn't
    ``[a-z0-9]+(-[a-z0-9]+)*`` or is longer than ``MAX_KEY_NAME``.

    Mouse input uses the same type, so it is bound in Keymaps like any key.
    The mouse keys, for buttons 1 (left), 2 (middle) and 3 (right), are:

    - ``"mouse-1"``: button pressed
    - ``"double-mouse-1"``, ``"triple-mouse-1"``: the second and third
      press of a double or triple click (``Mouse.clicks``)
    - ``"mouse-1-drag"``: pointer moved to another cell with the button held
    - ``"mouse-1-release"``: button released
    - ``"wheel-up"``, ``"wheel-down"``, ``"wheel-left"``, ``"wheel-right"``
    """

    key: str
    mods: Mod = Mod.NONE

    def __post_init__(self) -> None:
        key = self.key
        if len(key) == 1:
            if unicodedata.category(key) == "Cc":
                raise ValueError(f"control character as key: {key!r}")
            if self.mods & Mod.SHIFT:
                raise ValueError(f"SHIFT is folded into character keys: {key!r}")
        elif len(key) > MAX_KEY_NAME or not _NAMED_KEY.fullmatch(key):
            raise ValueError(f"invalid key name: {key[:MAX_KEY_NAME + 1]!r}")

    @property
    def printable(self) -> bool:
        """True for a single character with no modifiers."""
        return len(self.key) == 1 and self.mods == Mod.NONE

    @property
    def is_mouse(self) -> bool:
        """A mouse button or wheel key (``mouse-N``, ``double-mouse-N``,
        ``triple-mouse-N``, ``mouse-N-release``, ``mouse-N-drag``, ``wheel-*``)."""
        return _MOUSE_KEY.fullmatch(self.key) is not None


C_G = KeyChord("g", Mod.CTRL)
"""Keyboard quit. Reserved: it can't be bound, so it always works."""


def check_text(text: str, limit: int) -> None:
    """Raises ValueError for empty text, a control character, or more than ``limit`` code points."""
    if not isinstance(text, str) or not text:
        raise ValueError("empty text")
    if len(text) > limit:
        raise ValueError(f"text longer than {limit} code points")
    if any(unicodedata.category(ch) in ("Cc", "Cs") for ch in text):
        raise ValueError("control character in text")


@dataclass(frozen=True, slots=True)
class Key:
    """One key press from a Client. ``text`` is what the key produces, if
    anything: at most ``MAX_KEY_TEXT`` code points, no control characters
    (ValueError otherwise).
    """

    chord: KeyChord
    text: str | None = None

    def __post_init__(self) -> None:
        if self.text is not None:
            check_text(self.text, MAX_KEY_TEXT)


type KeySequence = tuple[KeyChord, ...]


def parse_keys(spec: str) -> KeySequence:
    """Parse Emacs key notation such as ``"C-x C-f"``, ``"M-<f5>"``, ``"C-M-%"`` or ``"s-<return>"``.

    Chords are separated by whitespace. Prefixes are C-, M-, S-, s- (super)
    and H-, in any order but not repeated. ``S-`` applies only to named keys
    (write ``X``, not ``S-x``). Named keys go in ``<...>``, including mouse
    keys such as ``"<mouse-1>"`` or ``"C-<wheel-up>"``. Aliases: ``TAB`` →
    ``tab``, ``RET`` → ``return``, ``ESC`` → ``escape``, ``DEL`` →
    ``backspace``, ``SPC`` → ``" "``.

    Raises ValueError for invalid notation, including an empty spec,
    modifiers inside ``<...>`` (``<C-tab>``), upper-case names (``<F5>``)
    and a bare named key (``C-tab``).
    """
    seq = tuple(_parse_chord(token) for token in spec.split())
    if not seq:
        raise ValueError("empty key spec")
    return seq


def format_keys(seq: KeySequence) -> str:
    """The inverse of ``parse_keys``, in canonical modifier order C- M- S- s- H-.
    Uses the aliases above, and ``<name>`` for other named keys.
    """
    return " ".join(_format_chord(chord) for chord in seq)


# Prefixes in canonical order.
_PREFIXES = {"C": Mod.CTRL, "M": Mod.META, "S": Mod.SHIFT, "s": Mod.SUPER, "H": Mod.HYPER}
_ALIASES = {"TAB": "tab", "RET": "return", "ESC": "escape", "DEL": "backspace", "SPC": " "}
_ALIAS_OF = {key: alias for alias, key in _ALIASES.items()}


def _parse_chord(token: str) -> KeyChord:
    mods, rest = Mod.NONE, token
    # A prefix needs a key after it, so ``-`` and ``C--`` end with the key ``-``.
    while len(rest) > 2 and rest[1] == "-" and rest[0] in _PREFIXES:
        mod = _PREFIXES[rest[0]]
        if mods & mod:
            raise ValueError(f"repeated modifier in {token!r}")
        mods, rest = mods | mod, rest[2:]
    if rest in _ALIASES:
        key = _ALIASES[rest]
    elif len(rest) == 1:
        key = rest
    elif rest.startswith("<") and rest.endswith(">") and len(rest) > 3:
        key = rest[1:-1]
        if key[0] in _PREFIXES and key[1] == "-":
            raise ValueError(f"modifiers go outside <...>: {token!r}")
    else:
        raise ValueError(f"invalid key notation: {token!r}")
    return KeyChord(key, mods)


def _format_chord(chord: KeyChord) -> str:
    prefix = "".join(f"{p}-" for p, mod in _PREFIXES.items() if chord.mods & mod)
    key = chord.key
    if key in _ALIAS_OF:
        return prefix + _ALIAS_OF[key]
    return prefix + (key if len(key) == 1 else f"<{key}>")


KEY_FALLBACKS: Mapping[str, str] = {"kp-enter": "return"}
"""Key names tried, with the same modifiers, when a chord resolves Unbound,
like Emacs's ``local-function-key-map``: an unbound ``<kp-enter>`` runs what
``<return>`` runs."""


def check_args(args: Mapping[str, ArgValue], limit: int) -> tuple[tuple[str, ArgValue], ...]:
    """Validate binding arguments or Pending Arguments: names
    ``[a-z][a-z0-9_]*``, ArgValue values (a ``str`` at most ``MAX_ARG_TEXT``
    characters), at most ``limit`` of them. Raises ValueError.
    """
    if len(args) > limit:
        raise ValueError(f"more than {limit} arguments")
    out = []
    for name, value in args.items():
        if not isinstance(name, str) or not _ARG_NAME.fullmatch(name):
            raise ValueError(f"invalid argument name: {name!r}")
        if not isinstance(value, (str, int, bool)):
            raise ValueError(f"argument {name!r} isn't a str, int or bool")
        if isinstance(value, str) and len(value) > MAX_ARG_TEXT:
            raise ValueError(f"argument {name!r} is longer than {MAX_ARG_TEXT} characters")
        out.append((name, value))
    return tuple(out)


@dataclass(frozen=True, slots=True)
class KeyBindGroup:
    """A named group of related bindings, such as ``FILE`` (CONTEXT.md).
    Plugins offer bindings into it (``KeyOffer``) and ``init.py`` places it,
    as often as it likes: under keys with a ``KeyBind``, so ``SPC`` and
    ``M-SPC`` can both reach ``LEADER``, or with no keys of its own with
    ``Keymap.include``. A module-level value, like a ``Scope``: not
    registered, identified by ``name``. ``label`` is what which-key shows
    for keys that lead to it.

    Raises ValueError for a name that isn't ``[a-z0-9]+(-[a-z0-9]+)*`` or is
    longer than ``MAX_GROUP_NAME``, or a label ``check_text`` refuses (at
    most ``MAX_LABEL``).
    """

    name: str
    label: str = field(compare=False)
    doc: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or len(self.name) > MAX_GROUP_NAME or not _NAMED_KEY.fullmatch(self.name):
            raise ValueError(f"invalid group name: {self.name!r:.40}")
        check_text(self.label, MAX_LABEL)

    def __repr__(self) -> str:
        return f"KeyBindGroup({self.name!r})"


@dataclass(frozen=True, slots=True, init=False)
class KeyBind[T: (CommandCall[Any], KeyBindGroup) = CommandCall[Any]]:
    """One binding: ``keys`` run a Command, or lead to a group.

    ``keys`` is ``parse_keys`` notation, a ``KeyChord`` or a
    ``KeySequence``, and is stored as a ``KeySequence``.

    A Command is given itself, an ``AbstractCommand`` or an ``@command``,
    and stored as a ``CommandCall``; which implementation runs is decided
    when the key is pressed. ``with_args`` gives it explicit arguments, so
    one command can serve a family of keys:
    ``KeyBind("w", evil_move.with_args(motion="word"))``.

    A ``KeyBindGroup`` makes ``keys`` a prefix: ``KeyBind("f", FILE)``, then
    a sequence ``FILE`` binds, runs that binding, resolved along the same
    View's Scope path (``KeyResolver.resolve``). Only the user's own
    Keymaps take one (``Keymap.bind``). ``KeyBind`` alone, as in
    ``tuple[KeyBind, ...]``, means one that runs a Command.

    What which-key and key-describe show comes from the target, never from
    the binding.

    Raises ValueError for C-g anywhere in ``keys``, more than
    ``MAX_SEQUENCE`` chords (one fewer for a group, which needs a key after
    it), a mouse chord inside a longer sequence or leading to a group, or
    arguments that fail ``check_args`` (at most ``MAX_BINDING_ARGS``);
    TypeError for any other ``target`` (a Command's name included).
    """

    keys: KeySequence
    target: T

    @overload
    def __init__(self: KeyBind[CommandCall[Any]], keys: str | KeyChord | KeySequence, target: Runnable[Any]) -> None: ...
    @overload
    def __init__(self: KeyBind[KeyBindGroup], keys: str | KeyChord | KeySequence, target: KeyBindGroup) -> None: ...
    def __init__(self, keys: str | KeyChord | KeySequence, target: Runnable[Any] | KeyBindGroup) -> None:
        seq = key_sequence(keys)
        if C_G in seq:
            raise ValueError("C-g can't be bound")
        if isinstance(target, KeyBindGroup):
            if len(seq) >= MAX_SEQUENCE:
                raise ValueError(f"keys that lead to a group leave room for another: at most {MAX_SEQUENCE - 1} chords")
            if any(c.is_mouse for c in seq):
                raise ValueError("a mouse key can't lead to a group")
        else:
            if len(seq) > MAX_SEQUENCE:
                raise ValueError(f"a binding has at most {MAX_SEQUENCE} chords")
            if len(seq) > 1 and any(c.is_mouse for c in seq):
                raise ValueError("a mouse key can only be bound on its own")
            call = as_call(target)
            target = CommandCall(call.command, check_args(dict(call.args), MAX_BINDING_ARGS))
        object.__setattr__(self, "keys", seq)
        object.__setattr__(self, "target", target)


type KeyEntry = KeyBind | KeyBind[KeyBindGroup]
"""What ``Keymap.bind`` takes."""


def key_sequence(keys: str | KeyChord | KeySequence) -> KeySequence:
    """``keys`` parsed (``parse_keys``), one chord, or checked as a
    non-empty tuple of ``KeyChord``. Raises ValueError or TypeError."""
    if isinstance(keys, str):
        return parse_keys(keys)
    if isinstance(keys, KeyChord):
        return (keys,)
    seq = tuple(keys)
    if not seq:
        raise ValueError("empty key sequence")
    if not all(isinstance(c, KeyChord) for c in seq):
        raise TypeError("a key sequence holds KeyChords")
    return seq


class Keymap(Protocol):
    """One owner's bindings at one Scope, either the root Keymap or a
    group's (``Registrar.in_group``), in the owner's ``Layer``. Removed with
    its owner. At an ``AnyOf`` it stands for this owner's Keymap at each
    Scope: a change is made in all of them, or in none if one refuses it.

    Only the user's own Keymaps (``Layer`` ``"user"``: what ``init.py`` and
    the Python Console bind, not a ``child``'s) place groups, so the user's
    config says where every prefix is.

    Keymaps are Configuration: every method that changes one raises
    ``ConfigurationRefused`` when the actor is an Agent Session or acts for
    one.
    """

    def bind(self, *items: KeyEntry) -> None:
        """Add bindings, all or none: every item is checked
        before any is applied. An item replaces whatever this Keymap had at
        the same keys, so a later call overrides an earlier one. Within one
        call, keys may be given twice only as equal items; else ValueError.
        A binding's command is resolved by name when the key is pressed; a
        name with no command then is reported in the Echo Area and runs
        nothing.

        Every proper prefix of an item's keys becomes a prefix key. Raises
        ValueError if a proper prefix is already bound, or if the keys are
        already a prefix of a binding, in this Keymap or among ``items``.

        An item that leads to a group places it. Raises PermissionError
        unless this Keymap is the user's own, and ValueError if the group
        would then lead back to itself (counting placements at every Scope).
        One that shadows another owner's binding at the same Scope
        is reported as a warning, not refused.
        """
        ...

    def group(self, keys: str | KeyChord | KeySequence, group: KeyBindGroup) -> Keymap:
        """``bind(KeyBind(keys, group))``, then this owner's Keymap for
        ``group`` at this Keymap's Scope, so nesting reads as a path:
        ``api.in_group(LEADER).group("p", PROJECT).bind(...)``. That Keymap is
        ``Registrar.in_group``'s: what it binds belongs to the group, so it
        works wherever the group is placed.
        """
        ...

    def include(self, group: KeyBindGroup) -> None:
        """Add ``group``'s keys as if bound in this Keymap itself, checked
        after its own and after groups included before. Including a group
        again does nothing.

        Raises ValueError on a group's Keymap, and PermissionError unless
        this Keymap is the user's own.
        """
        ...

    def unbind(self, keys: str | KeySequence) -> None:
        """Remove this Keymap's binding or tombstone at ``keys``, if any.
        Another owner's binding stays; ``hide`` it.
        """
        ...

    def hide(self, *keys: str | KeySequence) -> None:
        """Write a tombstone at each of ``keys``, all or none: each sequence
        resolves Unbound wherever this Keymap's stack position is reached before
        whatever binds, prefixes or defaults it, so it hides every binding
        below it in the stack (see ``KeyResolver.resolve``), other owners'
        and the core's included. Hiding a prefix hides every binding under
        it. A tombstone replaces this Keymap's binding at the same keys, and
        a later ``bind`` there replaces the tombstone.

        Raises ValueError, before hiding anything, for keys that ``bind``
        would refuse in this Keymap: a proper prefix already bound, or
        keys that are a proper prefix of one of its bindings.
        """
        ...

    def set_default(self, command: NoArgs[Any] | None, *, keys: DefaultKeys = "text") -> None:
        """The command to run for keys this Keymap doesn't bind or prefix;
        None removes it. The run reads the key from ``CommandContext.key`` and
        committed text from ``CommandContext.text``.

        ``keys`` says which keys reach it:
        - ``"text"``: a single printable chord, or committed text. The
          editing Plugin uses this for self-insert.
        - ``"all"``: that, and also every other single chord except mouse
          keys: control, Meta and named keys (``RET``, ``<up>``, ``<f5>``).
          C-g never reaches it (it can't be bound). Only for a Keymap at
          a View Type (alone or with ``&``); raises ValueError otherwise,
          so a View can always be taken out of it (``View.enter``).

        Raises ValueError on a group's Keymap: a group has no default.
        """
        ...


type DefaultKeys = Literal["text", "all"]


type BindingVia = Literal["transient", "keymap", "default"]
"""How a key reached its command: a Transient Keymap, a Keymap's explicit
binding, or a Keymap's default (``Keymap.set_default``)."""


@dataclass(frozen=True, slots=True)
class GroupStep:
    """One group a key sequence crossed on its way to a binding: the keys
    that led to it (relative to the Keymap placing it, ``()`` for
    ``Keymap.include``), the group, and that Keymap's owner, Scope,
    Layer and where the user's config code bound it."""

    keys: KeySequence
    group: KeyBindGroup
    owner: str
    scope: Scope
    layer: Layer
    file: str | None = None
    line: int | None = None


@dataclass(frozen=True, slots=True)
class Bound:
    """What a key sequence runs, and where the binding came from.

    ``label`` and ``doc`` (the first line of its docstring) describe the
    command registered under ``command`` when the key was resolved: None
    and ``""`` when there is none. Displays show the label, else the doc,
    else the command name, then ``args``.

    ``layer`` is the Keymap owner's ``Layer``, None for a Transient Keymap.
    ``file`` and ``line`` say where the user's config code bound it, as
    ``Provenance`` does. ``path`` holds the groups crossed to reach it,
    outermost first; the binding is in ``group`` (the last of them), or
    in a root Keymap when ``path`` is empty. ``offered_by`` names the
    Plugin (or ``"core"``) whose ``KeyOffer`` ``UserApi.bind_keys`` bound.
    """

    command: str
    args: tuple[tuple[str, ArgValue], ...] = ()
    label: str | None = None
    doc: str = ""
    owner: str = ""  # the owner of the Keymap or Transient Keymap
    scope: Scope | None = None  # None for a Transient Keymap
    via: BindingVia = "keymap"
    file: str | None = None
    layer: Layer | None = None
    line: int | None = None
    path: tuple[GroupStep, ...] = ()
    offered_by: str | None = None

    @property
    def group(self) -> KeyBindGroup | None:
        return self.path[-1].group if self.path else None


@dataclass(frozen=True, slots=True)
class Hidden:
    """A tombstone (``Keymap.hide``), in ``KeyResolver.explain`` and ``KeymapInfo.hidden``.
    ``keys`` is the sequence it was written at, which may be a proper
    prefix of the one looked up."""

    keys: KeySequence
    owner: str
    scope: Scope
    layer: Layer
    file: str | None = None
    line: int | None = None


class Lost(StrEnum):
    """Why a binding of some keys isn't what they run (``Candidate``)."""

    HIDDEN = "hidden"  # a tombstone before it (``Keymap.hide``)
    PREFIX = "prefix"  # the keys wait for a longer binding found before it
    WIDER_SCOPE = "wider scope"
    EARLIER_FAMILY = "family entered earlier"  # both at View Types, of families entered in this order
    LOWER_LAYER = "lower layer"
    LOWER_RANK = "lower rank"  # one Scope and Layer: a Plugin enabled earlier, or a group included later


@dataclass(frozen=True, slots=True)
class Candidate:
    """One entry of ``KeyResolver.explain``. ``lost`` is None for the binding
    that runs, and for a tombstone that took effect."""

    binding: Bound | Hidden
    lost: Lost | None


@dataclass(frozen=True, slots=True)
class Prefix:
    """The sequence so far is a prefix of longer bindings; wait for more keys."""


@dataclass(frozen=True, slots=True)
class Unbound:
    """Nothing handles the sequence. It is reported and otherwise ignored."""


type KeyResolution = Bound | Prefix | Unbound


@dataclass(frozen=True, slots=True)
class KeyChoice:
    """One next chord after a prefix, as it would resolve now. ``bound`` is
    None for a prefix of longer bindings, ``under`` then being how many
    bindings are under it. ``group`` is the
    group a prefix leads to, whose ``label`` displays show; None for a plain
    prefix. A bound chord's label is ``bound.label``, its command's.
    """

    chord: KeyChord
    bound: Bound | None
    under: int = 0
    group: KeyBindGroup | None = None


@dataclass(frozen=True, slots=True)
class BindSite:
    """One place that binds a Command (``KeyResolver.binds``): the binding,
    its Keymap, and where config code bound it, as in ``Bound``. ``keys`` is
    what that Keymap holds, so in a group it leaves out the keys that lead there."""

    keys: KeySequence
    owner: str
    scope: Scope
    group: KeyBindGroup | None
    offered_by: str | None = None
    file: str | None = None
    line: int | None = None


@dataclass(frozen=True, slots=True)
class KeymapInfo:
    """One owner's Keymap at one Scope, as bound: what ``describe-*``
    commands list. ``file`` names the user config file of each binding,
    as ``Bound.file`` does, and ``offered`` the Plugin whose offer bound
    it (``Bound.offered_by``). ``hidden`` holds its tombstones
    (``Keymap.hide``). ``placed`` are its bindings that lead to a group,
    ``includes`` the groups it includes."""

    owner: str
    scope: Scope
    bindings: tuple[tuple[KeyBind, str | None], ...]
    placed: tuple[KeyBind[KeyBindGroup], ...]
    includes: tuple[KeyBindGroup, ...]
    default: str | None
    default_keys: DefaultKeys = "text"
    hidden: tuple[Hidden, ...] = ()
    group: KeyBindGroup | None = None
    offered: tuple[str | None, ...] = ()  # each binding's offering Plugin, in ``bindings`` order


class KeyResolver(Protocol):
    """Keymap lookup. ``at`` (see ``At``) is what keys are looked up for,
    usually a View; its Scope path gives the stack, and None means GLOBAL
    alone. ``view.scope & VISUAL`` asks about a View Type the View isn't in.

    Lookups walk the stack (see ``Layer``) one *stack position* at a time.
    A stack position is one Scope that holds on the path (an ``AllOf``
    where all its members do) and one Layer at it. Positions go Scope by
    Scope, narrowest first (``Scope``), and within a Scope Layer by Layer,
    highest first. So a narrower Scope beats a higher Layer: a Plugin's
    binding at ``NORMAL`` beats the user's at GLOBAL.

    Within a stack position, Keymaps are in Plugin rank (``Layer``): the Plugin
    enabled last first, a Plugin's sub-owners (``Registrar.child``,
    Extension instances) before its own, the newest first. Rank is fixed,
    never the order Keymaps happened to be made or bound. Within one
    owner, a later ``bind`` replaces an earlier one.
    """

    def resolve(self, seq: KeySequence, at: At) -> KeyResolution:
        """Check stack positions in order (see the class docstring). Each DIRECTORY
        and BUFFER_TYPE Scope on the path is its own Scope, innermost
        directory first and a type's before its parent's, so a nearer
        Scope overrides what it inherits.

        At each stack position, the first Keymap in rank that has ``seq`` as an
        exact binding or as a proper prefix of one, or that has a tombstone
        (``Keymap.hide``) at ``seq`` or at a proper prefix of it, decides
        it (Bound, Prefix or Unbound). Keys that lead to a group, at a proper prefix
        ``p`` of ``seq``, resolve the rest of ``seq`` in that group, the
        same way along the same Scope path (a narrower Scope's binding in
        the group wins), and decide if that is Bound or Prefix; if the
        group leaves it Unbound, the search goes on. Exactly at ``seq``,
        they make it a Prefix. An included group is checked
        after its Keymap's own keys. Failing that, for a single chord, the first
        Keymap in rank with a default that takes it (any printable chord,
        or any non-mouse chord for ``keys="all"``) gives
        ``Bound(via="default")``. The first stack position that decides
        wins, so a default taking every key shadows every later one.

        For a key, the core passes the active View.
        For a mouse key it passes the View the key targets
        (``MouseTarget.view``), so a click on an unfocusable View, such as
        a tab bar, acts on what was clicked.
        """
        ...

    def default(self, at: At) -> Bound | None:
        """The default at the first stack position, in the order above, that has one:
        what committed text runs.
        """
        ...

    def describe(self, prefix: KeySequence, at: At) -> Sequence[KeyChoice]:
        """Every chord that can follow ``prefix`` and how the sequence
        resolves, in stack order, leaving out what is shadowed or hidden
        (all a later stack position binds, after a default taking every key
        or a tombstone). It also
        leaves out chords bound to Commands unavailable at ``at``
        (``Commands.unavailable``) and prefixes with no available binding
        under them; ``KeyChoice.under`` counts available ones. ``resolve``
        is unaffected: an unavailable binding still wins its stack position and
        fails when run. Empty when ``prefix`` isn't itself a prefix here.
        Takes time in proportion to the bindings under ``prefix``, not to
        every binding.
        """
        ...

    def where_is(self, command: str | CommandRef[..., Any], at: At) -> Sequence[KeySequence]:
        """Sequences that resolve to ``command`` here (for command-describe),
        through groups too: a binding in ``FILE``, placed under ``SPC f``
        and ``M-SPC f``, is found at both. Leaves out any longer than
        ``MAX_SEQUENCE``, which can't be typed."""
        ...

    def binds(self, command: str | CommandRef[..., Any]) -> Sequence[BindSite]:
        """Every binding of ``command`` in any Keymap, whether or not a View
        reaches it: where to look to change its keys. ``where_is`` gives the
        keys that run it at a View."""
        ...

    def keymaps(self, scope: Scope) -> Sequence[KeymapInfo]:
        """Every Keymap at the one Scope ``scope`` that binds, includes,
        defaults or hides anything, then those at each ``AllOf`` it is a
        member of. At each Scope: the root ones, then each group's by name,
        in stack order (Layer, highest first, then rank; see the class
        docstring).
        For a Buffer Type that includes what waits for it to be registered
        (``Registrar.in_scope``). Takes time in proportion to what it lists.
        """
        ...

    def explain(self, seq: KeySequence, at: At) -> Sequence[Candidate]:
        """Every exact binding of ``seq`` and every tombstone at ``seq`` or
        a proper prefix of it along ``at``'s path, through groups as
        ``resolve`` crosses them, Transient Keymaps left out, in the order
        ``resolve`` checks them, each with why it lost. A default is listed
        only where it is what runs. For key-describe, key-history and
        which-key to show what a binding shadows. Empty when nothing binds
        or hides ``seq``.
        """
        ...


class TransientKeymap(Protocol):
    """A temporary Keymap checked before the Scope chain (CONTEXT.md)."""

    @property
    def label(self) -> str | None: ...

    @property
    def owner(self) -> str: ...

    def end(self) -> None:
        """Remove it and call its ``on_end("ended")``. Calling it twice does nothing."""
        ...


@dataclass(frozen=True, slots=True)
class Pending:
    """Input waiting for the next command on one View: keys typed so far
    and Pending Arguments left by earlier commands (counts, registers, C-u).
    ``actor`` is who typed ``keys``.
    """

    view: ViewId | None = None
    keys: KeySequence = ()
    args: tuple[tuple[str, ArgValue], ...] = ()
    actor: str | None = None


@dataclass(frozen=True, slots=True)
class TransientInfo:
    label: str | None
    owner: str
    once: bool
    default: str | None
    bindings: tuple[KeyBind, ...]


@dataclass(frozen=True, slots=True)
class KeyDescription:
    """What the keyboard would do now: the data behind which-key displays,
    key-describe and agents asking what keys do here.

    ``choices`` are the chords after the described prefix, with Transient
    Keymaps merged in ahead of the Scope chain when the prefix is empty.
    ``default`` is what an unbound printable chord or committed text runs,
    reported for an empty prefix only.
    """

    view: ViewId
    types: tuple[ViewType, ...]  # the View's (``View.types``)
    pending: Pending
    transients: tuple[TransientInfo, ...]  # newest first
    passing_through: EmbedInstance | None
    choices: tuple[KeyChoice, ...]
    default: Bound | None


MAX_KEY_HISTORY = 50
"""Inputs a Client's ``Keyboard.history`` keeps."""


@dataclass(frozen=True, slots=True, eq=False)
class KeyRecord:
    """One input a Client handled (``Keyboard.history``): what was pressed,
    what the View was at the time, and what it did.

    ``keys`` is the sequence it completed or extended, ``()`` for committed
    text, and None where the reader may not know it: an Agent Session sees
    the keys only of input it sent. ``bound`` then has no ``args`` or
    ``path``, which could tell them. ``result`` says what happened
    (``"run"``, ``"prefix"``, ``"unbound"``...) and ``bound`` what ran, by
    a default included (``Bound.via``).
    """

    keys: KeySequence | None
    source: str  # the actor that typed or sent it
    view: ViewId
    path: ScopePath  # the View's ``scope_path``, its View Types included
    result: str
    bound: Bound | None


@dataclass(frozen=True, slots=True)
class KeyExplanation:
    """``KeyResolver.explain`` for a ``KeyRecord``. ``stale`` is True if a
    Keymap changed since, so this is what the keys would meet now."""

    candidates: tuple[Candidate, ...]
    stale: bool


class Keyboard(Protocol):
    """One Client's keyboard (see the module docstring for the order input
    takes through it).
    """

    def transient(
        self,
        *binds: KeyBind,
        default: NoArgs[Any] | None = None,
        once: bool = False,
        label: str | None = None,
        on_end: Callable[[EndReason], None] | None = None,
    ) -> TransientKeymap:
        """Push a Transient Keymap, like Emacs ``set-transient-map``, used by
        incremental search, C-u, vim's ``f``/``r`` and similar commands.
        Each ``KeyBind`` is a single chord, mouse chords allowed; a longer
        one raises ValueError, and a later one replaces an earlier one for
        the same chord. ``default`` runs for a
        printable chord or committed text the bindings don't cover.

        Transient Keymaps form a stack and the newest is checked first,
        while no keys are pending. A key the newest neither binds nor
        handles with ``default`` ends it ("other-key") and is then offered
        to the next one, and finally to the Scope chain. Mouse keys only
        use explicit bindings and never end one. It also ends on C-g
        ("quit"), on a focus change ("focus"), when its owner goes away
        ("owner-gone"), when the Client detaches ("client-gone"), and,
        with ``once``, after it handles one input ("used").

        ``label`` (at most ``MAX_LABEL`` characters) is shown in the active
        View's mode line, after the owner's Owner Label if it has one, so
        a modal layer is never invisible. ``on_end`` runs as the owner and
        its errors are logged against it.

        Raises RuntimeError past ``MAX_TRANSIENT_DEPTH``, and ``Unattended``
        in an unattended run (``Commands.run``).
        """
        ...

    async def read_key(self) -> Key:
        """Wait for the next keyboard key, or committed text of one code
        point, which is consumed and not dispatched. It is a one-shot
        Transient Keymap, so mouse keys dispatch normally meanwhile.

        Raises PromptCancelled on C-g or when the Transient Keymap ends any
        other way (a focus change, or multi-code-point text, which is then
        dispatched normally); RuntimeError if a read is already waiting on
        this Client; ``Unattended`` in an unattended run.
        """
        ...

    @property
    def pending(self) -> Pending: ...

    def pend(self, **args: ArgValue) -> None:
        """Merge Pending Arguments for the next command run from input on the
        active View; a Pending for another View is cleared first. They are
        taken by that command as it starts (``PendingArg``,
        ``CommandContext.pending``), so a command may pend again for the
        one after it. Publishes ``KeyPending``.

        Pending input is cleared by C-g, an unbound key, a focus change
        (a prompt opening included), its View changing View Type or
        closing, Pass-through starting, and keys from a different actor.

        Raises ValueError for arguments that fail ``check_args`` together
        with those already pending (at most ``MAX_PENDING_ARGS``).
        """
        ...

    def clear_pending(self) -> None: ...

    def pass_through(self, instance: EmbedInstance) -> None:
        """Enter Pass-through: this Client's keys go to ``instance``, not
        to Transient Keymaps or Keymaps, until it ends. Its View becomes
        active, Pending input is cleared and Transient Keymaps end
        ("focus").

        It ends when the user presses a chord in
        ``core_settings.PASS_THROUGH_ESCAPE`` or C-g, on
        ``end_pass_through``, when another View is focused, or when the
        instance goes away. The chord that ends it is consumed. A mouse
        press in the instance's View keeps it; keys fed with ``feed`` are
        dropped, since the core never routes keys into an Embed.

        Where the keys go depends on the Embed: into the web view of a Page
        or Browser, or to ``ScreencastHandler.on_input`` for a Screencast.

        While it lasts, the core draws a title row on the instance's View
        saying that keys are going to the Embed and which chord ends it.
        The row is outside the Embed, so an Embed can't hide it or fake
        that Pass-through has ended.

        Raises ValueError for an Image, for a Page without ``keys``, or if
        the instance isn't in this Client's Layout.
        """
        ...

    @property
    def passing_through(self) -> EmbedInstance | None: ...

    def end_pass_through(self) -> None:
        """Does nothing when Pass-through isn't active."""
        ...

    async def feed(self, keys: str | Sequence[Key]) -> None:
        """Send keys as input of this Client, attributed to the current
        actor. They take the same path as typed keys, and the actor is the
        ``source`` of their ``KeyInput`` and of the runs they start, so the
        Configuration check for Agent Sessions applies to those runs.

        Called from a command run started by this Client's input, the keys
        are handled right after the current input, ahead of later input
        (Emacs's ``unread-command-events``), and the call returns at once,
        since waiting there would deadlock. Otherwise they queue behind
        earlier input and the call returns once they are handled (each run
        done or waiting for the user).

        A string is ``parse_keys`` notation; a printable chord carries its
        character as ``text``. Raises ValueError for a mouse chord, or for
        more than ``MAX_FEED`` keys, RuntimeError when too many fed keys are
        already queued on this Client, and PermissionError while a secret
        prompt is active on this Client and the actor is an Agent Session. Fed keys are dropped during
        Pass-through. Their ``KeyInput`` has ``fed`` set.

        One call is one unit, like a keyboard macro: a key that is unbound,
        or that starts a run that fails or is cancelled, drops the call's
        remaining keys and those of every feed it was made inside, which is
        what ends a recursive macro. A C-g from the Client drops every fed
        key still queued, so a runaway macro can't starve typing.
        """
        ...

    def describe(self, prefix: KeySequence | None = None) -> KeyDescription:
        """What keys do now on the active View. ``prefix`` None means the
        pending keys. Choices leave out Commands unavailable on that View,
        as ``KeyResolver.describe`` does, Transient Keymaps' included."""
        ...

    def history(self) -> Sequence[KeyRecord]:
        """The last ``MAX_KEY_HISTORY`` inputs, oldest first. Nothing is
        kept while a secret prompt is active."""
        ...

    def explain(self, record: KeyRecord) -> KeyExplanation:
        """What else ``record``'s keys were bound to at its path, and why each
        lost. No candidates for a record without keys, or one that a
        Transient Keymap handled."""
        ...

    def where_is(self, command: str | CommandRef[..., Any]) -> Sequence[KeySequence]:
        """Sequences that run ``command`` now, Transient Keymaps' chords included."""
        ...


def scope_key(scope: Scope) -> str:
    """``scope`` as briefly as it can be told: ``PYTHON & NORMAL``, or the
    kind of one that has no name of its own (a View, Buffer or directory)."""
    return " & ".join(m.key.upper() if m.kind in ("buffer_type", "activity", "view_type") else m.kind
                      for m in scope.members)


def group_trail(bound: Bound, keys: KeySequence) -> str:
    """How ``keys`` reached ``bound``, innermost first, e.g.
    ``findandpick -> FILE (init.py:12) <- f in LEADER (init.py:20) <- SPC @NORMAL (init.py:15) = SPC f f``:
    who offered (else bound) the binding and the Keymap holding it, then each group crossed and where it
    was placed."""

    def site(file: str | None, line: int | None) -> str:
        return f" ({file}{'' if line is None else f':{line}'})" if file else ""

    path = bound.path
    home = (bound.group.name.upper() if bound.group is not None
            else f"@{scope_key(bound.scope)}" if bound.scope is not None and bound.scope != GLOBAL else "root")
    parts = [f"{bound.offered_by or bound.owner} -> {home}{site(bound.file, bound.line)}"]
    for i in range(len(path) - 1, -1, -1):
        step = path[i]
        reached = format_keys(step.keys) if step.keys else "(included)"
        held = (f" in {path[i - 1].group.name.upper()}" if i
                else f" @{scope_key(step.scope)}" if step.scope != GLOBAL else "")
        parts.append(f"<- {reached}{held}{site(step.file, step.line)}")
    return " ".join(parts) + f" = {format_keys(keys)}"
