"""What the assistant Plugin offers ``init.py``: its Agent Permission rules."""

from __future__ import annotations

from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye_core_plugins import AssistantPlugin, starter
from kelpye_core_plugins.assistant.interfaces.commands import (
    assistant_ask,
    assistant_cancel,
    assistant_delete,
    assistant_entry_open,
    assistant_explain_at_point,
    assistant_files_undo,
    assistant_new,
    assistant_paste,
    assistant_rewind_pick,
    assistant_submit,
    assistant_threads_pick,
    assistant_turn_diff,
    assistant_turn_goto,
    assistant_turns_list,
)
from tests.unit.interfaces.harness import async_test, core


def test_it_comes_after_what_it_requires() -> None:
    assert starter.PLUGINS.index(AssistantPlugin) > max(starter.PLUGINS.index(p) for p in AssistantPlugin.requires)


@async_test
async def test_agents_may_list_threads_and_open_entries_and_are_asked_for_the_rest() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        decide = api.agent_permissions.decide

        def policy(name: str) -> Policy:
            return decide(name).policy

        assert dict(AssistantPlugin.agent_permissions) == dict.fromkeys(
            (assistant_threads_pick, assistant_turns_list, assistant_turn_diff, assistant_entry_open), "allow")
        assert (policy(assistant_threads_pick.name), policy(assistant_entry_open.name)) == ("allow", "allow")
        assert {policy(c) for c in (assistant_new.name, assistant_ask.name, assistant_explain_at_point.name, assistant_submit.name, assistant_cancel.name, assistant_delete.name, assistant_turn_goto.name, assistant_rewind_pick.name, assistant_files_undo.name, assistant_paste.name)} == {"prompt"}
