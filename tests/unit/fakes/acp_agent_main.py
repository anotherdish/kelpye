"""``ScriptedAgent`` as a real program over stdio:
``python -I tests/unit/fakes/acp_agent_main.py SCRIPT.json``. ``CallKelpye``
starts the MCP Bridge entry it was given with the mcp SDK's stdio client
(so the bridge descends from this process) and says the result's text.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))  # -I leaves the repo off sys.path

from acp import run_agent, schema
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from tests.unit.fakes.acp_agent import Say, Script, ScriptedAgent


async def main(script_path: str) -> None:
    agent = ScriptedAgent(Script.from_json(json.loads(Path(script_path).read_text())))

    async def bridge(entry: schema.McpServerStdio, tool: str, args: Any) -> Any:
        params = StdioServerParameters(command=entry.command, args=list(entry.args),
                                       env={e.name: e.value for e in entry.env})
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            for _ in range(100):  # tools are listed once the bind completes
                if tool in {t.name for t in (await session.list_tools()).tools}:
                    break
                await asyncio.sleep(0.05)
            result = await session.call_tool(tool, dict(args))
        [sid] = agent.mcp
        await agent._step(sid, Say("".join(getattr(c, "text", "") for c in result.content)))
        return result

    agent.bridge = bridge
    await run_agent(agent)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
