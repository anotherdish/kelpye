"""What the assistant Plugin offers ``init.py``: its leader keys under the
``SPC a`` prefix it owns, its Buffer's keys, and its Agent Permission rules."""

from __future__ import annotations

from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.ui.keymap import Bound, KeyPrefix, parse_keys
from kelpye_core_plugins import AssistantPlugin, starter
from kelpye_core_plugins.annotations.interfaces import ASK as ANNOTATIONS_ASK
from kelpye_core_plugins.assistant.interfaces import (
    ASK,
    ASSISTANT,
    CANCEL,
    DELETE,
    NEW,
    OPEN,
    OPEN_ENTRY,
    RETURN,
    SUBMIT,
    THREADS,
    TOGGLE_ENTRY,
)
from kelpye_core_plugins.evil.interfaces import INSERT, NORMAL
from tests.unit.interfaces.harness import async_test, core


def bound(api: object, keys: str, at: object = None, state: object = NORMAL) -> str | None:
    got = api.keys.resolve(parse_keys(keys), at, state)  # type: ignore[attr-defined]
    return got.command if isinstance(got, Bound) else None


@async_test
async def test_the_starter_binds_the_assistant_keys_and_moves_annotations_ask() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        for keys, command in (("SPC a n", NEW), ("SPC a s", THREADS), ("SPC a o", OPEN), ("SPC a k", CANCEL),
                              ("SPC a q", ASK), ("SPC a f", ANNOTATIONS_ASK)):
            assert bound(api, keys) == command, keys
        assert bound(api, "SPC a e") is None  # kept for explain-at-point
        for keys, command, state in (("C-c C-c", SUBMIT, NORMAL), ("C-c C-c", SUBMIT, INSERT),
                                     ("RET", RETURN, NORMAL), ("TAB", TOGGLE_ENTRY, NORMAL)):
            assert bound(api, keys, ASSISTANT, state) == command, keys


def test_the_spc_a_prefix_is_named_once() -> None:
    prefixes = [e for p in starter.PLUGINS for e in p.leader_keybinds
                if isinstance(e, KeyPrefix) and e.keys == parse_keys("a")]
    assert prefixes == [KeyPrefix("a", "assistant")]
    assert starter.PLUGINS.index(AssistantPlugin) > max(starter.PLUGINS.index(p) for p in AssistantPlugin.requires)


@async_test
async def test_agents_may_list_threads_and_open_entries_and_are_asked_for_the_rest() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        decide = api.agent_permissions.decide

        def policy(name: str) -> Policy:
            return decide(name).policy

        assert dict(AssistantPlugin.agent_permissions) == {THREADS: "allow", OPEN_ENTRY: "allow"}
        assert (policy(THREADS), policy(OPEN_ENTRY)) == ("allow", "allow")
        assert {policy(c) for c in (NEW, ASK, SUBMIT, CANCEL, DELETE)} == {"prompt"}
