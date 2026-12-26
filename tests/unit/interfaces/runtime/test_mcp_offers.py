"""MCP servers Plugins offer launched agents (``runtime/agent_sessions.py``)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.runtime.agent_sessions import McpOffer, McpServer, McpUnavailable
from kelpye.interfaces.runtime.harness import Harness
from kelpye.interfaces.runtime.plugin import UserApi
from tests.unit.interfaces.harness import async_test, core, isolate_home
from tests.unit.interfaces.runtime.harness_helpers import fake, launched, serving

GATE: Setting[bool] = Setting("t.mcp", bool, False, "A gate.", read_at="global", user_only=True)


def offer(server: Callable[[], McpServer] = lambda: McpServer("t", "/bin/t", ("x",)), name: str = "t") -> McpOffer:
    return McpOffer(name, GATE, "lets agents t", server)


class offering:
    """An ``init.py`` that makes an offer, its gate ``on``."""

    def __init__(self, o: McpOffer | None = None, *, on: bool = True) -> None:
        self.offer, self.on = o or offer(), on

    def __call__(self, api: UserApi) -> None:
        api.declare_setting(GATE)
        api.offer_mcp_server(self.offer)
        api.values.set(GATE, self.on)


# --- declarations -------------------------------------------------------------------------


@pytest.mark.security
@pytest.mark.parametrize("gate", [
    Setting("t.a", bool, False, "", read_at="global"),
    Setting("t.b", bool, True, "", read_at="global", user_only=True),
    Setting("t.c", bool, False, "", read_at="view", user_only=True),
    Setting("t.d", str, "", "", read_at="global", user_only=True),
], ids=lambda s: s.name)
def test_a_gate_only_the_user_can_open_is_required(gate: Setting[Any]) -> None:
    with pytest.raises(ValueError, match="can't turn on"):
        McpOffer("t", gate, "x", lambda: McpServer("t", "/bin/t", ()))


@pytest.mark.security
def test_names_consequences_and_commands_are_checked() -> None:
    for make in (lambda: offer(name="kelpye"), lambda: offer(name="No Spaces"),
                 lambda: McpOffer("t", GATE, "", lambda: McpServer("t", "/bin/t", ())),
                 lambda: McpServer("t", "t", ())):
        with pytest.raises(ValueError):
            make()


@async_test
async def test_an_offer_needs_a_declared_gate_and_a_free_name_and_can_be_withdrawn() -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(KeyError):
            api.offer_mcp_server(offer())
        api.declare_setting(GATE)
        first = api.offer_mcp_server(offer())
        with pytest.raises(ValueError, match="already"):
            api.offer_mcp_server(offer())
        first.cancel()
        api.offer_mcp_server(offer())


# --- launching ------------------------------------------------------------------------------


@pytest.mark.security
@pytest.mark.parametrize("on", [False, True])
@async_test
async def test_an_agent_is_handed_an_offered_server_only_while_its_gate_is_on(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, on: bool) -> None:
    isolate_home(monkeypatch, tmp_path)
    async with core(offering(on=on)) as (api, _):
        serving(api, tmp_path)
        made, start = await launched(api, tmp_path / "notes")
        assert list(json.loads(start["files"]["mcp.json"][1])) == (["kelpye", "t"] if on else ["kelpye"])
        assert made.session.mcp_servers == (("t",) if on else ())


@pytest.mark.parametrize("error", [McpUnavailable("t-why"), RuntimeError("t-why")])
@async_test
async def test_one_that_cant_be_used_never_blocks_the_launch_and_says_why(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, error: Exception) -> None:
    def server() -> McpServer:
        raise error

    isolate_home(monkeypatch, tmp_path)
    async with core(offering(offer(server))) as (api, _):
        made, _ = await launched(api, tmp_path / "notes")
        assert made.session.mcp_servers == ()
        assert any("t-why" in n.text for n in api.notifications.history())


@pytest.mark.security
@async_test
async def test_one_the_harness_cant_be_handed_is_told_and_not_listed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    isolate_home(monkeypatch, tmp_path)
    async with core(offering()) as (api, _):
        made, _ = await launched(api, tmp_path / "notes", fake(tmp_path / "notes", Harness))
        assert made.session.mcp_servers == ()
        assert any("MCP server t" in n.text for n in api.notifications.history())
