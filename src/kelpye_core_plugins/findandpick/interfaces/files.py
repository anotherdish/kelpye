"""``FileIndex``: what files a directory holds, for completing paths as they
are typed. Ignored files are left out and hidden ones kept."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from kelpye.interfaces.hosts.location import Location


@dataclass(frozen=True, slots=True)
class FileListing:
    """Paths relative to ``root``, the shallowest first; a directory's ends
    with ``/``. Names holding control or bidirectional characters or ``"``
    are left out. ``complete`` is False when there may be more files."""

    root: Location
    paths: tuple[str, ...]
    complete: bool


class FileIndex(ABC):
    """A Service at GLOBAL."""

    @abstractmethod
    async def files(self, root: Location) -> FileListing:
        """The files under ``root``, from a recent listing when there is one
        (an old one is refreshed for the next call). Waits briefly for a
        first listing, then answers with what it has. Raises ValueError for
        a root too broad to list (``too_broad``)."""


__all__ = ["FileIndex", "FileListing"]
