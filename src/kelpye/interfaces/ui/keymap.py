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
   of the View it targets (``MouseTarget.view``), in that View's Key State:
   the View under the pointer, or for a drag or release the View its
   button's press hit. A mouse-1 press has already focused that View if it
   is focusable (``ui.focusable``). Mouse keys never join a pending
   sequence, and an unbound one does nothing.
3. Keys from a different actor than the pending keys' clear them first.
4. Transient Keymaps, newest first, when no keys are pending.
5. Committed text of more than one code point goes to Keymap defaults.
   Text of one code point is handled exactly like the key that types it.
6. The Scope chain of the active View in its Key State (``KeyResolver``);
   an unbound key falls back through ``KEY_FALLBACKS``. Unbound
   ``core_settings.PREFIX_HELP_KEY`` (C-h) after a prefix runs
   ``core_defaults.SHOW_KEYS`` for that prefix; any other unbound key is
   reported. A Key State's Keymap whose default takes every key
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
from enum import Enum, IntFlag
from typing import TYPE_CHECKING, Any, Literal, Protocol

from kelpye.interfaces.config.scope import At, Layer, ScopeRef
from kelpye.interfaces.runtime.declaration import CommandCall, CommandRef, NoArgs, Runnable, as_call
from kelpye.interfaces.ui.view import ViewId

if TYPE_CHECKING:
    from kelpye.interfaces.text.buffer_type import BufferType
    from kelpye.interfaces.ui.embed import EmbedInstance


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
MAX_KEY_STATE = 32
"""Characters in a Key State name."""
MAX_PENDING_ARGS = 16
"""Pending Arguments held at once."""
MAX_ARG_TEXT = 256
"""Characters in a ``str`` ArgValue."""
MAX_BINDING_ARGS = 8
"""Fixed arguments one binding carries."""
MAX_FEED = 1024
"""Keys per ``Keyboard.feed`` call."""
MAX_LABEL = 32
"""Characters in any label: a command's, a ``Keyspace``'s, a ``KeyMount``'s or a Transient Keymap's."""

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
class KeyState:
    """A Key State: the input scheme a View is using, such as evil's
    ``normal`` or the repl's ``ipython`` (CONTEXT.md). A module-level value
    in the owning Plugin's ``interfaces`` module, so find-references lists
    every Keymap bound for it. Not registered: equal values are the same
    state. Names appear only in config files, the wire and displays.

    Raises ValueError for a name that isn't ``[a-z0-9]+(-[a-z0-9]+)*`` or
    is longer than ``MAX_KEY_STATE``.
    """

    name: str

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or len(self.name) > MAX_KEY_STATE or not _NAMED_KEY.fullmatch(self.name):
            raise ValueError(f"invalid Key State: {self.name!r:.40}")

    def __repr__(self) -> str:
        return f"KeyState({self.name!r})"


class AnyState(Enum):
    """``ANY_STATE``: in a table keyed by Key State, the stateless Keymap,
    whose keys apply whatever Key State the View is in."""

    ANY_STATE = "*"

    def __repr__(self) -> str:
        return "ANY_STATE"


ANY_STATE = AnyState.ANY_STATE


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


def command_name(command: str | NoArgs[Any] | Callable[..., object]) -> str:
    """The command name a binding stores: ``command`` itself, or the name a
    function marked with ``@command`` carries. Raises ValueError for an
    empty name and TypeError for anything else, an unmarked callable
    included, so every binding names a registered command.
    """
    if isinstance(command, CommandRef):
        return command.name
    if isinstance(command, str):
        if not command:
            raise ValueError("a binding needs a command name")
        return command
    if callable(command):
        from kelpye.interfaces.runtime.command import mark_of  # command.py imports this module

        mark = mark_of(command)
        if mark is not None:
            return mark.name
        raise TypeError(f"{getattr(command, '__name__', command)!r} isn't marked with @command")
    raise TypeError(f"a binding's command is a name or an @command function, not {type(command).__name__}")


