"""Conversion between the Client contract's dataclasses (ui/client.py) and
their protobuf form (proto/kelpye/v1/editor.proto).

This is a trust boundary, so every decoder checks what the dataclasses
can't express: enums must name a member (proto3 enums are open), modifier
bits must be in ``Mod``, sizes and font metrics must be finite and
positive, the window at most ``MAX_COLS`` by ``MAX_ROWS``, a Hello's
``cwd`` and ``visit`` within their limits, required
submessages present, and in a Frame every style index must be in the
style table and every colour ``#rrggbb``. A failed check raises
ProtocolError. Limits that are the core's to enforce (report sizes,
known Embeds and Views, revisions) stay in the core, so a Client gets the
same answer over the wire as in process.

Encoders raise ProtocolError when a value can't be represented, such as a
negative number in an unsigned field.

The Agent rpc's messages (ui/agent.py) are converted here too. A
ToolCall's ``args_json`` stays text: the server parses it, so arguments
that aren't a JSON object get an error result rather than ending the
connection. A ToolSpec's ``input_schema_json`` must be a JSON object that
``ToolSpec`` accepts.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any

from google.protobuf.message import Message

from kelpye.implementations.wire.framing import ProtocolError
from kelpye.interfaces.ui.client import (
    MAX_COLS,
    MAX_ROWS,
    AssetChunk,
    AssetError,
    AssetRef,
    AssetRequest,
    Bar,
    BrowserAnswer,
    BrowserAsk,
    BrowserAskKind,
    BrowserCommand,
    BrowserReport,
    ClientId,
    ClientInput,
    ClientReport,
    Clipboard,
    ClipboardRead,
    ClipboardText,
    CloseRequested,
    Cursor,
    CursorShape,
    EmbedCapture,
    EmbedCaptured,
    EmbedClose,
    EmbedGone,
    EmbedInputReport,
    EmbedLink,
    EmbedMessage,
    EmbedOpen,
    EmbedPlacement,
    EmbedPost,
    EmbedReady,
    Exit,
    Font,
    Frame,
    Hello,
    Line,
    Mouse,
    MouseKind,
    OpenBrowser,
    OpenImage,
    OpenPage,
    OpenScreencast,
    Outline,
    PassThrough,
    Rect,
    Resize,
    ResolvedStyle,
    Run,
    ScreencastFrame,
    ServerOutput,
    Size,
    TextInput,
    TunnelAck,
    TunnelClosed,
    TunnelConnected,
    TunnelData,
    TunnelId,
    TunnelListen,
    TunnelListening,
    TunnelStop,
    ViewFrame,
    VisitDone,
    WindowFocus,
)
from kelpye.interfaces.ui.visit import Visit
from kelpye.interfaces.ui.agent import (
    AgentHello,
    Content,
    ImageContent,
    Json,
    TextContent,
    ToolResult,
    ToolsChanged,
    ToolSpec,
)
from kelpye.interfaces.ui.embed import (
    BrowserAction,
    BrowserState,
    EmbedId,
    EmbedKind,
    Pointer,
    PointerKind,
)
from kelpye.interfaces.ui.keymap import Key, KeyChord, Mod
from kelpye.interfaces.ui.style import UnderlineStyle
from kelpye.interfaces.ui.view import ViewId
from kelpye.v1 import editor_pb2 as pb

MAX_METRIC = 10_000.0
"""The largest Cell size in logical pixels, display scale or font size."""


@dataclass(frozen=True, slots=True)
class Welcome:
    """The core's answer to an accepted Hello. Exists only on the wire."""

    protocol_version: int
    client_id: ClientId


@dataclass(frozen=True, slots=True)
class AgentWelcome:
    """The core's answer to an approved AgentHello. Exists only on the wire."""

    protocol_version: int
    label: str
    tools: tuple[ToolSpec, ...]


@dataclass(frozen=True, slots=True)
class ToolCall:
    request: int
    tool: str
    args_json: str


@dataclass(frozen=True, slots=True)
class CancelCall:
    request: int


@dataclass(frozen=True, slots=True)
class CallResult:
    """A ToolResult with the request it answers."""

    request: int
    result: ToolResult


type AgentMsg = AgentHello | ToolCall | CancelCall
type AgentReply = AgentWelcome | CallResult | ToolsChanged | Exit


# --- checked values ------------------------------------------------------------------


def _check(ok: bool, what: str) -> None:
    if not ok:
        raise ProtocolError(what)


