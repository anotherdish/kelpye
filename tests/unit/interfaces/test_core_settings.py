"""Declarations in core_settings.py: validators, code-only flags, where
each Setting is read (``read_at``) and the WorkspacePolicy of every Setting
a hostile repository could abuse.
"""

from __future__ import annotations

from typing import Any

import pytest

from kelpye.interfaces.ui.view_type import INPUT, LIVE_INPUT, ViewType
from kelpye.interfaces import core_settings as cs
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.ui.style import HEX_COLOUR, Style
from tests.unit.interfaces.harness import async_test, core

ALL: list[Setting[Any]] = [v for v in vars(cs).values() if isinstance(v, Setting)]
FACES = [s for s in ALL if s.name.startswith("face.")]


def validate(setting: Setting[Any], value: Any) -> Any:
    assert setting.validate is not None
    return setting.validate(value)


def test_names_are_unique() -> None:
    names = [s.name for s in ALL]
    assert len(names) == len(set(names))


def test_face_declares_face_setting() -> None:
    s = cs.face("t-face", Style(bold=True), "doc")
    assert (s.name, s.type, s.default, s.doc) == ("face.t-face", Style, Style(bold=True), "doc")


def test_face_validator_accepts_table() -> None:
    style = validate(cs.FACE_DEFAULT, {"fg": "#ffffff", "bold": True, "inherit": ["keyword"]})
    assert style == Style(fg="#ffffff", bold=True, inherit=("keyword",))


def test_face_validator_accepts_style() -> None:
    assert validate(cs.FACE_DEFAULT, Style(bold=True)) == Style(bold=True)


def test_face_validator_accepts_palette_keys() -> None:
    assert validate(cs.FACE_DEFAULT, {"fg": "blue", "bg": "base-0"}) == Style(fg="blue", bg="base-0")
    assert cs.style_from_config({"fg": "red", "bold": True}) == Style(fg="red", bold=True)


@pytest.mark.parametrize(
    "value", [{"nope": 1}, {"fg": "Red"}, {"fg": "#red"}, {"bold": "yes"}, "#ffffff", 3, ["fg"]]
)
def test_face_validator_rejects_bad_tables(value: Any) -> None:
    with pytest.raises(ValueError):
        validate(cs.FACE_DEFAULT, value)


@pytest.mark.parametrize("shape", ["block", "bar", "underline", "block-within"])
def test_cursor_shape_accepts_known(shape: str) -> None:
    assert validate(cs.CURSOR_SHAPE, shape) == shape


@pytest.mark.parametrize("shape", ["blob", "", "BLOCK", 1])
def test_cursor_shape_rejects_unknown(shape: Any) -> None:
    with pytest.raises(ValueError):
        validate(cs.CURSOR_SHAPE, shape)


def test_initial_view_types_maps_a_family_to_a_type_in_it() -> None:
    assert validate(cs.INITIAL_VIEW_TYPES, {INPUT: LIVE_INPUT}) == {INPUT: LIVE_INPUT}
    assert validate(cs.INITIAL_VIEW_TYPES, {INPUT: None}) == {INPUT: None}


@pytest.mark.parametrize("bad", [{INPUT: "live-input"}, {"input": LIVE_INPUT}, {LIVE_INPUT: LIVE_INPUT},
                                 {ViewType("other"): LIVE_INPUT}, [INPUT]])
def test_initial_view_types_rejects_bad_tables(bad: Any) -> None:
    with pytest.raises(ValueError):
        validate(cs.INITIAL_VIEW_TYPES, bad)


def test_the_text_input_command_setting_is_gone() -> None:
    assert not hasattr(cs, "TEXT_INPUT_COMMAND")


@pytest.mark.parametrize(
    "setting", [cs.VIEW_TITLE, cs.MODE_LINE, cs.INDENT_FUNCTION, cs.PROMPT_RANK], ids=lambda s: s.name
)
def test_callable_settings_are_code_only(setting: Setting[Any]) -> None:
    assert setting.code_only


