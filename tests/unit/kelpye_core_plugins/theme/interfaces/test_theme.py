"""The bundled ``theme`` Plugin (kelpye_core_plugins/theme/interfaces):
theme files parsed as untrusted data, applied through a preset owner in
the ``configured`` Layer so the user's palette keys and faces win, switched
whole, refused to agents, and never fatal to a load.
"""

from __future__ import annotations

from kelpye_core_plugins import starter

import asyncio
import os
import tomllib
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, ClassVar

import pytest

from kelpye.interfaces import core_settings as cs
from kelpye.interfaces.config.settings import ConfigurationRefused
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.ui.client import start_core
from kelpye.interfaces.ui.style import Style
from kelpye_core_plugins.theme.interfaces import (
    BUNDLED,
    DEFAULT,
    MAX_FACES,
    MAX_FILE_BYTES,
    PLUGIN,
    SETTINGS,
    THEME,
    Theme,
    ThemeError,
    parse_theme,
)
from kelpye_core_plugins.theme.interfaces.commands import theme_list, theme_load
from tests.unit.interfaces.harness import async_test, core
from tests.unit.interfaces.runtime.trace_harness import named


DARK = {
    "base-0": "#101010", "base-1": "#181818", "base-2": "#202020", "base-3": "#606060",
    "base-4": "#909090", "base-5": "#c0c0c0", "base-6": "#e0e0e0", "base-7": "#f0f0f0",
    "red": "#c00000", "orange": "#c06000", "yellow": "#c0c000", "green": "#00c000",
    "cyan": "#00c0c0", "blue": "#0000c0", "purple": "#6000c0", "magenta": "#c000c0",
}
LIGHT = {k: "#" + "".join(f"{255 - int(v[i:i + 2], 16):02x}" for i in (1, 3, 5)) for k, v in DARK.items()}
"""A light theme: the dark one inverted. None is bundled, so tests bring their own."""


def toml(mode: str = "dark", palette: Mapping[str, str] = DARK, faces: str = "", extra: str = "") -> str:
    lines = [f'mode = "{mode}"', extra, "[palette]", *(f'{k} = "{v}"' for k, v in palette.items()), faces]
    return "\n".join(lines) + "\n"


T_DARK = toml(palette={**DARK, "t-extra": "#123456"},
              faces='[faces.keyword]\nfg = "red"\nbold = true\n[faces.function]\nfg = "#abcdef"\n',
              extra='description = "A test theme."')
T_LIGHT = toml("light", LIGHT, '[faces.keyword]\nfg = "blue"\n')


def theme_files(config: Path, **files: str) -> Path:
    """``config/themes/<name>.toml`` for each of ``files``; returns ``config``."""
    (config / "themes").mkdir(parents=True, exist_ok=True, mode=0o700)
    config.chmod(0o700)
    for name, text in files.items():
        (config / "themes" / f"{name.replace('_', '-')}.toml").write_text(text)
    return config


def theme_plugin() -> type[Any]:
    from kelpye_core_plugins.theme import ThemePlugin

    return ThemePlugin


@asynccontextmanager
async def themed(config: Path | None, *steps: Callable[[UserApi], Any]) -> AsyncIterator[UserApi]:
    """A core with ``config`` as its config directory and ``steps`` as init.py."""
    holder: dict[str, UserApi] = {}

    def init(api: UserApi) -> None:
        holder["api"] = api
        for step in steps:
            step(api)

    c = await start_core(config_dir=config, init=init)
    try:
        yield holder["api"]
    finally:
        await c.close()


def enable(name: str | None = None) -> Callable[[UserApi], None]:
    def step(api: UserApi) -> None:
        if name is None:
            api.enable(theme_plugin())
        else:
            api.enable(theme_plugin(), name=name)

    return step


def palette(api: UserApi) -> dict[str, str]:
    return dict(api.settings.get(cs.PALETTE))


def key_source(api: UserApi, key: str) -> tuple[str, str | None]:
    r = api.settings.resolve(cs.PALETTE)
    assert r.keys is not None
    return r.keys[key].source, r.keys[key].layer


def theme_values(api: UserApi) -> list[str]:
    """Every Setting a theme preset wrote a value of."""
    out = []
    for s in api.settings.declared():
        if any(e.provenance.source.startswith(f"{PLUGIN}:") for e in api.settings.resolve(s).stack):
            out.append(s.name)
    return out


def init_report(api: UserApi) -> str:
    return "".join(str(b.text) for b in api.buffers.all() if b.name == "*init*")


# --- declarations -------------------------------------------------------------------------------


