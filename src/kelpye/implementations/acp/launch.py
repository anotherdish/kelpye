"""Starting an agent on a Host and opening its ACP connection.

``initialize`` offers protocol v1 and no client capabilities. A missing
SDK (the ``acp`` extra) is ``NO_SDK``; a program that won't start is
``NOT_FOUND``; an agent that doesn't answer ``initialize`` in
``INIT_SECONDS``, or answers with another protocol version, is
``PROTOCOL``, and its process is stopped.
"""

from __future__ import annotations

import asyncio
import contextvars
import importlib.metadata
from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, cast

from kelpye.interfaces.hosts.host import Host, HostError
from kelpye.interfaces.runtime.agent_sessions import LaunchRefusal, LaunchRefused

if TYPE_CHECKING:
    from kelpye.implementations.acp.backend import AcpConnection

INIT_SECONDS = 30.0


async def launch(host: Host, argv: Sequence[str], env: Mapping[str, str], cwd: PurePosixPath, *,
                 server: str = "kelpye") -> AcpConnection:
    """Start ``argv`` on ``host`` in ``cwd`` and initialize it. ``server``
    is the MCP Bridge entry's name. Raises LaunchRefused."""
    try:
        from acp import PROTOCOL_VERSION, Client, connect_to_agent, schema

        from kelpye.implementations.acp.backend import AcpConnection, _Client, _Early, _Route, describe
        from kelpye.implementations.acp.streams import Pipes
    except ImportError:
        raise LaunchRefused(LaunchRefusal.NO_SDK, "install kelpye[acp] to launch agents") from None
    try:
        process = await host.spawn(argv, cwd=cwd, env=env)
    except (OSError, HostError) as e:
        raise LaunchRefused(LaunchRefusal.NOT_FOUND, f"can't start {argv[0]}: {describe(e)}") from None
    pipes = Pipes(process.stdout(), process.write_stdin, process.close_stdin)
    routes: dict[str, _Route] = {}
    # A fresh context: the SDK's tasks never run as whoever launched the agent.
    # _Client implements only what kelpye handles; the SDK answers the rest "method not found".
    early = _Early()
    client = cast(Client, _Client(routes, server, early))
    conn = contextvars.Context().run(connect_to_agent, client, pipes.writer, pipes.reader)
    try:
        init = await asyncio.wait_for(conn.initialize(
            protocol_version=PROTOCOL_VERSION,
            client_capabilities=schema.ClientCapabilities(
                fs=schema.FileSystemCapabilities(read_text_file=False, write_text_file=False), terminal=False,
                session=schema.ClientSessionCapabilities(cursors=schema.SessionCursorsCapabilities())),
            client_info=schema.Implementation(name="kelpye", version=importlib.metadata.version("kelpye")),
        ), INIT_SECONDS)
        if init.protocol_version != PROTOCOL_VERSION:
            raise LaunchRefused(LaunchRefusal.PROTOCOL, f"the agent speaks ACP {init.protocol_version}, "
                                                        f"not {PROTOCOL_VERSION}")
    except BaseException as e:
        await conn.close()
        await pipes.close()
        await process.kill()
        if isinstance(e, LaunchRefused) or not isinstance(e, Exception):
            raise
        raise LaunchRefused(LaunchRefusal.PROTOCOL, f"the agent didn't initialize: {describe(e)}") from None
    return AcpConnection(process, pipes, routes, conn, init, early)
