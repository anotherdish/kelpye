"""Why a face looks the way it does: the provenance of each field of a
resolved style, for ``describe-face`` and for agents (``PluginApi.faces``).

The rules being explained are in ui/style.py (how a face stack resolves,
how palette keys are looked up) and config/settings.py (whose value of a
Setting wins).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from kelpye.interfaces.config.scope import At, Provenance
from kelpye.interfaces.ui.client import ResolvedStyle
from kelpye.interfaces.ui.style import Face, PaletteKey

type StyleField = Literal["fg", "bg", "bold", "italic", "underline", "reverse", "underline_style",
                          "underline_color"]


@dataclass(frozen=True, slots=True)
class FieldSource:
    """Where one field of the resolved style came from.

    - ``value``: the field's value as resolved: a ``"#rrggbb"`` colour for
      ``fg``, ``bg`` and ``underline_color``, a bool for the flags, an
      ``UnderlineStyle`` for ``underline_style``.
    - ``face``: the face in the chain whose value set it; ``provenance``:
      who set that face's value (``Settings.resolve`` of ``face.<face>``).
    - ``key`` and ``key_provenance``: for a colour the face gave as a
      palette key, the key and who set that key in ``ui.palette`` (its
      ``Resolved.keys`` entry, e.g. a theme preset in the ``configured``
      Layer); both None for a hex colour or a flag.
    """

    field: StyleField
    value: str | bool
    face: Face
    provenance: Provenance
    key: PaletteKey | None = None
    key_provenance: Provenance | None = None


@dataclass(frozen=True, slots=True)
class FaceExplanation:
    """How ``face`` resolves at one place.

    - ``style``: exactly what a Frame draws for the face stack ``(face,)``
      at that place, over the base face ``default``.
    - ``chain``: every face that was applied, in application order (lowest
      priority first): ``default``, then each face's ``inherit`` faces
      before the face itself, with repeats and the core-only faces left out.
      A face nobody declared is still listed.
    - ``fields``: one entry per field some face in ``chain`` set, the one
      that won; a field no face set is absent (it stays at its fallback).
    - ``missing_keys``: (face, key) for every palette key a face in
      ``chain`` named that ``ui.palette`` lacks at that place, so the field
      contributed nothing.
    - ``declared``: whether ``face`` itself is declared.
    - ``fallback``: whether a colour of ``face.default`` was still unset
      after the palette, so the built-in palette's was used.
    """

    face: Face
    style: ResolvedStyle
    chain: tuple[Face, ...]
    fields: tuple[FieldSource, ...]
    missing_keys: tuple[tuple[Face, PaletteKey], ...]
    declared: bool
    fallback: bool = False


class Faces(Protocol):
    def explain(self, face: Face, at: At = None) -> FaceExplanation:
        """Explain ``face`` as drawn at ``at``'s Scope path (``At``: a View
        reads its own Scope path, None reads GLOBAL). Read-only. A core-only
        face (``owner-label``, ``view-border-agent``) is explained as any
        Plugin's stack would draw it: left out, so ``chain`` is
        ``("default",)``.

        ``describe-face`` shows this. For a core-only face it says instead
        that the face is the core's own: it takes only ``"#rrggbb"``, only
        its GLOBAL value counts, and the core draws it over the built-in
        palette, kept visible by a minimum contrast (ui/chrome.py).
        """
        ...
