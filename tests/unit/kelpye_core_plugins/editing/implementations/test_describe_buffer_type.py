"""editing's ``buffer-type-describe``: what a Buffer Type is, who registered
it, why the current Buffer has it, and the keys and Settings set at it.
"""

from __future__ import annotations

from typing import ClassVar

from kelpye.interfaces.core_settings import TAB_WIDTH
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.text.buffer_type import TEXT, BufferType
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye_core_plugins import EditingPlugin
from kelpye_core_plugins.editing.interfaces.commands import buffer_save
from tests.unit.interfaces.harness import async_test, core, view

NOTES = BufferType("notes", "Notes", parent=TEXT, doc="Plain notes.")


class NotesPlugin(Plugin):
    name: ClassVar[str] = "notes"

    def activate(self, api: PluginApi) -> None:
        api.register_buffer_type(NOTES)
        scoped = api.in_scope(NOTES)
        scoped.keymap.bind(KeyBind("C-c n", buffer_save))
        scoped.values.set(TAB_WIDTH, 2)


def setup(api: UserApi) -> None:
    api.enable(EditingPlugin)
    api.enable(NotesPlugin)


@async_test
async def test_describe_buffer_type_shows_its_lineage_origin_keys_and_settings() -> None:
    async with core(setup) as (api, _):
        b = api.buffers.create("n", type=NOTES)
        v = view(api)
        v.show(b)
        body = await api.commands.run("buffer-type-describe", view=v, name="notes")
        assert isinstance(body, str)
        assert body.startswith("notes (Notes)\n\nPlain notes.")
        assert "Lineage: notes → text (file type)" in body
        assert "Registered by: notes" in body
        assert "n is notes: " in body
        assert "  any state, bound by notes:\n    C-c n  buffer-save\n" in body
        assert f"{TAB_WIDTH.name} = 2  from notes at notes type" in body


@async_test
async def test_describe_buffer_type_lists_what_waits_for_an_unregistered_type() -> None:
    later = BufferType("later", "Later", parent=TEXT)

    def waiting(api: UserApi) -> None:
        setup(api)
        api.in_scope(later).keymap.bind(KeyBind("C-c l", buffer_save))

    async with core(waiting) as (api, _):
        body = await api.commands.run("buffer-type-describe", view=view(api), name="later")
        assert isinstance(body, str)
        assert body.startswith("later: not registered by any Plugin")
        assert "  any state, bound by user:\n    C-c l  buffer-save  (" in body or \
            "  any state, bound by user:\n    C-c l  buffer-save\n" in body
