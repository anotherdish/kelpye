"""hosts/programs.py: the program kelpye runs for a command line is an
absolute path, and never one inside an untrusted Workspace."""

from __future__ import annotations

import pytest

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.hosts.programs import ProgramRefusal, ProgramRefused, resolve_program
from tests.unit.fakes.hosts import FakeHost, Link
from tests.unit.interfaces.harness import async_test

WS = Location.parse("/ws")
PATH = {"PATH": "/ws/bin:/usr/bin"}
BASE = {"/": None, "/ws": None, "/ws/bin": None, "/usr": None, "/usr/bin": None, "/opt": None, "/opt/agent": b"elf"}


def refused(result: object, reason: ProgramRefusal) -> None:
    assert isinstance(result, ProgramRefused) and result.reason is reason, result


@async_test
async def test_a_name_is_found_on_path_and_an_absolute_path_is_kept() -> None:
    host = FakeHost({**BASE, "/usr/bin/agent": b"elf"})
    assert await resolve_program(host, ("agent", "--acp"), PATH, WS, False) == ("/usr/bin/agent", "--acp")
    assert await resolve_program(host, ("/opt/agent",), None, WS, False) == ("/opt/agent",)


@async_test
async def test_a_missing_program_is_not_found() -> None:
    host = FakeHost(BASE)
    refused(await resolve_program(host, ("nowhere",), PATH, WS, True), ProgramRefusal.NOT_FOUND)
    refused(await resolve_program(host, ("/opt/missing",), PATH, WS, True), ProgramRefusal.NOT_FOUND)


@pytest.mark.security
@async_test
async def test_a_program_inside_an_untrusted_workspace_is_refused_even_through_a_link() -> None:
    for tree in ({"/ws/bin/agent": b"elf", "/usr/bin/agent": b"elf"}, {"/ws/a": b"elf", "/usr/bin/agent": Link("/ws/a")}):
        host = FakeHost({**BASE, **tree})
        refused(await resolve_program(host, ("agent",), PATH, WS, False), ProgramRefusal.INSIDE_WORKSPACE)
        assert await resolve_program(host, ("agent",), PATH, WS, True)  # trusted: allowed
