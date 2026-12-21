"""lsp/interfaces/policy.py: which program runs for a server, and the crash
backoff. ``PATH`` inside an untrusted Workspace is skipped, and a program
still resolving inside it is reported for the trust prompt to warn about.
"""

from __future__ import annotations

from pathlib import PurePosixPath

import pytest

from kelpye.interfaces.hosts.programs import ResolvedProgram
from kelpye_core_plugins.lsp.interfaces import ServerSpec
from kelpye_core_plugins.lsp.interfaces.client import NotStarted, NotStartedReason
from kelpye_core_plugins.lsp.interfaces.policy import RestartPolicy, resolve_command
from tests.unit.fakes.hosts import FakeHost, Link
from tests.unit.interfaces.harness import async_test

P = PurePosixPath
WS = P("/ws")
PATH = {"PATH": "/ws/node_modules/.bin:/usr/bin"}
BASE = {"/": None, "/ws": None, "/ws/node_modules": None, "/ws/node_modules/.bin": None, "/usr": None,
        "/usr/bin": None, "/opt": None, "/opt/srv": b"elf", "/ws/srv": b"elf"}


def spec(*argv: str, env: dict[str, str] | None = None) -> ServerSpec:
    return ServerSpec(argv, env=PATH if env is None else env)


def refused(result: object, reason: NotStartedReason) -> None:
    assert isinstance(result, NotStarted) and result.reason is reason and result.server == "s", result


@async_test
async def test_an_absolute_spec_path_is_used_as_is_and_never_flagged() -> None:
    host = FakeHost(BASE)
    for untrusted in (WS, None):
        assert await resolve_command(host, "s", spec("/opt/srv", "--stdio"), untrusted) == ResolvedProgram(
            ("/opt/srv", "--stdio"), P("/opt/srv"), False)
    assert await resolve_command(host, "s", spec("/ws/srv"), WS) == ResolvedProgram(("/ws/srv",), P("/ws/srv"), False)


@pytest.mark.security
@async_test
async def test_path_inside_an_untrusted_workspace_is_skipped() -> None:
    host = FakeHost({**BASE, "/ws/node_modules/.bin/srv": b"elf", "/usr/bin/srv": b"elf"})
    found = await resolve_command(host, "s", spec("srv", "--stdio"), WS)
    assert found == ResolvedProgram(("/usr/bin/srv", "--stdio"), P("/usr/bin/srv"), False)
    trusted = await resolve_command(host, "s", spec("srv"), None)
    assert isinstance(trusted, ResolvedProgram) and trusted.argv == ("/ws/node_modules/.bin/srv",)


@pytest.mark.security
@pytest.mark.parametrize("tree", [
    {"/usr/local": None, "/usr/local/bin": Link("../../ws/node_modules/.bin"),  # a directory on PATH is
     "/ws/node_modules/.bin/srv": b"elf"},
    {"/home": None, "/home/u": None, "/home/u/proj": Link("/ws"), "/usr/local": None,
     "/usr/local/bin": Link("/home/u/proj/node_modules/.bin"), "/ws/node_modules/.bin/srv": b"elf"},
], ids=["path-dir", "via-other-link"])
@async_test
async def test_a_path_entry_linked_into_the_workspace_is_skipped(tree: dict[str, bytes | None | Link]) -> None:
    host = FakeHost({**BASE, **tree})
    refused(await resolve_command(host, "s", spec("srv", env={"PATH": "/usr/local/bin"}), WS),
            NotStartedReason.NOT_FOUND)


@pytest.mark.security
@async_test
async def test_a_program_linked_into_the_workspace_is_reported_inside() -> None:
    host = FakeHost({**BASE, "/usr/bin/srv": Link("/ws/srv")})
    found = await resolve_command(host, "s", spec("srv"), WS)
    assert found == ResolvedProgram(("/usr/bin/srv",), P("/ws/srv"), True)
    via_link = await resolve_command(host, "s", spec("srv"), P("/home/u/proj"))
    assert isinstance(via_link, ResolvedProgram) and not via_link.inside


@async_test
async def test_not_found_reason() -> None:
    host = FakeHost(BASE)
    refused(await resolve_command(host, "s", spec("nowhere"), None), NotStartedReason.NOT_FOUND)
    refused(await resolve_command(host, "s", spec("/opt/missing"), None), NotStartedReason.NOT_FOUND)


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