def test_names_and_limits() -> None:
    assert (PLUGIN, theme_load.name, theme_list.name, DEFAULT) == ("theme", "theme-load", "theme-list", "default")
    assert (MAX_FILE_BYTES, MAX_FACES) == (64 * 1024, 256)


def test_the_theme_setting() -> None:
    assert (THEME.name, THEME.default, THEME.read_at) == ("theme.name", "gruvbox-dark", "global")
    assert SETTINGS == (THEME,)


@pytest.mark.parametrize("name", ["default", "gruvbox-dark", "a", "x1", "a" * 48])
def test_the_theme_setting_accepts_theme_names(name: str) -> None:
    assert THEME.validate is not None and THEME.validate(name) == name


@pytest.mark.parametrize("bad", ["", "Gruvbox", "-dark", "a" * 49, "../x", "a.toml", "a b", 1, None])
def test_the_theme_setting_rejects_anything_else(bad: Any) -> None:
    assert THEME.validate is not None
    with pytest.raises(ValueError):
        THEME.validate(bad)


def test_a_theme_error_is_a_value_error_naming_its_source_and_reason() -> None:
    e = ThemeError("missing key base-0", Path("/c/themes/x.toml"))
    assert isinstance(e, ValueError) and (e.reason, e.source) == ("missing key base-0", Path("/c/themes/x.toml"))
    assert "/c/themes/x.toml" in str(e) and "missing key base-0" in str(e)


def test_only_gruvbox_dark_is_bundled_and_it_fits_the_limits() -> None:
    files = sorted(p.name for p in BUNDLED.glob("*.toml"))
    assert files == ["gruvbox-dark.toml"]
    raw = (BUNDLED / "gruvbox-dark.toml").read_bytes()
    assert len(raw) <= MAX_FILE_BYTES
    data = tomllib.loads(raw.decode())
    assert data["mode"] == "dark" and set(cs.CORE_PALETTE_KEYS) <= set(data["palette"])


# --- parse_theme --------------------------------------------------------------------------------


def test_parse_reads_mode_description_palette_and_faces() -> None:
    src = Path("/c/themes/t-dark.toml")
    t = parse_theme("t-dark", T_DARK, source=src)
    assert isinstance(t, Theme)
    assert (t.name, t.mode, t.description, t.source) == ("t-dark", "dark", "A test theme.", src)
    assert dict(t.palette) == {**DARK, "t-extra": "#123456"}
    assert dict(t.faces) == {"keyword": Style(fg="red", bold=True), "function": Style(fg="#abcdef")}


def test_parse_accepts_bytes_and_a_theme_without_faces() -> None:
    t = parse_theme("t-light", T_LIGHT.replace('[faces.keyword]\nfg = "blue"\n', "").encode())
    assert t.mode == "light" and dict(t.faces) == {}


def test_the_bundled_gruvbox_dark_parses() -> None:
    t = parse_theme("gruvbox-dark", (BUNDLED / "gruvbox-dark.toml").read_text())
    assert t.mode == "dark" and set(cs.CORE_PALETTE_KEYS) <= set(t.palette)


BAD_FILES = {
    "too-big": toml(extra="# " + "x" * MAX_FILE_BYTES),
    "not-toml": "mode = ",
    "unknown-top-key": toml(extra='author = "me"'),
    "no-mode": toml().replace('mode = "dark"', ""),
    "bad-mode": toml("dim"),
    "long-description": toml(extra=f'description = "{"x" * 201}"'),
    "description-newline": toml(extra='description = "one\\ntwo"'),
    "description-multiline": toml(extra='description = """one\ntwo"""'),
    "description-control": toml(extra='description = "a\\u001b[31mb"'),
    "missing-core-key": toml(palette={k: v for k, v in DARK.items() if k != "base-0"}),
    "too-many-keys": toml(palette={**DARK, **{f"k{i}": "#000000" for i in range(49)}}),
    "palette-not-hex": toml(palette={**DARK, "blue": "red"}),
    "palette-bad-key": toml(palette={**DARK, "Blue": "#000000"}),
    "face-unknown-field": toml(faces='[faces.keyword]\ncolour = "red"\n'),
    "face-bad-colour": toml(faces='[faces.keyword]\nfg = "#red"\n'),
    "face-bad-name": toml(faces='[faces."Key Word"]\nfg = "red"\n'),
    "owner-label": toml(faces='[faces.owner-label]\nfg = "#ffffff"\n'),
    "view-border-agent": toml(faces='[faces.view-border-agent]\nfg = "#ffffff"\n'),
    "too-many-faces": toml(faces="".join(f'[faces.t-{i}]\nbold = true\n' for i in range(MAX_FACES + 1))),
}


