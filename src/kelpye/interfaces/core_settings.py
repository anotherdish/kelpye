"""Settings the core declares. Plugins read them and set their values.

Code-only Settings are how plugins supply behaviour that varies by Scope,
such as the mode line or indentation.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from types import MappingProxyType
from typing import Any, Literal

from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.ui.style import Style, StyledRun
from kelpye.interfaces.ui.keymap import KeyState, parse_keys
from kelpye.interfaces.ui.prompt import Candidate
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.runtime.agent_permissions import Policy
from kelpye.interfaces.ui.view import PLACEMENTS, Placement, View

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
    unknown keys and bad colours are rejected. Read per View, so a View,
    Buffer, directory or Buffer Type can restyle it.
    """
    return Setting(f"face.{name}", Style, default, doc, read_at="view", validate=_style_from_config)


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
    read_at="global",
    validate=_style_from_config,
)
FACE_UNSAFE = face("unsafe", Style(reverse=True), "Characters shown in caret or <U+...> notation.")

# View chrome (ui/chrome.py): an Outline's colour is its face's resolved fg.
FACE_VIEW_BORDER = face("view-border", Style(fg="#3c3c3c"), "Outlines of Views that aren't active.")
FACE_VIEW_BORDER_ACTIVE = face(
    "view-border-active", Style(inherit=("view-border",), fg="#569cd6"), "The active View's Outline."
)
FACE_VIEW_BORDER_AGENT: Setting[Style] = Setting(
    "face.view-border-agent",
    Style,
    Style(fg="#d7ba7d"),
    "The Outline of a View with a sub-owner such as an Agent Session, focused or not (ui/chrome.py: the "
    "agent floor). Only its GLOBAL value counts.",
    read_at="global",
    validate=_style_from_config,
)


def _cells_pair(value: Any) -> tuple[int, int]:
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        raise ValueError("must be [columns, rows]")
    return _int_in(value[0], 0, 4), _int_in(value[1], 0, 4)


VIEW_GAP: Setting[tuple[int, int]] = Setting(
    "ui.view.gap", tuple, (1, 0),
    "[columns, rows] between neighbouring Views of a split, 0 to 4 each (ui/chrome.py).",
    read_at="global", validate=_cells_pair,
)
VIEW_MARGIN: Setting[tuple[int, int]] = Setting(
    "ui.view.margin", tuple, (0, 0),
    "[columns, rows] between the Container tree and the window's edges, 0 to 4 each.",
    read_at="global", validate=_cells_pair,
)
VIEW_PADDING: Setting[tuple[int, int]] = Setting(
    "ui.view.padding", tuple, (0, 0),
    "[columns, rows] between a View's edges and its text, 0 to 4 each. Header rows and the mode line "
    "keep the View's full width. It shrinks so the text keeps at least one column and row.",
    read_at="view", workspace="always", validate=_cells_pair,
)
VIEW_BORDER: Setting[int] = Setting(
    "ui.view.border", int, 0,
    "Width in logical pixels, 0 to 4, of the Outline drawn just inside a View's edges; 0 draws none. "
    "A View with a sub-owner such as an Agent Session always gets at least 1 (ui/chrome.py: the agent floor).",
    read_at="view", workspace="always", validate=lambda v: _int_in(v, 0, 4),
)
VIEW_RADIUS: Setting[int] = Setting(
    "ui.view.radius", int, 0,
    "Corner radius in logical pixels, 0 to 24, of a View's background and Outline.",
    read_at="view", workspace="always", validate=lambda v: _int_in(v, 0, 24),
)
VIEW_CHROME: Setting[bool] = Setting(
    "ui.view.chrome", bool, True,
    "Whether a View gets padding, an Outline and rounding; off, it is a plain rectangle, e.g. a tab bar. "
    "A View with a sub-owner such as an Agent Session keeps its Outline either way.",
    read_at="view", workspace="always",
)

# The 16 ANSI colours of Terminal Embeds (ui/embed.py), xterm's by default.
_ANSI = ("#000000", "#cd0000", "#00cd00", "#cdcd00", "#0000ee", "#cd00cd", "#00cdcd", "#e5e5e5",
         "#7f7f7f", "#ff0000", "#00ff00", "#ffff00", "#5c5cff", "#ff00ff", "#00ffff", "#ffffff")
FACE_TERMINAL_ANSI: tuple[Setting[Style], ...] = tuple(
    face(f"terminal.ansi-{n}", Style(fg=c), f"ANSI colour {n} in terminals: its fg is used for that colour as fg or bg.")
    for n, c in enumerate(_ANSI)
)
FACE_TERMINAL_LINK = face("terminal.link", Style(underline=True), "Hyperlinks in terminals, drawn over their own style.")

CURSOR_SHAPE: Setting[CursorShapeName] = Setting(
    "ui.cursor_shape", str, "block", "The primary cursor's shape.", read_at="view", workspace="always",
    validate=lambda v: _one_of(v, ("block", "bar", "underline", "block-within")),
)

