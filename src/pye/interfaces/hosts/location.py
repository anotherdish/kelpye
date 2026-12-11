"""Hosts and Locations as typed values (ADR 0004).

These are shared value types, so their behaviour is implemented in this
module. Its contract tests define that behaviour.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import NewType

HostId = NewType("HostId", str)
"""``"local"`` names the local Host. Other ids are names of configured Hosts.

Valid ids match ``[A-Za-z0-9][A-Za-z0-9._-]*``. That pattern is a security
boundary: an id can never start with ``-`` (ssh option injection) and never
contains ``:``, ``/`` or whitespace.
"""

LOCAL = HostId("local")


def host_id(value: str) -> HostId:
    """Check the pattern and return the value as a HostId. Raises ValueError otherwise."""
    raise NotImplementedError


@dataclass(frozen=True, slots=True)
class Location:
    """An absolute path on a specific Host.

    Checked when constructed (ValueError otherwise): ``host`` is a valid
    HostId, and ``path`` is absolute, normalized (no ``.`` or ``..`` parts,
    no duplicate ``/``) and contains no NUL.
    """

    host: HostId
    path: PurePosixPath

    @classmethod
    def parse(cls, text: str) -> Location:
        """Accepts ``/p`` and ``file:///p`` (local), and ``<host>:/p`` and
        ``ssh://<host>/p`` (remote).

        URI forms are percent-decoded; ``<host>:/p`` is taken literally. ``~``
        isn't expanded, since that's the find-file command's job. Raises
        ValueError otherwise.
        """
        raise NotImplementedError

    def uri(self) -> str:
        """``file:///p`` for local and ``ssh://<host>/p`` for remote, with the
        path percent-encoded as RFC 3986 requires.

        ``Location.parse(loc.uri()) == loc`` always holds.
        """
        raise NotImplementedError

    def is_within(self, root: Location) -> bool:
        """True if on the same Host and ``root.path`` is this path or one of
        its parents. Path components are compared, not string prefixes.
        """
        raise NotImplementedError

    def child(self, name: str) -> Location:
        """Raises ValueError if ``name`` is empty, ``.`` or ``..``, or contains ``/`` or NUL."""
        raise NotImplementedError
