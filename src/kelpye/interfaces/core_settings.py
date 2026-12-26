"""Settings the core declares. Plugins read them and set their values.

Code-only Settings are how plugins supply behaviour that varies by Scope,
such as the mode line or indentation.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from types import MappingProxyType
from typing import Any, Literal

from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.ui.style import HEX_COLOUR, PALETTE_KEY, PaletteKey, Style, StyledRun
from kelpye.interfaces.ui.keymap import parse_keys
from kelpye.interfaces.ui.view_type import INPUT, ViewType
from kelpye.interfaces.ui.prompt import Candidate
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.runtime.agent_permissions import PermissionKey, Policy
from kelpye.interfaces.runtime.agent_sessions import SERVER_NAME, AgentServer
from kelpye.interfaces.runtime.provider import DisabledProvider
from kelpye.interfaces.runtime.requirement import UpdatePolicy
from kelpye.interfaces.runtime.trace import LABEL
from kelpye.interfaces.ui.view import PLACEMENTS, Placement, Region, View, Wrap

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
and ``detail_positions`` set, so positions are only computed for what is kept.
A ranker may ignore ``Candidate.match_detail`` and match labels only."""



def face(name: str, default: Style, doc: str = "") -> Setting[Style]:
    """Declare the face ``name`` as the Setting ``"face.<name>"``. Config
    files give it as a table, e.g. ``{fg = "#ff8800", bold = true}`` or
    ``{fg = "orange"}`` for a palette key (``style_from_config``); unknown
    keys and bad colours are rejected. Read per View, so a View,
    Buffer, directory or Buffer Type can restyle it.
    """
    return Setting(f"face.{name}", Style, default, doc, read_at="view", validate=style_from_config)


def _one_of(value: Any, allowed: tuple[str, ...]) -> Any:
    if value not in allowed:
        raise ValueError(f"must be one of {allowed}")
    return value


def _initial_view_types(value: Any) -> Mapping[ViewType, ViewType | None]:
    if not isinstance(value, Mapping):
        raise ValueError("expected a table of {family: ViewType or None}")  # noqa: TRY004 - a bad value, not a bad call
    for family, type in value.items():
        if not isinstance(family, ViewType) or family.parent is not None:
            raise ValueError(f"{family!r:.60} isn't a family: use the root of a ViewType's lineage")
        if type is not None and (not isinstance(type, ViewType) or type.family != family):
            raise ValueError(f"{type!r:.60} isn't a ViewType of the {family.name} family, or None")
    return MappingProxyType(dict(value))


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


def style_from_config(value: Any) -> Style:
    """A ``Style`` from a config table such as ``{fg = "blue", bold = true}``
    (or a ``Style``, returned as is). Colours are ``"#rrggbb"`` or palette
    keys; unknown keys, bad colours and bad flags raise ValueError. Every
    face's validator, and themes' ``[faces.<face>]`` tables, use it.
    """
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


def _hex_style(value: Any) -> Style:
    """``style_from_config``, hex colours only: the core-only faces never
    follow the palette, so no palette can hide them."""
    style = style_from_config(value)
    for colour in (style.fg, style.bg):
        if colour is not None and not HEX_COLOUR.match(colour):
            raise ValueError(f"this face takes only #rrggbb colours, not {colour!r:.40}")
    return style


# --- the palette ----------------------------------------------------------------------------------

CORE_PALETTE_KEYS: tuple[PaletteKey, ...] = (
    "base-0", "base-1", "base-2", "base-3", "base-4", "base-5", "base-6", "base-7",
    "red", "orange", "yellow", "green", "cyan", "blue", "purple", "magenta",
)
"""The keys the core's faces are built on, and every theme defines. ``base-0``
to ``base-7`` run from the background to the strongest foreground: ``base-0``
is the background, ``base-1`` raised surfaces, ``base-2`` highlights and
borders, ``base-3`` muted text, ``base-5`` the foreground. A light theme
runs them light to dark. Plugins and themes may add keys of their own."""

MAX_PALETTE_KEYS = 64
"""The most keys one owner's ``ui.palette`` value may hold."""

