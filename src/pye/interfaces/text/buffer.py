"""Buffers (CONTEXT.md)."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import AbstractContextManager
from typing import NewType, Protocol

from pye.interfaces.text.codec import CodecInfo
from pye.interfaces.hosts.host import FileStat
from pye.interfaces.hosts.location import Location
from pye.interfaces.config.scope import ScopePath
from pye.interfaces.hosts.workspace import Workspace
from pye.interfaces.text.text import Text, TextEdit

BufferId = NewType("BufferId", str)


class ReadOnlyError(Exception):
    pass


class Buffer(Protocol):
    @property
    def id(self) -> BufferId: ...

    @property
    def name(self) -> str:
        """Unique among open Buffers."""
        ...

    @property
    def location(self) -> Location | None:
        """None for Buffers not backed by a file."""
        ...

    @property
    def workspace(self) -> Workspace | None:
        """The open Workspace with the deepest root containing ``location``."""
        ...

    @property
    def scope(self) -> ScopePath:
        """``(buffer, [workspace], [host], USER, DEFAULT)``. HOST is present whenever ``location`` is set."""
        ...

    @property
    def text(self) -> Text:
        """An immutable snapshot of the current text, valid for as long as
        it's held: later edits don't change it. Background work (e.g. parsing)
        pairs it with ``version``.
        """
        ...

    @property
    def version(self) -> int:
        """Increases with every text change, including undo and redo. Never decreases."""
        ...

    def edits_since(self, version: int) -> Sequence[Sequence[TextEdit]] | None:
        """The batches applied after ``version``, in order, or None if they're
        no longer available. Used for incremental parsing.
        """
        ...

    @property
    def modified(self) -> bool:
        """True when the text differs from the last load or save.

        Undoing back to the saved state makes it False again.
        """
        ...

    @property
    def read_only(self) -> bool: ...

    @property
    def codec(self) -> CodecInfo | None: ...

    @property
    def disk_stat(self) -> FileStat | None:
        """The file's stat as of the last load or save, or None if the file
        didn't exist then. It is the ``expect`` precondition the next save
        passes to ``Host.write`` (None becomes ``"absent"``).
        """
        ...

    def apply(self, edits: Sequence[TextEdit]) -> None:
        """Apply one batch (see TextEdit) to the current Edit Group. If no
        group is open, the call forms its own group.

        Raises ReadOnlyError or ValueError and changes nothing. Every View
        showing this Buffer maps its Selections through the batch.
        """
        ...

    def group(self) -> AbstractContextManager[None]:
        """Open an Edit Group that belongs to the current asyncio task.

        Groups nested in the same task merge into the outermost one. When
        the outermost group exits, it's committed as one undo step and one
        ``BufferChanged`` is published, if anything changed. Applying from
        another task first commits the open group.

        ``Commands.run`` opens a group around each command automatically.
        """
        ...

    def undo(self) -> bool:
        """Commit any open group, then step back one undo step. The step
        isn't recorded as a new group.

        Publishes ``BufferChanged`` and restores the step's
        ``selections_before`` in the calling command's View. Returns False if
        there was nothing to undo.
        """
        ...

    def redo(self) -> bool:
        """Like ``undo``, but in the other direction."""
        ...


class Buffers(Protocol):
    """The registry of open Buffers."""

    def create(self, name: str, *, text: str = "", listed: bool = True) -> Buffer:
        """Create a Buffer with no Location. If the name is taken, a suffix
        like ``<2>`` is added.

        An unlisted Buffer is left out of ``all()``; use it for popup and
        panel content. The Buffer is owned by whoever's code created it and
        closes when that owner goes away (see ``Registrar``).
        """
        ...

    async def open(self, location: Location, *, force_large: bool = False) -> Buffer:
        """Return the open Buffer for ``location``, or load it through its
        Host. Concurrent calls for the same Location return the same Buffer.

        - A missing file gives an empty Buffer with ``disk_stat=None``.
        - Raises IsADirectoryError for a directory.
        - A file larger than ``files.max_size`` raises FileTooLarge unless
          ``force_large`` is set.
        - Undecodable content opens read-only.
        - Workspace discovery and Activation Rules run before ``open`` returns.
        """
        ...

    async def save(self, buffer: Buffer, *, to: Location | None = None, force: bool = False) -> None:
        """Save the Buffer:

        1. Run the save transforms in ``order``. Each one sees the edits of
           the earlier ones, and their edits form one undo step.
        2. Encode with ``buffer.codec`` (UTF-8 + LF for a new file).
        3. Write with ``expect=buffer.disk_stat`` (``"absent"`` if None), or
           with no check if ``force`` is set.

        ``to`` saves under a new Location ("write file"). The Buffer moves
        there and Activation Rules run again.

        Raises WriteConflict, or ValueError if there is no Location. If
        writing fails, the transform edits stay as their own undo step.
        """
        ...

    async def revert(self, buffer: Buffer) -> None:
        """Reload from disk as one undoable step. The change is applied as a
        line diff so Selections outside changed lines stay put.
        """
        ...

    def get(self, id: BufferId) -> Buffer | None: ...

    def find(self, location: Location) -> Buffer | None: ...

    def all(self) -> Sequence[Buffer]:
        """Listed Buffers, most recently shown first."""
        ...

    def close(self, buffer: Buffer) -> None:
        """Close the Buffer, even if it has unsaved changes; asking first is
        the calling command's job.

        Every View showing it switches to the most recently shown other
        Buffer, or to a new ``*scratch*`` Buffer if there is none.
        """
        ...
