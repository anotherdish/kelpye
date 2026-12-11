from google.protobuf.internal import containers as _containers
from google.protobuf.internal import enum_type_wrapper as _enum_type_wrapper
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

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

class CursorShape(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    CURSOR_SHAPE_UNSPECIFIED: _ClassVar[CursorShape]
    CURSOR_SHAPE_BLOCK: _ClassVar[CursorShape]
    CURSOR_SHAPE_BAR: _ClassVar[CursorShape]
    CURSOR_SHAPE_UNDERLINE: _ClassVar[CursorShape]
MOUSE_KIND_UNSPECIFIED: MouseKind
MOUSE_KIND_PRESS: MouseKind
MOUSE_KIND_RELEASE: MouseKind
MOUSE_KIND_DRAG: MouseKind
MOUSE_KIND_WHEEL_UP: MouseKind
MOUSE_KIND_WHEEL_DOWN: MouseKind
MOUSE_KIND_WHEEL_LEFT: MouseKind
MOUSE_KIND_WHEEL_RIGHT: MouseKind
CURSOR_SHAPE_UNSPECIFIED: CursorShape
CURSOR_SHAPE_BLOCK: CursorShape
CURSOR_SHAPE_BAR: CursorShape
CURSOR_SHAPE_UNDERLINE: CursorShape

class ClientMsg(_message.Message):
    __slots__ = ("hello", "key", "resize", "paste", "mouse")
    HELLO_FIELD_NUMBER: _ClassVar[int]
    KEY_FIELD_NUMBER: _ClassVar[int]
    RESIZE_FIELD_NUMBER: _ClassVar[int]
    PASTE_FIELD_NUMBER: _ClassVar[int]
    MOUSE_FIELD_NUMBER: _ClassVar[int]
    hello: Hello
    key: KeyEvent
    resize: Resize
    paste: Paste
    mouse: MouseEvent
    def __init__(self, hello: _Optional[_Union[Hello, _Mapping]] = ..., key: _Optional[_Union[KeyEvent, _Mapping]] = ..., resize: _Optional[_Union[Resize, _Mapping]] = ..., paste: _Optional[_Union[Paste, _Mapping]] = ..., mouse: _Optional[_Union[MouseEvent, _Mapping]] = ...) -> None: ...

class Hello(_message.Message):
    __slots__ = ("protocol_version", "client_name", "width", "height", "kitty_keys", "colors", "dark")
    PROTOCOL_VERSION_FIELD_NUMBER: _ClassVar[int]
    CLIENT_NAME_FIELD_NUMBER: _ClassVar[int]
    WIDTH_FIELD_NUMBER: _ClassVar[int]
    HEIGHT_FIELD_NUMBER: _ClassVar[int]
    KITTY_KEYS_FIELD_NUMBER: _ClassVar[int]
    COLORS_FIELD_NUMBER: _ClassVar[int]
    DARK_FIELD_NUMBER: _ClassVar[int]
    protocol_version: int
    client_name: str
    width: int
    height: int
    kitty_keys: bool
    colors: int
    dark: bool
    def __init__(self, protocol_version: _Optional[int] = ..., client_name: _Optional[str] = ..., width: _Optional[int] = ..., height: _Optional[int] = ..., kitty_keys: _Optional[bool] = ..., colors: _Optional[int] = ..., dark: _Optional[bool] = ...) -> None: ...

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
    __slots__ = ("kind", "row", "col", "button", "modifiers")
    KIND_FIELD_NUMBER: _ClassVar[int]
    ROW_FIELD_NUMBER: _ClassVar[int]
    COL_FIELD_NUMBER: _ClassVar[int]
    BUTTON_FIELD_NUMBER: _ClassVar[int]
    MODIFIERS_FIELD_NUMBER: _ClassVar[int]
    kind: MouseKind
    row: int
    col: int
    button: int
    modifiers: int
    def __init__(self, kind: _Optional[_Union[MouseKind, str]] = ..., row: _Optional[int] = ..., col: _Optional[int] = ..., button: _Optional[int] = ..., modifiers: _Optional[int] = ...) -> None: ...

class Resize(_message.Message):
    __slots__ = ("width", "height")
    WIDTH_FIELD_NUMBER: _ClassVar[int]
    HEIGHT_FIELD_NUMBER: _ClassVar[int]
    width: int
    height: int
    def __init__(self, width: _Optional[int] = ..., height: _Optional[int] = ...) -> None: ...

class Paste(_message.Message):
    __slots__ = ("text",)
    TEXT_FIELD_NUMBER: _ClassVar[int]
    text: str
    def __init__(self, text: _Optional[str] = ...) -> None: ...

class ServerMsg(_message.Message):
    __slots__ = ("welcome", "frame", "clipboard", "exit")
    WELCOME_FIELD_NUMBER: _ClassVar[int]
    FRAME_FIELD_NUMBER: _ClassVar[int]
    CLIPBOARD_FIELD_NUMBER: _ClassVar[int]
    EXIT_FIELD_NUMBER: _ClassVar[int]
    welcome: Welcome
    frame: Frame
    clipboard: Clipboard
    exit: Exit
    def __init__(self, welcome: _Optional[_Union[Welcome, _Mapping]] = ..., frame: _Optional[_Union[Frame, _Mapping]] = ..., clipboard: _Optional[_Union[Clipboard, _Mapping]] = ..., exit: _Optional[_Union[Exit, _Mapping]] = ...) -> None: ...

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

class Exit(_message.Message):
    __slots__ = ("reason",)
    REASON_FIELD_NUMBER: _ClassVar[int]
    reason: str
    def __init__(self, reason: _Optional[str] = ...) -> None: ...

class Style(_message.Message):
    __slots__ = ("fg", "bg", "bold", "italic", "underline", "reverse")
    FG_FIELD_NUMBER: _ClassVar[int]
    BG_FIELD_NUMBER: _ClassVar[int]
    BOLD_FIELD_NUMBER: _ClassVar[int]
    ITALIC_FIELD_NUMBER: _ClassVar[int]
    UNDERLINE_FIELD_NUMBER: _ClassVar[int]
    REVERSE_FIELD_NUMBER: _ClassVar[int]
    fg: str
    bg: str
    bold: bool
    italic: bool
    underline: bool
    reverse: bool
    def __init__(self, fg: _Optional[str] = ..., bg: _Optional[str] = ..., bold: _Optional[bool] = ..., italic: _Optional[bool] = ..., underline: _Optional[bool] = ..., reverse: _Optional[bool] = ...) -> None: ...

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
    __slots__ = ("number", "runs", "gutter")
    NUMBER_FIELD_NUMBER: _ClassVar[int]
    RUNS_FIELD_NUMBER: _ClassVar[int]
    GUTTER_FIELD_NUMBER: _ClassVar[int]
    number: int
    runs: _containers.RepeatedCompositeFieldContainer[Run]
    gutter: _containers.RepeatedCompositeFieldContainer[Run]
    def __init__(self, number: _Optional[int] = ..., runs: _Optional[_Iterable[_Union[Run, _Mapping]]] = ..., gutter: _Optional[_Iterable[_Union[Run, _Mapping]]] = ...) -> None: ...

class ModeLine(_message.Message):
    __slots__ = ("runs",)
    RUNS_FIELD_NUMBER: _ClassVar[int]
    runs: _containers.RepeatedCompositeFieldContainer[Run]
    def __init__(self, runs: _Optional[_Iterable[_Union[Run, _Mapping]]] = ...) -> None: ...

class ViewFrame(_message.Message):
    __slots__ = ("view", "area", "base", "lines", "gutter_width", "mode_line")
    VIEW_FIELD_NUMBER: _ClassVar[int]
    AREA_FIELD_NUMBER: _ClassVar[int]
    BASE_FIELD_NUMBER: _ClassVar[int]
    LINES_FIELD_NUMBER: _ClassVar[int]
    GUTTER_WIDTH_FIELD_NUMBER: _ClassVar[int]
    MODE_LINE_FIELD_NUMBER: _ClassVar[int]
    view: str
    area: Rect
    base: int
    lines: _containers.RepeatedCompositeFieldContainer[Line]
    gutter_width: int
    mode_line: ModeLine
    def __init__(self, view: _Optional[str] = ..., area: _Optional[_Union[Rect, _Mapping]] = ..., base: _Optional[int] = ..., lines: _Optional[_Iterable[_Union[Line, _Mapping]]] = ..., gutter_width: _Optional[int] = ..., mode_line: _Optional[_Union[ModeLine, _Mapping]] = ...) -> None: ...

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

class Frame(_message.Message):
    __slots__ = ("frame_id", "last_input_seq", "styles", "views", "echo", "active", "bars", "floats", "cursor")
    FRAME_ID_FIELD_NUMBER: _ClassVar[int]
    LAST_INPUT_SEQ_FIELD_NUMBER: _ClassVar[int]
    STYLES_FIELD_NUMBER: _ClassVar[int]
    VIEWS_FIELD_NUMBER: _ClassVar[int]
    ECHO_FIELD_NUMBER: _ClassVar[int]
    ACTIVE_FIELD_NUMBER: _ClassVar[int]
    BARS_FIELD_NUMBER: _ClassVar[int]
    FLOATS_FIELD_NUMBER: _ClassVar[int]
    CURSOR_FIELD_NUMBER: _ClassVar[int]
    frame_id: int
    last_input_seq: int
    styles: _containers.RepeatedCompositeFieldContainer[Style]
    views: _containers.RepeatedCompositeFieldContainer[ViewFrame]
    echo: ViewFrame
    active: str
    bars: _containers.RepeatedCompositeFieldContainer[Bar]
    floats: _containers.RepeatedCompositeFieldContainer[ViewFrame]
    cursor: Cursor
    def __init__(self, frame_id: _Optional[int] = ..., last_input_seq: _Optional[int] = ..., styles: _Optional[_Iterable[_Union[Style, _Mapping]]] = ..., views: _Optional[_Iterable[_Union[ViewFrame, _Mapping]]] = ..., echo: _Optional[_Union[ViewFrame, _Mapping]] = ..., active: _Optional[str] = ..., bars: _Optional[_Iterable[_Union[Bar, _Mapping]]] = ..., floats: _Optional[_Iterable[_Union[ViewFrame, _Mapping]]] = ..., cursor: _Optional[_Union[Cursor, _Mapping]] = ...) -> None: ...
