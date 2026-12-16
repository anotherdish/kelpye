"""The core's side of a Visit connection (rpc ``Visit`` in
proto/kelpye/v1/editor.proto, ui/visit.py).

``Core.visit`` runs, then ``Visited`` is written. With ``wait``, the wait
races the connection: the opener closing its end stops the wait, and any
message from it is a protocol error. ``done`` is written when the wait
ends, and the connection closes.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from kelpye.implementations.wire.convert import VisitReply, Visited, encode_visit_reply
from kelpye.implementations.wire.framing import ProtocolError, frame, read_body
from kelpye.interfaces.ui.agent import Peer
from kelpye.interfaces.ui.client import Core, Exit, ProtocolMismatch, VisitDone
from kelpye.interfaces.ui.visit import Visit

log = logging.getLogger("kelpye.wire")


async def _write(writer: asyncio.StreamWriter, reply: VisitReply) -> None:
    writer.write(frame(encode_visit_reply(reply)))
    await writer.drain()


async def serve_visit(
    core: Core, request: Visit, peer: Peer | None, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    """Run one Visit connection after its ``Visit``. Raises ProtocolError
    for the caller to answer with ``Exit``.
    """
    try:
        visiting = await core.visit(request, peer=peer)
    except (ProtocolMismatch, RuntimeError, ValueError, PermissionError) as e:
        log.info("refused a Visit: %s", e)
        with contextlib.suppress(ConnectionError):
            await _write(writer, Exit(str(e), error=True))
        return
    try:
        await _write(writer, Visited(visiting.client))
        if not request.wait or visiting.client is None:
            return
        waiting = asyncio.create_task(visiting.wait(), name="wire visit wait")
        watching = asyncio.create_task(read_body(reader), name="wire visit watch")
        try:
            await asyncio.wait({waiting, watching}, return_when=asyncio.FIRST_COMPLETED)
            if watching.done():
                if watching.result() is not None:
                    raise ProtocolError("a message after Visit")
                return  # the opener stopped waiting
            await _write(writer, VisitDone(waiting.result()))
        finally:
            for task in (waiting, watching):
                task.cancel()
            await asyncio.gather(waiting, watching, return_exceptions=True)
    finally:
        await visiting.close()