DEFAULT_PALETTE: Mapping[PaletteKey, str] = MappingProxyType({
    "base-0": "#1e1e1e", "base-1": "#252526", "base-2": "#3c3c3c", "base-3": "#808080",
    "base-4": "#a0a0a0", "base-5": "#d4d4d4", "base-6": "#e8e8e8", "base-7": "#ffffff",
    "red": "#f44747", "orange": "#ce9178", "yellow": "#dcdcaa", "green": "#6a9955",
    "cyan": "#4ec9b0", "blue": "#569cd6", "purple": "#c586c0", "magenta": "#d670d6",
})
"""The core's built-in palette: today's dark look. The core-only faces are
checked against it, never against the live palette (ui/chrome.py)."""


def _palette(value: Any) -> Mapping[PaletteKey, str]:
    if not isinstance(value, Mapping) or len(value) > MAX_PALETTE_KEYS:
        raise ValueError(f"expected a table of at most {MAX_PALETTE_KEYS} {{key = \"#rrggbb\"}} entries")
    for key, colour in value.items():
        if not isinstance(key, str) or not PALETTE_KEY.match(key):
            raise ValueError(f"not a palette key: {key!r:.40}")
        if not isinstance(colour, str) or not HEX_COLOUR.match(colour):
            raise ValueError(f"palette key {key} must be #rrggbb, not {colour!r:.40}")
    return MappingProxyType(dict(value))


PALETTE: Setting[Mapping[PaletteKey, str]] = Setting(
    "ui.palette", Mapping, DEFAULT_PALETTE,
    "Named colours, {key = \"#rrggbb\"}, that faces refer to by key (ui/style.py). Merged key by key, so "
    "setting one key keeps the rest; a theme sets the whole palette in the configured Layer, and your own "
    "keys win over it. Read per View, like faces: a face's keys are looked up at the face's own Scope path.",
    read_at="view", merge=True, validate=_palette,
)
# Like faces, the palette follows the default Workspace Policy: an untrusted
# Workspace can't recolour text.


# --- faces --------------------------------------------------------------------------------------------
# Faces follow the default policy: an untrusted Workspace can't restyle
# text, e.g. to hide code by making it the background colour. The core's
# faces name palette keys, so a theme restyles them all through the palette;
# a theme's own [faces] tables override single faces.

FACE_DEFAULT = face(
    "default",
    Style(fg="base-5", bg="base-0"),
    "The base face of Views in the Container tree and the Echo Area. Where its fg or bg is unset or names a "
    "key the palette lacks, the built-in palette's base-5 (fg) or base-0 (bg) is used.",
)

# Roles: what a Plugin's faces inherit, so a theme styles every Plugin at once.
FACE_MUTED = face("muted", Style(fg="base-3"), "Secondary text: hints, inactive labels, line numbers.")
FACE_ACCENT = face("accent", Style(fg="blue"), "What draws the eye: the focused or chosen thing.")
FACE_SURFACE = face("surface", Style(bg="base-1"), "Raised areas: floats, mode lines, active tabs.")
FACE_HIGHLIGHT = face("highlight", Style(bg="base-2"), "A highlighted line or item, such as the selected candidate.")
FACE_SELECTION = face("selection", Style(bg="base-2"), "Non-empty Selections.")
FACE_BORDER = face("border", Style(fg="base-2"), "Lines and Outlines between things.")
FACE_MATCH = face("match", Style(inherit=("accent",), bold=True), "The matched characters of a search or a candidate.")
FACE_ERROR = face("error", Style(fg="red"), "Errors and removed text.")
FACE_WARNING = face("warning", Style(fg="yellow"), "Warnings and conflicts.")
FACE_SUCCESS = face("success", Style(fg="green"), "Success and added text.")
FACE_INFO = face("info", Style(fg="cyan"), "Notes and hints.")

