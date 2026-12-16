"""The Client contract's dataclasses and its protobuf schema describe the
same messages. This fails when a field is added to one and not the other.
View chrome's fields (``Outline``, ``ViewFrame.text``, ``Frame.backdrop``)
also survive a trip through bytes.
"""

import dataclasses

import pytest
from google.protobuf import descriptor_pb2

from kelpye.implementations.wire.convert import decode_server, encode_server
from kelpye.implementations.wire.framing import ProtocolError
from kelpye.interfaces.ui import agent, client, embed, keymap, visit
from kelpye.interfaces.ui.view import ViewId
from kelpye.v1 import editor_pb2 as pb

# Wire messages whose dataclass has another name.
RENAMED = {
    "KeyEvent": keymap.Key,
    "MouseEvent": client.Mouse,
    "Style": client.ResolvedStyle,
    "ImageData": agent.ImageContent,
}

# Wire messages with no dataclass: the envelopes, the replies to Hello,
# AgentHello and Visit (``Core.attach`` returns a Session, ``attach_agent``
# an AgentChannel, ``visit`` a Visiting), a wrapper for an optional list,
# and the agent call messages that ``AgentChannel.call``'s arguments and
# results stand for.
WIRE_ONLY = {
    "ClientMsg", "ServerMsg", "Welcome", "ModeLine",
    "Opening", "AgentMsg", "AgentReply", "AgentWelcome", "ToolCall", "CancelCall", "Content",
    "VisitReply", "Visited",
}

# Fields that differ by design, as (dataclass fields, wire fields).
DIFFERENCES = {
    "KeyEvent": ({"chord"}, {"key", "modifiers"}),
    "MouseEvent": ({"mods"}, {"modifiers"}),
    "Pointer": ({"mods"}, {"modifiers"}),
    "EmbedInputReport": ({"input"}, {"key", "text", "pointer"}),
    "EmbedOpen": ({"content"}, {"image", "page", "browser", "screencast"}),
    "ToolSpec": ({"input_schema"}, {"input_schema_json"}),
    "ToolResult": (set(), {"request"}),
}

MESSAGES = pb.DESCRIPTOR.message_types_by_name


def dataclass_for(name: str) -> type | None:
    if name in RENAMED:
        return RENAMED[name]
    return next((getattr(m, name) for m in (client, embed, agent, visit) if hasattr(m, name)), None)


@pytest.mark.parametrize("name", sorted(set(MESSAGES) - WIRE_ONLY))
def test_fields_match(name: str) -> None:
    cls = dataclass_for(name)
    assert cls is not None and dataclasses.is_dataclass(cls), f"no dataclass for {name}"
    ours = {f.name for f in dataclasses.fields(cls)}
    wire = {f.name for f in MESSAGES[name].fields}
    only_ours, only_wire = DIFFERENCES.get(name, (set(), set()))
    assert ours - wire == only_ours
    assert wire - ours == only_wire


def test_every_output_and_report_is_in_an_envelope() -> None:
    def members(alias: object) -> set[str]:
        return {t.__name__ for t in alias.__value__.__args__}  # type: ignore[attr-defined]

    def carried(envelope: str) -> set[str]:
        return {f.message_type.name for f in MESSAGES[envelope].fields}

    names = {cls.__name__: wire for wire, cls in RENAMED.items()}
    sent = members(client.ClientInput) | members(client.ClientReport) | {"Hello"}
    assert {names.get(n, n) for n in sent} == carried("ClientMsg")
    assert members(client.ServerOutput) | {"Welcome"} == carried("ServerMsg")


def test_opening_decodes_the_first_frame_of_either_rpc() -> None:
    opening = MESSAGES["Opening"].fields_by_name
    assert opening["hello"].number == MESSAGES["ClientMsg"].fields_by_name["hello"].number
    assert opening["agent_hello"].number == MESSAGES["AgentMsg"].fields_by_name["hello"].number
    hello = pb.ClientMsg(hello=pb.Hello(protocol_version=client.PROTOCOL_VERSION)).SerializeToString()
    agent_hello = pb.AgentMsg(hello=pb.AgentHello(protocol_version=client.PROTOCOL_VERSION, name="a"))
    assert pb.Opening.FromString(hello).WhichOneof("first") == "hello"
    assert pb.Opening.FromString(agent_hello.SerializeToString()).WhichOneof("first") == "agent_hello"


