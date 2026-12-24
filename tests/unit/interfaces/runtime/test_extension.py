"""Interface contract for Extensions and Activation Rules in a running core
(runtime/extension.py). Construction of ``ActivationRule`` itself
is in test_activation_rule.py.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

import pytest

from kelpye.interfaces.config.scope import ScopeKind
from kelpye.interfaces.config.settings import ReadAt, Setting
from kelpye.interfaces.runtime.events import (
    ExtensionAttached,
    ExtensionDetached,
    SettingChanged,
)
from kelpye.interfaces.runtime.extension import ActivationRule, Extension, Registrar, ScopeTarget
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.ui.keymap import Bound, KeyBind, Unbound, parse_keys
from kelpye.interfaces.ui.view import View
from tests.unit.interfaces.harness import async_test, cmd, core, file, logged, register, view

KEYS = "C-c e"


@dataclass
class Attach:
    """One call of ``attach``, as the Extension saw it."""

    owner: str
    scope: Any
    target: Any
    config: Any


def extension(
    on_attach: Callable[[Extension, Registrar, ScopeTarget], None] | None = None,
    ext_name: str = "ext",
) -> tuple[type[Extension], list[Attach]]:
    """An Extension class that records each attach and binds ``C-c e`` at
    its Scope, then calls ``on_attach``.
    """
    calls: list[Attach] = []

    class Ext(Extension):
        name: ClassVar[str] = ext_name

        @dataclass(frozen=True)
        class Config:
            level: int = 0
            style: str = field(default="plain", metadata={"workspace": "always"})

        def attach(self, registrar: Registrar, target: ScopeTarget) -> None:
            calls.append(Attach(registrar.owner, registrar.scope, target, self.config))
            registrar.keymap.bind(KeyBind("C-c e", cmd("t-ext")))
            if on_attach is not None:
                on_attach(self, registrar, target)

    return Ext, calls


def named(prefix: str) -> Callable[[ScopeTarget], bool]:
    return lambda t: isinstance(getattr(t, "name", None), str) and t.name.startswith(prefix)  # type: ignore[union-attr]


def buffer_rule(ext: type[Extension], rule_name: str = "r", prefix: str = "x") -> ActivationRule:
    return ActivationRule(rule_name, ext, ScopeKind.BUFFER, named(prefix))


def setting(api: PluginApi, name: str) -> Setting[Any]:
    s = api.settings.find(name)
    assert s is not None, name
    return s


_step = itertools.count()


async def drained(api: PluginApi, fn: Callable[[], Any]) -> Any:
    return await api.commands.run(register(api, lambda: fn(), f"t-step-{next(_step)}"))


# --- registration ------------------------------------------------------------------


@async_test
async def test_register_declares_config_and_enabled_settings() -> None:
    ext, _ = extension()
    async with core(lambda api: api.register_extension(ext), attach=False) as (api, _):
        level = setting(api, "ext.level")
        assert (level.default, level.workspace) == (0, None)  # None: "trusted"
        assert setting(api, "ext.style").workspace == "always"
        enabled = setting(api, "ext.enabled")
        assert enabled.default is True


@pytest.mark.parametrize("bad", ["", "Ext", "e_x", "-e", "e.x"])
@async_test
async def test_register_rejects_bad_name(bad: str) -> None:
    ext, _ = extension(ext_name=bad)
    async with core(attach=False) as (api, _):
        with pytest.raises(ValueError):
            api.register_extension(ext)


@async_test
async def test_register_rejects_taken_name() -> None:
    first, _ = extension()
    second, _ = extension()
    async with core(lambda api: api.register_extension(first), attach=False) as (api, _):
        with pytest.raises(ValueError):
            api.register_extension(second)


# --- attaching --------------------------------------------------------------------------


def setup_with(ext: type[Extension], *rules: ActivationRule) -> Callable[[UserApi], None]:
    def setup(api: UserApi) -> None:
        api.register_extension(ext)
        for rule in rules:
            api.add_rule(rule)

    return setup


@async_test
async def test_rule_attaches_to_matching_targets_with_resolved_config() -> None:
    ext, calls = extension()
    async with core(setup_with(ext, buffer_rule(ext)), attach=False) as (api, _):
        api.values.set(setting(api, "ext.level"), 3)
        x = api.buffers.create("x1")
        api.buffers.create("other")
        [call] = calls
        assert call.target is x
        assert call.config.level == 3
        assert call.scope == x.scope[0]
        assert call.owner == "user/ext"


@async_test
async def test_attach_publishes_extension_attached() -> None:
    ext, _ = extension()
    async with core(setup_with(ext, buffer_rule(ext)), attach=False) as (api, _):
        x = api.buffers.create("x1")
        [attached] = [r.event for r in logged(api, ExtensionAttached)]
        assert (attached.extension, attached.at) == ("ext", x.scope[0])


@async_test
async def test_contributions_apply_at_the_target_scope_only() -> None:
    ext, _ = extension()
    async with core(setup_with(ext, buffer_rule(ext)), attach=False) as (api, _):
        x = api.buffers.create("x1")
        other = api.buffers.create("other")
        assert isinstance(api.keys.resolve(parse_keys(KEYS), x), Bound)
        assert isinstance(api.keys.resolve(parse_keys(KEYS), other), Unbound)


@async_test
async def test_one_instance_per_target_and_earliest_rule_named() -> None:
    ext, calls = extension()
    rules = (buffer_rule(ext, "first"), buffer_rule(ext, "second"))
    async with core(setup_with(ext, *rules), attach=False) as (api, _):
        x = api.buffers.create("x1")
        assert len(calls) == 1
        [(name, at, provenance)] = api.extensions(x)
        assert (name, at, provenance.rule) == ("ext", x.scope[0], "first")


@async_test
async def test_extensions_lists_what_is_attached_along_a_path() -> None:
    ext, _ = extension()
    async with core(setup_with(ext, buffer_rule(ext)), attach=False) as (api, _):
        x = api.buffers.create("x1")
        other = api.buffers.create("other")
        assert [e[0] for e in api.extensions(x)] == ["ext"]
        assert api.extensions(other) == []


@async_test
async def test_config_change_rebuilds_with_setting_changed_cause() -> None:
    ext, calls = extension()
    async with core(setup_with(ext, buffer_rule(ext)), attach=False) as (api, _):
        api.buffers.create("x1")
        level = setting(api, "ext.level")
        await drained(api, lambda: api.values.set(level, 5))
        assert [c.config.level for c in calls] == [0, 5]
        [changed] = [r for r in logged(api, SettingChanged) if r.event.setting == level]
        [detached] = logged(api, ExtensionDetached)
        attached = logged(api, ExtensionAttached)[-1]
        assert detached.cause == changed.id
        assert attached.cause == changed.id


@async_test
async def test_unrelated_setting_change_does_not_rebuild() -> None:
    other = Setting("t.other", int, 0, "", read_at="view")
    ext, calls = extension()

    def setup(api: UserApi) -> None:
        setup_with(ext, buffer_rule(ext))(api)
        api.declare_setting(other)

    async with core(setup, attach=False) as (api, _):
        api.buffers.create("x1")
        await drained(api, lambda: api.values.set(other, 1))
        assert len(calls) == 1


@async_test
async def test_enabled_false_detaches_and_removes_contributions() -> None:
    ext, _ = extension()
    async with core(setup_with(ext, buffer_rule(ext)), attach=False) as (api, _):
        x = api.buffers.create("x1")
        await drained(api, lambda: api.in_scope(x).values.set(setting(api, "ext.enabled"), False))
        assert api.extensions(x) == []
        assert isinstance(api.keys.resolve(parse_keys(KEYS), x), Unbound)
        assert len(logged(api, ExtensionDetached)) == 1


@async_test
async def test_detached_when_target_closes() -> None:
    ext, _ = extension()
    async with core(setup_with(ext, buffer_rule(ext)), attach=False) as (api, _):
        api.buffers.close(api.buffers.create("x1"))
        assert len(logged(api, ExtensionDetached)) == 1


@async_test
async def test_attach_failure_rolls_back() -> None:
    def fail(ext: Extension, registrar: Registrar, target: ScopeTarget) -> None:
        raise RuntimeError("boom")

    ext, calls = extension(fail)
    async with core(setup_with(ext, buffer_rule(ext)), attach=False) as (api, _):
        x = api.buffers.create("x1")
        assert len(calls) == 1
        assert isinstance(api.keys.resolve(parse_keys(KEYS), x), Unbound)
        assert api.extensions(x) == []
        assert logged(api, ExtensionAttached) == []


@async_test
async def test_extension_cannot_set_its_own_config() -> None:
    errors: list[BaseException] = []

    def set_own(ext: Extension, registrar: Registrar, target: ScopeTarget) -> None:
        own = registrar.settings.find("ext.level")
        assert own is not None
        try:
            registrar.values.set(own, 9)
        except ValueError as e:
            errors.append(e)

    ext, calls = extension(set_own)
    async with core(setup_with(ext, buffer_rule(ext)), attach=False) as (api, _):
        api.buffers.create("x1")
        assert len(errors) == 1
        assert len(calls) == 1


@async_test
async def test_rule_with_raising_when_counts_as_false() -> None:
    def boom(target: ScopeTarget) -> bool:
        raise RuntimeError("boom")

    ext, calls = extension()
    good, good_calls = extension(ext_name="good")

    def setup(api: UserApi) -> None:
        api.register_extension(ext)
        api.register_extension(good)
        api.add_rule(ActivationRule("bad", ext, ScopeKind.BUFFER, boom))
        api.add_rule(buffer_rule(good))

    async with core(setup, attach=False) as (api, _):
        api.buffers.create("x1")
        assert calls == []
        assert len(good_calls) == 1


@async_test
async def test_rule_rechecked_on_save_under_new_location(tmp_path: Path) -> None:
    ext, calls = extension()
    async with core(setup_with(ext, ActivationRule.files("py", ext, "*.py")), attach=False) as (api, _):
        b = await api.buffers.open(file(tmp_path, "a.txt", "x = 1\n"))
        assert calls == []
        await api.buffers.save(b, to=file(tmp_path, "a.py"))
        assert [c.target for c in calls] == [b]


@async_test
async def test_view_rule_rechecked_when_view_shows_another_buffer() -> None:
    ext, calls = extension()

    def shows_x(target: ScopeTarget) -> bool:
        buffer = getattr(target, "buffer", None)
        return buffer is not None and buffer.name.startswith("x")

    rule = ActivationRule("v", ext, ScopeKind.VIEW, shows_x)
    async with core(setup_with(ext, rule)) as (api, _):
        v: View = view(api)
        assert calls == []
        x: Buffer = api.buffers.create("x1")
        v.show(x)
        [call] = calls
        assert call.target is v and call.scope == v.scope[0]


@async_test
async def test_extensions_detached_when_their_plugin_unloads() -> None:
    ext, calls = extension()

    class P(Plugin):
        name: ClassVar[str] = "p"

        def activate(self, api: PluginApi) -> None:
            api.register_extension(ext)
            api.add_rule(buffer_rule(ext))

    async with core(lambda api: api.enable(P), attach=False) as (api, _):
        x = api.buffers.create("x1")
        assert calls[0].owner == "p/ext"
        api.disable(P)
        assert api.extensions(x) == []
        assert isinstance(api.keys.resolve(parse_keys(KEYS), x), Unbound)
        assert api.settings.find("ext.level") is None
        api.buffers.create("x2")
        assert len(calls) == 1


# --- explicit attach (Registrar.attach) --------------------------------------------------


def bound(api: PluginApi, target: Any) -> bool:
    return isinstance(api.keys.resolve(parse_keys(KEYS), target), Bound)


@async_test
async def test_attach_without_a_rule_names_the_attacher_in_provenance() -> None:
    ext, calls = extension()
    async with core(setup_with(ext), attach=False) as (api, _):
        x = api.buffers.create("x1")
        a = api.attach(ext, x)
        assert isinstance(a.extension, ext)
        assert calls[0].owner == "user/ext" and calls[0].target is x
        assert bound(api, x)
        [(name, ref, prov)] = api.extensions(x)
        assert (name, ref, prov.rule) == ("ext", x.scope[0], "attached by user")
        assert len(logged(api, ExtensionAttached)) == 1


@async_test
async def test_attachment_close_detaches_and_is_idempotent() -> None:
    ext, _ = extension()
    async with core(setup_with(ext), attach=False) as (api, _):
        x = api.buffers.create("x1")
        a = api.attach(ext, x)
        a.close()
        a.close()
        assert a.extension is None
        assert not bound(api, x)
        assert api.extensions(x) == []
        assert len(logged(api, ExtensionDetached)) == 1


@async_test
async def test_attachment_goes_away_with_the_attacher() -> None:
    ext, _ = extension()
    async with core(setup_with(ext), attach=False) as (api, _):
        x = api.buffers.create("x1")
        session = api.child("pick-1")
        a = session.attach(ext, x)
        assert api.extensions(x)[0][2].rule == "attached by user:pick-1"
        session.close()
        assert a.extension is None and not bound(api, x)


@async_test
async def test_attachment_goes_away_when_the_target_closes() -> None:
    ext, _ = extension()
    async with core(setup_with(ext), attach=False) as (api, _):
        x = api.buffers.create("x1")
        a = api.attach(ext, x)
        api.buffers.close(x)
        assert a.extension is None


@async_test
async def test_attachment_goes_away_when_disabled_at_the_target() -> None:
    ext, _ = extension()
    async with core(setup_with(ext), attach=False) as (api, _):
        x = api.buffers.create("x1")
        a = api.attach(ext, x)
        await drained(api, lambda: api.in_scope(x).values.set(setting(api, "ext.enabled"), False))
        assert a.extension is None and not bound(api, x)


@async_test
async def test_attachment_survives_a_rebuild_with_the_new_config() -> None:
    ext, calls = extension()
    async with core(setup_with(ext), attach=False) as (api, _):
        x = api.buffers.create("x1")
        a = api.attach(ext, x)
        first = a.extension
        await drained(api, lambda: api.values.set(setting(api, "ext.level"), 4))
        assert [c.config.level for c in calls] == [0, 4]
        assert a.extension is not None and a.extension is not first
        assert a.extension.config.level == 4
        assert bound(api, x)
        # a rule that matches now doesn't replace or drop it
        api.add_rule(buffer_rule(ext))
        assert a.extension is not None and len(calls) == 2


@async_test
async def test_attachment_goes_away_when_the_registering_plugin_unloads() -> None:
    ext, _ = extension()

    class P(Plugin):
        name: ClassVar[str] = "p"

        def activate(self, api: PluginApi) -> None:
            api.register_extension(ext)

    async with core(lambda api: api.enable(P), attach=False) as (api, _):
        x = api.buffers.create("x1")
        a = api.attach(ext, x)
        api.disable(P)
        assert a.extension is None and not bound(api, x)


@async_test
async def test_attach_failure_returns_a_closed_attachment() -> None:
    def fail(ext: Extension, registrar: Registrar, target: ScopeTarget) -> None:
        raise RuntimeError("boom")

    ext, _ = extension(fail)
    async with core(setup_with(ext), attach=False) as (api, _):
        x = api.buffers.create("x1")
        a = api.attach(ext, x)
        assert a.extension is None
        assert api.extensions(x) == []


@async_test
async def test_attach_refuses_unregistered_twice_and_disabled() -> None:
    ext, _ = extension()
    other, _ = extension(ext_name="other")
    async with core(setup_with(ext), attach=False) as (api, _):
        x = api.buffers.create("x1")
        with pytest.raises(KeyError):
            api.attach(other, x)
        api.attach(ext, x)
        with pytest.raises(ValueError):
            api.attach(ext, x)
        y = api.buffers.create("y1")
        api.in_scope(y).values.set(setting(api, "ext.enabled"), False)
        with pytest.raises(ValueError):
            api.attach(ext, y)


@async_test
async def test_attach_refuses_a_target_with_a_rule_instance() -> None:
    ext, _ = extension()
    async with core(setup_with(ext, buffer_rule(ext)), attach=False) as (api, _):
        x = api.buffers.create("x1")
        with pytest.raises(ValueError):
            api.attach(ext, x)


# --- extension_types --------------------------------------------------------------------


@async_test
async def test_extension_types_lists_subclasses_in_registration_order() -> None:
    class Base(Extension):
        pass

    first, _ = extension(ext_name="first")
    sub_a = type("SubA", (Base, first), {"name": "sub-a"})
    sub_b = type("SubB", (Base, first), {"name": "sub-b"})

    def setup(api: UserApi) -> None:
        api.register_extension(sub_b)
        api.register_extension(first)
        api.register_extension(sub_a)

    async with core(setup, attach=False) as (api, _):
        assert list(api.extension_types(Base)) == [sub_b, sub_a]
        assert list(api.extension_types(Extension)) == [sub_b, first, sub_a]
        with pytest.raises(TypeError):
            api.extension_types("Base")  # type: ignore[arg-type]


# --- configure --------------------------------------------------------------------------


@async_test
async def test_configure_sets_user_values_by_field_name() -> None:
    ext, _ = extension()
    async with core(setup_with(ext), attach=False) as (api, _):
        api.configure(ext, level=3, enabled=False)
        assert api.settings.get(setting(api, "ext.level")) == 3
        assert api.settings.get(setting(api, "ext.enabled")) is False
        assert api.settings.resolve(setting(api, "ext.level")).provenance.source == "user"


@async_test
async def test_configure_refuses_unknown_fields_and_bad_values_before_setting_any() -> None:
    ext, _ = extension()
    async with core(setup_with(ext), attach=False) as (api, _):
        with pytest.raises(KeyError):
            api.configure(ext, level=3, nope=1)
        with pytest.raises(ValueError):
            api.configure(ext, level=3, style=7)
        assert api.settings.get(setting(api, "ext.level")) == 0


@async_test
async def test_configure_an_unregistered_extension_raises() -> None:
    ext, _ = extension()
    async with core(attach=False) as (api, _):
        with pytest.raises(ValueError):
            api.configure(ext, level=1)


# --- Config field metadata and container validation --------------------------------------


def keys_extension(read_at: ReadAt = "view", **metadata: Any) -> type[Extension]:
    narrowed = read_at

    class Keys(Extension):
        name: ClassVar[str] = "keys-ext"
        read_at: ClassVar[ReadAt] = narrowed

        @dataclass(frozen=True)
        class Config:
            keys: Mapping[str, Mapping[str, str]] = field(default_factory=dict, metadata=metadata)
            args: tuple[str, ...] = ()
            ratio: float = 0.5

        def attach(self, registrar: Registrar, target: ScopeTarget) -> None:
            pass

    return Keys


@async_test
async def test_config_field_doc_becomes_the_setting_doc() -> None:
    ext = keys_extension(doc="Keys bound while open.")
    async with core(setup_with(ext), attach=False) as (api, _):
        assert setting(api, "keys-ext.keys").doc == "Keys bound while open."


@async_test
async def test_config_fields_and_enabled_are_read_per_view_by_default() -> None:
    ext = keys_extension()
    async with core(setup_with(ext), attach=False) as (api, _):
        for name in ("keys-ext.keys", "keys-ext.args", "keys-ext.enabled"):
            assert setting(api, name).read_at == "view", name


@async_test
async def test_extension_read_at_narrows_where_its_config_and_enabled_are_read() -> None:
    async with core(setup_with(keys_extension("global")), attach=False) as (api, _):
        for name in ("keys-ext.keys", "keys-ext.args", "keys-ext.enabled"):
            assert setting(api, name).read_at == "global", name


@async_test
async def test_a_workspace_policy_on_a_globally_read_extension_raises() -> None:
    narrowed = keys_extension("global", workspace="always")
    raised: list[type[BaseException]] = []

    def setup(api: UserApi) -> None:
        try:
            api.register_extension(narrowed)
        except Exception as e:
            raised.append(type(e))

    async with core(setup, attach=False):
        assert raised == [ValueError]


@async_test
async def test_config_field_validate_checks_values() -> None:
    def no_c_g(value: Any) -> Any:
        if any("C-g" in k for keys in value.values() for k in keys):
            raise ValueError("C-g can't be bound")
        return value

    ext = keys_extension(validate=no_c_g)
    async with core(setup_with(ext), attach=False) as (api, _):
        with pytest.raises(ValueError):
            api.values.set(setting(api, "keys-ext.keys"), {"insert": {"C-g": "x"}})


@async_test
async def test_container_fields_are_checked_and_frozen_from_their_hints() -> None:
    ext = keys_extension()
    async with core(setup_with(ext), attach=False) as (api, _):
        keys, args, ratio = (setting(api, f"keys-ext.{f}") for f in ("keys", "args", "ratio"))
        api.values.set(keys, {"normal": {"dd": "kill"}})
        value = api.settings.get(keys)
        assert value == {"normal": {"dd": "kill"}}
        with pytest.raises(TypeError):
            value["normal"]["x"] = "y"  # type: ignore[index]
        with pytest.raises(ValueError):
            api.values.set(keys, {"normal": {"dd": 3}})
        with pytest.raises(ValueError):
            api.values.set(keys, ["normal"])
        api.values.set(args, ["--hidden"])  # a TOML list
        assert api.settings.get(args) == ("--hidden",)
        with pytest.raises(ValueError):
            api.values.set(args, "--hidden")
        api.values.set(ratio, 1)
        assert api.settings.get(ratio) == 1.0


@async_test
async def test_an_invalid_default_is_refused_at_registration() -> None:
    class Bad(Extension):
        name: ClassVar[str] = "bad"

        @dataclass(frozen=True)
        class Config:
            args: tuple[str, ...] = (1,)  # type: ignore[assignment]

        def attach(self, registrar: Registrar, target: ScopeTarget) -> None:
            pass

    async with core(attach=False) as (api, _):
        with pytest.raises(ValueError):
            api.register_extension(Bad)


@async_test
async def test_attach_by_a_closed_owner_detaches_at_once() -> None:
    ext, _ = extension()
    async with core(setup_with(ext), attach=False) as (api, _):
        x = api.buffers.create("x1")
        session = api.child("gone")
        session.close()
        a = session.attach(ext, x)
        assert a.extension is None and not bound(api, x)
