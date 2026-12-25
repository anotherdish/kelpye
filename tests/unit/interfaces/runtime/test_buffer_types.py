"""Buffer Types through the core: registration, choosing a Buffer's type,
contributions at a type's Scope, and the View Types a View takes
(text/buffer_type.py, Buffers, Registrar.in_scope, PluginApi, ui.initial_view_types).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import make_dataclass
from pathlib import Path
from typing import Any, ClassVar

import pytest

from kelpye.interfaces.config.scope import GLOBAL, BufferScope, DirectoryScope, GlobalScope
from kelpye.interfaces.config.settings import ConfigurationRefused, Setting
from kelpye.interfaces.core_settings import INITIAL_VIEW_TYPES, TYPE_FILES
from kelpye.interfaces.hosts.workspace import TrustSource
from kelpye.interfaces.runtime.events import BufferChanged, BufferTypeChanged
from kelpye.interfaces.runtime.extension import ActivationRule, Extension, Registrar, ScopeTarget
from kelpye.interfaces.runtime.plugin import Plugin, PluginApi, UserApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.buffer_type import CORE_TYPES, SPECIAL, TEXT, BufferType
from kelpye.interfaces.text.text import Position
from kelpye.interfaces.ui.keymap import Bound, KeyBind, parse_keys
from kelpye.interfaces.ui.view_type import INPUT, LIVE_INPUT, ViewType
from tests.unit.interfaces.harness import (
    NORMAL,
    async_test,
    cmd,
    core,
    edit,
    file,
    logged,
    register_types,
    within,
    workspace,
)
from tests.unit.interfaces.ui.ui_helpers import client, until

PYTHON = BufferType("python", "Python", parent=TEXT)
DJANGO = BufferType("django", "Django", parent=PYTHON)
MARKDOWN = BufferType("markdown", "Markdown", parent=TEXT)
REPL = BufferType("repl", "IPython", parent=SPECIAL)
FORGED_REPL = BufferType("repl", "Not the repl", parent=TEXT)  # equal to REPL: a type is its name
NOTE: Setting[str] = Setting("t.note", str, "", "A test Setting.", read_at="buffer")


def plugin(name: str, activate: Callable[[PluginApi], None] = lambda api: None) -> type[Plugin]:
    class P(Plugin):
        def activate(self, api: PluginApi) -> None:
            activate(api)

    P.name = name  # type: ignore[misc]
    return P


def types_plugin(*types: BufferType, name: str = "types") -> type[Plugin]:
    def activate(api: PluginApi) -> None:
        for t in types:
            api.register_buffer_type(t)

    return plugin(name, activate)


def with_types(*types: BufferType) -> Callable[[UserApi], None]:
    return lambda api: api.enable(types_plugin(*types))


class Repl:
    """A stand-in repl Plugin: registers ``REPL``, keeps its PluginApi and
    creates one Console at activation."""

    def __init__(self) -> None:
        self.api: PluginApi | None = None
        self.console: Buffer | None = None

        def activate(api: PluginApi) -> None:
            self.api = api
            api.register_buffer_type(REPL)
            self.console = api.buffers.create("*console*", type=REPL)

        self.cls = plugin("repl", activate)

    def setup(self, api: UserApi) -> None:
        api.enable(self.cls)


def resolve(api: UserApi, spec: str, at: Any, type: ViewType | None = None) -> str | None:
    r = api.keys.resolve(parse_keys(spec), within(api, at, type) if type else at)
    return r.command if isinstance(r, Bound) else None


# --- registration -----------------------------------------------------------------


@async_test
async def test_the_core_types_are_registered_first() -> None:
    async with core(attach=False) as (api, _):
        assert tuple(api.buffer_types.all()[: len(CORE_TYPES)]) == CORE_TYPES
        assert api.buffer_types.get("special") == SPECIAL


@async_test
async def test_a_plugin_registers_a_type_it_then_owns() -> None:
    async with core(with_types(PYTHON), attach=False) as (api, _):
        assert api.buffer_types.get("python") == PYTHON
        prov = api.buffer_types.provenance(PYTHON)
        assert prov is not None and prov.source == "types"
        assert api.buffer_types.provenance(MARKDOWN) is None


@pytest.mark.parametrize("t", [BufferType("orphan", "Orphan"), DJANGO])
@async_test
async def test_register_needs_a_registered_parent(t: BufferType) -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(ValueError):
            api.register_buffer_type(t)


@pytest.mark.parametrize("t", [BufferType("special", "S", parent=TEXT), BufferType("text", "T", parent=SPECIAL)])
@async_test
async def test_core_type_names_cannot_be_registered(t: BufferType) -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(ValueError):
            api.register_buffer_type(t)


@async_test
async def test_another_plugin_cannot_take_a_registered_name() -> None:
    async with core(with_types(PYTHON), attach=False) as (api, _):
        with pytest.raises(ValueError):
            api.register_buffer_type(BufferType("python", "Mine", parent=TEXT))


@async_test
async def test_the_same_owner_registering_again_replaces_the_value() -> None:
    async with core(attach=False) as (api, _):
        api.register_buffer_type(PYTHON)
        b = api.buffers.create("a", type=PYTHON)
        api.register_buffer_type(BufferType("python", "Python 3", parent=TEXT))
        found = api.buffer_types.get("python")
        assert found is not None and found.label == "Python 3"
        assert b.type.label == "Python 3"


@pytest.mark.security
@async_test
async def test_a_name_keeps_its_family() -> None:
    async with core(attach=False) as (api, _):
        api.register_buffer_type(PYTHON)
        with pytest.raises(ValueError):
            api.register_buffer_type(BufferType("python", "Python", parent=SPECIAL))


@pytest.mark.security
@async_test
async def test_a_name_keeps_its_family_after_its_plugin_goes_away() -> None:
    types = types_plugin(MARKDOWN)
    async with core(lambda api: api.enable(types), attach=False) as (api, _):
        api.disable(types)
        with pytest.raises(ValueError):
            api.register_buffer_type(BufferType("markdown", "Markdown", parent=SPECIAL))


@pytest.mark.security
@async_test
async def test_only_the_owner_registers_types_under_its_owned_type() -> None:
    repl = Repl()
    async with core(repl.setup, attach=False) as (api, _):
        with pytest.raises(PermissionError):
            api.register_buffer_type(BufferType("my-repl", "Mine", parent=REPL))
        assert repl.api is not None
        repl.api.register_buffer_type(BufferType("repl-log", "Log", parent=REPL))


# --- creating and the Scope path -------------------------------------------------------


@async_test
async def test_a_created_buffer_is_text_unless_given_a_type() -> None:
    async with core(with_types(PYTHON), attach=False) as (api, _):
        assert api.buffers.create("a").type == TEXT
        assert api.buffers.create("b", type=PYTHON).type == PYTHON


@async_test
async def test_create_with_an_unregistered_type_raises() -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(ValueError):
            api.buffers.create("a", type=MARKDOWN)


@pytest.mark.security
@pytest.mark.parametrize("t", [REPL, FORGED_REPL])
@async_test
async def test_only_the_registering_plugin_creates_buffers_of_an_owned_type(t: BufferType) -> None:
    async with core(Repl().setup, attach=False) as (api, _):
        with pytest.raises(PermissionError):
            api.buffers.create("fake console", type=t)


@async_test
async def test_the_registering_plugin_and_its_sub_owners_create_its_owned_type() -> None:
    repl = Repl()
    async with core(repl.setup, attach=False) as (api, _):
        assert repl.console is not None and repl.console.type == REPL
        assert repl.api is not None
        with repl.api.child("console-2").acting():
            assert repl.api.buffers.create("*console 2*", type=REPL).type == REPL


@async_test
async def test_the_path_holds_the_type_lineage_between_buffer_and_global() -> None:
    async with core(with_types(PYTHON, DJANGO), attach=False) as (api, _):
        b = api.buffers.create("a", type=DJANGO)
        kinds = [type(r) for r in b.scope_path]
        assert isinstance(b.scope, BufferScope) and GLOBAL in b.scope_path
        assert [r for r in b.scope_path if isinstance(r, BufferType)] == [DJANGO, PYTHON, TEXT]
        assert kinds.index(BufferType) < kinds.index(GlobalScope)


@async_test
async def test_a_view_path_holds_its_buffers_type() -> None:
    async with core(with_types(PYTHON)) as (api, _):
        v = client(api).layout.open(api.buffers.create("a", type=PYTHON))
        assert PYTHON in v.scope_path


# --- choosing a file Buffer's type --------------------------------------------------------


def python_rules(api: PluginApi) -> None:
    api.register_buffer_type(PYTHON)
    api.buffer_type_files(PYTHON, "*.py")


@async_test
async def test_a_file_takes_the_type_of_a_matching_rule(tmp_path: Path) -> None:
    async with core(lambda api: api.enable(plugin("py", python_rules)), attach=False) as (api, _):
        b = await api.buffers.open(file(tmp_path, "a.py"))
        t = await api.buffers.open(file(tmp_path, "a.txt"))
        assert b.type == PYTHON and t.type == TEXT
        chosen = api.buffer_types.chosen(b)
        assert chosen is not None and chosen.source == "py"
        assert api.buffer_types.chosen(t) is None
        assert api.buffer_types.for_location(file(tmp_path, "c.py"))[0] == PYTHON


@pytest.mark.parametrize("globs", [(), ("src/*.py",)])
@async_test
async def test_buffer_type_files_rejects_no_globs_or_a_slash(globs: tuple[str, ...]) -> None:
    async with core(with_types(PYTHON), attach=False) as (api, _):
        with pytest.raises(ValueError):
            api.buffer_type_files(PYTHON, *globs)


@async_test
async def test_the_users_rules_beat_plugins_and_later_plugins_beat_earlier(tmp_path: Path) -> None:
    def rule(name: str, t: BufferType) -> type[Plugin]:
        return plugin(name, lambda p: p.buffer_type_files(t, "*.md"))

    async with core(with_types(PYTHON, MARKDOWN), attach=False) as (api, _):
        api.enable(rule("first", PYTHON))
        api.enable(rule("second", MARKDOWN))
        assert (await api.buffers.open(file(tmp_path, "a.md"))).type == MARKDOWN
        api.buffer_type_files(PYTHON, "*.md")
        assert (await api.buffers.open(file(tmp_path, "b.md"))).type == PYTHON


@async_test
async def test_a_rule_added_later_chooses_again_before_returning(tmp_path: Path) -> None:
    async with core(with_types(PYTHON), attach=False) as (api, _):
        b = await api.buffers.open(file(tmp_path, "a.py"))
        assert b.type == TEXT
        api.buffer_type_files(PYTHON, "*.py")
        assert b.type == PYTHON


@async_test
async def test_a_rule_for_an_unregistered_type_waits_for_it(tmp_path: Path) -> None:
    async with core(attach=False) as (api, _):
        api.buffer_type_files(PYTHON, "*.py")
        b = await api.buffers.open(file(tmp_path, "a.py"))
        assert b.type == TEXT
        api.enable(types_plugin(PYTHON))
        assert b.type == PYTHON


@async_test
async def test_a_type_its_plugins_rule_chose_goes_with_the_plugin(tmp_path: Path) -> None:
    py = plugin("py", python_rules)
    async with core(lambda api: api.enable(py), attach=False) as (api, _):
        b = await api.buffers.open(file(tmp_path, "a.py"))
        api.disable(py)
        assert b.type == TEXT


@async_test
async def test_the_type_files_setting_beats_rules_and_chooses_again(tmp_path: Path) -> None:
    async with core(with_types(PYTHON, MARKDOWN), attach=False) as (api, _):
        api.buffer_type_files(PYTHON, "*.md")
        b = await api.buffers.open(file(tmp_path, "a.md"))
        assert b.type == PYTHON
        api.values.set(TYPE_FILES, {"*.md": "markdown"})
        assert b.type == MARKDOWN


@pytest.mark.security
@async_test
async def test_only_a_trusted_workspace_sets_type_files(tmp_path: Path) -> None:
    async with core(with_types(MARKDOWN), attach=False) as (api, _):
        workspace(tmp_path, '"buffers.type_files" = { "*.txt" = "markdown" }\n')
        b = await api.buffers.open(file(tmp_path, "ws/a.txt"))
        assert b.containing_workspace is not None and b.type == TEXT
        assert api.buffer_types.for_location(file(tmp_path, "ws/b.txt"))[0] == TEXT
        await api.workspaces.trust(b.containing_workspace.root, TrustSource.COMMAND)
        assert b.type == MARKDOWN
        chosen = api.buffer_types.chosen(b)
        assert chosen is not None and isinstance(chosen.scope, DirectoryScope)


@async_test
async def test_type_files_tables_merge_along_the_path(tmp_path: Path) -> None:
    async with core(with_types(PYTHON, MARKDOWN), attach=False) as (api, _):
        api.values.set(TYPE_FILES, {"*.py": "python"})
        workspace(tmp_path, '"buffers.type_files" = { "*.md" = "markdown" }\n')
        md = await api.buffers.open(file(tmp_path, "ws/a.md"))
        assert md.containing_workspace is not None
        await api.workspaces.trust(md.containing_workspace.root, TrustSource.COMMAND)
        py = await api.buffers.open(file(tmp_path, "ws/a.py"))
        assert (md.type, py.type) == (MARKDOWN, PYTHON)


@pytest.mark.security
@async_test
async def test_no_rule_or_setting_gives_an_owned_type(tmp_path: Path) -> None:
    async with core(Repl().setup, attach=False) as (api, _):
        for t in (REPL, FORGED_REPL):
            with pytest.raises(ValueError):
                api.buffer_type_files(t, "*.py")
        api.values.set(TYPE_FILES, {"*.py": "repl", "*.txt": "prompt"})
        assert (await api.buffers.open(file(tmp_path, "a.py"))).type == TEXT
        assert (await api.buffers.open(file(tmp_path, "a.txt"))).type == TEXT


@pytest.mark.security
@async_test
async def test_a_forged_rule_never_gives_a_type_registered_later_as_owned(tmp_path: Path) -> None:
    repl = Repl()
    async with core(attach=False) as (api, _):
        api.buffer_type_files(FORGED_REPL, "*.py")  # nothing named repl is registered yet
        b = await api.buffers.open(file(tmp_path, "a.py"))
        api.enable(repl.cls)
        assert b.type == TEXT


@async_test
async def test_saving_under_a_new_name_chooses_again(tmp_path: Path) -> None:
    async with core(with_types(PYTHON), attach=False) as (api, _):
        api.buffer_type_files(PYTHON, "*.py")
        b = await api.buffers.open(file(tmp_path, "a.txt"))
        await api.buffers.save(b, to=file(tmp_path, "a.py"))
        assert b.type == PYTHON


# --- explicit types: open(type=) and set_type -----------------------------------------------


class Lsp(Extension):
    name: ClassVar[str] = "t-lsp"
    Config: ClassVar[type] = make_dataclass("Config", [], frozen=True)

    def attach(self, registrar: Registrar, target: ScopeTarget) -> None:
        registrar.keymap.bind(KeyBind("C-c l", cmd("t-lsp")))


def lsp_for_python(api: UserApi) -> None:
    api.enable(types_plugin(PYTHON, MARKDOWN))
    api.buffer_type_files(PYTHON, "*.py")
    api.register_extension(Lsp)
    api.add_rule(ActivationRule.types("lsp", Lsp, PYTHON))


@async_test
async def test_open_as_a_type_skips_the_rules_and_their_extensions(tmp_path: Path) -> None:
    async with core(lsp_for_python, attach=False) as (api, _):
        b = await api.buffers.open(file(tmp_path, "a.py"), type=MARKDOWN)
        assert b.type == MARKDOWN
        assert not any("t-lsp" in name for name, _, _ in api.extensions(b))


@pytest.mark.security
@async_test
async def test_open_as_an_owned_type_raises_even_for_its_owner(tmp_path: Path) -> None:
    repl = Repl()
    async with core(repl.setup, attach=False) as (api, _):
        assert repl.api is not None
        with pytest.raises(PermissionError):
            await repl.api.buffers.open(file(tmp_path, "a.py"), type=REPL)


@async_test
async def test_set_type_sticks_until_set_back_to_none(tmp_path: Path) -> None:
    async with core(with_types(PYTHON, MARKDOWN), attach=False) as (api, _):
        api.buffer_type_files(PYTHON, "*.py")
        b = await api.buffers.open(file(tmp_path, "a.py"))
        api.buffers.set_type(b, MARKDOWN)
        await api.buffers.save(b, to=file(tmp_path, "b.py"))
        assert b.type == MARKDOWN
        api.buffers.set_type(b, None)
        assert b.type == PYTHON


@async_test
async def test_set_type_with_an_unregistered_type_raises() -> None:
    async with core(attach=False) as (api, _):
        with pytest.raises(ValueError):
            api.buffers.set_type(api.buffers.create("a"), MARKDOWN)


@pytest.mark.security
@async_test
async def test_set_type_never_gives_or_takes_an_owned_type() -> None:
    repl = Repl()
    async with core(repl.setup, attach=False) as (api, _):
        for t in (REPL, FORGED_REPL):
            with pytest.raises(PermissionError):
                api.buffers.set_type(api.buffers.create("a"), t)
        assert repl.api is not None and repl.console is not None
        with pytest.raises(PermissionError):
            repl.api.buffers.set_type(repl.console, TEXT)


@pytest.mark.security
@async_test
async def test_set_type_refuses_another_plugins_generated_buffer() -> None:
    made: list[Buffer] = []

    def activate(api: PluginApi) -> None:
        api.register_buffer_type(PYTHON)
        made.append(api.buffers.create("*generated*"))

    async with core(lambda api: api.enable(plugin("gen", activate)), attach=False) as (api, _):
        with pytest.raises(PermissionError):
            api.buffers.set_type(made[0], PYTHON)


@pytest.mark.security
@async_test
async def test_an_agent_may_set_a_file_type_but_not_an_owned_one(tmp_path: Path) -> None:
    async with core(lambda api: (api.enable(types_plugin(PYTHON)), Repl().setup(api)), attach=False) as (api, _):
        b = await api.buffers.open(file(tmp_path, "a.txt"))
        session = api.child("s", label="Agent", agent_session=True)
        with session.acting():
            api.buffers.set_type(b, PYTHON)
            with pytest.raises(PermissionError):
                api.buffers.set_type(b, REPL)
        [rec] = [r for r in logged(api, BufferTypeChanged) if r.event.buffer == b.id]
        assert rec.source == session.owner


@pytest.mark.security
@pytest.mark.parametrize("t", [PYTHON, MARKDOWN])  # registered, and not yet registered
@async_test
async def test_an_agent_cannot_bind_or_set_at_a_type(t: BufferType) -> None:
    async with core(with_types(PYTHON), attach=False) as (api, _):
        api.declare_setting(NOTE)
        session = api.child("s", label="Agent", agent_session=True)
        with session.acting():
            with pytest.raises(ConfigurationRefused):
                session.in_scope(t).keymap.bind(KeyBind("C-c x", cmd("t-x")))
            with pytest.raises(ConfigurationRefused):
                session.in_scope(t).values.set(NOTE, "agent")


@async_test
async def test_a_type_change_is_published_once_with_why() -> None:
    async with core(with_types(PYTHON), attach=False) as (api, _):
        b = api.buffers.create("a")
        api.buffers.set_type(b, PYTHON)
        api.buffers.set_type(b, PYTHON)
        changes = [r.event for r in logged(api, BufferTypeChanged) if r.event.buffer == b.id]
        assert [(e.previous, e.type) for e in changes] == [(TEXT, PYTHON)]
        assert PYTHON in changes[0].scope and changes[0].provenance is not None


@async_test
async def test_a_type_change_reaches_subscribers_at_the_new_type_only() -> None:
    async with core(with_types(PYTHON, MARKDOWN)) as (api, _):  # a Client's Frames drain the queue
        at_python: list[Any] = []
        at_markdown: list[Any] = []
        api.in_scope(PYTHON).subscribe(BufferTypeChanged, lambda r: at_python.append(r.event))
        api.in_scope(MARKDOWN).subscribe(BufferTypeChanged, lambda r: at_markdown.append(r.event))
        b = api.buffers.create("a", type=PYTHON)
        api.buffers.set_type(b, MARKDOWN)
        await until(lambda: bool(at_markdown))
        assert not at_python


@async_test
async def test_a_buffer_given_a_type_keeps_it_when_the_types_plugin_goes_away() -> None:
    types = types_plugin(PYTHON)
    async with core(lambda api: api.enable(types), attach=False) as (api, _):
        b = api.buffers.create("a", type=PYTHON)
        api.disable(types)
        assert b.type == PYTHON
        assert not [r for r in logged(api, BufferTypeChanged) if r.event.buffer == b.id]


# --- contributing at a type -------------------------------------------------------------------


@async_test
async def test_keys_at_a_type_apply_to_its_buffers_only() -> None:
    async with core(with_types(PYTHON), attach=False) as (api, _):
        api.in_scope(PYTHON).keymap.bind(KeyBind("C-c r", cmd("t-run")))
        assert resolve(api, "C-c r", api.buffers.create("a", type=PYTHON)) == "t-run"
        assert resolve(api, "C-c r", api.buffers.create("b")) is None


@async_test
async def test_layers_are_buffer_then_type_then_parent_then_user() -> None:
    async with core(with_types(PYTHON, DJANGO), attach=False) as (api, _):
        b = api.buffers.create("a", type=DJANGO)
        api.keymap.bind(*(KeyBind(f"C-c {k}", cmd("t-user")) for k in "abcd"))
        api.in_scope(PYTHON).keymap.bind(*(KeyBind(f"C-c {k}", cmd("t-python")) for k in "abc"))
        api.in_scope(DJANGO).keymap.bind(*(KeyBind(f"C-c {k}", cmd("t-django")) for k in "ab"))
        api.in_scope(b).keymap.bind(KeyBind("C-c a", cmd("t-buffer")))
        got = [resolve(api, f"C-c {k}", b) for k in "abcd"]
        assert got == ["t-buffer", "t-django", "t-python", "t-user"]


@async_test
async def test_a_binding_at_a_type_and_a_view_type_beats_one_at_the_view_type() -> None:
    async with core(with_types(PYTHON), attach=False) as (api, _):
        b = api.buffers.create("a", type=PYTHON)
        api.in_scope(NORMAL).keymap.bind(KeyBind("x", cmd("t-user")))
        api.in_scope(PYTHON & NORMAL).keymap.bind(KeyBind("x", cmd("t-python")))
        assert resolve(api, "x", b, NORMAL) == "t-python"


@async_test
async def test_live_input_keeps_an_editing_schemes_bindings_out() -> None:
    """The repl's case: evil's normal-state keys don't reach LIVE_INPUT;
    GLOBAL keys still do."""
    repl = Repl()
    async with core(repl.setup, attach=False) as (api, _):
        api.in_scope(NORMAL).keymap.bind(KeyBind("d", cmd("t-delete")))
        api.keymap.bind(KeyBind("M-x", cmd("t-execute")))
        api.in_scope(REPL & LIVE_INPUT).keymap.bind(KeyBind("RET", cmd("t-submit")))
        assert repl.console is not None
        console = repl.console
        assert resolve(api, "d", console, LIVE_INPUT) is None
        assert resolve(api, "M-x", console, LIVE_INPUT) == "t-execute"
        assert resolve(api, "RET", console, LIVE_INPUT) == "t-submit"


@async_test
async def test_contributions_at_an_unregistered_type_wait_for_it() -> None:
    async with core(attach=False) as (api, _):
        api.in_scope(PYTHON).keymap.bind(KeyBind("C-c r", cmd("t-run")))
        api.enable(types_plugin(PYTHON))
        assert resolve(api, "C-c r", api.buffers.create("a", type=PYTHON)) == "t-run"


@async_test
async def test_setting_values_at_a_type_apply_to_its_buffers() -> None:
    async with core(with_types(PYTHON), attach=False) as (api, _):
        api.declare_setting(NOTE)
        api.values.set(NOTE, "user")
        api.in_scope(PYTHON).values.set(NOTE, "python")
        assert api.settings.get(NOTE, api.buffers.create("a", type=PYTHON)) == "python"
        assert api.settings.get(NOTE, api.buffers.create("b")) == "user"


@async_test
async def test_a_subscription_at_a_type_sees_events_of_its_buffers_only() -> None:
    async with core(with_types(PYTHON)) as (api, _):  # a Client's Frames drain the queue
        seen: list[Any] = []
        api.in_scope(PYTHON).subscribe(BufferChanged, lambda r: seen.append(r.event.buffer))
        py, txt = api.buffers.create("a", type=PYTHON), api.buffers.create("b")
        edit(txt, Position(0, 0), "x")
        edit(py, Position(0, 0), "x")
        await until(lambda: bool(seen))
        assert seen == [py.id]


# --- minor modes for a type ------------------------------------------------------------------


@async_test
async def test_a_types_rule_attaches_and_detaches_with_the_type() -> None:
    async with core(lsp_for_python, attach=False) as (api, _):
        b = api.buffers.create("a", type=PYTHON)
        assert resolve(api, "C-c l", b) == "t-lsp"
        api.buffers.set_type(b, MARKDOWN)
        assert resolve(api, "C-c l", b) is None


# --- the View Types a View takes --------------------------------------------------------------


@async_test
async def test_a_view_takes_the_initial_types_at_its_path() -> None:
    async with core(with_types(PYTHON)) as (api, _):
        register_types(api)
        api.values.update(INITIAL_VIEW_TYPES, {INPUT: NORMAL})
        api.in_scope(PYTHON).values.update(INITIAL_VIEW_TYPES, {INPUT: LIVE_INPUT})
        assert client(api).layout.open(api.buffers.create("a", type=PYTHON)).types == (LIVE_INPUT,)
        assert client(api).layout.open(api.buffers.create("b")).types == (NORMAL,)


@async_test
async def test_showing_another_buffer_takes_its_initial_types() -> None:
    async with core(with_types(PYTHON)) as (api, _):
        register_types(api)
        api.values.update(INITIAL_VIEW_TYPES, {INPUT: NORMAL})
        api.in_scope(PYTHON).values.update(INITIAL_VIEW_TYPES, {INPUT: LIVE_INPUT})
        v = client(api).layout.open(api.buffers.create("a", type=PYTHON))
        v.show(api.buffers.create("b"))
        assert NORMAL in v.types


@async_test
async def test_a_type_change_resets_the_types_of_views_showing_it() -> None:
    async with core(with_types(PYTHON)) as (api, _):
        register_types(api)
        api.values.update(INITIAL_VIEW_TYPES, {INPUT: NORMAL})
        api.in_scope(PYTHON).values.update(INITIAL_VIEW_TYPES, {INPUT: LIVE_INPUT})
        b = api.buffers.create("a")
        v = client(api).layout.open(b)
        api.buffers.set_type(b, PYTHON)
        assert LIVE_INPUT in v.types


@async_test
async def test_owned_types_start_in_no_editing_scheme() -> None:
    repl = Repl()
    async with core(repl.setup) as (api, _):
        register_types(api)
        api.values.update(INITIAL_VIEW_TYPES, {INPUT: NORMAL})
        assert repl.console is not None
        assert client(api).layout.open(repl.console).types == ()


@async_test
async def test_config_may_give_an_owned_type_an_initial_type() -> None:
    repl = Repl()
    async with core(repl.setup) as (api, _):
        register_types(api)
        api.values.update(INITIAL_VIEW_TYPES, {INPUT: NORMAL})
        api.in_scope(REPL).values.update(INITIAL_VIEW_TYPES, {INPUT: NORMAL})
        assert repl.console is not None
        assert client(api).layout.open(repl.console).types == (NORMAL,)
