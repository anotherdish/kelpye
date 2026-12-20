"""Conversion between the Client contract and its protobuf form
(implementations/wire/convert.py): every message survives a trip through
bytes, and decoding refuses what the dataclasses can't express.
"""

from __future__ import annotations

import typing
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from kelpye.implementations.wire import convert
from kelpye.implementations.wire.convert import Welcome, decode_client, decode_server, encode_client, encode_server
from kelpye.implementations.wire.framing import ProtocolError
from kelpye.interfaces.ui import agent as a
from kelpye.interfaces.ui import client as c
from kelpye.interfaces.ui.embed import BrowserAction, BrowserState, EmbedId, EmbedKind, Pointer, PointerKind
from kelpye.interfaces.ui.keymap import Key, KeyChord, Mod
from kelpye.interfaces.ui.style import UnderlineStyle
from kelpye.interfaces.ui.view import ViewId
from kelpye.interfaces.ui.visit import Visit
from kelpye.v1 import editor_pb2 as pb

u32 = st.integers(0, 2**32 - 1)
u64 = st.integers(0, 2**64 - 1)
i32 = st.integers(-(2**31), 2**31 - 1)
small = st.integers(0, 1000)
text = st.text(max_size=12)
embed_ids = st.text(max_size=6).map(EmbedId)
view_ids = st.text(max_size=6).map(ViewId)
mods = st.integers(0, 31).map(Mod)
finite = st.floats(allow_nan=False, allow_infinity=False)
metric = st.floats(min_value=0.01, max_value=convert.MAX_METRIC)
colours = st.from_regex(r"#[0-9a-f]{6}", fullmatch=True)
hashes = st.from_regex(r"[0-9a-f]{64}", fullmatch=True)

chords = st.one_of(
    st.builds(
        KeyChord,
        st.characters(exclude_categories=("Cc", "Cs")),
        mods.map(lambda m: m & ~Mod.SHIFT),
    ),
    st.builds(KeyChord, st.from_regex(r"[a-z0-9]{2,20}(-[a-z0-9]{1,10})?", fullmatch=True), mods),
)
typed = st.text(st.characters(exclude_categories=("Cc", "Cs")), min_size=1, max_size=12)
keys = st.builds(Key, chords, st.none() | typed)
pointers = st.builds(Pointer, st.sampled_from(PointerKind), finite, finite, small, mods, finite, finite)
rects = st.builds(c.Rect, i32, i32, u32, u32)

window = {"width": st.integers(0, c.MAX_COLS), "height": st.integers(0, c.MAX_ROWS)}
metrics = {"cell_width": metric, "cell_height": metric, "scale": metric}

CLIENT: dict[type, st.SearchStrategy[Any]] = {
    c.Hello: st.tuples(
        st.lists(st.text(min_size=1, max_size=8).filter(lambda p: "\0" not in p), max_size=3).map(tuple),
        st.booleans(),
    ).flatmap(lambda vw: st.builds(
        c.Hello, protocol_version=u32, client_name=text, dark=st.none() | st.booleans(),
        embeds=st.frozensets(st.sampled_from(EmbedKind)), cwd=st.just("/home/u"),
        visit=st.just(vw[0]), wait=st.just(vw[1] and bool(vw[0])), **window, **metrics,
    )),
    Key: keys,
    c.Mouse: st.builds(c.Mouse, st.sampled_from(c.MouseKind), i32, i32, small, mods, st.integers(1, 3)),
    c.Resize: st.builds(c.Resize, **window, **metrics, dark=st.none() | st.booleans()),
    c.TextInput: st.builds(c.TextInput, typed),
    c.WindowFocus: st.builds(c.WindowFocus, st.booleans()),
    c.CloseRequested: st.just(c.CloseRequested()),
    c.ClipboardText: st.builds(c.ClipboardText, u64, st.none() | text),
    c.AssetRequest: st.builds(c.AssetRequest, hashes),
    c.EmbedReady: st.builds(c.EmbedReady, embed_ids, view_ids, u64),
    c.EmbedGone: st.builds(c.EmbedGone, embed_ids, view_ids, text),
    c.EmbedMessage: st.builds(c.EmbedMessage, embed_ids, view_ids, text),
    c.EmbedLink: st.builds(c.EmbedLink, embed_ids, view_ids, text),
    c.EmbedInputReport: st.builds(c.EmbedInputReport, embed_ids, view_ids, keys | text | pointers),
    c.BrowserReport: st.builds(
        c.BrowserReport, embed_ids, view_ids,
        st.builds(BrowserState, text, text, st.booleans(), st.booleans(), st.booleans(), st.booleans()),
    ),
    c.BrowserAsk: st.builds(c.BrowserAsk, u64, embed_ids, view_ids, st.sampled_from(c.BrowserAskKind), text, text),
    c.TunnelListening: st.builds(c.TunnelListening, u64.map(c.TunnelId), st.none() | u32),
    c.TunnelConnected: st.builds(c.TunnelConnected, u64.map(c.TunnelId), u64),
    c.TunnelData: st.builds(c.TunnelData, u64.map(c.TunnelId), u64, st.binary(max_size=16)),
    c.TunnelClosed: st.builds(c.TunnelClosed, u64.map(c.TunnelId), u64, st.booleans()),
    c.TunnelAck: st.builds(c.TunnelAck, u64.map(c.TunnelId), u64, u64),
    c.EmbedCaptured: st.builds(c.EmbedCaptured, u64, st.none() | text, st.none() | st.binary(max_size=16), text),
}


