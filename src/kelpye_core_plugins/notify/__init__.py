"""The ``notify`` Plugin: toasts for the core's notifications, stacked in a
corner of each Client's screen (``notify/interfaces``).
"""

from __future__ import annotations

from typing import ClassVar

from kelpye.interfaces.commands import notification_open, notifications_acknowledge, notifications_show
from kelpye.interfaces.core_defaults import NOTIFY
from kelpye.interfaces.runtime.declaration import implements
from kelpye.interfaces.runtime.plugin import KeyOffer, Plugin, PluginApi
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins.notify.interfaces import PLUGIN, TOASTS
from kelpye_core_plugins.notify.interfaces import commands as declared


class NotifyPlugin(Plugin):
    name: ClassVar[str] = PLUGIN
    keys: ClassVar[tuple[KeyOffer, ...]] = (
        KeyOffer(NOTIFY, KeyBind("o", notification_open), KeyBind("a", notifications_acknowledge),
                 KeyBind("h", notifications_show)),
        KeyOffer(None, KeyBind("<mouse-1>", declared.notify__click), scope=TOASTS),
    )

    def activate(self, api: PluginApi) -> None:
        from kelpye.interfaces.core_settings import FOCUSABLE
        from kelpye.interfaces.runtime.command import CommandContext
        from kelpye.interfaces.runtime.events import (
            ClientAttached,
            ClientDetached,
            EventRecord,
            SettingChanged,
        )
        from kelpye.interfaces.ui.notification import NotificationAcknowledged, NotificationEvent, Notified
        from kelpye_core_plugins.notify.implementations.toasts import Toasts
        from kelpye_core_plugins.notify.interfaces import FACES, SETTINGS, TOASTS

        for setting in (*SETTINGS, *FACES):
            api.declare_setting(setting)
        api.register_buffer_type(TOASTS)
        scoped = api.in_scope(TOASTS)
        scoped.values.set(FOCUSABLE, False)
        toasts = Toasts(api)
        scoped.view_decorator(toasts.decorate)

        @implements(declared.notify__click)
        async def click(ctx: CommandContext) -> None:
            mouse = ctx.mouse
            if mouse is None:
                raise ValueError(f"{declared.notify__click.name} is for mouse keys on the toasts")
            id = toasts.at(mouse.view, mouse.pos.line) if mouse.pos is not None else None
            if id is not None:
                await api.commands.run(notification_open.with_args(id=id), view=ctx.view)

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
