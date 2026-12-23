"""Workspace Trust (hosts/workspace.py): saved per (host, root) in the state
directory, covering everything beneath the root, never for a Host's root or
home."""

from __future__ import annotations

from pathlib import Path

import pytest

from kelpye.interfaces.commands import workspace_trust, workspace_untrust
from kelpye.interfaces.core_settings import WORKSPACE_MARKERS
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.hosts.workspace import TrustSource, Workspace
from kelpye.interfaces.runtime.events import WorkspaceTrustChanged
from kelpye.interfaces.runtime.plugin import UserApi
from tests.unit.interfaces.harness import async_test, core, file, isolate_home, logged, view

pytestmark = pytest.mark.security


def at(path: Path) -> Location:
    return Location.parse(path.as_uri())


def git_markers(api: UserApi) -> None:
    api.values.set(WORKSPACE_MARKERS, (".git",))


def nested(tmp_path: Path) -> tuple[Path, Path]:
    outer, inner = tmp_path / "outer", tmp_path / "outer" / "inner"
    (outer / ".git").mkdir(parents=True)
    (inner / ".git").mkdir(parents=True)
    return outer, inner


@async_test
async def test_trust_persists_across_cores_with_the_same_state_dir(tmp_path: Path) -> None:
    state, root = tmp_path / "state", at(tmp_path / "ws")
    async with core(attach=False, state_dir=state) as (api, _):
        record = await api.workspaces.trust(root, TrustSource.COMMAND)
        assert (record.root, record.source) == (root, TrustSource.COMMAND)
    async with core(attach=False, state_dir=state) as (api, _):
        assert api.workspaces.trust_of(root) == record
        assert await api.workspaces.untrust(root) is None
    async with core(attach=False, state_dir=state) as (api, _):
        assert api.workspaces.trust_of(root) is None


@async_test
async def test_without_a_state_dir_trust_is_kept_in_memory(tmp_path: Path) -> None:
    root = at(tmp_path / "ws")
    async with core(attach=False) as (api, _):
        await api.workspaces.trust(root, TrustSource.COMMAND)
        assert api.workspaces.is_trusted(Workspace(root))
    async with core(attach=False) as (api, _):
        assert api.workspaces.trust_of(root) is None
    assert list(tmp_path.iterdir()) == []


@async_test
async def test_trust_covers_everything_beneath_nested_workspaces_included(tmp_path: Path) -> None:
    outer, inner = nested(tmp_path)
    async with core(git_markers, attach=False) as (api, _):
        b = await api.buffers.open(file(tmp_path, "outer/inner/deep/a.txt"))
        assert b.containing_workspace == Workspace(at(inner))
        record = await api.workspaces.trust(at(outer), TrustSource.COMMAND)
        assert api.workspaces.trust_of(at(inner / "deep")) == record
        assert api.workspaces.is_trusted(b.containing_workspace)
        assert api.workspaces.trust_of(at(tmp_path)) is None
        own = await api.workspaces.trust(at(inner), TrustSource.PROMPT)
        assert api.workspaces.trust_of(at(inner / "deep")) == own  # the nearest saved root


@async_test
async def test_untrusting_a_nested_workspace_names_the_covering_ancestor(tmp_path: Path) -> None:
    outer, inner = nested(tmp_path)
    async with core(git_markers, attach=False) as (api, _):
        covering = await api.workspaces.trust(at(outer), TrustSource.COMMAND)
        await api.workspaces.trust(at(inner), TrustSource.COMMAND)
        assert await api.workspaces.untrust(at(inner)) == covering  # its own record goes; still covered
        assert await api.workspaces.untrust(at(inner)) == covering
        assert api.workspaces.trust_of(at(inner)) == covering
        assert await api.commands.run(workspace_untrust.with_args(root=str(inner))) == {
            "root": at(inner).uri(), "was_trusted": True, "trusted_through": at(outer).uri()}
        assert await api.commands.run(workspace_untrust.with_args(root=str(outer))) == {
            "root": at(outer).uri(), "was_trusted": True, "trusted_through": None}
        assert (await api.commands.run(workspace_untrust.with_args(root=str(outer))))["was_trusted"] is False


@async_test
async def test_a_hosts_root_and_home_are_never_trusted_or_found_by_markers(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = isolate_home(monkeypatch, tmp_path)
    (home / ".git").mkdir()  # dotfiles
    async with core(git_markers, attach=False) as (api, _):
        for root in (Location.parse("/"), at(home), at(tmp_path)):
            with pytest.raises(ValueError):
                await api.workspaces.trust(root, TrustSource.COMMAND)
            assert api.workspaces.trust_of(root) is None
        b = await api.buffers.open(file(home, "notes.txt"))
        assert b.containing_workspace is None
        assert await api.workspaces.discover(at(home / "notes.txt")) is None
        ws = await api.workspaces.open(at(home))  # only explicitly
        assert api.workspaces.workspace_of(at(home / "notes.txt")) == ws


@async_test
async def test_each_save_reads_the_file_again_keeping_another_cores_records(tmp_path: Path) -> None:
    state, a, b = tmp_path / "state", at(tmp_path / "a"), at(tmp_path / "b")
    async with core(attach=False, state_dir=state) as (one, _), core(attach=False, state_dir=state) as (two, _):
        await one.workspaces.trust(a, TrustSource.COMMAND)
        await two.workspaces.trust(b, TrustSource.COMMAND)
        assert two.workspaces.trust_of(a) is None  # not watched: read at start and on config-reload
    async with core(attach=False, state_dir=state) as (api, _):
        assert api.workspaces.trust_of(a) is not None and api.workspaces.trust_of(b) is not None


@async_test
async def test_trust_changes_publish_an_event(tmp_path: Path) -> None:
    outer, inner = nested(tmp_path)
    async with core(git_markers, attach=False) as (api, _):
        await api.workspaces.trust(at(outer), TrustSource.PROMPT)
        await api.workspaces.trust(at(inner), TrustSource.COMMAND)
        await api.workspaces.untrust(at(inner))  # still covered: no change
        await api.workspaces.untrust(at(outer))
        await api.core.bus.drain()
        events = [(r.event.root, r.event.trusted, r.event.source) for r in logged(api, WorkspaceTrustChanged)]
        assert events == [(at(outer), True, TrustSource.PROMPT), (at(inner), True, TrustSource.COMMAND),
                          (at(outer), False, None)]


@async_test
async def test_workspace_trust_defaults_to_this_buffers_workspace(tmp_path: Path) -> None:
    outer, _ = nested(tmp_path)
    async with core(git_markers) as (api, _):
        b = await api.buffers.open(file(tmp_path, "outer/a.txt"))
        view(api).show(b)
        assert await api.commands.run(workspace_trust, view=view(api)) == {
            "root": at(outer).uri(), "already_trusted": False, "covers_buffer": True}
        record = api.workspaces.trust_of(at(outer))
        assert record is not None and record.source is TrustSource.COMMAND