@st.composite
def frames(draw: st.DrawFn) -> c.Frame:
    styles = draw(st.lists(st.builds(c.ResolvedStyle, colours, colours, st.booleans(), st.booleans(), st.booleans(),
                                     st.sampled_from(UnderlineStyle), st.none() | colours),
                           min_size=1, max_size=3))
    style = st.integers(0, len(styles) - 1)
    runs = st.lists(st.builds(c.Run, text, style), max_size=2).map(tuple)
    views = st.builds(
        c.ViewFrame,
        view=view_ids,
        area=rects,
        base=style,
        lines=st.lists(st.builds(c.Line, u32, st.integers(-1, 2**31 - 1), runs, runs), max_size=2).map(tuple),
        gutter_width=u32,
        mode_line=st.none() | runs,
        embeds=st.lists(st.builds(c.EmbedPlacement, embed_ids, rects, rects), max_size=2).map(tuple),
        text=rects,
        outline=st.none() | st.builds(c.Outline, u32, u32, style),
    )
    return draw(st.builds(
        c.Frame,
        frame_id=u64,
        last_input_seq=u64,
        styles=st.just(tuple(styles)),
        views=st.lists(views, max_size=2).map(tuple),
        echo=views,
        active=view_ids,
        font=st.builds(c.Font, text, metric),
        bars=st.lists(st.builds(c.Bar, rects, style, runs), max_size=2).map(tuple),
        floats=st.lists(views, max_size=1).map(tuple),
        cursor=st.none() | st.builds(c.Cursor, u32, u32, st.sampled_from(c.CursorShape)),
        pass_through=st.none() | st.builds(
            c.PassThrough, embed_ids, view_ids, st.lists(chords, max_size=2).map(tuple)
        ),
        initial_size=st.builds(c.Size, st.integers(1, c.MAX_COLS), st.integers(1, c.MAX_ROWS)),
        backdrop=style,
    ))


