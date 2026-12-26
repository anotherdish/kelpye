"""The package store (implementations/packages/store.py): what is kept, for
how long, and between cores."""

from __future__ import annotations

import fcntl
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from kelpye.implementations.packages.npm import LOCK, Plan, newer, read_plan
from kelpye.implementations.packages.store import FILE, PackageStore
from kelpye.interfaces.runtime.requirement import KEEP_UNWANTED

NOW = datetime(2026, 12, 1, tzinfo=UTC)
LATER = NOW + KEEP_UNWANTED + timedelta(hours=1)


def plan(version: str = "1.0.0", name: str = "tool") -> Plan:
    entry = {"version": version, "resolved": f"https://registry.npmjs.org/{name}/-/{name}-{version}.tgz",
             "integrity": "sha512-x", "bin": {"tool": "cli.js"}}
    return read_plan(name, {"lockfileVersion": 3, "packages": {"": {"dependencies": {name: version}},
                                                              f"node_modules/{name}": entry}})


def store(dir: Path) -> PackageStore:
    return PackageStore(dir, pytest.fail)


def install(s: PackageStore, p: Plan) -> Path:
    staged = s.staging / "work"
    staged.mkdir(parents=True)
    (staged / LOCK).write_text(json.dumps(p.lock))
    s.adopt(p, staged)
    return s.dir / "trees" / p.tree.digest


def test_an_approval_is_kept_until_it_is_installed(tmp_path: Path) -> None:
    store(tmp_path).approve(plan())
    s = store(tmp_path)
    assert s.approved("tool") == plan() and s.installed("tool") is None
    install(s, plan())
    assert s.approved("tool") is None and s.installed("tool") == plan()


@pytest.mark.security
def test_a_plan_altered_after_approval_is_not_approved(tmp_path: Path) -> None:
    s = store(tmp_path)
    s.approve(plan())
    path = tmp_path / "plans" / f"{plan().tree.digest}.json"
    path.write_text(path.read_text().replace("sha512-x", "sha512-y"))
    assert s.approved("tool") is None


BAD_DIGEST = json.dumps({"version": 1, "packages": {"tool": {
    "current": {"digest": "../../x", "version": "1", "bins": {}}, "approved": None, "denied": None, "wanted": None}}})


@pytest.mark.security
@pytest.mark.parametrize("content", ["{", '{"version": 9}', BAD_DIGEST])
def test_unreadable_records_approve_nothing(tmp_path: Path, content: str) -> None:
    (tmp_path / FILE).write_text(content)
    problems: list[str] = []
    s = PackageStore(tmp_path, problems.append)
    assert s.approved("tool") is None and s.installed("tool") is None and problems


def test_two_cores_keep_each_others_packages(tmp_path: Path) -> None:
    one, two = store(tmp_path), store(tmp_path)
    install(one, plan())
    install(two, plan(name="other"))
    install(two, plan())  # already there
    assert one.installed("tool") == plan() and one.installed("other") == plan(name="other")
    assert list(one.staging.iterdir()) == []


def test_an_unwanted_package_goes_after_a_while(tmp_path: Path) -> None:
    s = store(tmp_path)
    tree = install(s, plan())
    s.sweep(["tool"], NOW)
    s.sweep([], NOW + timedelta(days=1))  # e.g. a failed init.py
    assert tree.exists() and s.installed("tool") == plan()
    s.sweep([], LATER)
    assert not tree.exists() and s.installed("tool") is None


def test_wanting_a_package_again_starts_the_wait_over(tmp_path: Path) -> None:
    s = store(tmp_path)
    tree = install(s, plan())
    s.sweep(["tool"], NOW)
    s.sweep(["tool"], LATER)
    s.sweep([], LATER + timedelta(days=1))
    assert tree.exists()


def test_a_tree_in_use_is_removed_only_afterwards(tmp_path: Path) -> None:
    s = store(tmp_path)
    old = install(s, plan())
    (tmp_path / "leases").mkdir()
    with open(tmp_path / "leases" / plan().tree.digest, "w") as lease:
        fcntl.flock(lease, fcntl.LOCK_SH)
        new = install(s, plan("1.1.0"))
        s.sweep(["tool"], NOW)
        assert old.exists() and new.exists()
    s.sweep(["tool"], NOW)
    assert not old.exists() and new.exists()


@pytest.mark.parametrize(("a", "b"), [
    ("1.10.0", "1.9.0"), ("2.0.0", "1.99.99"), ("1.0.0", "1.0.0-rc.1"), ("1.0.0-rc.10", "1.0.0-rc.9"),
    ("1.0.0-alpha.beta", "1.0.0-alpha.1"), ("0.0.88", "0.0.87"),
])
def test_newer(a: str, b: str) -> None:
    assert newer(a, b) and not newer(b, a) and not newer(a, a)


def test_a_version_that_is_not_semver_is_never_newer() -> None:
    assert not newer("latest", "1.0.0") and not newer("1.0.0", "x")
