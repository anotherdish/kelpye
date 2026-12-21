"""The ``repl`` Plugin (``plugins/repl.py``): the Python Console, the eval
Commands and the ``agent-repl-*`` Agent Tools, all frontends on the core's Python
Shell. It holds no Python state: the Console is drawn from
``PythonShell.watch``, so a Reload rebuilds it. The Console is a ``REPL``
Buffer whose Views start in the ``IPYTHON`` Key State; ``CONSOLE_KEYS`` are
offered for it at ``REPL`` and nowhere else.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.core_defaults import CTL_C, EVAL, LOCAL, OPEN
from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.runtime.plugin import KeyDefault, KeyOffer, Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.editing import EditingPlugin
from kelpye_core_plugins.repl.interfaces import (
    CONSOLE_CANCEL,
    CONSOLE_HISTORY,
    CONSOLE_KEYS,
    CONSOLE_SUBMIT,
    EVAL_BUFFER,
    EVAL_EXPRESSION,
    EVAL_LINE,
    EVAL_REGION,
    IPYTHON,
    OPEN_CONSOLE,
    PLUGIN,
    REPL,
)


class ReplPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    requires: ClassVar[tuple[type[Plugin], ...]] = (EditingPlugin,)  # CONSOLE_KEYS edit with its commands
    keys: ClassVar[tuple[KeyOffer, ...]] = (
        KeyOffer(EVAL, KeyBind("e", EVAL_EXPRESSION), KeyBind("r", EVAL_REGION), KeyBind("b", EVAL_BUFFER),
                 KeyBind("l", EVAL_LINE)),
        KeyOffer(OPEN, KeyBind("r", OPEN_CONSOLE)),
        KeyOffer(None, *(KeyBind(keys, target) if isinstance(target, str) else KeyBind(keys, *target)
                         for keys, target in CONSOLE_KEYS.items()), KeyDefault("text-insert"), at=REPL, state=IPYTHON),
        KeyOffer(CTL_C, KeyBind("C-k", CONSOLE_CANCEL), at=REPL),
        KeyOffer(LOCAL, KeyBind("k", CONSOLE_CANCEL), KeyBind("e", CONSOLE_SUBMIT), at=REPL),
    )
    # agent-repl-eval and agent-repl-complete run Python in kelpye's process, which reaches
    # everything: left to prompt. The Console's eval Commands refuse agents anyway.
    agent_permissions: ClassVar[Mapping[str, Policy]] = MappingProxyType(
        dict.fromkeys((OPEN_CONSOLE, CONSOLE_HISTORY, CONSOLE_CANCEL), "allow"))

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces import core_settings
        from kelpye.interfaces.runtime.agent import AgentPermissionChanged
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
        console = Console(api)
        at.view_decorator(console.decorate)
        commands.register(api, console)
        api.add_middleware(Transcript.middleware(console.find))
        api.subscribe(AgentPermissionChanged, console.on_permission)
        api.spawn_task(console.follow(), name="repl console")
        for tool in TOOLS:
            api.register_extension(tool)
