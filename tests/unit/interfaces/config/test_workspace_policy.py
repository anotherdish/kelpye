"""Interface contract for WorkspacePolicy, code-only Settings and Workspace
Trust (config/settings.py, hosts/workspace.py).

A Workspace's ``.kelpye/settings.toml`` is untrusted data from a repository.
Assumed file format: one dotted Setting name per key, e.g. ``"t.trusted" = 2``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

import pytest

from kelpye.interfaces.config.scope import directory
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.core_settings import WORKSPACE_MARKERS
from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.hosts.workspace import TrustSource
from kelpye.interfaces.runtime.events import ConfigFileLoaded, SettingChanged
from kelpye.interfaces.runtime.extension import Extension, Registrar, ScopeTarget
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.buffer import Buffer
from tests.unit.interfaces.harness import async_test, core, file, logged, workspace

pytestmark = pytest.mark.security

TRUSTED = Setting("t.trusted", int, 1, "Default policy.", read_at="buffer")
ALWAYS = Setting("t.always", int, 1, "Harmless.", read_at="buffer", workspace="always")
NEVER = Setting("t.never", int, 1, "User only.", read_at="buffer", workspace="never")
CODE = Setting("t.code", int, 1, "Code only.", read_at="buffer", workspace="always", code_only=True)
GLOBAL_ONLY = Setting("t.global", int, 1, "Read globally.", read_at="global")

TOML = '"t.trusted" = 2\n"t.always" = 2\n"t.never" = 2\n"t.code" = 2\n"t.global" = 2\n'


class Ext(Extension):
    name: ClassVar[str] = "ext"

    @dataclass(frozen=True)
    class Config:
        level: int = 0

    def attach(self, registrar: Registrar, target: ScopeTarget) -> None:
        pass


def declare(api: UserApi) -> None:
    for s in (TRUSTED, ALWAYS, NEVER, CODE, GLOBAL_ONLY):
        api.declare_setting(s)
    api.register_extension(Ext)


async def open_in_workspace(api: UserApi, tmp_path: Path, toml: str = TOML) -> Buffer:
    workspace(tmp_path, toml)
    buffer = await api.buffers.open(file(tmp_path, "ws/a.txt"))
    assert buffer.containing_workspace is not None
    return buffer


def enabled(api: UserApi) -> Setting[bool]:
    s = api.settings.find("ext.enabled")
    assert s is not None
    return s


@async_test
async def test_untrusted_workspace_values_are_ignored_and_pending(tmp_path: Path) -> None:
    async with core(declare, attach=False) as (api, _):
        b = await open_in_workspace(api, tmp_path)
        assert not api.workspaces.is_trusted(b.containing_workspace)  # type: ignore[arg-type]
        r = api.settings.resolve(TRUSTED, b)
        assert r.value == 1
        assert [i.value for i in r.ignored] == [2]
        [loaded] = [rec.event for rec in logged(api, ConfigFileLoaded) if rec.event.workspace == b.containing_workspace]
        assert "t.trusted" in loaded.pending
        assert "t.always" not in loaded.pending


@async_test
async def test_always_policy_applies_untrusted(tmp_path: Path) -> None:
    async with core(declare, attach=False) as (api, _):
        b = await open_in_workspace(api, tmp_path)
        assert api.settings.get(ALWAYS, b) == 2


@async_test
async def test_trust_activates_pending_values_and_publishes_setting_changed(tmp_path: Path) -> None:
    async with core(declare, attach=False) as (api, _):
        b = await open_in_workspace(api, tmp_path)
        assert b.containing_workspace is not None
        await api.workspaces.trust(b.containing_workspace.root, TrustSource.COMMAND)
        assert api.workspaces.is_trusted(b.containing_workspace)
        assert api.settings.get(TRUSTED, b) == 2
        assert any(r.event.setting == TRUSTED for r in logged(api, SettingChanged))


@async_test
async def test_revoking_trust_deactivates_values(tmp_path: Path) -> None:
    async with core(declare, attach=False) as (api, _):
        b = await open_in_workspace(api, tmp_path)
        assert b.containing_workspace is not None
        await api.workspaces.trust(b.containing_workspace.root, TrustSource.COMMAND)
        await api.workspaces.untrust(b.containing_workspace.root)
        assert api.settings.get(TRUSTED, b) == 1


@async_test
async def test_never_policy_ignored_even_when_trusted(tmp_path: Path) -> None:
    async with core(declare, attach=False) as (api, _):
        b = await open_in_workspace(api, tmp_path)
        assert b.containing_workspace is not None
        await api.workspaces.trust(b.containing_workspace.root, TrustSource.COMMAND)
        r = api.settings.resolve(NEVER, b)
        assert r.value == 1
        assert [i.value for i in r.ignored] == [2]


@async_test
async def test_code_only_never_taken_from_config(tmp_path: Path) -> None:
    async with core(declare, attach=False) as (api, _):
        b = await open_in_workspace(api, tmp_path)
        assert b.containing_workspace is not None
        await api.workspaces.trust(b.containing_workspace.root, TrustSource.COMMAND)
        r = api.settings.resolve(CODE, b)
        assert r.value == 1
        assert [i.value for i in r.ignored] == [2]


@async_test
async def test_globally_read_setting_never_taken_from_a_directory_file(tmp_path: Path) -> None:
    async with core(declare, attach=False) as (api, _):
        b = await open_in_workspace(api, tmp_path)
        assert b.containing_workspace is not None
        await api.workspaces.trust(b.containing_workspace.root, TrustSource.COMMAND)
        r = api.settings.resolve(GLOBAL_ONLY, b)
        assert r.value == 1
        assert [i.value for i in r.ignored] == [2]


@async_test
async def test_code_only_settable_from_python() -> None:
    async with core(declare, attach=False) as (api, _):
        api.values.set(CODE, 3)
        assert api.settings.get(CODE) == 3


@async_test
async def test_untrusted_workspace_can_turn_an_extension_off(tmp_path: Path) -> None:
    async with core(declare, attach=False) as (api, _):
        b = await open_in_workspace(api, tmp_path, '"ext.enabled" = false\n')
        assert api.settings.get(enabled(api), b) is False


@async_test
async def test_untrusted_workspace_cannot_turn_an_extension_on(tmp_path: Path) -> None:
    async with core(declare, attach=False) as (api, _):
        api.values.set(enabled(api), False)
        b = await open_in_workspace(api, tmp_path, '"ext.enabled" = true\n')
        r = api.settings.resolve(enabled(api), b)
        assert r.value is False
        assert [i.value for i in r.ignored] == [True]


@async_test
async def test_extension_config_fields_follow_trusted_policy(tmp_path: Path) -> None:
    async with core(declare, attach=False) as (api, _):
        level = api.settings.find("ext.level")
        assert level is not None and (level.workspace, level.read_at) == (None, "view")  # None: "trusted"
        b = await open_in_workspace(api, tmp_path, '"ext.level" = 5\n')
        assert api.settings.get(level, b) == 0


def git_markers(api: UserApi) -> None:
    declare(api)
    api.values.set(WORKSPACE_MARKERS, (".git",))


def config_file(directory: Path, toml: str) -> None:
    (directory / ".kelpye").mkdir(parents=True, exist_ok=True)
    (directory / ".kelpye" / "settings.toml").write_text(toml, encoding="utf-8")


@async_test
async def test_trust_covers_nested_workspaces_and_their_files(tmp_path: Path) -> None:
    """Trusting a root covers every directory beneath it, a nested marked
    Workspace included."""
    root = workspace(tmp_path)
    (root / "sub" / ".git").mkdir(parents=True)
    config_file(root / "sub", '"t.trusted" = 3\n')
    async with core(git_markers, attach=False) as (api, _):
        b = await api.buffers.open(file(tmp_path, "ws/sub/a.txt"))
        assert b.containing_workspace is not None and Path(b.containing_workspace.root.path) == root / "sub"
        assert api.settings.get(TRUSTED, b) == 1
        await api.workspaces.trust(Location.parse(root.as_uri()), TrustSource.COMMAND)
        assert api.workspaces.is_trusted(b.containing_workspace)
        r = api.settings.resolve(TRUSTED, b)
        assert (r.value, r.provenance.scope) == (3, directory(LOCAL, str(root / "sub")))


@async_test
async def test_a_directory_file_outside_any_workspace_is_untrusted(tmp_path: Path) -> None:
    config_file(tmp_path / "loose", '"t.trusted" = 3\n"t.always" = 4\n')
    async with core(git_markers, attach=False) as (api, _):
        b = await api.buffers.open(file(tmp_path, "loose/a.txt"))
        assert b.containing_workspace is None
        r = api.settings.resolve(TRUSTED, b)
        assert r.value == 1 and [i.value for i in r.ignored] == [3]
        assert api.settings.get(ALWAYS, b) == 4


@async_test
async def test_an_explicitly_opened_workspace_without_markers_can_be_trusted(tmp_path: Path) -> None:
    """A directory opened explicitly as a Workspace is its subtree's
    Workspace even with no marker, so trusting it applies its config."""
    plain = tmp_path / "plain"
    config_file(plain, '"t.trusted" = 3\n')
    async with core(git_markers, attach=False) as (api, _):
        ws = await api.workspaces.open(Location.parse(plain.as_uri()))
        b = await api.buffers.open(file(tmp_path, "plain/a.txt"))
        assert b.containing_workspace == ws
        assert api.settings.get(TRUSTED, b) == 1
        await api.workspaces.trust(ws.root, TrustSource.COMMAND)
        r = api.settings.resolve(TRUSTED, b)
        assert (r.value, r.provenance.scope) == (3, directory(LOCAL, str(plain)))


@async_test
async def test_trust_applies_after_a_restart_only_with_a_state_dir(tmp_path: Path) -> None:
    state = tmp_path / "state"
    for saved in (None, state):
        async with core(declare, attach=False, state_dir=saved) as (api, _):
            b = await open_in_workspace(api, tmp_path)
            assert b.containing_workspace is not None
            await api.workspaces.trust(b.containing_workspace.root, TrustSource.COMMAND)
        async with core(declare, attach=False, state_dir=saved) as (api, _):
            b = await open_in_workspace(api, tmp_path)
            assert api.settings.get(TRUSTED, b) == (2 if saved else 1)
