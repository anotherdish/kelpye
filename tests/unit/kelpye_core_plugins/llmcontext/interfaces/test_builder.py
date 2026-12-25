"""``LLMContextBuilder`` with a running core: the bundled sources, gating by
the session's Permissions, redaction of everything kept, keeping, the Event,
misses, disabling a source, and spans."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from kelpye.interfaces.core_settings import PROVIDERS_DISABLED
from kelpye.interfaces.hosts.location import Location, host_id
from kelpye.interfaces.hosts.workspace import TrustSource
from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.content import Capabilities, Lines, LinkPart, Mention, ResourcePart, TextPart
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.runtime.provider import DisabledProvider, Excluded, Miss
from kelpye.interfaces.runtime.trace import LABEL
from kelpye.interfaces.text.selection import Selection, SelectionSet
from kelpye.interfaces.text.text import Position
from kelpye_core_plugins.agent.interfaces import GET_STATE, READ_BUFFER
from kelpye_core_plugins.llmcontext.interfaces import MAX_KEPT, PREAMBLE
from kelpye_core_plugins.llmcontext.interfaces.models import (
    Inclusion,
    LLMContextItem,
    LLMContextRequest,
    Priority,
    Question,
    Reason,
    Target,
    TextOrigin,
    Why,
)
from kelpye_core_plugins.llmcontext.interfaces.service import LLMContextBuilder, LLMContextBuilt
from tests.unit.fakes.providers import FakeProvider
from tests.unit.interfaces.harness import async_test, file, logged, register
from tests.unit.interfaces.runtime.trace_harness import records
from tests.unit.kelpye_core_plugins.llmcontext.helpers import OTHER_SESSION, SESSION, entries, env, granted, item

SECRET = "ghp_" + "Xk2mP9qR7tL4vWn8bZc3HjF6gQe1Ys0Ua5Dd"


def local(path: Path) -> Location:
    return Location.parse(path.as_uri())


# --- the bundled sources ------------------------------------------------------------------


@async_test
async def test_view_workspace_and_question(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        c = await e.build("what does f do?", capabilities=Capabilities(embedded_context=True))
        [active] = entries(c, Reason.ACTIVE_VIEW)
        assert active.inclusion is Inclusion.INCLUDED and active.why is Why.ALLOWED
        assert active.provider == "view" and active.permission == READ_BUFFER
        assert active.target.lines == Lines(1, 7) and active.text_origin is TextOrigin.FILE
        [ws] = entries(c, Reason.WORKSPACE)
        assert ws.permission == GET_STATE and ws.target.location is not None
        assert c.parts[-1] == TextPart("what does f do?") and c.question == "what does f do?"
        resource = next(p for p in c.parts if isinstance(p, ResourcePart) and p.uri == active.target.uri())
        assert "1  def f(x):" in resource.text and "2      return x" in resource.text
        assert c.tokens <= c.budget and c.view == e.view.id and c.session == SESSION


@pytest.mark.security
@async_test
async def test_a_directory_an_agent_chose_opens_no_buffer_in_it(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        (tmp_path / "home").mkdir()
        home = local(tmp_path / "home")
        b = e.api.buffers.create("*t-notes*", text="t-private", directory=home)
        FakeProvider(e.api, "t-source", {LLMContextRequest: (
            item("notes", buffer=b, permission=READ_BUFFER, body="t-private"),)})
        c = await e.build(session=replace(granted(READ_BUFFER), directory=home))
        [x] = [x for x in c.entries if x.provider == "t-source"]
        assert x.inclusion is Inclusion.LINKED and "t-private" not in repr(c.parts)


@async_test
async def test_the_workspace_item_is_the_current_one_and_names_the_buffers_when_it_differs(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        def workspace_text(c: Any) -> str:
            return "\n".join(p.text for p in c.parts if isinstance(p, TextPart) and "you work in:" in p.text)

        assert f"the user's current workspace: {e.root}" in (here := workspace_text(await e.build())) and "this buffer's" not in here
        other = tmp_path / "other"
        (other / ".git").mkdir(parents=True)
        e.view.show(await e.api.buffers.open(file(other, "o.py", "x = 1\n")))  # never moves the Current one
        there = workspace_text(await e.build())
        assert f"the user's current workspace: {e.root}" in there and f"this buffer's workspace: {local(other).uri()} (own)" in there


@async_test
async def test_selection_is_required_and_kept_over_budget(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        e.view.select(SelectionSet((Selection(Position(0, 4), Position(1, 5)),)))
        c = await e.builder.build(Question("q", e.view), SESSION, max_tokens=1)
        [sel] = entries(c, Reason.SELECTION)
        assert sel.priority is Priority.REQUIRED and sel.inclusion is Inclusion.INCLUDED
        assert sel.target.lines == Lines(1, 2)
        assert any(isinstance(p, TextPart) and "f(x):\n    r" in p.text for p in c.parts)


@async_test
async def test_preamble_from_a_trusted_workspace_comes_first(tmp_path: Path) -> None:
    async with env(tmp_path, settings_toml='"llmcontext.preamble" = "We use tabs."\n') as e:
        assert e.buffer.containing_workspace is not None
        assert not entries(await e.build(), Reason.PREAMBLE)  # untrusted: not read
        await e.api.workspaces.trust(e.buffer.containing_workspace.root, TrustSource.COMMAND)
        await asyncio.sleep(0.05)
        assert e.api.settings.get(PREAMBLE, e.buffer) == "We use tabs."
        c = await e.build()
        [pre] = entries(c, Reason.PREAMBLE)
        assert pre.priority is Priority.REQUIRED and pre.permission is None
        assert c.parts[0] == TextPart("We use tabs.")


@async_test
async def test_other_views_are_linked(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        other = e.api.buffers.create("notes", text="n")
        client = e.api.active_client()
        assert client is not None
        client.layout.split(e.view, focus=False).show(other)
        c = await e.build()
        [link] = entries(c, Reason.VISIBLE_VIEW)
        assert link.inclusion is Inclusion.LINKED and link.title.startswith("notes")


# --- gating -------------------------------------------------------------------------------


@pytest.mark.security
@async_test
async def test_permissions_of_the_asking_session_decide(tmp_path: Path) -> None:
    async with env(tmp_path, {READ_BUFFER: "prompt"}) as e:
        [active] = entries(await e.build(), Reason.ACTIVE_VIEW)
        assert (active.inclusion, active.why) == (Inclusion.LINKED, Why.NEEDS_ASK)
        assert active.decided_by is not None and active.decided_by.key == READ_BUFFER
        [active] = entries(await e.build(session=granted(READ_BUFFER)), Reason.ACTIVE_VIEW)
        assert (active.inclusion, active.why) == (Inclusion.INCLUDED, Why.GRANTED)


@pytest.mark.security
@async_test
async def test_denied_titles_send_nothing(tmp_path: Path) -> None:
    async with env(tmp_path, {GET_STATE: "deny"}) as e:
        c = await e.build()
        assert c.entries and all(x.why is Why.TITLE_DENIED for x in c.entries)
        assert c.parts == (TextPart("why?"),)


@pytest.mark.security
@async_test
async def test_where_a_file_lives_and_its_trust_records_gate_it(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        loose = await e.api.buffers.open(file(tmp_path, "loose.txt", "secret"))
        inner = await e.api.buffers.open(file(e.root, "sub/a.py", "x = 1\n"))
        unopened = Target(location=file(tmp_path, "far/b.txt", "b"))
        offered = (item("loose", buffer=loose, permission=READ_BUFFER, text_origin=TextOrigin.FILE),
                   item("inner", buffer=inner, permission=READ_BUFFER, text_origin=TextOrigin.FILE),
                   LLMContextItem(reason=Reason.OTHER, priority=Priority.NORMAL, title="unopened", target=unopened,
                                  permission=READ_BUFFER, body="b", text_origin=TextOrigin.FILE))
        FakeProvider(e.api, "offers", {LLMContextRequest: offered})

        async def gated() -> dict[str, tuple[Why, bool]]:
            return {x.title: (x.why, x.untrusted) for x in (await e.build()).entries if x.provider == "offers"}

        assert loose.containing_workspace is None
        assert await gated() == {"loose": (Why.OUTSIDE_WORKSPACE, True), "inner": (Why.ALLOWED, True),
                                 "unopened": (Why.OUTSIDE_WORKSPACE, True)}
        # A record covering the file, not its Workspace's root, makes its text trusted.
        await e.api.workspaces.trust(local(e.root / "sub"), TrustSource.COMMAND)
        assert inner.containing_workspace is not None
        assert not e.api.workspaces.is_trusted(inner.containing_workspace)
        assert (await gated())["inner"] == (Why.ALLOWED, False)
        # Trust doesn't put a file in a Workspace: outside stays outside.
        await e.api.workspaces.trust(local(tmp_path), TrustSource.COMMAND)
        assert await gated() == {"loose": (Why.OUTSIDE_WORKSPACE, False), "inner": (Why.ALLOWED, False),
                                 "unopened": (Why.OUTSIDE_WORKSPACE, False)}


@pytest.mark.security
@async_test
async def test_agent_sessions_providers_are_never_asked(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        fake = FakeProvider(e.api, "planted", {LLMContextRequest: (item("planted", buffer=e.buffer),)},
                            label="agent:x#9")
        c = await e.build()
        assert not fake.asked and not any(x.provider == "planted" for x in c.entries)
        [info] = [i for i in e.api.describe_providers(LLMContextRequest, e.view) if i.provider == fake.ref]
        assert info.excluded is Excluded.LABELLED


# --- redaction and keeping ----------------------------------------------------------------


@pytest.mark.security
@async_test
async def test_a_secret_never_reaches_what_is_kept(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        FakeProvider(e.api, "leaky", {LLMContextRequest: (
            item(f"key {SECRET}", body=f"token = {SECRET}\n", facts=(("env", SECRET),), buffer=e.buffer),)})
        for caps in (Capabilities(), Capabilities(embedded_context=True)):
            c = await e.build(f"is {SECRET} ok?", capabilities=caps)
            [leaky] = [x for x in c.entries if x.provider == "leaky"]
            assert leaky.redactions == (("github-pat", 3),)
            kept = repr(c.entries) + repr(c.parts) + repr(c.misses)
            assert SECRET not in kept.replace(f"is {SECRET} ok?", "")  # the user's question is theirs
            assert "[redacted:github-pat]" in kept


@async_test
async def test_keep_get_and_recent(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        a = await e.build()
        b = await e.build(session=OTHER_SESSION)
        c = await e.build()
        assert (a.id, b.id, c.id) == ("c1", "c2", "c3")
        assert e.builder.get("c2") == b and e.builder.get("c99") is None
        assert [x.id for x in e.builder.recent()] == ["c3", "c2", "c1"]
        assert [x.id for x in e.builder.recent(SESSION.id)] == ["c3", "c1"]
        for _ in range(MAX_KEPT):
            await e.build()
        assert len(e.builder.recent()) == MAX_KEPT and e.builder.get("c1") is None


@async_test
async def test_built_event_counts_and_cause(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        got: list[Any] = []

        async def t_build(ctx: CommandContext) -> None:
            q = Question("q", ctx.view, cause=ctx.invocation)
            got.append((await e.api.service(LLMContextBuilder).build(q, SESSION), ctx.invocation))

        name = register(e.api, t_build, "t-build").name
        await e.api.commands.run(name)
        [(c, invocation)] = got
        [built] = logged(e.api, LLMContextBuilt)
        assert built.cause == invocation == c.cause
        ev = built.event
        assert ev.context == c.id and ev.session == SESSION.id and ev.tokens == c.tokens
        count = {i: sum(x.inclusion is i for x in c.entries) for i in Inclusion}
        assert (ev.included, ev.linked, ev.excluded) == (count[Inclusion.INCLUDED], count[Inclusion.LINKED],
                                                         count[Inclusion.EXCLUDED])
        assert ev.missed == len(c.misses) and ev.redactions == 0


@async_test
async def test_misses_are_recorded(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        async def boom(_: Any) -> None:
            raise RuntimeError("no")

        FakeProvider(e.api, "silent", {LLMContextRequest: None})
        FakeProvider(e.api, "broken", {LLMContextRequest: boom})
        c = await e.build()
        assert {(m.provider, m.miss) for m in c.misses} >= {("silent", Miss.NONE), ("broken", Miss.ERROR)}


@async_test
async def test_providers_disabled_drops_a_source(tmp_path: Path) -> None:
    def off(api: UserApi) -> None:
        api.values.set(PROVIDERS_DISABLED, frozenset({DisabledProvider(name="workspace", request="llm-context")}))

    async with env(tmp_path, then=off) as e:
        assert not entries(await e.build(), Reason.WORKSPACE)
        infos = {i.provider.name: i.excluded for i in e.api.describe_providers(LLMContextRequest, e.view)}
        assert infos["workspace"] is Excluded.DISABLED and infos["view"] is None


@async_test
async def test_over_budget_items_degrade_lowest_priority_first(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        big = "x\n" * 300
        FakeProvider(e.api, "big", {LLMContextRequest: (
            item("low", body=big, priority=Priority.LOW, buffer=e.buffer),
            item("high", body=big, priority=Priority.HIGH, buffer=e.buffer))})
        c = await e.builder.build(Question("q", e.view), SESSION, max_tokens=400)
        by = {x.title: x for x in c.entries if x.provider == "big"}
        assert by["high"].inclusion is Inclusion.INCLUDED
        assert (by["low"].inclusion, by["low"].why) == (Inclusion.LINKED, Why.OVER_BUDGET)
        assert any(isinstance(p, TextPart) and "low" in p.text and "x\nx" not in p.text for p in c.parts) \
            or any(isinstance(p, LinkPart) for p in c.parts)


@async_test
async def test_spans_record_labels_and_numbers_only(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        FakeProvider(e.api, "leaky", {LLMContextRequest: (item(f"k {SECRET}", body=SECRET, buffer=e.buffer),)})
        e.api.profile.start()
        await e.build(f"question {SECRET}")
        spans = [r for r in records(e.api) if r.name.startswith("llmcontext.")]
        assert {r.name for r in spans} >= {"llmcontext.assemble", "llmcontext.redact", "llmcontext.pack",
                                          "llmcontext.render"}
        for r in spans:
            for _, value in r.attrs:
                assert not isinstance(value, str) or LABEL.fullmatch(value)
                assert SECRET not in str(value)


@pytest.mark.parametrize("opened", [True, False])
@async_test
async def test_a_mentioned_file_the_agents_host_lacks_is_sent_as_text(tmp_path: Path, opened: bool) -> None:
    async with env(tmp_path) as e:
        there = e.buffer.location if opened else file(e.root, "other.py", "SOMEWHERE = 1\n")
        assert there is not None
        mentions = (Mention(0, 3, there, Lines(1, 1)),)
        near = entries(await e.build(mentions=mentions), Reason.MENTION)
        assert [x.inclusion for x in near] == [Inclusion.LINKED]
        c = await e.build(mentions=mentions, reader=host_id("box"))
        assert sorted(x.inclusion for x in entries(c, Reason.MENTION)) == [Inclusion.INCLUDED, Inclusion.LINKED]
        assert any(("def f(x):" if opened else "SOMEWHERE = 1") in getattr(p, "text", "") for p in c.parts)
        assert not any(getattr(p, "uri", "").startswith("file:") for p in c.parts)


@async_test
async def test_mentioned_secrets_are_redacted_and_binary_or_big_files_only_linked(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        found = {}
        for name, text in (("key.py", f"K = '{SECRET}'\n"), ("nul.bin", "a\0b"), ("big.txt", "x" * 300_000)):
            c = await e.build(mentions=(Mention(0, 1, file(e.root, name, text)),), reader=host_id("box"))
            found[name] = [x.inclusion for x in entries(c, Reason.MENTION)]
            assert SECRET not in str(c.parts)
        assert found["key.py"].count(Inclusion.INCLUDED) == 1
        assert found["nul.bin"] == found["big.txt"] == [Inclusion.LINKED]