# Syntax roots: what highlighters style tokens with, directly or through
# their own faces that inherit these.
FACE_COMMENT = face("comment", Style(fg="base-3", italic=True), "Comments.")
FACE_KEYWORD = face("keyword", Style(fg="purple"), "Keywords.")
FACE_STRING = face("string", Style(fg="green"), "String and character literals.")
FACE_NUMBER = face("number", Style(fg="orange"), "Numeric literals.")
FACE_CONSTANT = face("constant", Style(fg="orange"), "Named constants, such as True or None.")
FACE_FUNCTION = face("function", Style(fg="blue"), "Function and method names.")
FACE_TYPE = face("type", Style(fg="yellow"), "Type and class names.")
FACE_PROPERTY = face("property", Style(fg="cyan"), "Fields, attributes of objects and keys.")
FACE_MODULE = face("module", Style(fg="cyan"), "Module and namespace names.")
FACE_ATTRIBUTE = face("attribute", Style(fg="orange"), "Decorators and annotations.")
FACE_TAG = face("tag", Style(fg="red"), "Markup tags.")
FACE_VARIABLE = face("variable", Style(), "Variable names.")
FACE_OPERATOR = face("operator", Style(), "Operators.")
FACE_PUNCTUATION = face("punctuation", Style(), "Brackets, commas and other punctuation.")
FACE_MARKUP = face("markup", Style(inherit=("accent",)), "Prose markup, such as Markdown's.")
FACE_MARKUP_HEADING = face("markup-heading", Style(inherit=("markup",), bold=True), "Headings.")
FACE_MARKUP_LINK = face("markup-link", Style(inherit=("markup",), underline=True), "Links and their labels and URLs.")
FACE_MARKUP_RAW = face("markup-raw", Style(inherit=("string",)), "Inline code and code blocks.")
FACE_MARKUP_ITALIC = face("markup-italic", Style(italic=True), "Emphasised text.")
FACE_MARKUP_STRONG = face("markup-strong", Style(bold=True), "Strongly emphasised text.")
FACE_DIFF = face("diff", Style(), "Diff lines.")
FACE_DIFF_PLUS = face("diff-plus", Style(inherit=("diff",), fg="green"), "Added lines.")
FACE_DIFF_MINUS = face("diff-minus", Style(inherit=("diff",), fg="red"), "Removed lines.")

FACE_CURSOR_SECONDARY = face(
    "cursor-secondary", Style(reverse=True), "Cursors other than the primary cursor."
)
FACE_MODE_LINE = face("mode-line", Style(inherit=("surface",)), "The active View's mode line.")
FACE_MODE_LINE_INACTIVE = face(
    "mode-line-inactive", Style(inherit=("surface", "muted")), "Other Views' mode lines."
)
FACE_SEPARATOR = face("separator", Style(inherit=("border",)), "Lines between Views.")
FACE_TAB = face("tab", Style(inherit=("muted",)), "Tabs and title rows of Views that aren't focused in their Container.")
FACE_TAB_ACTIVE = face("tab-active", Style(inherit=("surface",)), "The focused child's tab or title row.")
FACE_FLOAT = face("float", Style(inherit=("surface",)), "The default base face of Floating Views.")
FACE_OWNER_LABEL: Setting[Style] = Setting(
    "face.owner-label",
    Style,
    Style(reverse=True, bold=True),
    "The Owner Label the core draws on the Views, Embeds, messages and prompts of a sub-owner such as an Agent Session. "
    "The core ignores this face anywhere a Plugin or config asks for it. It takes only #rrggbb colours and is "
    "drawn over the built-in face.default and palette, never the live ones, so no theme can hide it.",
    read_at="global",
    validate=_hex_style,
)
FACE_UNSAFE = face("unsafe", Style(reverse=True), "Characters shown in caret or <U+...> notation.")