@pytest.mark.parametrize("text", list(BAD_FILES.values()), ids=list(BAD_FILES))
def test_parse_rejects_with_a_theme_error_naming_the_source(text: str) -> None:
    src = Path("/c/themes/t-bad.toml")
    with pytest.raises(ThemeError) as e:
        parse_theme("t-bad", text, source=src)
    assert e.value.source == src and str(src) in str(e.value)


@pytest.mark.parametrize("name", ["default", "Bad", "", "-x", "a" * 49])
def test_parse_rejects_a_bad_or_reserved_name(name: str) -> None:
    with pytest.raises(ThemeError):
        parse_theme(name, T_DARK)


@pytest.mark.security
def test_a_file_at_the_size_limit_is_read_and_one_byte_over_is_not() -> None:
    body = toml()
    fits = body + "#" * (MAX_FILE_BYTES - len(body.encode()))
    assert parse_theme("t-big", fits).mode == "dark"
    with pytest.raises(ThemeError):
        parse_theme("t-big", fits + "#")


# --- reading theme files ------------------------------------------------------------------------


async def listing(config: Path) -> str:
    async with themed(config, enable()) as api:
        text = await api.commands.run(theme_list)
        assert isinstance(text, str)
        return text


@async_test
async def test_list_themes_finds_the_users_and_the_bundled_themes(tmp_path: Path) -> None:
    text = await listing(theme_files(tmp_path / "c", t_dark=T_DARK))
    assert "t-dark" in text and "A test theme." in text and str(tmp_path / "c" / "themes" / "t-dark.toml") in text
    assert "gruvbox-dark" in text and str(BUNDLED / "gruvbox-dark.toml") in text


@async_test
async def test_files_whose_stem_is_not_a_theme_name_are_ignored(tmp_path: Path) -> None:
    config = theme_files(tmp_path / "c", t_dark=T_DARK)
    for stem in ("Upper", "two words", "-dash", "a" * 49):
        (config / "themes" / f"{stem}.toml").write_text(T_DARK)
    text = await listing(config)
    assert "t-dark" in text
    for stem in ("Upper", "two words", "-dash", "a" * 49):
        assert stem not in text, stem


@pytest.mark.security
@async_test
async def test_only_regular_files_are_themes(tmp_path: Path) -> None:
    """A directory or FIFO named like a theme is never opened (a FIFO's
    read would block the core)."""
    config = theme_files(tmp_path / "c", t_dark=T_DARK)
    (config / "themes" / "t-dir.toml").mkdir()
    os.mkfifo(config / "themes" / "t-fifo.toml")
    text = await listing(config)
    assert "t-dark" in text and "t-dir" not in text and "t-fifo" not in text
    async with themed(config, enable("t-dark")) as api:
        for name in ("t-dir", "t-fifo"):
            with pytest.raises(ThemeError):
                await asyncio.wait_for(api.commands.run(theme_load.with_args(name=name)), 5)
        assert palette(api)["red"] == DARK["red"]


@pytest.mark.security
@async_test
async def test_a_huge_file_is_rejected_without_being_read_whole(tmp_path: Path) -> None:
    config = theme_files(tmp_path / "c", t_dark=T_DARK)
    with open(config / "themes" / "t-huge.toml", "wb") as f:
        f.write(T_DARK.encode())
        f.truncate(1 << 32)  # sparse: 4 GiB, never to be read whole
    async with themed(config, enable("t-dark")) as api:
        with pytest.raises(ThemeError):
            await asyncio.wait_for(api.commands.run(theme_load.with_args(name="t-huge")), 5)


# --- applying -----------------------------------------------------------------------------------


@async_test
async def test_the_default_theme_writes_nothing(tmp_path: Path) -> None:
    async with themed(theme_files(tmp_path / "c", t_dark=T_DARK), enable(DEFAULT)) as api:
        assert api.settings.get(THEME) == DEFAULT
        assert theme_values(api) == []
        assert palette(api) == dict(cs.DEFAULT_PALETTE)


@async_test
async def test_a_theme_sets_the_palette_and_its_faces_as_a_configured_preset(tmp_path: Path) -> None:
    async with themed(theme_files(tmp_path / "c", t_dark=T_DARK), enable("t-dark")) as api:
        assert palette(api) == {**DARK, "t-extra": "#123456"}
        assert key_source(api, "blue") == ("theme:t-dark", "configured")
        r = api.settings.resolve(cs.FACE_KEYWORD)
        assert r.value == Style(fg="red", bold=True)
        assert (r.provenance.source, r.provenance.layer) == ("theme:t-dark", "configured")


