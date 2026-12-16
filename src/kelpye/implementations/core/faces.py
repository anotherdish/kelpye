"""Faces to concrete styles, and a Frame's style table (ui/style.py).

A face stack resolves from ``face.default`` up: the View's base face, then
each face of the stack, each face's ``inherit`` list before the face
itself, every non-None field replacing the one below. ``reverse`` swaps the
colours once the stack is resolved. Each face is looked up through the
Scope path it is drawn in, so faces can differ per Workspace, Buffer or
View. A face nobody declared contributes nothing.

``owner-label`` and ``view-border-agent`` are the core's own: they are
stripped from any stack a Plugin supplies (``plain``) and ignored in
``inherit`` lists. The core draws labels with ``label_style`` and agent
Outlines with ``agent_border_style`` (ui/chrome.py), each read globally
only and never with the foreground equal to the background beneath, so
neither can be made invisible.

``unsafe`` marks text-safety markers (caret notation, ``<U+...>``), so the
core draws it with ``unsafe_style``, which never looks the same as the text
around it: where the two would match (``unsafe`` reverses, and so does the
face it is drawn over, such as ``mode-line`` or ``selection``), or its
foreground would equal its background, the surrounding colours are swapped
instead.

A ``StyleTable`` lives for one Frame and caches each (stack, base, path).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from kelpye.interfaces import core_settings
from kelpye.interfaces.config.scope import GLOBAL_PATH, ScopePath
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.ui.client import ResolvedStyle
from kelpye.interfaces.ui.embed import TermColor, TermStyle
from kelpye.interfaces.ui.style import Face, Style

if TYPE_CHECKING:
    from kelpye.implementations.core.core import Core

OWNER_LABEL = "owner-label"
VIEW_BORDER_AGENT = "view-border-agent"
_CORE_ONLY = frozenset({OWNER_LABEL, VIEW_BORDER_AGENT})
_FIELDS = ("fg", "bg", "bold", "italic", "underline", "reverse")
_FALLBACK = core_settings.FACE_DEFAULT.default
assert _FALLBACK.fg is not None and _FALLBACK.bg is not None
_FALLBACK_FG: str = _FALLBACK.fg
_FALLBACK_BG: str = _FALLBACK.bg


def plain(faces: Iterable[Face]) -> tuple[Face, ...]:
    """``faces`` without the faces only the core draws with."""
    return tuple(f for f in faces if f not in _CORE_ONLY)


class StyleTable:
    """One Frame's styles. Index 0 is ``face.default`` read globally."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self.styles: list[ResolvedStyle] = []
        self._index: dict[ResolvedStyle, int] = {}
        self._cache: dict[tuple[Any, ...], int] = {}
        self._faces: dict[tuple[Face, ScopePath], Style | None] = {}
        self.style((), GLOBAL_PATH)

    def _face(self, face: Face, path: ScopePath) -> Style | None:
        key = (face, path)
        if key not in self._faces:
            setting = self.core.settings.find(f"face.{face}")
            value = self.core.settings.get_path(setting, path) if setting is not None else None
            self._faces[key] = value if isinstance(value, Style) else None
        return self._faces[key]

    def _apply(self, acc: dict[str, Any], face: Face, path: ScopePath, seen: set[Face]) -> None:
        if face in seen or face in _CORE_ONLY:
            return
        seen.add(face)
        style = self._face(face, path)
        if style is None:
            return
        for parent in style.inherit:
            self._apply(acc, parent, path, seen)
        for name in _FIELDS:
            value = getattr(style, name)
            if value is not None:
                acc[name] = value

    def _resolve(self, faces: tuple[Face, ...], path: ScopePath, base: Face | None) -> ResolvedStyle:
        acc: dict[str, Any] = {"fg": _FALLBACK.fg, "bg": _FALLBACK.bg}
        for face in ("default", base, *faces) if base else ("default", *faces):
            self._apply(acc, face, path, set())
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
        return fg if isinstance(fg, str) else core_settings.FACE_TERMINAL_ANSI[colour].default.fg or default

    def label_style(self) -> int:
        """The ``owner-label`` style the core draws labels with."""
        return self._core_face(core_settings.FACE_OWNER_LABEL, None)

    def agent_border_style(self, bg: str) -> int:
        """The ``view-border-agent`` style of an agent floor Outline drawn
        over a View whose base bg is ``bg``; only its fg counts."""
        return self._core_face(core_settings.FACE_VIEW_BORDER_AGENT, bg)

    def _core_face(self, setting: Setting[Style], over: str | None) -> int:
        """``setting`` read globally over ``face.default``; its declared
        default instead where its fg would equal ``over`` (else its own bg)."""
        key = ("<core>", setting.name, over)
        i = self._cache.get(key)
        if i is None:
            style = _label(self.core.settings.get(setting), self._face("default", GLOBAL_PATH) or _FALLBACK)
            if style.fg == (style.bg if over is None else over):  # invisible: use the declared default
                style = _label(setting.default, _FALLBACK)
            i = self._cache[key] = self._add(style)
        return i


def _label(label: Style, default: Style) -> ResolvedStyle:
    acc: dict[str, Any] = {"fg": default.fg or _FALLBACK.fg, "bg": default.bg or _FALLBACK.bg}
    for name in _FIELDS:
        value = getattr(label, name)
        if value is not None:
            acc[name] = value
    return _finish(acc)


def _finish(acc: dict[str, Any]) -> ResolvedStyle:
    fg, bg = acc["fg"], acc["bg"]
    if acc.get("reverse"):
        fg, bg = bg, fg
    return ResolvedStyle(fg, bg, bool(acc.get("bold")), bool(acc.get("italic")), bool(acc.get("underline")))
