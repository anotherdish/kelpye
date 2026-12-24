"""The public contract of the bundled ``evil`` Plugin: vim's
modal editing as View Types, commands and registers.

Everything evil does is a command with typed arguments (``evil-operator-apply``,
``evil-ex``, ``evil-macro-execute`` ...), so an agent drives it without
keys. This module holds what other Plugins see: register values, the
``evil`` Service for registers and marks, and evil's Events.

In a prompt View evil keeps vim's states: the prompt opens in insert
state and ESC leaves for normal state, where ``j``/``k`` move the
selection, ``ESC``/``q`` cancel and motions and operators edit the input
line. Keys that would reach beyond the prompt (the leader, ``:``, ``/``,
``@``, windows, visual and emacs state) do nothing there. Prompt input is
never recorded for ``.``. A secret prompt's input never reaches a
register, registers aren't pasted into it, and case changes (which would
write its masks back) refuse.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from kelpye.interfaces.runtime.events import Event, ViewEvent
from kelpye.interfaces.text.buffer import BufferId
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.keymap import KeyBindGroup
from kelpye.interfaces.ui.view_type import INPUT, ViewType

EVIL = ViewType("evil", parent=INPUT, doc="vim's modal editing: a View in any of evil's states.")
NORMAL = ViewType("normal", "normal", parent=EVIL, doc="Keys move and edit.")
INSERT = ViewType("insert", "insert", parent=EVIL, doc="Typing inserts.")
VISUAL = ViewType("visual", "visual", parent=EVIL, doc="Motions extend the selection.")
OPERATOR_PENDING = ViewType("operator-pending", "operator-pending", parent=EVIL, doc="An operator waits for its motion.")
EMACS = ViewType("emacs", "emacs", parent=EVIL, doc="Typing inserts, with Emacs's keys.")
VIEW_TYPES = (EVIL, NORMAL, INSERT, VISUAL, OPERATOR_PENDING, EMACS)
"""evil's View Types. evil sets ``ui.initial_view_types`` to ``NORMAL`` at
GLOBAL and to ``INSERT`` at ``PROMPT``; the core's None at ``SPECIAL``
keeps evil out of owned types such as the repl's Console. evil binds Keymaps
only at these and acts only on Views in ``EVIL``: its Middleware and
Subscriptions leave every other View alone, one in ``LIVE_INPUT`` included."""
CTL_X = KeyBindGroup("ctl-x", "C-x", "Emacs's C-x keys: save, find file, switch buffer, windows.")


class MotionKind(StrEnum):
    """How an operator treats a motion's range (vim ``:help exclusive``)."""

    EXCLUSIVE = "exclusive"
    INCLUSIVE = "inclusive"
    LINEWISE = "linewise"


type RegisterKind = Literal["char", "line"]
type RegisterOrigin = Literal["yank", "delete", "record", "set", "clipboard"]


@dataclass(frozen=True, slots=True)
class RegisterValue:
    """What a register holds: one text per Selection it was taken from.

    ``writer`` is the actor that wrote it and ``origin`` how, so a macro
    written by someone else, or taken from the system clipboard, can be
    recognised before its keys run.
    """

    texts: tuple[str, ...]
    kind: RegisterKind
    writer: str
    origin: RegisterOrigin

    @property
    def text(self) -> str:
        return "\n".join(self.texts)


@dataclass(frozen=True, slots=True)
class Mark:
    """A mark and where it is. ``position`` follows edits to ``buffer``."""

    name: str
    buffer: BufferId
    position: Position


class Evil(ABC):
    """The ``evil`` Service: registers and marks, as stored. Nothing here
    reads the system clipboard."""

    @abstractmethod
    def register(self, name: str) -> RegisterValue | None:
        """The value of register ``name`` as stored, without reading the
        clipboard. Raises ValueError for a name evil doesn't have."""
        ...

    @abstractmethod
    def set_register(self, name: str, value: RegisterValue) -> None:
        """Write register ``name`` (uppercase appends, ``_`` discards).
        Publishes ``RegisterChanged``. Raises ValueError for a read-only or
        unknown name."""
        ...

    @abstractmethod
    def registers(self) -> Mapping[str, RegisterValue]:
        """Every register that holds a value, as stored: ``"`` is what evil
        last stored, not the clipboard's text."""
        ...

    @abstractmethod
    def clear_register(self, name: str) -> None:
        """Empty register ``name`` (either case of a letter; ``+``/``*`` clear
        the stored ``"``, never the clipboard). Publishes nothing. Raises
        ValueError for a read-only or unknown name."""
        ...

    @abstractmethod
    def marks(self, buffer: BufferId) -> Sequence[Mark]:
        """``buffer``'s own marks (``a``-``z`` and evil's ``< > [ ] . ^``),
        then every global mark (``A``-``Z``) in an open Buffer, each group
        in name order, as ``:marks`` lists them."""
        ...

    @abstractmethod
    def delete_mark(self, buffer: BufferId, name: str) -> None:
        """Delete mark ``name``: a global mark wherever it is, else
        ``buffer``'s. Does nothing if it isn't set. Raises ValueError for a
        name that isn't a mark."""
        ...


@dataclass(frozen=True, kw_only=True)
class RegisterChanged(Event):
    """Register ``name`` was written by ``source``. Carries no text."""

    name: str
    kind: RegisterKind
    origin: RegisterOrigin


@dataclass(frozen=True, kw_only=True)
class MacroRecording(ViewEvent):
    """Recording keys into ``register`` started on ``view``'s Client, or
    stopped (``register`` None). For mode lines."""

    register: str | None


@dataclass(frozen=True, kw_only=True)
class SearchChanged(ViewEvent):
    """Search highlights in ``view`` were shown (``active``) or cleared."""

    active: bool


def register_names() -> Sequence[str]:
    """Every register name evil knows, in ``:registers`` order."""
    return ('"', "0", *"123456789", "-", *"abcdefghijklmnopqrstuvwxyz", "+", "*", "_", "/", ":", ".", "%")
