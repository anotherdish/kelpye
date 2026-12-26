"""Follow-ups, profiling spans, keys as declared, and disabling or
re-enabling the Plugin."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.runtime.service import ServiceUnavailable
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position
from kelpye_core_plugins import AssistantPlugin
from kelpye_core_plugins.annotations import AnnotationsPlugin
from kelpye_core_plugins.annotations.interfaces import WALKTHROUGH
from kelpye_core_plugins.annotations.interfaces.commands import annotations_ask, annotations_walkthrough_ask
from kelpye_core_plugins.annotations.interfaces.follow_ups import NO_ASSISTANT, FollowUp, FollowUps
from kelpye_core_plugins.annotations.interfaces.service import Annotations, WalkthroughControl
from tests.unit.interfaces.harness import async_test
from tests.unit.interfaces.runtime.trace_harness import named
from tests.unit.interfaces.ui.ui_helpers import client
from tests.unit.kelpye_core_plugins.annotations.helpers import ORIGIN, draft, env, note, quote


class Assistant(FollowUps):
    def __init__(self) -> None:
        self.asked: list[FollowUp] = []

    async def ask(self, ctx: CommandContext, follow_up: FollowUp) -> None:
        self.asked.append(follow_up)


@async_test
async def test_without_an_assistant_follow_ups_are_left_out(tmp_path: Path) -> None:
    async with env(tmp_path, lambda api: api.disable(AssistantPlugin)) as e:
        await e.add(note(follow_ups=["Why x?"]))
        e.view.select(SelectionSet.cursor(Position(1, 6)))
        await asyncio.sleep(0.05)
        [popup] = client(e.api).layout.floats()
        assert "Why x?" not in str(popup.buffer.text)
        with pytest.raises(ValueError, match=NO_ASSISTANT):
            await e.api.commands.run(annotations_ask.with_args(question="why?"))


@async_test
async def test_follow_ups_go_to_the_assistant(tmp_path: Path) -> None:
    assistant = Assistant()

    def provide(api: UserApi) -> None:
        api.provide(FollowUps, assistant)

    long = "Why does f hand back x unchanged, " * 3 + "and when would it not?"
    async with env(tmp_path, provide) as e:
        [p] = await e.add(note(follow_ups=[long]))
        e.view.select(SelectionSet.cursor(Position(1, 6)))
        await asyncio.sleep(0.05)
        [popup] = client(e.api).layout.floats()
        lines = str(popup.buffer.text).split("\n")
        first = next(n for n, line in enumerate(lines) if line.startswith("? Why does f"))
        assert lines[first + 1].startswith("  ")  # wrapped, lined up after the "? "
        client(e.api).layout.focus(popup)
        popup.select(SelectionSet.cursor(Position(first + 1, 4)))  # RET on any of its rows asks it whole
        await e.d.press("RET")
        await asyncio.sleep(0.05)
        [asked] = assistant.asked
        assert asked.question == long.strip() and asked.annotation is not None and asked.annotation.id == p.id
        assert asked.view is e.view and asked.client is not None  # the code the popup is about, not the popup
        assert asked.cause is not None and e.api.events.get(asked.cause) is not None

        client(e.api).layout.focus(e.view)
        await e.api.commands.run(annotations_ask.with_args(question="typed"), view=e.view)
        typed = assistant.asked[-1]
        assert typed.question == "typed" and typed.view is e.view and typed.client is not None
        assert typed.cause is not None and typed.cause != asked.cause

        await e.walkthroughs.start(ORIGIN, draft(), client=client(e.api), view=e.view)
        await e.api.commands.run(annotations_walkthrough_ask.with_args(question="and   this\nstep?"))
        last = assistant.asked[-1]
        assert last.question == "and this step?" and last.walkthrough is not None and last.annotation is not None
        assert last.annotation.step == 1 and last.view is e.view and last.cause is not None


@async_test
async def test_spans(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        e.api.profile.start()
        await e.add()
        await e.walkthroughs.start(ORIGIN, draft(), client=client(e.api), view=e.view)
        resolve = named(e.api, "annotations.resolve")
        assert resolve and all(("kind", "quote") in r.attrs for r in resolve)
        assert named(e.api, "annotations.render") and named(e.api, "annotations.walkthrough.step")


@async_test
async def test_bound_keys_go_to_the_next_annotation_and_into_its_popup(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        await e.add(note(body="one"))
        await e.d.press("] a")
        assert e.view.selections.main.head == Position(1, 4)
        await e.d.press("<escape>")
        await e.d.press("SPC a m m")  # again: into the popup
        assert client(e.api).view.buffer.name.startswith("*annotation*")


@async_test
async def test_disabling_removes_everything_and_enabling_starts_fresh(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        await e.add()
        await e.walkthroughs.start(ORIGIN, draft(note(quote("class A"))), client=client(e.api), view=e.view)
        e.api.disable(AnnotationsPlugin)
        await asyncio.sleep(0.05)
        with pytest.raises(ServiceUnavailable):
            e.api.service(Annotations)
        with pytest.raises(ServiceUnavailable):
            e.api.service(WalkthroughControl, at=WALKTHROUGH)
        assert not client(e.api).layout.floats()
        assert not any(b.name.startswith(("*walkthrough*", "*annotation*")) for b in e.api.buffers.all())
        e.api.enable(AnnotationsPlugin)
        assert e.api.service(Annotations).placed() == []
        await e.add()
        assert len(e.api.service(Annotations).placed()) == 1
