"""lang's language Buffer Types: registered with their globs, children of
TEXT, and left to another owner that registered the name first."""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.text.buffer_type import SPECIAL, TEXT, BufferType
from kelpye_core_plugins.lang import LangPlugin
from kelpye_core_plugins.lang.interfaces import PLUGIN
from kelpye_core_plugins.lang.interfaces.buffer_types import FILES, GO, JSX, MARKDOWN, PROTO, PYTHON, TSX, TYPESCRIPT
from kelpye_core_plugins.lsp.interfaces import CATALOGUE
from tests.unit.interfaces.harness import async_test, core, file


def test_every_type_is_a_file_type_with_its_parent_listed_first() -> None:
    seen: set[BufferType] = set()
    for t, globs in FILES.items():
        assert t.is_a(TEXT) and not t.owned and globs
        assert t.parent is TEXT or t.parent in seen, t
        seen.add(t)


def test_catalogue_language_ids_name_lang_types() -> None:
    names = {t.name for t in FILES}
    for spec in CATALOGUE.values():
        assert set(spec.language_ids) <= names
    assert CATALOGUE["typescript-language-server"].language_id(TSX) == "typescriptreact"


@async_test
async def test_files_take_lang_types(tmp_path: Path) -> None:
    async with core(lambda api: api.enable(LangPlugin), attach=False) as (api, _):
        for name, t in (("a.py", PYTHON), ("main.go", GO), ("x.tsx", TSX), ("README.md", MARKDOWN),
                        ("api.proto", PROTO)):
            b = await api.buffers.open(file(tmp_path, name))
            assert b.type == t, name
            p = api.buffer_types.provenance(b.type)
            assert p is not None and p.source == PLUGIN
        tsx = await api.buffers.open(file(tmp_path, "y.tsx"))
        assert tsx.type.is_a(TYPESCRIPT) and not tsx.type.is_a(JSX)
        txt = await api.buffers.open(file(tmp_path, "notes.txt"))
        assert txt.type == TEXT


class Mine(Plugin):
    """Registers its own ``python`` and an owned ``markdown`` before lang."""

    name: ClassVar[str] = "mine"

    def activate(self, api: PluginApi) -> None:
        api.register_buffer_type(BufferType("python", "My Python", parent=TEXT))
        api.register_buffer_type(BufferType("markdown", "Notes", parent=SPECIAL))


@async_test
async def test_a_name_registered_first_is_left_to_its_owner(tmp_path: Path) -> None:
    def setup(api: UserApi) -> None:
        api.enable(Mine)
        api.enable(LangPlugin)

    async with core(setup, attach=False) as (api, _):
        assert "lang" in api.core.plugins.enabled()
        b = await api.buffers.open(file(tmp_path, "a.py"))
        assert b.type == PYTHON and b.type.label == "My Python"  # lang's glob, mine's type
        md = await api.buffers.open(file(tmp_path, "a.md"))
        assert md.type == TEXT  # an owned type is never chosen
        go = await api.buffers.open(file(tmp_path, "main.go"))
        assert go.type == GO
