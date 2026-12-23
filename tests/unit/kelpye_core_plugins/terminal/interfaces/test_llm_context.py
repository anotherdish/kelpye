"""The terminal's LLM Context source: at a terminal View it shadows the
generic ``view`` source, sending the live screen and the last command the
shell reported, as untrusted program output."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

from kelpye.interfaces.runtime.agent_permissions import Glob
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.runtime.provider import Excluded
from kelpye_core_plugins import TerminalPlugin
from kelpye_core_plugins.llmcontext.interfaces.models import (
    LLMContext,
    LLMContextRequest,
    Question,
    Reason,
    TextOrigin,
)
from kelpye.interfaces.runtime.content import TextPart
from kelpye_core_plugins.llmcontext.interfaces.service import LLMContextBuilder
from kelpye_core_plugins.terminal.interfaces import AGENT_HISTORY, AGENT_READ_SCREEN, PLUGIN
from kelpye_core_plugins.terminal.interfaces.commands import terminal_new
from tests import own_init
from tests.unit.interfaces.harness import allow_agents, async_test, core, isolate_home, isolate_state
from tests.unit.interfaces.ui.ui_helpers import client
from tests.unit.kelpye_core_plugins.llmcontext.helpers import SESSION

BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(BASH is None, reason="bash isn't installed")


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    isolate_home(monkeypatch, tmp_path)
    isolate_state(monkeypatch, tmp_path)


def setup(api: UserApi) -> None:
    own_init.activate(api)
    api.enable(TerminalPlugin, shell=(BASH,))
    allow_agents(api)
    api.values.update(AGENT_PERMISSIONS, {Glob("terminal-*"): "allow"})


def sent(c: LLMContext) -> str:
    return "\n".join(p.text for p in c.parts if isinstance(p, TextPart))


@async_test
async def test_a_terminal_view_sends_its_screen_and_last_command() -> None:
    async with core(setup) as (api, d):
        assert d is not None
        await api.commands.run(terminal_new)
        v = client(api).view
        builder = api.service(LLMContextBuilder)

        async def build() -> LLMContext:
            return await builder.build(Question("q", v), SESSION)

        await d.type("echo t-llm-$((40+2))")
        await d.press("RET")
        c = await build()
        for _ in range(200):  # until the shell reports the command finished
            if "exit 0" in sent(c):
                break
            await asyncio.sleep(0.025)
            c = await build()
        screen = [x for x in c.entries if x.permission == AGENT_READ_SCREEN]
        last = [x for x in c.entries if x.permission == AGENT_HISTORY]
        assert len(screen) == 1 and len(last) == 1
        assert screen[0].reason is Reason.ACTIVE_VIEW and screen[0].provider == "view"
        assert screen[0].provenance.source == PLUGIN
        assert screen[0].text_origin is TextOrigin.PROGRAM and screen[0].untrusted
        assert not [x for x in c.entries if x.reason is Reason.SELECTION]
        text = sent(c)
        assert "t-llm-42" in text and "$ echo t-llm-$((40+2))" in text and "exit 0" in text
        assert "host: local" in text
        shadowed = [i for i in api.describe_providers(LLMContextRequest, v)
                    if i.provider.name == "view" and i.excluded is Excluded.SHADOWED]
        assert [i.provider.provenance.source for i in shadowed] == ["llmcontext"]
