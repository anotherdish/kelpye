"""Interface contract for face provenance (ui/faces.py, ``PluginApi.faces``)
and ``face-describe``: the faces a style is built from, which face and
owner set each field, which palette key a colour came from and who set
that key, and that the explained style is what a Frame draws.
"""

from __future__ import annotations

from typing import ClassVar

import pytest

from kelpye.interfaces import core_settings as cs
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.text.text import Position as P
from kelpye.interfaces.text.text import Range
from kelpye.interfaces.ui.decoration import Span
from kelpye.interfaces.ui.faces import FaceExplanation, FieldSource
from kelpye.interfaces.ui.style import Style
from kelpye_core_plugins.editing import EditingPlugin
from tests.unit.interfaces.harness import async_test, core, view
from tests.unit.interfaces.ui.ui_helpers import until


BASE = cs.face("t-base", Style(bold=True, bg="#000001"))
KW = cs.face("t-kw", Style(fg="t-ink", inherit=("t-base",)))
GHOST = cs.face("t-ghost", Style(fg="t-missing"))


class Dark(Plugin):
    """Writes ``t-ink`` through a preset, as a theme does."""

    name: ClassVar[str] = "t-theme"

    def activate(self, api: PluginApi) -> None:
        api.preset("dark").values.update(cs.PALETTE, {"t-ink": "#123456"})


def declared(api: UserApi) -> None:
    for s in (BASE, KW, GHOST):
        api.declare_setting(s)


def field(e: FaceExplanation, name: str) -> FieldSource:
    [f] = [f for f in e.fields if f.field == name]
    return f


@async_test
async def test_the_chain_lists_the_applied_faces_lowest_priority_first() -> None:
    async with core(declared, attach=False) as (api, _):
        e = api.faces.explain("t-kw")
        assert (e.face, e.chain, e.declared) == ("t-kw", ("default", "t-base", "t-kw"), True)


@async_test
async def test_each_field_names_the_face_and_owner_that_set_it() -> None:
    def setup(api: UserApi) -> None:
        declared(api)
        api.values.set(KW, Style(fg="#ff0000", inherit=("t-base",)))

    async with core(setup, attach=False) as (api, _):
        e = api.faces.explain("t-kw")
        fg, bg, bold = field(e, "fg"), field(e, "bg"), field(e, "bold")
        assert (fg.value, fg.face, fg.provenance.source, fg.provenance.layer) == ("#ff0000", "t-kw", "user", "user")
        assert (fg.key, fg.key_provenance) == (None, None)
        assert (bg.value, bg.face, bg.provenance.scope) == ("#000001", "t-base", None)  # a declared default
        assert (bold.value, bold.face) == (True, "t-base")
        assert {f.field for f in e.fields} == {"fg", "bg", "bold"}  # default's fg is replaced


@async_test
async def test_a_colour_from_a_palette_key_names_the_key_and_who_set_it() -> None:
    def setup(api: UserApi) -> None:
        declared(api)
        api.enable(Dark)

    async with core(setup, attach=False) as (api, _):
        fg = field(api.faces.explain("t-kw"), "fg")
        assert (fg.value, fg.face, fg.key) == ("#123456", "t-kw", "t-ink")
        assert fg.key_provenance is not None
        assert (fg.key_provenance.source, fg.key_provenance.layer) == ("t-theme:dark", "configured")


@async_test
async def test_the_default_faces_colours_name_the_built_in_palette_keys() -> None:
    async with core(attach=False) as (api, _):
        e = api.faces.explain("default")
        fg = field(e, "fg")
        assert (fg.value, fg.key, e.chain, e.fallback) == (cs.DEFAULT_PALETTE["base-5"], "base-5", ("default",), False)
        assert fg.key_provenance is not None and fg.key_provenance.layer == "default"


@async_test
async def test_keys_the_palette_lacks_are_listed() -> None:
    async with core(declared, attach=False) as (api, _):
        e = api.faces.explain("t-ghost")
        assert e.missing_keys == (("t-ghost", "t-missing"),)
        assert field(e, "fg").face == "default"


@async_test
async def test_a_default_face_left_without_colours_falls_back_to_the_built_in_palette() -> None:
    async with core(lambda api: api.values.set(cs.FACE_DEFAULT, Style(fg="t-missing", bg="t-missing")),
                    attach=False) as (api, _):
        e = api.faces.explain("default")
        assert e.fallback
        assert (e.style.fg, e.style.bg) == (cs.DEFAULT_PALETTE["base-5"], cs.DEFAULT_PALETTE["base-0"])


@async_test
async def test_an_undeclared_face_is_still_explained() -> None:
    async with core(attach=False) as (api, _):
        e = api.faces.explain("t-nobody")
        assert (e.declared, e.chain) == (False, ("default", "t-nobody"))


@pytest.mark.security
@pytest.mark.parametrize("face", ["owner-label", "view-border-agent"])
@async_test
async def test_a_core_only_face_is_explained_as_a_plugins_stack_draws_it(face: str) -> None:
    async with core(attach=False) as (api, _):
        e = api.faces.explain(face)
        assert e.chain == ("default",) and e.style == api.faces.explain("default").style


@async_test
async def test_the_explained_style_is_what_a_frame_draws_at_that_view() -> None:
    def setup(api: UserApi) -> None:
        declared(api)
        api.enable(Dark)

    async with core(setup) as (api, d):
        assert d is not None
        v = view(api)
        b = api.buffers.create("t", text="kw")
        v.show(b)
        api.in_scope(b).values.update(cs.PALETTE, {"t-ink": "#abcdef"})  # this Buffer's palette
        api.decoration_layer(b, "t").replace([Span(Range(P(0, 0), P(0, 2)), "t-kw")], version=b.version)
        await until(lambda: d.frame is not None and d.view_frame(v.id) is not None and d.lines(v.id)[0].startswith("kw"))
        vf = d.view_frame(v.id)
        assert vf is not None and d.frame is not None
        drawn = d.frame.styles[vf.lines[0].runs[0].style]
        e = api.faces.explain("t-kw", v)
        assert e.style == drawn and e.style.fg == "#abcdef"
        assert api.faces.explain("t-kw").style.fg == "#123456"  # GLOBAL reads the theme's


# --- face-describe ------------------------------------------------------------------------------


@async_test
async def test_describe_face_is_a_command_of_the_editing_plugin() -> None:
    async with core(lambda api: api.enable(EditingPlugin), attach=False) as (api, _):
        spec = api.commands.get("face-describe")
        assert spec is not None and spec.provenance.source == "editing"


@async_test
async def test_describe_face_shows_each_fields_face_key_and_source() -> None:
    def setup(api: UserApi) -> None:
        declared(api)
        api.enable(EditingPlugin)
        api.enable(Dark)

    async with core(setup) as (api, _):
        body = await api.commands.run("face-describe", name="t-kw")
        assert isinstance(body, str)
        for expected in ("t-kw", "t-base", "#123456", "t-ink", "t-theme:dark", "configured"):
            assert expected in body, expected


@pytest.mark.security
@pytest.mark.parametrize("face", ["owner-label", "view-border-agent"])
@async_test
async def test_describe_face_says_a_core_only_face_is_the_cores_own(face: str) -> None:
    async with core(lambda api: api.enable(EditingPlugin)) as (api, _):
        body = await api.commands.run("face-describe", name=face)
        assert isinstance(body, str)
        for expected in (face, "core", "#rrggbb", "GLOBAL", "built-in palette", "ui/chrome.py"):
            assert expected in body, expected
