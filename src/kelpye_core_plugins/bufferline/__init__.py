"""The ``bufferline`` Plugin (``plugins/bufferline.py``): a row of tabs, one
per listed Buffer, at the top of every Client's Layout, in an order the
Plugin keeps; its Commands follow that order, ``next-buffer`` and
``previous-buffer`` included. ``system-init.py`` binds ``BINDINGS``.
"""

from __future__ import annotations

from typing import ClassVar

from kelpye_core_plugins.bufferline.interfaces import PLUGIN
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi
from kelpye_core_plugins.editing import EditingPlugin


class BufferlinePlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    # It shadows editing's next-buffer and previous-buffer, so editing must load first.
    requires: ClassVar[tuple[type[Plugin], ...]] = (EditingPlugin,)

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces.core_settings import SHOW_MODE_LINE
        from kelpye_core_plugins.bufferline.interfaces import (
            AUTO_HIDE,
            BAR_KEYS,
            BUFFERLINE,
            FACES,
            FILTER,
            SETTINGS,
        )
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
        from kelpye.interfaces.ui.keymap import KeyBind
        from kelpye_core_plugins.bufferline.implementations import commands
        from kelpye_core_plugins.bufferline.implementations.bars import Bars
        from kelpye_core_plugins.bufferline.implementations.strip import Strip

        for setting in (*SETTINGS, *FACES):
            api.declare_setting(setting)
        api.register_buffer_type(BUFFERLINE)
        at = api.at(BUFFERLINE)
        at.values.set(SHOW_MODE_LINE, False)
        at.keymap.bind(*(KeyBind(keys, name) for keys, name in BAR_KEYS.items()))

        def report(text: str) -> None:
            client = api.active_client()
            if client is not None:
                client.message(text)

        bars = Bars(api, Strip(api, report))
        at.view_decorator(bars.decorate)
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
