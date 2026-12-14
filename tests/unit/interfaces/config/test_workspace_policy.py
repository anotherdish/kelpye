"""Interface contract for WorkspacePolicy, code-only Settings and Workspace
Trust (config/settings.py, hosts/workspace.py, ADR 0005, ADR 0006).

A Workspace's ``.kelpye/settings.toml`` is untrusted data from a repository.
Assumed file format: one dotted Setting name per key, e.g. ``"t.trusted" = 2``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

import pytest

from kelpye.interfaces.config.scope import DEFAULT, USER
from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.runtime.events import SettingChanged, WorkspaceOpened
from kelpye.interfaces.runtime.extension import Extension, Registrar, ScopeTarget
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.buffer import Buffer
from tests.unit.interfaces.harness import async_test, core, file, logged, workspace

pytestmark = pytest.mark.security

TRUSTED = Setting("t.trusted", int, 1, "Default policy.")
ALWAYS = Setting("t.always", int, 1, "Harmless.", workspace="always")
NEVER = Setting("t.never", int, 1, "User only.", workspace="never")
CODE = Setting("t.code", int, 1, "Code only.", workspace="always", code_only=True)

TOML = '"t.trusted" = 2\n"t.always" = 2\n"t.never" = 2\n"t.code" = 2\n'


class Ext(Extension):
    name: ClassVar[str] = "ext"

    @dataclass(frozen=True)
    class Config:
        level: int = 0

    def attach(self, at: Registrar, target: ScopeTarget) -> None:
        pass


def declare(api: UserApi) -> None:
    for s in (TRUSTED, ALWAYS, NEVER, CODE):
        api.declare_setting(s)
    api.register_extension(Ext)


async def open_in_workspace(api: UserApi, tmp_path: Path, toml: str = TOML) -> Buffer:
    workspace(tmp_path, toml)
    buffer = await api.buffers.open(file(tmp_path, "ws/a.txt"))
    assert buffer.workspace is not None
    return buffer


def enabled(api: UserApi) -> Setting[bool]:
    s = api.settings.find("ext.enabled")
    assert s is not None
    return s


@async_test
async def test_untrusted_workspace_values_are_ignored_and_pending(tmp_path: Path) -> None:
    async with core(declare, attach=False) as (api, _):
        b = await open_in_workspace(api, tmp_path)
        assert not api.workspaces.is_trusted(b.workspace)  # type: ignore[arg-type]
        r = api.settings.resolve(TRUSTED, b.scope)
        assert r.value == 1
        assert [i.value for i in r.ignored] == [2]
        [opened] = [rec.event for rec in logged(api, WorkspaceOpened)]
        assert "t.trusted" in opened.pending
        assert "t.always" not in opened.pending


@async_test
async def test_always_policy_applies_untrusted(tmp_path: Path) -> None:
    async with core(declare, attach=False) as (api, _):
        b = await open_in_workspace(api, tmp_path)
        assert api.settings.get(ALWAYS, b.scope) == 2


@async_test
async def test_trust_activates_pending_values_and_publishes_setting_changed(tmp_path: Path) -> None:
    async with core(declare, attach=False) as (api, _):
        b = await open_in_workspace(api, tmp_path)
        assert b.workspace is not None
        api.workspaces.trust(b.workspace, True)
        assert api.workspaces.is_trusted(b.workspace)
        assert api.settings.get(TRUSTED, b.scope) == 2
        assert any(r.event.setting == TRUSTED for r in logged(api, SettingChanged))


@async_test
async def test_revoking_trust_deactivates_values(tmp_path: Path) -> None:
    async with core(declare, attach=False) as (api, _):
        b = await open_in_workspace(api, tmp_path)
        assert b.workspace is not None
        api.workspaces.trust(b.workspace, True)
        api.workspaces.trust(b.workspace, False)
        assert api.settings.get(TRUSTED, b.scope) == 1


@async_test
async def test_never_policy_ignored_even_when_trusted(tmp_path: Path) -> None:
    async with core(declare, attach=False) as (api, _):
        b = await open_in_workspace(api, tmp_path)
        assert b.workspace is not None
        api.workspaces.trust(b.workspace, True)
        r = api.settings.resolve(NEVER, b.scope)
        assert r.value == 1
        assert [i.value for i in r.ignored] == [2]


@async_test
async def test_code_only_never_taken_from_config(tmp_path: Path) -> None:
    async with core(declare, attach=False) as (api, _):
        b = await open_in_workspace(api, tmp_path)
        assert b.workspace is not None
        api.workspaces.trust(b.workspace, True)
        r = api.settings.resolve(CODE, b.scope)
        assert r.value == 1
        assert [i.value for i in r.ignored] == [2]


@async_test
async def test_code_only_settable_from_python() -> None:
    async with core(declare, attach=False) as (api, _):
        api.values.set(CODE, 3)
        assert api.settings.get(CODE, (USER, DEFAULT)) == 3


@async_test
async def test_untrusted_workspace_can_turn_an_extension_off(tmp_path: Path) -> None:
    async with core(declare, attach=False) as (api, _):
        b = await open_in_workspace(api, tmp_path, '"ext.enabled" = false\n')
        assert api.settings.get(enabled(api), b.scope) is False


@async_test
async def test_untrusted_workspace_cannot_turn_an_extension_on(tmp_path: Path) -> None:
    async with core(declare, attach=False) as (api, _):
        api.values.set(enabled(api), False)
        b = await open_in_workspace(api, tmp_path, '"ext.enabled" = true\n')
        r = api.settings.resolve(enabled(api), b.scope)
        assert r.value is False
        assert [i.value for i in r.ignored] == [True]


@async_test
async def test_extension_config_fields_follow_trusted_policy(tmp_path: Path) -> None:
    async with core(declare, attach=False) as (api, _):
        level = api.settings.find("ext.level")
        assert level is not None and level.workspace == "trusted"
        b = await open_in_workspace(api, tmp_path, '"ext.level" = 5\n')
        assert api.settings.get(level, b.scope) == 0


@async_test
async def test_trust_not_persisted_without_config_dir(tmp_path: Path) -> None:
    async with core(declare, attach=False) as (api, _):
        b = await open_in_workspace(api, tmp_path)
        assert b.workspace is not None
        api.workspaces.trust(b.workspace, True)
    async with core(declare, attach=False) as (api, _):
        b = await open_in_workspace(api, tmp_path)
        assert b.workspace is not None
        assert not api.workspaces.is_trusted(b.workspace)
        assert api.settings.get(TRUSTED, b.scope) == 1