@pytest.mark.security
@pytest.mark.parametrize(
    "setting",
    [
        cs.CLOSE_COMMAND,
        cs.PASS_THROUGH_ESCAPE,
        cs.HOSTS,
        cs.FILES_MAX_SIZE,
        cs.WORKSPACE_MARKERS,
        cs.EVENTS_MAX_DEPTH,
        cs.EVENTS_MAX_FAILURES,
        cs.PROFILE_MAX_SPANS,
        cs.PROMPT_MAX_CANDIDATES,
        cs.EMBEDS_MAX_WEB_VIEWS,
        cs.EMBEDS_MESSAGE_RATE,
        cs.FONT_FAMILY,
        cs.FONT_SIZE,
    ],
    ids=lambda s: s.name,
)
def test_commands_hosts_and_limits_are_read_globally(setting: Setting[Any]) -> None:
    """A globally read Setting is never taken from a directory file."""
    assert setting.read_at == "global"


@pytest.mark.security
def test_limit_settings_are_read_globally() -> None:
    for s in ALL:
        if s.name.startswith(("embeds.", "files.", "events.", "profile.", "input.", "agent", "ui.font")):
            assert s.read_at == "global", s.name


GLOBAL_FACES = {cs.FACE_OWNER_LABEL, cs.FACE_VIEW_BORDER_AGENT}
"""Faces that mark what a labelled owner shows: only their GLOBAL value
counts, so neither a directory file nor the labelled owner restyles them."""


@pytest.mark.security
@pytest.mark.parametrize("setting", sorted(GLOBAL_FACES, key=lambda s: s.name), ids=lambda s: s.name)
def test_owner_marking_faces_are_read_globally(setting: Setting[Any]) -> None:
    assert setting.read_at == "global"


def test_only_owner_marking_faces_are_read_globally() -> None:
    assert {f for f in FACES if f.read_at == "global"} == GLOBAL_FACES


VIEW_READ = {
    s.name for s in (cs.CURSOR_SHAPE, cs.VIEW_TITLE, cs.MODE_LINE, cs.PROMPT_RANK, cs.SHOW_MODE_LINE, cs.FOCUSABLE, cs.DEDICATED, cs.COMMANDS_DISABLED,
                     cs.VIEW_PADDING, cs.VIEW_BORDER, cs.VIEW_RADIUS, cs.VIEW_CHROME, cs.VISIT_PLACEMENT, cs.PALETTE,
                     cs.WRAP, *FACES)
} - {f.name for f in GLOBAL_FACES}
BUFFER_READ = {s.name for s in (cs.INITIAL_VIEW_TYPES, cs.TAB_WIDTH, cs.INDENT_FUNCTION, cs.PROVIDERS_ORDER, cs.PROVIDERS_DISABLED,
                                cs.PROVIDERS_TIMEOUT, cs.REGION)}
DIRECTORY_READ = {cs.TYPE_FILES.name}  # read at a file's directory, before its type is known


@pytest.mark.parametrize("setting", ALL, ids=lambda s: s.name)
def test_every_core_setting_declares_read_at(setting: Setting[Any]) -> None:
    expected = (
        "view" if setting.name in VIEW_READ
        else "buffer" if setting.name in BUFFER_READ
        else "directory" if setting.name in DIRECTORY_READ
        else "global"
    )
    assert setting.read_at == expected


def test_face_is_read_per_view() -> None:
    assert cs.face("t-face", Style()).read_at == "view"


@pytest.mark.security
def test_scope_config_files_is_global() -> None:
    """``scope.config_files`` limits which ancestors' ``.kelpye/settings.toml``
    are read: ``"all"`` (every ancestor's, the default) or ``"nearest"``
    (only the nearest file). A Scope path keeps every ancestor either way."""
    config_files = cs.SCOPE_CONFIG_FILES
    assert config_files.name == "scope.config_files"
    assert config_files.read_at == "global" and config_files.default == "all"
    assert config_files.validate("nearest") == "nearest"
    for bad in ("some", "workspaces"):
        with pytest.raises(ValueError):
            config_files.validate(bad)


