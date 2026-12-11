"""The Client contract's dataclasses and its protobuf schema describe the
same messages. This fails when a field is added to one and not the other.
"""

import dataclasses

import pytest

from pye.interfaces.ui import client, embed, keymap
from pye.v1 import editor_pb2 as pb

# Wire messages whose dataclass has another name.
RENAMED = {
    "KeyEvent": keymap.Key,
    "MouseEvent": client.Mouse,
    "Style": client.ResolvedStyle,
}

# Wire messages with no dataclass: the two envelopes, the reply to Hello
# (``Core.attach`` returns a Session), and a wrapper for an optional list.
WIRE_ONLY = {"ClientMsg", "ServerMsg", "Welcome", "ModeLine"}

# Fields that differ by design, as (dataclass fields, wire fields).
DIFFERENCES = {
    "KeyEvent": ({"chord"}, {"key", "modifiers"}),
    "MouseEvent": ({"mods"}, {"modifiers"}),
    "Pointer": ({"mods"}, {"modifiers"}),
    "EmbedInputReport": ({"input"}, {"key", "text", "pointer"}),
    "EmbedOpen": ({"content"}, {"image", "page", "browser", "screencast"}),
}

MESSAGES = pb.DESCRIPTOR.message_types_by_name


def dataclass_for(name: str) -> type | None:
    if name in RENAMED:
        return RENAMED[name]
    return next((getattr(m, name) for m in (client, embed) if hasattr(m, name)), None)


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