def _enum[E: Enum](pb_enum: Any, py_enum: type[E]) -> tuple[dict[int, E], dict[E, Any]]:
    """Map a proto enum to a Python one by name (``MOUSE_KIND_PRESS`` is
    ``MouseKind.PRESS``). Both must list the same members.
    """
    values = pb_enum.DESCRIPTOR.values
    prefix = values[0].name.removesuffix("UNSPECIFIED")
    to_py = {v.number: py_enum[v.name.removeprefix(prefix)] for v in values[1:]}
    if set(to_py.values()) != set(py_enum):
        raise RuntimeError(f"{pb_enum.DESCRIPTOR.name} and {py_enum.__name__} differ")
    return to_py, {member: n for n, member in to_py.items()}


_MOUSE = _enum(pb.MouseKind, MouseKind)
_EMBED_KIND = _enum(pb.EmbedKind, EmbedKind)
_POINTER = _enum(pb.PointerKind, PointerKind)
_ASK = _enum(pb.BrowserAskKind, BrowserAskKind)
_ACTION = _enum(pb.BrowserAction, BrowserAction)
_SHAPE = _enum(pb.CursorShape, CursorShape)
_UNDERLINE = _enum(pb.UnderlineStyle, UnderlineStyle)

_ALL_MODS = int(Mod.SHIFT | Mod.CTRL | Mod.META | Mod.SUPER | Mod.HYPER)
_COLOUR = re.compile(r"#[0-9a-fA-F]{6}")


def _member[E: Enum](table: tuple[dict[int, E], dict[E, Any]], value: int, what: str) -> E:
    member = table[0].get(value)
    if member is None:
        raise ProtocolError(f"{what} {value} isn't one of its values")
    return member


def _mods(value: int) -> Mod:
    _check(value & ~_ALL_MODS == 0, "modifier bits outside Mod")
    return Mod(value)


def _finite(value: float, what: str) -> float:
    _check(math.isfinite(value), f"{what} isn't finite")
    return value


def _metric(value: float, what: str) -> float:
    _check(math.isfinite(value) and 0 < value <= MAX_METRIC, f"{what} is out of range")
    return value


def _window(width: int, height: int) -> tuple[int, int]:
    _check(width <= MAX_COLS and height <= MAX_ROWS, "window larger than MAX_COLS by MAX_ROWS")
    return width, height


def _has(msg: Message, field: str) -> Any:
    """A required submessage."""
    _check(msg.HasField(field), f"{type(msg).__name__}.{field} is missing")
    return getattr(msg, field)


def _opt(msg: Message, field: str) -> Any:
    return getattr(msg, field) if msg.HasField(field) else None


def _build[T](make: Callable[..., T], *args: Any) -> T:
    """Construct a dataclass whose own checks raise ValueError. The error
    names only the type: its message could quote what was sent.
    """
    try:
        return make(*args)
    except ValueError:
        raise ProtocolError(f"invalid {getattr(make, '__name__', 'value')}") from None


def _encoded(x: Any, make: Callable[[], Message]) -> Message:
    try:
        return make()
    except (ValueError, TypeError, KeyError) as e:  # out of range, wrong type, unencodable text
        raise ProtocolError(f"can't encode a {type(x).__name__}: {type(e).__name__}") from None


# --- shared parts --------------------------------------------------------------------


def _key_in(m: pb.KeyEvent) -> Key:
    chord = _build(KeyChord, m.key, _mods(m.modifiers))
    return _build(Key, chord, m.text if m.HasField("text") else None)


def _key_out(k: Key) -> pb.KeyEvent:
    return pb.KeyEvent(key=k.chord.key, modifiers=int(k.chord.mods), text=k.text)


def _chord_out(c: KeyChord) -> pb.KeyEvent:
    return pb.KeyEvent(key=c.key, modifiers=int(c.mods))


def _tunnel_data_in(m: pb.TunnelData) -> TunnelData:
    return TunnelData(TunnelId(m.tunnel), m.conn, m.data)


def _tunnel_closed_in(m: pb.TunnelClosed) -> TunnelClosed:
    return TunnelClosed(TunnelId(m.tunnel), m.conn, m.reset)


def _tunnel_ack_in(m: pb.TunnelAck) -> TunnelAck:
    return TunnelAck(TunnelId(m.tunnel), m.conn, m.bytes)


# --- client → core -------------------------------------------------------------------


def _hello_in(m: pb.Hello) -> Hello:
    width, height = _window(m.width, m.height)
    return _build(
        Hello,
        m.protocol_version,
        m.client_name,
        width,
        height,
        _metric(m.cell_width, "cell_width"),
        _metric(m.cell_height, "cell_height"),
        _metric(m.scale, "scale"),
        _opt(m, "dark"),
        frozenset(_member(_EMBED_KIND, k, "EmbedKind") for k in m.embeds),
        m.cwd,
        tuple(m.visit),
        m.wait,
    )


