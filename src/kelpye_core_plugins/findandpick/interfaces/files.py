"""``FileIndex``: what files a directory holds: listed whole, for completing
paths as they are typed (hidden files kept), or streamed with directories,
for browsing. Ignored files are left out."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from pathlib import PurePosixPath

from kelpye.interfaces.hosts.location import Location
from kelpye_core_plugins.findandpick.interfaces import FindContext


@dataclass(frozen=True, slots=True)
class FileListing:
    """Paths relative to ``root``, the shallowest first; a directory's ends
    with ``/``. Names holding control or bidirectional characters or ``"``
    are left out. ``complete`` is False when there may be more files."""

    root: Location
    paths: tuple[str, ...]
    complete: bool


@dataclass(frozen=True, slots=True)
class Found:
    """``label`` is ``path`` relative to the root as shown, a directory's
    ending with ``/``; ``path`` is None when its name isn't text."""

    label: str
    path: PurePosixPath | None
    directory: bool


class FileIndex(ABC):
    """A Service at GLOBAL."""

    @abstractmethod
    async def files(self, root: Location) -> FileListing:
        """The files under ``root``, from a recent listing when there is one
        (an old one is refreshed for the next call). Waits briefly for a
        first listing, then answers with what it has. Raises ValueError for
        a root too broad to list (``too_broad``)."""

    @abstractmethod
    def browse(self, ctx: FindContext) -> AsyncGenerator[Found]:
        """What is directly in ``ctx.root``, then every file beneath it, each
        after the directories newly met on its way, under ``ctx.options``.
        Only what is directly in a root ``too_broad`` to search."""


__all__ = ["FileIndex", "FileListing", "Found"]