@async_test
async def test_the_starter_shows_gruvbox_dark_and_init_py_can_choose_another() -> None:
    """``theme.name`` defaults to gruvbox-dark; init.py choosing ``default``
    after enabling it is what holds, since the theme is applied when the
    load ends."""
    bundled = tomllib.loads((BUNDLED / "gruvbox-dark.toml").read_text())

    async with core(starter.activate, attach=False) as (api, _):
        assert api.settings.get(THEME) == "gruvbox-dark"
        assert palette(api) == bundled["palette"]
        assert key_source(api, "blue") == ("theme:gruvbox-dark", "configured")

    def init(api: UserApi) -> None:
        starter.activate(api)
        api.enable(theme_plugin(), name=DEFAULT)

    async with core(init, attach=False) as (api, _):
        assert api.settings.get(THEME) == DEFAULT
        assert palette(api) == dict(cs.DEFAULT_PALETTE)


T_LATE = cs.face("t-late-face", Style(fg="base-3"))


class Late(Plugin):
    """Declares a face, and is enabled after the theme Plugin."""

    name: ClassVar[str] = "t-latecomer"

    def activate(self, api: PluginApi) -> None:
        api.declare_setting(T_LATE)


@async_test
async def test_a_plugin_enabled_after_the_theme_plugin_gets_the_themes_face(tmp_path: Path) -> None:
    text = toml(faces='[faces.t-late-face]\nfg = "red"\nitalic = true\n')
    config = theme_files(tmp_path / "c", t_mine=text)
    async with themed(config, enable("t-mine"), lambda api: api.enable(Late)) as api:
        r = api.settings.resolve(T_LATE)
        assert r.value == Style(fg="red", italic=True) and r.provenance.source == "theme:t-mine"
        assert "t-late-face" not in init_report(api)  # declared when the theme was applied


@async_test
async def test_the_users_values_beat_the_themes_per_key_and_per_face(tmp_path: Path) -> None:
    def mine(api: UserApi) -> None:
        api.values.update(cs.PALETTE, {"blue": "#0000ff"})
        api.values.set(cs.FACE_KEYWORD, Style(fg="#ff0000"))

    async with themed(theme_files(tmp_path / "c", t_dark=T_DARK), mine, enable("t-dark")) as api:
        assert palette(api)["blue"] == "#0000ff" and key_source(api, "blue") == ("user", "user")
        assert palette(api)["red"] == DARK["red"]  # the theme's other keys stay
        assert api.settings.get(cs.FACE_KEYWORD) == Style(fg="#ff0000")  # the user's table whole
        assert api.settings.get(cs.FACE_FUNCTION) == Style(fg="#abcdef")  # the theme's other faces stay


@async_test
async def test_switching_removes_the_old_themes_values(tmp_path: Path) -> None:
    config = theme_files(tmp_path / "c", t_dark=T_DARK, t_light=T_LIGHT)
    async with themed(config, enable("t-dark")) as api:
        await api.commands.run(theme_load.with_args(name="t-light"))
        assert palette(api) == LIGHT  # t-extra went with t-dark
        assert api.settings.get(cs.FACE_FUNCTION) == cs.FACE_FUNCTION.default
        assert api.settings.get(cs.FACE_KEYWORD) == Style(fg="blue")
        await api.commands.run(theme_load.with_args(name=DEFAULT))
        assert theme_values(api) == [] and palette(api) == dict(cs.DEFAULT_PALETTE)


@async_test
async def test_applying_a_theme_records_its_name_as_a_label(tmp_path: Path) -> None:
    long_name = "t-" + "x" * 46  # the longest theme name still fits a Label
    config = theme_files(tmp_path / "c", t_dark=T_DARK, **{long_name: T_LIGHT})
    async with themed(config, enable("t-dark")) as api:
        api.profile.start()
        await api.commands.run(theme_load.with_args(name="t-dark"))
        await api.commands.run(theme_load.with_args(name=long_name))
        [short, long] = named(api, "theme.apply")
        assert ("theme", "t-dark") in short.attrs and type(dict(short.attrs)["theme"]) is str
        assert ("theme", long_name) in long.attrs


@async_test
async def test_load_theme_is_session_state_not_configuration(tmp_path: Path) -> None:
    config = theme_files(tmp_path / "c", t_dark=T_DARK, t_light=T_LIGHT)
    async with themed(config, enable("t-dark")) as api:
        await api.commands.run(theme_load.with_args(name="t-light"))
        r = api.settings.resolve(THEME)
        assert r.value == "t-dark" and r.provenance.source == "user"


