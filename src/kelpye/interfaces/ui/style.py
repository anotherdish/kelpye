"""Faces, Palette Keys and the styles they resolve to. How things look is
decided in the core, from Settings, so Python controls it and Clients only
draw.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

type Face = str
"""A semantic style name such as ``"keyword"``.

Each face is a Setting named ``"face.<name>"`` holding a ``Style`` (declare
one with ``core_settings.face``). Like any Setting it resolves through the
Scope chain, so a face can differ per directory, Buffer Type, Buffer or View. A face
nobody declared contributes nothing.

A face's colours name palette keys or hex. A Plugin's faces should
inherit the core's role faces (``accent``, ``muted`` ...) and name palette
keys, so a theme restyles them through the palette. A Plugin shouldn't
write hex faces at Scopes narrower than GLOBAL: a narrower value beats
the theme's GLOBAL one, so that face would ignore every theme.

``"owner-label"`` and ``"view-border-agent"`` are reserved: only the core
draws with them (see ``Registrar.child`` and ui/chrome.py), and they are
ignored in any ``StyledRun``, Decoration or ``inherit`` list.
"""

type PaletteKey = str
"""A named colour of the palette, such as ``"base-0"`` or ``"blue"``:
``PALETTE_KEY``, so it never starts with ``"#"`` and never looks like a hex
colour. The ``ui.palette`` Setting (``core_settings.PALETTE``) maps keys
to ``"#rrggbb"``; a theme sets the palette, and faces name keys, so one
palette restyles every face built on it.
"""

PALETTE_KEY = re.compile(r"(?=[a-z0-9-]{1,32}\Z)[a-z][a-z0-9]*(?:-[a-z0-9]+)*\Z")
"""What a ``PaletteKey`` matches: at most 32 characters, lowercase words of
letters and digits joined by single hyphens, starting with a letter."""

HEX_COLOUR = re.compile(r"#[0-9a-fA-F]{6}\Z")
"""What a colour, ``"#rrggbb"`` in either case, matches."""

_FACE = re.compile(r"[a-z0-9][a-z0-9.-]*\Z")


class UnderlineStyle(StrEnum):
    """How an underline is drawn. A Client that can't draw one draws STRAIGHT."""

    STRAIGHT = "straight"
    CURLY = "curly"  # e.g. under a diagnostic


@dataclass(frozen=True, slots=True)
class Style:
    """How a face is drawn.

    - ``fg`` and ``bg`` are a colour, ``"#rrggbb"``, or a ``PaletteKey``.
      Only the shape is checked here. A key is looked up in ``ui.palette``
      resolved at the same Scope path as the face itself; a key that
      palette lacks contributes nothing, as if the field were None. The
      resolved style (``client.ResolvedStyle``) always holds hex, so Clients
      never see keys; fitting colours to a terminal's depth is the
      Client's job.
    - Every field is three-state: None means "take it from below". So a
      face can turn bold off with ``bold=False``.
    - ``underline_style`` and ``underline_color`` (a colour or key, None:
      the fg) shape the underline; they draw nothing without ``underline``.
    - ``inherit`` names faces this one builds on, lowest priority first.
      Cycles are cut at the first repeat.

    Raises ValueError for a bad colour or key, flag or face name.
    """

    fg: str | None = None
    bg: str | None = None
    bold: bool | None = None
    italic: bool | None = None
    underline: bool | None = None
    reverse: bool | None = None
    underline_style: UnderlineStyle | None = None
    underline_color: str | None = None
    inherit: tuple[Face, ...] = ()

    def __post_init__(self) -> None:
        for colour in (self.fg, self.bg, self.underline_color):
            if colour is not None and not (
                isinstance(colour, str) and (HEX_COLOUR.match(colour) or PALETTE_KEY.match(colour))
            ):
                raise ValueError(f"not a colour or palette key: {colour!r:.40}")
        for flag in (self.bold, self.italic, self.underline, self.reverse):
            if flag is not None and not isinstance(flag, bool):
                raise ValueError(f"not a boolean: {flag!r}")
        if self.underline_style is not None and not isinstance(self.underline_style, UnderlineStyle):
            raise ValueError(f"not an UnderlineStyle: {self.underline_style!r:.40}")
        if not isinstance(self.inherit, tuple) or not all(
            isinstance(f, str) and _FACE.match(f) for f in self.inherit
        ):
            raise ValueError(f"not a tuple of face names: {self.inherit!r}")


@dataclass(frozen=True, slots=True)
class StyledRun:
    """``text`` drawn with the given faces, listed lowest priority first.

    The core resolves the stack to one concrete style: start from the
    View's base face, then apply each face (its ``inherit`` faces first),
    each non-None field replacing the one below.
    """

    text: str
    faces: tuple[Face, ...] = ()
