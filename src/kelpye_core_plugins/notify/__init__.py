"""The ``notify`` Plugin: toasts for the core's notifications, stacked in a
corner of each Client's screen (``notify/interfaces``).
"""

from __future__ import annotations

from typing import ClassVar

from kelpye.interfaces.runtime.plugin import Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyEntry
from kelpye_core_plugins.notify.interfaces import LEADER_KEYBINDS, PLUGIN


class NotifyPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    leader_keybinds: ClassVar[tuple[KeyEntry, ...]] = LEADER_KEYBINDS

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces.core_defaults import OPEN_NOTIFICATION
        from kelpye.interfaces.core_settings import FOCUSABLE
        from kelpye.interfaces.runtime.command import CommandContext, command
        from kelpye.interfaces.runtime.events import (
            ClientAttached,
            ClientDetached,
            EventRecord,
            SettingChanged,
        )
        from kelpye.interfaces.ui.notification import NotificationAcknowledged, NotificationEvent, Notified
        from kelpye_core_plugins.notify.implementations.toasts import Toasts
        from kelpye_core_plugins.notify.interfaces import CLICK, FACES, SETTINGS, TOAST_KEYS, TOASTS

        for setting in (*SETTINGS, *FACES):
            api.declare_setting(setting)
        api.register_buffer_type(TOASTS)
        at = api.at(TOASTS)
        at.values.set(FOCUSABLE, False)
        at.keymap.bind(*TOAST_KEYS)
        toasts = Toasts(api)
        at.view_decorator(toasts.decorate)

        @command(CLICK, label="open clicked notification", applies_to=TOASTS, internal=True)
        async def click(ctx: CommandContext) -> None:
            """Open the clicked toast's notification in full, acknowledging it."""
            mouse = ctx.mouse
            if mouse is None:
                raise ValueError(f"{CLICK} is for mouse keys on the toasts")
            id = toasts.at(mouse.view, mouse.pos.line) if mouse.pos is not None else None
            if id is not None:
                await api.commands.run(OPEN_NOTIFICATION, view=ctx.view, id=id)

        api.register_command(click)

        def changed(r: EventRecord[NotificationEvent]) -> None:
            toasts.sync(r.event.notification.client)

        def setting(r: EventRecord[SettingChanged]) -> None:
            if r.event.setting in SETTINGS:
                toasts.sync()

        api.subscribe(Notified, changed)
        api.subscribe(NotificationAcknowledged, changed)
        api.subscribe(SettingChanged, setting)
        api.subscribe(ClientAttached, lambda r: toasts.sync(r.event.client))
        api.subscribe(ClientDetached, lambda r: toasts.detached(r.event.client))
        api.present_notifications()
        toasts.sync()
