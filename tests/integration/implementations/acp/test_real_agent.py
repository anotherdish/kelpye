"""A real agent program launched over real pipes (runtime/agent_sessions.py):
its MCP Bridge, a child of the agent, binds with the launch token."""

from __future__ import annotations

import pytest

pytest.importorskip("mcp")
pytest.importorskip("acp")

import json
import shutil
import sys
import tempfile
from pathlib import Path

from kelpye.interfaces.core_settings import AGENT_SERVERS
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.agent import AgentToolCalled, TurnEnded
from kelpye.interfaces.runtime.agent_sessions import AgentMessage, AgentServer, Prompt, StopReason, SessionState
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.ui.client import serve as serve_core
from kelpye.interfaces.ui.client import start_core
from tests.unit.interfaces.harness import allow_agents, async_test, logged, tooled
from tests.unit.interfaces.ui.ui_helpers import until

MAIN = Path(__file__).resolve().parents[3] / "unit" / "fakes" / "acp_agent_main.py"

pytestmark = [pytest.mark.security,
              pytest.mark.skipif(not sys.platform.startswith("linux"), reason="checks Linux /proc ancestry")]


@async_test
async def test_a_real_agent_runs_a_turn_and_calls_kelpye_through_its_bridge(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    script = tmp_path / "script.json"
    script.write_text(json.dumps({"turns": [[{"step": "Say", "text": "calling "},
                                             {"step": "CallKelpye", "tool": "agent-t-echo", "args": {"text": "hi"}}]]}))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    apis: list[UserApi] = []

    def init(api: UserApi) -> None:
        apis.append(api)
        tooled(api)
        allow_agents(api)
        api.values.set(AGENT_SERVERS, {"real": AgentServer((sys.executable, "-I", str(MAIN), str(script)))})

    core = await start_core(config_dir=None, init=init)
    directory = Path(tempfile.mkdtemp(prefix="kelpye-", dir="/tmp"))  # short, for sun_path
    try:
        server = await serve_core(core, directory / "core.sock")
        try:
            sessions = apis[0].agent_sessions
            info = await sessions.start("real", directory=Location.parse(str(workspace)))
            await sessions.submit(info.id, Prompt.plain("go"), cause=None)
            await until(lambda: bool(logged(apis[0], TurnEnded)), timeout=20)
            [ended] = [r.event for r in logged(apis[0], TurnEnded)]
            assert ended.stop is StopReason.END_TURN
            [called] = [r.event for r in logged(apis[0], AgentToolCalled) if r.event.tool == "agent-t-echo"]
            assert called.session == info.id and called.turn == ended.turn
            got = sessions.read(info.id)
            assert got is not None and got.info.state is SessionState.IDLE
            [message] = [e.body for e in got.entries if isinstance(e.body, AgentMessage)]
            assert message.text.startswith("calling ") and '"hi"' in message.text
            await sessions.stop(info.id)
        finally:
            await server.close()
    finally:
        await core.close()
        shutil.rmtree(directory, ignore_errors=True)