asset_refs = st.builds(c.AssetRef, text, hashes, u64, text)
SERVER: dict[type, st.SearchStrategy[Any]] = {
    c.Frame: frames(),
    c.Clipboard: st.builds(c.Clipboard, text),
    c.ClipboardRead: st.builds(c.ClipboardRead, u64),
    c.EmbedOpen: st.builds(
        c.EmbedOpen, embed_ids, u64, text,
        st.one_of(
            st.builds(c.OpenImage, asset_refs),
            st.builds(c.OpenPage, text, st.lists(asset_refs, max_size=2).map(tuple), st.booleans()),
            st.builds(c.OpenBrowser, text),
            st.just(c.OpenScreencast()),
        ),
        st.none() | text,
    ),
    c.EmbedClose: st.builds(c.EmbedClose, embed_ids, st.none() | view_ids),
    c.AssetChunk: st.builds(c.AssetChunk, hashes, st.binary(max_size=16)),
    c.AssetError: st.builds(c.AssetError, hashes, text),
    c.EmbedPost: st.builds(c.EmbedPost, embed_ids, view_ids, text),
    c.ScreencastFrame: st.builds(c.ScreencastFrame, embed_ids, st.binary(max_size=16), text),
    c.BrowserCommand: st.builds(c.BrowserCommand, embed_ids, view_ids, st.sampled_from(BrowserAction), text),
    c.BrowserAnswer: st.builds(c.BrowserAnswer, u64, st.booleans()),
    c.TunnelListen: st.builds(c.TunnelListen, u64.map(c.TunnelId)),
    c.TunnelData: CLIENT[c.TunnelData],
    c.TunnelClosed: CLIENT[c.TunnelClosed],
    c.TunnelAck: CLIENT[c.TunnelAck],
    c.TunnelStop: st.builds(c.TunnelStop, u64.map(c.TunnelId)),
    c.EmbedCapture: st.builds(c.EmbedCapture, u64, embed_ids, view_ids),
    c.VisitDone: st.builds(c.VisitDone, st.booleans()),
    c.Exit: st.builds(c.Exit, text, st.booleans()),
    Welcome: st.builds(Welcome, u32, text.map(c.ClientId)),
}


def members(alias: Any) -> set[type]:
    return set(typing.get_args(alias.__value__))


def via_bytes(msg: Any, cls: type) -> Any:
    out = cls()
    out.ParseFromString(msg.SerializeToString())
    return out


def test_every_message_has_a_strategy_and_a_decoder() -> None:
    assert set(CLIENT) == members(c.ClientInput) | members(c.ClientReport) | {c.Hello}
    assert set(SERVER) == members(c.ServerOutput) | {Welcome}
    assert set(convert._CLIENT_IN) == {f.name for f in pb.ClientMsg.DESCRIPTOR.oneofs_by_name["msg"].fields}
    assert set(convert._SERVER_IN) == {f.name for f in pb.ServerMsg.DESCRIPTOR.oneofs_by_name["msg"].fields}


@given(st.one_of(*CLIENT.values()))
def test_client_messages_round_trip(x: Any) -> None:
    assert decode_client(via_bytes(encode_client(x), pb.ClientMsg)) == x


@given(st.one_of(*SERVER.values()))
def test_server_messages_round_trip(x: Any) -> None:
    assert decode_server(via_bytes(encode_server(x), pb.ServerMsg)) == x


def test_a_larger_window_is_sent_as_the_maximum() -> None:
    hello = c.Hello(c.PROTOCOL_VERSION, "big", 5000, 5000, 8.0, 16.0)
    out = decode_client(via_bytes(encode_client(hello), pb.ClientMsg))
    assert isinstance(out, c.Hello) and (out.width, out.height) == (c.MAX_COLS, c.MAX_ROWS)


def test_unrepresentable_values_fail_to_encode() -> None:
    with pytest.raises(ProtocolError):
        encode_client(c.ClipboardText(-1, None))
    with pytest.raises(ProtocolError):
        encode_server(c.Exit("\ud800"))


# --- refusals ------------------------------------------------------------------------


def hello(**fields: Any) -> pb.ClientMsg:
    base: dict[str, Any] = {
        "protocol_version": c.PROTOCOL_VERSION, "width": 80, "height": 24, "cell_width": 8, "cell_height": 16, "scale": 1
    }
    return pb.ClientMsg(hello=pb.Hello(**{**base, **fields}))


def frame(**fields: Any) -> pb.ServerMsg:
    view = pb.ViewFrame(area=pb.Rect(), text=pb.Rect())
    base: dict[str, Any] = {
        "styles": [pb.Style(fg="#000000", bg="#ffffff")], "echo": view, "font": pb.Font(size=11),
        "initial_size": pb.Size(width=80, height=24),
    }
    return pb.ServerMsg(frame=pb.Frame(**{**base, **fields}))