@dataclass(frozen=True, slots=True, init=False)
class KeyBind:
    """One binding: ``keys`` run ``command`` with ``args``.

    ``keys`` is ``parse_keys`` notation, a ``KeyChord`` or a
    ``KeySequence``, and is stored as a ``KeySequence``. ``command`` is a command name, resolved when the key is pressed,
    or a function marked with ``@command``, stored as its name. What the
    binding shows in which-key and key-describe comes from the command (its
    label and docstring), never from the binding.

    ``args`` are passed to the command as explicit arguments (see
    ``CommandSpec``), so one command can serve a family of keys, e.g.
    ``KeyBind("w", "vi.operator", {"motion": "word"})``.

    Raises ValueError for C-g anywhere in ``keys``, more than
    ``MAX_SEQUENCE`` chords, a mouse chord inside a longer sequence, or
    ``args`` that fail ``check_args`` (at most ``MAX_BINDING_ARGS``); see
    ``command_name`` for ``command``.
    """

    keys: KeySequence
    command: str
    args: tuple[tuple[str, ArgValue], ...] = ()
    ref: CommandRef[..., Any] | None = field(default=None, compare=False, repr=False)  # None: bound by name

    def __init__(self, keys: str | KeyChord | KeySequence, command: Runnable[Any] | str | Callable[..., object],
                 args: Mapping[str, ArgValue] = {}) -> None:
        seq = key_sequence(keys)
        if C_G in seq:
            raise ValueError("C-g can't be bound")
        if len(seq) > MAX_SEQUENCE:
            raise ValueError(f"a binding has at most {MAX_SEQUENCE} chords")
        if len(seq) > 1 and any(c.is_mouse for c in seq):
            raise ValueError("a mouse key can only be bound on its own")
        object.__setattr__(self, "keys", seq)
        ref: CommandRef[..., Any] | None = None
        if isinstance(command, (CommandRef, CommandCall)):
            if args:
                raise TypeError("give a Command's arguments with with_args")
            call = as_call(command)
            command, args, ref = call.command.name, dict(call.args), call.command
        object.__setattr__(self, "command", command_name(command))
        object.__setattr__(self, "args", check_args(args, MAX_BINDING_ARGS))
        object.__setattr__(self, "ref", ref)


@dataclass(frozen=True, slots=True)
class Keyspace:
    """A named table of keys with no keys of its own to reach it, such as
    ``LEADER`` or ``FILE`` (CONTEXT.md). Plugins offer bindings into it
    (``KeyOffer``) and ``init.py`` places it under keys with a ``KeyMount``,
    as often as it likes: ``SPC`` and ``M-SPC`` can both reach ``LEADER``.
    A module-level value, like ``KeyState``: not registered, identified by
    ``name``. ``label`` is what which-key shows for a mount of it.

    Raises ValueError for a name that isn't ``[a-z0-9]+(-[a-z0-9]+)*`` or is
    longer than ``MAX_KEY_STATE``, or a label ``check_text`` refuses (at
    most ``MAX_LABEL``).
    """

    name: str
    label: str = field(compare=False)
    doc: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or len(self.name) > MAX_KEY_STATE or not _NAMED_KEY.fullmatch(self.name):
            raise ValueError(f"invalid Keyspace name: {self.name!r:.40}")
        check_text(self.label, MAX_LABEL)

    def __repr__(self) -> str:
        return f"Keyspace({self.name!r})"


@dataclass(frozen=True, slots=True, init=False)
class KeyMount:
    """Places ``keyspace`` under ``keys`` in a Keymap: typing ``keys`` then
    a sequence the keyspace binds runs that binding, resolved along the
    same View's Scope path (``KeyResolver.resolve``). Bound like a
    ``KeyBind``, so a mount has the Keymap's Scope, Key State and Layer.

    ``keys`` ``()`` includes the keyspace's keys as if bound in the Keymap
    itself, after its own; only a root Keymap (not a keyspace's) takes one,
    so mounts never form a cycle. ``label`` is shown by which-key in place
    of ``keyspace.label``.

    Raises ValueError like ``KeyBind`` for ``keys`` (no mouse chord), for a
    label ``check_text`` refuses, and TypeError for a ``keyspace`` that
    isn't a ``Keyspace``.
    """

    keys: KeySequence
    keyspace: Keyspace
    label: str | None = None

    def __init__(self, keys: str | KeyChord | KeySequence, keyspace: Keyspace, label: str | None = None) -> None:
        seq: KeySequence = () if keys == () else key_sequence(keys)
        if C_G in seq:
            raise ValueError("C-g can't be bound")
        if len(seq) > MAX_SEQUENCE - 1:
            raise ValueError(f"a mount leaves room for a key: at most {MAX_SEQUENCE - 1} chords")
        if any(c.is_mouse for c in seq):
            raise ValueError("a mouse key can't be a mount")
        if not isinstance(keyspace, Keyspace):
            raise TypeError(f"a mount places a Keyspace, not {type(keyspace).__name__}")
        if label is not None:
            check_text(label, MAX_LABEL)
        object.__setattr__(self, "keys", seq)
        object.__setattr__(self, "keyspace", keyspace)
        object.__setattr__(self, "label", label)


