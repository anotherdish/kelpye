"""Command availability (runtime/command.py ``Commands.unavailable``):
``@command(applies_to=...)``, the ``commands.disabled`` Setting, runs of
unavailable Commands, and which-key's view of them (``describe``).
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any, ClassVar

import pytest

from kelpye.interfaces.config.scope import GLOBAL
from kelpye.interfaces.core_settings import COMMANDS_DISABLED
from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.runtime.command import (
    CommandUnavailable,
    Invocation,
    Next,
    Unavailable,
    command,
)
from kelpye.interfaces.runtime.events import CommandEvent, CommandFailed, CommandInvoked
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.text.buffer_type import TEXT, BufferType
from kelpye.interfaces.ui.client import Mouse, MouseKind, ViewFrame
from kelpye.interfaces.ui.keymap import Bound, KeyBind, parse_keys
from kelpye.interfaces.ui.view import Direction, ViewId
from tests.unit.interfaces.harness import Driver, async_test, core, logged, view
from tests.unit.interfaces.ui.ui_helpers import client, until

MARKDOWN = BufferType("t-markdown", "Markdown", parent=TEXT)
RAN: list[str] = []


def drawn(d: Driver, view: ViewId) -> ViewFrame | None:
    """``view``'s ViewFrame in the newest Frame; None before the first Frame."""
    return d.view_frame(view) if d.frame is not None else None


@command("t-md", applies_to=MARKDOWN)
def t_md() -> None:
    RAN.append("t-md")


@command("t-text", applies_to=TEXT)
def t_text() -> None:
    RAN.append("t-text")


@command("t-any")
def t_any() -> None:
    RAN.append("t-any")


@command("t-other")
def t_other() -> None:
    RAN.append("t-other")


def setup(api: UserApi) -> None:
    RAN.clear()
    api.register_buffer_type(MARKDOWN)
    for fn in (t_md, t_text, t_any, t_other):
        api.register_command(fn)


def disabler(scope: BufferType | None, names: frozenset[str]) -> type[Plugin]:
    class Disabler(Plugin):
        name: ClassVar[str] = "t-disabler"

        def activate(self, api: PluginApi) -> None:
            (api.in_scope(scope) if scope is not None else api).values.set(COMMANDS_DISABLED, names)

    return Disabler


# --- applies_to ------------------------------------------------------------------------------------


@async_test
async def test_a_command_without_applies_to_is_available_everywhere() -> None:
    async with core(setup) as (api, _):
        assert api.commands.unavailable("t-any", view(api)) is None
        assert api.commands.unavailable("t-any", None) is None


@async_test
async def test_spec_applies_to_is_the_marks() -> None:
    async with core(setup, attach=False) as (api, _):
        spec = api.commands.get("t-md")
        assert spec is not None and spec.applies_to == (MARKDOWN,) and not spec.jump


@async_test
async def test_applies_to_is_available_on_a_view_of_the_type_or_a_descendant() -> None:
    async with core(setup) as (api, _):
        v = view(api)
        v.show(api.buffers.create("md", type=MARKDOWN))
        assert api.commands.unavailable("t-md", v) is None
        assert api.commands.unavailable("t-text", v) is None  # MARKDOWN is_a TEXT


@async_test
async def test_applies_to_is_unavailable_on_other_types_and_without_a_view() -> None:
    async with core(setup) as (api, _):
        v = view(api)
        assert not v.buffer.type.is_a(MARKDOWN)
        spec = api.commands.get("t-md")
        assert spec is not None
        assert api.commands.unavailable("t-md", v) == Unavailable("t-md", "applies-to", spec.provenance)
        assert api.commands.unavailable("t-md", None) == Unavailable("t-md", "applies-to", spec.provenance)
        assert api.commands.unavailable("t-md") == Unavailable("t-md", "applies-to", spec.provenance)


