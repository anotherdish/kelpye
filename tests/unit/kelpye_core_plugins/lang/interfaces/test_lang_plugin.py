"""The ``lang`` Plugin's offers: its commands apply to text, and the Agent
Permissions it offers."""

from __future__ import annotations

from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer_type import SPECIAL, TEXT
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