@pytest.mark.security
@pytest.mark.parametrize(
    ("setting", "policy"),
    [(cs.SHOW_MODE_LINE, "trusted"), (cs.FOCUSABLE, "never"), (cs.DEDICATED, "never"),
     (cs.COMMANDS_DISABLED, None)],
    ids=lambda v: getattr(v, "name", str(v)),
)
def test_view_settings_workspace_policies(setting: Setting[Any], policy: str | None) -> None:
    """A repository may hide a mode line once trusted, but never make a
    View unfocusable or dedicated: that could trap the user's focus or
    Buffers. Disabling commands needs trust (None means "trusted")."""
    assert setting.workspace == policy


def test_view_settings_defaults() -> None:
    assert (cs.SHOW_MODE_LINE.default, cs.FOCUSABLE.default, cs.DEDICATED.default) == (True, True, False)
    assert cs.COMMANDS_DISABLED.default == frozenset()
    assert cs.MODE_LINE.code_only  # the callable ui.mode_line stays, code-only


def test_commands_disabled_and_type_files_merge_along_the_path() -> None:
    assert cs.COMMANDS_DISABLED.merge and cs.TYPE_FILES.merge


def test_commands_disabled_takes_a_list_of_command_names() -> None:
    assert validate(cs.COMMANDS_DISABLED, ["file-open", "t.x"]) == frozenset({"file-open", "t.x"})
    assert validate(cs.COMMANDS_DISABLED, frozenset()) == frozenset()


@pytest.mark.parametrize(
    "bad", ["file-open", ["Bad Name"], [1], {"a": 1}, [f"c{i}" for i in range(1025)], None],
    ids=["str", "bad-name", "int", "table", "too-many", "none"],
)
def test_commands_disabled_rejects_anything_else(bad: Any) -> None:
    with pytest.raises(ValueError):
        validate(cs.COMMANDS_DISABLED, bad)


@pytest.mark.security
@pytest.mark.parametrize(
    "setting", [f for f in FACES if f not in GLOBAL_FACES], ids=lambda s: s.name
)
def test_faces_need_a_trusted_workspace(setting: Setting[Any]) -> None:
    assert setting.workspace in (None, "trusted")  # None means "trusted"


@async_test
async def test_core_declares_every_core_setting() -> None:
    async with core(attach=False) as (api, _):
        for s in ALL:
            assert api.settings.find(s.name) == s, s.name
            assert api.settings.get(s) == s.default, s.name


@pytest.mark.parametrize("focus", ["keep", "follow"])
def test_agent_focus_accepts_keep_and_follow(focus: str) -> None:
    assert validate(cs.AGENT_FOCUS, focus) == focus


@pytest.mark.parametrize("focus", ["", "Keep", "steal", None, 1])
def test_agent_focus_rejects_anything_else(focus: Any) -> None:
    with pytest.raises(ValueError):
        validate(cs.AGENT_FOCUS, focus)


@pytest.mark.parametrize("size", [100, 1000, 100_000])
def test_agent_feed_size_accepts_100_to_100000(size: int) -> None:
    assert validate(cs.AGENT_FEED_SIZE, size) == size


@pytest.mark.parametrize("size", [99, 100_001, True, 500.0, "1000"])
def test_agent_feed_size_rejects_anything_else(size: Any) -> None:
    with pytest.raises(ValueError):
        validate(cs.AGENT_FEED_SIZE, size)


@pytest.mark.security
@pytest.mark.parametrize("setting", [cs.AGENT_FOCUS, cs.AGENT_FEED_SIZE], ids=lambda s: s.name)
def test_agent_session_settings_are_read_globally(setting: Setting[Any]) -> None:
    assert setting.read_at == "global"