@pytest.mark.security
@pytest.mark.parametrize(
    "msg",
    [
        pb.ClientMsg(),
        hello(width=c.MAX_COLS + 1),
        hello(height=2**32 - 1),
        hello(cell_width=float("nan")),
        hello(cell_height=0),
        hello(scale=float("inf")),
        hello(scale=-1),
        hello(embeds=[0]),
        hello(embeds=[99]),
        pb.ClientMsg(resize=pb.Resize(width=c.MAX_COLS + 1, height=1, cell_width=1, cell_height=1, scale=1)),
        pb.ClientMsg(key=pb.KeyEvent(key="x", modifiers=32)),
        pb.ClientMsg(key=pb.KeyEvent(key="x", modifiers=int(Mod.SHIFT))),
        pb.ClientMsg(key=pb.KeyEvent(key="\x1b")),
        pb.ClientMsg(key=pb.KeyEvent(key="")),
        pb.ClientMsg(key=pb.KeyEvent(key="x" * 33)),
        pb.ClientMsg(key=pb.KeyEvent(key="x", text="x" * 17)),
        pb.ClientMsg(key=pb.KeyEvent(key="x", text="\x1b")),
        pb.ClientMsg(text_input=pb.TextInput(text="")),
        pb.ClientMsg(text_input=pb.TextInput(text="a\nb")),
        pb.ClientMsg(text_input=pb.TextInput(text="x" * (c.MAX_TEXT_INPUT + 1))),
        pb.ClientMsg(mouse=pb.MouseEvent(kind=0)),
        pb.ClientMsg(mouse=pb.MouseEvent(kind=8)),
        pb.ClientMsg(embed_input=pb.EmbedInputReport(embed="e", view="v")),
        pb.ClientMsg(embed_input=pb.EmbedInputReport(pointer=pb.Pointer(kind=1, x=float("nan")))),
        pb.ClientMsg(browser_report=pb.BrowserReport(embed="e", view="v")),
        pb.ClientMsg(browser_ask=pb.BrowserAsk(kind=0)),
        hello(cwd="/home/u", visit=["f"] * (c.MAX_VISIT + 1)),
        hello(cwd="/home/u", visit=["x" * (c.MAX_PATH_BYTES + 1)]),
        hello(cwd="/home/u", visit=["a\0b"]),
        hello(cwd="/home/u\0", visit=[]),
        hello(cwd="relative", visit=["f"]),
        hello(cwd="", visit=["/abs/f"]),
        hello(cwd="/home/u", visit=[""]),
    ],
)
def test_the_core_refuses(msg: pb.ClientMsg) -> None:
    with pytest.raises(ProtocolError):
        decode_client(via_bytes(msg, pb.ClientMsg))


@pytest.mark.security
@pytest.mark.parametrize(
    "msg",
    [
        pb.ServerMsg(),
        frame(styles=[]),
        frame(styles=[pb.Style(fg="red", bg="#ffffff")]),
        frame(echo=None),
        frame(font=None),
        frame(font=pb.Font(size=float("nan"))),
        frame(echo=pb.ViewFrame(area=pb.Rect(), text=pb.Rect(), base=1)),
        frame(echo=pb.ViewFrame()),
        frame(echo=pb.ViewFrame(area=pb.Rect())),
        frame(echo=pb.ViewFrame(area=pb.Rect(), text=pb.Rect(), lines=[pb.Line(runs=[pb.Run(style=1)])])),
        frame(echo=pb.ViewFrame(area=pb.Rect(), text=pb.Rect(), outline=pb.Outline(style=1))),
        frame(backdrop=1),
        frame(bars=[pb.Bar(area=pb.Rect(), style=5)]),
        frame(cursor=pb.Cursor(shape=0)),
        frame(pass_through=pb.PassThrough(escape=[pb.KeyEvent(key="Bad Key")])),
        pb.ServerMsg(embed_open=pb.EmbedOpen(embed="e")),
        pb.ServerMsg(embed_open=pb.EmbedOpen(embed="e", image=pb.OpenImage())),
        pb.ServerMsg(browser_command=pb.BrowserCommand(action=6)),
        frame(initial_size=None),
        frame(initial_size=pb.Size(width=0, height=24)),
        frame(initial_size=pb.Size(width=80, height=c.MAX_ROWS + 1)),
    ],
)
def test_a_client_refuses(msg: pb.ServerMsg) -> None:
    with pytest.raises(ProtocolError):
        decode_server(via_bytes(msg, pb.ServerMsg))


