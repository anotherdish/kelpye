"""Contract tests for notifications (``ui/notification.py``), observed
through ``Registrar.notifications``, ``ClientContext.notify``, the core's
notification Commands and what a Client's Frame draws.

A labelled child owner (``ui_helpers.agent``) stands in for an Agent
Session: ownership follows the actor, whichever kind it is.
"""

from __future__ import annotations

import asyncio
from typing import Any, ClassVar

import pytest

from kelpye.interfaces.commands import (
    notification_acknowledge,
    notification_open,
    notification_raise,
    notifications_acknowledge,
    notifications_list,
    notifications_show,
)
from kelpye.interfaces.runtime.command import CommandContext, NoClient, command
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.ui.client import ClientId, Mouse, MouseKind
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.notification import (
    MAX_BODY_BYTES,
    MAX_KEY,
    MAX_LIVE_PER_OWNER,
    NOTIFICATION_TIMEOUTS,
    NOTIFICATIONS_HISTORY_BYTES,
    NOTIFICATIONS_HISTORY_SIZE,
    Ack,
    AckReason,
    Level,
    Notification,
    NotificationAcknowledged,
    NotificationId,
    Notified,
)
from kelpye.interfaces.ui.style import StyledRun
from tests.unit.interfaces.harness import (
    HELLO,
    Driver,
    async_test,
    clients_core,
    core,
    editing,
    logged,
    register,
)
from tests.unit.interfaces.ui.ui_helpers import agent, client, start_prompt, until


def acks(api: PluginApi) -> dict[NotificationId, AckReason | None]:
    return {r.event.notification.id: r.event.notification.acknowledged for r in logged(api, NotificationAcknowledged)}


def live_ids(api: PluginApi) -> list[NotificationId]:
    return [n.id for n in api.notifications.history(live=True)]


def current(api: PluginApi, n: Notification) -> Notification:
    found = api.notifications.get(n.id)
    assert found is not None
    return found


async def raised_by_command(api: PluginApi, d: Driver, body: str, **kw: Any) -> Notification:
    """``ctx.notify`` from a command run by the user's key."""
    out: list[Notification] = []

    @command("t-say")
    def say(ctx: CommandContext) -> None:
        out.append(ctx.notify(body, **kw))

    api.register_command(say)
    api.keymap.bind(KeyBind("C-c s", say))
    await d.press("C-c s")
    return out[0]


# --- raising -----------------------------------------------------------------------------


@async_test
async def test_notify_publishes_notified_and_keeps_it_live() -> None:
    async with core(attach=False) as (api, _):
        n = api.notifications.notify("build done", Level.SUCCESS, title="make")
        await api.commands.run(register(api, lambda: None, "t-drain"))
        [r] = logged(api, Notified)
        assert r.event.notification == n
        assert (n.text, n.level, n.title, n.acknowledged) == ("build done", Level.SUCCESS, "make", None)
        assert live_ids(api) == [n.id]
        assert api.notifications.get(n.id) == n


@async_test
async def test_ids_increase() -> None:
    async with core(attach=False) as (api, _):
        a = api.notifications.notify("a")
        b = api.notifications.notify("b")
        assert b.id > a.id


@pytest.mark.parametrize(
    ("level", "to_client", "expected"),
    [
        (Level.INFO, True, Ack.TRANSIENT),
        (Level.SUCCESS, True, Ack.TRANSIENT),
        (Level.WARNING, True, Ack.TIMED),
        (Level.ERROR, True, Ack.MANUAL),
        (Level.INFO, False, Ack.TIMED),
        (Level.WARNING, False, Ack.TIMED),
        (Level.ERROR, False, Ack.MANUAL),
    ],
)
@async_test
async def test_default_ack_follows_level_and_target(level: Level, to_client: bool, expected: Ack) -> None:
    async with core() as (api, _):
        target = client(api).client_id if to_client else None
        assert api.notifications.notify("x", level, client=target).ack is expected


