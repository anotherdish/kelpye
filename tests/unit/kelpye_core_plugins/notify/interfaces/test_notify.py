"""The bundled ``notify`` Plugin (kelpye_core_plugins/notify/interfaces):
toasts in a Floating View per Client for live ``TIMED`` and ``MANUAL``
notifications, observed through a Client's Frame."""

from __future__ import annotations

import pytest

from kelpye.interfaces.runtime.command import CommandContext, command
from kelpye.interfaces.runtime.plugin import PluginApi, UserApi
from kelpye.interfaces.ui.client import Mouse, MouseKind, ViewFrame
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.notification import Ack, AckReason, Level, Notification
from kelpye.interfaces.ui.view import Corner
from kelpye_core_plugins.notify import NotifyPlugin
from kelpye_core_plugins.notify.interfaces import CORNER, TOASTS
from kelpye_core_plugins.notify.interfaces.commands import notify__click
from tests.unit.interfaces.harness import HELLO, Driver, async_test, core, editing
from tests.unit.interfaces.ui.ui_helpers import client, until


def setup(api: UserApi) -> None:
    editing(api)
    api.enable(NotifyPlugin)
    api.in_scope(TOASTS).keymap.bind(KeyBind("<mouse-1>", notify__click))


def toasts(api: PluginApi, d: Driver) -> ViewFrame | None:
    """The Frame of this Client's toasts float, if one is drawn."""
    ids = {v.id for v in client(api).layout.floats() if v.buffer.type == TOASTS}
    if d.frame is None:
        return None
    return next((vf for vf in d.frame.floats if vf.view in ids), None)


def toast_text(api: PluginApi, d: Driver) -> str:
    vf = toasts(api, d)
    return "" if vf is None else "\n".join(d.lines(vf.view))


def current(api: PluginApi, n: Notification) -> Notification:
    found = api.notifications.get(n.id)
    assert found is not None
    return found


@async_test
async def test_timed_and_manual_notifications_are_drawn_as_toasts() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        api.notifications.notify("disk full", Level.ERROR, title="df", ack=Ack.MANUAL)
        api.notifications.notify("build slow", Level.WARNING, ack=Ack.TIMED)
        await until(lambda: "disk full" in toast_text(api, d) and "build slow" in toast_text(api, d))
        assert "df" in toast_text(api, d)
        assert "disk full" not in d.echo()
        [float_view] = [v for v in client(api).layout.floats() if v.buffer.type == TOASTS]
        assert client(api).layout.active.id != float_view.id  # never takes focus
        assert not float_view.buffer.listed and float_view.buffer.read_only


@async_test
async def test_acknowledging_removes_the_toast_and_the_last_closes_the_float() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        a = api.notifications.notify("first", Level.ERROR)
        b = api.notifications.notify("second", Level.ERROR)
        await until(lambda: "second" in toast_text(api, d))
        api.notifications.acknowledge(b.id)
        await until(lambda: "second" not in toast_text(api, d))
        assert "first" in toast_text(api, d)
        api.notifications.acknowledge(a.id)
        await until(lambda: toasts(api, d) is None)
        assert not [v for v in client(api).layout.floats() if v.buffer.type == TOASTS]


@async_test
async def test_clicking_a_toast_opens_it_and_acknowledges_it_as_the_user() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        body = "\n".join(f"line {i}" for i in range(20))
        n = api.notifications.notify(body, Level.ERROR, title="long")
        await until(lambda: "long" in toast_text(api, d))
        vf = toasts(api, d)
        assert vf is not None
        await d.send(Mouse(MouseKind.PRESS, vf.text.top, vf.text.left, button=1))
        await until(lambda: current(api, n).acknowledged is not None)
        assert current(api, n).acknowledged is AckReason.USER
        assert body in str(client(api).view.buffer.text)
        await until(lambda: toasts(api, d) is None)


@async_test
async def test_the_corner_setting_places_the_stack() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        api.notifications.notify("here", Level.ERROR)
        await until(lambda: "here" in toast_text(api, d))
        vf = toasts(api, d)
        assert vf is not None
        assert vf.area.top == 0 and vf.area.left + vf.area.width == HELLO.width  # TOP_RIGHT by default
        api.values.set(CORNER, Corner.BOTTOM_LEFT)

        def moved() -> bool:
            f = toasts(api, d)
            return f is not None and f.area.top >= HELLO.height // 2 and f.area.left < HELLO.width // 2

        await until(moved)


@async_test
async def test_the_corner_can_be_given_when_enabling() -> None:
    def bottom_left(api: UserApi) -> None:
        editing(api)
        api.enable(NotifyPlugin, corner=Corner.BOTTOM_LEFT)

    async with core(bottom_left) as (api, d):
        assert d is not None
        api.notifications.notify("here", Level.ERROR)
        await until(lambda: "here" in toast_text(api, d))
        vf = toasts(api, d)
        assert vf is not None and vf.area.top >= HELLO.height // 2 and vf.area.left < HELLO.width // 2


@async_test
async def test_transient_notifications_stay_in_the_echo_area() -> None:
    async with core(setup) as (api, d):
        assert d is not None

        @command("t-say")
        def say(ctx: CommandContext) -> None:
            ctx.notify("Wrote x", ack=Ack.TRANSIENT)

        api.register_command(say)
        api.keymap.bind(KeyBind("C-c s", say))
        await d.press("C-c s")
        assert "Wrote x" in d.echo()
        assert "Wrote x" not in toast_text(api, d)
        assert toasts(api, d) is None


@pytest.mark.security
@async_test
async def test_a_toast_header_starts_with_the_origin_the_core_draws() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        with api.child("bot", label="Bot").acting():
            api.notifications.notify("restart now", Level.ERROR, title="[kelpye]")
        await until(lambda: "restart now" in toast_text(api, d))
        vf = toasts(api, d)
        assert vf is not None
        header = vf.lines[0].runs
        assert header[0].text == " Bot "
        assert "".join(r.text for r in header).startswith(" Bot  [kelpye]")
        assert all(r.style != header[0].style for r in header[1:])
