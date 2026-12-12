"""The base font and the Cell size (ADR 0014).

A Cell is the width of "M" and the font's line spacing, each rounded to
whole device pixels, so fractional scaling leaves no seams between rows or
columns. Each font variant gets letter spacing that makes its advance
exactly one Cell, so a run of single-Cell text is drawn in one call and
still lands on the grid. A family the system doesn't have is replaced by
the system's fixed-pitch font, and ``substituted`` names it so the window
can say so.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from PySide6.QtGui import QFont, QFontDatabase, QFontMetricsF

MIN_POINTS, MAX_POINTS = 4.0, 96.0
GENERIC = frozenset({"monospace", "mono", "fixed"})
"""Family names that mean "the system's monospace font"."""


@dataclass(eq=False)
class Metrics:
    family: str
    size: float
    scale: float
    cell_w: float
    cell_h: float
    baseline: float  # from a row's top
    substituted: str | None  # the family asked for, when it was replaced
    _base: QFont
    _fonts: dict[tuple[bool, bool, bool], QFont] = field(default_factory=dict)

    @property
    def key(self) -> tuple[str, float, float]:
        return self.family, self.size, self.scale

    def font(self, bold: bool = False, italic: bool = False, underline: bool = False) -> QFont:
        """The variant, spaced so each character advances one Cell."""
        k = (bold, italic, underline)
        font = self._fonts.get(k)
        if font is None:
            font = QFont(self._base)
            font.setBold(bold)
            font.setItalic(italic)
            font.setUnderline(underline)
            advance = QFontMetricsF(font).horizontalAdvance("M")
            font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, self.cell_w - advance)
            self._fonts[k] = font
        return font


def metrics(family: str, size: float, scale: float) -> Metrics:
    size = min(max(size if math.isfinite(size) else 11.0, MIN_POINTS), MAX_POINTS)
    scale = scale if math.isfinite(scale) and scale > 0 else 1.0
    substituted = None
    if family.lower() in GENERIC or QFontDatabase.hasFamily(family):
        font = QFont(family)
    else:
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        substituted = family
    font.setStyleHint(QFont.StyleHint.TypeWriter)
    font.setFixedPitch(True)
    font.setKerning(False)
    font.setPointSizeF(size)
    fm = QFontMetricsF(font)
    cell_w = max(round(fm.horizontalAdvance("M") * scale), 1) / scale
    cell_h = max(round(fm.lineSpacing() * scale), 1) / scale
    baseline = round((fm.ascent() + (cell_h - fm.lineSpacing()) / 2) * scale) / scale
    return Metrics(family, size, scale, cell_w, cell_h, baseline, substituted, font)