# View chrome (ui/chrome.py): an Outline's colour is its face's resolved fg.
FACE_VIEW_BORDER = face("view-border", Style(inherit=("border",)), "Outlines of Views that aren't active.")
FACE_VIEW_BORDER_ACTIVE = face(
    "view-border-active", Style(inherit=("view-border", "accent")), "The active View's Outline."
)
FACE_VIEW_BORDER_AGENT: Setting[Style] = Setting(
    "face.view-border-agent",
    Style,
    Style(fg="#d7ba7d"),
    "The Outline of a View with a sub-owner such as an Agent Session, focused or not (ui/chrome.py: the "
    "agent floor). Only its GLOBAL value counts, and it takes only #rrggbb colours, so no palette or "
    "theme changes it.",
    read_at="global",
    validate=_hex_style,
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

# The 16 ANSI colours of Terminal Embeds (ui/embed.py), from the palette, so a
# theme recolours terminals too.
_ANSI: tuple[PaletteKey, ...] = (
    "base-0", "red", "green", "yellow", "blue", "magenta", "cyan", "base-5",
    "base-3", "red", "green", "yellow", "blue", "magenta", "cyan", "base-7",
)
FACE_TERMINAL_ANSI: tuple[Setting[Style], ...] = tuple(
    face(f"terminal.ansi-{n}", Style(fg=c), f"ANSI colour {n} in terminals: its fg is used for that colour as fg or bg.")
    for n, c in enumerate(_ANSI)
)
FACE_TERMINAL_LINK = face("terminal.link", Style(underline=True), "Hyperlinks in terminals, drawn over their own style.")

CURSOR_SHAPE: Setting[CursorShapeName] = Setting(
    "ui.cursor_shape", str, "block", "The primary cursor's shape.", read_at="view", workspace="always",
    validate=lambda v: _one_of(v, ("block", "bar", "underline", "block-within")),
)

TAB_WIDTH: Setting[int] = Setting(
    "ui.tab_width", int, 8, "Columns between tab stops where tabs are drawn, 1 to 16.", read_at="buffer",
    workspace="always",
    validate=lambda v: _int_in(v, 1, 16),
)

WRAP: Setting[Wrap] = Setting(
    "ui.wrap", Wrap, Wrap.WORD,
    "How a View breaks lines longer than its width into rows: off (scroll horizontally), word (after a space) "
    "or char (anywhere). The prompt View never wraps.",
    read_at="view", workspace="always", validate=Wrap,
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
    "Whether a View can be focused (ui/view.py Layout). A mouse-1 press focuses a focusable View; an "
    "unfocusable one, such as a tab bar, keeps focus where it is, is skipped by focus movement, never becomes "
    "active while a focusable View exists and draws no cursor, but its mouse keys still act on it. The prompt "
    "View ignores it.",
    read_at="view", workspace="never",
)
DEDICATED: Setting[bool] = Setting(
    "ui.dedicated", bool, False,
    "Whether a View keeps its Buffer: showing another Buffer in it raises ViewDedicated (ui/view.py), closing "
    "its Buffer closes it, and commands that close other Views leave it. The prompt View ignores it.",
    read_at="view", workspace="never",
)

REGION: Setting[Region] = Setting(
    "ui.region", Region, Region.MAIN,
    "The Region a new View of a Buffer opens in: main, or the left, right or bottom dock (ui/view.py Layout). "
    "Set it at a Buffer Type, e.g. api.in_scope(ASSISTANT).values.set(REGION, Region.LEFT).",
    read_at="buffer", validate=Region,
)


def _dock_cols(value: Any) -> int:
    from kelpye.interfaces.ui.client import MAX_COLS

    return _int_in(value, 1, MAX_COLS)


def _dock_rows(value: Any) -> int:
    from kelpye.interfaces.ui.client import MAX_ROWS

    return _int_in(value, 1, MAX_ROWS)


DOCK_LEFT_SIZE: Setting[int] = Setting(
    "ui.dock.left.size", int, 40, "Columns the left dock takes, drawn at most 40% of the window.",
    read_at="global", validate=_dock_cols,
)
DOCK_RIGHT_SIZE: Setting[int] = Setting(
    "ui.dock.right.size", int, 80, "Columns the right dock takes, drawn at most 40% of the window.",
    read_at="global", validate=_dock_cols,
)
DOCK_BOTTOM_SIZE: Setting[int] = Setting(
    "ui.dock.bottom.size", int, 15, "Rows the bottom dock takes, drawn at most 40% of the main area's height.",
    read_at="global", validate=_dock_rows,
)
DOCK_SIZE: Mapping[Region, Setting[int]] = MappingProxyType(
    {Region.LEFT: DOCK_LEFT_SIZE, Region.RIGHT: DOCK_RIGHT_SIZE, Region.BOTTOM: DOCK_BOTTOM_SIZE}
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
    "and refused when run. Merged: the union of every value in the stack, every Scope and Layer, so each owner "
    "adds Commands; api.values.remove re-enables one for everything below it in the stack. Config files only add, "
    "so a Workspace can't re-enable a Command.",
    read_at="view", validate=_command_names, merge=True,
)
def _provider_names(value: Any) -> tuple[str, ...]:
    if isinstance(value, str) or not isinstance(value, (list, tuple)) or len(value) > 256:
        raise ValueError("expected a list of at most 256 provider names")
    for name in value:
        if not isinstance(name, str) or not LABEL.fullmatch(name):
            raise ValueError(f"bad provider name {name!r:.60}: expected {LABEL.pattern}")
    return tuple(value)


def _disabled_providers(value: Any) -> frozenset[DisabledProvider]:
    if isinstance(value, str) or not isinstance(value, (list, tuple, set, frozenset)) or len(value) > 1024:
        raise ValueError("expected a list of at most 1024 {name =, request =} tables")
    out: set[DisabledProvider] = set()
    for entry in value:
        if isinstance(entry, DisabledProvider):
            out.add(entry)
            continue
        if not isinstance(entry, Mapping) or not set(entry) <= {"name", "request"}:
            raise ValueError(f"expected a {{name =, request =}} table, not {entry!r:.60}")
        out.add(DisabledProvider(name=entry.get("name"), request=entry.get("request")))
    return frozenset(out)


def _provider_timeout(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= 60:
        raise ValueError("must be seconds above 0, at most 60")
    return float(value)


PROVIDERS_ORDER: Setting[tuple[str, ...]] = Setting(
    "providers.order", tuple, (),
    "Provider names asked first, in this order (runtime/provider.py); the rest keep their rank.",
    read_at="buffer", validate=_provider_names,
)
PROVIDERS_DISABLED: Setting[frozenset[DisabledProvider]] = Setting(
    "providers.disabled", frozenset, frozenset(),
    "Providers never asked, as {name =, request =} tables; a missing key matches any. Merged like "
    "commands.disabled, so a Workspace only adds.",
    read_at="buffer", validate=_disabled_providers, merge=True,
)
PROVIDERS_TIMEOUT: Setting[float] = Setting(
    "providers.timeout", float, 2.0,
    "Seconds a Provider has to answer before it is cancelled and gives no Answer, above 0 and at most 60.",
    read_at="buffer", validate=_provider_timeout,
)
PROVIDERS_LABELLED_EDITS: Setting[bool] = Setting(
    "providers.labelled_edits", bool, False,
    "Whether labelled owners' Providers (such as an agent's) are asked Requests whose answers edit.",
    read_at="global", user_only=True,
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
INITIAL_VIEW_TYPES: Setting[Mapping[ViewType, ViewType | None]] = Setting(
    "ui.initial_view_types", object, MappingProxyType({INPUT: None}),
    "The View Type of each family a View takes, {family: type}, when it is created, shows another Buffer or its "
    "Buffer's type changes. None: no type of that family. Families it doesn't name are left as they are.",
    read_at="buffer", code_only=True, validate=_initial_view_types, merge=True,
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


def _permission_rules(value: Any) -> Mapping[PermissionKey, Policy]:
    """``agent.permissions``: a mapping of keys to "allow", "prompt" or "deny".
    Returns a read-only copy; raises ValueError."""
    from kelpye.implementations.core.agent_permissions import check_rules

    return check_rules(value)


AGENT_PERMISSIONS: Setting[Mapping[PermissionKey, Policy]] = Setting(
    "agent.permissions", Mapping, MappingProxyType({}),
    "What Agent Sessions may do (runtime/agent_permissions.py): Commands, Tools and Globs mapped to "
    '"allow", "prompt" or "deny"; a named one beats any Glob, the longest Glob wins, and an unmatched '
    "Permission is prompt. Plugins offer rules for their own Permissions (Plugin.agent_permissions) for init.py "
    "to merge: api.values.update adds or replaces single entries, api.values.remove drops one.",
    read_at="global", user_only=True, validate=_permission_rules, merge=True,
)


def _agent_servers(value: Any) -> Mapping[str, AgentServer]:
    if not isinstance(value, Mapping):
        raise ValueError("agent.servers is a table of server names to AgentServer")
    out: dict[str, AgentServer] = {}
    for name, server in value.items():
        if not isinstance(name, str) or not SERVER_NAME.fullmatch(name):
            raise ValueError(f"invalid agent.servers name {name!r:.40}: 1-32 of [a-z0-9._-]")
        if not isinstance(server, AgentServer):
            raise ValueError(f"agent.servers[{name!r}] must be an AgentServer")
        out[name] = server
    return MappingProxyType(out)


AGENT_SERVERS: Setting[Mapping[str, AgentServer]] = Setting(
    "agent.servers", Mapping, MappingProxyType({}),
    "Agent Servers kelpye may launch (runtime/agent_sessions.py): names, which label their sessions "
    "agent:<name>#<n>, mapped to AgentServer(argv, env). A launched agent attaches without asking, so only "
    "init.py sets it. Environment values are never shown.",
    read_at="global", user_only=True, validate=_agent_servers, merge=True,
)
AGENT_KEEP_SESSIONS: Setting[bool] = Setting(
    "agent.keep_sessions", bool, True, "Whether launched Agent Sessions are kept to resume after kelpye restarts.",
    read_at="global",
)
AGENT_CHECKPOINT_MB: Setting[int] = Setting(
    "agent.checkpoint_mb", int, 1024,
    "How many MiB of file checkpoints kelpye keeps for each directory launched agents work in, the oldest going "
    "first; 0 takes none. They hold every file Git wouldn't ignore, readable only by you.",
    read_at="global", validate=lambda v: _int_in(v, 0, 1024 * 1024),
)
AGENT_IDLE_SECONDS: Setting[int] = Setting(
    "agent.idle_seconds", int, 300,
    "Seconds a launched agent's process may sit idle before it is shut down, 0 for never. Only the process "
    "stops: its Agent Sessions stay live, grants included, and the next prompt starts it again.",
    read_at="global", validate=lambda v: _int_in(v, 0, 7 * 24 * 3600),
)

PLUGINS_UPDATES: Setting[UpdatePolicy] = Setting(
    "plugins.updates", UpdatePolicy, UpdatePolicy.ASK,
    "Whether a new version of a package a Plugin requires asks first (ask) or installs once it is a week old "
    "(auto). A package's first install always asks.",
    read_at="global", user_only=True, validate=UpdatePolicy,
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
    "visit.keys", dict, {"C-c C-c": "visit-done", "C-c C-k": "visit-cancel"},
    "Keys bound at a Buffer while a Visit waits for it (kelpye --wait, e.g. for git commit): visit-done saves, "
    "closes and finishes it; visit-cancel closes it unsaved and aborts.",
    read_at="global", validate=_visit_keys,
)
CLOSE_COMMAND: Setting[str] = Setting(
    "input.close_command", str, "window-close", "Command run when the user closes a Client's window.", read_at="global"
)
def _chord(value: Any) -> str:
    if not isinstance(value, str) or len(parse_keys(value)) != 1:
        raise ValueError("must be one key chord in parse_keys notation, e.g. 'C-h'")
    return value


PREFIX_HELP_KEY: Setting[str] = Setting(
    "input.prefix_help_key",
    str,
    "C-h",
    "The chord that, typed after a prefix it doesn't continue (SPC f C-h), lists the keys under that prefix.",
    read_at="global",
    validate=_chord,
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


def _search_roots(value: Any) -> tuple[str, ...]:
    if isinstance(value, str) or not isinstance(value, (list, tuple)) or len(value) > 64:
        raise ValueError("expected a list of at most 64 directories")
    for root in value:
        if not isinstance(root, str) or not (root == "~" or root.startswith(("/", "~/"))) or "\0" in root:
            raise ValueError(f"{root!r:.60} isn't an absolute directory or one under ~")
    return tuple(value)


def _open_command(value: Any) -> str:
    from kelpye.interfaces.runtime.command import check_command_name

    if value == "":
        return value
    return check_command_name(value)


WORKSPACE_SEARCH_ROOTS: Setting[tuple[str, ...]] = Setting(
    "workspace.search_roots", tuple, ("~",),
    "Directories workspace-list looks beneath for Workspaces by their markers (workspace.markers), after the "
    "known ones; ~ is the Host's home.", read_at="global", validate=_search_roots,
)
WORKSPACE_SEARCH_DEPTH: Setting[int] = Setting(
    "workspace.search_depth", int, 3, "How many directories below each of workspace.search_roots it looks.",
    read_at="global", validate=lambda v: _int_in(v, 0, 8),
)
WORKSPACE_OPEN_COMMAND: Setting[str] = Setting(
    "workspace.open_command", str, "findandpick-files",
    "The Command workspace-open runs once the Workspace is Current, such as a file picker; it is "
    "given the new root if it takes one (RootArg). Empty for none.", read_at="global", validate=_open_command,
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