def test_a_valid_frame_decodes() -> None:
    out = decode_server(via_bytes(frame(), pb.ServerMsg))
    assert isinstance(out, c.Frame) and out.initial_size == c.Size(80, 24)



# --- the Agent rpc ---------------------------------------------------------------------

agent_names = st.from_regex(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,31}", fullmatch=True)
specs = st.builds(
    a.ToolSpec,
    st.from_regex(r"[a-z][a-z0-9-]{0,10}", fullmatch=True),
    text,
    st.just({"type": "object", "properties": {"n": {"type": "integer"}}, "additionalProperties": False}),
    st.booleans(),
)
contents = st.one_of(
    st.builds(a.TextContent, text),
    st.builds(a.ImageContent, st.binary(max_size=16), st.sampled_from(sorted(a.IMAGE_TYPES))),
)
AGENT: list[st.SearchStrategy[Any]] = [
    st.builds(a.AgentHello, u32, agent_names, st.from_regex(r"[ -~]{0,8}", fullmatch=True)),
    st.builds(a.AgentHello, u32, agent_names, st.just(""), st.binary(min_size=a.TOKEN_BYTES, max_size=a.TOKEN_BYTES)),
    st.builds(convert.ToolCall, u64, text, text),
    st.builds(convert.CancelCall, u64),
]
REPLY: list[st.SearchStrategy[Any]] = [
    st.builds(convert.AgentWelcome, u32, text, st.lists(specs, max_size=2).map(tuple)),
    st.builds(convert.CallResult, u64, st.builds(a.ToolResult, st.lists(contents, max_size=2).map(tuple), st.booleans())),
    st.builds(a.ToolsChanged, st.lists(specs, max_size=2).map(tuple)),
    st.builds(c.Exit, text, st.booleans()),
]


@given(st.one_of(*AGENT))
def test_agent_messages_round_trip(x: Any) -> None:
    assert convert.decode_agent(via_bytes(convert.encode_agent(x), pb.AgentMsg)) == x


@given(st.one_of(*REPLY))
def test_agent_replies_round_trip(x: Any) -> None:
    assert convert.decode_reply(via_bytes(convert.encode_reply(x), pb.AgentReply)) == x


def test_the_first_frame_of_either_rpc_decodes_as_opening() -> None:
    agent = pb.AgentMsg(hello=pb.AgentHello(protocol_version=c.PROTOCOL_VERSION, name="bot"))
    assert isinstance(convert.decode_opening(via_bytes(agent, pb.Opening)), a.AgentHello)
    assert isinstance(convert.decode_opening(via_bytes(hello(), pb.Opening)), c.Hello)
    with pytest.raises(ProtocolError):
        convert.decode_opening(via_bytes(pb.ClientMsg(text_input=pb.TextInput(text="x")), pb.Opening))


def test_an_agent_hello_token_round_trips_as_an_opening_and_none_stays_none() -> None:
    token = bytes(range(a.TOKEN_BYTES))
    for sent in (token, None):
        hello = a.AgentHello(c.PROTOCOL_VERSION, "bot", token=sent)
        assert convert.decode_opening(via_bytes(convert.encode_agent(hello), pb.Opening)) == hello


@pytest.mark.security
def test_an_agent_hello_with_a_short_token_is_a_protocol_error() -> None:
    msg = pb.AgentMsg(hello=pb.AgentHello(protocol_version=c.PROTOCOL_VERSION, name="bot", token=b"short"))
    with pytest.raises(ProtocolError):
        convert.decode_agent(via_bytes(msg, pb.AgentMsg))


# --- the Visit rpc ---------------------------------------------------------------------

paths = st.text(min_size=1, max_size=8).filter(lambda p: "\0" not in p)
VISITS = st.builds(
    Visit, u32, st.just("/home/u"), st.lists(paths, min_size=1, max_size=3).map(tuple),
    st.none() | st.from_regex(r"[!-~]{1,8}", fullmatch=True), st.booleans(),
)
VISIT_REPLIES = st.one_of(
    st.builds(convert.Visited, st.none() | text.map(c.ClientId)), st.builds(c.VisitDone, st.booleans()),
    st.builds(c.Exit, text, st.booleans()),
)


