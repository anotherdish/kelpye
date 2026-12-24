"""The ``bufferline`` Plugin (``plugins/bufferline.py``): a row of tabs, one
per listed Buffer, at the top of every Client's Layout, in an order the
Plugin keeps; its Commands follow that order, ``buffer-next`` and
``buffer-previous`` included.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import ClassVar

from kelpye.interfaces.core_defaults import BUFFER, PLAIN
from kelpye.interfaces.core_defaults import NEXT as NEXT_KEYS
from kelpye.interfaces.core_defaults import PREVIOUS as PREVIOUS_KEYS
from kelpye.interfaces.runtime.agent_permissions import PermissionKey, Policy, Tool
from kelpye.interfaces.runtime.plugin import KeyOffer, Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.notification import Level
from kelpye.interfaces.ui.view import Direction
from kelpye_core_plugins.bufferline.interfaces import AGENT_LIST, BUFFERLINE, PLUGIN
from kelpye_core_plugins.bufferline.interfaces.commands import (
    bufferline_goto,
    bufferline_move,
    bufferline_others_close,
    bufferline_pick,
    bufferline_toggle,
)
from kelpye_core_plugins.bufferline.interfaces.keys import BAR_KEYS
from kelpye_core_plugins.editing import EditingPlugin
from kelpye_core_plugins.editing.interfaces.commands import buffer_next, buffer_previous


class BufferlinePlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    # It overrides editing's implementations of buffer_next and buffer_previous, so editing must load first.
    requires: ClassVar[tuple[type[Plugin], ...]] = (EditingPlugin,)
    keys: ClassVar[tuple[KeyOffer, ...]] = (
        KeyOffer(BUFFER, KeyBind("j", bufferline_pick), KeyBind("o", bufferline_others_close), KeyBind("<", bufferline_move.with_args(direction=Direction.LEFT)),
                 KeyBind(">", bufferline_move.with_args(direction=Direction.RIGHT))),
        KeyOffer(PLAIN, *(KeyBind(f"M-{n}", bufferline_goto.with_args(n=n)) for n in range(1, 10))),
        KeyOffer(NEXT_KEYS, KeyBind("b", buffer_next)),
        KeyOffer(PREVIOUS_KEYS, KeyBind("b", buffer_previous)),
        KeyOffer(None, *BAR_KEYS, scope=BUFFERLINE),
    )
    # Reading and moving between tabs and hiding the bar only change Views and the Plugin's
    # order. Left to prompt: the close commands (they can drop unsaved changes).
    agent_permissions: ClassVar[Mapping[PermissionKey, Policy]] = MappingProxyType(
        dict.fromkeys((
            Tool(AGENT_LIST), bufferline_goto, bufferline_move, bufferline_pick, bufferline_toggle,
        ), "allow"))

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces.core_settings import SHOW_MODE_LINE
        from kelpye.interfaces.runtime.events import (
            BufferClosed,
            BufferCreated,
            ClientAttached,
            ClientDetached,
            EventRecord,
            SettingChanged,
            ViewClosed,
            ViewFocused,
            ViewSwitched,
        )
        from kelpye_core_plugins.bufferline.implementations import commands
        from kelpye_core_plugins.bufferline.implementations.bars import Bars
        from kelpye_core_plugins.bufferline.implementations.strip import Strip
        from kelpye_core_plugins.bufferline.interfaces import AUTO_HIDE, FACES, FILTER, SETTINGS

        for setting in (*SETTINGS, *FACES):
            api.declare_setting(setting)
        api.register_buffer_type(BUFFERLINE)
        scoped = api.in_scope(BUFFERLINE)
        scoped.values.set(SHOW_MODE_LINE, False)

        def report(text: str) -> None:
            api.notifications.notify(text, Level.WARNING)

        bars = Bars(api, Strip(api, report))
        scoped.view_decorator(bars.decorate)
        commands.register(api, bars)

        def created(r: EventRecord[BufferCreated]) -> None:
            b = api.buffers.get(r.event.buffer)
            if b is not None:
                bars.strip.opened(b, bars.current)
                bars.sync()

        def closed(r: EventRecord[BufferClosed]) -> None:
            bars.strip.closed(r.event.buffer)
            bars.sync()

        def setting(r: EventRecord[SettingChanged]) -> None:
            if r.event.setting in (AUTO_HIDE, FILTER):
                bars.strip.filter_changed()
                bars.sync()

        api.subscribe(BufferCreated, created)
        api.subscribe(BufferClosed, closed)
        api.subscribe(SettingChanged, setting)
        api.subscribe(ViewFocused, lambda r: bars.focused(r.event.view))
        api.subscribe(ViewSwitched, lambda r: bars.switched(r.event.view, r.event.buffer))
        api.subscribe(ViewClosed, lambda r: bars.view_closed(r.event.view))
        api.subscribe(ClientAttached, lambda r: bars.sync())
        api.subscribe(ClientDetached, lambda r: bars.detached(r.event.client))
        bars.sync()