# --- view chrome (ui/chrome.py) ----------------------------------------------------------------------

PAIRS = [cs.VIEW_GAP, cs.VIEW_MARGIN, cs.VIEW_PADDING]


@pytest.mark.parametrize("setting", PAIRS, ids=lambda s: s.name)
@pytest.mark.parametrize("value", [(0, 0), (4, 4), [1, 2], (0, 3)])
def test_chrome_pairs_accept_columns_and_rows_from_0_to_4(setting: Setting[Any], value: Any) -> None:
    assert validate(setting, value) == tuple(value)


@pytest.mark.parametrize("setting", PAIRS, ids=lambda s: s.name)
@pytest.mark.parametrize(
    "value", [(5, 0), (0, 5), (-1, 0), (1,), (1, 2, 3), 1, "1,2", (True, 0), (1.0, 0), None, {"columns": 1}]
)
def test_chrome_pairs_reject_anything_else(setting: Setting[Any], value: Any) -> None:
    with pytest.raises(ValueError):
        validate(setting, value)


@pytest.mark.parametrize("value", [0, 1, 4])
def test_view_border_accepts_0_to_4(value: int) -> None:
    assert validate(cs.VIEW_BORDER, value) == value


@pytest.mark.parametrize("value", [-1, 5, True, 1.0, "1", None])
def test_view_border_rejects_anything_else(value: Any) -> None:
    with pytest.raises(ValueError):
        validate(cs.VIEW_BORDER, value)


@pytest.mark.parametrize("value", [0, 8, 24])
def test_view_radius_accepts_0_to_24(value: int) -> None:
    assert validate(cs.VIEW_RADIUS, value) == value


@pytest.mark.parametrize("value", [-1, 25, False, 8.0, "8", None])
def test_view_radius_rejects_anything_else(value: Any) -> None:
    with pytest.raises(ValueError):
        validate(cs.VIEW_RADIUS, value)


@async_test
async def test_view_chrome_takes_only_a_bool() -> None:
    async with core(attach=False) as (api, _):
        api.values.set(cs.VIEW_CHROME, False)
        assert api.settings.get(cs.VIEW_CHROME) is False
        for bad in (0, 1, "false", None):
            with pytest.raises(ValueError):
                api.values.set(cs.VIEW_CHROME, bad)


def test_chrome_defaults_lay_out_as_before_chrome() -> None:
    """One column between split neighbours (its separator), and nothing else."""
    assert (cs.VIEW_GAP.default, cs.VIEW_MARGIN.default, cs.VIEW_PADDING.default) == ((1, 0), (0, 0), (0, 0))
    assert (cs.VIEW_BORDER.default, cs.VIEW_RADIUS.default, cs.VIEW_CHROME.default) == (0, 0, True)


def test_view_border_faces_defaults() -> None:
    """Outlines take their colours from the border and accent roles, so a
    theme recolours them; the agent's keeps a fixed colour."""
    assert cs.FACE_VIEW_BORDER.default == Style(inherit=("border",))
    assert cs.FACE_VIEW_BORDER_ACTIVE.default == Style(inherit=("view-border", "accent"))
    assert cs.FACE_VIEW_BORDER_AGENT.default == Style(fg="#d7ba7d")
    assert cs.FACE_VIEW_BORDER_AGENT.name == "face.view-border-agent"


@pytest.mark.security
@pytest.mark.parametrize("setting", [cs.FACE_VIEW_BORDER_AGENT, cs.FACE_OWNER_LABEL], ids=lambda s: s.name)
def test_core_only_faces_take_only_hex_colours(setting: Setting[Any]) -> None:
    """No palette, so no theme, can recolour what marks an agent's work."""
    assert validate(setting, {"fg": "#ffffff"}) == Style(fg="#ffffff")
    for bad in ({"fg": "red"}, {"bg": "base-0"}):
        with pytest.raises(ValueError):
            validate(setting, bad)