def _resize_in(m: pb.Resize) -> Resize:
    width, height = _window(m.width, m.height)
    return Resize(
        width,
        height,
        _metric(m.cell_width, "cell_width"),
        _metric(m.cell_height, "cell_height"),
        _metric(m.scale, "scale"),
        _opt(m, "dark"),
    )


def _mouse_in(m: pb.MouseEvent) -> Mouse:
    return Mouse(_member(_MOUSE, m.kind, "MouseKind"), m.row, m.col, m.button, _mods(m.modifiers),
                 min(max(m.clicks, 1), 3))


def _pointer_in(m: pb.Pointer) -> Pointer:
    return Pointer(
        _member(_POINTER, m.kind, "PointerKind"),
        _finite(m.x, "x"),
        _finite(m.y, "y"),
        m.button,
        _mods(m.modifiers),
        _finite(m.dx, "dx"),
        _finite(m.dy, "dy"),
    )


def _embed_input_in(m: pb.EmbedInputReport) -> EmbedInputReport:
    kind = m.WhichOneof("input")
    if kind == "key":
        value: Key | str | Pointer = _key_in(m.key)
    elif kind == "text":
        value = m.text
    elif kind == "pointer":
        value = _pointer_in(m.pointer)
    else:
        raise ProtocolError("EmbedInputReport.input is missing")
    return EmbedInputReport(EmbedId(m.embed), ViewId(m.view), value)


def _browser_report_in(m: pb.BrowserReport) -> BrowserReport:
    s = _has(m, "state")
    state = BrowserState(s.url, s.title, s.secure, s.loading, s.can_go_back, s.can_go_forward)
    return BrowserReport(EmbedId(m.embed), ViewId(m.view), state)


_CLIENT_IN: dict[str, Callable[[Any], Hello | ClientInput | ClientReport]] = {
    "hello": _hello_in,
    "key": _key_in,
    "resize": _resize_in,
    "mouse": _mouse_in,
    "text_input": lambda m: _build(TextInput, m.text),
    "window_focus": lambda m: WindowFocus(m.focused),
    "close_requested": lambda m: CloseRequested(),
    "clipboard_text": lambda m: ClipboardText(m.request, _opt(m, "text")),
    "asset_request": lambda m: AssetRequest(m.sha256),
    "embed_ready": lambda m: EmbedReady(EmbedId(m.embed), ViewId(m.view), m.revision),
    "embed_gone": lambda m: EmbedGone(EmbedId(m.embed), ViewId(m.view), m.reason),
    "embed_message": lambda m: EmbedMessage(EmbedId(m.embed), ViewId(m.view), m.json),
    "embed_link": lambda m: EmbedLink(EmbedId(m.embed), ViewId(m.view), m.url),
    "embed_input": _embed_input_in,
    "browser_report": _browser_report_in,
    "browser_ask": lambda m: BrowserAsk(
        m.request, EmbedId(m.embed), ViewId(m.view), _member(_ASK, m.kind, "BrowserAskKind"), m.origin, m.detail
    ),
    "tunnel_listening": lambda m: TunnelListening(TunnelId(m.tunnel), _opt(m, "port")),
    "tunnel_connected": lambda m: TunnelConnected(TunnelId(m.tunnel), m.conn),
    "tunnel_data": _tunnel_data_in,
    "tunnel_closed": _tunnel_closed_in,
    "tunnel_ack": _tunnel_ack_in,
    "embed_captured": lambda m: EmbedCaptured(m.request, _opt(m, "text"), _opt(m, "image"), m.media_type),
}


def decode_client(msg: pb.ClientMsg) -> Hello | ClientInput | ClientReport:
    kind = msg.WhichOneof("msg")
    if kind is None:
        raise ProtocolError("empty or unknown ClientMsg")
    return _CLIENT_IN[kind](getattr(msg, kind))


def _pointer_out(p: Pointer) -> pb.Pointer:
    return pb.Pointer(
        kind=_POINTER[1][p.kind], x=p.x, y=p.y, button=p.button, modifiers=int(p.mods), dx=p.dx, dy=p.dy
    )


def _embed_input_out(r: EmbedInputReport) -> pb.EmbedInputReport:
    out = pb.EmbedInputReport(embed=r.embed, view=r.view)
    if isinstance(r.input, Key):
        out.key.CopyFrom(_key_out(r.input))
    elif isinstance(r.input, str):
        out.text = r.input
    else:
        out.pointer.CopyFrom(_pointer_out(r.input))
    return out


