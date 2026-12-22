"""What the assistant Plugin offers ``init.py``: its Agent Permission rules."""

from __future__ import annotations

from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye_core_plugins import AssistantPlugin, starter
from kelpye_core_plugins.assistant.interfaces import (
    ASK,
    CANCEL,
    DELETE,
    EXPLAIN,
    FILES_UNDO,
    NEW,
    OPEN_ENTRY,
    REWIND,
    SUBMIT,
    THREADS,
    TURN_DIFF,
    TURN_GOTO,
    TURNS,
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

        assert dict(AssistantPlugin.agent_permissions) == {THREADS: "allow", TURNS: "allow", TURN_DIFF: "allow", OPEN_ENTRY: "allow"}
        assert (policy(THREADS), policy(OPEN_ENTRY)) == ("allow", "allow")
        assert {policy(c) for c in (NEW, ASK, EXPLAIN, SUBMIT, CANCEL, DELETE, TURN_GOTO, REWIND, FILES_UNDO)} == {"prompt"}