@pytest.mark.security
def test_core_only_faces_keep_fixed_defaults() -> None:
    assert cs.FACE_OWNER_LABEL.default == Style(reverse=True, bold=True)
    for setting in (cs.FACE_OWNER_LABEL, cs.FACE_VIEW_BORDER_AGENT):
        d = setting.default
        assert not d.inherit and all(c is None or c.startswith("#") for c in (d.fg, d.bg)), setting.name


# --- the palette ----------------------------------------------------------------------------------


def test_core_palette_keys() -> None:
    assert cs.CORE_PALETTE_KEYS == (
        "base-0", "base-1", "base-2", "base-3", "base-4", "base-5", "base-6", "base-7",
        "red", "orange", "yellow", "green", "cyan", "blue", "purple", "magenta",
    )
    assert cs.MAX_PALETTE_KEYS == 64


def test_the_palette_setting() -> None:
    p = cs.PALETTE
    assert (p.name, p.read_at, p.merge, p.code_only, p.user_only) == ("ui.palette", "view", True, False, False)
    assert p.workspace in (None, "trusted")  # an untrusted Workspace can't recolour text


def test_the_default_palette_defines_every_core_key_in_hex() -> None:
    assert set(cs.DEFAULT_PALETTE) == set(cs.CORE_PALETTE_KEYS)
    assert cs.PALETTE.default == cs.DEFAULT_PALETTE
    assert all(HEX_COLOUR.match(c) for c in cs.DEFAULT_PALETTE.values())


def test_the_palette_validator_accepts_keys_to_hex() -> None:
    assert dict(validate(cs.PALETTE, {"blue": "#0000ff", "my-accent": "#ABCDEF"})) == {
        "blue": "#0000ff", "my-accent": "#ABCDEF"}
    assert dict(validate(cs.PALETTE, {})) == {}


@pytest.mark.parametrize(
    "bad",
    [
        {"blue": "red"},  # a value is hex, never another key
        {"blue": "#fff"},
        {"Blue": "#000000"},
        {"#blue": "#000000"},
        {"x" * 33: "#000000"},
        {"red-": "#000000"},
        {"a--b": "#000000"},
        {1: "#000000"},
        {f"k{i}": "#000000" for i in range(65)},
        ["blue"],
        "#000000",
    ],
    ids=["key-value", "short-hex", "upper-key", "hash-key", "long-key", "trailing-hyphen", "double-hyphen",
         "int-key", "too-many", "list", "str"],
)
def test_the_palette_validator_rejects_anything_else(bad: Any) -> None:
    with pytest.raises(ValueError):
        validate(cs.PALETTE, bad)


def test_the_palette_bounds_each_owners_value_not_the_fold() -> None:
    """``MAX_PALETTE_KEYS`` is per owner: the default plus another owner's
    64 keys is still valid (a merge validator sees one owner's value)."""
    assert len(validate(cs.PALETTE, {f"k{i}": "#000000" for i in range(64)})) == 64


# --- role, syntax and chrome faces ----------------------------------------------------------------
# Which palette key each face names is the look, not the contract; only how
# faces build on each other and on the palette is pinned here.

