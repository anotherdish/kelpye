"""Theme files and the active theme (theme/interfaces)."""

from __future__ import annotations

import os
import re
import stat
import tomllib
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Annotated

from kelpye.interfaces import core_settings as cs
from kelpye.interfaces.runtime.command import Ask, CommandContext, command
from kelpye.interfaces.runtime.events import EventRecord, LoadEnded, SettingChanged
from kelpye.interfaces.runtime.extension import ChildRegistrar
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.trace import Label
from kelpye.interfaces.ui.notification import Level
from kelpye.interfaces.ui.prompt import Candidate
from kelpye.interfaces.ui.style import Face, Style
from kelpye_core_plugins.theme.interfaces import (
    BUNDLED,
    DEFAULT,
    LIST,
    LOAD,
    MAX_FACES,
    MAX_FILE_BYTES,
    THEME,
    THEME_NAME,
    Theme,
    ThemeError,
    ThemeName,
)

_TOP_KEYS = frozenset({"mode", "description", "palette", "faces"})
_MAX_DESCRIPTION = 200
_FACE_NAME = re.compile(r"[a-z0-9][a-z0-9.-]*\Z")  # ui/style.py's face names
_CORE_ONLY = frozenset(s.name.removeprefix("face.") for s in (cs.FACE_OWNER_LABEL, cs.FACE_VIEW_BORDER_AGENT))


def parse_theme(name: ThemeName, text: str | bytes, *, source: Path | None = None) -> Theme:
    def bad(reason: str) -> ThemeError:
        return ThemeError(reason, source)

    if not isinstance(name, str) or not THEME_NAME.match(name) or name == DEFAULT:
        raise bad(f"not a theme name: {name!r:.60}")
    raw = text.encode() if isinstance(text, str) else text
    if len(raw) > MAX_FILE_BYTES:
        raise bad(f"larger than {MAX_FILE_BYTES} bytes")
    try:
        data = tomllib.loads(raw.decode() if isinstance(text, bytes) else text)
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise bad(f"not TOML: {e}") from None
    unknown = set(data) - _TOP_KEYS
    if unknown:
        raise bad(f"unknown keys: {', '.join(sorted(unknown))[:200]}")

    mode = data.get("mode")
    if mode not in ("dark", "light"):
        raise bad('mode must be "dark" or "light"')
    description = data.get("description", "")
    if not isinstance(description, str) or len(description) > _MAX_DESCRIPTION:
        raise bad(f"description must be text of at most {_MAX_DESCRIPTION} characters")
    if any(unicodedata.category(c) in ("Cc", "Cf") for c in description):
        raise bad("description must be one line without control characters")

    palette = data.get("palette")
    if not isinstance(palette, dict):
        raise bad("a [palette] table is required")
    missing = [k for k in cs.CORE_PALETTE_KEYS if k not in palette]
    if missing:
        raise bad(f"palette lacks {', '.join(missing)}")
    assert cs.PALETTE.validate is not None
    try:
        palette = cs.PALETTE.validate(palette)
    except ValueError as e:
        raise bad(f"palette: {e}") from None

    tables = data.get("faces", {})
    if not isinstance(tables, dict) or len(tables) > MAX_FACES:
        raise bad(f"[faces] must hold at most {MAX_FACES} face tables")
    faces: dict[Face, Style] = {}
    for face, table in tables.items():
        if not _FACE_NAME.match(face):
            raise bad(f"not a face name: {face!r:.60}")
        if face in _CORE_ONLY:
            raise bad(f"{face} belongs to the core; no theme restyles it")
        try:
            faces[face] = cs.style_from_config(table)
        except ValueError as e:
            raise bad(f"faces.{face}: {e}") from None

    return Theme(name, mode, palette, MappingProxyType(faces), description, source)


@dataclass(frozen=True, slots=True)
class Found:
    """A theme file found in a theme directory, and the bundled file it shadows."""

    name: ThemeName
    path: Path
    shadows: Path | None = None


def _files(directory: Path) -> dict[ThemeName, Path]:
    """The regular ``<name>.toml`` files in ``directory`` whose stem is a theme name."""
    out: dict[ThemeName, Path] = {}
    try:
        paths = sorted(directory.glob("*.toml"))
    except OSError:
        return out
    for path in paths:
        if not THEME_NAME.match(path.stem) or path.stem == DEFAULT:
            continue
        try:
            if stat.S_ISREG(path.stat().st_mode):  # follows a symlink
                out[path.stem] = path
        except OSError:
            continue
    return out


