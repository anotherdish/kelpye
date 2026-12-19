"""Faces to concrete styles, and a Frame's style table (ui/style.py).

A face stack resolves from ``face.default`` up: the View's base face, then
each face of the stack, each face's ``inherit`` list before the face
itself, every non-None field replacing the one below. ``reverse`` swaps the
colours once the stack is resolved. Each face, and the ``ui.palette`` its
keys are looked up in, is read through the Scope path it is drawn in, so
faces can differ per Workspace, Buffer or View. A face nobody declared, and
a key the palette lacks, contribute nothing; colours ``face.default`` leaves
unset come from the built-in palette. Styles only ever hold hex.

``owner-label`` and ``view-border-agent`` are the core's own: they are
stripped from any stack a Plugin supplies (``plain``) and ignored in
``inherit`` lists. The core draws labels with ``label_style`` and agent
Outlines with ``agent_border_style`` (ui/chrome.py), each read globally,
over the built-in palette, and kept at ``MIN_CONTRAST``.

``unsafe`` marks text-safety markers (caret notation, ``<U+...>``), so the
core draws it with ``unsafe_style``, which never looks the same as the text
around it: where the two would match (``unsafe`` reverses, and so does the
face it is drawn over, such as ``mode-line`` or ``selection``), or its
foreground would equal its background, the surrounding colours are swapped
instead.

A ``StyleTable`` lives for one Frame and caches each (stack, base, path).
``explain`` runs the same resolution, recording where each field came from
(ui/faces.py).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from kelpye.implementations.core.scopes import path_of_at
from kelpye.interfaces import core_settings
from kelpye.interfaces.config.scope import GLOBAL_PATH, At, Provenance, ScopePath
from kelpye.interfaces.config.settings import Resolved, Setting
from kelpye.interfaces.ui.chrome import MIN_CONTRAST
from kelpye.interfaces.ui.client import ResolvedStyle
from kelpye.interfaces.ui.embed import TermColor, TermStyle
from kelpye.interfaces.ui.faces import FaceExplanation, FieldSource, StyleField
from kelpye.interfaces.ui.style import HEX_COLOUR, Face, PaletteKey, Style, UnderlineStyle

if TYPE_CHECKING:
    from kelpye.implementations.core.core import Core

OWNER_LABEL = "owner-label"
VIEW_BORDER_AGENT = "view-border-agent"
_CORE_ONLY = frozenset({OWNER_LABEL, VIEW_BORDER_AGENT})
_FIELDS: tuple[StyleField, ...] = ("fg", "bg", "bold", "italic", "underline", "reverse", "underline_style",
                                   "underline_color")
_COLOURS: frozenset[StyleField] = frozenset({"fg", "bg", "underline_color"})
_BUILT_IN = core_settings.DEFAULT_PALETTE
_FALLBACK_FG: str = _BUILT_IN["base-5"]
_FALLBACK_BG: str = _BUILT_IN["base-0"]


def plain(faces: Iterable[Face]) -> tuple[Face, ...]:
    """``faces`` without the faces only the core draws with."""
    return tuple(f for f in faces if f not in _CORE_ONLY)


def contrast(a: str, b: str) -> float:
    """The WCAG 2 contrast ratio of two ``#rrggbb`` colours (ui/chrome.py)."""

    def luminance(c: str) -> float:
        def channel(v: int) -> float:
            s = v / 255
            return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

        r, g, b = (channel(int(c[i:i + 2], 16)) for i in (1, 3, 5))
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


@dataclasses.dataclass(slots=True)
class _Trace:
    """What ``explain`` records while a stack resolves: each field's last
    setter as (value, face, key), the faces applied and the keys missed."""

    chain: list[Face] = dataclasses.field(default_factory=list)
    fields: dict[StyleField, tuple[str | bool, Face, PaletteKey | None]] = dataclasses.field(default_factory=dict)
    missing: list[tuple[Face, PaletteKey]] = dataclasses.field(default_factory=list)
    fallback: bool = False