ROLES = [
    cs.FACE_DEFAULT, cs.FACE_MUTED, cs.FACE_ACCENT, cs.FACE_SURFACE, cs.FACE_HIGHLIGHT, cs.FACE_SELECTION,
    cs.FACE_BORDER, cs.FACE_MATCH, cs.FACE_ERROR, cs.FACE_WARNING, cs.FACE_SUCCESS, cs.FACE_INFO,
]
SYNTAX = [
    cs.FACE_COMMENT, cs.FACE_KEYWORD, cs.FACE_STRING, cs.FACE_NUMBER, cs.FACE_CONSTANT, cs.FACE_FUNCTION,
    cs.FACE_TYPE, cs.FACE_PROPERTY, cs.FACE_MODULE, cs.FACE_ATTRIBUTE, cs.FACE_TAG, cs.FACE_VARIABLE,
    cs.FACE_OPERATOR, cs.FACE_PUNCTUATION, cs.FACE_MARKUP, cs.FACE_DIFF,
]
SYNTAX_CHILDREN = {
    cs.FACE_MARKUP_HEADING: ("markup",),
    cs.FACE_MARKUP_LINK: ("markup",),
    cs.FACE_MARKUP_RAW: ("string",),
    cs.FACE_MARKUP_ITALIC: (),
    cs.FACE_MARKUP_STRONG: (),
    cs.FACE_DIFF_PLUS: ("diff",),
    cs.FACE_DIFF_MINUS: ("diff",),
}
INHERITS = {
    cs.FACE_MATCH: ("accent",),
    cs.FACE_FLOAT: ("surface",),
    cs.FACE_MODE_LINE: ("surface",),
    cs.FACE_MODE_LINE_INACTIVE: ("surface", "muted"),
    cs.FACE_TAB: ("muted",),
    cs.FACE_TAB_ACTIVE: ("surface",),
    cs.FACE_SEPARATOR: ("border",),
}


def test_face_default_names_both_colours_as_palette_keys() -> None:
    d = cs.FACE_DEFAULT.default
    assert d.fg in cs.CORE_PALETTE_KEYS and d.bg in cs.CORE_PALETTE_KEYS


@pytest.mark.parametrize("setting", [*ROLES, *SYNTAX], ids=lambda s: s.name)
def test_role_and_syntax_faces_use_palette_keys_only(setting: Setting[Style]) -> None:
    """So a theme's palette restyles them all."""
    d = setting.default
    assert all(c is None or c in cs.CORE_PALETTE_KEYS for c in (d.fg, d.bg)), setting.name


@pytest.mark.parametrize("setting", list(SYNTAX_CHILDREN), ids=lambda s: s.name)
def test_syntax_children_are_named_under_a_syntax_root_and_use_palette_keys(setting: Setting[Style]) -> None:
    """``markup-heading`` draws ``@markup.heading``; its first segment is a
    root, so a theme restyling the root reaches the Captures under it."""
    d = setting.default
    assert setting.name.removeprefix("face.").split("-")[0] in {s.name.removeprefix("face.") for s in SYNTAX}
    assert d.inherit == SYNTAX_CHILDREN[setting]
    assert all(c is None or c in cs.CORE_PALETTE_KEYS for c in (d.fg, d.bg)), setting.name


def test_markup_draws_with_the_accent_and_diff_lines_with_success_and_error_colours() -> None:
    assert cs.FACE_MARKUP.default.inherit == ("accent",)
    assert cs.FACE_MARKUP_ITALIC.default.italic and cs.FACE_MARKUP_STRONG.default.bold
    assert (cs.FACE_DIFF_PLUS.default.fg, cs.FACE_DIFF_MINUS.default.fg) == (
        cs.FACE_SUCCESS.default.fg, cs.FACE_ERROR.default.fg)


@pytest.mark.parametrize("setting", list(INHERITS), ids=lambda s: s.name)
def test_chrome_faces_and_match_build_on_the_roles(setting: Setting[Style]) -> None:
    d = setting.default
    assert d.inherit == INHERITS[setting] and d.fg is None and d.bg is None


@pytest.mark.parametrize("setting", [cs.FACE_SELECTION, cs.FACE_MODE_LINE, cs.FACE_TAB_ACTIVE], ids=lambda s: s.name)
def test_selection_mode_line_and_active_tab_no_longer_reverse(setting: Setting[Style]) -> None:
    assert not setting.default.reverse


@pytest.mark.parametrize("setting", [cs.FACE_UNSAFE, cs.FACE_CURSOR_SECONDARY, cs.FACE_OWNER_LABEL],
                         ids=lambda s: s.name)
