"""hosts/programs.py: the program kelpye runs for a command line is an
absolute path; in an untrusted Workspace ``PATH`` inside it is skipped, and
a program still resolving inside it is reported."""

from __future__ import annotations

from pathlib import PurePosixPath

import pytest

from kelpye.interfaces.hosts.programs import ResolvedProgram, resolve_program
from tests.unit.fakes.hosts import FakeHost, Link
from tests.unit.interfaces.harness import async_test

P = PurePosixPath
WS = P("/ws")
PATH = {"PATH": "/ws/bin:/usr/bin"}
BASE = {"/": None, "/ws": None, "/ws/bin": None, "/usr": None, "/usr/bin": None, "/opt": None, "/opt/agent": b"elf"}


@async_test
async def test_a_name_is_found_on_path_and_an_absolute_path_is_kept() -> None:
    host = FakeHost({**BASE, "/usr/bin/agent": b"elf", "/ws/agent": b"elf"})
    assert await resolve_program(host, ("agent", "--acp"), PATH, None) == ResolvedProgram(
        ("/usr/bin/agent", "--acp"), P("/usr/bin/agent"), False)
    assert await resolve_program(host, ("/opt/agent",), None, WS) == ResolvedProgram(
        ("/opt/agent",), P("/opt/agent"), False)
    # the user's own absolute choice (code-only settings) is never flagged, even inside
    assert await resolve_program(host, ("/ws/agent",), None, WS) == ResolvedProgram(
        ("/ws/agent",), P("/ws/agent"), False)


@async_test
async def test_a_missing_program_is_not_found() -> None:
    host = FakeHost(BASE)
    assert await resolve_program(host, ("nowhere",), PATH, None) is None
    assert await resolve_program(host, ("/opt/missing",), PATH, None) is None


@pytest.mark.security
@async_test
async def test_path_inside_an_untrusted_workspace_is_skipped_even_through_a_link() -> None:
    for extra in ({}, {"/usr/local": None, "/usr/local/bin": Link("/ws/bin")}):
        host = FakeHost({**BASE, **extra, "/ws/bin/agent": b"elf", "/usr/bin/agent": b"elf"})
        env = {"PATH": "/usr/local/bin:" + PATH["PATH"]}
        found = await resolve_program(host, ("agent",), env, WS)
        assert found is not None and found.argv == ("/usr/bin/agent",) and not found.inside
        trusted = await resolve_program(host, ("agent",), env, None)
        assert trusted is not None and trusted.real == P("/ws/bin/agent")


@pytest.mark.security
@async_test
async def test_a_program_linked_into_the_workspace_is_reported_inside() -> None:
    host = FakeHost({**BASE, "/ws/a": b"elf", "/usr/bin/agent": Link("/ws/a")})
    assert await resolve_program(host, ("agent",), PATH, WS) == ResolvedProgram(("/usr/bin/agent",), P("/ws/a"), True)


@pytest.mark.security
@async_test
async def test_a_workspace_opened_at_home_excludes_nothing_from_path() -> None:
    """Home can't be trusted, and what lies on PATH there (~/.local/bin) is
    the user's own install, not a repository's choice."""
    home = P("/home/u")
    host = FakeHost({**BASE, "/home": None, "/home/u": None, "/home/u/.local": None, "/home/u/.local/bin": None,
                     "/home/u/.local/bin/agent": b"elf"})  # FakeHost.home is /home/u
    found = await resolve_program(host, ("agent",), {"PATH": "/home/u/.local/bin:/usr/bin"}, home)
    assert found == ResolvedProgram(("/home/u/.local/bin/agent",), P("/home/u/.local/bin/agent"), False)
