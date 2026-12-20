"""The bundled ``prettyview`` Plugin's contract: named looks for View chrome
(ui/chrome.py). It only sets values of Settings the core declares; it
draws nothing and hooks no geometry.

Presets. ``PRESETS`` maps a name to the values it sets: ``ui.view.*``
Settings only, the shape of chrome. Colours, ``view-border`` and
``view-border-active`` included, are a theme's (the ``theme`` Plugin),
and ``view-border-agent`` is the core's alone. The Plugin writes the
active preset's values at GLOBAL through a preset owner
(``PluginApi.preset``) named after it (``prettyview:rounded``), so:

- they are in the ``configured`` Layer: they beat every Plugin's own
  values, and the user's values (``init.py``, Directory Config, any
  narrower Scope) always win over them;
- ``setting-describe`` shows ``prettyview:<preset>`` as their source;
- switching closes the old preset owner, which removes every value it
  wrote, and opens the new one; disabling the Plugin leaves the core's
  defaults.

Choosing. The active preset is ``prettyview.preset`` (Configuration, set
in ``init.py``: ``api.enable(PrettyviewPlugin, preset="rounded")``, the
class ``kelpye_core_plugins.prettyview.PrettyviewPlugin``)
unless ``prettyview-preset-set`` chose another since the last load. That
choice is session state, not Configuration: it lasts until the next load
(startup or ``config-reload``).

Command ``prettyview-preset-set(name)``: choose a preset for this session
(asked for, from ``PRESETS``, when not given); ValueError for an unknown
name. It writes Setting values, so an Agent Session's run is refused
(``ConfigurationRefused``) whatever ``agent.permissions`` says; agents
restyle only their own Views, with ``view-chrome-set``.

No keys are bound; bind the command in ``init.py``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from kelpye.interfaces import core_settings as cs
from kelpye.interfaces.config.settings import Setting

PLUGIN = "prettyview"
CHOOSE = "prettyview-preset-set"  # (name: str, asked)

type PresetName = Literal["default", "minimal", "rounded", "spacious"]
type Preset = Mapping[Setting[Any], Any]

PRESETS: Mapping[PresetName, Preset] = {
    "default": {},  # the core's defaults: today's look
    "minimal": {cs.VIEW_GAP: (1, 0), cs.VIEW_BORDER: 1},
    "rounded": {
        cs.VIEW_GAP: (1, 1),
        cs.VIEW_PADDING: (1, 0),
        cs.VIEW_BORDER: 1,
        cs.VIEW_RADIUS: 8,
    },
    "spacious": {
        cs.VIEW_GAP: (2, 1),
        cs.VIEW_MARGIN: (1, 1),
        cs.VIEW_PADDING: (2, 1),
        cs.VIEW_BORDER: 1,
        cs.VIEW_RADIUS: 10,
    },
}


def _preset(value: Any) -> PresetName:
    if value not in PRESETS:
        raise ValueError(f"must be one of {', '.join(PRESETS)}, not {value!r:.40}")
    return value


PRESET: Setting[PresetName] = Setting(
    f"{PLUGIN}.preset", str, "default",
    f"The look of View chrome: {', '.join(PRESETS)}. prettyview-preset-set overrides it until the next load.",
    read_at="global", validate=_preset,
)

SETTINGS = (PRESET,)