def _client_out(x: Hello | ClientInput | ClientReport) -> pb.ClientMsg:
    match x:
        case Hello():
            return pb.ClientMsg(hello=pb.Hello(
                protocol_version=x.protocol_version,
                client_name=x.client_name,
                width=min(x.width, MAX_COLS),  # the core lays out no more (MAX_COLS)
                height=min(x.height, MAX_ROWS),
                cell_width=x.cell_width,
                cell_height=x.cell_height,
                scale=x.scale,
                dark=x.dark,
                embeds=sorted(_EMBED_KIND[1][k] for k in x.embeds),
                cwd=x.cwd,
                visit=x.visit,
                wait=x.wait,
            ))
        case Key():
            return pb.ClientMsg(key=_key_out(x))
        case Resize():
            return pb.ClientMsg(resize=pb.Resize(
                width=min(x.width, MAX_COLS), height=min(x.height, MAX_ROWS),
                cell_width=x.cell_width, cell_height=x.cell_height, scale=x.scale, dark=x.dark,
            ))
        case Mouse():
            return pb.ClientMsg(mouse=pb.MouseEvent(
                kind=_MOUSE[1][x.kind], row=x.row, col=x.col, button=x.button, modifiers=int(x.mods),
                clicks=x.clicks,
            ))
        case TextInput():
            return pb.ClientMsg(text_input=pb.TextInput(text=x.text))
        case WindowFocus():
            return pb.ClientMsg(window_focus=pb.WindowFocus(focused=x.focused))
        case CloseRequested():
            return pb.ClientMsg(close_requested=pb.CloseRequested())
        case ClipboardText():
            return pb.ClientMsg(clipboard_text=pb.ClipboardText(request=x.request, text=x.text))
        case AssetRequest():
            return pb.ClientMsg(asset_request=pb.AssetRequest(sha256=x.sha256))
        case EmbedReady():
            return pb.ClientMsg(embed_ready=pb.EmbedReady(embed=x.embed, view=x.view, revision=x.revision))
        case EmbedGone():
            return pb.ClientMsg(embed_gone=pb.EmbedGone(embed=x.embed, view=x.view, reason=x.reason))
        case EmbedMessage():
            return pb.ClientMsg(embed_message=pb.EmbedMessage(embed=x.embed, view=x.view, json=x.json))
        case EmbedLink():
            return pb.ClientMsg(embed_link=pb.EmbedLink(embed=x.embed, view=x.view, url=x.url))
        case EmbedInputReport():
            return pb.ClientMsg(embed_input=_embed_input_out(x))
        case BrowserReport():
            s = x.state
            state = pb.BrowserState(
                url=s.url, title=s.title, secure=s.secure, loading=s.loading,
                can_go_back=s.can_go_back, can_go_forward=s.can_go_forward,
            )
            return pb.ClientMsg(browser_report=pb.BrowserReport(embed=x.embed, view=x.view, state=state))
        case BrowserAsk():
            return pb.ClientMsg(browser_ask=pb.BrowserAsk(
                request=x.request, embed=x.embed, view=x.view, kind=_ASK[1][x.kind], origin=x.origin, detail=x.detail
            ))
        case TunnelListening():
            return pb.ClientMsg(tunnel_listening=pb.TunnelListening(tunnel=x.tunnel, port=x.port))
        case TunnelConnected():
            return pb.ClientMsg(tunnel_connected=pb.TunnelConnected(tunnel=x.tunnel, conn=x.conn))
        case TunnelData():
            return pb.ClientMsg(tunnel_data=pb.TunnelData(tunnel=x.tunnel, conn=x.conn, data=x.data))
        case TunnelClosed():
            return pb.ClientMsg(tunnel_closed=pb.TunnelClosed(tunnel=x.tunnel, conn=x.conn, reset=x.reset))
        case TunnelAck():
            return pb.ClientMsg(tunnel_ack=pb.TunnelAck(tunnel=x.tunnel, conn=x.conn, bytes=x.bytes))
        case EmbedCaptured():
            return pb.ClientMsg(embed_captured=pb.EmbedCaptured(
                request=x.request, text=x.text, image=x.image, media_type=x.media_type
            ))
    raise ProtocolError(f"not a client message: {type(x).__name__}")


def encode_client(x: Hello | ClientInput | ClientReport) -> pb.ClientMsg:
    return _encoded(x, lambda: _client_out(x))  # type: ignore[return-value]


# --- core → client -------------------------------------------------------------------


def _rect_in(m: pb.Rect) -> Rect:
    return Rect(m.top, m.left, m.width, m.height)


def _rect_out(r: Rect) -> pb.Rect:
    return pb.Rect(top=r.top, left=r.left, width=r.width, height=r.height)


