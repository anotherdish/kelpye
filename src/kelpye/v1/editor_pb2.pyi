from google.protobuf.internal import containers as _containers
from google.protobuf.internal import enum_type_wrapper as _enum_type_wrapper
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class EmbedKind(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    EMBED_KIND_UNSPECIFIED: _ClassVar[EmbedKind]
    EMBED_KIND_IMAGE: _ClassVar[EmbedKind]
    EMBED_KIND_PAGE: _ClassVar[EmbedKind]
    EMBED_KIND_BROWSER: _ClassVar[EmbedKind]
    EMBED_KIND_SCREENCAST: _ClassVar[EmbedKind]
    EMBED_KIND_TERMINAL: _ClassVar[EmbedKind]

class MouseKind(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    MOUSE_KIND_UNSPECIFIED: _ClassVar[MouseKind]
    MOUSE_KIND_PRESS: _ClassVar[MouseKind]
    MOUSE_KIND_RELEASE: _ClassVar[MouseKind]
    MOUSE_KIND_DRAG: _ClassVar[MouseKind]
    MOUSE_KIND_WHEEL_UP: _ClassVar[MouseKind]
    MOUSE_KIND_WHEEL_DOWN: _ClassVar[MouseKind]
    MOUSE_KIND_WHEEL_LEFT: _ClassVar[MouseKind]
    MOUSE_KIND_WHEEL_RIGHT: _ClassVar[MouseKind]

class PointerKind(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    POINTER_KIND_UNSPECIFIED: _ClassVar[PointerKind]
    POINTER_KIND_MOVE: _ClassVar[PointerKind]
    POINTER_KIND_PRESS: _ClassVar[PointerKind]
    POINTER_KIND_RELEASE: _ClassVar[PointerKind]
    POINTER_KIND_WHEEL: _ClassVar[PointerKind]

class BrowserAskKind(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    BROWSER_ASK_KIND_UNSPECIFIED: _ClassVar[BrowserAskKind]
    BROWSER_ASK_KIND_DOWNLOAD: _ClassVar[BrowserAskKind]
    BROWSER_ASK_KIND_PERMISSION: _ClassVar[BrowserAskKind]

class BrowserAction(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    BROWSER_ACTION_UNSPECIFIED: _ClassVar[BrowserAction]
    BROWSER_ACTION_NAVIGATE: _ClassVar[BrowserAction]
    BROWSER_ACTION_BACK: _ClassVar[BrowserAction]
    BROWSER_ACTION_FORWARD: _ClassVar[BrowserAction]
    BROWSER_ACTION_RELOAD: _ClassVar[BrowserAction]
    BROWSER_ACTION_STOP: _ClassVar[BrowserAction]

class UnderlineStyle(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    UNDERLINE_STYLE_UNSPECIFIED: _ClassVar[UnderlineStyle]
    UNDERLINE_STYLE_STRAIGHT: _ClassVar[UnderlineStyle]
    UNDERLINE_STYLE_CURLY: _ClassVar[UnderlineStyle]

class CursorShape(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    CURSOR_SHAPE_UNSPECIFIED: _ClassVar[CursorShape]
    CURSOR_SHAPE_BLOCK: _ClassVar[CursorShape]
    CURSOR_SHAPE_BAR: _ClassVar[CursorShape]
    CURSOR_SHAPE_UNDERLINE: _ClassVar[CursorShape]
EMBED_KIND_UNSPECIFIED: EmbedKind
EMBED_KIND_IMAGE: EmbedKind
EMBED_KIND_PAGE: EmbedKind
EMBED_KIND_BROWSER: EmbedKind
EMBED_KIND_SCREENCAST: EmbedKind
EMBED_KIND_TERMINAL: EmbedKind
MOUSE_KIND_UNSPECIFIED: MouseKind
MOUSE_KIND_PRESS: MouseKind
MOUSE_KIND_RELEASE: MouseKind
MOUSE_KIND_DRAG: MouseKind
MOUSE_KIND_WHEEL_UP: MouseKind
MOUSE_KIND_WHEEL_DOWN: MouseKind
MOUSE_KIND_WHEEL_LEFT: MouseKind
MOUSE_KIND_WHEEL_RIGHT: MouseKind
POINTER_KIND_UNSPECIFIED: PointerKind
POINTER_KIND_MOVE: PointerKind
POINTER_KIND_PRESS: PointerKind
POINTER_KIND_RELEASE: PointerKind
POINTER_KIND_WHEEL: PointerKind
BROWSER_ASK_KIND_UNSPECIFIED: BrowserAskKind
BROWSER_ASK_KIND_DOWNLOAD: BrowserAskKind
BROWSER_ASK_KIND_PERMISSION: BrowserAskKind
BROWSER_ACTION_UNSPECIFIED: BrowserAction
BROWSER_ACTION_NAVIGATE: BrowserAction
BROWSER_ACTION_BACK: BrowserAction
BROWSER_ACTION_FORWARD: BrowserAction
BROWSER_ACTION_RELOAD: BrowserAction
BROWSER_ACTION_STOP: BrowserAction
UNDERLINE_STYLE_UNSPECIFIED: UnderlineStyle
UNDERLINE_STYLE_STRAIGHT: UnderlineStyle
UNDERLINE_STYLE_CURLY: UnderlineStyle
CURSOR_SHAPE_UNSPECIFIED: CursorShape
CURSOR_SHAPE_BLOCK: CursorShape
CURSOR_SHAPE_BAR: CursorShape
CURSOR_SHAPE_UNDERLINE: CursorShape

class Opening(_message.Message):
    __slots__ = ("hello", "agent_hello", "visit")
    HELLO_FIELD_NUMBER: _ClassVar[int]
    AGENT_HELLO_FIELD_NUMBER: _ClassVar[int]
    VISIT_FIELD_NUMBER: _ClassVar[int]
    hello: Hello
    agent_hello: AgentHello
    visit: Visit
    def __init__(self, hello: _Optional[_Union[Hello, _Mapping]] = ..., agent_hello: _Optional[_Union[AgentHello, _Mapping]] = ..., visit: _Optional[_Union[Visit, _Mapping]] = ...) -> None: ...

class ClientMsg(_message.Message):
    __slots__ = ("hello", "key", "resize", "mouse", "text_input", "window_focus", "close_requested", "clipboard_text", "asset_request", "embed_ready", "embed_gone", "embed_message", "embed_link", "embed_input", "browser_report", "browser_ask", "tunnel_listening", "tunnel_connected", "tunnel_data", "tunnel_closed", "tunnel_ack", "embed_captured")
    HELLO_FIELD_NUMBER: _ClassVar[int]
    KEY_FIELD_NUMBER: _ClassVar[int]
    RESIZE_FIELD_NUMBER: _ClassVar[int]
    MOUSE_FIELD_NUMBER: _ClassVar[int]
    TEXT_INPUT_FIELD_NUMBER: _ClassVar[int]
    WINDOW_FOCUS_FIELD_NUMBER: _ClassVar[int]
    CLOSE_REQUESTED_FIELD_NUMBER: _ClassVar[int]
    CLIPBOARD_TEXT_FIELD_NUMBER: _ClassVar[int]
    ASSET_REQUEST_FIELD_NUMBER: _ClassVar[int]
    EMBED_READY_FIELD_NUMBER: _ClassVar[int]
    EMBED_GONE_FIELD_NUMBER: _ClassVar[int]
    EMBED_MESSAGE_FIELD_NUMBER: _ClassVar[int]
    EMBED_LINK_FIELD_NUMBER: _ClassVar[int]
    EMBED_INPUT_FIELD_NUMBER: _ClassVar[int]
    BROWSER_REPORT_FIELD_NUMBER: _ClassVar[int]
    BROWSER_ASK_FIELD_NUMBER: _ClassVar[int]
    TUNNEL_LISTENING_FIELD_NUMBER: _ClassVar[int]
    TUNNEL_CONNECTED_FIELD_NUMBER: _ClassVar[int]
    TUNNEL_DATA_FIELD_NUMBER: _ClassVar[int]
    TUNNEL_CLOSED_FIELD_NUMBER: _ClassVar[int]
    TUNNEL_ACK_FIELD_NUMBER: _ClassVar[int]
    EMBED_CAPTURED_FIELD_NUMBER: _ClassVar[int]
    hello: Hello
    key: KeyEvent
    resize: Resize
    mouse: MouseEvent
    text_input: TextInput
    window_focus: WindowFocus
    close_requested: CloseRequested
    clipboard_text: ClipboardText
    asset_request: AssetRequest
    embed_ready: EmbedReady
    embed_gone: EmbedGone
    embed_message: EmbedMessage
    embed_link: EmbedLink
    embed_input: EmbedInputReport
    browser_report: BrowserReport
    browser_ask: BrowserAsk
    tunnel_listening: TunnelListening
    tunnel_connected: TunnelConnected
    tunnel_data: TunnelData
    tunnel_closed: TunnelClosed
    tunnel_ack: TunnelAck
    embed_captured: EmbedCaptured
    def __init__(self, hello: _Optional[_Union[Hello, _Mapping]] = ..., key: _Optional[_Union[KeyEvent, _Mapping]] = ..., resize: _Optional[_Union[Resize, _Mapping]] = ..., mouse: _Optional[_Union[MouseEvent, _Mapping]] = ..., text_input: _Optional[_Union[TextInput, _Mapping]] = ..., window_focus: _Optional[_Union[WindowFocus, _Mapping]] = ..., close_requested: _Optional[_Union[CloseRequested, _Mapping]] = ..., clipboard_text: _Optional[_Union[ClipboardText, _Mapping]] = ..., asset_request: _Optional[_Union[AssetRequest, _Mapping]] = ..., embed_ready: _Optional[_Union[EmbedReady, _Mapping]] = ..., embed_gone: _Optional[_Union[EmbedGone, _Mapping]] = ..., embed_message: _Optional[_Union[EmbedMessage, _Mapping]] = ..., embed_link: _Optional[_Union[EmbedLink, _Mapping]] = ..., embed_input: _Optional[_Union[EmbedInputReport, _Mapping]] = ..., browser_report: _Optional[_Union[BrowserReport, _Mapping]] = ..., browser_ask: _Optional[_Union[BrowserAsk, _Mapping]] = ..., tunnel_listening: _Optional[_Union[TunnelListening, _Mapping]] = ..., tunnel_connected: _Optional[_Union[TunnelConnected, _Mapping]] = ..., tunnel_data: _Optional[_Union[TunnelData, _Mapping]] = ..., tunnel_closed: _Optional[_Union[TunnelClosed, _Mapping]] = ..., tunnel_ack: _Optional[_Union[TunnelAck, _Mapping]] = ..., embed_captured: _Optional[_Union[EmbedCaptured, _Mapping]] = ...) -> None: ...

class Hello(_message.Message):
    __slots__ = ("protocol_version", "client_name", "width", "height", "cell_width", "cell_height", "scale", "dark", "embeds", "cwd", "visit", "wait")
    PROTOCOL_VERSION_FIELD_NUMBER: _ClassVar[int]
    CLIENT_NAME_FIELD_NUMBER: _ClassVar[int]
    WIDTH_FIELD_NUMBER: _ClassVar[int]
    HEIGHT_FIELD_NUMBER: _ClassVar[int]
    CELL_WIDTH_FIELD_NUMBER: _ClassVar[int]
    CELL_HEIGHT_FIELD_NUMBER: _ClassVar[int]
    SCALE_FIELD_NUMBER: _ClassVar[int]
    DARK_FIELD_NUMBER: _ClassVar[int]
    EMBEDS_FIELD_NUMBER: _ClassVar[int]
    CWD_FIELD_NUMBER: _ClassVar[int]
    VISIT_FIELD_NUMBER: _ClassVar[int]
    WAIT_FIELD_NUMBER: _ClassVar[int]
    protocol_version: int
    client_name: str
    width: int
    height: int
    cell_width: float
    cell_height: float
    scale: float
    dark: bool
    embeds: _containers.RepeatedScalarFieldContainer[EmbedKind]
    cwd: str
    visit: _containers.RepeatedScalarFieldContainer[str]
    wait: bool
    def __init__(self, protocol_version: _Optional[int] = ..., client_name: _Optional[str] = ..., width: _Optional[int] = ..., height: _Optional[int] = ..., cell_width: _Optional[float] = ..., cell_height: _Optional[float] = ..., scale: _Optional[float] = ..., dark: _Optional[bool] = ..., embeds: _Optional[_Iterable[_Union[EmbedKind, str]]] = ..., cwd: _Optional[str] = ..., visit: _Optional[_Iterable[str]] = ..., wait: _Optional[bool] = ...) -> None: ...

class KeyEvent(_message.Message):
    __slots__ = ("key", "modifiers", "text")
    KEY_FIELD_NUMBER: _ClassVar[int]
    MODIFIERS_FIELD_NUMBER: _ClassVar[int]
    TEXT_FIELD_NUMBER: _ClassVar[int]
    key: str
    modifiers: int
    text: str
    def __init__(self, key: _Optional[str] = ..., modifiers: _Optional[int] = ..., text: _Optional[str] = ...) -> None: ...

class MouseEvent(_message.Message):
    __slots__ = ("kind", "row", "col", "button", "modifiers", "clicks")
    KIND_FIELD_NUMBER: _ClassVar[int]
    ROW_FIELD_NUMBER: _ClassVar[int]
    COL_FIELD_NUMBER: _ClassVar[int]
    BUTTON_FIELD_NUMBER: _ClassVar[int]
    MODIFIERS_FIELD_NUMBER: _ClassVar[int]
    CLICKS_FIELD_NUMBER: _ClassVar[int]
    kind: MouseKind
    row: int
    col: int
    button: int
    modifiers: int
    clicks: int
    def __init__(self, kind: _Optional[_Union[MouseKind, str]] = ..., row: _Optional[int] = ..., col: _Optional[int] = ..., button: _Optional[int] = ..., modifiers: _Optional[int] = ..., clicks: _Optional[int] = ...) -> None: ...

class Resize(_message.Message):
    __slots__ = ("width", "height", "cell_width", "cell_height", "scale", "dark")
    WIDTH_FIELD_NUMBER: _ClassVar[int]
    HEIGHT_FIELD_NUMBER: _ClassVar[int]
    CELL_WIDTH_FIELD_NUMBER: _ClassVar[int]
    CELL_HEIGHT_FIELD_NUMBER: _ClassVar[int]
    SCALE_FIELD_NUMBER: _ClassVar[int]
    DARK_FIELD_NUMBER: _ClassVar[int]
    width: int
    height: int
    cell_width: float
    cell_height: float
    scale: float
    dark: bool
    def __init__(self, width: _Optional[int] = ..., height: _Optional[int] = ..., cell_width: _Optional[float] = ..., cell_height: _Optional[float] = ..., scale: _Optional[float] = ..., dark: _Optional[bool] = ...) -> None: ...

class TextInput(_message.Message):
    __slots__ = ("text",)
    TEXT_FIELD_NUMBER: _ClassVar[int]
    text: str
    def __init__(self, text: _Optional[str] = ...) -> None: ...

class WindowFocus(_message.Message):
    __slots__ = ("focused",)
    FOCUSED_FIELD_NUMBER: _ClassVar[int]
    focused: bool
    def __init__(self, focused: _Optional[bool] = ...) -> None: ...

class CloseRequested(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class ClipboardText(_message.Message):
    __slots__ = ("request", "text")
    REQUEST_FIELD_NUMBER: _ClassVar[int]
    TEXT_FIELD_NUMBER: _ClassVar[int]
    request: int
    text: str
    def __init__(self, request: _Optional[int] = ..., text: _Optional[str] = ...) -> None: ...

class AssetRequest(_message.Message):
    __slots__ = ("sha256",)
    SHA256_FIELD_NUMBER: _ClassVar[int]
    sha256: str
    def __init__(self, sha256: _Optional[str] = ...) -> None: ...

class EmbedReady(_message.Message):
    __slots__ = ("embed", "view", "revision")
    EMBED_FIELD_NUMBER: _ClassVar[int]
    VIEW_FIELD_NUMBER: _ClassVar[int]
    REVISION_FIELD_NUMBER: _ClassVar[int]
    embed: str
    view: str
    revision: int
    def __init__(self, embed: _Optional[str] = ..., view: _Optional[str] = ..., revision: _Optional[int] = ...) -> None: ...

class EmbedGone(_message.Message):
    __slots__ = ("embed", "view", "reason")
    EMBED_FIELD_NUMBER: _ClassVar[int]
    VIEW_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    embed: str
    view: str
    reason: str
    def __init__(self, embed: _Optional[str] = ..., view: _Optional[str] = ..., reason: _Optional[str] = ...) -> None: ...

class EmbedMessage(_message.Message):
    __slots__ = ("embed", "view", "json")
    EMBED_FIELD_NUMBER: _ClassVar[int]
    VIEW_FIELD_NUMBER: _ClassVar[int]
    JSON_FIELD_NUMBER: _ClassVar[int]
    embed: str
    view: str
    json: str
    def __init__(self, embed: _Optional[str] = ..., view: _Optional[str] = ..., json: _Optional[str] = ...) -> None: ...

class EmbedLink(_message.Message):
    __slots__ = ("embed", "view", "url")
    EMBED_FIELD_NUMBER: _ClassVar[int]
    VIEW_FIELD_NUMBER: _ClassVar[int]
    URL_FIELD_NUMBER: _ClassVar[int]
    embed: str
    view: str
    url: str
    def __init__(self, embed: _Optional[str] = ..., view: _Optional[str] = ..., url: _Optional[str] = ...) -> None: ...

class Pointer(_message.Message):
    __slots__ = ("kind", "x", "y", "button", "modifiers", "dx", "dy")
    KIND_FIELD_NUMBER: _ClassVar[int]
    X_FIELD_NUMBER: _ClassVar[int]
    Y_FIELD_NUMBER: _ClassVar[int]
    BUTTON_FIELD_NUMBER: _ClassVar[int]
    MODIFIERS_FIELD_NUMBER: _ClassVar[int]
    DX_FIELD_NUMBER: _ClassVar[int]
    DY_FIELD_NUMBER: _ClassVar[int]
    kind: PointerKind
    x: float
    y: float
    button: int
    modifiers: int
    dx: float
    dy: float
    def __init__(self, kind: _Optional[_Union[PointerKind, str]] = ..., x: _Optional[float] = ..., y: _Optional[float] = ..., button: _Optional[int] = ..., modifiers: _Optional[int] = ..., dx: _Optional[float] = ..., dy: _Optional[float] = ...) -> None: ...

class EmbedInputReport(_message.Message):
    __slots__ = ("embed", "view", "key", "text", "pointer")
    EMBED_FIELD_NUMBER: _ClassVar[int]
    VIEW_FIELD_NUMBER: _ClassVar[int]
    KEY_FIELD_NUMBER: _ClassVar[int]
    TEXT_FIELD_NUMBER: _ClassVar[int]
    POINTER_FIELD_NUMBER: _ClassVar[int]
    embed: str
    view: str
    key: KeyEvent
    text: str
    pointer: Pointer
    def __init__(self, embed: _Optional[str] = ..., view: _Optional[str] = ..., key: _Optional[_Union[KeyEvent, _Mapping]] = ..., text: _Optional[str] = ..., pointer: _Optional[_Union[Pointer, _Mapping]] = ...) -> None: ...

class BrowserState(_message.Message):
    __slots__ = ("url", "title", "secure", "loading", "can_go_back", "can_go_forward")
    URL_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    SECURE_FIELD_NUMBER: _ClassVar[int]
    LOADING_FIELD_NUMBER: _ClassVar[int]
    CAN_GO_BACK_FIELD_NUMBER: _ClassVar[int]
    CAN_GO_FORWARD_FIELD_NUMBER: _ClassVar[int]
    url: str
    title: str
    secure: bool
    loading: bool
    can_go_back: bool
    can_go_forward: bool
    def __init__(self, url: _Optional[str] = ..., title: _Optional[str] = ..., secure: _Optional[bool] = ..., loading: _Optional[bool] = ..., can_go_back: _Optional[bool] = ..., can_go_forward: _Optional[bool] = ...) -> None: ...

class BrowserReport(_message.Message):
    __slots__ = ("embed", "view", "state")
    EMBED_FIELD_NUMBER: _ClassVar[int]
    VIEW_FIELD_NUMBER: _ClassVar[int]
    STATE_FIELD_NUMBER: _ClassVar[int]
    embed: str
    view: str
    state: BrowserState
    def __init__(self, embed: _Optional[str] = ..., view: _Optional[str] = ..., state: _Optional[_Union[BrowserState, _Mapping]] = ...) -> None: ...

class BrowserAsk(_message.Message):
    __slots__ = ("request", "embed", "view", "kind", "origin", "detail")
    REQUEST_FIELD_NUMBER: _ClassVar[int]
    EMBED_FIELD_NUMBER: _ClassVar[int]
    VIEW_FIELD_NUMBER: _ClassVar[int]
    KIND_FIELD_NUMBER: _ClassVar[int]
    ORIGIN_FIELD_NUMBER: _ClassVar[int]
    DETAIL_FIELD_NUMBER: _ClassVar[int]
    request: int
    embed: str
    view: str
    kind: BrowserAskKind
    origin: str
    detail: str
    def __init__(self, request: _Optional[int] = ..., embed: _Optional[str] = ..., view: _Optional[str] = ..., kind: _Optional[_Union[BrowserAskKind, str]] = ..., origin: _Optional[str] = ..., detail: _Optional[str] = ...) -> None: ...

class TunnelListening(_message.Message):
    __slots__ = ("tunnel", "port")
    TUNNEL_FIELD_NUMBER: _ClassVar[int]
    PORT_FIELD_NUMBER: _ClassVar[int]
    tunnel: int
    port: int
    def __init__(self, tunnel: _Optional[int] = ..., port: _Optional[int] = ...) -> None: ...

class TunnelConnected(_message.Message):
    __slots__ = ("tunnel", "conn")
    TUNNEL_FIELD_NUMBER: _ClassVar[int]
    CONN_FIELD_NUMBER: _ClassVar[int]
    tunnel: int
    conn: int
    def __init__(self, tunnel: _Optional[int] = ..., conn: _Optional[int] = ...) -> None: ...

class TunnelData(_message.Message):
    __slots__ = ("tunnel", "conn", "data")
    TUNNEL_FIELD_NUMBER: _ClassVar[int]
    CONN_FIELD_NUMBER: _ClassVar[int]
    DATA_FIELD_NUMBER: _ClassVar[int]
    tunnel: int
    conn: int
    data: bytes
    def __init__(self, tunnel: _Optional[int] = ..., conn: _Optional[int] = ..., data: _Optional[bytes] = ...) -> None: ...

class TunnelAck(_message.Message):
    __slots__ = ("tunnel", "conn", "bytes")
    TUNNEL_FIELD_NUMBER: _ClassVar[int]
    CONN_FIELD_NUMBER: _ClassVar[int]
    BYTES_FIELD_NUMBER: _ClassVar[int]
    tunnel: int
    conn: int
    bytes: int
    def __init__(self, tunnel: _Optional[int] = ..., conn: _Optional[int] = ..., bytes: _Optional[int] = ...) -> None: ...

class TunnelClosed(_message.Message):
    __slots__ = ("tunnel", "conn", "reset")
    TUNNEL_FIELD_NUMBER: _ClassVar[int]
    CONN_FIELD_NUMBER: _ClassVar[int]
    RESET_FIELD_NUMBER: _ClassVar[int]
    tunnel: int
    conn: int
    reset: bool
    def __init__(self, tunnel: _Optional[int] = ..., conn: _Optional[int] = ..., reset: _Optional[bool] = ...) -> None: ...

class ServerMsg(_message.Message):
    __slots__ = ("welcome", "frame", "clipboard", "exit", "clipboard_read", "embed_open", "embed_close", "asset_chunk", "asset_error", "embed_post", "screencast_frame", "browser_command", "browser_answer", "tunnel_listen", "tunnel_data", "tunnel_closed", "tunnel_stop", "tunnel_ack", "embed_capture", "visit_done")
    WELCOME_FIELD_NUMBER: _ClassVar[int]
    FRAME_FIELD_NUMBER: _ClassVar[int]
    CLIPBOARD_FIELD_NUMBER: _ClassVar[int]
    EXIT_FIELD_NUMBER: _ClassVar[int]
    CLIPBOARD_READ_FIELD_NUMBER: _ClassVar[int]
    EMBED_OPEN_FIELD_NUMBER: _ClassVar[int]
    EMBED_CLOSE_FIELD_NUMBER: _ClassVar[int]
    ASSET_CHUNK_FIELD_NUMBER: _ClassVar[int]
    ASSET_ERROR_FIELD_NUMBER: _ClassVar[int]
    EMBED_POST_FIELD_NUMBER: _ClassVar[int]
    SCREENCAST_FRAME_FIELD_NUMBER: _ClassVar[int]
    BROWSER_COMMAND_FIELD_NUMBER: _ClassVar[int]
    BROWSER_ANSWER_FIELD_NUMBER: _ClassVar[int]
    TUNNEL_LISTEN_FIELD_NUMBER: _ClassVar[int]
    TUNNEL_DATA_FIELD_NUMBER: _ClassVar[int]
    TUNNEL_CLOSED_FIELD_NUMBER: _ClassVar[int]
    TUNNEL_STOP_FIELD_NUMBER: _ClassVar[int]
    TUNNEL_ACK_FIELD_NUMBER: _ClassVar[int]
    EMBED_CAPTURE_FIELD_NUMBER: _ClassVar[int]
    VISIT_DONE_FIELD_NUMBER: _ClassVar[int]
    welcome: Welcome
    frame: Frame
    clipboard: Clipboard
    exit: Exit
    clipboard_read: ClipboardRead
    embed_open: EmbedOpen
    embed_close: EmbedClose
    asset_chunk: AssetChunk
    asset_error: AssetError
    embed_post: EmbedPost
    screencast_frame: ScreencastFrame
    browser_command: BrowserCommand
    browser_answer: BrowserAnswer
    tunnel_listen: TunnelListen
    tunnel_data: TunnelData
    tunnel_closed: TunnelClosed
    tunnel_stop: TunnelStop
    tunnel_ack: TunnelAck
    embed_capture: EmbedCapture
    visit_done: VisitDone
    def __init__(self, welcome: _Optional[_Union[Welcome, _Mapping]] = ..., frame: _Optional[_Union[Frame, _Mapping]] = ..., clipboard: _Optional[_Union[Clipboard, _Mapping]] = ..., exit: _Optional[_Union[Exit, _Mapping]] = ..., clipboard_read: _Optional[_Union[ClipboardRead, _Mapping]] = ..., embed_open: _Optional[_Union[EmbedOpen, _Mapping]] = ..., embed_close: _Optional[_Union[EmbedClose, _Mapping]] = ..., asset_chunk: _Optional[_Union[AssetChunk, _Mapping]] = ..., asset_error: _Optional[_Union[AssetError, _Mapping]] = ..., embed_post: _Optional[_Union[EmbedPost, _Mapping]] = ..., screencast_frame: _Optional[_Union[ScreencastFrame, _Mapping]] = ..., browser_command: _Optional[_Union[BrowserCommand, _Mapping]] = ..., browser_answer: _Optional[_Union[BrowserAnswer, _Mapping]] = ..., tunnel_listen: _Optional[_Union[TunnelListen, _Mapping]] = ..., tunnel_data: _Optional[_Union[TunnelData, _Mapping]] = ..., tunnel_closed: _Optional[_Union[TunnelClosed, _Mapping]] = ..., tunnel_stop: _Optional[_Union[TunnelStop, _Mapping]] = ..., tunnel_ack: _Optional[_Union[TunnelAck, _Mapping]] = ..., embed_capture: _Optional[_Union[EmbedCapture, _Mapping]] = ..., visit_done: _Optional[_Union[VisitDone, _Mapping]] = ...) -> None: ...

class Welcome(_message.Message):
    __slots__ = ("protocol_version", "client_id")
    PROTOCOL_VERSION_FIELD_NUMBER: _ClassVar[int]
    CLIENT_ID_FIELD_NUMBER: _ClassVar[int]
    protocol_version: int
    client_id: str
    def __init__(self, protocol_version: _Optional[int] = ..., client_id: _Optional[str] = ...) -> None: ...

class Clipboard(_message.Message):
    __slots__ = ("text",)
    TEXT_FIELD_NUMBER: _ClassVar[int]
    text: str
    def __init__(self, text: _Optional[str] = ...) -> None: ...

class ClipboardRead(_message.Message):
    __slots__ = ("request",)
    REQUEST_FIELD_NUMBER: _ClassVar[int]
    request: int
    def __init__(self, request: _Optional[int] = ...) -> None: ...

class Exit(_message.Message):
    __slots__ = ("reason", "error")
    REASON_FIELD_NUMBER: _ClassVar[int]
    ERROR_FIELD_NUMBER: _ClassVar[int]
    reason: str
    error: bool
    def __init__(self, reason: _Optional[str] = ..., error: _Optional[bool] = ...) -> None: ...

class AssetRef(_message.Message):
    __slots__ = ("path", "sha256", "size", "media_type")
    PATH_FIELD_NUMBER: _ClassVar[int]
    SHA256_FIELD_NUMBER: _ClassVar[int]
    SIZE_FIELD_NUMBER: _ClassVar[int]
    MEDIA_TYPE_FIELD_NUMBER: _ClassVar[int]
    path: str
    sha256: str
    size: int
    media_type: str
    def __init__(self, path: _Optional[str] = ..., sha256: _Optional[str] = ..., size: _Optional[int] = ..., media_type: _Optional[str] = ...) -> None: ...

class OpenImage(_message.Message):
    __slots__ = ("image",)
    IMAGE_FIELD_NUMBER: _ClassVar[int]
    image: AssetRef
    def __init__(self, image: _Optional[_Union[AssetRef, _Mapping]] = ...) -> None: ...

class OpenPage(_message.Message):
    __slots__ = ("entry", "assets", "scripts")
    ENTRY_FIELD_NUMBER: _ClassVar[int]
    ASSETS_FIELD_NUMBER: _ClassVar[int]
    SCRIPTS_FIELD_NUMBER: _ClassVar[int]
    entry: str
    assets: _containers.RepeatedCompositeFieldContainer[AssetRef]
    scripts: bool
    def __init__(self, entry: _Optional[str] = ..., assets: _Optional[_Iterable[_Union[AssetRef, _Mapping]]] = ..., scripts: _Optional[bool] = ...) -> None: ...

class OpenBrowser(_message.Message):
    __slots__ = ("url",)
    URL_FIELD_NUMBER: _ClassVar[int]
    url: str
    def __init__(self, url: _Optional[str] = ...) -> None: ...

class OpenScreencast(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class EmbedOpen(_message.Message):
    __slots__ = ("embed", "revision", "alt", "label", "image", "page", "browser", "screencast")
    EMBED_FIELD_NUMBER: _ClassVar[int]
    REVISION_FIELD_NUMBER: _ClassVar[int]
    ALT_FIELD_NUMBER: _ClassVar[int]
    LABEL_FIELD_NUMBER: _ClassVar[int]
    IMAGE_FIELD_NUMBER: _ClassVar[int]
    PAGE_FIELD_NUMBER: _ClassVar[int]
    BROWSER_FIELD_NUMBER: _ClassVar[int]
    SCREENCAST_FIELD_NUMBER: _ClassVar[int]
    embed: str
    revision: int
    alt: str
    label: str
    image: OpenImage
    page: OpenPage
    browser: OpenBrowser
    screencast: OpenScreencast
    def __init__(self, embed: _Optional[str] = ..., revision: _Optional[int] = ..., alt: _Optional[str] = ..., label: _Optional[str] = ..., image: _Optional[_Union[OpenImage, _Mapping]] = ..., page: _Optional[_Union[OpenPage, _Mapping]] = ..., browser: _Optional[_Union[OpenBrowser, _Mapping]] = ..., screencast: _Optional[_Union[OpenScreencast, _Mapping]] = ...) -> None: ...

class EmbedClose(_message.Message):
    __slots__ = ("embed", "view")
    EMBED_FIELD_NUMBER: _ClassVar[int]
    VIEW_FIELD_NUMBER: _ClassVar[int]
    embed: str
    view: str
    def __init__(self, embed: _Optional[str] = ..., view: _Optional[str] = ...) -> None: ...

class AssetChunk(_message.Message):
    __slots__ = ("sha256", "data")
    SHA256_FIELD_NUMBER: _ClassVar[int]
    DATA_FIELD_NUMBER: _ClassVar[int]
    sha256: str
    data: bytes
    def __init__(self, sha256: _Optional[str] = ..., data: _Optional[bytes] = ...) -> None: ...

class AssetError(_message.Message):
    __slots__ = ("sha256", "reason")
    SHA256_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    sha256: str
    reason: str
    def __init__(self, sha256: _Optional[str] = ..., reason: _Optional[str] = ...) -> None: ...

class EmbedPost(_message.Message):
    __slots__ = ("embed", "view", "json")
    EMBED_FIELD_NUMBER: _ClassVar[int]
    VIEW_FIELD_NUMBER: _ClassVar[int]
    JSON_FIELD_NUMBER: _ClassVar[int]
    embed: str
    view: str
    json: str
    def __init__(self, embed: _Optional[str] = ..., view: _Optional[str] = ..., json: _Optional[str] = ...) -> None: ...

class ScreencastFrame(_message.Message):
    __slots__ = ("embed", "data", "media_type")
    EMBED_FIELD_NUMBER: _ClassVar[int]
    DATA_FIELD_NUMBER: _ClassVar[int]
    MEDIA_TYPE_FIELD_NUMBER: _ClassVar[int]
    embed: str
    data: bytes
    media_type: str
    def __init__(self, embed: _Optional[str] = ..., data: _Optional[bytes] = ..., media_type: _Optional[str] = ...) -> None: ...

class BrowserCommand(_message.Message):
    __slots__ = ("embed", "view", "action", "url")
    EMBED_FIELD_NUMBER: _ClassVar[int]
    VIEW_FIELD_NUMBER: _ClassVar[int]
    ACTION_FIELD_NUMBER: _ClassVar[int]
    URL_FIELD_NUMBER: _ClassVar[int]
    embed: str
    view: str
    action: BrowserAction
    url: str
    def __init__(self, embed: _Optional[str] = ..., view: _Optional[str] = ..., action: _Optional[_Union[BrowserAction, str]] = ..., url: _Optional[str] = ...) -> None: ...

class BrowserAnswer(_message.Message):
    __slots__ = ("request", "allow")
    REQUEST_FIELD_NUMBER: _ClassVar[int]
    ALLOW_FIELD_NUMBER: _ClassVar[int]
    request: int
    allow: bool
    def __init__(self, request: _Optional[int] = ..., allow: _Optional[bool] = ...) -> None: ...

class TunnelListen(_message.Message):
    __slots__ = ("tunnel",)
    TUNNEL_FIELD_NUMBER: _ClassVar[int]
    tunnel: int
    def __init__(self, tunnel: _Optional[int] = ...) -> None: ...

class TunnelStop(_message.Message):
    __slots__ = ("tunnel",)
    TUNNEL_FIELD_NUMBER: _ClassVar[int]
    tunnel: int
    def __init__(self, tunnel: _Optional[int] = ...) -> None: ...

class Style(_message.Message):
    __slots__ = ("fg", "bg", "bold", "italic", "underline", "underline_style", "underline_color")
    FG_FIELD_NUMBER: _ClassVar[int]
    BG_FIELD_NUMBER: _ClassVar[int]
    BOLD_FIELD_NUMBER: _ClassVar[int]
    ITALIC_FIELD_NUMBER: _ClassVar[int]
    UNDERLINE_FIELD_NUMBER: _ClassVar[int]
    UNDERLINE_STYLE_FIELD_NUMBER: _ClassVar[int]
    UNDERLINE_COLOR_FIELD_NUMBER: _ClassVar[int]
    fg: str
    bg: str
    bold: bool
    italic: bool
    underline: bool
    underline_style: UnderlineStyle
    underline_color: str
    def __init__(self, fg: _Optional[str] = ..., bg: _Optional[str] = ..., bold: _Optional[bool] = ..., italic: _Optional[bool] = ..., underline: _Optional[bool] = ..., underline_style: _Optional[_Union[UnderlineStyle, str]] = ..., underline_color: _Optional[str] = ...) -> None: ...

class Run(_message.Message):
    __slots__ = ("text", "style")
    TEXT_FIELD_NUMBER: _ClassVar[int]
    STYLE_FIELD_NUMBER: _ClassVar[int]
    text: str
    style: int
    def __init__(self, text: _Optional[str] = ..., style: _Optional[int] = ...) -> None: ...

class Rect(_message.Message):
    __slots__ = ("top", "left", "width", "height")
    TOP_FIELD_NUMBER: _ClassVar[int]
    LEFT_FIELD_NUMBER: _ClassVar[int]
    WIDTH_FIELD_NUMBER: _ClassVar[int]
    HEIGHT_FIELD_NUMBER: _ClassVar[int]
    top: int
    left: int
    width: int
    height: int
    def __init__(self, top: _Optional[int] = ..., left: _Optional[int] = ..., width: _Optional[int] = ..., height: _Optional[int] = ...) -> None: ...

class Line(_message.Message):
    __slots__ = ("number", "runs", "gutter", "row")
    NUMBER_FIELD_NUMBER: _ClassVar[int]
    RUNS_FIELD_NUMBER: _ClassVar[int]
    GUTTER_FIELD_NUMBER: _ClassVar[int]
    ROW_FIELD_NUMBER: _ClassVar[int]
    number: int
    runs: _containers.RepeatedCompositeFieldContainer[Run]
    gutter: _containers.RepeatedCompositeFieldContainer[Run]
    row: int
    def __init__(self, number: _Optional[int] = ..., runs: _Optional[_Iterable[_Union[Run, _Mapping]]] = ..., gutter: _Optional[_Iterable[_Union[Run, _Mapping]]] = ..., row: _Optional[int] = ...) -> None: ...

class ModeLine(_message.Message):
    __slots__ = ("runs",)
    RUNS_FIELD_NUMBER: _ClassVar[int]
    runs: _containers.RepeatedCompositeFieldContainer[Run]
    def __init__(self, runs: _Optional[_Iterable[_Union[Run, _Mapping]]] = ...) -> None: ...

class EmbedPlacement(_message.Message):
    __slots__ = ("embed", "area", "clip")
    EMBED_FIELD_NUMBER: _ClassVar[int]
    AREA_FIELD_NUMBER: _ClassVar[int]
    CLIP_FIELD_NUMBER: _ClassVar[int]
    embed: str
    area: Rect
    clip: Rect
    def __init__(self, embed: _Optional[str] = ..., area: _Optional[_Union[Rect, _Mapping]] = ..., clip: _Optional[_Union[Rect, _Mapping]] = ...) -> None: ...

class ViewFrame(_message.Message):
    __slots__ = ("view", "area", "base", "lines", "gutter_width", "mode_line", "embeds", "text", "outline")
    VIEW_FIELD_NUMBER: _ClassVar[int]
    AREA_FIELD_NUMBER: _ClassVar[int]
    BASE_FIELD_NUMBER: _ClassVar[int]
    LINES_FIELD_NUMBER: _ClassVar[int]
    GUTTER_WIDTH_FIELD_NUMBER: _ClassVar[int]
    MODE_LINE_FIELD_NUMBER: _ClassVar[int]
    EMBEDS_FIELD_NUMBER: _ClassVar[int]
    TEXT_FIELD_NUMBER: _ClassVar[int]
    OUTLINE_FIELD_NUMBER: _ClassVar[int]
    view: str
    area: Rect
    base: int
    lines: _containers.RepeatedCompositeFieldContainer[Line]
    gutter_width: int
    mode_line: ModeLine
    embeds: _containers.RepeatedCompositeFieldContainer[EmbedPlacement]
    text: Rect
    outline: Outline
    def __init__(self, view: _Optional[str] = ..., area: _Optional[_Union[Rect, _Mapping]] = ..., base: _Optional[int] = ..., lines: _Optional[_Iterable[_Union[Line, _Mapping]]] = ..., gutter_width: _Optional[int] = ..., mode_line: _Optional[_Union[ModeLine, _Mapping]] = ..., embeds: _Optional[_Iterable[_Union[EmbedPlacement, _Mapping]]] = ..., text: _Optional[_Union[Rect, _Mapping]] = ..., outline: _Optional[_Union[Outline, _Mapping]] = ...) -> None: ...

class Outline(_message.Message):
    __slots__ = ("width", "radius", "style")
    WIDTH_FIELD_NUMBER: _ClassVar[int]
    RADIUS_FIELD_NUMBER: _ClassVar[int]
    STYLE_FIELD_NUMBER: _ClassVar[int]
    width: int
    radius: int
    style: int
    def __init__(self, width: _Optional[int] = ..., radius: _Optional[int] = ..., style: _Optional[int] = ...) -> None: ...

class Cursor(_message.Message):
    __slots__ = ("row", "col", "shape")
    ROW_FIELD_NUMBER: _ClassVar[int]
    COL_FIELD_NUMBER: _ClassVar[int]
    SHAPE_FIELD_NUMBER: _ClassVar[int]
    row: int
    col: int
    shape: CursorShape
    def __init__(self, row: _Optional[int] = ..., col: _Optional[int] = ..., shape: _Optional[_Union[CursorShape, str]] = ...) -> None: ...

class Bar(_message.Message):
    __slots__ = ("area", "style", "runs")
    AREA_FIELD_NUMBER: _ClassVar[int]
    STYLE_FIELD_NUMBER: _ClassVar[int]
    RUNS_FIELD_NUMBER: _ClassVar[int]
    area: Rect
    style: int
    runs: _containers.RepeatedCompositeFieldContainer[Run]
    def __init__(self, area: _Optional[_Union[Rect, _Mapping]] = ..., style: _Optional[int] = ..., runs: _Optional[_Iterable[_Union[Run, _Mapping]]] = ...) -> None: ...

class Font(_message.Message):
    __slots__ = ("family", "size")
    FAMILY_FIELD_NUMBER: _ClassVar[int]
    SIZE_FIELD_NUMBER: _ClassVar[int]
    family: str
    size: float
    def __init__(self, family: _Optional[str] = ..., size: _Optional[float] = ...) -> None: ...

class PassThrough(_message.Message):
    __slots__ = ("embed", "view", "escape")
    EMBED_FIELD_NUMBER: _ClassVar[int]
    VIEW_FIELD_NUMBER: _ClassVar[int]
    ESCAPE_FIELD_NUMBER: _ClassVar[int]
    embed: str
    view: str
    escape: _containers.RepeatedCompositeFieldContainer[KeyEvent]
    def __init__(self, embed: _Optional[str] = ..., view: _Optional[str] = ..., escape: _Optional[_Iterable[_Union[KeyEvent, _Mapping]]] = ...) -> None: ...

class Frame(_message.Message):
    __slots__ = ("frame_id", "last_input_seq", "styles", "views", "echo", "active", "bars", "floats", "cursor", "font", "pass_through", "initial_size", "backdrop")
    FRAME_ID_FIELD_NUMBER: _ClassVar[int]
    LAST_INPUT_SEQ_FIELD_NUMBER: _ClassVar[int]
    STYLES_FIELD_NUMBER: _ClassVar[int]
    VIEWS_FIELD_NUMBER: _ClassVar[int]
    ECHO_FIELD_NUMBER: _ClassVar[int]
    ACTIVE_FIELD_NUMBER: _ClassVar[int]
    BARS_FIELD_NUMBER: _ClassVar[int]
    FLOATS_FIELD_NUMBER: _ClassVar[int]
    CURSOR_FIELD_NUMBER: _ClassVar[int]
    FONT_FIELD_NUMBER: _ClassVar[int]
    PASS_THROUGH_FIELD_NUMBER: _ClassVar[int]
    INITIAL_SIZE_FIELD_NUMBER: _ClassVar[int]
    BACKDROP_FIELD_NUMBER: _ClassVar[int]
    frame_id: int
    last_input_seq: int
    styles: _containers.RepeatedCompositeFieldContainer[Style]
    views: _containers.RepeatedCompositeFieldContainer[ViewFrame]
    echo: ViewFrame
    active: str
    bars: _containers.RepeatedCompositeFieldContainer[Bar]
    floats: _containers.RepeatedCompositeFieldContainer[ViewFrame]
    cursor: Cursor
    font: Font
    pass_through: PassThrough
    initial_size: Size
    backdrop: int
    def __init__(self, frame_id: _Optional[int] = ..., last_input_seq: _Optional[int] = ..., styles: _Optional[_Iterable[_Union[Style, _Mapping]]] = ..., views: _Optional[_Iterable[_Union[ViewFrame, _Mapping]]] = ..., echo: _Optional[_Union[ViewFrame, _Mapping]] = ..., active: _Optional[str] = ..., bars: _Optional[_Iterable[_Union[Bar, _Mapping]]] = ..., floats: _Optional[_Iterable[_Union[ViewFrame, _Mapping]]] = ..., cursor: _Optional[_Union[Cursor, _Mapping]] = ..., font: _Optional[_Union[Font, _Mapping]] = ..., pass_through: _Optional[_Union[PassThrough, _Mapping]] = ..., initial_size: _Optional[_Union[Size, _Mapping]] = ..., backdrop: _Optional[int] = ...) -> None: ...

class Size(_message.Message):
    __slots__ = ("width", "height")
    WIDTH_FIELD_NUMBER: _ClassVar[int]
    HEIGHT_FIELD_NUMBER: _ClassVar[int]
    width: int
    height: int
    def __init__(self, width: _Optional[int] = ..., height: _Optional[int] = ...) -> None: ...

class EmbedCapture(_message.Message):
    __slots__ = ("request", "embed", "view")
    REQUEST_FIELD_NUMBER: _ClassVar[int]
    EMBED_FIELD_NUMBER: _ClassVar[int]
    VIEW_FIELD_NUMBER: _ClassVar[int]
    request: int
    embed: str
    view: str
    def __init__(self, request: _Optional[int] = ..., embed: _Optional[str] = ..., view: _Optional[str] = ...) -> None: ...

class EmbedCaptured(_message.Message):
    __slots__ = ("request", "text", "image", "media_type")
    REQUEST_FIELD_NUMBER: _ClassVar[int]
    TEXT_FIELD_NUMBER: _ClassVar[int]
    IMAGE_FIELD_NUMBER: _ClassVar[int]
    MEDIA_TYPE_FIELD_NUMBER: _ClassVar[int]
    request: int
    text: str
    image: bytes
    media_type: str
    def __init__(self, request: _Optional[int] = ..., text: _Optional[str] = ..., image: _Optional[bytes] = ..., media_type: _Optional[str] = ...) -> None: ...

class AgentMsg(_message.Message):
    __slots__ = ("hello", "call", "cancel")
    HELLO_FIELD_NUMBER: _ClassVar[int]
    CALL_FIELD_NUMBER: _ClassVar[int]
    CANCEL_FIELD_NUMBER: _ClassVar[int]
    hello: AgentHello
    call: ToolCall
    cancel: CancelCall
    def __init__(self, hello: _Optional[_Union[AgentHello, _Mapping]] = ..., call: _Optional[_Union[ToolCall, _Mapping]] = ..., cancel: _Optional[_Union[CancelCall, _Mapping]] = ...) -> None: ...

class AgentHello(_message.Message):
    __slots__ = ("protocol_version", "name", "version", "token")
    PROTOCOL_VERSION_FIELD_NUMBER: _ClassVar[int]
    NAME_FIELD_NUMBER: _ClassVar[int]
    VERSION_FIELD_NUMBER: _ClassVar[int]
    TOKEN_FIELD_NUMBER: _ClassVar[int]
    protocol_version: int
    name: str
    version: str
    token: bytes
    def __init__(self, protocol_version: _Optional[int] = ..., name: _Optional[str] = ..., version: _Optional[str] = ..., token: _Optional[bytes] = ...) -> None: ...

class ToolCall(_message.Message):
    __slots__ = ("request", "tool", "args_json")
    REQUEST_FIELD_NUMBER: _ClassVar[int]
    TOOL_FIELD_NUMBER: _ClassVar[int]
    ARGS_JSON_FIELD_NUMBER: _ClassVar[int]
    request: int
    tool: str
    args_json: str
    def __init__(self, request: _Optional[int] = ..., tool: _Optional[str] = ..., args_json: _Optional[str] = ...) -> None: ...

class CancelCall(_message.Message):
    __slots__ = ("request",)
    REQUEST_FIELD_NUMBER: _ClassVar[int]
    request: int
    def __init__(self, request: _Optional[int] = ...) -> None: ...

class AgentReply(_message.Message):
    __slots__ = ("welcome", "result", "tools_changed", "exit")
    WELCOME_FIELD_NUMBER: _ClassVar[int]
    RESULT_FIELD_NUMBER: _ClassVar[int]
    TOOLS_CHANGED_FIELD_NUMBER: _ClassVar[int]
    EXIT_FIELD_NUMBER: _ClassVar[int]
    welcome: AgentWelcome
    result: ToolResult
    tools_changed: ToolsChanged
    exit: Exit
    def __init__(self, welcome: _Optional[_Union[AgentWelcome, _Mapping]] = ..., result: _Optional[_Union[ToolResult, _Mapping]] = ..., tools_changed: _Optional[_Union[ToolsChanged, _Mapping]] = ..., exit: _Optional[_Union[Exit, _Mapping]] = ...) -> None: ...

class AgentWelcome(_message.Message):
    __slots__ = ("protocol_version", "label", "tools")
    PROTOCOL_VERSION_FIELD_NUMBER: _ClassVar[int]
    LABEL_FIELD_NUMBER: _ClassVar[int]
    TOOLS_FIELD_NUMBER: _ClassVar[int]
    protocol_version: int
    label: str
    tools: _containers.RepeatedCompositeFieldContainer[ToolSpec]
    def __init__(self, protocol_version: _Optional[int] = ..., label: _Optional[str] = ..., tools: _Optional[_Iterable[_Union[ToolSpec, _Mapping]]] = ...) -> None: ...

class ToolSpec(_message.Message):
    __slots__ = ("name", "description", "input_schema_json", "read_only")
    NAME_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    INPUT_SCHEMA_JSON_FIELD_NUMBER: _ClassVar[int]
    READ_ONLY_FIELD_NUMBER: _ClassVar[int]
    name: str
    description: str
    input_schema_json: str
    read_only: bool
    def __init__(self, name: _Optional[str] = ..., description: _Optional[str] = ..., input_schema_json: _Optional[str] = ..., read_only: _Optional[bool] = ...) -> None: ...

class ToolsChanged(_message.Message):
    __slots__ = ("tools",)
    TOOLS_FIELD_NUMBER: _ClassVar[int]
    tools: _containers.RepeatedCompositeFieldContainer[ToolSpec]
    def __init__(self, tools: _Optional[_Iterable[_Union[ToolSpec, _Mapping]]] = ...) -> None: ...

class ImageData(_message.Message):
    __slots__ = ("data", "media_type")
    DATA_FIELD_NUMBER: _ClassVar[int]
    MEDIA_TYPE_FIELD_NUMBER: _ClassVar[int]
    data: bytes
    media_type: str
    def __init__(self, data: _Optional[bytes] = ..., media_type: _Optional[str] = ...) -> None: ...

class Content(_message.Message):
    __slots__ = ("text", "image")
    TEXT_FIELD_NUMBER: _ClassVar[int]
    IMAGE_FIELD_NUMBER: _ClassVar[int]
    text: str
    image: ImageData
    def __init__(self, text: _Optional[str] = ..., image: _Optional[_Union[ImageData, _Mapping]] = ...) -> None: ...

class ToolResult(_message.Message):
    __slots__ = ("request", "content", "is_error")
    REQUEST_FIELD_NUMBER: _ClassVar[int]
    CONTENT_FIELD_NUMBER: _ClassVar[int]
    IS_ERROR_FIELD_NUMBER: _ClassVar[int]
    request: int
    content: _containers.RepeatedCompositeFieldContainer[Content]
    is_error: bool
    def __init__(self, request: _Optional[int] = ..., content: _Optional[_Iterable[_Union[Content, _Mapping]]] = ..., is_error: _Optional[bool] = ...) -> None: ...

class Visit(_message.Message):
    __slots__ = ("protocol_version", "cwd", "files", "terminal", "wait")
    PROTOCOL_VERSION_FIELD_NUMBER: _ClassVar[int]
    CWD_FIELD_NUMBER: _ClassVar[int]
    FILES_FIELD_NUMBER: _ClassVar[int]
    TERMINAL_FIELD_NUMBER: _ClassVar[int]
    WAIT_FIELD_NUMBER: _ClassVar[int]
    protocol_version: int
    cwd: str
    files: _containers.RepeatedScalarFieldContainer[str]
    terminal: str
    wait: bool
    def __init__(self, protocol_version: _Optional[int] = ..., cwd: _Optional[str] = ..., files: _Optional[_Iterable[str]] = ..., terminal: _Optional[str] = ..., wait: _Optional[bool] = ...) -> None: ...

class VisitReply(_message.Message):
    __slots__ = ("visited", "done", "exit")
    VISITED_FIELD_NUMBER: _ClassVar[int]
    DONE_FIELD_NUMBER: _ClassVar[int]
    EXIT_FIELD_NUMBER: _ClassVar[int]
    visited: Visited
    done: VisitDone
    exit: Exit
    def __init__(self, visited: _Optional[_Union[Visited, _Mapping]] = ..., done: _Optional[_Union[VisitDone, _Mapping]] = ..., exit: _Optional[_Union[Exit, _Mapping]] = ...) -> None: ...

class Visited(_message.Message):
    __slots__ = ("client",)
    CLIENT_FIELD_NUMBER: _ClassVar[int]
    client: str
    def __init__(self, client: _Optional[str] = ...) -> None: ...

class VisitDone(_message.Message):
    __slots__ = ("ok",)
    OK_FIELD_NUMBER: _ClassVar[int]
    ok: bool
    def __init__(self, ok: _Optional[bool] = ...) -> None: ...
