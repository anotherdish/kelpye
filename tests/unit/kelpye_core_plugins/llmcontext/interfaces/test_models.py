"""The LLM Context models: the Request type, Item titles, Targets and the
orderings the builder relies on."""

from __future__ import annotations

import dataclasses
from pathlib import PurePosixPath

import pytest

from kelpye.interfaces.hosts.location import LOCAL, Location, host_id
from kelpye.interfaces.runtime.content import Lines
from kelpye.interfaces.runtime.provider import REQUEST_NAME, BufferRequest
from kelpye.interfaces.text.buffer import BufferId
from kelpye_core_plugins.llmcontext.interfaces import MAX_TITLE
from kelpye_core_plugins.llmcontext.interfaces.models import (
    LLMContextItem,
    LLMContextRequest,
    Priority,
    Reason,
    Target,
    title_of,
)

HERE = Location(LOCAL, PurePosixPath("/p/m.py"))


def item(title: str) -> LLMContextItem:
    return LLMContextItem(reason=Reason.OTHER, priority=Priority.NORMAL, title=title, target=Target(HERE),
                          permission=None)


def test_request_is_named_frozen_hidden_from_agents_and_not_about_a_buffer() -> None:
    assert REQUEST_NAME.fullmatch(LLMContextRequest.name)
    assert LLMContextRequest.name == "llm-context"
    assert vars(LLMContextRequest)["__dataclass_params__"].frozen
    assert not issubclass(LLMContextRequest, BufferRequest)
    assert LLMContextRequest.asked_by_agents is False and LLMContextRequest.labelled_providers is False
    assert not LLMContextRequest.edits and not LLMContextRequest.acts
    assert {f.name for f in dataclasses.fields(LLMContextRequest)} == {"view", "about", "mentions", "reader", "directory"}


@pytest.mark.parametrize("title", ["", " padded", "two\nlines", "tab\there", "bell\x07", "x" * (MAX_TITLE + 1),
                                   "bidi\u202e"])
def test_item_title_is_one_clean_line(title: str) -> None:
    with pytest.raises(ValueError, match="title"):
        item(title)


def test_title_of_makes_a_valid_title() -> None:
    for raw in ["", "two\nlines", "bell\x07 x", "x" * 500, "bidi\u202eok"]:
        assert item(title_of(raw)).title
    assert title_of("  a \n b ") == "a b"
    assert len(title_of("x" * 500)) == MAX_TITLE


def test_target_needs_a_location_or_a_buffer() -> None:
    with pytest.raises(ValueError):
        Target()
    with pytest.raises(ValueError):
        Lines(0, 3)
    with pytest.raises(ValueError):
        Lines(4, 3)


def test_target_uri_forms() -> None:
    assert Target(HERE).uri() == "file:///p/m.py"
    assert Target(HERE, lines=Lines(3, 9)).uri() == "file:///p/m.py#L3-L9"
    assert Target(buffer=BufferId("b7")).uri() == "kelpye:buffer/b7"
    assert Target(buffer=BufferId("b7"), lines=Lines(1, 1)).uri() == "kelpye:buffer/b7#L1-L1"
    assert Target(HERE, BufferId("b7")).uri() == "file:///p/m.py"


def test_priority_orders_and_reason_order_is_render_order() -> None:
    assert Priority.LOW < Priority.NORMAL < Priority.HIGH < Priority.REQUIRED
    assert [r.name for r in Reason] == [
        "PREAMBLE", "WORKSPACE", "TRAIL", "VISIBLE_VIEW", "ANNOTATIONS", "WALKTHROUGH", "DIAGNOSTICS",
        "ACTIVE_VIEW", "SELECTION", "MENTION", "ANCHOR", "ABOUT", "OTHER"]


@pytest.mark.parametrize(("target", "reader", "uri"), [
    ("/p/m.py", "local", "file:///p/m.py"), ("box:/p/m.py", "box", "file:///p/m.py"),
    ("box:/p/m.py", "local", "ssh://box/p/m.py"), ("/p/m.py", "box", "kelpye:local/p/m.py"),
])
def test_a_file_uri_is_always_one_the_reader_can_open(target: str, reader: str, uri: str) -> None:
    assert Target(Location.parse(target)).uri(host_id(reader)) == uri
