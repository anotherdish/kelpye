"""The ``lang`` Plugin's offers: its commands apply to text, the Agent
Permissions it offers, and the keys the starter binds from them."""

from __future__ import annotations

from kelpye.interfaces.config.scope import GLOBAL
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer_type import SPECIAL, TEXT
from kelpye.interfaces.ui.keymap import Bound, parse_keys
from kelpye_core_plugins import starter
from kelpye_core_plugins.evil.interfaces import NORMAL
from kelpye_core_plugins.lang import LangPlugin
from kelpye_core_plugins.lang.interfaces import (
    ACTION,
    DEFINITION,
    DIAGNOSTICS_PICKER,
    FORMAT,
    HOVER,
    NEXT_DIAGNOSTIC,
    REFERENCES_PICKER,
    RENAME,
    WORKSPACE_DIAGNOSTICS_PICKER,
    WORKSPACE_SYMBOLS_PICKER,
)
from tests.unit.interfaces.harness import async_test, core, view
from tests.unit.kelpye_core_plugins.lang.interfaces.lang_harness import setup


def lang_commands(api: PluginApi) -> list[str]:
    return [c.name for c in api.commands.all()
            if c.provenance.source == "lang" and c.name.startswith(("lang-", "findandpick-"))]


@async_test
async def test_commands_applies_to() -> None:
    async with core(setup) as (api, _):
        names = lang_commands(api)
        assert {HOVER, DEFINITION, RENAME, ACTION, FORMAT, NEXT_DIAGNOSTIC, REFERENCES_PICKER} <= set(names)
        special = api.buffers.create("*panel*", type=SPECIAL)
        for name in (HOVER, DEFINITION, RENAME, ACTION, FORMAT, NEXT_DIAGNOSTIC, REFERENCES_PICKER,
                     DIAGNOSTICS_PICKER):
            spec = api.commands.get(name)
            assert spec is not None and spec.applies_to == (TEXT,), name
            assert api.commands.unavailable(name, at=view(api)) is None
            assert api.commands.unavailable(name, at=special) is not None
        for name in (WORKSPACE_SYMBOLS_PICKER, WORKSPACE_DIAGNOSTICS_PICKER):  # also without a View (an agent)
            assert api.commands.unavailable(name, at=None) is None


@async_test
async def test_agent_permissions_offer() -> None:
    offer = LangPlugin.agent_permissions
    assert offer[RENAME] == "prompt" and offer[ACTION] == "prompt"
    assert {k for k, v in offer.items() if v != "allow"} == {RENAME, ACTION}
    async with core(setup) as (api, _):
        assert set(lang_commands(api)) == set(offer)  # every command has a policy, and nothing else does


@async_test
async def test_starter_keys() -> None:
    assert LangPlugin in starter.PLUGINS
    async with core(starter.activate) as (api, _):
        v = view(api)
        expected = {"g d": DEFINITION, "g r": REFERENCES_PICKER, "K": HOVER, "] d": NEXT_DIAGNOSTIC,
                    "SPC l r": RENAME, "SPC l a": ACTION, "SPC l f": FORMAT, "SPC l D": WORKSPACE_DIAGNOSTICS_PICKER}
        for keys, name in expected.items():
            got = api.keys.resolve(parse_keys(keys), at=v, state=NORMAL)
            assert isinstance(got, Bound) and got.command == name, keys
            assert got.scope is not None and got.scope.kind is GLOBAL.kind
