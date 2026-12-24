"""The ``terminal`` Plugin (``plugins/terminal.py``): terminal emulators on
any Host, their keys and copy mode, the policy over what programs
send, and the ``agent-terminal-*`` Agent Tools.

A terminal is a ``TERMINAL`` Buffer whose Views start in
``LIVE_INPUT``, where the Keymap's default sends every key to the
program; it offers ``TERMINAL_KEYS`` there and ``COPY_MODE_KEYS`` in evil's
normal state, both in ``TERMINAL`` Buffers only, and ``ESCAPE_KEYS`` in its
``TERMINAL_ESCAPE`` group.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.core_defaults import LOCAL, OPEN
from kelpye.interfaces.runtime.agent_permissions import PermissionKey, Policy, Tool
from kelpye.interfaces.runtime.plugin import KeyDefault, KeyOffer, Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.view_type import INPUT, LIVE_INPUT
from kelpye_core_plugins.evil import EvilPlugin
from kelpye_core_plugins.evil.interfaces import NORMAL
from kelpye_core_plugins.terminal.interfaces import (
    AGENT_HISTORY,
    AGENT_READ_SCREEN,
    PLUGIN,
    TERMINAL,
    TERMINAL_ESCAPE,
)
from kelpye_core_plugins.terminal.interfaces.commands import (
    terminal__input,
    terminal__read_only,
    terminal_copy_mode,
    terminal_copy_mode_stop,
    terminal_default,
    terminal_new,
    terminal_restart,
)
from kelpye_core_plugins.terminal.interfaces.keys import COPY_MODE_KEYS, ESCAPE_KEYS, TERMINAL_KEYS


class TerminalPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    requires: ClassVar[tuple[type[Plugin], ...]] = (EvilPlugin,)  # copy mode is evil's normal state
    keys: ClassVar[tuple[KeyOffer, ...]] = (
        KeyOffer(OPEN, KeyBind("t", terminal_new), KeyBind("T", terminal_default)),
        KeyOffer(None, *TERMINAL_KEYS, KeyDefault(terminal__input, keys="all"),
                 scope=TERMINAL & LIVE_INPUT),
        KeyOffer(None, *COPY_MODE_KEYS, scope=TERMINAL & NORMAL),
        KeyOffer(TERMINAL_ESCAPE, *ESCAPE_KEYS),
        KeyOffer(LOCAL, KeyBind("r", terminal_restart), scope=TERMINAL),
    )
    # Copy mode and back only change a View; reading a terminal's screen and command history is
    # like reading any Buffer. Left to prompt: starting terminals, keys and pastes into them
    # (they run programs), opening links, agent-terminal-run and agent-terminal-keys-send. A
    # program's clipboard read in a terminal an agent has used never goes past
    # agent-read-clipboard.
    agent_permissions: ClassVar[Mapping[PermissionKey, Policy]] = MappingProxyType(dict.fromkeys(
        (
            Tool(AGENT_READ_SCREEN), Tool(AGENT_HISTORY), terminal_copy_mode, terminal_copy_mode_stop,
            terminal__read_only,
        ), "allow"))

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces import core_settings
        from kelpye_core_plugins.terminal.interfaces import SETTINGS, CommandOutput
        from kelpye.interfaces.runtime.agent import AgentDetached
        from kelpye.interfaces.runtime.events import BufferClosed, EventRecord, ViewTypesChanged, ViewCreated, ViewSwitched
        from kelpye.interfaces.ui.style import StyledRun
        from kelpye.interfaces.ui.view import View
        from kelpye_core_plugins.terminal.implementations import commands, llm_context
        from kelpye_core_plugins.terminal.implementations.default_terminal import DefaultTerminal
        from kelpye_core_plugins.terminal.implementations.par_term import FACTORY
        from kelpye_core_plugins.terminal.implementations.terminals import Terminals
        from kelpye_core_plugins.terminal.implementations.tools import make_tools

        for setting in SETTINGS:
            api.declare_setting(setting)
        api.register_buffer_type(TERMINAL)
        terms = Terminals(api, FACTORY)
        default = DefaultTerminal(api, terms)

        scoped = api.in_scope(TERMINAL)
        scoped.values.update(core_settings.INITIAL_VIEW_TYPES, {INPUT: LIVE_INPUT})

        def title(view: View) -> tuple[StyledRun, ...]:
            s = terms.of(view.buffer)
            return (StyledRun(s.view_title() if s is not None else view.buffer.name),)

        scoped.values.set(core_settings.VIEW_TITLE, title)
        scoped.view_decorator(terms.decorate)
        scoped.add_provider(PLUGIN, CommandOutput.answered_by(terms.command_output))
        scoped.add_provider("view", llm_context.source(terms))  # shadows the generic LLM Context view source

        commands.register(api, terms, default)
        for tool in make_tools(terms):
            api.register_extension(tool)

        def on_shown(r: EventRecord[ViewTypesChanged] | EventRecord[ViewSwitched]) -> None:
            view = api.view(r.event.view)
            if view is not None:
                terms.sync(view)

        api.subscribe(ViewTypesChanged, on_shown)
        api.subscribe(ViewSwitched, on_shown)  # from a View already in LIVE_INPUT, such as the Console's
        api.subscribe(ViewCreated, default.on_shown)
        api.subscribe(ViewSwitched, default.on_shown)
        api.subscribe(BufferClosed, lambda r: terms.closed(r.event.buffer))
        api.subscribe(AgentDetached, lambda r: terms.agent_gone(r.event.session))