def test_markers_keep_reverse(setting: Setting[Style]) -> None:
    """Reverse stands out whatever the palette is."""
    assert setting.default.reverse is True


def test_terminal_ansi_colours_follow_the_palette() -> None:
    assert [s.default.fg for s in cs.FACE_TERMINAL_ANSI] == [
        "base-0", "red", "green", "yellow", "blue", "magenta", "cyan", "base-5",
        "base-3", "red", "green", "yellow", "blue", "magenta", "cyan", "base-7",
    ]


def test_every_key_a_core_face_names_is_a_core_palette_key() -> None:
    for s in [*FACES, *cs.FACE_TERMINAL_ANSI]:
        for colour in (s.default.fg, s.default.bg):
            assert colour is None or colour.startswith("#") or colour in cs.CORE_PALETTE_KEYS, s.name


@pytest.mark.parametrize("setting", [cs.VIEW_GAP, cs.VIEW_MARGIN], ids=lambda s: s.name)
def test_gap_and_margin_are_read_globally(setting: Setting[Any]) -> None:
    """They belong to the window, not to a View."""
    assert setting.read_at == "global" and setting.workspace is None


@pytest.mark.parametrize(
    "setting", [cs.VIEW_PADDING, cs.VIEW_BORDER, cs.VIEW_RADIUS, cs.VIEW_CHROME], ids=lambda s: s.name
)
def test_per_view_chrome_is_read_at_the_view_and_any_directory_may_set_it(setting: Setting[Any]) -> None:
    """Cosmetic and bounded, and the agent floor holds whatever they say,
    so a hostile repository gains nothing by setting them."""
    assert setting.read_at == "view" and setting.workspace == "always"


@pytest.mark.parametrize("setting", [cs.FACE_VIEW_BORDER, cs.FACE_VIEW_BORDER_ACTIVE], ids=lambda s: s.name)
def test_view_border_faces_are_read_per_view(setting: Setting[Any]) -> None:
    assert setting.read_at == "view"


def test_providers_settings_declared_and_disabled_parses_tables() -> None:
    from kelpye.interfaces.runtime.provider import DisabledProvider

    order, disabled, timeout, labelled = (
        cs.PROVIDERS_ORDER, cs.PROVIDERS_DISABLED, cs.PROVIDERS_TIMEOUT, cs.PROVIDERS_LABELLED_EDITS)
    assert (order.name, order.default, order.read_at) == ("providers.order", (), "buffer")
    assert validate(order, ["pyright", "ruff"]) == ("pyright", "ruff")
    assert (disabled.name, disabled.default, disabled.read_at) == ("providers.disabled", frozenset(), "buffer")
    assert disabled.merge and disabled.workspace in (None, "trusted")
    assert validate(disabled, [{"name": "pyright"}, {"request": "hover"}, {"name": "ruff", "request": "format"}]) == {
        DisabledProvider(name="pyright"), DisabledProvider(request="hover"),
        DisabledProvider(name="ruff", request="format")}
    assert (timeout.name, timeout.default, timeout.read_at) == ("providers.timeout", 2.0, "buffer")
    assert validate(timeout, 60) == 60.0 and validate(timeout, 0.5) == 0.5
    assert (labelled.name, labelled.default, labelled.read_at, labelled.user_only) == (
        "providers.labelled_edits", False, "global", True)
    for setting, bad in [
        (order, "pyright"), (order, ["Bad Name"]),
        (disabled, "pyright"), (disabled, [{}]), (disabled, [{"nme": "x"}]), (disabled, [{"name": "Bad Name"}]),
        (disabled, [{"request": "Hover"}]), (disabled, [{"name": 1}]),
        (timeout, 0), (timeout, -1), (timeout, 61), (timeout, True), (timeout, "2"),
    ]:
        with pytest.raises(ValueError):
            validate(setting, bad)
