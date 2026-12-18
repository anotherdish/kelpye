"""The bundled ``theme`` Plugin's contract: named colour schemes, read from
TOML files, that set the palette (``ui.palette``) and single faces. It
only sets values of Settings the core and other Plugins declare; it draws
nothing.

Files. A theme is ``<name>.toml`` in the user's ``<config>/themes`` or
among the themes bundled with this Plugin (``BUNDLED``), looked for in
that order. A user file shadows a bundled one of the same name, and
``list-themes`` says so. The file stem is the theme's name
(``ThemeName``); a file whose stem doesn't match ``THEME_NAME`` is
ignored, and so is anything in a theme directory that isn't a regular
file (directories, FIFOs, devices; a symlink counts as what it points
to). ``default`` is the core's own look: it has no file and writes
nothing, and a ``default.toml`` is an error. At most ``MAX_FILE_BYTES``
+ 1 bytes of a file are read, so a huge file is rejected without being
read whole. A file is read as untrusted data (``parse_theme``)::

    mode = "dark"                       # required: "dark" or "light"
    description = "Retro groove"        # optional: one line, at most 200 characters

    [palette]                           # every key in CORE_PALETTE_KEYS, more allowed
    base-0 = "#282828"
    blue = "#83a598"

    [faces.keyword]                     # any declared face, as a face table
    fg = "red"                          # a palette key or "#rrggbb"
    bold = true

Unknown keys anywhere are errors, as are a palette missing a key of
``CORE_PALETTE_KEYS``, more than ``MAX_PALETTE_KEYS`` palette keys, a
palette value that isn't ``"#rrggbb"``, more than ``MAX_FACES`` faces, a
bad face table, a file over ``MAX_FILE_BYTES``, a ``description`` holding
a newline or other control character, and naming ``owner-label`` or
``view-border-agent``, which belong to the core and which no theme
restyles (ui/chrome.py).

Applying. The active theme is applied when a load (startup or
``reload-config``) ends (``LoadEnded``), once ``init.py`` has run and
every Plugin it enables has declared its faces, so where ``init.py``
sets ``theme.name`` and in what order it enables Plugins don't matter.
It is applied again when ``theme.name`` changes after a load
(``SettingChanged``), and by ``load-theme``. Its values are written at
GLOBAL through a preset owner named after it (``PluginApi.preset(name)``,
so its source reads ``theme:<name>``): its palette as one ``ui.palette``
value and each of its faces as that face's value, all in the
``configured`` Layer. So:

- a theme beats every Plugin's declared and written defaults;
- the user's values beat it, per palette key and per face, whenever they
  were written: ``api.values.update(PALETTE, {"blue": "#0000ff"})`` in
  ``init.py`` replaces one key and keeps the theme's others; a face set
  in ``init.py`` replaces the theme's table for that face whole;
- Directory Config and narrower Scopes beat it, as for any value;
- switching closes the old preset owner, so its values vanish, and
  ``default`` leaves the core's own palette and faces;
- a face the theme names that no one has declared when it is applied is
  skipped and reported as a WARNING notification (``ui/notification.py``),
  also listed in the Init Report when applied at a load's end.

Choosing. The active theme is ``theme.name`` (``THEME``; Configuration,
set in ``init.py``: ``api.enable(ThemePlugin, name="default")``, the
class ``kelpye_core_plugins.theme.ThemePlugin``) unless ``load-theme``
chose another since the last load: like ``prettyview-preset``, that choice
is session state, lasting until the next load (startup or
``reload-config``). A ``theme.name`` naming no theme file, or a file that
fails ``parse_theme``, doesn't fail the load: the Plugin raises a
WARNING notification and writes nothing, so at a load's end the core's
defaults stay, and after a later change the theme applied before stays.

Commands:

- ``load-theme(name)``: read the theme's file again and apply it for this
  session (asked for, from the themes found, when not given). An unknown
  name or an invalid file raises ThemeError, shown in the Echo Area, and
  the previous theme stays. It writes Setting values, so an Agent
  Session's run is refused (``ConfigurationRefused``) whatever
  ``agent.permissions`` says, even for ``default``.
- ``list-themes()``: show every theme found, ``default`` first, with its
  mode, description and file; a user file that shadows a bundled one says
  ``shadows`` and the bundled file. Returns the text shown.

``mode`` says whether the theme is dark or light, shown by
``list-themes``; following the OS's light or dark setting, and themes
registered from Python, are deferred.

No keys are bound; bind the commands in ``init.py``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.ui.style import Face, PaletteKey, Style

PLUGIN = "theme"
LOAD = "load-theme"  # (name: str, asked)
LIST = "list-themes"

type ThemeName = str
"""A theme's name: its file's stem, matching ``THEME_NAME``."""

THEME_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,47}\Z")
"""What a theme's name, and so a theme file's stem, matches."""

DEFAULT: ThemeName = "default"
"""The core's own palette and faces: no file, writes nothing."""

MAX_FILE_BYTES = 64 * 1024
MAX_FACES = 256

BUNDLED = Path(__file__).resolve().parent.parent / "themes"
"""The themes shipped with this Plugin."""


@dataclass(frozen=True, slots=True)
class Theme:
    """A parsed theme file (``parse_theme``). ``palette`` holds every key of
    ``CORE_PALETTE_KEYS`` and ``faces`` the face tables it sets; ``source``
    is the file it came from."""

    name: ThemeName
    mode: Literal["dark", "light"]
    palette: Mapping[PaletteKey, str]
    faces: Mapping[Face, Style] = MappingProxyType({})
    description: str = ""
    source: Path | None = None


class ThemeError(ValueError):
    """A theme that can't be found or read. ``str()`` names ``source`` (when
    there is one) and ``reason``."""

    def __init__(self, reason: str, source: Path | None = None) -> None:
        super().__init__(f"{source}: {reason}" if source is not None else reason)
        self.reason = reason
        self.source = source


def parse_theme(name: ThemeName, text: str | bytes, *, source: Path | None = None) -> Theme:
    """Parse one theme file's ``text`` as the theme ``name``. Pure: reads no
    file and declares nothing, so it can't check that a face is declared.
    Raises ThemeError, naming ``source``, for anything the module docstring
    lists as an error, a bad or reserved (``default``) name, and text that
    isn't TOML or is over ``MAX_FILE_BYTES`` encoded as UTF-8.
    """
    from kelpye_core_plugins.theme.implementations.themes import parse_theme as parse

    return parse(name, text, source=source)


def _name(value: Any) -> ThemeName:
    if not isinstance(value, str) or not THEME_NAME.match(value):
        raise ValueError(f"not a theme name: {value!r:.60}")
    return value


THEME: Setting[ThemeName] = Setting(
    f"{PLUGIN}.name", str, "gruvbox-dark",
    f"The colour theme: a file name in <config>/themes or a bundled theme, without .toml; {DEFAULT} is the "
    "core's own look. load-theme overrides it until the next load.",
    read_at="global", validate=_name,
)

SETTINGS = (THEME,)
