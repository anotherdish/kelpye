"""The ``repl`` Plugin (``plugins/repl.py``): the Python Console, the eval
Commands and the ``agent-python-*`` Agent Tools, all frontends on the core's Python
Shell. It holds no Python state: the Console is drawn from
``PythonShell.watch``, so a Reload rebuilds it. The Console is a ``REPL``
Buffer whose Views start in the ``IPYTHON`` Key State; ``CONSOLE_KEYS`` are
bound for it at ``REPL`` and nowhere else.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.ui.keymap import KeyBind, KeyEntry, KeyPrefix

from kelpye_core_plugins.repl.interfaces import (
    CONSOLE_CANCEL,
    CONSOLE_HISTORY,
    EVAL_BUFFER,
    EVAL_EXPRESSION,
    EVAL_LINE,
    EVAL_REGION,
    OPEN_CONSOLE,
    PLUGIN,
)
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi
from kelpye_core_plugins.editing import EditingPlugin


class ReplPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    requires: ClassVar[tuple[type[Plugin], ...]] = (EditingPlugin,)  # CONSOLE_KEYS edit with its commands
    leader_keybinds: ClassVar[tuple[KeyEntry, ...]] = (
        KeyPrefix("e", "eval"),
        KeyBind("e e", EVAL_EXPRESSION),
        KeyBind("e r", EVAL_REGION),
        KeyBind("e b", EVAL_BUFFER),
        KeyBind("e l", EVAL_LINE),
        KeyPrefix("o", "open"),
        KeyBind("o p", OPEN_CONSOLE),
    )
    # agent-python-eval and agent-python-complete run Python in kelpye's process, which reaches
    # everything: left to prompt. The Console's eval Commands refuse agents anyway.
    agent_permissions: ClassVar[Mapping[str, Policy]] = MappingProxyType(
        dict.fromkeys((OPEN_CONSOLE, CONSOLE_HISTORY, CONSOLE_CANCEL), "allow"))

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces import core_settings
        from kelpye_core_plugins.repl.interfaces import CONSOLE_KEYS, IPYTHON, REPL
        from kelpye.interfaces.runtime.agent import AgentPermissionChanged
        from kelpye.interfaces.ui.keymap import KeyBind
        from kelpye.interfaces.ui.transcript import Transcript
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
        api.add_middleware(Transcript.middleware(console.find))
        api.subscribe(AgentPermissionChanged, console.on_permission)
        api.spawn_task(console.follow(), name="repl console")
        for tool in TOOLS:
            api.register_extension(tool)