type KeyEntry = KeyBind | KeyMount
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
    """One owner's bindings at one Scope, either the root Keymap
    (optionally for one Key State) or a Keyspace's (``Registrar.keyspace``,
    always stateless: a Key State belongs to the mount), in the owner's
    ``Layer``. Removed with its owner.

    Keymaps are Configuration: ``bind``, ``unbind``, ``hide`` and
    ``set_default`` raise ``ConfigurationRefused`` when the actor is an
    Agent Session or acts for one.
    """

    @property
    def state(self) -> KeyState | None:
        """The Key State this Keymap applies in, or None for every state."""
        ...

    @property
    def keyspace(self) -> Keyspace | None:
        """The Keyspace this Keymap binds into, None for a root Keymap."""
        ...

    def bind(self, *items: KeyEntry) -> None:
        """Add bindings and mounts, all or none: every item is checked
        before any is applied. An item replaces whatever this Keymap had at
        the same keys, so a later call overrides an earlier one. Within one
        call, keys may be given twice only as equal items; else ValueError.
        A binding's command is resolved by name when the key is pressed; a
        name with no command then is reported in the Echo Area and runs
        nothing.

        Every proper prefix of an item's keys becomes a prefix key, and a
        mount's keys are a prefix too. Raises ValueError if a proper prefix
        is already bound or mounted, or if the keys are already a prefix of
        a binding or mount, in this Keymap or among ``items``; and for a
        ``KeyMount`` with ``()`` keys in a Keyspace's Keymap. A mount
        shadowing another owner's binding at the same Scope and Key State
        is reported as a warning, not refused.
        """
        ...

    def unbind(self, keys: str | KeySequence) -> None:
        """Remove this Keymap's binding, mount or tombstone at ``keys``, if
        any. Another owner's binding stays; ``hide`` it. ``()`` removes
        every include (``KeyMount`` with ``()`` keys).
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

    def set_default(self, command: NoArgs[Any] | str | Callable[..., object] | None, *, keys: DefaultKeys = "text") -> None:
        """The command to run for keys this Keymap doesn't bind or prefix (a
        name or an ``@command`` function, see ``command_name``); None
        removes it. The run reads the key from ``CommandContext.key`` and
        committed text from ``CommandContext.text``.

        ``keys`` says which keys reach it:
        - ``"text"``: a single printable chord, or committed text. The
          editing Plugin uses this for self-insert.
        - ``"all"``: that, and also every other single chord except mouse
          keys: control, Meta and named keys (``RET``, ``<up>``, ``<f5>``).
          C-g never reaches it (it can't be bound). Only for a Keymap with
          a Key State; raises ValueError on a stateless one, so no Keymap
          can take every key in every state.

        Raises ValueError on a Keyspace's Keymap: a keyspace has no default.
        """
        ...


type DefaultKeys = Literal["text", "all"]


type BindingVia = Literal["transient", "keymap", "default"]
"""How a key reached its command: a Transient Keymap, a Keymap's explicit
binding, or a Keymap's default (``Keymap.set_default``)."""


@dataclass(frozen=True, slots=True)
class MountStep:
    """One ``KeyMount`` a key sequence crossed on its way to a binding:
    its keys (relative to the Keymap holding it, ``()`` for an include),
    the Keyspace it placed, and that Keymap's owner, Scope, Key State,
    Layer and where the user's config code bound it."""

    keys: KeySequence
    keyspace: Keyspace
    owner: str
    scope: ScopeRef
    state: KeyState | None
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
    ``Provenance`` does. ``path`` holds the mounts crossed to reach it,
    outermost first; the binding is in ``keyspace`` (the last mount's), or
    in a root Keymap when ``path`` is empty. ``offered_by`` names the
    Plugin (or ``"core"``) whose ``KeyOffer`` ``UserApi.bind_keys`` bound.
    """

    command: str
    args: tuple[tuple[str, ArgValue], ...] = ()
    label: str | None = None
    doc: str = ""
    owner: str = ""  # the owner of the Keymap or Transient Keymap
    scope: ScopeRef | None = None  # None for a Transient Keymap
    state: KeyState | None = None  # the Keymap's Key State, None if stateless
    via: BindingVia = "keymap"
    file: str | None = None
    layer: Layer | None = None
    line: int | None = None
    path: tuple[MountStep, ...] = ()
    offered_by: str | None = None

    @property
    def keyspace(self) -> Keyspace | None:
        return self.path[-1].keyspace if self.path else None


@dataclass(frozen=True, slots=True)
class Hidden:
    """A tombstone (``Keymap.hide``), in ``KeyResolver.bindings`` (every
    binding listed after it is hidden by it) and ``KeymapInfo.hidden``.
    ``keys`` is the sequence it was written at, which may be a proper
    prefix of the one looked up."""

    keys: KeySequence
    owner: str
    scope: ScopeRef
    state: KeyState | None
    layer: Layer
    file: str | None = None
    line: int | None = None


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
    bindings are under it. A prefix that is a ``KeyMount`` names its
    ``keyspace`` and has its ``label`` (the mount's, else the keyspace's);
    a plain prefix has neither. A bound chord's label is ``bound.label``,
    its command's.
    """

    chord: KeyChord
    bound: Bound | None
    under: int = 0
    label: str | None = None
    keyspace: Keyspace | None = None


@dataclass(frozen=True, slots=True)
class BindSite:
    """One place that binds a Command (``KeyResolver.binds``): the binding,
    its Keymap, and where config code bound it, as in ``Bound``. ``keys`` is
    what that Keymap holds, so in a Keyspace it leaves out the mount's keys."""

    keys: KeySequence
    owner: str
    scope: ScopeRef
    state: KeyState | None
    keyspace: Keyspace | None
    offered_by: str | None = None
    file: str | None = None
    line: int | None = None


@dataclass(frozen=True, slots=True)
class KeymapInfo:
    """One owner's Keymap at one Scope, as bound: what ``describe-*``
    commands list. ``file`` names the user config file of each binding,
    as ``Bound.file`` does, and ``offered`` the Plugin whose offer bound
    it (``Bound.offered_by``). ``hidden`` holds its tombstones
    (``Keymap.hide``)."""

    owner: str
    state: KeyState | None
    bindings: tuple[tuple[KeyBind, str | None], ...]
    mounts: tuple[KeyMount, ...]
    default: str | None
    default_keys: DefaultKeys = "text"
    hidden: tuple[Hidden, ...] = ()
    keyspace: Keyspace | None = None
    offered: tuple[str | None, ...] = ()  # each binding's offering Plugin, in ``bindings`` order


class KeyResolver(Protocol):
    """Keymap lookup. ``at`` (see ``At``) is what keys are looked up for,
    usually a View; its Scope path gives the stack, and None means GLOBAL
    alone. ``state`` is passed separately (None: stateless
    Keymaps only), so a caller can ask about a Key State the View isn't in.

    Lookups walk the stack (see ``Layer``) one *stack position* at a time.
    A stack position is one Scope on the path and one Layer at it, holding
    that Layer's Keymaps for ``state`` (when set), then its stateless ones.
    Positions go Scope by Scope, innermost first, and within a Scope Layer
    by Layer, highest first. So a narrower Scope beats a higher Layer, a
    higher Layer beats Key State (the user's stateless binding beats a
    Plugin's state Keymap at the same Scope, and so applies in every Key
    State), and Key State decides only within one Layer.

    Within a stack position, Keymaps are in Plugin rank (``Layer``): the Plugin
    enabled last first, a Plugin's sub-owners (``Registrar.child``,
    Extension instances) before its own, the newest first. Rank is fixed,
    never the order Keymaps happened to be made or bound. Within one
    owner, a later ``bind`` replaces an earlier one.
    """

    def resolve(self, seq: KeySequence, at: At, state: KeyState | None = None) -> KeyResolution:
        """Check stack positions in order (see the class docstring). Each DIRECTORY
        and BUFFER_TYPE Scope on the path is its own Scope, innermost
        directory first and a type's before its parent's, so a nearer
        Scope overrides what it inherits.

        At each stack position, the first Keymap in rank that has ``seq`` as an
        exact binding or as a proper prefix of one, or that has a tombstone
        (``Keymap.hide``) at ``seq`` or at a proper prefix of it, decides
        it (Bound, Prefix or Unbound). A ``KeyMount`` at a proper prefix
        ``p`` of ``seq`` resolves the rest of ``seq`` in its Keyspace, the
        same way along the same Scope path (a narrower Scope's binding in
        the Keyspace wins), and decides if that is Bound or Prefix; if the
        Keyspace leaves it Unbound, the search goes on. A mount exactly at
        ``seq`` makes it a Prefix. An include (``()`` keys) is checked
        after its Keymap's own keys. Failing that, for a single chord, the first
        Keymap in rank with a default that takes it (any printable chord,
        or any non-mouse chord for ``keys="all"``) gives
        ``Bound(via="default")``. The first stack position that decides
        wins, so a default taking every key shadows every later one.

        For a key, the core passes the active View and its Key State.
        For a mouse key it passes the View the key targets
        (``MouseTarget.view``), so a click on an unfocusable View, such as
        a tab bar, acts on what was clicked.
        """
        ...

    def default(self, at: At, state: KeyState | None = None) -> Bound | None:
        """The default at the first stack position, in the order above, that has one:
        what committed text runs.
        """
        ...

    def describe(self, prefix: KeySequence, at: At, state: KeyState | None = None) -> Sequence[KeyChoice]:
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

    def where_is(self, command: str | CommandRef[..., Any], at: At, state: KeyState | None = None) -> Sequence[KeySequence]:
        """Sequences that resolve to ``command`` here (for command-describe),
        through mounts too: a binding in ``FILE`` mounted under ``SPC f``
        and ``M-SPC f`` is found at both."""
        ...

    def binds(self, command: str | CommandRef[..., Any]) -> Sequence[BindSite]:
        """Every binding of ``command`` in any Keymap, whether or not a View
        reaches it: where to look to change its keys. ``where_is`` gives the
        keys that run it at a View."""
        ...

    def keymaps(self, scope: ScopeRef | BufferType) -> Sequence[KeymapInfo]:
        """Every Keymap at the one Scope ``scope`` that binds, mounts,
        defaults or hides anything: root ones for every Key State
        (stateless first, then each state's by name), then each Keyspace's
        by name, each group in stack order (Layer, highest first, then
        rank; see the class docstring).
        For a Buffer Type that includes what waits for it to be registered
        (``Registrar.at``). Takes time in proportion to what it lists.
        """
        ...

    def bindings(self, seq: KeySequence, at: At, state: KeyState | None = None) -> Sequence[Bound | Hidden]:
        """Every exact binding of ``seq`` and every tombstone at ``seq`` or
        a proper prefix of it along ``at``'s path, through mounts as
        ``resolve`` crosses them, Transient Keymaps left out, in the order
        ``resolve`` checks them: the stack, top first.
        The first Bound runs unless ``resolve`` decides earlier, as a
        prefix, by a default or by a Hidden; the rest are shadowed, and
        everything after a Hidden is hidden. For key-describe and which-key
        to show what a binding hides. Empty when nothing binds or hides
        ``seq``.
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
    state: KeyState | None
    pending: Pending
    transients: tuple[TransientInfo, ...]  # newest first
    passing_through: EmbedInstance | None
    choices: tuple[KeyChoice, ...]
    default: Bound | None


class Keyboard(Protocol):
    """One Client's keyboard (see the module docstring for the order input
    takes through it).
    """

    def transient(
        self,
        *binds: KeyBind,
        default: NoArgs[Any] | str | Callable[..., object] | None = None,
        once: bool = False,
        label: str | None = None,
        on_end: Callable[[EndReason], None] | None = None,
    ) -> TransientKeymap:
        """Push a Transient Keymap, like Emacs ``set-transient-map``, used by
        incremental search, C-u, vim's ``f``/``r`` and similar commands.
        Each ``KeyBind`` is a single chord, mouse chords allowed; a longer
        one raises ValueError, and a later one replaces an earlier one for
        the same chord. ``default`` (see ``command_name``) runs for a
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
        (a prompt opening included), its View's Key State changing or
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

    def where_is(self, command: str | CommandRef[..., Any]) -> Sequence[KeySequence]:
        """Sequences that run ``command`` now, Transient Keymaps' chords included."""
        ...


def mount_trail(bound: Bound, keys: KeySequence) -> str:
    """How ``keys`` reached ``bound``, innermost first, e.g.
    ``findandpick -> FILE (init.py:12) <- f in LEADER (init.py:20) <- SPC @NORMAL (init.py:15) = SPC f f``:
    who offered (else bound) the binding and the Keymap holding it, then each mount crossed and where it
    was bound."""

    def site(file: str | None, line: int | None) -> str:
        return f" ({file}{'' if line is None else f':{line}'})" if file else ""

    path = bound.path
    home = (bound.keyspace.name.upper() if bound.keyspace is not None
            else f"@{bound.state.name.upper()}" if bound.state is not None else "root")
    parts = [f"{bound.offered_by or bound.owner} -> {home}{site(bound.file, bound.line)}"]
    for i in range(len(path) - 1, -1, -1):
        step = path[i]
        mounted = format_keys(step.keys) if step.keys else "(included)"
        held = (f" in {path[i - 1].keyspace.name.upper()}" if i
                else f" @{step.state.name.upper()}" if step.state is not None else "")
        parts.append(f"<- {mounted}{held}{site(step.file, step.line)}")
    return " ".join(parts) + f" = {format_keys(keys)}"
