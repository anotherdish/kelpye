"""Framing: a varint length of at most 4 bytes, checked against
MAX_MESSAGE_BYTES before the body is read (implementations/wire/framing.py).
"""

from __future__ import annotations

import asyncio

import pytest
from hypothesis import given
from hypothesis import strategies as st

from kelpye.implementations.wire.framing import ProtocolError, encode_length, frame, read_message
from kelpye.interfaces.ui.client import MAX_MESSAGE_BYTES
from kelpye.v1 import editor_pb2 as pb
from tests.unit.interfaces.harness import run

pytestmark = pytest.mark.security


def read(data: bytes, *, eof: bool = True) -> pb.ClientMsg | None:
    async def go() -> pb.ClientMsg | None:
        reader = asyncio.StreamReader()
        reader.feed_data(data)
        if eof:
            reader.feed_eof()
        return await read_message(reader, pb.ClientMsg)

    return run(go())


def test_round_trip() -> None:
    msg = pb.ClientMsg(text_input=pb.TextInput(text="héllo" * 100))
    assert read(frame(msg)) == msg


def test_a_clean_end_is_none() -> None:
    assert read(b"") is None


def test_an_empty_message_decodes_to_an_empty_envelope() -> None:
    msg = read(b"\x00")
    assert msg is not None and msg.WhichOneof("msg") is None


@pytest.mark.parametrize(
    "data",
    [
        b"\x80\x80\x80\x80\x01",  # a 5-byte prefix
        b"\x85",  # the stream ends inside the prefix
        b"\x05abc",  # the stream ends inside the message
        b"\x02\xff\xff",  # not protobuf
        b"\x05\x2a\x03\x0a\x01\xff",  # text_input.text isn't UTF-8
    ],
)
def test_malformed_streams_are_protocol_errors(data: bytes) -> None:
    with pytest.raises(ProtocolError):
        read(data)


def test_an_oversized_length_fails_before_the_body_arrives() -> None:
    # No body and no EOF: reading the body would wait until the timeout.
    with pytest.raises(ProtocolError, match="MAX_MESSAGE_BYTES"):
        read(encode_length(MAX_MESSAGE_BYTES + 1), eof=False)


def test_frame_refuses_an_oversized_message() -> None:
    with pytest.raises(ProtocolError):
        frame(pb.ServerMsg(asset_chunk=pb.AssetChunk(data=b"x" * MAX_MESSAGE_BYTES)))


@given(st.binary(max_size=64))
def test_any_bytes_give_a_message_none_or_a_protocol_error(data: bytes) -> None:
    try:
        out = read(data)
    except ProtocolError:
        return
    assert out is None or isinstance(out, pb.ClientMsg)


@given(st.integers(0, MAX_MESSAGE_BYTES))
def test_lengths_fit_in_the_prefix(n: int) -> None:
    assert len(encode_length(n)) <= 4
