"""The trust store's file (implementations/core/trust_store.py): private,
never followed through a symlink, replaced atomically, and read as empty
when it can't be parsed."""

from __future__ import annotations

import json
import os
import stat
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from kelpye.implementations.core.trust_store import FILE, TrustStore
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.hosts.workspace import TrustRecord, TrustSource, WorkspaceRecord

pytestmark = pytest.mark.security

ROOT = Location.parse("/ws")
SINCE = datetime(2026, 12, 1, tzinfo=UTC)


def trusted(root: Location = ROOT) -> WorkspaceRecord:
    return WorkspaceRecord(trust=TrustRecord(root, SINCE, TrustSource.COMMAND))


def store(dir: Path | None) -> tuple[TrustStore, list[str]]:
    problems: list[str] = []
    return TrustStore(dir, problems.append), problems


def test_the_directory_is_private_and_the_file_owner_only(tmp_path: Path) -> None:
    state = tmp_path / "state"
    s, _ = store(state)
    s.update(ROOT, lambda r: trusted())
    assert stat.S_IMODE(state.stat().st_mode) == 0o700
    assert stat.S_IMODE((state / FILE).stat().st_mode) == 0o600
    assert stat.S_IMODE((state / (FILE + ".lock")).stat().st_mode) == 0o600


def test_records_round_trip_every_field(tmp_path: Path) -> None:
    s, problems = store(tmp_path)
    remote = Location.parse("box:/srv/app")
    s.update(ROOT, lambda r: replace(trusted(), favorite=True, last_visited=SINCE))
    s.update(remote, lambda r: WorkspaceRecord(favorite=True))
    again, _ = store(tmp_path)
    again.load()
    assert again.records == s.records and len(again.records) == 2 and problems == []


def test_a_record_left_empty_is_removed(tmp_path: Path) -> None:
    s, _ = store(tmp_path)
    s.update(ROOT, lambda r: trusted())
    s.update(ROOT, lambda r: replace(r, trust=None))
    assert s.records == {} and json.loads((tmp_path / FILE).read_text())["workspaces"] == []


def test_a_symlinked_file_is_never_followed(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere.json"
    target.write_text(json.dumps({"version": 1, "workspaces": [
        {"host": "local", "root": "/", "trust": {"since": SINCE.isoformat(), "source": "file"}}]}))
    state = tmp_path / "state"
    state.mkdir()
    (state / FILE).symlink_to(target)
    s, problems = store(state)
    s.load()
    assert s.records == {} and problems  # nothing trusted, and said why
    before = target.read_text()
    s.update(ROOT, lambda r: trusted())
    assert target.read_text() == before and not (state / FILE).is_symlink()


@pytest.mark.parametrize("content", [b"{not json", b'{"version": 99, "workspaces": []}', b"\xff\xfe", b"[]"])
def test_a_corrupt_file_means_nothing_trusted(tmp_path: Path, content: bytes) -> None:
    (tmp_path / FILE).write_bytes(content)
    s, problems = store(tmp_path)
    s.load()
    assert s.records == {} and len(problems) == 1
    s.update(ROOT, lambda r: trusted())  # the unreadable file is kept aside, not lost
    assert (tmp_path / (FILE + ".unreadable")).read_bytes() == content


def test_a_malformed_record_is_skipped(tmp_path: Path) -> None:
    good = {"host": "local", "root": "/ok", "trust": {"since": SINCE.isoformat(), "source": "prompt"}}
    bad = [{"host": "local", "root": "relative"}, {"host": "local", "root": "/x", "trust": {"source": "nope"}},
           {"host": "local", "root": "/y", "favorite": "yes"}, "junk"]
    (tmp_path / FILE).write_text(json.dumps({"version": 1, "workspaces": [good, *bad]}))
    s, problems = store(tmp_path)
    s.load()
    assert list(s.records) == [Location.parse("/ok")] and len(problems) == len(bad)


def test_the_file_is_replaced_atomically(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s, _ = store(tmp_path)
    s.update(ROOT, lambda r: trusted())
    before = (tmp_path / FILE).read_bytes()
    replaced: list[tuple[str, str]] = []
    real = os.replace

    def failing(src: str, dst: str) -> None:
        replaced.append((str(src), str(dst)))
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", failing)
    with pytest.raises(OSError):
        s.update(Location.parse("/other"), lambda r: trusted(Location.parse("/other")))
    monkeypatch.setattr(os, "replace", real)
    assert (tmp_path / FILE).read_bytes() == before  # untouched by the failed write
    assert [Path(dst).name for _, dst in replaced] == [FILE] and Location.parse("/other") not in s.records
    assert sorted(p.name for p in tmp_path.iterdir()) == [FILE, FILE + ".lock"]  # no temp file left


def test_each_update_reads_the_file_again(tmp_path: Path) -> None:
    one, _ = store(tmp_path)
    two, _ = store(tmp_path)
    one.update(ROOT, lambda r: trusted())
    other = Location.parse("/other")
    two.update(other, lambda r: trusted(other))
    third, _ = store(tmp_path)
    third.load()
    assert set(third.records) == {ROOT, other}


def test_without_a_directory_records_stay_in_memory(tmp_path: Path) -> None:
    s, problems = store(None)
    s.update(ROOT, lambda r: trusted())
    s.load()
    assert s.records == {ROOT: trusted()} and problems == []
