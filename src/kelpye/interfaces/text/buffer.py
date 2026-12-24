"""Buffers (CONTEXT.md)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import TYPE_CHECKING, NewType, Protocol

from kelpye.interfaces.text.buffer_type import TEXT, BufferType
from kelpye.interfaces.text.codec import CodecInfo
from kelpye.interfaces.hosts.host import ChangeKind, FileStat
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.config.scope import BufferScope, ScopePath
from kelpye.interfaces.hosts.workspace import Workspace, WorkspaceBinding
from kelpye.interfaces.text.text import Position, Text, TextEdit

if TYPE_CHECKING:
    from kelpye._native import SharedText
    from kelpye.interfaces.ui.view import View

BufferId = NewType("BufferId", str)


class ReadOnlyError(Exception):
    """An edit to a read-only Buffer was refused. A Command that lets it
    escape fails with the message ``"{buffer} is read-only"``, followed by
    ``" (written by {owner})"`` when the Buffer has an owner, so the user
    can see where the Buffer's content comes from.
    """

    def __init__(self, buffer: str, owner: str | None) -> None:
        by = f" (written by {owner})" if owner else ""
        super().__init__(f"{buffer} is read-only{by}")
        self.buffer = buffer
        self.owner = owner


@dataclass(frozen=True, slots=True)
class DiskFile:
    """A Buffer's file as read just now (``Buffers.read_disk``).

    ``stat`` is None when the file doesn't exist; ``text`` is then empty.
    ``codec`` is None when the bytes couldn't be decoded; ``text`` then has
    U+FFFD for each invalid sequence.
    """

    text: str
    stat: FileStat | None
    codec: CodecInfo | None


class UndoHold(Protocol):
    """Edit Groups joined into one undo step across command runs (see
    ``Buffer.hold``). Nothing is held open: each group is committed and
    publishes ``BufferChanged`` as usual, tagged with the step it joins.
    """

    @property
    def active(self) -> bool: ...

    def split(self) -> None:
        """Groups committed from now on form a new undo step (vim's ``C-g u``)."""
        ...

    def retract(self) -> bool:
        """Take back this hold's newest Edit Group when it is the newest
        state of the Buffer's history: revert it and drop it from the
        history, so no redo branch is left. Returns False and changes
        nothing otherwise. Used to take back the first key of an escape
        sequence such as ``jk``.
        """
        ...

    def close(self) -> None:
        """Idempotent."""
        ...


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
    def listed(self) -> bool:
        """Whether ``Buffers.all()`` lists it, as given to ``Buffers.create``. Fixed for its life."""
        ...

    @property
    def owner(self) -> str | None:
        """The owner whose code created it with ``Buffers.create``. None
        for a Buffer loaded by ``Buffers.open``, and for the ``*scratch*``
        Buffer the core makes.

        The owner can always change its Buffer, even while ``read_only``.
        Its changes publish ``BufferChanged`` and increase ``version`` as
        usual, but they aren't undo steps: each one drops the Buffer's undo
        history, because the owner regenerates the content.
        """
        ...

    @property
    def containing_workspace(self) -> Workspace | None:
        """``Workspaces.workspace_of(directory)``, by the markers as last
        looked at: ``Buffers.open`` looks, ``Buffers.create`` and
        ``Buffers.set_directory`` don't. Not for trust decisions: those ask ``Workspaces.trust_of`` and
        ``Workspaces.workspace_of`` about the file's own Location.
        """
        ...

    @property
    def workspace_binding(self) -> WorkspaceBinding | None:
        """Its effective Workspace, the first that applies:

        1. CHOSEN by ``Buffers.set_workspace``.
        2. OWN: ``Workspaces.workspace_of(directory)``, trusted or not.
        3. ADOPTED, only while it lies in no Workspace: kept once given,
           from an ``open(context=)`` on its Host (see ``Buffers.open``)
           or from where ``save(to=)``/``move`` moved it from, keeping
           that binding's ``referrer`` (a move is no reference).
        4. None.

        Set before ``BufferCreated``, and derived again when a Workspace
        opens, when markers are found to have come or gone and when it moves (``BufferMoved``); each change publishes
        ``BufferWorkspaceChanged`` and checks Activation Rules again, so
        rules testing the Workspace read this.
        """
        ...

    @property
    def directory(self) -> Location:
        """The directory this Buffer belongs to, which gives its DIRECTORY
        Scopes and Workspace: ``location``'s parent for a file Buffer;
        otherwise the ``directory`` given to ``Buffers.create``, else the
        local Host's ``home``, or whatever ``Buffers.set_directory`` set
        since.
        """
        ...

    @property
    def type(self) -> BufferType:
        """Its Buffer Type (``text/buffer_type.py`` says how it is chosen)."""
        ...

    @property
    def scope(self) -> BufferScope:
        """This Buffer's own Scope."""
        ...

    @property
    def scope_path(self) -> ScopePath:
        """``(buffer, *directories, *type lineage, GLOBAL)``. The DIRECTORY
        Scopes are ``directory``'s and every ancestor's, innermost first,
        ending at its Host's root; the BUFFER_TYPE Scopes are
        ``type.lineage``'s."""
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

    def shared_text(self) -> SharedText | None:
        """The text as Rust engines (a parser) follow it: read-only, always
        the latest revision. None for a masked Buffer, whose secret never
        reaches a Rust consumer, and for one whose storage isn't native.
        """
        ...

    def edits_since(self, version: int) -> Sequence[Sequence[TextEdit]] | None:
        """The batches applied after ``version``, in order, or None if they're
        no longer available.
        """
        ...

    @property
    def modified(self) -> bool:
        """True when the text differs from the last load or save.

        Undoing back to the saved state makes it False again. Always False
        for a Buffer with no Location.
        """
        ...

    @property
    def read_only(self) -> bool:
        """While True, ``apply``, ``undo`` and ``redo`` raise ReadOnlyError
        unless the running owner is ``owner``, or the change lies in the
        editable tail (``set_editable_from``).
        """
        ...

    def editable_at(self, position: Position) -> bool:
        """Whether an edit at ``position`` by anyone but ``owner`` is let
        through: always unless ``read_only``, else only in the editable tail.
        """
        ...

    def set_editable_from(self, offset: int | None) -> None:
        """Leave the text from ``offset`` to the end editable while
        ``read_only``, such as the input below a transcript; None: none of
        it. The offset stays put when the text changes, so ``owner`` sets it
        again after changing what comes before. Raises ReadOnlyError unless
        the running owner is ``owner``.
        """
        ...

    def set_read_only(self, value: bool) -> None:
        """How the user locks a file Buffer, or unlocks a generated one to
        edit a copy of its content; the owner's next change may overwrite
        what they typed.
        """
        ...

    @property
    def codec(self) -> CodecInfo | None:
        """None for a Buffer with no Location and for a file that couldn't
        be decoded (see ``Buffers.open``).
        """
        ...

    @property
    def disk_stat(self) -> FileStat | None:
        """The file's stat as of the last load or save, or None if the file
        didn't exist then. It is the ``expect`` precondition the next save
        passes to ``Host.write`` (None becomes ``"absent"``).
        """
        ...

    @property
    def disk_text(self) -> Text | None:
        """The file's decoded text as of the last load, save or ``sync``:
        the base a three-way merge with a changed file starts from. None if
        the file has never existed for this Buffer. When the file is deleted
        it keeps the last text, so a file that is deleted and created again
        (``git checkout``) still has a base.
        """
        ...

    @property
    def disk_changed(self) -> ChangeKind | None:
        """The latest change to the file that wasn't kelpye's own save and that
        the Buffer hasn't taken in (by ``save``, ``revert`` or ``sync``), or
        None. Set as ``FileChangedOnDisk`` is published. Changes are seen by
        size and mtime, so a rewrite with the same size within the
        filesystem's mtime resolution can go unseen.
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
        ``BufferChanged`` is published, if anything changed. That holds when
        it exits by an exception too: edits made before a failure are kept.
        Applying from another task first commits the open group.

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

    def travel(self, steps: int) -> bool:
        """Move ``steps`` undo states through the whole Undo Tree in the
        order they were made, negative for older (vim's ``g-``/``g+``),
        crossing branches. Clamped at the oldest and newest state. Returns
        False if nothing changed. Restores Selections as ``undo`` does when
        moving back.
        """
        ...

    def hold(self, view: View) -> UndoHold:
        """Join the Edit Groups that runs by the current actor targeting
        ``view`` commit on this Buffer into one undo step, until the hold
        ends; ``undo`` and ``redo`` then move over the whole step. An insert
        session in a modal editor is one such step.

        A group from another actor or View stands as its own step, and the
        held step's later groups form a new step after it. The hold ends on
        ``close()``, ``undo``, ``redo``, ``travel``, ``Buffers.revert``, an
        owner change, the View or Buffer closing, or its owner going away.
        A new hold on the Buffer closes the old one. On a Buffer with no
        undo history (a secret prompt's input) the hold is inactive.
        """
        ...


CLOSE_CHECK_SECONDS = 2.0


class Buffers(Protocol):
    """The registry of open Buffers."""

    def create(
        self, name: str, *, type: BufferType = TEXT, text: str = "", listed: bool = True,
        read_only: bool = False, directory: Location | None = None,
    ) -> Buffer:
        """Create a Buffer of ``type`` with no Location, belonging to
        ``directory`` (default: the local Host's ``home``; see
        ``Buffer.directory``). No Workspace is discovered and no directory
        config file is read for it (see ``Buffer.containing_workspace`` and
        ``hosts/workspace.py``); values already loaded for its directories
        apply. If the name is taken, a suffix like ``<2>`` is added. Raises
        ValueError if ``type`` isn't registered, and PermissionError for an owned type
        (``BufferType.owned``) that neither the running owner's Plugin nor
        the core registered.

        An unlisted Buffer is left out of ``all()``; use it for popup and
        panel content. Use ``read_only`` for generated content such as a
        tree, process output or a transcript: only its owner changes it.
        The Buffer is owned by the running owner and closes when that owner
        goes away (see ``Registrar``).
        """
        ...

    async def open(
        self, location: Location, *, type: BufferType | None = None, force_large: bool = False,
        create: bool = True, context: Buffer | Workspace | None = None,
    ) -> Buffer:
        """Return the open Buffer for ``location``, or load it through its
        Host. Concurrent calls for the same Location return the same Buffer.
        ``context`` is what it is opened from: the Buffer navigated from
        (by reference), or the caller's Workspace. It only fills in a
        ``workspace_binding`` that is None, the Buffer already open
        included, as ADOPTED (see ``Buffer.workspace_binding``): from a
        Buffer, its binding's Workspace and ``via``, with ``referrer`` its
        Location; from a Workspace, ``via`` its root.
        A ``type`` is set as by ``set_type``, raising as it does, before
        Activation Rules run, so "open as" never attaches the Extensions of
        the type rules would have chosen. For a Buffer already open it is
        ``set_type`` on it.

        - A missing file gives an empty Buffer with ``disk_stat=None``, or
          with ``create=False`` raises FileNotFoundError, leaving no Buffer
          (nothing is created or published). A Buffer already open for
          ``location`` is returned whatever is on disk.
        - Raises IsADirectoryError for a directory.
        - A file larger than ``files.max_size`` raises FileTooLarge unless
          ``force_large`` is set.
        - Undecodable content opens read-only with ``codec=None``, its bytes
          decoded with U+FFFD for each invalid sequence. Such a Buffer can't
          be saved in place (see ``save``), so the file is never mangled.
        - A Buffer already open has its Workspace discovered again, before
          ``context`` applies; if its Host can't be reached it is returned
          as it was.
        - Workspace discovery, reading the directory config files not read
          yet (``ConfigFileLoaded``), choosing the Buffer Type and
          Activation Rules run before ``open`` returns.
        """
        ...

    async def save(self, buffer: Buffer, *, to: Location | None = None, force: bool = False) -> None:
        """Save the Buffer:

        1. Run the save transforms in ``order``, ties in registration
           order. Each one sees the edits of the earlier ones, and their
           edits form one undo step, or join the caller's open Edit Group
           (e.g. the running command's). If the Buffer changes while a
           transform is awaiting, that transform's edits are dropped and
           the save goes on. A transform that raises stops the save with
           nothing written, and the exception propagates.
        2. Encode with ``buffer.codec`` (UTF-8 + LF for a new file).
        3. Write with ``expect=buffer.disk_stat`` (``"absent"`` if None), or
           with no check if ``force`` is set.

        ``to`` saves under a new Location ("write file"). The Buffer moves
        there and takes the file's name, its Buffer Type is chosen again unless it was set explicitly,
        and Activation Rules run again. If that changes its ``directory``,
        its Scope path and Workspace change with it (a Workspace is
        discovered and config files read as by ``open``). ``BufferMoved``
        is published before ``BufferSaved``.

        Raises WriteConflict; ValueError if there is no Location, if
        ``codec`` is None and ``to`` isn't given (undecodable content), or
        if another open Buffer has ``to``. If writing fails, the transform
        edits stay.
        """
        ...

    async def move(self, source: Location, target: Location, *, overwrite: bool = False) -> None:
        """Rename the file or directory ``source`` to ``target`` on its Host
        (``Host.rename``: atomic, a symlink itself), and every Buffer open at
        or under it with it. Nothing is written: undo history, unsaved
        changes, ``disk_stat`` and ``disk_changed`` stay. Name, Buffer Type,
        Activation Rules, directory and Workspace follow as for
        ``save(to=)``. Publishes ``BufferMoved`` for each Buffer, then
        ``FileMoved``. A Buffer whose file was never on disk just moves.

        With ``overwrite`` an existing ``target`` is replaced, and the
        Buffers open there are closed once it is.

        Raises, with nothing changed: ValueError for another Host, a Buffer
        open at ``target`` (with ``overwrite``: a modified one) or one being
        saved; FileExistsError for an existing ``target`` without
        ``overwrite``, or for a file never on disk; and what ``Host.rename``
        raises. A save of a Buffer being moved raises ValueError.
        """
        ...

    async def revert(self, buffer: Buffer) -> None:
        """``sync`` the Buffer to its file's whole text. Raises ValueError if
        it has no Location, FileNotFoundError if the file doesn't exist.
        """
        ...

    async def read_disk(self, buffer: Buffer, *, max_bytes: int | None = None) -> DiskFile:
        """Read and decode the Buffer's file, changing nothing. A missing
        file gives ``stat=None``. Raises ValueError if the Buffer has no
        Location, FileTooLarge past ``max_bytes``.
        """
        ...

    def sync(self, buffer: Buffer, disk: DiskFile, text: str) -> None:
        """Take in a changed file: ``disk`` becomes the Buffer's file state
        (``disk_stat``, ``disk_text``, ``codec``) and ``disk_changed`` is
        cleared; then the text becomes ``text``.

        - The text is changed as a line diff, so Selections outside changed
          lines stay put, in one Edit Group of its own whose actor is
          ``core:disk``. Read-only doesn't stop it, and a Buffer whose file
          became decodable (or stopped being) is unlocked (or locked).
        - The Buffer is unmodified afterwards only if ``text`` is
          ``disk.text`` and the file exists. Undoing never makes it
          unmodified again, because the file has moved on.
        - A deleted file (``disk.stat`` None) keeps ``disk_text``, so the
          next save creates the file.

        Synchronous, so a caller that checked ``version`` and ``disk_text``
        on the event loop knows they haven't changed. Raises ValueError if
        the Buffer isn't open or has no Location.
        """
        ...

    def get(self, id: BufferId) -> Buffer | None: ...

    def find(self, location: Location) -> Buffer | None: ...

    def named(self, name: str) -> Buffer | None:
        """The open Buffer named exactly ``name``, listed or not."""
        ...

    def all(self, *, unlisted: bool = False) -> Sequence[Buffer]:
        """Listed Buffers, most recently shown first; with ``unlisted``,
        every open Buffer."""
        ...

    def set_type(self, buffer: Buffer, type: BufferType | None) -> None:
        """Give ``buffer`` the registered file type ``type`` until set
        again, so rules no longer choose it; None goes back to choosing by
        rules. Runtime, not configuration, so agents may call it
        (``buffer-type-set``).

        Raises ValueError if ``type`` isn't registered. Raises
        PermissionError if ``type`` or ``buffer``'s current type is owned
        (``BufferType.owned``), since an owned type is given only at
        creation, or if ``buffer`` was created by another Plugin
        (``Buffer.owner``): a Plugin's generated Buffer is typed by it.
        """
        ...

    def set_workspace(self, buffer: Buffer, workspace: Workspace | None) -> None:
        """Make ``workspace`` the Buffer's CHOSEN effective Workspace
        (``via`` its root), or with None drop the choice and derive it
        again. Not a trust decision: the caller asks the user when the
        Buffer's own Workspace is untrusted. Raises ValueError for a
        Workspace on another Host.
        """
        ...

    def set_directory(self, buffer: Buffer, directory: Location) -> None:
        """Move a Buffer without a Location to ``directory``, e.g. a
        terminal following its shell's cwd. Its Scope path, Workspace (as
        last looked at; see ``Buffer.containing_workspace``) and resolved Settings
        change, but no config file is read (``hosts/workspace.py``); values
        already loaded for its directories apply. Activation Rules are
        checked again, Extensions whose Config changed are rebuilt, and
        ``BufferMoved`` is published.
        Setting the current directory does nothing.

        Raises ValueError for a Buffer with a Location or a ``directory`` on
        another Host than the current one (a Buffer never changes Host),
        and PermissionError unless the caller owns the Buffer
        (``Buffer.owner``).
        """
        ...

    def guard_close(self, buffer: Buffer, check: Callable[[Buffer], Awaitable[str | None]]) -> None:
        """Give a reason to ask before ``buffer`` closes: ``check`` returns
        one line for the user ("sleep is running"), or None when closing
        needs no question. A Buffer has at most one guard: this replaces
        the earlier one, and it goes when the Buffer closes.

        Raises PermissionError unless the caller owns the Buffer
        (``Buffer.owner``).
        """
        ...

    async def close_reasons(self, buffer: Buffer) -> Sequence[str]:
        """Why closing ``buffer`` should be confirmed: unsaved changes,
        then the guard's reason. Empty when it can close without asking,
        or is already closed. A guard that raises or takes longer than
        ``CLOSE_CHECK_SECONDS`` gives a reason saying so, so a broken
        guard can't make a Buffer close silently or hang the asker.

        Every command that closes a Buffer on the user's or an agent's
        behalf asks with these first, unless told to force.
        """
        ...

    def close(self, buffer: Buffer) -> None:
        """Close the Buffer, even if it has unsaved changes; asking first is
        the calling command's job.

        Every View in the tree showing it switches to the most recently
        shown other listed Buffer not in one of its Client's docks, or to a
        new ``*scratch*`` Buffer if there is none, publishing
        ``ViewSwitched``; a dedicated one (``ui.dedicated``) closes instead,
        unless it is the last focusable View in its tree. Floating Views
        showing it close. Closing a closed Buffer does nothing.
        """
        ...
