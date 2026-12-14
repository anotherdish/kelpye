"""The Client contract's dataclasses and its protobuf schema describe the
same messages. This fails when a field is added to one and not the other.
"""

import dataclasses

import pytest

from kelpye.interfaces.ui import agent, client, embed, keymap
from kelpye.v1 import editor_pb2 as pb

# Wire messages whose dataclass has another name.
RENAMED = {
    "KeyEvent": keymap.Key,
    "MouseEvent": client.Mouse,
    "Style": client.ResolvedStyle,
    "ImageData": agent.ImageContent,
}

# Wire messages with no dataclass: the envelopes, the replies to Hello and
# AgentHello (``Core.attach`` returns a Session, ``attach_agent`` an
# AgentChannel), a wrapper for an optional list, and the agent call
# messages that ``AgentChannel.call``'s arguments and results stand for.
WIRE_ONLY = {
    "ClientMsg", "ServerMsg", "Welcome", "ModeLine",
    "Opening", "AgentMsg", "AgentReply", "AgentWelcome", "ToolCall", "CancelCall", "Content",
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
    return next((getattr(m, name) for m in (client, embed, agent) if hasattr(m, name)), None)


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


def test_agent_envelopes_carry_exactly_the_agent_messages() -> None:
    def carried(envelope: str) -> set[str]:
        return {f.message_type.name for f in MESSAGES[envelope].fields}

    assert carried("AgentMsg") == {"AgentHello", "ToolCall", "CancelCall"}
    assert carried("AgentReply") == {"AgentWelcome", "ToolResult", "ToolsChanged", "Exit"}