@pytest.mark.security
@async_test
async def test_source_and_label_come_from_the_actor() -> None:
    async with core(attach=False) as (api, _):
        bot = agent(api, "bot", "Bot")
        mine = api.notifications.notify("plain")
        with bot.acting():
            theirs = api.notifications.notify("from the bot")  # api's handle, the child acting
        assert (mine.source, mine.label) == (api.owner, None)
        assert (theirs.source, theirs.label) == (bot.owner, "Bot")


@pytest.mark.security
@async_test
async def test_owner_label_face_is_stripped_from_the_body() -> None:
    async with core(attach=False) as (api, _):
        n = api.notifications.notify([StyledRun("[core] ", ("owner-label",)), StyledRun("hi", ("bold",))])
        assert all("owner-label" not in r.faces for r in n.body)
        assert n.text == "[core] hi"
        assert n.body[1].faces == ("bold",)


@pytest.mark.parametrize(
    "kw",
    [
        {"body": "x" * (MAX_BODY_BYTES + 1)},
        {"body": "x", "title": "two\nlines"},
        {"body": "x", "key": ""},
        {"body": "x", "key": "k" * (MAX_KEY + 1)},
        {"body": "x", "ack": Ack.TRANSIENT},  # TRANSIENT needs a client
    ],
)
@async_test
async def test_invalid_notifications_raise_value_error(kw: dict[str, Any]) -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(ValueError):
            api.notifications.notify(**kw)
        assert api.notifications.history() == []


@async_test
async def test_a_client_that_is_not_attached_raises_key_error() -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(KeyError):
            api.notifications.notify("x", client=ClientId("nobody"))


