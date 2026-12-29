"""The ``terminal`` Plugin (``plugins/terminal.py``): terminal emulators on
any Host, their keys and copy mode, the policy over what programs
send, and the ``agent-terminal-*`` Agent Tools.

A terminal is a ``TERMINAL`` Buffer, a kind of Console (``console``). In
``LIVE_INPUT`` the Keymap's default sends every key to the program; browsing
it is copy mode. It offers ``TERMINAL_KEYS`` there and ``COPY_MODE_KEYS`` in evil's
normal state, both in ``TERMINAL`` Buffers only, and ``ESCAPE_KEYS`` in its
``TERMINAL_ESCAPE`` group.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, ClassVar

from kelpye.interfaces.core_defaults import LOCAL, OPEN
from kelpye.interfaces.runtime.agent_permissions import PermissionKey, Policy, Tool
from kelpye.interfaces.runtime.plugin import KeyDefault, KeyOffer, Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.view_type import LIVE_INPUT
from kelpye_core_plugins.browser import BrowserPlugin
from kelpye_core_plugins.console import ConsolePlugin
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
    terminal_default,
    terminal_new,
    terminal_restart,
)
from kelpye_core_plugins.terminal.interfaces.keys import COPY_MODE_KEYS, ESCAPE_KEYS, TERMINAL_KEYS

if TYPE_CHECKING:
    from kelpye.interfaces.runtime.terminal import LiveTerminal


class TerminalPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    requires: ClassVar[tuple[type[Plugin], ...]] = (ConsolePlugin, BrowserPlugin)
    keys: ClassVar[tuple[KeyOffer, ...]] = (
        KeyOffer(OPEN, KeyBind("t", terminal_new), KeyBind("T", terminal_default)),
        KeyOffer(None, *TERMINAL_KEYS, KeyDefault(terminal__input, keys="all"),
                 scope=TERMINAL & LIVE_INPUT),
        KeyOffer(None, *COPY_MODE_KEYS, scope=TERMINAL & NORMAL),
        KeyOffer(TERMINAL_ESCAPE, *ESCAPE_KEYS),
        KeyOffer(LOCAL, KeyBind("r", terminal_restart), scope=TERMINAL),
    )
    # Reading a terminal's screen and command history is
    # like reading any Buffer. Left to prompt: starting terminals, keys and pastes into them
    # (they run programs), opening links, agent-terminal-run and agent-terminal-keys-send. A
    # program's clipboard read in a terminal an agent has used never goes past
    # agent-read-clipboard.
    agent_permissions: ClassVar[Mapping[PermissionKey, Policy]] = MappingProxyType(dict.fromkeys(
        (
            Tool(AGENT_READ_SCREEN), Tool(AGENT_HISTORY), terminal__read_only,
        ), "allow"))

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces import core_settings
        from kelpye.interfaces.runtime.agent import AgentDetached
        from kelpye.interfaces.runtime.events import (
            EventRecord,
            TerminalEnded,
            ViewCreated,
            ViewSwitched,
            ViewTypesChanged,
        )
        from kelpye.interfaces.runtime.terminal import TerminalClipboard
        from kelpye.interfaces.ui.console import Console
        from kelpye.interfaces.ui.style import StyledRun
        from kelpye.interfaces.ui.view import View
        from kelpye_core_plugins.console.interfaces import ConsolePlacement
        from kelpye_core_plugins.terminal.implementations import commands, llm_context
        from kelpye_core_plugins.terminal.implementations.clipboard import Clipboard
        from kelpye_core_plugins.terminal.implementations.default_terminal import DefaultTerminals
        from kelpye_core_plugins.terminal.implementations.terminals import Terminals, view_title
        from kelpye_core_plugins.terminal.implementations.tools import make_tools
        from kelpye_core_plugins.terminal.interfaces import SETTINGS

        for setting in SETTINGS:
            api.declare_setting(setting)
        terms = Terminals(api)

        scoped = api.in_scope(TERMINAL)
        scoped.provide(Console, terms)
        scoped.provide(TerminalClipboard, Clipboard(api))

        def title(view: View) -> tuple[StyledRun, ...]:
            t = api.terminals.get(view.buffer)
            return (StyledRun(view_title(t) if t is not None else view.buffer.name),)

        scoped.values.set(core_settings.VIEW_TITLE, title)
        scoped.add_provider("view", llm_context.source(api.terminals))  # shadows the generic LLM Context view source

        commands.register(api, terms, DefaultTerminals(api, terms))
        for tool in make_tools(terms):
            api.register_extension(tool)

        def on_shown(r: EventRecord[ViewTypesChanged] | EventRecord[ViewSwitched] | EventRecord[ViewCreated]) -> None:
            view = api.view(r.event.view)
            if view is not None:
                terms.sync(view)

        def on_ended(r: EventRecord[TerminalEnded]) -> None:
            for t in api.terminals.all():
                if t.buffer.id == r.event.buffer and not terms.close_ended(t):
                    sync_views(t)

        def sync_views(t: LiveTerminal) -> None:
            for view in list(terms.views(t)):
                terms.sync(view)

        api.subscribe(ViewTypesChanged, on_shown)
        api.subscribe(ViewSwitched, on_shown)
        api.subscribe(ViewCreated, on_shown)
        api.subscribe(TerminalEnded, on_ended)
        api.subscribe(AgentDetached, lambda r: terms.forget(r.event.session))
        for t in api.terminals.all():  # kept over a Reload
            if terms.close_ended(t):
                continue
            if t.root is not None:
                api.service(ConsolePlacement).adopt(t.buffer)
            sync_views(t)