def _read(path: Path) -> bytes:
    """At most ``MAX_FILE_BYTES`` + 1 bytes of the regular file ``path``. Opened
    without blocking and checked once open, so a FIFO swapped in is never read."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
    except OSError as e:
        raise ThemeError(f"can't open: {e.strerror}", path) from None
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ThemeError("not a regular file", path)
        return f.read(MAX_FILE_BYTES + 1)


class Themes:
    """The theme Plugin's state: the active theme's preset owner, and
    whether ``load-theme`` chose since this load."""

    def __init__(self, api: PluginApi) -> None:
        self._api = api
        self._active: ChildRegistrar | None = None
        self._name: ThemeName | None = None
        self._loaded = False  # this load has ended (LoadEnded)
        self._chosen = False  # load-theme chose since this load

    def found(self) -> dict[ThemeName, Found]:
        """Every theme file, the user's shadowing the bundled ones, by name."""
        bundled = _files(BUNDLED)
        config = self._api.config_dir
        users = _files(config / "themes") if config is not None else {}
        out = {n: Found(n, p) for n, p in bundled.items()}
        out.update({n: Found(n, p, bundled.get(n)) for n, p in users.items()})
        return dict(sorted(out.items()))

    def read(self, name: ThemeName) -> Theme | None:
        """Read ``name``'s file again; None for ``default``. Raises ThemeError."""
        if name == DEFAULT:
            return None
        found = self.found().get(name) if THEME_NAME.match(name) else None
        if found is None:
            raise ThemeError(f"no theme {name!r:.60} in <config>/themes or the bundled themes")
        return parse_theme(name, _read(found.path), source=found.path)

    def apply(self, theme: Theme | None) -> None:
        """Write ``theme`` (None: ``default``) through a new preset owner, then
        close the old one, so a refused or failed write keeps the old theme."""
        name = theme.name if theme is not None else DEFAULT
        with self._api.span("theme.apply", faces=len(theme.faces) if theme is not None else 0) as span:
            span.set("theme", Label(name))  # every theme name fits a Label
            old = self._active
            if old is not None and self._name == name:  # the same preset name: free it first
                old.values.unset(THEME)  # refused for an Agent Session before anything changes
                old.close()
                old = self._active = self._name = None
            new = self._api.preset(name)
            undeclared: list[Face] = []
            try:
                # Writes even for default, so an Agent Session's run is refused.
                new.values.unset(THEME)
                if theme is not None:
                    new.values.set(cs.PALETTE, theme.palette)
                    for face, style in theme.faces.items():
                        setting = self._api.settings.find(f"face.{face}")
                        if setting is None:
                            undeclared.append(face)
                        else:
                            new.values.set(setting, style)
            except BaseException:
                new.close()
                raise
            if old is not None:
                old.close()
            self._active, self._name = new, name
        if undeclared:
            self._api.notifications.notify(f"theme {name}: skipped faces no one declared: {', '.join(undeclared)}",
                                           Level.WARNING)

    def _configured(self) -> None:
        """Apply ``theme.name``; a bad one warns and keeps what is applied."""
        name = self._api.settings.get(THEME)
        try:
            self.apply(self.read(name))
        except ValueError as e:  # ThemeError, or a face's value its Setting refused
            self._api.notifications.notify(f"theme.name {name}: {e}", Level.WARNING)

    def load_ended(self, r: EventRecord[LoadEnded]) -> None:
        self._loaded = True
        self._configured()

    def setting_changed(self, r: EventRecord[SettingChanged]) -> None:
        if self._loaded and not self._chosen and r.event.setting.name == THEME.name:
            self._configured()

    def listing(self) -> str:
        lines = [f"{DEFAULT}  dark  The core's own palette and faces (no file)"]
        for found in self.found().values():
            try:
                t = parse_theme(found.name, _read(found.path), source=found.path)
                about = f"{t.mode}  {t.description}" if t.description else t.mode
            except ThemeError as e:
                about = f"invalid: {e.reason}"
            shadows = f"  (shadows {found.shadows})" if found.shadows is not None else ""
            lines.append(f"{found.name}  {about}  {found.path}{shadows}")
        return "\n".join(lines)

    def register(self) -> None:
        async def ask(ctx: CommandContext, label: str) -> str:
            names = [DEFAULT, *self.found()]
            return await ctx.prompt.choose(label, [Candidate(n, n) for n in names])

        @command(LOAD, label="load theme")
        def load(name: Annotated[str, Ask("Theme: ", using=ask)]) -> None:
            """Apply a colour theme until the next load; theme.name sets it for good."""
            self.apply(self.read(name))
            self._chosen = True

        @command(LIST, label="list themes")
        def list_themes() -> str:
            """Show every theme found, and which user files shadow bundled ones."""
            text = self.listing()
            client = self._api.active_client()
            if client is not None:
                client.notify(text)
            return text

        self._api.register_command(load)
        self._api.register_command(list_themes)

    def activate(self) -> None:
        self.register()
        self._api.subscribe(LoadEnded, self.load_ended)
        self._api.subscribe(SettingChanged, self.setting_changed)

