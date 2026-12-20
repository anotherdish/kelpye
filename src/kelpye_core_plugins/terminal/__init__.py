"""The ``terminal`` Plugin (``plugins/terminal.py``): terminal emulators on
any Host, their Key States and copy mode, the policy over what programs
send, and the ``agent-terminal-*`` Agent Tools.

A terminal is a ``TERMINAL_TYPE`` Buffer whose Views start in the
``TERMINAL`` Key State, where the Keymap's default sends every key to the
program; ``TERMINAL_KEYS`` are bound there and ``COPY_MODE_KEYS`` in evil's
normal state, both at ``TERMINAL_TYPE`` only.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.ui.keymap import KeyBind, KeyEntry, KeyPrefix

from kelpye_core_plugins.terminal.interfaces import (
    AGENT_HISTORY,
    AGENT_READ_SCREEN,
    PLUGIN,
    TERMINAL_COPY_MODE,
    TERMINAL_MODE,
    TERMINAL_NEW,
    TERMINAL_READ_ONLY,
)
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi
from kelpye_core_plugins.evil import EvilPlugin


class TerminalPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    requires: ClassVar[tuple[type[Plugin], ...]] = (EvilPlugin,)  # copy mode is evil's normal state
    leader_keybinds: ClassVar[tuple[KeyEntry, ...]] = (
        KeyPrefix("o", "open"),
        KeyBind("o t", TERMINAL_NEW),
    )
    # Copy mode and back only change a View; reading a terminal's screen and command history is
    # like reading any Buffer. Left to prompt: starting terminals, keys and pastes into them
    # (they run programs), opening links, agent-terminal-run and agent-terminal-keys-send. A
    # program's clipboard read in a terminal an agent has used never goes past
    # agent-read-clipboard.
    agent_permissions: ClassVar[Mapping[str, Policy]] = MappingProxyType(dict.fromkeys(
        (AGENT_READ_SCREEN, AGENT_HISTORY, TERMINAL_COPY_MODE, TERMINAL_MODE, TERMINAL_READ_ONLY), "allow"))

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces import core_settings
        from kelpye_core_plugins.evil.interfaces import NORMAL
        from kelpye_core_plugins.terminal.interfaces import (
            COPY_MODE_KEYS,
            SETTINGS,
            CommandOutput,
            TERMINAL,
            TERMINAL_INPUT,
            TERMINAL_KEYS,
            TERMINAL_TYPE,
        )
        from kelpye.interfaces.runtime.agent import AgentDetached
        from kelpye.interfaces.runtime.events import BufferClosed, EventRecord, KeyStateChanged
        from kelpye.interfaces.ui.keymap import KeyBind
        from kelpye.interfaces.ui.style import StyledRun
        from kelpye.interfaces.ui.view import View
        from kelpye_core_plugins.terminal.implementations import commands, llm_context
        from kelpye_core_plugins.terminal.implementations.par_term import FACTORY
        from kelpye_core_plugins.terminal.implementations.terminals import Terminals
        from kelpye_core_plugins.terminal.implementations.tools import make_tools

        for setting in SETTINGS:
            api.declare_setting(setting)
        api.register_buffer_type(TERMINAL_TYPE)
        terms = Terminals(api, FACTORY)

        at = api.at(TERMINAL_TYPE)
        at.values.set(core_settings.INITIAL_KEY_STATE, TERMINAL)

        def title(view: View) -> tuple[StyledRun, ...]:
            s = terms.of(view.buffer)
            return (StyledRun(s.view_title() if s is not None else view.buffer.name),)

        at.values.set(core_settings.VIEW_TITLE, title)
        keys = at.state_keymap(TERMINAL)
        keys.bind(*(KeyBind(k, t) if isinstance(t, str) else KeyBind(k, *t) for k, t in TERMINAL_KEYS.items()))
        keys.set_default(TERMINAL_INPUT, keys="all")
        at.state_keymap(NORMAL).bind(*(KeyBind(k, t) for k, t in COPY_MODE_KEYS.items()))
        at.view_decorator(terms.decorate)
        at.add_provider(PLUGIN, CommandOutput.answered_by(terms.command_output))
        at.add_provider("view", llm_context.source(terms))  # shadows the generic LLM Context view source

        commands.register(api, terms)
        for tool in make_tools(terms):
            api.register_extension(tool)

        def on_state(r: EventRecord[KeyStateChanged]) -> None:
            view = api.view(r.event.view)
            if view is not None and r.event.state == TERMINAL:
                terms.sync(view)

        api.subscribe(KeyStateChanged, on_state)
        api.subscribe(BufferClosed, lambda r: terms.closed(r.event.buffer))
        api.subscribe(AgentDetached, lambda r: terms.agent_gone(r.event.session))
