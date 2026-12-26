"""Launching the fake harness (``tests/unit/fakes/harness.py``) and reading what it noted."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.runtime.agent_sessions import HarnessSession
from kelpye.interfaces.runtime.harness import Harness, HarnessCommand, HarnessStart
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.ui.agent import AgentHello, Peer
from kelpye.interfaces.ui.client import PROTOCOL_VERSION
from tests.unit.interfaces.ui.ui_helpers import until

SCRIPT = str(Path(__file__).parents[2] / "fakes" / "harness.py")


@dataclass(frozen=True, repr=False)
class Adapter(Harness):
    """One that hands everything over, in a file."""

    def command(self, start: HarnessStart) -> HarnessCommand:
        given = {s.name: dict(s.env) for s in start.servers}
        return HarnessCommand((*self.argv[1:], "--config", "x", *self.ending(start)), {"T_DIR": str(start.dir)},
                              {"mcp.json": json.dumps(given).encode()}, tuple(given))


def fake(notes: Path, kind: type[Harness] = Adapter, **kw: Any) -> Harness:
    return kind((sys.executable, SCRIPT), {"T_NOTES": str(notes)}, takes_prompt=True, resume=("--resume",), **kw)


def noted(notes: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in notes.read_text().splitlines()] if notes.exists() else []


async def launched(api: PluginApi, notes: Path, harness: Harness | None = None, **kw: Any) -> tuple[HarnessSession, dict[str, Any]]:
    before = len(noted(notes))
    made = await api.agent_sessions.launch("t", harness or fake(notes), **{"directory": Location(LOCAL, notes.parent), **kw})
    await until(lambda: len(noted(notes)) > before)
    return made, noted(notes)[before]


def token_of(start: dict[str, Any]) -> bytes:
    return bytes.fromhex(json.loads(start["files"]["mcp.json"][1])["kelpye"]["KELPYE_AGENT_TOKEN"])


def serving(api: PluginApi, tmp_path: Path) -> None:
    """As if the core served its socket there."""
    (tmp_path / "run").mkdir(mode=0o700, exist_ok=True)
    api.core.socket = tmp_path / "run" / "kelpye.sock"  # type: ignore[attr-defined]


async def bind(api: PluginApi, token: bytes, pid: int) -> Any:
    hello = AgentHello(PROTOCOL_VERSION, "t", token=token)
    return await api.core.attach_agent(hello, peer=Peer(99999, ancestors=(pid, 1)))  # type: ignore[attr-defined]


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True
