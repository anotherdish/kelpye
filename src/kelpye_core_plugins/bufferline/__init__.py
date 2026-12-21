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
from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.runtime.plugin import KeyOffer, Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.notification import Level
from kelpye_core_plugins.bufferline.interfaces import (
    AGENT_LIST,
    BAR_KEYS,
    BUFFERLINE,
    CLOSE_OTHERS,
    GOTO,
    MOVE,
    NEXT,
    PICK,
    PLUGIN,
    PREVIOUS,
    TOGGLE,
)
from kelpye_core_plugins.editing import EditingPlugin


class BufferlinePlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    # It shadows editing's buffer-next and buffer-previous, so editing must load first.
    requires: ClassVar[tuple[type[Plugin], ...]] = (EditingPlugin,)
    keys: ClassVar[tuple[KeyOffer, ...]] = (
        KeyOffer(BUFFER, KeyBind("j", PICK), KeyBind("o", CLOSE_OTHERS), KeyBind("<", MOVE, {"direction": "left"}),
                 KeyBind(">", MOVE, {"direction": "right"})),
        KeyOffer(PLAIN, *(KeyBind(f"M-{n}", GOTO, {"n": n}) for n in range(1, 10))),
        KeyOffer(NEXT_KEYS, KeyBind("b", NEXT)),
        KeyOffer(PREVIOUS_KEYS, KeyBind("b", PREVIOUS)),
        KeyOffer(None, *(KeyBind(keys, name) for keys, name in BAR_KEYS.items()), at=BUFFERLINE),
    )
    # Reading and moving between tabs and hiding the bar only change Views and the Plugin's
    # order. Left to prompt: the close commands (they can drop unsaved changes).
    agent_permissions: ClassVar[Mapping[str, Policy]] = MappingProxyType(
        dict.fromkeys((AGENT_LIST, GOTO, MOVE, PICK, TOGGLE), "allow"))

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces.core_settings import SHOW_MODE_LINE
        from kelpye_core_plugins.bufferline.interfaces import AUTO_HIDE, FACES, FILTER, SETTINGS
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

        for setting in (*SETTINGS, *FACES):
            api.declare_setting(setting)
        api.register_buffer_type(BUFFERLINE)
        at = api.at(BUFFERLINE)
        at.values.set(SHOW_MODE_LINE, False)

        def report(text: str) -> None:
            api.notifications.notify(text, Level.WARNING)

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