@async_test
async def test_applies_to_is_judged_by_the_buffer_type_of_any_at(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        md = api.buffers.create("md", type=MARKDOWN)
        assert api.commands.unavailable("t-md", md) is None
        assert api.commands.unavailable("t-md", MARKDOWN) is None
        assert api.commands.unavailable("t-text", MARKDOWN) is None
        assert api.commands.unavailable("t-md", TEXT) is not None
        u = api.commands.unavailable("t-md", Location(LOCAL, PurePosixPath(str(tmp_path))))
        assert u is not None and u.rule == "applies-to"


@async_test
async def test_unavailable_raises_key_error_for_an_unknown_command() -> None:
    async with core(setup) as (api, _):
        with pytest.raises(KeyError):
            api.commands.unavailable("t-no-such", view(api))


# --- commands.disabled -----------------------------------------------------------------------------


@async_test
async def test_disabled_names_a_command_at_the_views_path() -> None:
    async with core(setup) as (api, _):
        layout, v = client(api).layout, view(api)
        other = layout.open(api.buffers.create("other"), beside=v, focus=False)
        api.in_scope(v.buffer).values.set(COMMANDS_DISABLED, frozenset({"t-any"}))
        u = api.commands.unavailable("t-any", v)
        assert u is not None and u.rule == "disabled"
        assert (u.provenance.source, u.provenance.scope) == ("user", v.buffer.scope[0])
        assert api.commands.unavailable("t-any", other) is None
        assert api.commands.unavailable("t-any", None) is None
        assert api.commands.unavailable("t-any", v.buffer) == u  # the Buffer's path holds the value too


@async_test
async def test_disabled_is_the_union_of_every_scopes_value() -> None:
    async with core(setup) as (api, _):
        v = view(api)
        api.values.set(COMMANDS_DISABLED, frozenset({"t-any"}))
        api.in_scope(v.buffer).values.set(COMMANDS_DISABLED, frozenset({"t-other"}))
        r = api.settings.resolve(COMMANDS_DISABLED, v)
        assert r.value == frozenset({"t-any", "t-other"})  # merged (Setting.merge)
        assert r.keys is not None and r.keys["t-any"].scope == GLOBAL
        outer = api.commands.unavailable("t-any", v)
        inner = api.commands.unavailable("t-other", v)
        assert outer is not None and outer.provenance.scope == GLOBAL
        assert inner is not None and inner.provenance.scope == v.buffer.scope[0]


@async_test
async def test_the_user_reenables_at_a_scope_what_a_plugin_disabled_there() -> None:
    def plugin_only(api: UserApi) -> None:
        setup(api)
        api.enable(disabler(MARKDOWN, frozenset({"t-any"})))

    def user_reenables(api: UserApi) -> None:
        plugin_only(api)
        api.in_scope(MARKDOWN).values.remove(COMMANDS_DISABLED, "t-any")  # a tombstone above the Plugin's value

    async with core(plugin_only) as (api, _):
        v = view(api)
        v.show(api.buffers.create("md", type=MARKDOWN))
        u = api.commands.unavailable("t-any", v)
        assert u is not None and (u.rule, u.provenance.source) == ("disabled", "t-disabler")
    async with core(user_reenables) as (api, _):
        v = view(api)
        v.show(api.buffers.create("md", type=MARKDOWN))
        assert api.commands.unavailable("t-any", v) is None


@async_test
async def test_a_value_at_an_inner_scope_cannot_reenable_what_an_outer_scope_disabled() -> None:
    def plugin_global(api: UserApi) -> None:
        setup(api)
        api.enable(disabler(None, frozenset({"t-any"})))

    async with core(plugin_global) as (api, _):
        v = view(api)
        api.in_scope(v).values.set(COMMANDS_DISABLED, frozenset())
        assert api.commands.unavailable("t-any", v) is not None


# --- runs ------------------------------------------------------------------------------------------


@async_test
async def test_running_an_unavailable_command_raises_after_command_failed_and_doesnt_run_it() -> None:
    seen: list[str] = []

    async def middleware(inv: Invocation, next: Next) -> Any:
        seen.append(inv.spec.name)
        return await next(inv)

    def with_middleware(api: UserApi) -> None:
        setup(api)
        api.add_middleware(middleware)

    async with core(with_middleware) as (api, _):
        with pytest.raises(CommandUnavailable) as raised:
            await api.commands.run("t-md")
        assert raised.value.unavailable.rule == "applies-to" and "t-md" in str(raised.value)
        assert raised.value.view == view(api).id
        assert RAN == [] and seen == []
        names = [type(r.event) for r in logged(api, CommandEvent) if r.event.command == "t-md"]
        assert names == [CommandInvoked, CommandFailed]


@async_test
async def test_a_run_is_checked_at_its_target_view() -> None:
    async with core(setup) as (api, _):
        layout, v = client(api).layout, view(api)
        md = layout.open(api.buffers.create("md", type=MARKDOWN), beside=v, focus=False)
        await api.commands.run("t-md", view=md)
        assert RAN == ["t-md"]


@async_test
async def test_a_run_without_a_client_is_checked_with_no_view() -> None:
    async with core(setup, attach=False) as (api, _):
        with pytest.raises(CommandUnavailable) as raised:
            await api.commands.run("t-md")
        assert raised.value.view is None
        await api.commands.run("t-any")
        assert RAN == ["t-any"]


@async_test
async def test_a_nested_run_is_checked_only_when_chosen() -> None:
    def with_outer(api: UserApi) -> None:
        setup(api)

        @command("t-outer")
        async def outer(chose: bool = False) -> None:
            await api.commands.run("t-md", chosen=chose)

        api.register_command(outer)

    async with core(with_outer) as (api, _):
        await api.commands.run("t-outer")
        assert RAN == ["t-md"]
        with pytest.raises(CommandUnavailable):
            await api.commands.run("t-outer", chose=True)
        assert RAN == ["t-md"]


@async_test
async def test_a_mouse_key_is_checked_at_the_view_under_the_pointer() -> None:
    def with_click(api: UserApi) -> None:
        setup(api)
        api.keymap.bind(KeyBind("<mouse-1>", t_md))

    async with core(with_click) as (api, d):
        assert d is not None
        layout, v = client(api).layout, view(api)
        md = layout.open(api.buffers.create("md", type=MARKDOWN, text="x"), beside=v, side=Direction.RIGHT,
                         focus=False)
        await until(lambda: drawn(d, md.id) is not None)
        for target in (md, v):
            vf = d.view_frame(target.id)
            assert vf is not None
            await d.send(Mouse(MouseKind.PRESS, vf.area.top, vf.area.left + vf.gutter_width, button=1))
        assert RAN == ["t-md"]  # the click on v failed


@async_test
async def test_an_unavailable_binding_still_resolves_and_fails_when_run() -> None:
    def with_key(api: UserApi) -> None:
        setup(api)
        api.keymap.bind(KeyBind("C-c m", t_md))

    async with core(with_key) as (api, d):
        assert d is not None
        v = view(api)
        got = api.keys.resolve(parse_keys("C-c m"), v)
        assert isinstance(got, Bound) and got.command == "t-md"
        await d.press("C-c m")
        assert RAN == []
        [failed] = [r.event for r in logged(api, CommandFailed) if r.event.command == "t-md"]
        assert "applies-to" in failed.error


# --- describe (which-key) --------------------------------------------------------------------------


def with_keys(api: UserApi) -> None:
    setup(api)
    api.keymap.bind(KeyBind("C-c a", t_any), KeyBind("C-c m", t_md), KeyBind("C-d m", t_md))


@async_test
async def test_describe_leaves_out_unavailable_choices_and_prefixes_left_empty() -> None:
    async with core(with_keys) as (api, _):
        v = view(api)
        for choices in (api.keys.describe((), v), client(api).keyboard.describe(()).choices):
            chords = {c.chord: c for c in choices}
            [c_c] = parse_keys("C-c")
            [c_d] = parse_keys("C-d")
            assert c_c in chords and chords[c_c].under == 1
            assert c_d not in chords
        under_c = [c.chord for c in api.keys.describe(parse_keys("C-c"), v)]
        assert under_c == list(parse_keys("a"))


@async_test
async def test_describe_shows_a_command_on_a_view_it_applies_to() -> None:
    async with core(with_keys) as (api, _):
        v = view(api)
        v.show(api.buffers.create("md", type=MARKDOWN))
        under_c = {c.chord for c in api.keys.describe(parse_keys("C-c"), v)}
        assert under_c == set(parse_keys("a m"))