@given(VISITS)
def test_a_visit_round_trips_as_the_first_frame(x: Visit) -> None:
    assert convert.decode_opening(via_bytes(convert.encode_visit(x), pb.Opening)) == x


@given(VISIT_REPLIES)
def test_visit_replies_round_trip(x: Any) -> None:
    assert convert.decode_visit_reply(via_bytes(convert.encode_visit_reply(x), pb.VisitReply)) == x


@pytest.mark.security
@pytest.mark.parametrize("fields", [
    {"cwd": "/u"},  # no files
    {"cwd": "relative", "files": ["a"]},
    {"cwd": "/u", "files": [""]},
    {"cwd": "/u", "files": ["a\0b"]},
    {"cwd": "/u", "files": ["a"] * (c.MAX_VISIT + 1)},
    {"cwd": "/u", "files": ["a"], "terminal": "has space"},
    {"cwd": "/u", "files": ["a"], "terminal": "\x1b[31m"},
    {"cwd": "/u", "files": ["a"], "terminal": "t" * 65},
])
def test_a_visit_breaking_its_limits_is_a_protocol_error(fields: dict[str, Any]) -> None:
    with pytest.raises(ProtocolError):
        convert.decode_opening(via_bytes(pb.Opening(visit=pb.Visit(protocol_version=1, **fields)), pb.Opening))


def test_hello_wait_needs_files() -> None:
    with pytest.raises(ProtocolError):
        decode_client(via_bytes(hello(wait=True), pb.ClientMsg))
    with pytest.raises(ValueError):
        c.Hello(c.PROTOCOL_VERSION, "t", 80, 24, 8.0, 16.0, wait=True)


def test_an_exit_reads_the_same_as_server_msg_and_agent_reply() -> None:
    exit = c.Exit("bye", error=True)
    assert convert.decode_reply(via_bytes(encode_server(exit), pb.AgentReply)) == exit


def spec(**fields: Any) -> pb.ToolSpec:
    return pb.ToolSpec(**{"name": "t", "input_schema_json": '{"type":"object","properties":{}}', **fields})


@pytest.mark.security
@pytest.mark.parametrize(
    "msg, cls",
    [
        (pb.AgentMsg(), pb.AgentMsg),
        (pb.AgentMsg(hello=pb.AgentHello(name="")), pb.AgentMsg),
        (pb.AgentMsg(hello=pb.AgentHello(name="a‮b")), pb.AgentMsg),
        (pb.AgentMsg(hello=pb.AgentHello(name="a", version="\x1b")), pb.AgentMsg),
        (pb.AgentReply(), pb.AgentReply),
        (pb.AgentReply(tools_changed=pb.ToolsChanged(tools=[spec(name="Bad")])), pb.AgentReply),
        (pb.AgentReply(tools_changed=pb.ToolsChanged(tools=[spec(input_schema_json="[]")])), pb.AgentReply),
        (pb.AgentReply(tools_changed=pb.ToolsChanged(tools=[spec(input_schema_json="{")])), pb.AgentReply),
        (pb.AgentReply(tools_changed=pb.ToolsChanged(tools=[spec(input_schema_json="[" * 100_000)])), pb.AgentReply),
        (pb.AgentReply(result=pb.ToolResult(content=[pb.Content()])), pb.AgentReply),
        (pb.AgentReply(result=pb.ToolResult(content=[pb.Content(image=pb.ImageData(media_type="text/html"))])),
         pb.AgentReply),
    ],
)
def test_agent_messages_are_refused(msg: Any, cls: type) -> None:
    decode = convert.decode_agent if cls is pb.AgentMsg else convert.decode_reply
    with pytest.raises(ProtocolError):
        decode(via_bytes(msg, cls))


@pytest.mark.parametrize("bad", ["NaN", '{"x": Infinity}', "[" * 100_000])
def test_parse_json_is_strict(bad: str) -> None:
    with pytest.raises(ValueError):
        convert.parse_json(bad)
