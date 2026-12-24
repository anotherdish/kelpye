"""Interface contract for directory config files (hosts/workspace.py):
which ``.kelpye/settings.toml`` files are read (``scope.config_files``),
when, and ``ConfigFileLoaded``.

Values here use ``workspace="always"`` so they apply without trust, unless
a test is about trust.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from pathlib import Path, PurePosixPath
from typing import Any

import pytest

from kelpye.interfaces.config.scope import DirectoryScope, GlobalScope, directory
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.core_settings import HOSTS, SCOPE_CONFIG_FILES, WORKSPACE_MARKERS
from kelpye.interfaces.hosts.host import ChangeKind, FsChange, Host
from kelpye.interfaces.hosts.location import LOCAL, HostId, Location
from kelpye.interfaces.runtime.events import ConfigFileLoaded, SettingChanged
from kelpye.interfaces.runtime.plugin import UserApi
from tests.unit.interfaces.harness import (
    async_test,
    core,
    file,
    logged,
    no_installed_plugins,
    workspace,
)
from tests.unit.fakes.hosts import FakeHost
from tests.unit.interfaces.ui.ui_helpers import until

pytestmark = pytest.mark.security

ALWAYS = Setting("t.always", int, 1, "Harmless.", read_at="buffer", workspace="always")
OTHER = Setting("t.other", int, 1, "Harmless too.", read_at="buffer", workspace="always")
TRUSTED = Setting("t.trusted", int, 1, "Default policy.", read_at="buffer")
NEVER = Setting("t.never", int, 1, "User only.", read_at="buffer", workspace="never")
CODE = Setting("t.code", int, 1, "Code only.", read_at="buffer", workspace="always", code_only=True)
GLOBAL_ONLY = Setting("t.global", int, 1, "Read globally.", read_at="global")


def declare(api: UserApi) -> None:
    for s in (ALWAYS, OTHER, TRUSTED, NEVER, CODE, GLOBAL_ONLY):
        api.declare_setting(s)
    api.values.set(WORKSPACE_MARKERS, (".git",))


def only_nearest(api: UserApi) -> None:
    declare(api)
    api.values.set(SCOPE_CONFIG_FILES, "nearest")


def config_file(directory: Path, toml: str) -> Location:
    (directory / ".kelpye").mkdir(parents=True, exist_ok=True)
    path = directory / ".kelpye" / "settings.toml"
    path.write_text(toml, encoding="utf-8")
    return Location.parse(path.as_uri())


def local(path: Path) -> Location:
    return Location(LOCAL, PurePosixPath(str(path)))


def loads(api: UserApi, of: Location) -> list[ConfigFileLoaded]:
    return [r.event for r in logged(api, ConfigFileLoaded) if r.event.file == of]


# --- which files ---------------------------------------------------------------------------------


@async_test
async def test_by_default_every_ancestors_file_is_read_innermost_winning(tmp_path: Path) -> None:
    config_file(tmp_path / "a", '"t.always" = 2\n"t.other" = 2\n')
    config_file(tmp_path / "a" / "b", '"t.always" = 3\n')
    async with core(declare, attach=False) as (api, _):
        b = await api.buffers.open(file(tmp_path, "a/b/c.txt"))
        r = api.settings.resolve(ALWAYS, b)
        assert (r.value, r.provenance.scope) == (3, directory(LOCAL, str(tmp_path / "a" / "b")))
        assert [s.value for s in r.stack[1:]] == [2]
        r = api.settings.resolve(OTHER, b)
        assert (r.value, r.provenance.scope) == (2, directory(LOCAL, str(tmp_path / "a")))


@async_test
async def test_nearest_reads_only_the_nearest_file_at_or_above_the_buffers_directory(tmp_path: Path) -> None:
    near = config_file(tmp_path / "a" / "b", '"t.always" = 3\n')
    far = config_file(tmp_path / "a", '"t.always" = 2\n"t.other" = 2\n')
    async with core(only_nearest, attach=False) as (api, _):
        b = await api.buffers.open(file(tmp_path, "a/b/c/d.txt"))
        assert api.settings.get(ALWAYS, b) == 3
        assert api.settings.get(OTHER, b) == 1
        assert len(loads(api, near)) == 1 and loads(api, far) == []


@async_test
async def test_nearest_keeps_every_ancestor_in_the_scope_path(tmp_path: Path) -> None:
    """Only which files are read changes: a value the user sets at any
    ancestor directory still applies."""
    config_file(tmp_path / "ws" / "sub", '"t.always" = 2\n')
    async with core(only_nearest, attach=False) as (api, _):
        b = await api.buffers.open(file(tmp_path, "ws/sub/a.txt"))
        dirs = [ref for ref in b.scope_path if isinstance(ref, DirectoryScope)]
        for d in (tmp_path / "ws" / "sub", tmp_path / "ws", tmp_path):
            assert directory(LOCAL, str(d)) in dirs
        api.in_scope(local(tmp_path / "ws")).values.set(OTHER, 5)
        assert api.settings.get(OTHER, b) == 5


@async_test
async def test_a_host_roots_file_is_never_read(tmp_path: Path) -> None:
    """Values at a Host's root never come from a file on the Host."""
    host = _NamedFakeHost({"/": None, "/.kelpye": None, "/.kelpye/settings.toml": b'"t.always" = 2\n',
                           "/a": None, "/a/x.txt": b"x"})

    class Factory:
        async def connect(self, id: HostId, config: Mapping[str, Any]) -> Host:
            return host

    def setup(api: UserApi) -> None:
        declare(api)
        api.provide_hosts("t-fake", Factory())
        api.values.set(HOSTS, {"fake": {"type": "t-fake"}})

    async with core(setup, attach=False) as (api, _):
        b = await api.buffers.open(Location.parse("fake:/a/x.txt"))
        assert loads(api, Location.parse("fake:/.kelpye/settings.toml")) == []
        assert api.settings.get(ALWAYS, b) == 1


