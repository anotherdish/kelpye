"""Settings the core declares. Plugins read them and set their values.

Code-only Settings are how plugins supply behaviour that varies by Scope,
such as the mode line or indentation.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from types import MappingProxyType
from typing import Any

from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.ui.style import Style, StyledRun
from kelpye.interfaces.ui.keymap import KeyState
from kelpye.interfaces.ui.prompt import Candidate
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.runtime.agent_scopes import Policy
from kelpye.interfaces.ui.view import View

type ModeLine = Callable[[View], tuple[StyledRun, ...]]
type ViewTitle = Callable[[View], tuple[StyledRun, ...]]
type IndentFunction = Callable[[Buffer, int], int | None]
"""Gives the desired indentation column for a line, or None for "no opinion"."""
type CursorShapeName = str
"""``"block"``, ``"bar"``, ``"underline"`` or ``"block-within"``: a block
drawn on the character just inside a non-empty Selection at its head, so it
sits on the last selected character (a vim-style visual selection). For a
cursor it is a block. Clients only ever receive the first three."""
type Ranker = Callable[[str, Sequence[Candidate[Any]], int], Sequence[Candidate[Any]]]
"""``rank(input, candidates, limit)``: at most ``limit`` of ``candidates``
that match ``input``, best first. Each returned candidate is one of
``candidates`` or a copy of it (``dataclasses.replace``) with ``positions``
set, so positions are only computed for what is kept."""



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


def _shapes_by_state(value: Any) -> dict[str, str]:
    if not isinstance(value, dict) or len(value) > 64:
        raise ValueError("expected a table of at most 64 Key States")
    for state, shape in value.items():
        if not isinstance(state, str) or not 0 < len(state) <= 32:
            raise ValueError(f"invalid Key State: {state!r}")
        _one_of(shape, ("block", "bar", "underline", "block-within"))
    return dict(value)


def _key_state_or_none(value: Any) -> KeyState | None:
    if value is not None and not isinstance(value, KeyState):
        raise ValueError("expected a KeyState or None")
    return value


def _type_files(value: Any) -> Mapping[str, str]:
    if not isinstance(value, Mapping) or len(value) > 256:
        raise ValueError("expected a table of at most 256 {glob = type name} entries")
    for glob, name in value.items():
        if not isinstance(glob, str) or not glob or "/" in glob or len(glob) > 256:
            raise ValueError(f"invalid file-name glob: {glob!r:.60}")
        if not isinstance(name, str) or not name:
            raise ValueError(f"invalid Buffer Type name for {glob!r:.60}")
    return MappingProxyType(dict(value))


def _int_in(value: Any, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"must be an integer from {low} to {high}")
    return value


def _window_size(value: Any) -> tuple[int, int]:
    from kelpye.interfaces.ui.client import MAX_COLS, MAX_ROWS

    if not isinstance(value, (tuple, list)) or len(value) != 2:
        raise ValueError("must be [columns, rows]")
    return _int_in(value[0], 20, MAX_COLS), _int_in(value[1], 5, MAX_ROWS)


def _style_from_config(value: Any) -> Style:
    if isinstance(value, Style):
        return value
    if not isinstance(value, dict):
        raise ValueError("a face is a table of style fields")
    fields: dict[str, Any] = dict(value)
    if "inherit" in fields:
        fields["inherit"] = tuple(fields["inherit"])
    try:
        return Style(**fields)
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
    "The Owner Label the core draws on the Views, Embeds, messages and prompts of a sub-owner such as an Agent Session. "
    "The core ignores this face anywhere a Plugin or config asks for it.",
    workspace="never",
    validate=_style_from_config,
)
FACE_UNSAFE = face("unsafe", Style(reverse=True), "Characters shown in caret or <U+...> notation.")

# The 16 ANSI colours of Terminal Embeds (ui/embed.py), xterm's by default.
_ANSI = ("#000000", "#cd0000", "#00cd00", "#cdcd00", "#0000ee", "#cd00cd", "#00cdcd", "#e5e5e5",
         "#7f7f7f", "#ff0000", "#00ff00", "#ffff00", "#5c5cff", "#ff00ff", "#00ffff", "#ffffff")
FACE_TERMINAL_ANSI: tuple[Setting[Style], ...] = tuple(
    face(f"terminal.ansi-{n}", Style(fg=c), f"ANSI colour {n} in terminals: its fg is used for that colour as fg or bg.")
    for n, c in enumerate(_ANSI)
)
FACE_TERMINAL_LINK = face("terminal.link", Style(underline=True), "Hyperlinks in terminals, drawn over their own style.")

CURSOR_SHAPE: Setting[CursorShapeName] = Setting(
    "ui.cursor_shape", str, "block", "The primary cursor's shape.", workspace="always",
    validate=lambda v: _one_of(v, ("block", "bar", "underline", "block-within")),
)

CURSOR_SHAPE_BY_STATE: Setting[dict[str, CursorShapeName]] = Setting(
    "ui.cursor_shape_by_state", dict, {},
    "The primary cursor's shape for each View Key State, e.g. {insert = 'bar'}; other states use ui.cursor_shape.",
    workspace="always", validate=_shapes_by_state,
)

TAB_WIDTH: Setting[int] = Setting(
    "ui.tab_width", int, 8, "Columns between tab stops where tabs are drawn, 1 to 16.", workspace="always",
    validate=lambda v: _int_in(v, 1, 16),
)

VIEW_TITLE: Setting[ViewTitle | None] = Setting(
    "ui.view_title", object, None, "Draws a View's tab or title. None: the Buffer's name.", code_only=True
)
MODE_LINE: Setting[ModeLine | None] = Setting(
    "ui.mode_line", object, None, "Draws a View's mode line.", code_only=True
)
INDENT_FUNCTION: Setting[IndentFunction | None] = Setting(
    "editing.indent_function", object, None, "Computes indentation for a line.", code_only=True
)
PROMPT_RANK: Setting[Ranker | None] = Setting(
    "prompt.rank", object, None, "Filters and orders prompt candidates. None: exact prefix match.", code_only=True
)
TYPE_FILES: Setting[Mapping[str, str]] = Setting(
    "buffers.type_files", object, MappingProxyType({}),
    "File-name glob to file type name, e.g. {'*.tpl' = 'html'}, tried before Plugins' rules. Tables merge "
    "along a file Buffer's Scope path: globs of the most specific Scope first, each table in its own order. "
    "Names that aren't registered file types are skipped.",
    validate=_type_files,
)
INITIAL_KEY_STATE: Setting[KeyState | None] = Setting(
    "keys.initial_state", object, None,
    "The Key State a View takes, read at its Scope path, when it is created, shows another Buffer "
    "or its Buffer's type changes. None: no Key State.",
    code_only=True, validate=lambda v: _key_state_or_none(v),
)
PROMPT_MAX_CANDIDATES: Setting[int] = Setting(
    "prompt.max_candidates", int, 200, "The most candidates a prompt keeps after ranking.", workspace="never"
)
def _feed_size(value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError("expected an integer")
    return _int_in(value, 100, 100_000)


AGENT_FOCUS: Setting[str] = Setting(
    "agent_session.focus", str, "keep",
    "Whether an Agent Session's tool call moves a Client's focus (runtime/agent.py). keep: a call naming a "
    "View targets it without focusing it, and if the run moves focus elsewhere, focus returns once the run "
    "settles unless the user moved it meanwhile; a Prompt the run opens takes focus and gives it back as "
    "usual. follow: a call naming a View focuses it first, and focus stays where the run leaves it.",
    workspace="never", validate=lambda v: _one_of(v, ("keep", "follow")),
)
AGENT_FEED_SIZE: Setting[int] = Setting(
    "agent_session.feed_size", int, 1000, "Records each Agent Session's Event Feed holds, 100 to 100000.",
    workspace="never", validate=_feed_size,
)
def _scope_rules(value: Any) -> Mapping[str, Policy]:
    """``agent.scopes``: a mapping of keys (a Scope name, or a prefix ending
    in ``*``; see ``runtime/agent_scopes.py``) to "allow", "prompt" or "deny".
    Returns a read-only copy; raises ValueError."""
    from kelpye.implementations.core.agent_scopes import check_rules

    return check_rules(value)


AGENT_SCOPES: Setting[Mapping[str, Policy]] = Setting(
    "agent.scopes", Mapping, MappingProxyType({"*": "prompt"}),
    "What Agent Sessions may do (runtime/agent_scopes.py): Scope names, or prefixes ending in *, mapped to "
    '"allow", "prompt" or "deny"; an exact name beats any prefix, the longest prefix wins, and an unmatched '
    "Scope is prompt. Set it with api.values.update in init.py to change single entries.",
    workspace="never", user_only=True, validate=_scope_rules,
)

FONT_FAMILY: Setting[str] = Setting(
    "ui.font_family", str, "monospace", "The base font. Resolved at USER Scope: one font per Client.", workspace="never"
)
FONT_SIZE: Setting[float] = Setting(
    "ui.font_size", float, 11.0, "The base font's size in points.", workspace="never"
)
INITIAL_SIZE: Setting[tuple[int, int]] = Setting(
    "ui.initial_size", tuple, (100, 36),
    "Columns and rows of a new Client window, before the user resizes it. Resolved at USER Scope.",
    workspace="never", validate=_window_size,
)
CLOSE_COMMAND: Setting[str] = Setting(
    "input.close_command", str, "close-window", "Command run when the user closes a Client's window.", workspace="never"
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
    "workspace.markers", tuple, (".git", "pyproject.toml", ".kelpye"), "Files that mark a Workspace root.", workspace="never"
)
EVENTS_MAX_DEPTH: Setting[int] = Setting(
    "events.max_depth", int, 32, "The deepest causal chain delivered.", workspace="never"
)
EVENTS_MAX_FAILURES: Setting[int] = Setting(
    "events.max_failures", int, 5, "Consecutive callback failures before an owner is unsubscribed.", workspace="never"
)
PROFILE_MAX_SPANS: Setting[int] = Setting(
    "profile.max_spans", int, 100_000, "The most span records kept while profiling; older ones are dropped.", workspace="never"
)
HOSTS: Setting[dict[str, dict[str, Any]]] = Setting(
    "hosts",
    dict,
    {},
    "Host configs by HostId, each with a 'type' handled by a HostFactory.",
    workspace="never",
)
