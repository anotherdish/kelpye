"""Declarations in core_settings.py: validators, code-only flags, where
each Setting is read (``read_at``) and the WorkspacePolicy of every Setting
a hostile repository could abuse.
"""

from __future__ import annotations

from typing import Any

import pytest

from kelpye.interfaces import core_settings as cs
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.ui.style import Style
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


@pytest.mark.parametrize(
    "value", [{"nope": 1}, {"fg": "red"}, {"bold": "yes"}, "#ffffff", 3, ["fg"]]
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


def test_cursor_shape_by_state_maps_key_states_to_shapes() -> None:
    assert validate(cs.CURSOR_SHAPE_BY_STATE, {"insert": "bar", "replace": "underline"}) == {
        "insert": "bar", "replace": "underline"}
    assert cs.CURSOR_SHAPE_BY_STATE.default == {}


@pytest.mark.parametrize("bad", [{"insert": "blob"}, {"": "bar"}, ["insert"], {"x" * 40: "bar"}])
def test_cursor_shape_by_state_rejects_bad_tables(bad: Any) -> None:
    with pytest.raises(ValueError):
        validate(cs.CURSOR_SHAPE_BY_STATE, bad)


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
    s.name for s in (cs.CURSOR_SHAPE, cs.CURSOR_SHAPE_BY_STATE, cs.VIEW_TITLE, cs.MODE_LINE, cs.INITIAL_KEY_STATE,
                     cs.PROMPT_RANK, cs.SHOW_MODE_LINE, cs.FOCUSABLE, cs.DEDICATED, cs.COMMANDS_DISABLED,
                     cs.VIEW_PADDING, cs.VIEW_BORDER, cs.VIEW_RADIUS, cs.VIEW_CHROME, cs.VISIT_PLACEMENT, *FACES)
} - {f.name for f in GLOBAL_FACES}
BUFFER_READ = {s.name for s in (cs.TAB_WIDTH, cs.INDENT_FUNCTION)}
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
    assert validate(cs.COMMANDS_DISABLED, ["find-file", "t.x"]) == frozenset({"find-file", "t.x"})
    assert validate(cs.COMMANDS_DISABLED, frozenset()) == frozenset()


@pytest.mark.parametrize(
    "bad", ["find-file", ["Bad Name"], [1], {"a": 1}, [f"c{i}" for i in range(1025)], None],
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
    assert cs.FACE_VIEW_BORDER.default == Style(fg="#3c3c3c")
    assert cs.FACE_VIEW_BORDER_ACTIVE.default == Style(inherit=("view-border",), fg="#569cd6")
    assert cs.FACE_VIEW_BORDER_AGENT.default == Style(fg="#d7ba7d")
    assert cs.FACE_VIEW_BORDER_AGENT.name == "face.view-border-agent"


def test_view_border_agent_validates_like_any_face() -> None:
    assert validate(cs.FACE_VIEW_BORDER_AGENT, {"fg": "#ffffff"}) == Style(fg="#ffffff")
    with pytest.raises(ValueError):
        validate(cs.FACE_VIEW_BORDER_AGENT, {"fg": "red"})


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