class _NamedFakeHost(FakeHost):
    """A FakeHost known as ``fake``, whose watches never report a change."""

    @property
    def id(self) -> HostId:
        return HostId("fake")

    async def watch(self, path: PurePosixPath) -> AsyncIterator[FsChange]:
        await asyncio.Event().wait()
        yield FsChange(path, ChangeKind.MODIFIED)

    async def close(self) -> None:
        pass


# --- when ------------------------------------------------------------------------------------------


@async_test
async def test_each_directorys_file_is_read_once(tmp_path: Path) -> None:
    cfg = config_file(tmp_path / "d", '"t.always" = 2\n')
    async with core(declare, attach=False) as (api, _):
        await api.buffers.open(file(tmp_path, "d/a.txt"))
        await api.buffers.open(file(tmp_path, "d/b.txt"))
        await api.buffers.open(file(tmp_path, "d/sub/c.txt"))
        assert len(loads(api, cfg)) == 1


@async_test
async def test_create_and_set_directory_read_no_file(tmp_path: Path) -> None:
    d = tmp_path / "d"
    cfg = config_file(d, '"t.always" = 2\n')
    sub = config_file(d / "sub", '"t.always" = 3\n')
    async with core(declare, attach=False) as (api, _):
        owner = api.child("t-owner")
        with owner.acting():
            b = api.buffers.create("b", directory=local(d))
            assert api.settings.get(ALWAYS, b) == 1
            api.buffers.set_directory(b, local(d / "sub"))
        assert api.settings.get(ALWAYS, b) == 1
        assert loads(api, cfg) == [] and loads(api, sub) == []


@async_test
async def test_save_to_another_directory_reads_its_files(tmp_path: Path) -> None:
    config_file(tmp_path / "to", '"t.always" = 2\n')
    async with core(declare, attach=False) as (api, _):
        b = await api.buffers.open(file(tmp_path, "from/a.txt", "x"))
        assert api.settings.get(ALWAYS, b) == 1
        await api.buffers.save(b, to=local(tmp_path / "to" / "a.txt"))
        assert api.settings.get(ALWAYS, b) == 2


@async_test
async def test_a_changed_file_is_read_again_and_publishes_setting_changed(tmp_path: Path) -> None:
    cfg = config_file(tmp_path / "d", '"t.always" = 2\n')
    async with core(declare, attach=False) as (api, _):
        b = await api.buffers.open(file(tmp_path, "d/a.txt"))
        assert api.settings.get(ALWAYS, b) == 2
        config_file(tmp_path / "d", '"t.always" = 3\n')
        await until(lambda: api.settings.get(ALWAYS, b) == 3)
        await until(lambda: len(loads(api, cfg)) == 2)
        assert any(r.event.setting == ALWAYS for r in logged(api, SettingChanged))


