"""Declarations in core_settings.py: validators, code-only flags and the
WorkspacePolicy of every Setting a hostile repository could abuse.
"""

from __future__ import annotations

from typing import Any

import pytest

from kelpye.interfaces import core_settings as cs
from kelpye.interfaces.config.scope import DEFAULT, USER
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
def test_commands_hosts_and_limits_are_never_set_by_a_workspace(setting: Setting[Any]) -> None:
    assert setting.workspace == "never"


@pytest.mark.security
def test_embed_limit_settings_are_never_set_by_a_workspace() -> None:
    for s in ALL:
        if s.name.startswith(("embeds.", "files.", "events.", "profile.", "input.")):
            assert s.workspace == "never", s.name


@pytest.mark.security
def test_owner_label_face_is_never_set_by_a_workspace() -> None:
    assert cs.FACE_OWNER_LABEL.workspace == "never"


@pytest.mark.security
@pytest.mark.parametrize(
    "setting", [f for f in FACES if f is not cs.FACE_OWNER_LABEL], ids=lambda s: s.name
)
def test_faces_need_a_trusted_workspace(setting: Setting[Any]) -> None:
    assert setting.workspace == "trusted"


@async_test
async def test_core_declares_every_core_setting() -> None:
    async with core(attach=False) as (api, _):
        for s in ALL:
            assert api.settings.find(s.name) == s, s.name
            assert api.settings.get(s, (USER, DEFAULT)) == s.default, s.name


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
def test_agent_session_settings_are_never_set_by_a_workspace(setting: Setting[Any]) -> None:
    assert setting.workspace == "never"
