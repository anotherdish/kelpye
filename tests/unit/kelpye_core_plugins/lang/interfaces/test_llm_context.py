"""lang's LLM Context source: the shown diagnostics of the asked-about View's
visible lines, warnings and worse, as untrusted program output."""

from __future__ import annotations

from pathlib import Path

from kelpye.interfaces.runtime.plugin import UserApi
from kelpye_core_plugins.agent.interfaces import ASK
from kelpye_core_plugins.lang.interfaces.requests import Severity
from kelpye_core_plugins.llmcontext import LLMContextPlugin
from kelpye_core_plugins.llmcontext.interfaces.models import Inclusion, Priority, Question, Reason, TextOrigin
from kelpye_core_plugins.llmcontext.interfaces.service import LLMContextBuilder
from tests.unit.interfaces.harness import allow_agents, async_test, core
from tests.unit.kelpye_core_plugins.lang.interfaces.lang_harness import at, diag, linter, refreshed, shown_file
from tests.unit.kelpye_core_plugins.lang.interfaces.lang_harness import setup as lang_setup
from tests.unit.kelpye_core_plugins.llmcontext.helpers import SESSION

TEXT = "alpha = 1\nbeta = 2\ngamma = 3\n"


def setup(api: UserApi) -> None:
    lang_setup(api)
    api.enable(LLMContextPlugin)
    allow_agents(api)


@async_test
async def test_visible_warnings_and_errors_are_sent(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        b, v = await shown_file(api, tmp_path, TEXT)
        p = linter(api, diag(0, 0, "undefined alpha", source="lint"),
                   diag(1, 0, "unused beta", Severity.WARNING), diag(2, 0, "style gamma", Severity.HINT))
        p.changed(frozenset({at(b)}))
        await refreshed(api, b)
        c = await api.service(LLMContextBuilder).build(Question("q", v), SESSION)
        [e] = [x for x in c.entries if x.reason is Reason.DIAGNOSTICS]
        assert (e.provider, e.permission, e.priority) == ("diagnostics", ASK, Priority.NORMAL)
        assert e.text_origin is TextOrigin.PROGRAM and e.untrusted and e.inclusion is Inclusion.INCLUDED
        sent = "\n".join(getattr(part, "text", "") for part in c.parts)
        assert "undefined alpha" in sent and "unused beta" in sent and "style gamma" not in sent
        assert "1:1 error" in sent and "2:1 warning" in sent


@async_test
async def test_nothing_shown_offers_nothing(tmp_path: Path) -> None:
    async with core(setup) as (api, _):
        _, v = await shown_file(api, tmp_path, TEXT)
        c = await api.service(LLMContextBuilder).build(Question("q", v), SESSION)
        assert not [x for x in c.entries if x.reason is Reason.DIAGNOSTICS]
        assert any(m.provider == "diagnostics" for m in c.misses)
