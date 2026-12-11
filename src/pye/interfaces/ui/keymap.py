"""Keys, Keymaps and per-Client keyboard input (CONTEXT.md).

``parse_keys`` and ``format_keys`` are shared value behaviour, implemented in
this module.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import IntFlag
from typing import TYPE_CHECKING, Protocol

from pye.interfaces.config.scope import Provenance, ScopePath

if TYPE_CHECKING:
    from pye.interfaces.ui.embed import EmbedInstance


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

    For printable characters, SHIFT is folded into ``key`` ("X", not shift+x).
    ``C-i`` and ``tab`` are distinct chords.

    Mouse input uses the same type, so it is bound in Keymaps like any key.
    The mouse keys, for buttons 1 (left), 2 (middle) and 3 (right), are:

    - ``"mouse-1"``: button pressed
    - ``"mouse-1-drag"``: pointer moved to another cell with the button held
    - ``"mouse-1-release"``: button released
    - ``"wheel-up"``, ``"wheel-down"``, ``"wheel-left"``, ``"wheel-right"``
    """

    key: str
    mods: Mod = Mod.NONE

    @property
    def printable(self) -> bool:
        """True for a single character with no modifiers other than SHIFT."""
        return len(self.key) == 1 and not (self.mods & ~Mod.SHIFT)


@dataclass(frozen=True, slots=True)
class Key:
    """One key press from a Client. ``text`` is what the key produces, if anything."""

    chord: KeyChord
    text: str | None = None


type KeySequence = tuple[KeyChord, ...]


def parse_keys(spec: str) -> KeySequence:
    """Parse Emacs key notation such as ``"C-x C-f"``, ``"M-<f5>"``, ``"C-M-%"`` or ``"s-<return>"``.

    Prefixes are C-, M-, S-, s- (super) and H-. Named keys go in ``<...>``,
    including mouse keys such as ``"<mouse-1>"`` or ``"C-<wheel-up>"``.
    ``"TAB"``, ``"RET"``, ``"ESC"``, ``"SPC"`` and ``"DEL"`` are accepted
    as aliases. Raises ValueError for invalid notation.
    """
    raise NotImplementedError


def format_keys(seq: KeySequence) -> str:
    """The inverse of ``parse_keys``, in canonical modifier order C- M- S- s- H-."""
    raise NotImplementedError


class Keymap(Protocol):
    """One Plugin's or Extension's bindings at one Scope. Removed with its owner."""

    def bind(self, keys: str | KeySequence, command: str) -> None:
        """Bind to a command *name*, which is resolved when the key is pressed.

        Every proper prefix of ``keys`` becomes a prefix key. Raises
        ValueError if that would conflict with an existing full binding in
        this Keymap.
        """
        ...

    def unbind(self, keys: str | KeySequence) -> None: ...

    def set_default(self, command: str | None) -> None:
        """The command to run for a single printable chord that this Keymap
        doesn't bind. The editing plugin uses this for self-insert.
        """
        ...


@dataclass(frozen=True, slots=True)
class Bound:
    command: str
    provenance: Provenance


@dataclass(frozen=True, slots=True)
class Prefix:
    """The sequence so far is a prefix of longer bindings; wait for more keys."""


@dataclass(frozen=True, slots=True)
class Unbound:
    """Nothing handles the sequence. It is reported and otherwise ignored."""


type KeyResolution = Bound | Prefix | Unbound


class KeyResolver(Protocol):
    def resolve(self, seq: KeySequence, at: ScopePath) -> KeyResolution:
        """Check each Scope in ``at`` from most specific to least. Within a
        Scope, Keymaps are checked newest first.

        For a key, the core passes the active View's Scope. For a mouse key
        it passes the Scope of the View under the pointer, so a click acts
        on what was clicked without that View needing focus.

        At each Scope, try in order: an exact binding, then a prefix, then
        (for a single printable chord) a default. The first Scope that gives
        any of these wins.
        """
        ...

    def bindings_under(self, prefix: KeySequence, at: ScopePath) -> Mapping[KeySequence, Bound]:
        """Every binding that starts with ``prefix`` and isn't shadowed at
        this Scope path, keyed by its full sequence (for which-key).
        """
        ...

    def bindings_for(self, command: str, at: ScopePath) -> Sequence[KeySequence]:
        """Sequences that reach ``command`` at this Scope path and aren't shadowed (for describe-command)."""
        ...


class KeyCapture(Protocol):
    def end(self) -> None:
        """Remove the capture and call its ``on_end``. Calling it twice does nothing."""
        ...


class Keyboard(Protocol):
    """One Client's keyboard. Captures are checked before the Scope chain.

    C-g is offered to the newest capture first, so isearch can bind it to
    restore the cursor. If no capture binds it, all captures end and C-g
    cancels the running command (see ui/client.py).
    """

    def capture(
        self,
        bindings: Mapping[str | KeySequence, str],
        *,
        default: str | None = None,
        on_end: Callable[[], None] | None = None,
    ) -> KeyCapture:
        """Take over keys temporarily, like Emacs ``set-transient-map``.

        Captures form a stack, and the newest is checked first. A key that
        the capture neither binds nor handles with ``default`` (for printable
        chords) ends the capture, and is then dispatched normally. Used by
        isearch, the C-u prefix and similar modal commands.

        The capture ends when its owner goes away (see ``Registrar``).
        """
        ...

    def set_prefix(self, n: int | None) -> None:
        """Set the prefix argument for the next command run from a key."""
        ...

    def pass_through(self, instance: EmbedInstance) -> None:
        """Enter Pass-through: this Client's keys go to ``instance``, not
        to captures or Keymaps, until it ends. Its View becomes active.

        It ends when the user presses a chord in
        ``core_settings.PASS_THROUGH_ESCAPE`` or C-g, on
        ``end_pass_through``, when another View is focused, or when the
        instance goes away. The chord that ends it is consumed.

        Where the keys go depends on the Embed: into the web view of a Page
        or Browser, or to ``ScreencastHandler.on_input`` for a Screencast.

        While it lasts, the core draws a title row on the instance's View
        saying that keys are going to the Embed and which chord ends it.
        The row is outside the Embed, so an Embed can't hide it or fake
        that Pass-through has ended.

        Raises ValueError for an Image, for a Page without ``keys``, or if
        the instance isn't in this Client's Layout. Raises PermissionError
        when called by a labelled owner: only the user enters Pass-through.
        """
        ...

    @property
    def passing_through(self) -> EmbedInstance | None: ...

    def end_pass_through(self) -> None:
        """Does nothing when Pass-through isn't active."""
        ...

    async def read_key(self) -> Key:
        """Wait for the next key, which is consumed and not dispatched.
        Raises PromptCancelled on C-g.
        """
        ...
