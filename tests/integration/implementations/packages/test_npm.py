"""What ``implementations/packages/npm.py`` relies on of the real npm and
registry. Uses the network, so it runs only with ``KELPYE_TEST_NPM=1``."""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from kelpye.implementations.packages.npm import Npm, NpmFailed

pytestmark = pytest.mark.skipif(os.environ.get("KELPYE_TEST_NPM") != "1", reason="needs KELPYE_TEST_NPM=1")
NAME = "semver"  # small, with a command and a long history


def npm(tmp_path: Path) -> Npm:
    return Npm(tmp_path / "staging", tmp_path / "cache")


def test_a_plan_installs_exactly_what_it_names(tmp_path: Path) -> None:
    async def body() -> None:
        plan = await npm(tmp_path).resolve(NAME)
        assert list((tmp_path / "staging").iterdir()) == []
        work = await npm(tmp_path).install(plan)
        assert (work / "node_modules" / NAME / plan.bins["semver"]).is_file()

    asyncio.run(body())


def test_before_gives_the_version_of_that_day(tmp_path: Path) -> None:
    plan = asyncio.run(npm(tmp_path).resolve(NAME, datetime(2023, 7, 8, tzinfo=UTC)))
    assert plan.tree.version == "7.5.4"


@pytest.mark.security
def test_npm_refuses_contents_that_do_not_match_the_lockfile(tmp_path: Path) -> None:
    async def body() -> None:
        plan = await npm(tmp_path).resolve(NAME)
        entry = plan.lock["packages"][f"node_modules/{NAME}"]
        entry["integrity"] = "sha512-" + "A" * 86 + "=="
        with pytest.raises(NpmFailed, match="EINTEGRITY"):
            await npm(tmp_path).install(plan)

    asyncio.run(body())


def test_an_unknown_package_fails_in_words(tmp_path: Path) -> None:
    with pytest.raises(NpmFailed, match="404"):
        asyncio.run(npm(tmp_path).resolve("@kelpye-nope/does-not-exist-xyz"))
