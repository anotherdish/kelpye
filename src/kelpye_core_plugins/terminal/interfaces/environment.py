"""The environment ``terminal.env`` and ``terminal.editor`` give a program in a
terminal, for Plugins that start one of their own."""

from __future__ import annotations

import shlex
import shutil

from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye_core_plugins.terminal.interfaces import EDITOR, ENV


def environment(api: PluginApi, start: Location) -> dict[str, str]:
    editor = _editor(api.settings.get(EDITOR, start)) if start.host == LOCAL else {}
    return {**editor, **api.settings.get(ENV, start)}


def _editor(editor: str) -> dict[str, str]:
    """``EDITOR`` and ``VISUAL`` as ``editor``, if its program is on this core's ``PATH``."""
    try:
        program = shlex.split(editor)[:1]
    except ValueError:
        return {}
    if not program or shutil.which(program[0]) is None:
        return {}
    return {"EDITOR": editor, "VISUAL": editor}