class _FrameReader:
    """Decodes one Frame, checking style indices against its table."""

    def __init__(self, m: pb.Frame) -> None:
        self.styles = tuple(self._style(s) for s in m.styles)

    @staticmethod
    def _style(s: pb.Style) -> ResolvedStyle:
        _check(bool(_COLOUR.fullmatch(s.fg) and _COLOUR.fullmatch(s.bg)), "colour isn't #rrggbb")
        _check(not s.underline_color or bool(_COLOUR.fullmatch(s.underline_color)), "colour isn't #rrggbb")
        underline = (UnderlineStyle.STRAIGHT if s.underline_style == pb.UNDERLINE_STYLE_UNSPECIFIED
                     else _member(_UNDERLINE, s.underline_style, "UnderlineStyle"))
        return ResolvedStyle(s.fg, s.bg, s.bold, s.italic, s.underline, underline, s.underline_color or None)

    def style(self, index: int) -> int:
        _check(index < len(self.styles), "style index outside the Frame's table")
        return index

    def runs(self, runs: Iterable[pb.Run]) -> tuple[Run, ...]:
        return tuple(Run(r.text, self.style(r.style)) for r in runs)

    def view(self, m: pb.ViewFrame) -> ViewFrame:
        outline = _opt(m, "outline")
        return ViewFrame(
            view=ViewId(m.view),
            area=_rect_in(_has(m, "area")),
            base=self.style(m.base),
            lines=tuple(Line(ln.row, ln.number, self.runs(ln.runs), self.runs(ln.gutter)) for ln in m.lines),
            gutter_width=m.gutter_width,
            mode_line=self.runs(m.mode_line.runs) if m.HasField("mode_line") else None,
            embeds=tuple(
                EmbedPlacement(EmbedId(p.embed), _rect_in(_has(p, "area")), _rect_in(_has(p, "clip")))
                for p in m.embeds
            ),
            text=_rect_in(_has(m, "text")),
            outline=None if outline is None else Outline(outline.width, outline.radius, self.style(outline.style)),
        )

    def bar(self, m: pb.Bar) -> Bar:
        return Bar(_rect_in(_has(m, "area")), self.style(m.style), self.runs(m.runs))


def _frame_in(m: pb.Frame) -> Frame:
    r = _FrameReader(m)
    _check(bool(r.styles), "a Frame needs a default style")
    font = _has(m, "font")
    cursor = _opt(m, "cursor")
    pt = _opt(m, "pass_through")
    size = _has(m, "initial_size")
    return Frame(
        frame_id=m.frame_id,
        last_input_seq=m.last_input_seq,
        styles=r.styles,
        views=tuple(r.view(v) for v in m.views),
        echo=r.view(_has(m, "echo")),
        active=ViewId(m.active),
        font=Font(font.family, _metric(font.size, "font size")),
        bars=tuple(r.bar(b) for b in m.bars),
        floats=tuple(r.view(v) for v in m.floats),
        cursor=None if cursor is None else Cursor(cursor.row, cursor.col, _member(_SHAPE, cursor.shape, "CursorShape")),
        pass_through=None if pt is None else PassThrough(
            EmbedId(pt.embed), ViewId(pt.view), tuple(_build(KeyChord, k.key, _mods(k.modifiers)) for k in pt.escape)
        ),
        initial_size=_build(Size, size.width, size.height),
        backdrop=r.style(m.backdrop),
    )


def _asset_ref_in(m: pb.AssetRef) -> AssetRef:
    return AssetRef(m.path, m.sha256, m.size, m.media_type)


def _embed_open_in(m: pb.EmbedOpen) -> EmbedOpen:
    kind = m.WhichOneof("content")
    if kind == "image":
        content: OpenImage | OpenPage | OpenBrowser | OpenScreencast = OpenImage(_asset_ref_in(_has(m.image, "image")))
    elif kind == "page":
        content = OpenPage(m.page.entry, tuple(_asset_ref_in(a) for a in m.page.assets), m.page.scripts)
    elif kind == "browser":
        content = OpenBrowser(m.browser.url)
    elif kind == "screencast":
        content = OpenScreencast()
    else:
        raise ProtocolError("EmbedOpen.content is missing")
    return EmbedOpen(EmbedId(m.embed), m.revision, m.alt, content, _opt(m, "label"))


_SERVER_IN: dict[str, Callable[[Any], ServerOutput | Welcome]] = {
    "welcome": lambda m: Welcome(m.protocol_version, ClientId(m.client_id)),
    "frame": _frame_in,
    "clipboard": lambda m: Clipboard(m.text),
    "exit": lambda m: Exit(m.reason, m.error),
    "clipboard_read": lambda m: ClipboardRead(m.request),
    "embed_open": _embed_open_in,
    "embed_close": lambda m: EmbedClose(EmbedId(m.embed), _opt(m, "view")),
    "asset_chunk": lambda m: AssetChunk(m.sha256, m.data),
    "asset_error": lambda m: AssetError(m.sha256, m.reason),
    "embed_post": lambda m: EmbedPost(EmbedId(m.embed), ViewId(m.view), m.json),
    "screencast_frame": lambda m: ScreencastFrame(EmbedId(m.embed), m.data, m.media_type),
    "browser_command": lambda m: BrowserCommand(
        EmbedId(m.embed), ViewId(m.view), _member(_ACTION, m.action, "BrowserAction"), m.url
    ),
    "browser_answer": lambda m: BrowserAnswer(m.request, m.allow),
    "tunnel_listen": lambda m: TunnelListen(TunnelId(m.tunnel)),
    "tunnel_data": _tunnel_data_in,
    "tunnel_closed": _tunnel_closed_in,
    "tunnel_ack": _tunnel_ack_in,
    "tunnel_stop": lambda m: TunnelStop(TunnelId(m.tunnel)),
    "embed_capture": lambda m: EmbedCapture(m.request, EmbedId(m.embed), ViewId(m.view)),
    "visit_done": lambda m: VisitDone(m.ok),
}


