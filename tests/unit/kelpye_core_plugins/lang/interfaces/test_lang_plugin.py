"""The ``lang`` Plugin's offers: its commands apply to text, and the Agent
Permissions it offers."""

from __future__ import annotations

from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer_type import SPECIAL, TEXT
from kelpye_core_plugins.lang import LangPlugin
from kelpye_core_plugins.lang.interfaces.commands import (
    lang_action_pick,
    lang_definition_goto,
    lang_diagnostic_next,
    lang_diagnostics_pick,
    lang_format,
    lang_hover_show,
    lang_references_pick,
    lang_rename,
    lang_workspace_diagnostics_pick,
    lang_workspace_symbols_pick,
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
        assert {lang_hover_show.name, lang_definition_goto.name, lang_rename.name, lang_action_pick.name, lang_format.name, lang_diagnostic_next.name, lang_references_pick.name} <= set(names)
        special = api.buffers.create("*panel*", type=SPECIAL)
        for name in (lang_hover_show.name, lang_definition_goto.name, lang_rename.name, lang_action_pick.name, lang_format.name, lang_diagnostic_next.name, lang_references_pick.name,
                     lang_diagnostics_pick.name):
            spec = api.commands.get(name)
            assert spec is not None and spec.applies_to == (TEXT,), name
            assert api.commands.unavailable(name, at=view(api)) is None
            assert api.commands.unavailable(name, at=special) is not None
        for name in (lang_workspace_symbols_pick.name, lang_workspace_diagnostics_pick.name):  # also without a View (an agent)
            assert api.commands.unavailable(name, at=None) is None


@async_test
async def test_agent_permissions_offer() -> None:
    offer = LangPlugin.agent_permissions
    assert offer[lang_rename.name] == "prompt" and offer[lang_action_pick.name] == "prompt"
    assert {k for k, v in offer.items() if v != "allow"} == {lang_rename.name, lang_action_pick.name}
    async with core(setup) as (api, _):
        assert set(lang_commands(api)) == set(offer)  # every command has a policy, and nothing else does
