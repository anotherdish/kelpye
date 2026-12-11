"""Settings the core declares. Plugins read them and set their values.

Code-only Settings are how plugins supply behaviour that varies by Scope,
such as the mode line or indentation.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from pye.interfaces.text.buffer import Buffer
from pye.interfaces.ui.style import Style, StyledRun
from pye.interfaces.ui.prompt import Candidate
from pye.interfaces.config.settings import Setting
from pye.interfaces.ui.view import View

type ModeLine = Callable[[View], tuple[StyledRun, ...]]
type ViewTitle = Callable[[View], tuple[StyledRun, ...]]
type IndentFunction = Callable[[Buffer, int], int | None]
"""Gives the desired indentation column for a line, or None for "no opinion"."""
type CursorShapeName = str
"""``"block"``, ``"bar"`` or ``"underline"``."""
type Ranker = Callable[[str, Sequence[Candidate[Any]]], Sequence[Candidate[Any]]]
"""Filters and orders candidates for the current input."""



def face(name: str, default: Style, doc: str = "") -> Setting[Style]:
    """Declare the face ``name`` as the Setting ``"face.<name>"``. Config
    files give it as a table, e.g. ``{fg = "#ff8800", bold = true}``;
    unknown keys and bad colours are rejected.
    """
    return Setting(f"face.{name}", Style, default, doc, validate=_style_from_config)


def _one_of(value: Any, allowed: tuple[str, ...]) -> Any:
    if value not in allowed:
        raise ValueError(f"must be one of {allowed}")
    return value


def _style_from_config(value: Any) -> Style:
    if isinstance(value, Style):
        return value
    if not isinstance(value, dict):
        raise ValueError("a face is a table of style fields")
    if "inherit" in value:
        value = {**value, "inherit": tuple(value["inherit"])}
    try:
        return Style(**value)
    except TypeError as e:
        raise ValueError(str(e)) from None


# Faces follow the default policy: an untrusted Workspace can't restyle
# text, e.g. to hide code by making it the background colour.
FACE_DEFAULT = face(
    "default",
    Style(fg="#d4d4d4", bg="#1e1e1e"),
    "The base face of Views in the Container tree and the Echo Area. It must set both colours.",
)
FACE_SELECTION = face("selection", Style(reverse=True), "Non-empty Selections.")
FACE_CURSOR_SECONDARY = face(
    "cursor-secondary", Style(reverse=True), "Cursors other than the primary cursor."
)
FACE_MODE_LINE = face("mode-line", Style(reverse=True), "The active View's mode line.")
FACE_MODE_LINE_INACTIVE = face("mode-line-inactive", Style(), "Other Views' mode lines.")
FACE_SEPARATOR = face("separator", Style(), "Lines between Views.")
FACE_TAB = face("tab", Style(), "Tabs and title rows of Views that aren't focused in their Container.")
FACE_TAB_ACTIVE = face("tab-active", Style(reverse=True), "The focused child's tab or title row.")
FACE_FLOAT = face("float", Style(reverse=True), "The default base face of Floating Views.")
FACE_OWNER_LABEL: Setting[Style] = Setting(
    "face.owner-label",
    Style,
    Style(reverse=True, bold=True),
    "The label the core draws on Views and Embeds of a labelled owner, such as an Agent Session. "
    "The core ignores this face anywhere a Plugin or config asks for it.",
    workspace="never",
    validate=_style_from_config,
)
FACE_UNSAFE = face("unsafe", Style(reverse=True), "Characters shown in caret or <U+...> notation.")

CURSOR_SHAPE: Setting[CursorShapeName] = Setting(
    "ui.cursor_shape", str, "block", "The primary cursor's shape.", workspace="always",
    validate=lambda v: _one_of(v, ("block", "bar", "underline")),
)

VIEW_TITLE: Setting[ViewTitle | None] = Setting(
    "ui.view_title", object, None, "Draws a View's tab or title. None: the Buffer's name.", code_only=True
)
MODE_LINE: Setting[ModeLine | None] = Setting(
    "ui.mode_line", object, None, "Draws a View's mode line.", code_only=True
)
MODE_NAME: Setting[str] = Setting(
    "ui.mode_name", str, "", "Short label for the mode line, e.g. 'Python'.", workspace="always"
)
INDENT_FUNCTION: Setting[IndentFunction | None] = Setting(
    "editing.indent_function", object, None, "Computes indentation for a line.", code_only=True
)
PROMPT_RANK: Setting[Ranker | None] = Setting(
    "prompt.rank", object, None, "Filters and orders prompt candidates. None: exact prefix match.", code_only=True
)
PROMPT_MAX_CANDIDATES: Setting[int] = Setting(
    "prompt.max_candidates", int, 200, "The most candidates a prompt keeps after ranking.", workspace="never"
)
FONT_FAMILY: Setting[str] = Setting(
    "ui.font_family", str, "monospace", "The base font. Resolved at USER Scope: one font per Client.", workspace="never"
)
FONT_SIZE: Setting[float] = Setting(
    "ui.font_size", float, 11.0, "The base font's size in points.", workspace="never"
)
TEXT_INPUT_COMMAND: Setting[str] = Setting(
    "input.text_command", str, "insert-text", "Command run with text=... for a Client TextInput.", workspace="never"
)
CLOSE_COMMAND: Setting[str] = Setting(
    "input.close_command", str, "detach-client", "Command run when the user closes a Client's window.", workspace="never"
)
PASS_THROUGH_ESCAPE: Setting[tuple[str, ...]] = Setting(
    "input.pass_through_escape",
    tuple,
    ("C-g",),
    "Key chords that end Pass-through, in parse_keys notation. C-g always does.",
    workspace="never",
)
EMBEDS_MAX_WEB_VIEWS: Setting[int] = Setting(
    "embeds.max_web_views",
    int,
    16,
    "The most Page and Browser instances a Client shows at once. The rest show their text alternative.",
    workspace="never",
)
EMBEDS_MESSAGE_RATE: Setting[int] = Setting(
    "embeds.message_rate",
    int,
    100,
    "The most Page messages a second the core delivers to one owner's handlers. The rest are dropped.",
    workspace="never",
)
FILES_MAX_SIZE: Setting[int] = Setting(
    "files.max_size", int, 50 * 1024 * 1024, "Files larger than this need confirmation to open.", workspace="never"
)
WORKSPACE_MARKERS: Setting[tuple[str, ...]] = Setting(
    "workspace.markers", tuple, (".git", "pyproject.toml", ".pye"), "Files that mark a Workspace root.", workspace="never"
)
EVENTS_MAX_DEPTH: Setting[int] = Setting(
    "events.max_depth", int, 32, "The deepest causal chain delivered.", workspace="never"
)
EVENTS_MAX_FAILURES: Setting[int] = Setting(
    "events.max_failures", int, 5, "Consecutive callback failures before an owner is unsubscribed.", workspace="never"
)
HOSTS: Setting[dict[str, dict[str, Any]]] = Setting(
    "hosts",
    dict,
    {},
    "Host configs by HostId, each with a 'type' handled by a HostFactory.",
    workspace="never",
)