@async_test
async def test_load_theme_reads_the_file_again(tmp_path: Path) -> None:
    config = theme_files(tmp_path / "c", t_dark=T_DARK)
    async with themed(config, enable("t-dark")) as api:
        theme_files(config, t_dark=T_DARK.replace(DARK["red"], "#ee0000"))
        await api.commands.run(theme_load.with_args(name="t-dark"))
        assert palette(api)["red"] == "#ee0000"


@async_test
async def test_an_invalid_file_raises_and_keeps_the_previous_theme(tmp_path: Path) -> None:
    config = theme_files(tmp_path / "c", t_dark=T_DARK, t_bad=toml(palette={"blue": "#000000"}))
    async with themed(config, enable("t-dark")) as api:
        with pytest.raises(ThemeError):
            await api.commands.run(theme_load.with_args(name="t-bad"))
        with pytest.raises(ThemeError):
            await api.commands.run(theme_load.with_args(name="t-nowhere"))
        assert palette(api) == {**DARK, "t-extra": "#123456"}


@async_test
async def test_a_users_file_shadows_the_bundled_one_and_list_themes_says_so(tmp_path: Path) -> None:
    config = theme_files(tmp_path / "c", gruvbox_dark=T_LIGHT)
    async with themed(config, enable("gruvbox-dark")) as api:
        assert palette(api) == LIGHT
        listing = await api.commands.run(theme_list)
        assert isinstance(listing, str)
        assert listing.index(DEFAULT) < listing.index("gruvbox-dark")
        assert "shadows" in listing and str(BUNDLED / "gruvbox-dark.toml") in listing


@async_test
async def test_load_theme_without_a_name_asks_from_the_themes_found() -> None:
    from tests.unit.interfaces.ui.ui_helpers import client, until

    async with core(enable()) as (api, _):  # no config directory: the bundled themes only
        task = asyncio.create_task(api.commands.run(theme_load))
        await until(lambda: task.done() or client(api).prompt.active is not None)
        active = client(api).prompt.active
        assert active is not None and {c.label for c in active.candidates} == {DEFAULT, "gruvbox-dark"}
        client(api).prompt.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.security
@pytest.mark.parametrize("name", ["t-light", DEFAULT])
@async_test
async def test_an_agent_sessions_load_theme_is_refused_whatever_its_permissions(tmp_path: Path, name: str) -> None:
    from tests.unit.interfaces.harness import allow_agents

    config = theme_files(tmp_path / "c", t_dark=T_DARK, t_light=T_LIGHT)
    async with themed(config, enable("t-dark"), lambda api: allow_agents(api, theme_load.name)) as api:
        session = api.child("t-session", label="Agent", agent_session=True)
        with session.acting(), pytest.raises(ConfigurationRefused):
            await api.commands.run(theme_load.with_args(name=name))
        assert palette(api) == {**DARK, "t-extra": "#123456"}


# --- never fatal at startup ---------------------------------------------------------------------


@pytest.mark.parametrize("name", ["t-nowhere", "t-bad"])
@async_test
async def test_a_bad_theme_name_at_startup_warns_and_keeps_the_core_defaults(tmp_path: Path, name: str) -> None:
    config = theme_files(tmp_path / "c", t_bad=toml(palette={"blue": "#000000"}))
    async with themed(config, enable(name)) as api:
        assert PLUGIN in api.core.plugins.enabled()
        assert palette(api) == dict(cs.DEFAULT_PALETTE) and theme_values(api) == []
        assert name in init_report(api)


@async_test
async def test_faces_no_one_declared_are_skipped_and_reported(tmp_path: Path) -> None:
    text = toml(faces='[faces.t-undeclared]\nbold = true\n[faces.keyword]\nfg = "red"\n')
    async with themed(theme_files(tmp_path / "c", t_odd=text), enable("t-odd")) as api:
        assert palette(api) == DARK and api.settings.get(cs.FACE_KEYWORD) == Style(fg="red")
        assert "t-undeclared" in init_report(api)


@async_test
async def test_a_themes_palette_restyles_another_plugins_faces(tmp_path: Path) -> None:
    """A Plugin's face that inherits a role follows the theme with no
    entry of its own: findandpick's match face, through ``match`` and ``accent``."""

    def findandpick(api: UserApi) -> None:
        from kelpye_core_plugins import FindAndPickPlugin

        api.enable(FindAndPickPlugin)

    config = theme_files(tmp_path / "c", t_dark=T_DARK)
    async with themed(config, findandpick, enable("t-dark")) as api:
        assert api.faces.explain("findandpick-match").style.fg == DARK["blue"]
