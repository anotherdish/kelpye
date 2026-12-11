"""Faces and the styles they resolve to. How things look is decided in the
core, from Settings, so Python controls it and Clients only draw.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

type Face = str
"""A semantic style name such as ``"keyword"``.

Each face is a Setting named ``"face.<name>"`` holding a ``Style`` (declare
one with ``core_settings.face``). Like any Setting it resolves through the
Scope chain, so a face can differ per Workspace, Buffer or View. A face
nobody declared contributes nothing.

``"owner-label"`` is reserved: only the core draws with it (see
``Registrar.child``), and it is ignored in any ``StyledRun``, Decoration or
``inherit`` list.
"""

ANSI_COLORS = frozenset(
    {"black", "red", "green", "yellow", "blue", "magenta", "cyan", "white"}
    | {f"bright-{c}" for c in ("black", "red", "green", "yellow", "blue", "magenta", "cyan", "white")}
)
_HEX = re.compile(r"#[0-9a-fA-F]{6}\Z")
_FACE = re.compile(r"[a-z0-9][a-z0-9.-]*\Z")


@dataclass(frozen=True, slots=True)
class Style:
    """How a face is drawn.

    - A colour is ``"#rrggbb"`` or a name from ``ANSI_COLORS``.
    - Every field is three-state: None means "take it from below". So a
      face can turn bold off with ``bold=False``.
    - ``inherit`` names faces this one builds on, lowest priority first.
      Cycles are cut at the first repeat.

    Raises ValueError for a bad colour, flag or face name.
    """

    fg: str | None = None
    bg: str | None = None
    bold: bool | None = None
    italic: bool | None = None
    underline: bool | None = None
    reverse: bool | None = None
    inherit: tuple[Face, ...] = ()

    def __post_init__(self) -> None:
        for colour in (self.fg, self.bg):
            if colour is not None and colour not in ANSI_COLORS and not _HEX.match(colour):
                raise ValueError(f"not a colour: {colour!r}")
        for flag in (self.bold, self.italic, self.underline, self.reverse):
            if flag is not None and not isinstance(flag, bool):
                raise ValueError(f"not a boolean: {flag!r}")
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