def decode_server(msg: pb.ServerMsg) -> ServerOutput | Welcome:
    kind = msg.WhichOneof("msg")
    if kind is None:
        raise ProtocolError("empty or unknown ServerMsg")
    return _SERVER_IN[kind](getattr(msg, kind))


def _runs_out(runs: Iterable[Run]) -> list[pb.Run]:
    return [pb.Run(text=r.text, style=r.style) for r in runs]


def _view_out(v: ViewFrame) -> pb.ViewFrame:
    o = v.outline
    return pb.ViewFrame(
        view=v.view,
        area=_rect_out(v.area),
        base=v.base,
        lines=[pb.Line(row=ln.row, number=ln.number, runs=_runs_out(ln.runs), gutter=_runs_out(ln.gutter))
               for ln in v.lines],
        gutter_width=v.gutter_width,
        mode_line=None if v.mode_line is None else pb.ModeLine(runs=_runs_out(v.mode_line)),
        embeds=[pb.EmbedPlacement(embed=p.embed, area=_rect_out(p.area), clip=_rect_out(p.clip)) for p in v.embeds],
        text=_rect_out(v.text),
        outline=None if o is None else pb.Outline(width=o.width, radius=o.radius, style=o.style),
    )


def _frame_out(f: Frame) -> pb.Frame:
    c, pt = f.cursor, f.pass_through
    return pb.Frame(
        frame_id=f.frame_id,
        last_input_seq=f.last_input_seq,
        styles=[pb.Style(fg=s.fg, bg=s.bg, bold=s.bold, italic=s.italic, underline=s.underline,
                         underline_style=_UNDERLINE[1][s.underline_style], underline_color=s.underline_color or "")
                for s in f.styles],
        views=[_view_out(v) for v in f.views],
        echo=_view_out(f.echo),
        active=f.active,
        bars=[pb.Bar(area=_rect_out(b.area), style=b.style, runs=_runs_out(b.runs)) for b in f.bars],
        floats=[_view_out(v) for v in f.floats],
        cursor=None if c is None else pb.Cursor(row=c.row, col=c.col, shape=_SHAPE[1][c.shape]),
        font=pb.Font(family=f.font.family, size=f.font.size),
        pass_through=None if pt is None else pb.PassThrough(
            embed=pt.embed, view=pt.view, escape=[_chord_out(k) for k in pt.escape]
        ),
        initial_size=pb.Size(width=f.initial_size.width, height=f.initial_size.height),
        backdrop=f.backdrop,
    )


def _asset_ref_out(a: AssetRef) -> pb.AssetRef:
    return pb.AssetRef(path=a.path, sha256=a.sha256, size=a.size, media_type=a.media_type)


def _embed_open_out(e: EmbedOpen) -> pb.EmbedOpen:
    out = pb.EmbedOpen(embed=e.embed, revision=e.revision, alt=e.alt, label=e.label)
    match e.content:
        case OpenImage():
            out.image.image.CopyFrom(_asset_ref_out(e.content.image))
        case OpenPage():
            out.page.CopyFrom(pb.OpenPage(
                entry=e.content.entry, assets=[_asset_ref_out(a) for a in e.content.assets], scripts=e.content.scripts
            ))
        case OpenBrowser():
            out.browser.url = e.content.url
        case OpenScreencast():
            out.screencast.SetInParent()
    return out