@async_test
async def test_a_deleted_file_takes_its_values_with_it(tmp_path: Path) -> None:
    config_file(tmp_path / "d", '"t.always" = 2\n')
    async with core(declare, attach=False) as (api, _):
        b = await api.buffers.open(file(tmp_path, "d/a.txt"))
        assert api.settings.get(ALWAYS, b) == 2
        (tmp_path / "d" / ".kelpye" / "settings.toml").unlink()
        await until(lambda: api.settings.get(ALWAYS, b) == 1)


@async_test
async def test_a_file_created_in_a_directory_already_read_is_picked_up_by_the_next_open(tmp_path: Path) -> None:
    async with core(declare, attach=False) as (api, _):
        first = await api.buffers.open(file(tmp_path, "d/a.txt"))
        config_file(tmp_path / "d", '"t.always" = 2\n')
        second = await api.buffers.open(file(tmp_path, "d/b.txt"))
        assert api.settings.get(ALWAYS, second) == 2
        assert api.settings.get(ALWAYS, first) == 2  # the values are the directory's


@async_test
async def test_a_file_created_in_a_directory_already_read_is_picked_up_by_reload_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    no_installed_plugins(monkeypatch)
    async with core(declare, attach=False) as (api, _):
        b = await api.buffers.open(file(tmp_path, "d/a.txt"))
        config_file(tmp_path / "d", '"t.always" = 2\n')
        await api.commands.run("config-reload")
        assert api.settings.get(ALWAYS, b) == 2


@async_test
async def test_reload_config_looks_for_markers_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    no_installed_plugins(monkeypatch)
    root = workspace(tmp_path)
    async with core(declare, attach=False) as (api, _):
        b = await api.buffers.open(file(root, "d/a.txt"))
        (root / ".git").rename(root / "d" / ".git")
        await api.commands.run("config-reload")
        assert b.workspace_binding is not None and b.workspace_binding.workspace.root == local(root / "d")
        assert [w.root for w in api.workspaces.all()] == [local(root / "d")]


# --- ConfigFileLoaded --------------------------------------------------------------------------


@async_test
async def test_config_file_loaded_names_the_file_its_workspace_and_its_path(tmp_path: Path) -> None:
    root = workspace(tmp_path)
    d = root / "d"
    cfg = config_file(d, '"t.always" = 2\n')
    async with core(declare, attach=False) as (api, _):
        await api.buffers.open(file(tmp_path, "ws/d/a.txt"))
        [loaded] = loads(api, cfg)
        assert loaded.workspace is not None and loaded.workspace.root == local(root)
        assert loaded.scope[0] == directory(LOCAL, str(d)) and isinstance(loaded.scope[-1], GlobalScope)
        assert (loaded.pending, loaded.ignored, loaded.unknown) == ((), (), 0)


@async_test
async def test_config_file_loaded_outside_any_workspace_has_none(tmp_path: Path) -> None:
    cfg = config_file(tmp_path / "d", '"t.trusted" = 2\n')
    async with core(declare, attach=False) as (api, _):
        await api.buffers.open(file(tmp_path, "d/a.txt"))
        [loaded] = loads(api, cfg)
        assert loaded.workspace is None and loaded.pending == ("t.trusted",)


@async_test
async def test_config_file_loaded_lists_pending_and_ignored_names_but_no_values(tmp_path: Path) -> None:
    toml = ('"t.always" = 2\n"t.trusted" = 2\n"t.never" = 2\n"t.code" = 2\n"t.global" = 2\n'
            '"t.nope" = 2\n"t.other" = "not an int"\n')
    root = workspace(tmp_path, toml)
    async with core(declare, attach=False) as (api, _):
        await api.buffers.open(file(tmp_path, "ws/a.txt"))
        [loaded] = loads(api, Location.parse((root / ".kelpye" / "settings.toml").as_uri()))
        assert loaded.pending == ("t.trusted",)
        assert set(loaded.ignored) == {"t.never", "t.code", "t.global", "t.other"}
        assert loaded.unknown == 1
        assert "not an int" not in repr(loaded) and "t.nope" not in repr(loaded)