CURSOR_SHAPE_BY_STATE: Setting[dict[str, CursorShapeName]] = Setting(
    "ui.cursor_shape_by_state", dict, {},
    "The primary cursor's shape for each View Key State, e.g. {insert = 'bar'}; other states use ui.cursor_shape.",
    read_at="view", workspace="always", validate=_shapes_by_state,
)

TAB_WIDTH: Setting[int] = Setting(
    "ui.tab_width", int, 8, "Columns between tab stops where tabs are drawn, 1 to 16.", read_at="buffer",
    workspace="always",
    validate=lambda v: _int_in(v, 1, 16),
)

VIEW_TITLE: Setting[ViewTitle | None] = Setting(
    "ui.view_title", object, None, "Draws a View's tab or title. None: the Buffer's name.", read_at="view",
    code_only=True
)
MODE_LINE: Setting[ModeLine | None] = Setting(
    "ui.mode_line", object, None, "Draws a View's mode line.", read_at="view", code_only=True
)
SHOW_MODE_LINE: Setting[bool] = Setting(
    "ui.show_mode_line", bool, True,
    "Whether a View in the Container tree draws a mode line; without one its row shows text. A View that "
    "shows an Owner Label keeps a label row at its top instead, so a sub-owner's View is never unlabelled. "
    "Floating Views and the prompt View have no mode line either way.",
    read_at="view", workspace="trusted",
)
FOCUSABLE: Setting[bool] = Setting(
    "ui.focusable", bool, True,
    "Whether a View can be focused (ui/view.py Layout): one that can't, such as a tab bar, is skipped by focus "
    "movement, never becomes active while a focusable View exists and draws no cursor, but its mouse keys "
    "still act on it. The prompt View ignores it.",
    read_at="view", workspace="never",
)
DEDICATED: Setting[bool] = Setting(
    "ui.dedicated", bool, False,
    "Whether a View keeps its Buffer: showing another Buffer in it raises ViewDedicated (ui/view.py), closing "
    "its Buffer closes it, and commands that close other Views leave it. The prompt View ignores it.",
    read_at="view", workspace="never",
)


def _command_names(value: Any) -> frozenset[str]:
    from kelpye.interfaces.runtime.command import check_command_name

    if isinstance(value, str) or not isinstance(value, (list, tuple, set, frozenset)) or len(value) > 1024:
        raise ValueError("expected a list of at most 1024 command names")
    for name in value:
        try:
            check_command_name(name)
        except TypeError as e:
            raise ValueError(str(e)) from None
    return frozenset(value)


COMMANDS_DISABLED: Setting[frozenset[str]] = Setting(
    "commands.disabled", frozenset, frozenset(),
    "Commands unavailable here (runtime/command.py Commands.unavailable): hidden from M-x, which-key and agents, "
    "and refused when run. Merged: the union of every Scope's winning value along the path (the user's beats a "
    "Plugin's at one Scope), so setting it at a Scope adds to what outer Scopes disable, and the user can "
    "re-enable at a Scope what a Plugin disabled there.",
    read_at="view", validate=_command_names, merge=True,
)
INDENT_FUNCTION: Setting[IndentFunction | None] = Setting(
    "editing.indent_function", object, None, "Computes indentation for a line.", read_at="buffer",
    code_only=True
)
PROMPT_RANK: Setting[Ranker | None] = Setting(
    "prompt.rank", object, None, "Filters and orders prompt candidates. None: exact prefix match.", read_at="view",
    code_only=True
)
TYPE_FILES: Setting[Mapping[str, str]] = Setting(
    "buffers.type_files", object, MappingProxyType({}),
    "File-name glob to file type name, e.g. {'*.tpl' = 'html'}, tried in order before Plugins' rules. Read at "
    "the file's directory. Merged along that directory's path: the innermost directory's globs first, then each "
    "ancestor's, then GLOBAL's; an inner table's entry for a glob wins. Names that aren't registered file types "
    "are skipped.",
    read_at="directory", validate=_type_files, merge=True,
)
INITIAL_KEY_STATE: Setting[KeyState | None] = Setting(
    "keys.initial_state", object, None,
    "The Key State a View takes, read at its Scope path, when it is created, shows another Buffer "
    "or its Buffer's type changes. None: no Key State.",
    read_at="view", code_only=True, validate=lambda v: _key_state_or_none(v),
)
PROMPT_MAX_CANDIDATES: Setting[int] = Setting(
    "prompt.max_candidates", int, 200, "The most candidates a prompt keeps after ranking.", read_at="global"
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
    "usual. follow: a call naming a View focuses it first, and focus stays where the run leaves it; follow "
    "never focuses an unfocusable View (ui.focusable).",
    read_at="global", validate=lambda v: _one_of(v, ("keep", "follow")),
)
AGENT_FEED_SIZE: Setting[int] = Setting(
    "agent_session.feed_size", int, 1000, "Records each Agent Session's Event Feed holds, 100 to 100000.",
    read_at="global", validate=_feed_size,
)


def _permission_rules(value: Any) -> Mapping[str, Policy]:
    """``agent.permissions``: a mapping of keys (a Permission name, or a prefix ending
    in ``*``; see ``runtime/agent_permissions.py``) to "allow", "prompt" or "deny".
    Returns a read-only copy; raises ValueError."""
    from kelpye.implementations.core.agent_permissions import check_rules

    return check_rules(value)