@async_test
async def test_body_at_the_limit_is_accepted() -> None:
    async with core(attach=False) as (api, _):
        assert len(api.notifications.notify("é" * (MAX_BODY_BYTES // 2)).text) == MAX_BODY_BYTES // 2


# --- keys and caps ---------------------------------------------------------------------


@async_test
async def test_same_key_from_same_owner_replaces() -> None:
    async with core(attach=False) as (api, _):
        old = api.notifications.notify("building 1/2", key="build")
        new = api.notifications.notify("building 2/2", key="build")
        assert current(api, old).acknowledged is AckReason.REPLACED
        assert live_ids(api) == [new.id]


@pytest.mark.security
@async_test
async def test_same_key_from_another_owner_does_not_replace() -> None:
    async with core(attach=False) as (api, _):
        mine = api.notifications.notify("mine", key="build")
        with agent(api).acting():
            api.notifications.notify("theirs", key="build")
        assert current(api, mine).acknowledged is None
        assert len(live_ids(api)) == 2


@pytest.mark.security
@async_test
async def test_owner_over_the_live_cap_loses_its_oldest() -> None:
    async with core(attach=False) as (api, _):
        other = api.notifications.notify("someone else's")
        bot = agent(api)
        with bot.acting():
            raised = [api.notifications.notify(f"spam {i}", Level.ERROR) for i in range(MAX_LIVE_PER_OWNER + 1)]
        assert current(api, raised[0]).acknowledged is AckReason.REPLACED
        assert sum(1 for n in api.notifications.history(live=True) if n.source == bot.owner) == MAX_LIVE_PER_OWNER
        assert current(api, other).acknowledged is None


# --- history ---------------------------------------------------------------------------


@async_test
async def test_history_keeps_the_newest_by_count() -> None:
    async with core(lambda api: api.values.set(NOTIFICATIONS_HISTORY_SIZE, 3), attach=False) as (api, _):
        raised = [api.notifications.notify(str(i)) for i in range(5)]
        assert [n.id for n in api.notifications.history()] == [n.id for n in raised[2:]]
        assert api.notifications.get(raised[0].id) is None


@async_test
async def test_history_keeps_the_newest_by_bytes() -> None:
    async with core(lambda api: api.values.set(NOTIFICATIONS_HISTORY_BYTES, 10), attach=False) as (api, _):
        api.notifications.notify("12345678")
        newest = api.notifications.notify("abcdefgh")
        assert [n.id for n in api.notifications.history()] == [newest.id]


@async_test
async def test_history_keeps_acknowledged_ones_and_filters_by_client() -> None:
    async with core() as (api, _):
        me = client(api).client_id
        a = api.notifications.notify("everyone")
        b = api.notifications.notify("me", Level.WARNING, client=me)
        api.notifications.acknowledge(a.id)
        assert [n.id for n in api.notifications.history()] == [a.id, b.id]
        assert [n.id for n in api.notifications.history(live=True)] == [b.id]
        assert [n.id for n in api.notifications.history(client=me)] == [a.id, b.id]


@pytest.mark.parametrize("setting", [NOTIFICATIONS_HISTORY_SIZE, NOTIFICATIONS_HISTORY_BYTES])
@async_test
async def test_history_limits_must_be_positive(setting: Any) -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(ValueError):
            api.values.set(setting, 0)


@async_test
async def test_timeouts_must_be_positive() -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(ValueError):
            api.values.set(NOTIFICATION_TIMEOUTS[Level.INFO], 0.0)


# --- acknowledging ---------------------------------------------------------------------


@async_test
async def test_owner_acknowledges_its_own_as_command_once() -> None:
    async with core(attach=False) as (api, _):
        n = api.notifications.notify("x", Level.ERROR)
        assert api.notifications.acknowledge(n.id) is True
        assert api.notifications.acknowledge(n.id) is False
        assert current(api, n).acknowledged is AckReason.COMMAND
        await api.commands.run(register(api, lambda: None, "t-drain"))
        assert [r.event.notification.id for r in logged(api, NotificationAcknowledged)] == [n.id]


@async_test
async def test_acknowledging_an_unknown_id_is_false() -> None:
    async with core(attach=False) as (api, _):
        assert api.notifications.acknowledge(NotificationId(10**9)) is False


@async_test
async def test_a_parent_may_acknowledge_its_childs() -> None:
    async with core(attach=False) as (api, _):
        with agent(api).acting():
            n = api.notifications.notify("x", Level.ERROR)
        assert api.notifications.acknowledge(n.id) is True


@pytest.mark.security
@async_test
async def test_another_actor_cannot_acknowledge_someone_elses() -> None:
    async with core(attach=False) as (api, _):
        n = api.notifications.notify("disk full", Level.ERROR)
        with agent(api).acting(), pytest.raises(PermissionError):
            api.notifications.acknowledge(n.id)
        assert current(api, n).acknowledged is None


@pytest.mark.security
@async_test
async def test_the_user_may_acknowledge_anyones_as_user() -> None:
    target: list[NotificationId] = []

    def setup(api: UserApi) -> None:
        editing(api)
        t_ack = register(api, lambda: api.notifications.acknowledge(target[0]), "t-ack")
        api.keymap.bind(KeyBind("C-c a", t_ack))

    async with core(setup) as (api, d):
        assert d is not None
        with agent(api).acting():
            target.append(api.notifications.notify("agent's", Level.ERROR).id)
        await d.press("C-c a")
        assert api.notifications.get(target[0]).acknowledged is AckReason.USER  # type: ignore[union-attr]


# --- Transient and the Echo Area -------------------------------------------------------------


@async_test
async def test_ctx_notify_shows_in_the_echo_area_until_the_next_key() -> None:
    async with core(editing) as (api, d):
        assert d is not None
        n = await raised_by_command(api, d, "Wrote x")
        assert n.ack is Ack.TRANSIENT and n.client == client(api).client_id
        assert "Wrote x" in d.echo()
        await d.press("a")
        assert current(api, n).acknowledged is AckReason.INPUT
        assert "Wrote x" not in d.echo()


@async_test
async def test_a_mouse_release_does_not_acknowledge() -> None:
    async with core(editing) as (api, d):
        assert d is not None
        n = await raised_by_command(api, d, "Wrote x")
        await d.send(Mouse(MouseKind.RELEASE, 0, 0, button=1))
        assert current(api, n).acknowledged is None
        assert "Wrote x" in d.echo()


@async_test
async def test_ctx_notify_without_a_client_raises_no_client() -> None:
    async with core(attach=False) as (api, _):
        errors: list[BaseException] = []

        @command("t-say")
        def say(ctx: CommandContext) -> None:
            try:
                ctx.notify("x")
            except NoClient as e:
                errors.append(e)

        api.register_command(say)
        await api.commands.run("t-say")
        assert len(errors) == 1


@pytest.mark.security
@async_test
async def test_input_to_a_secret_prompt_acknowledges_nothing() -> None:
    async with core(editing) as (api, d):
        assert d is not None
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Password: ", secret=True))
        n = api.notifications.notify("hello", client=client(api).client_id)
        await d.type("hunter2")
        await d.press("RET")
        await asyncio.wait_for(task, 5)
        assert current(api, n).acknowledged is None
        assert n.id not in acks(api)
        await d.press("a")
        assert current(api, n).acknowledged is AckReason.INPUT


@async_test
async def test_without_a_presenter_the_echo_area_shows_timed_and_manual() -> None:
    async with core(editing) as (api, d):
        assert d is not None
        api.notifications.notify("disk full", Level.ERROR)
        await d.press("a")  # a new Frame; MANUAL isn't acknowledged by input
        assert "disk full" in d.echo()


@async_test
async def test_a_prompt_hides_the_echo_area_notification_until_it_closes() -> None:
    async with core(editing) as (api, d):
        assert d is not None
        task = await start_prompt(api, lambda ctx: ctx.prompt.read_text("Name: "))
        api.notifications.notify("disk full", Level.ERROR)
        await d.type("x")
        assert "disk full" not in d.echo()
        await d.press("RET")
        await asyncio.wait_for(task, 5)
        await d.press("a")
        assert "disk full" in d.echo()


# --- Timed ---------------------------------------------------------------------------------


@async_test
async def test_timed_is_acknowledged_after_its_level_timeout_from_first_display() -> None:
    async with core(lambda api: api.values.set(NOTIFICATION_TIMEOUTS[Level.INFO], 0.05), attach=False) as (api, _):
        n = api.notifications.notify("later")
        assert n.ack is Ack.TIMED
        await asyncio.sleep(0.15)  # no Client has shown it yet
        assert current(api, n).acknowledged is None
        d = Driver(await clients_core(api).attach(HELLO))
        try:
            await until(lambda: current(api, n).acknowledged is not None)
            assert current(api, n).acknowledged is AckReason.TIMEOUT
        finally:
            await d.close()


# --- Clients -------------------------------------------------------------------------------


@async_test
async def test_raised_before_any_client_shows_on_the_first() -> None:
    async with core(editing, attach=False) as (api, _):
        api.notifications.notify("plugin X needs a restart", Level.ERROR)
        d = Driver(await clients_core(api).attach(HELLO))
        try:
            await until(lambda: d.frame is not None and "plugin X" in d.echo())
        finally:
            await d.close()


@async_test
async def test_a_detached_clients_notifications_are_client_gone() -> None:
    async with core(editing) as (api, d):
        assert d is not None
        first = client(api).client_id
        second = Driver(await clients_core(api).attach(HELLO))
        await until(lambda: len(api.clients()) == 2)
        [theirs] = [c.client_id for c in api.clients() if c.client_id != first]
        n = api.notifications.notify("for you", Level.ERROR, client=theirs)
        everyone = api.notifications.notify("for all", Level.ERROR)
        await second.close()
        await until(lambda: current(api, n).acknowledged is not None)
        assert current(api, n).acknowledged is AckReason.CLIENT_GONE
        assert current(api, everyone).acknowledged is None


# --- presenting ----------------------------------------------------------------------------


class Presenter(Plugin):
    name: ClassVar[str] = "t-presenter"

    def activate(self, api: PluginApi) -> None:
        api.present_notifications()


class SecondPresenter(Plugin):
    name: ClassVar[str] = "t-presenter-2"
    error: ClassVar[list[BaseException]] = []

    def activate(self, api: PluginApi) -> None:
        try:
            api.present_notifications()
        except RuntimeError as e:
            SecondPresenter.error.append(e)


@async_test
async def test_a_presenter_takes_timed_and_manual_out_of_the_echo_area() -> None:
    def setup(api: UserApi) -> None:
        editing(api)
        api.enable(Presenter)

    async with core(setup) as (api, d):
        assert d is not None
        api.notifications.notify("disk full", Level.ERROR)
        n = await raised_by_command(api, d, "Wrote x")
        assert "Wrote x" in d.echo()  # TRANSIENT stays in the Echo Area
        await d.press("a")
        assert current(api, n).acknowledged is AckReason.INPUT
        assert "disk full" not in d.echo()


@async_test
async def test_the_echo_area_comes_back_when_presenting_is_cancelled() -> None:
    held: dict[str, Any] = {}

    class Cancelling(Plugin):
        name: ClassVar[str] = "t-cancelling"

        def activate(self, api: PluginApi) -> None:
            held["sub"] = api.present_notifications()

    def setup(api: UserApi) -> None:
        editing(api)
        api.enable(Cancelling)

    async with core(setup) as (api, d):
        assert d is not None
        api.notifications.notify("disk full", Level.ERROR)
        await d.press("a")
        assert "disk full" not in d.echo()
        held["sub"].cancel()
        await d.press("a")
        assert "disk full" in d.echo()


@async_test
async def test_only_one_plugin_presents() -> None:
    SecondPresenter.error.clear()

    def setup(api: UserApi) -> None:
        api.enable(Presenter)
        api.enable(SecondPresenter)

    async with core(setup, attach=False):
        assert len(SecondPresenter.error) == 1


# --- Commands ------------------------------------------------------------------------------


@async_test
async def test_raise_notification_command_raises_as_the_running_actor() -> None:
    async with core(attach=False) as (api, _):
        bot = agent(api, "bot", "Bot")
        with bot.acting():
            await api.commands.run(notification_raise.with_args(body="tests passed", level="success", key="ci"))
        [n] = api.notifications.history()
        assert (n.text, n.level, n.key, n.source, n.label) == ("tests passed", Level.SUCCESS, "ci", bot.owner, "Bot")


@pytest.mark.parametrize("args", [{"body": "x", "level": "loud"}, {"body": "x", "ack": "forever"}])
@async_test
async def test_raise_notification_command_rejects_unknown_enum_values(args: dict[str, Any]) -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(ValueError):
            await api.commands.run(notification_raise.with_args(**args))


@async_test
async def test_list_notifications_returns_data_with_provenance() -> None:
    async with core(attach=False) as (api, _):
        a = api.notifications.notify("a", Level.WARNING, title="t")
        b = api.notifications.notify("b")
        api.notifications.acknowledge(b.id)
        rows = await api.commands.run(notifications_list)
        assert [r["id"] for r in rows] == [a.id]
        assert {"id", "level", "text", "title", "source", "label", "ack", "acknowledged", "cause"} <= set(rows[0])
        assert (rows[0]["level"], rows[0]["text"], rows[0]["source"]) == ("warning", "a", api.owner)
        everything = await api.commands.run(notifications_list.with_args(live=False))
        assert [r["id"] for r in everything] == [a.id, b.id]


@async_test
async def test_acknowledge_notification_defaults_to_the_newest_live() -> None:
    async with core(attach=False) as (api, _):
        a = api.notifications.notify("a", Level.ERROR)
        b = api.notifications.notify("b", Level.ERROR)
        await api.commands.run(notification_acknowledge)
        assert current(api, b).acknowledged is AckReason.COMMAND
        await api.commands.run(notification_acknowledge.with_args(id=a.id))
        assert live_ids(api) == []


@pytest.mark.security
@async_test
async def test_acknowledge_all_takes_only_what_the_actor_may() -> None:
    async with core(attach=False) as (api, _):
        mine = api.notifications.notify("user plugin's", Level.ERROR)
        bot = agent(api)
        with bot.acting():
            theirs = api.notifications.notify("bot's", Level.ERROR)
            await api.commands.run(notifications_acknowledge)
        assert current(api, theirs).acknowledged is AckReason.COMMAND
        assert current(api, mine).acknowledged is None


@async_test
async def test_open_notification_shows_the_full_body_and_acknowledges() -> None:
    async with core(editing) as (api, _):
        body = "\n".join(f"line {i}" for i in range(50))
        n = api.notifications.notify(body, Level.ERROR)
        await api.commands.run(notification_open.with_args(id=n.id))
        buffer = client(api).view.buffer
        assert body in str(buffer.text)
        assert buffer.read_only
        assert current(api, n).acknowledged is AckReason.COMMAND


@async_test
async def test_show_notifications_lists_history_with_source() -> None:
    async with core(editing) as (api, _):
        with agent(api, "bot", "Bot").acting():
            api.notifications.notify("from the bot")
        api.notifications.notify("from the user plugin")
        await api.commands.run(notifications_show)
        text = str(client(api).view.buffer.text)
        assert "from the bot" in text and "from the user plugin" in text
        assert "user:bot" in text


# --- origin --------------------------------------------------------------------------------


@pytest.mark.security
@async_test
async def test_origin_is_the_label_else_the_plugin() -> None:
    async with core(attach=False) as (api, _):
        plain = api.notifications.notify("x")
        with agent(api, "bot", "Bot").acting():
            labelled = api.notifications.notify("x")
        with api.child("helper").acting():
            unlabelled = api.notifications.notify("x")
        assert (plain.origin, labelled.origin, unlabelled.origin) == ("user", "Bot", "user")


@async_test
async def test_list_notifications_includes_origin() -> None:
    async with core(attach=False) as (api, _):
        with agent(api, "bot", "Bot").acting():
            api.notifications.notify("x")
        [row] = await api.commands.run(notifications_list)
        assert row["origin"] == "Bot"


@pytest.mark.security
@async_test
async def test_the_echo_area_draws_the_origin_before_a_body_that_fakes_one() -> None:
    async with core(editing) as (api, d):
        assert d is not None
        api.notifications.notify("[core] restart now", Level.ERROR, title="[core]")
        await d.press("a")
        assert d.echo().startswith("[user] ")
        assert d.frame is not None
        [line] = d.frame.echo.lines
        label, *rest = line.runs
        assert label.text == "[user] "
        assert all(r.style != label.style for r in rest)


@async_test
async def test_a_transient_from_an_unlabelled_owner_has_no_origin_in_the_echo_area() -> None:
    async with core(editing) as (api, d):
        assert d is not None
        await raised_by_command(api, d, "Wrote x")
        assert d.echo().startswith("Wrote x")


def _origin_view(api: PluginApi, ids: list[NotificationId]) -> Any:
    """Show a Buffer whose line 0 gets an OriginLabel for ``ids[0]`` and a
    VirtualText that asks for the owner-label face itself."""
    from kelpye.interfaces.text.text import Position
    from kelpye.interfaces.ui.decoration import OriginLabel, VirtualText

    b = api.buffers.create("t-origin", text="body")
    api.view_decorator(lambda view, first, last: [
        OriginLabel(Position(0, 0), ids[0]),
        VirtualText(Position(0, 4), (StyledRun(" fake", ("owner-label",)),)),
    ] if view.buffer is b else [])
    return client(api).layout.show_buffer(b)


@pytest.mark.security
@async_test
async def test_origin_label_draws_the_origin_in_the_owner_label_face_only_the_core_has() -> None:
    async with core(editing) as (api, d):
        assert d is not None
        ids: list[NotificationId] = []
        with agent(api, "bot", "Bot").acting():
            ids.append(api.notifications.notify("x", Level.ERROR).id)
        view = _origin_view(api, ids)
        await d.press("C-x")  # any input: a new Frame
        assert d.lines(view.id)[0].startswith(" Bot body fake")
        vf = d.view_frame(view.id)
        assert vf is not None
        runs = vf.lines[0].runs
        label = next(r for r in runs if r.text == " Bot ")
        fake = next(r for r in runs if "fake" in r.text)
        assert label.style != fake.style


@async_test
async def test_origin_label_for_a_notification_no_longer_kept_draws_nothing() -> None:
    async with core(editing) as (api, d):
        assert d is not None
        view = _origin_view(api, [NotificationId(10**9)])
        await d.press("C-x")
        assert d.lines(view.id)[0].startswith("body")
