"""``llmcontext-show`` and ``llmcontext-sources-show``: what was sent
and why, and which sources answer here."""

from __future__ import annotations

from pathlib import Path

import pytest

from kelpye.interfaces.core_settings import PROVIDERS_DISABLED
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.runtime.provider import DisabledProvider
from kelpye_core_plugins.agent.interfaces import READ_BUFFER
from kelpye_core_plugins.llmcontext.interfaces.commands import llmcontext_show, llmcontext_sources_show
from tests.unit.interfaces.harness import async_test
from tests.unit.kelpye_core_plugins.llmcontext.helpers import OTHER_SESSION, env


@async_test
async def test_show_lists_each_entry_and_why(tmp_path: Path) -> None:
    async with env(tmp_path, {READ_BUFFER: "deny"}) as e:
        first = await e.build()
        await e.build(session=OTHER_SESSION)
        await e.api.commands.run(llmcontext_show.with_args(context=first.id))
        text = str(e.view.buffer.text)
        assert e.view.buffer.read_only and first.id in e.view.buffer.name
        assert first.session.label in text
        assert "active-view" in text and "excluded" in text and "denied" in text
        assert f"by {READ_BUFFER}" in text  # the deciding agent.permissions key
        for x in first.entries:
            assert x.title in text and x.target.uri() in text


@async_test
async def test_show_defaults_to_the_newest(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        await e.build()
        newest = await e.build()
        await e.api.commands.run(llmcontext_show)
        assert newest.id in e.view.buffer.name


@async_test
async def test_show_without_any_fails(tmp_path: Path) -> None:
    async with env(tmp_path) as e:
        with pytest.raises(ValueError, match="no LLM Context"):
            await e.api.commands.run(llmcontext_show)


@async_test
async def test_describe_sources_lists_providers_excluded_ones_and_rules(tmp_path: Path) -> None:
    def off(api: UserApi) -> None:
        api.values.set(PROVIDERS_DISABLED, frozenset({DisabledProvider(name="trail", request="llm-context")}))

    async with env(tmp_path, then=off) as e:
        await e.api.commands.run(llmcontext_sources_show)
        text = str(e.view.buffer.text)
        for name in ("preamble", "workspace", "view", "views", "diagnostics", "annotations"):
            assert name in text
        assert "trail" in text and "disabled" in text
        assert "github-pat" in text
