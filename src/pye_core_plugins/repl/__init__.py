"""The ``repl`` Plugin (``plugins/repl.py``): the Python Console, the eval
Commands and the ``agent-python-*`` Agent Tools, all frontends on the core's Python
Shell. It holds no Python state: the Console is drawn from
``PythonShell.watch``, so a Reload rebuilds it. It binds keys only in the
Console (``CONSOLE_KEYS``); ``system-init.py`` binds ``BINDINGS``.
"""

from __future__ import annotations

from typing import ClassVar

from pye.interfaces.plugins.repl import PLUGIN
from pye.interfaces.runtime.plugin import Plugin, PluginApi


class ReplPlugin(Plugin):
    name: ClassVar[str] = PLUGIN

    def activate(self, api: PluginApi) -> None:
        from pye.interfaces.runtime.agent import AgentScopeChanged
        from pye_core_plugins.repl.implementations import commands
        from pye_core_plugins.repl.implementations.console import Console
        from pye_core_plugins.repl.implementations.settings import SETTINGS
        from pye_core_plugins.repl.implementations.tools import TOOLS

        for setting in SETTINGS:
            api.declare_setting(setting)
        console = Console(api)
        commands.register(api, console)
        api.add_middleware(console.guard)
        api.subscribe(AgentScopeChanged, console.on_scope)
        api.spawn_task(console.follow(), name="repl console")
        for tool in TOOLS:
            api.register_extension(tool)
