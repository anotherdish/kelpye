"""The ``repl`` Plugin (``plugins/repl.py``): the Python Console, the eval
Commands and the ``agent-repl-*`` Agent Tools, all frontends on the core's Python
Shell. It holds no Python state: the Console is drawn from
``PythonShell.watch``, so a Reload rebuilds it. The Console is a ``REPL``
Buffer whose Views start in ``LIVE_INPUT``; ``CONSOLE_KEYS`` are
offered for it at ``REPL`` and nowhere else.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.core_defaults import CTL_C, EVAL, LOCAL, OPEN
from kelpye.interfaces.runtime.agent_permissions import PermissionKey, Policy
from kelpye.interfaces.runtime.plugin import KeyDefault, KeyOffer, Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.view_type import INPUT, LIVE_INPUT
from kelpye_core_plugins.editing import EditingPlugin
from kelpye_core_plugins.editing.interfaces.commands import text_insert
from kelpye_core_plugins.editing.interfaces.keys import LINE_KEYS
from kelpye_core_plugins.repl.interfaces import PLUGIN, REPL
from kelpye_core_plugins.repl.interfaces.commands import (
    repl,
    repl_buffer_eval,
    repl_console_history_move,
    repl_console_submit,
    repl_eval_cancel,
    repl_expression_eval,
    repl_line_eval,
    repl_region_eval,
)
from kelpye_core_plugins.repl.interfaces.keys import CONSOLE_KEYS


class ReplPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    requires: ClassVar[tuple[type[Plugin], ...]] = (EditingPlugin,)  # LINE_KEYS
    keys: ClassVar[tuple[KeyOffer, ...]] = (
        KeyOffer(EVAL, KeyBind("e", repl_expression_eval), KeyBind("r", repl_region_eval), KeyBind("b", repl_buffer_eval),
                 KeyBind("l", repl_line_eval)),
        KeyOffer(OPEN, KeyBind("r", repl)),
        KeyOffer(None, *CONSOLE_KEYS, *LINE_KEYS, KeyDefault(text_insert), scope=REPL & LIVE_INPUT),
        KeyOffer(CTL_C, KeyBind("C-k", repl_eval_cancel), scope=REPL),
        KeyOffer(LOCAL, KeyBind("k", repl_eval_cancel), KeyBind("e", repl_console_submit), scope=REPL),
    )
    # agent-repl-eval and agent-repl-complete run Python in kelpye's process, which reaches
    # everything: left to prompt. The Console's eval Commands refuse agents anyway.
    agent_permissions: ClassVar[Mapping[PermissionKey, Policy]] = MappingProxyType(
        dict.fromkeys((repl, repl_console_history_move, repl_eval_cancel), "allow"))

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces import core_settings
        from kelpye.interfaces.runtime.agent import AgentPermissionChanged
        from kelpye_core_plugins.repl.implementations import commands
        from kelpye_core_plugins.repl.implementations.console import Console
        from kelpye_core_plugins.repl.implementations.settings import SETTINGS
        from kelpye_core_plugins.repl.implementations.tools import TOOLS

        for setting in SETTINGS:
            api.declare_setting(setting)
        api.register_buffer_type(REPL)
        scoped = api.in_scope(REPL)
        scoped.values.update(core_settings.INITIAL_VIEW_TYPES, {INPUT: LIVE_INPUT})
        console = Console(api)
        scoped.view_decorator(console.decorate)
        commands.register(api, console)
        api.subscribe(AgentPermissionChanged, console.on_permission)
        api.spawn_task(console.follow(), name="repl console")
        for tool in TOOLS:
            api.register_extension(tool)