def test_an_early_exit_reads_the_same_in_either_reply_stream() -> None:
    for name in ("welcome", "exit"):
        assert (
            MESSAGES["AgentReply"].fields_by_name[name].number == MESSAGES["ServerMsg"].fields_by_name[name].number
        )
    exit_ = pb.ServerMsg(exit=pb.Exit(reason="refused", error=True)).SerializeToString()
    assert pb.AgentReply.FromString(exit_).exit.reason == "refused"


def test_a_visit_opening_is_reserved_in_the_other_streams() -> None:
    number = MESSAGES["Opening"].fields_by_name["visit"].number
    for envelope in ("ClientMsg", "AgentMsg"):
        proto = descriptor_pb2.DescriptorProto()
        MESSAGES[envelope].CopyToProto(proto)
        assert any(r.start <= number < r.end for r in proto.reserved_range), envelope
    exit_ = pb.ServerMsg(exit=pb.Exit(reason="refused", error=True)).SerializeToString()
    assert pb.VisitReply.FromString(exit_).exit.reason == "refused"


def test_agent_envelopes_carry_exactly_the_agent_messages() -> None:
    def carried(envelope: str) -> set[str]:
        return {f.message_type.name for f in MESSAGES[envelope].fields}

    assert carried("AgentMsg") == {"AgentHello", "ToolCall", "CancelCall"}
    assert carried("AgentReply") == {"AgentWelcome", "ToolResult", "ToolsChanged", "Exit"}


# --- view chrome on the wire (ui/chrome.py) ------------------------------------------------------
# The wire's own encoder and decoder (implementations/wire/convert.py) carry
# the Client contract; these check the chrome fields survive bytes.

STYLES = (client.ResolvedStyle("#d4d4d4", "#1e1e1e"), client.ResolvedStyle("#569cd6", "#1e1e1e"))


def chrome_frame() -> client.Frame:
    padded = client.ViewFrame(
        view=ViewId("v"),
        area=client.Rect(0, 0, 40, 23),
        base=0,
        lines=(client.Line(0, 0, (client.Run("x", 0),)),),
        text=client.Rect(1, 2, 36, 20),
        outline=client.Outline(width=2, radius=8, style=1),
    )
    echo = client.ViewFrame(view=ViewId("e"), area=client.Rect(23, 0, 80, 1), base=0, lines=(),
                            text=client.Rect(23, 0, 80, 1))
    return client.Frame(
        frame_id=1, last_input_seq=0, styles=STYLES, views=(padded,), echo=echo, active=ViewId("v"),
        font=client.Font("monospace", 11.0), backdrop=1, floats=(dataclasses.replace(padded, view=ViewId("f")),),
    )


def through_bytes(frame: client.Frame) -> object:
    msg = pb.ServerMsg()
    msg.ParseFromString(encode_server(frame).SerializeToString())
    return decode_server(msg)


def test_protocol_version_is_9() -> None:
    assert client.PROTOCOL_VERSION == 9


def test_outline_text_and_backdrop_survive_the_wire() -> None:
    frame = chrome_frame()
    out = through_bytes(frame)
    assert isinstance(out, client.Frame)
    assert out.backdrop == 1
    [view] = out.views
    assert view.text == client.Rect(1, 2, 36, 20)
    assert view.outline == client.Outline(2, 8, 1)
    assert out.floats[0].outline == client.Outline(2, 8, 1)
    assert out.echo.outline is None and out.echo.text == out.echo.area
    assert out == frame


def test_a_view_without_an_outline_decodes_with_none() -> None:
    frame = chrome_frame()
    plain = dataclasses.replace(frame.views[0], outline=None)
    out = through_bytes(dataclasses.replace(frame, views=(plain,)))
    assert isinstance(out, client.Frame) and out.views[0].outline is None


def test_outline_style_is_a_style_table_index() -> None:
    assert MESSAGES["Outline"].fields_by_name["style"].type == MESSAGES["Bar"].fields_by_name["style"].type


@pytest.mark.security
def test_a_client_refuses_a_view_frame_without_text() -> None:
    msg = encode_server(chrome_frame())
    msg.frame.views[0].ClearField("text")
    with pytest.raises(ProtocolError):
        decode_server(msg)


@pytest.mark.security
def test_a_client_refuses_an_outline_or_backdrop_outside_the_style_table() -> None:
    msg = encode_server(chrome_frame())
    msg.frame.views[0].outline.style = len(STYLES)
    with pytest.raises(ProtocolError):
        decode_server(msg)
    msg = encode_server(chrome_frame())
    msg.frame.backdrop = len(STYLES)
    with pytest.raises(ProtocolError):
        decode_server(msg)
