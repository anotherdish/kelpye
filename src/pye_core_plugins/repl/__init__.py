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

from pye.interfaces.plugins.repl import PLUGIN
from pye.interfaces.runtime.plugin import Plugin, PluginApi
from pye_core_plugins.editing import EditingPlugin


class ReplPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    requires: ClassVar[tuple[type[Plugin], ...]] = (EditingPlugin,)  # CONSOLE_KEYS edit with its commands

    def activate(self, api: PluginApi) -> None:
        from pye.interfaces import core_settings
        from pye.interfaces.plugins.repl import CONSOLE_KEYS, IPYTHON, REPL
        from pye.interfaces.runtime.agent import AgentScopeChanged
        from pye.interfaces.ui.keymap import KeyBind
        from pye_core_plugins.repl.implementations import commands
        from pye_core_plugins.repl.implementations.console import Console
        from pye_core_plugins.repl.implementations.settings import SETTINGS
        from pye_core_plugins.repl.implementations.tools import TOOLS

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
        commands.register(api, console)
        api.add_middleware(console.guard)
        api.subscribe(AgentScopeChanged, console.on_scope)
        api.spawn_task(console.follow(), name="repl console")
        for tool in TOOLS:
            api.register_extension(tool)
