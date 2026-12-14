"""Framing: a varint length of at most 4 bytes, then one encoded message
(proto/kelpye/v1/editor.proto). The length is checked against
``MAX_MESSAGE_BYTES`` before any of the body is read.
"""

from __future__ import annotations

import asyncio

from google.protobuf.message import DecodeError, Message

from kelpye.interfaces.ui.client import MAX_MESSAGE_BYTES

MAX_PREFIX_BYTES = 4  # 2**28 > MAX_MESSAGE_BYTES


class ProtocolError(Exception):
    """The peer broke the wire contract. The message says how, never what it sent."""


def encode_length(n: int) -> bytes:
    out = bytearray()
    while True:
        byte = n & 0x7F
        n >>= 7
        if n:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


async def read_body(reader: asyncio.StreamReader) -> bytes | None:
    """The next message's encoded bytes, or None at a clean end of stream
    (EOF before its first byte). Raises ProtocolError for a bad prefix or
    an oversized or truncated message.
    """
    n = 0
    for i in range(MAX_PREFIX_BYTES):
        byte = await reader.read(1)
        if not byte:
            if i == 0:
                return None
            raise ProtocolError("the stream ended inside a length prefix")
        n |= (byte[0] & 0x7F) << (7 * i)
        if not byte[0] & 0x80:
            break
    else:
        raise ProtocolError("length prefix longer than 4 bytes")
    if n > MAX_MESSAGE_BYTES:
        raise ProtocolError(f"message of {n} bytes is over MAX_MESSAGE_BYTES")
    try:
        return await reader.readexactly(n)
    except asyncio.IncompleteReadError:
        raise ProtocolError("the stream ended inside a message") from None


def parse[M: Message](body: bytes, cls: type[M]) -> M:
    """Decode ``body`` as ``cls``; ProtocolError if it doesn't decode."""
    msg = cls()
    try:
        msg.ParseFromString(body)
    except DecodeError:
        raise ProtocolError(f"undecodable {cls.DESCRIPTOR.name}") from None
    return msg


async def read_message[M: Message](reader: asyncio.StreamReader, cls: type[M]) -> M | None:
    """``read_body`` then ``parse``: the next message, or None at a clean end of stream."""
    body = await read_body(reader)
    return None if body is None else parse(body, cls)


def frame(msg: Message) -> bytes:
    """``msg`` with its length prefix. Raises ProtocolError if it is over
    ``MAX_MESSAGE_BYTES``.
    """
    body = msg.SerializeToString()
    if len(body) > MAX_MESSAGE_BYTES:
        raise ProtocolError(f"message of {len(body)} bytes is over MAX_MESSAGE_BYTES")
    return encode_length(len(body)) + body