class StyleTable:
    """One Frame's styles. Index 0 is ``face.default`` read globally."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self.styles: list[ResolvedStyle] = []
        self._index: dict[ResolvedStyle, int] = {}
        self._cache: dict[tuple[Any, ...], int] = {}
        self._faces: dict[tuple[Face, ScopePath], Style | None] = {}
        self._palettes: dict[ScopePath, Resolved[Mapping[PaletteKey, str]]] = {}
        self.style((), GLOBAL_PATH)

    def _face(self, face: Face, path: ScopePath) -> Style | None:
        key = (face, path)
        if key not in self._faces:
            setting = self.core.settings.find(f"face.{face}")
            value = self.core.settings.get_path(setting, path) if setting is not None else None
            self._faces[key] = value if isinstance(value, Style) else None
        return self._faces[key]

    def _palette(self, path: ScopePath) -> Resolved[Mapping[PaletteKey, str]]:
        r = self._palettes.get(path)
        if r is None:
            r = self._palettes[path] = self.core.settings.resolve_path(core_settings.PALETTE, path)
        return r

    def _colour(self, colour: str, path: ScopePath) -> str | None:
        """``colour`` as hex: a palette key is looked up at ``path``; None if the palette lacks it."""
        return colour if HEX_COLOUR.match(colour) else self._palette(path).value.get(colour)

    def _apply(self, acc: dict[str, Any], face: Face, path: ScopePath, seen: set[Face],
               trace: _Trace | None = None) -> None:
        if face in seen or face in _CORE_ONLY:
            return
        seen.add(face)
        style = self._face(face, path)
        if style is not None:
            for parent in style.inherit:
                self._apply(acc, parent, path, seen, trace)
        if trace is not None and face not in trace.chain:
            trace.chain.append(face)
        if style is None:
            return
        for name in _FIELDS:
            value = getattr(style, name)
            key: PaletteKey | None = None
            if name in _COLOURS and value is not None:
                key = None if HEX_COLOUR.match(value) else value
                value = self._colour(value, path)
                if value is None and trace is not None and key is not None and (face, key) not in trace.missing:
                    trace.missing.append((face, key))
            if value is not None:
                acc[name] = value
                if trace is not None:
                    trace.fields[name] = (value, face, key)

    def _resolve(self, faces: tuple[Face, ...], path: ScopePath, base: Face | None,
                 trace: _Trace | None = None) -> ResolvedStyle:
        acc: dict[str, Any] = {"fg": _FALLBACK_FG, "bg": _FALLBACK_BG}
        for i, face in enumerate(("default", base, *faces) if base else ("default", *faces)):
            self._apply(acc, face, path, set(), trace)
            if i == 0 and trace is not None:
                trace.fallback = "fg" not in trace.fields or "bg" not in trace.fields
        return _finish(acc)

    def _add(self, style: ResolvedStyle) -> int:
        i = self._index.get(style)
        if i is None:
            i = self._index[style] = len(self.styles)
            self.styles.append(style)
        return i

    def style(self, faces: tuple[Face, ...], path: ScopePath, base: Face | None = None) -> int:
        """The table index for ``faces`` drawn over ``base`` in ``path``.
        ``owner-label`` in ``faces`` is ignored.
        """
        key = (faces, path, base)
        i = self._cache.get(key)
        if i is None:
            i = self._cache[key] = self._add(self._resolve(plain(faces), path, base))
        return i

    def explain(self, face: Face, path: ScopePath) -> FaceExplanation:
        """``Faces.explain`` (ui/faces.py): ``(face,)`` over ``default`` at ``path``, traced."""
        trace = _Trace()
        style = self._resolve(plain((face,)), path, None, trace)
        settings = self.core.settings
        keys = self._palette(path).keys or {}
        fields: list[FieldSource] = []
        for name, (value, by, key) in trace.fields.items():
            setting = settings.find(f"face.{by}")
            assert setting is not None  # only declared faces set fields
            provenance: Provenance = settings.resolve_path(setting, path).provenance
            fields.append(FieldSource(name, value, by, provenance, key, keys.get(key) if key is not None else None))
        return FaceExplanation(face, style, tuple(trace.chain), tuple(fields), tuple(trace.missing),
                               settings.find(f"face.{face}") is not None, trace.fallback)

    def unsafe_style(self, faces: tuple[Face, ...], path: ScopePath, base: Face | None = None) -> int:
        """The style for a text-safety marker inside text drawn with
        ``faces`` over ``base``: ``unsafe`` on top, never the same as the
        text around it and never with the foreground equal to the background.
        """
        key = ("<unsafe>", faces, path, base)
        i = self._cache.get(key)
        if i is None:
            around = self._resolve(plain(faces), path, base)
            style = self._resolve((*plain(faces), "unsafe"), path, base)
            if style == around or style.fg == style.bg:
                fg, bg = (around.bg, around.fg) if around.fg != around.bg else (_FALLBACK_BG, _FALLBACK_FG)
                style = dataclasses.replace(style, fg=fg, bg=bg)
            i = self._cache[key] = self._add(style)
        return i

    def terminal(self, style: TermStyle, path: ScopePath, base: Face) -> int:
        """The table index for a Terminal Embed's ``style`` drawn over
        ``base`` (ui/embed.py ``TermColor``): an ANSI colour is the fg of
        ``terminal.ansi-<n>``, hex is kept, None is the base face's colour;
        ``reverse`` swaps them, then ``terminal.link`` is drawn over a link.
        """
        key = ("<terminal>", style, path, base)
        i = self._cache.get(key)
        if i is None:
            under = self._resolve((), path, base)
            acc: dict[str, Any] = {
                "fg": self._term_colour(style.fg, path, under.fg),
                "bg": self._term_colour(style.bg, path, under.bg),
                "bold": style.bold or under.bold,
                "italic": style.italic or under.italic,
                "underline": style.underline or under.underline,
                "reverse": style.reverse,
            }
            resolved = _finish(acc)
            if style.link:
                link: dict[str, Any] = {"fg": resolved.fg, "bg": resolved.bg, "bold": resolved.bold,
                                        "italic": resolved.italic, "underline": resolved.underline}
                self._apply(link, "terminal.link", path, set())
                resolved = _finish(link)
            i = self._cache[key] = self._add(resolved)
        return i

    def _term_colour(self, colour: TermColor, path: ScopePath, default: str) -> str:
        if colour is None:
            return default
        if isinstance(colour, str):
            return colour
        acc: dict[str, Any] = {}
        self._apply(acc, f"terminal.ansi-{colour}", path, set())
        fg = acc.get("fg")
        if isinstance(fg, str):
            return fg
        declared = core_settings.FACE_TERMINAL_ANSI[colour].default.fg
        return (self._colour(declared, path) if declared is not None else None) or default

    def label_style(self) -> int:
        """The ``owner-label`` style the core draws labels with: its GLOBAL
        value over the built-in ``face.default`` and palette, or its
        declared default where that falls short of ``MIN_CONTRAST``."""
        key = ("<label>",)
        i = self._cache.get(key)
        if i is None:
            style = _over_built_in(self.core.settings.get(core_settings.FACE_OWNER_LABEL))
            if contrast(style.fg, style.bg) < MIN_CONTRAST:
                style = _over_built_in(core_settings.FACE_OWNER_LABEL.default)
            i = self._cache[key] = self._add(style)
        return i

    def agent_border_style(self, bg: str) -> int:
        """The ``view-border-agent`` style of an agent floor Outline drawn
        over a View whose base bg is ``bg``; only its fg counts: the first of
        the face's GLOBAL fg, its declared default's, built-in ``base-5`` and
        ``base-0`` with ``MIN_CONTRAST`` against ``bg``, else whichever of
        the last two contrasts more."""
        key = ("<agent-border>", bg)
        i = self._cache.get(key)
        if i is None:
            setting = core_settings.FACE_VIEW_BORDER_AGENT
            last = (_BUILT_IN["base-5"], _BUILT_IN["base-0"])
            candidates = (_hex_only(self.core.settings.get(setting).fg), _hex_only(setting.default.fg), *last)
            fg = next((c for c in candidates if c is not None and contrast(c, bg) >= MIN_CONTRAST),
                      max(last, key=lambda c: contrast(c, bg)))
            i = self._cache[key] = self._add(ResolvedStyle(fg, bg))
        return i


class FacesImpl:
    """``PluginApi.faces`` (ui/faces.py)."""

    def __init__(self, core: Core) -> None:
        self._core = core

    def explain(self, face: Face, at: At = None) -> FaceExplanation:
        return StyleTable(self._core).explain(face, path_of_at(at))


def _hex_only(colour: str | None) -> str | None:
    return colour if colour is not None and HEX_COLOUR.match(colour) else None


def _over_built_in(label: Style) -> ResolvedStyle:
    """``label``'s hex fields over the built-in ``face.default`` and palette."""
    default = core_settings.FACE_DEFAULT.default
    acc: dict[str, Any] = {
        "fg": _BUILT_IN.get(default.fg or "", _FALLBACK_FG),
        "bg": _BUILT_IN.get(default.bg or "", _FALLBACK_BG),
    }
    for name in _FIELDS:
        value = getattr(label, name)
        if name in _COLOURS:
            value = _hex_only(value)
        if value is not None:
            acc[name] = value
    return _finish(acc)


def _finish(acc: dict[str, Any]) -> ResolvedStyle:
    fg, bg = acc["fg"], acc["bg"]
    if acc.get("reverse"):
        fg, bg = bg, fg
    return ResolvedStyle(fg, bg, bool(acc.get("bold")), bool(acc.get("italic")), bool(acc.get("underline")),
                         acc.get("underline_style", UnderlineStyle.STRAIGHT), acc.get("underline_color"))