def _server_out(x: ServerOutput | Welcome) -> pb.ServerMsg:
    match x:
        case Welcome():
            return pb.ServerMsg(welcome=pb.Welcome(protocol_version=x.protocol_version, client_id=x.client_id))
        case Frame():
            return pb.ServerMsg(frame=_frame_out(x))
        case Clipboard():
            return pb.ServerMsg(clipboard=pb.Clipboard(text=x.text))
        case Exit():
            return pb.ServerMsg(exit=pb.Exit(reason=x.reason, error=x.error))
        case ClipboardRead():
            return pb.ServerMsg(clipboard_read=pb.ClipboardRead(request=x.request))
        case EmbedOpen():
            return pb.ServerMsg(embed_open=_embed_open_out(x))
        case EmbedClose():
            return pb.ServerMsg(embed_close=pb.EmbedClose(embed=x.embed, view=x.view))
        case AssetChunk():
            return pb.ServerMsg(asset_chunk=pb.AssetChunk(sha256=x.sha256, data=x.data))
        case AssetError():
            return pb.ServerMsg(asset_error=pb.AssetError(sha256=x.sha256, reason=x.reason))
        case EmbedPost():
            return pb.ServerMsg(embed_post=pb.EmbedPost(embed=x.embed, view=x.view, json=x.json))
        case ScreencastFrame():
            return pb.ServerMsg(screencast_frame=pb.ScreencastFrame(embed=x.embed, data=x.data, media_type=x.media_type))
        case BrowserCommand():
            return pb.ServerMsg(browser_command=pb.BrowserCommand(
                embed=x.embed, view=x.view, action=_ACTION[1][x.action], url=x.url
            ))
        case BrowserAnswer():
            return pb.ServerMsg(browser_answer=pb.BrowserAnswer(request=x.request, allow=x.allow))
        case TunnelListen():
            return pb.ServerMsg(tunnel_listen=pb.TunnelListen(tunnel=x.tunnel))
        case TunnelData():
            return pb.ServerMsg(tunnel_data=pb.TunnelData(tunnel=x.tunnel, conn=x.conn, data=x.data))
        case TunnelClosed():
            return pb.ServerMsg(tunnel_closed=pb.TunnelClosed(tunnel=x.tunnel, conn=x.conn, reset=x.reset))
        case TunnelAck():
            return pb.ServerMsg(tunnel_ack=pb.TunnelAck(tunnel=x.tunnel, conn=x.conn, bytes=x.bytes))
        case TunnelStop():
            return pb.ServerMsg(tunnel_stop=pb.TunnelStop(tunnel=x.tunnel))
        case EmbedCapture():
            return pb.ServerMsg(embed_capture=pb.EmbedCapture(request=x.request, embed=x.embed, view=x.view))
        case VisitDone():
            return pb.ServerMsg(visit_done=pb.VisitDone(ok=x.ok))
    raise ProtocolError(f"not a core message: {type(x).__name__}")


def encode_server(x: ServerOutput | Welcome) -> pb.ServerMsg:
    return _encoded(x, lambda: _server_out(x))  # type: ignore[return-value]


# --- the Agent rpc -------------------------------------------------------------------


def parse_json(text: str) -> Json:
    """Strict JSON (no NaN or infinities). Raises ValueError for anything
    else, including nesting too deep for the parser.
    """

    def refuse(name: str) -> Json:
        raise ValueError(f"{name} isn't JSON")

    try:
        return json.loads(text, parse_constant=refuse)
    except RecursionError:
        raise ValueError("JSON nested too deeply") from None


def dump_json(value: object) -> str:
    """Compact JSON; raises ValueError or TypeError for what JSON can't hold."""

    def plain(x: object) -> object:
        if isinstance(x, Mapping):
            return dict(x)
        raise TypeError(f"{type(x).__name__} isn't JSON")

    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"), default=plain)


def _agent_hello_in(m: pb.AgentHello) -> AgentHello:
    return _build(AgentHello, m.protocol_version, m.name, m.version, m.token or None)


def decode_opening(msg: pb.Opening) -> Hello | AgentHello | Visit:
    """A connection's first message (proto ``Opening``)."""
    kind = msg.WhichOneof("first")
    if kind == "hello":
        return _hello_in(msg.hello)
    if kind == "agent_hello":
        return _agent_hello_in(msg.agent_hello)
    if kind == "visit":
        v = msg.visit
        return _build(Visit, v.protocol_version, v.cwd, tuple(v.files), _opt(v, "terminal"), v.wait)
    raise ProtocolError("expected Hello")  # or AgentHello or Visit; Clients are told what they expect


def encode_visit(x: Visit) -> pb.Opening:
    return _encoded(x, lambda: pb.Opening(visit=pb.Visit(  # type: ignore[return-value]
        protocol_version=x.protocol_version, cwd=x.cwd, files=x.files, terminal=x.terminal, wait=x.wait)))


# --- the Visit rpc -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Visited:
    """The core's answer to a Visit. Exists only on the wire."""

    client: ClientId | None


type VisitReply = Visited | VisitDone | Exit


def decode_visit_reply(msg: pb.VisitReply) -> VisitReply:
    kind = msg.WhichOneof("msg")
    if kind == "visited":
        return Visited(ClientId(msg.visited.client) if msg.visited.HasField("client") else None)
    if kind == "done":
        return VisitDone(msg.done.ok)
    if kind == "exit":
        return Exit(msg.exit.reason, msg.exit.error)
    raise ProtocolError("empty or unknown VisitReply")


