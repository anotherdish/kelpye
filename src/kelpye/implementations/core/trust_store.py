"""The saved Workspace records behind ``Workspaces`` (hosts/workspace.py):
``workspaces.json`` in the state directory, one record per ``(host, root)``
holding its trust, whether it is a favorite and when it was last visited.

The file is read whole (``load``) and never watched; ``state_file.py`` says
how it is locked, replaced and kept private.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from kelpye.implementations.state_file import StateFile
from kelpye.interfaces.hosts.location import Location, host_id
from kelpye.interfaces.hosts.workspace import TrustRecord, TrustSource, WorkspaceRecord

FILE = "workspaces.json"
VERSION = 1


type Records = dict[Location, WorkspaceRecord]


class TrustStore:
    """The records, saved in ``dir`` or, with None, kept in memory only."""

    def __init__(self, dir: Path | None, report: Callable[[str], None]) -> None:
        self.dir = dir
        self.records: Records = {}
        self._file = None if dir is None else StateFile[Records](
            dir / FILE, decode=lambda raw: _decode(raw, report), encode=_encode, empty=dict,
            consequence="no Workspace is trusted", report=report)

    def read(self) -> Records:
        """The file's records now; none when it is missing or unreadable."""
        return dict(self.records) if self._file is None else self._file.read()

    def load(self) -> None:
        self.records = self.read()

    def update(self, root: Location, change: Callable[[WorkspaceRecord], WorkspaceRecord]) -> WorkspaceRecord:
        """Apply ``change`` to ``root``'s record, in the file (read again
        under the lock) and in ``records``. Raises OSError when it can't be
        saved, changing nothing."""
        record = change(self.records.get(root, WorkspaceRecord()))

        def apply(current: Records) -> Records:
            _put(current, root, change(current.get(root, WorkspaceRecord())))
            return current

        if self._file is not None:
            self._file.update(apply)
        _put(self.records, root, record)
        return record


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

