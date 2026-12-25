"""The ``console`` Plugin: typing in a Console (``CONSOLE``) and browsing it,
the same in a terminal, the Python Console and an Assistant Buffer
(``console/interfaces``). ``ESC`` browses with vim's keys, except in a
terminal, whose program needs it (``C-\\ C-n`` there); ``i``, ``a``, ``A`` and
``q`` type again.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.runtime.agent_permissions import PermissionKey, Policy
from kelpye.interfaces.runtime.plugin import KeyDefault, KeyOffer, Plugin, PluginApi
from kelpye.interfaces.text.buffer_type import CONSOLE
from kelpye.interfaces.ui.view_type import INPUT, LIVE_INPUT
from kelpye_core_plugins.console.interfaces import PLUGIN
from kelpye_core_plugins.console.interfaces.commands import console_browse
from kelpye_core_plugins.console.interfaces.keys import BROWSE_KEYS, TYPING_KEYS
from kelpye_core_plugins.editing import EditingPlugin
from kelpye_core_plugins.editing.interfaces.commands import text_insert
from kelpye_core_plugins.editing.interfaces.keys import LINE_KEYS
from kelpye_core_plugins.evil import EvilPlugin
from kelpye_core_plugins.evil.interfaces import NORMAL


class ConsolePlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    requires: ClassVar[tuple[type[Plugin], ...]] = (EditingPlugin, EvilPlugin)  # browsing is evil's normal state
    keys: ClassVar[tuple[KeyOffer, ...]] = (
        KeyOffer(None, *TYPING_KEYS, *LINE_KEYS, KeyDefault(text_insert), scope=CONSOLE & LIVE_INPUT),
        KeyOffer(None, *BROWSE_KEYS, scope=CONSOLE & NORMAL),
    )
    # Browsing changes only a View. Left to prompt: console-type, after which your keys reach a
    # terminal's program, and console-paste, which reads your registers and clipboard. Neither
    # guards a draft: a Command that shows the Buffer anew, such as repl, types in it too.
    agent_permissions: ClassVar[Mapping[PermissionKey, Policy]] = MappingProxyType({console_browse: "allow"})

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces import core_settings
        from kelpye.interfaces.runtime.events import ViewCreated, ViewSwitched
        from kelpye_core_plugins.console.implementations import commands
        from kelpye_core_plugins.console.implementations.placement import Placement
        from kelpye_core_plugins.console.implementations.start import Start
        from kelpye_core_plugins.console.interfaces import START, ConsolePlacement, ConsoleStart

        api.declare_setting(START)
        api.provide(ConsoleStart, Start(api))
        api.in_scope(CONSOLE).values.update(core_settings.INITIAL_VIEW_TYPES, {INPUT: LIVE_INPUT})
        placement = Placement(api)
        api.provide(ConsolePlacement, placement)
        api.subscribe(ViewCreated, placement.on_shown)
        api.subscribe(ViewSwitched, placement.on_shown)
        commands.register(api)


__all__ = ["ConsolePlugin"]
