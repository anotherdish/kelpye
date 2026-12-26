"""What the assistant Plugin offers ``init.py``: its Agent Permission rules."""

from __future__ import annotations

from kelpye_core_plugins import AssistantPlugin, starter
from kelpye_core_plugins.assistant.interfaces.commands import (
    assistant,
    assistant_ask,
    assistant_explain_at_point,
    assistant_new,
    assistant_sessions_pick,
)
from tests.unit.interfaces.harness import async_test, core


def test_it_comes_after_what_it_requires() -> None:
    assert starter.PLUGINS.index(AssistantPlugin) > max(starter.PLUGINS.index(p) for p in AssistantPlugin.requires)


@async_test
async def test_agents_may_list_sessions_and_are_asked_for_the_rest() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        decide = api.agent_permissions.decide
        assert decide(assistant_sessions_pick.name).policy == "allow"
        assert {decide(c.name).policy for c in (assistant, assistant_new, assistant_ask, assistant_explain_at_point)} == {"prompt"}