AGENT_PERMISSIONS: Setting[Mapping[str, Policy]] = Setting(
    "agent.permissions", Mapping, MappingProxyType({"*": "prompt"}),
    "What Agent Sessions may do (runtime/agent_permissions.py): Permission names, or prefixes ending in *, mapped to "
    '"allow", "prompt" or "deny"; an exact name beats any prefix, the longest prefix wins, and an unmatched '
    "Permission is prompt. Set it with api.values.update in init.py to change single entries.",
    read_at="global", user_only=True, validate=_permission_rules,
)

FONT_FAMILY: Setting[str] = Setting(
    "ui.font_family", str, "monospace", "The base font. One font per Client.", read_at="global"
)
FONT_SIZE: Setting[float] = Setting(
    "ui.font_size", float, 11.0, "The base font's size in points.", read_at="global"
)
INITIAL_SIZE: Setting[tuple[int, int]] = Setting(
    "ui.initial_size", tuple, (100, 36),
    "Columns and rows of a new Client window, before the user resizes it.",
    read_at="global", validate=_window_size,
)
def _visit_keys(value: Any) -> dict[str, str]:
    if not isinstance(value, Mapping) or len(value) > 16:
        raise ValueError("a table of at most 16 keys = command names")
    for keys, name in value.items():
        if not isinstance(keys, str) or not isinstance(name, str) or not name:
            raise ValueError("a table of keys = command names")
        parse_keys(keys)
    return dict(value)


VISIT_PLACEMENT: Setting[Placement] = Setting(
    "visit.placement", str, "other",
    "Where a Visit (kelpye FILE from outside the window, ui/visit.py) shows its first file, relative to the "
    "terminal's View or else the most recently focused one: other (another View, split right if there is "
    "none), replace (that View), tab, or a new View right, below, left or above. A file already shown is "
    "focused there instead.",
    read_at="view", validate=lambda v: _one_of(v, PLACEMENTS),
)
VISIT_KEYS: Setting[dict[str, str]] = Setting(
    "visit.keys", dict, {"C-c C-c": "visit-done", "C-c C-k": "visit-abort"},
    "Keys bound at a Buffer while a Visit waits for it (kelpye --wait, e.g. for git commit): visit-done saves, "
    "closes and finishes it; visit-abort closes it unsaved and aborts.",
    read_at="global", validate=_visit_keys,
)
CLOSE_COMMAND: Setting[str] = Setting(
    "input.close_command", str, "close-window", "Command run when the user closes a Client's window.", read_at="global"
)
PASS_THROUGH_ESCAPE: Setting[tuple[str, ...]] = Setting(
    "input.pass_through_escape",
    tuple,
    ("C-g",),
    "Key chords that end Pass-through, in parse_keys notation. C-g always does.",
    read_at="global",
)
EMBEDS_MAX_WEB_VIEWS: Setting[int] = Setting(
    "embeds.max_web_views",
    int,
    16,
    "The most Page and Browser instances a Client shows at once. The rest show their text alternative.",
    read_at="global",
)
EMBEDS_MESSAGE_RATE: Setting[int] = Setting(
    "embeds.message_rate",
    int,
    100,
    "The most Page messages a second the core delivers to one owner's handlers. The rest are dropped.",
    read_at="global",
)
FILES_MAX_SIZE: Setting[int] = Setting(
    "files.max_size", int, 50 * 1024 * 1024, "Files larger than this need confirmation to open.", read_at="global"
)
WORKSPACE_MARKERS: Setting[tuple[str, ...]] = Setting(
    "workspace.markers", tuple, (".git", "pyproject.toml", ".kelpye"), "Files that mark a Workspace root.", read_at="global"
)
SCOPE_CONFIG_FILES: Setting[Literal["all", "nearest"]] = Setting(
    "scope.config_files", str, "all",
    "Which directories' .kelpye/settings.toml are read for a file Buffer (hosts/workspace.py): all, every "
    "ancestor of its directory; nearest, only the nearest file at or above its directory. Scope paths hold "
    "every ancestor either way, so values the user sets at any directory still apply.",
    read_at="global", validate=lambda v: _one_of(v, ("all", "nearest")),
)
EVENTS_MAX_DEPTH: Setting[int] = Setting(
    "events.max_depth", int, 32, "The deepest causal chain delivered.", read_at="global"
)
EVENTS_MAX_FAILURES: Setting[int] = Setting(
    "events.max_failures", int, 5, "Consecutive callback failures before an owner is unsubscribed.", read_at="global"
)
PROFILE_MAX_SPANS: Setting[int] = Setting(
    "profile.max_spans", int, 100_000, "The most span records kept while profiling; older ones are dropped.", read_at="global"
)
HOSTS: Setting[dict[str, dict[str, Any]]] = Setting(
    "hosts",
    dict,
    {},
    "Host configs by HostId, each with a 'type' handled by a HostFactory.",
    read_at="global",
)
