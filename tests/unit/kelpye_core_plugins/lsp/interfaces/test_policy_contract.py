"""lsp/interfaces/policy.py: which program runs for a server, and the crash
backoff. A repository must never choose the program kelpye runs for it
unless its Workspace is trusted.
"""

from __future__ import annotations

from pathlib import PurePosixPath

import pytest

from kelpye.interfaces.hosts.location import Location
from kelpye_core_plugins.lsp.interfaces import ServerSpec
from kelpye_core_plugins.lsp.interfaces.client import NotStarted, NotStartedReason
from kelpye_core_plugins.lsp.interfaces.policy import RestartPolicy, resolve_command
from tests.unit.fakes.hosts import FakeHost, Link
from tests.unit.interfaces.harness import async_test

P = PurePosixPath
WS = Location.parse("/ws")
PATH = {"PATH": "/ws/node_modules/.bin:/usr/bin"}
BASE = {"/": None, "/ws": None, "/ws/node_modules": None, "/ws/node_modules/.bin": None, "/usr": None,
        "/usr/bin": None, "/opt": None, "/opt/srv": b"elf", "/ws/srv": b"elf"}


def spec(*argv: str, env: dict[str, str] | None = None) -> ServerSpec:
    return ServerSpec(argv, env=PATH if env is None else env)


def refused(result: object, reason: NotStartedReason) -> None:
    assert isinstance(result, NotStarted) and result.reason is reason and result.server == "s", result


@async_test
async def test_absolute_spec_path_used_as_is() -> None:
    host = FakeHost(BASE)
    for trusted in (False, True):
        assert await resolve_command(host, "s", spec("/opt/srv", "--stdio"), WS, trusted) == ("/opt/srv", "--stdio")
    assert await resolve_command(host, "s", spec("/opt/srv"), None, False) == ("/opt/srv",)


@async_test
async def test_program_name_resolved_on_path_to_absolute() -> None:
    host = FakeHost({**BASE, "/usr/bin/srv": b"elf"})
    assert await resolve_command(host, "s", spec("srv", "--stdio"), WS, False) == ("/usr/bin/srv", "--stdio")


@pytest.mark.security
@async_test
async def test_which_result_inside_workspace_refused_when_untrusted() -> None:
    host = FakeHost({**BASE, "/ws/node_modules/.bin/srv": b"elf", "/usr/bin/srv": b"elf"})
    refused(await resolve_command(host, "s", spec("srv"), WS, False), NotStartedReason.INSIDE_WORKSPACE)
    refused(await resolve_command(host, "s", spec("/ws/srv"), WS, False), NotStartedReason.INSIDE_WORKSPACE)


@async_test
async def test_inside_workspace_allowed_when_trusted() -> None:
    host = FakeHost({**BASE, "/ws/node_modules/.bin/srv": b"elf", "/usr/bin/srv": b"elf"})
    assert await resolve_command(host, "s", spec("srv", "-x"), WS, True) == ("/ws/node_modules/.bin/srv", "-x")
    assert await resolve_command(host, "s", spec("/ws/srv"), WS, True) == ("/ws/srv",)


@pytest.mark.security
@pytest.mark.parametrize("tree", [
    {"/usr/bin/srv": Link("/ws/srv")},  # the program is a link into the Workspace
    {"/usr/local": None, "/usr/local/bin": Link("../../ws/node_modules/.bin"),  # a directory on PATH is
     "/ws/node_modules/.bin/srv": b"elf"},
    {"/home": None, "/home/u": None, "/home/u/proj": Link("/ws"), "/usr/bin/srv": Link("/home/u/proj/srv")},
], ids=["program", "path-dir", "via-other-link"])
@async_test
async def test_symlink_into_workspace_refused_when_untrusted(tree: dict[str, bytes | None | Link]) -> None:
    host = FakeHost({**BASE, **tree})
    path = {"PATH": "/usr/local/bin:/usr/bin"}
    refused(await resolve_command(host, "s", spec("srv", env=path), WS, False), NotStartedReason.INSIDE_WORKSPACE)


@pytest.mark.security
@async_test
async def test_workspace_reached_through_a_symlink_is_compared_by_real_path() -> None:
    host = FakeHost({**BASE, "/home": None, "/home/u": None, "/home/u/proj": Link("/ws"), "/usr/bin/srv": b"x"})
    via_link = Location.parse("/home/u/proj")
    refused(await resolve_command(host, "s", spec("/ws/srv"), via_link, False), NotStartedReason.INSIDE_WORKSPACE)
    refused(await resolve_command(host, "s", spec("/home/u/proj/srv"), WS, False), NotStartedReason.INSIDE_WORKSPACE)


@async_test
async def test_not_found_reason() -> None:
    host = FakeHost(BASE)
    refused(await resolve_command(host, "s", spec("nowhere"), WS, True), NotStartedReason.NOT_FOUND)
    refused(await resolve_command(host, "s", spec("/opt/missing"), WS, True), NotStartedReason.NOT_FOUND)


def test_restart_policy_window_and_delays() -> None:
    policy = RestartPolicy()
    assert (RestartPolicy.LIMIT, RestartPolicy.WINDOW, RestartPolicy.DELAYS) == (3, 180.0, (0.5, 2.0, 8.0))
    assert [policy.crashed(t) for t in (0.0, 10.0, 20.0)] == [0.5, 2.0, 8.0]
    assert policy.crashed(30.0) is None  # a fourth within 180 s
    assert policy.crashed(31.0) is None

    policy = RestartPolicy()
    assert policy.crashed(0.0) == 0.5
    assert policy.crashed(100.0) == 2.0
    assert policy.crashed(181.0) == 2.0  # the one at 0 left the window
    assert policy.crashed(200.0) == 8.0
    assert policy.crashed(250.0) is None

    policy.reset()
    assert policy.crashed(251.0) == 0.5
