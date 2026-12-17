"""The ``repl`` Plugin (``plugins/repl.py``): the Python Console, the eval
Commands and the ``agent-python-*`` Agent Tools, all frontends on the core's Python
Shell. It holds no Python state: the Console is drawn from
``PythonShell.watch``, so a Reload rebuilds it. The Console is a ``REPL``
Buffer whose Views start in the ``IPYTHON`` Key State; ``CONSOLE_KEYS`` are
bound for it at ``REPL`` and nowhere else. ``system-init.py`` binds
``BINDINGS``.
"""

from __future__ import annotations

from typing import ClassVar

from kelpye_core_plugins.repl.interfaces import PLUGIN
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi
from kelpye_core_plugins.editing import EditingPlugin


class ReplPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    requires: ClassVar[tuple[type[Plugin], ...]] = (EditingPlugin,)  # CONSOLE_KEYS edit with its commands

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces import core_settings
        from kelpye_core_plugins.repl.interfaces import CONSOLE_KEYS, IPYTHON, REPL
        from kelpye.interfaces.runtime.agent import AgentPermissionChanged
        from kelpye.interfaces.ui.keymap import KeyBind
        from kelpye_core_plugins.repl.implementations import commands
        from kelpye_core_plugins.repl.implementations.console import Console
        from kelpye_core_plugins.repl.implementations.settings import SETTINGS
        from kelpye_core_plugins.repl.implementations.tools import TOOLS

        for setting in SETTINGS:
            api.declare_setting(setting)
        api.register_buffer_type(REPL)
        at = api.at(REPL)
        at.values.set(core_settings.INITIAL_KEY_STATE, IPYTHON)
        keymap = at.state_keymap(IPYTHON)
        keymap.bind(*(KeyBind(keys, target) if isinstance(target, str) else KeyBind(keys, *target)
                      for keys, target in CONSOLE_KEYS.items()))
        keymap.set_default("insert-text")
        console = Console(api)
        at.view_decorator(console.decorate)
        commands.register(api, console)
        api.add_middleware(console.guard)
        api.subscribe(AgentPermissionChanged, console.on_permission)
        api.spawn_task(console.follow(), name="repl console")
        for tool in TOOLS:
            api.register_extension(tool)