def _visit_reply_out(x: VisitReply) -> pb.VisitReply:
    match x:
        case Visited():
            return pb.VisitReply(visited=pb.Visited(client=x.client))
        case VisitDone():
            return pb.VisitReply(done=pb.VisitDone(ok=x.ok))
        case Exit():
            return pb.VisitReply(exit=pb.Exit(reason=x.reason, error=x.error))
    raise ProtocolError(f"not a Visit reply: {type(x).__name__}")


def encode_visit_reply(x: VisitReply) -> pb.VisitReply:
    return _encoded(x, lambda: _visit_reply_out(x))  # type: ignore[return-value]


def decode_agent(msg: pb.AgentMsg) -> AgentMsg:
    kind = msg.WhichOneof("msg")
    if kind == "hello":
        return _agent_hello_in(msg.hello)
    if kind == "call":
        return ToolCall(msg.call.request, msg.call.tool, msg.call.args_json)
    if kind == "cancel":
        return CancelCall(msg.cancel.request)
    raise ProtocolError("empty or unknown AgentMsg")


def _agent_out(x: AgentMsg) -> pb.AgentMsg:
    match x:
        case AgentHello():
            return pb.AgentMsg(hello=pb.AgentHello(protocol_version=x.protocol_version, name=x.name, version=x.version,
                                                   token=x.token or b""))
        case ToolCall():
            return pb.AgentMsg(call=pb.ToolCall(request=x.request, tool=x.tool, args_json=x.args_json))
        case CancelCall():
            return pb.AgentMsg(cancel=pb.CancelCall(request=x.request))
    raise ProtocolError(f"not an agent message: {type(x).__name__}")


def encode_agent(x: AgentMsg) -> pb.AgentMsg:
    return _encoded(x, lambda: _agent_out(x))  # type: ignore[return-value]


def _spec_in(m: pb.ToolSpec) -> ToolSpec:
    try:
        schema = parse_json(m.input_schema_json)
    except ValueError:
        raise ProtocolError("a ToolSpec's input_schema_json isn't JSON") from None
    _check(isinstance(schema, dict), "a ToolSpec's input_schema_json isn't a JSON object")
    return _build(ToolSpec, m.name, m.description, schema, m.read_only)


def _spec_out(s: ToolSpec) -> pb.ToolSpec:
    return pb.ToolSpec(
        name=s.name, description=s.description, input_schema_json=dump_json(s.input_schema), read_only=s.read_only
    )


def _content_in(m: pb.Content) -> Content:
    kind = m.WhichOneof("content")
    if kind == "text":
        return TextContent(m.text)
    if kind == "image":
        return _build(ImageContent, m.image.data, m.image.media_type)
    raise ProtocolError("Content.content is missing")


def _content_out(c: Content) -> pb.Content:
    if isinstance(c, TextContent):
        return pb.Content(text=c.text)
    return pb.Content(image=pb.ImageData(data=c.data, media_type=c.media_type))


def decode_reply(msg: pb.AgentReply) -> AgentReply:
    kind = msg.WhichOneof("msg")
    if kind == "welcome":
        w = msg.welcome
        return AgentWelcome(w.protocol_version, w.label, tuple(_spec_in(s) for s in w.tools))
    if kind == "result":
        r = msg.result
        return CallResult(r.request, ToolResult(tuple(_content_in(c) for c in r.content), r.is_error))
    if kind == "tools_changed":
        return ToolsChanged(tuple(_spec_in(s) for s in msg.tools_changed.tools))
    if kind == "exit":
        return Exit(msg.exit.reason, msg.exit.error)
    raise ProtocolError("empty or unknown AgentReply")


def _reply_out(x: AgentReply) -> pb.AgentReply:
    match x:
        case AgentWelcome():
            return pb.AgentReply(welcome=pb.AgentWelcome(
                protocol_version=x.protocol_version, label=x.label, tools=[_spec_out(s) for s in x.tools]
            ))
        case CallResult():
            return pb.AgentReply(result=pb.ToolResult(
                request=x.request, content=[_content_out(c) for c in x.result.content], is_error=x.result.is_error
            ))
        case ToolsChanged():
            return pb.AgentReply(tools_changed=pb.ToolsChanged(tools=[_spec_out(s) for s in x.tools]))
        case Exit():
            return pb.AgentReply(exit=pb.Exit(reason=x.reason, error=x.error))
    raise ProtocolError(f"not an agent reply: {type(x).__name__}")


def encode_reply(x: AgentReply) -> pb.AgentReply:
    return _encoded(x, lambda: _reply_out(x))  # type: ignore[return-value]
