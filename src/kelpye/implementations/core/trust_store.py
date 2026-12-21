"""The saved Workspace records behind ``Workspaces`` (hosts/workspace.py):
``workspaces.json`` in the state directory, one record per ``(host, root)``
holding its trust, whether it is a favorite and when it was last visited.

The file is read whole (``load``) and never watched. Each ``update`` takes
an ``flock`` on ``workspaces.json.lock``, reads the file again, changes one
record and replaces the file atomically, so concurrent cores keep each
other's records. The directory is made 0700 and the file 0600; the file and
its lock are never opened through a symlink. A file that can't be read or
parsed counts as holding no records: the problem is reported, not raised,
and the next ``update`` moves it aside to ``workspaces.json.unreadable``.
"""

from __future__ import annotations

import fcntl
import json
import os
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from kelpye.interfaces.hosts.location import Location, host_id
from kelpye.interfaces.hosts.workspace import TrustRecord, TrustSource

FILE = "workspaces.json"
VERSION = 1
MAX_BYTES = 4 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class WorkspaceRecord:
    """What is saved for one root; ``trust.root`` is that root."""

    trust: TrustRecord | None = None
    favorite: bool = False
    last_visited: datetime | None = None

    @property
    def empty(self) -> bool:
        return self.trust is None and not self.favorite and self.last_visited is None


type Records = dict[Location, WorkspaceRecord]


class TrustStore:
    """The records, saved in ``dir`` or, with None, kept in memory only."""

    def __init__(self, dir: Path | None, report: Callable[[str], None]) -> None:
        self.dir = dir
        self.records: Records = {}
        self._report = report

    def read(self) -> Records:
        """The file's records now; none when it is missing or unreadable."""
        return self._read()[0]

    def load(self) -> None:
        self.records = self.read()

    def _read(self) -> tuple[Records, bool]:
        """The records, and False when a file is there but unreadable."""
        if self.dir is None:
            return dict(self.records), True
        path = self.dir / FILE
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except FileNotFoundError:
            return {}, True
        except OSError as e:  # ELOOP for a symlink
            self._report(f"couldn't read {path}, so no Workspace is trusted: {e.strerror or e}")
            return {}, False
        try:
            with os.fdopen(fd, "rb") as f:
                data = f.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError(f"it is over {MAX_BYTES} bytes")
            return _decode(json.loads(data), self._report), True
        except (OSError, ValueError, TypeError, KeyError) as e:  # JSONDecodeError and UnicodeDecodeError included
            self._report(f"ignored the unreadable {path}, so no Workspace is trusted: {e}")
            return {}, False

    def update(self, root: Location, change: Callable[[WorkspaceRecord], WorkspaceRecord]) -> WorkspaceRecord:
        """Apply ``change`` to ``root``'s record, in the file (read again
        under the lock) and in ``records``. Raises OSError when it can't be
        saved, changing nothing."""
        record = change(self.records.get(root, WorkspaceRecord()))
        if self.dir is not None:
            self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            lock = os.open(self.dir / (FILE + ".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX)
                current, readable = self._read()
                if not readable:  # kept for the user to look at, never followed
                    os.replace(self.dir / FILE, self.dir / (FILE + ".unreadable"))
                    self._report(f"moved the unreadable {self.dir / FILE} aside to {FILE}.unreadable")
                _put(current, root, change(current.get(root, WorkspaceRecord())))
                self._write(current)
            finally:
                os.close(lock)  # releases the flock
        _put(self.records, root, record)
        return record

    def _write(self, records: Records) -> None:
        assert self.dir is not None
        temp = self.dir / f".{FILE}.{secrets.token_hex(6)}.tmp"
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                os.fchmod(fd, 0o600)
                json.dump(_encode(records), f, indent=1, ensure_ascii=False)
                f.flush()
                os.fsync(fd)
            os.replace(temp, self.dir / FILE)  # a symlink there is replaced, never followed
        except BaseException:
            temp.unlink(missing_ok=True)
            raise


def _put(records: Records, root: Location, record: WorkspaceRecord) -> None:
    if record.empty:
        records.pop(root, None)
    else:
        records[root] = record


def _encode(records: Records) -> dict[str, Any]:
    out = []
    for root, r in sorted(records.items(), key=lambda kv: (kv[0].host, str(kv[0].path))):
        trust = None if r.trust is None else {"since": r.trust.since.isoformat(), "source": r.trust.source.value}
        out.append({"host": root.host, "root": str(root.path), "trust": trust, "favorite": r.favorite,
                    "last_visited": None if r.last_visited is None else r.last_visited.isoformat()})
    return {"version": VERSION, "workspaces": out}


def _decode(raw: object, report: Callable[[str], None]) -> Records:
    """Records from the file's JSON. A malformed file raises; a malformed
    record is skipped and reported."""
    if not isinstance(raw, Mapping) or raw.get("version") != VERSION or not isinstance(raw.get("workspaces"), list):
        raise ValueError(f"it isn't a version {VERSION} workspaces file")
    records: Records = {}
    for i, entry in enumerate(raw["workspaces"]):
        try:
            root = Location(host_id(entry["host"]), PurePosixPath(entry["root"]))
            trust = entry.get("trust")
            visited = entry.get("last_visited")
            favorite = entry.get("favorite", False)
            if not isinstance(favorite, bool):
                raise TypeError("favorite isn't true or false")
            records[root] = WorkspaceRecord(
                trust=None if trust is None else TrustRecord(
                    root, datetime.fromisoformat(trust["since"]), TrustSource(trust["source"])),
                favorite=favorite,
                last_visited=None if visited is None else datetime.fromisoformat(visited),
            )
        except (TypeError, ValueError, KeyError, AttributeError) as e:
            report(f"skipped the malformed workspace record {i}: {e!r:.200}")
    return records

