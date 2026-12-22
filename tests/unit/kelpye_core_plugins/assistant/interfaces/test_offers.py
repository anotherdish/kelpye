"""What the assistant Plugin offers ``init.py``: its keys in the ``AGENTS``
Keyspace (``SPC a``), its Buffer's keys, and its Agent Permission rules."""

from __future__ import annotations

from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.ui.keymap import Bound, parse_keys
from kelpye_core_plugins import AssistantPlugin, starter
from kelpye_core_plugins.annotations.interfaces import ASK as ANNOTATIONS_ASK
from kelpye_core_plugins.assistant.interfaces import (
    ASK,
    ASSISTANT,
    BRANCHES_SHOW,
    CANCEL,
    DELETE,
    EXPLAIN,
    FILES_UNDO,
    NEW,
    OPEN,
    OPEN_ENTRY,
    REWIND,
    SUBMIT,
    THREADS,
    TOGGLE_ENTRY,
    TURN_DIFF,
    TURN_GOTO,
    TURNS,
    TYPE,
    TYPING,
)
from kelpye_core_plugins.evil.interfaces import NORMAL
from tests.unit.interfaces.harness import async_test, core


def bound(api: object, keys: str, at: object = None, state: object = NORMAL) -> str | None:
    got = api.keys.resolve(parse_keys(keys), at, state)  # type: ignore[attr-defined]
    return got.command if isinstance(got, Bound) else None


@async_test
async def test_the_starter_binds_the_assistant_keys_and_moves_annotations_ask() -> None:
    async with core(starter.activate, attach=False) as (api, _):
        for keys, command in (("SPC a n", NEW), ("SPC a s", THREADS), ("SPC a o", OPEN), ("SPC a k", CANCEL),
                              ("SPC a q", ASK), ("SPC a r", REWIND), ("SPC a b", BRANCHES_SHOW), ("SPC a e", EXPLAIN), ("SPC a m f", ANNOTATIONS_ASK)):
            assert bound(api, keys) == command, keys
        for keys, command, state in (("C-c C-c", SUBMIT, NORMAL), ("C-c C-c", SUBMIT, TYPING),
                                     ("C-c C-k", CANCEL, TYPING), ("SPC m c", SUBMIT, NORMAL),
                                     ("RET", SUBMIT, TYPING), ("RET", OPEN_ENTRY, NORMAL), ("TAB", TOGGLE_ENTRY, NORMAL),
                                     ("i", TYPE, NORMAL), ("q", TYPE, NORMAL), ("q", "text-insert", TYPING),
                                     ("M-x", "command-execute", TYPING), ("M-SPC a n", NEW, TYPING)):
            assert bound(api, keys, ASSISTANT, state) == command, keys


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
