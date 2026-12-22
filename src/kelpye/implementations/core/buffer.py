"""One Buffer: storage, history, Edit Groups, undo holds, the read-only
owner rule, listeners and masked storage (WP3, text).

An undo hold (``Buffer.hold``) never keeps a group open: each Edit Group is
committed as usual and tagged with the hold's step, and undo and redo move
over a run of same-tagged groups at once. ``modified`` compares history
states by ``(history generation, node seq)``.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from itertools import count
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from kelpye._native import RopeStorage
from kelpye.implementations.core.edits import PendingGroup, current_edit_scope, edit_scope
from kelpye.implementations.core.interfaces.storage import TextStorage
from kelpye.implementations.core.owners import Owner, actor_name, running
from kelpye.implementations.core.scopes import directories
from kelpye.interfaces.config.scope import GLOBAL, Provenance, ScopeKind, ScopePath, ScopeRef
from kelpye.interfaces.hosts.host import ChangeKind, FileStat
from kelpye.interfaces.hosts.location import LOCAL, Location
from kelpye.interfaces.hosts.workspace import Workspace, WorkspaceBinding
from kelpye.interfaces.runtime.events import BufferChanged
from kelpye.interfaces.text.buffer import BufferId, ReadOnlyError
from kelpye.interfaces.text.buffer_type import TEXT, BufferType
from kelpye.interfaces.text.codec import CodecInfo
from kelpye.interfaces.text.text import Position, Range, Text, TextEdit
from kelpye.interfaces.text.undo import Batch, EditGroup

if TYPE_CHECKING:
    from kelpye._native import SharedText
    from kelpye.implementations.core.core import Core

EDITS_KEPT = 1000
_steps = count(1)


class UndoHoldImpl:
    """Implements ``UndoHold``: groups by ``actor`` from ``view`` join ``step``."""

    def __init__(self, buffer: BufferImpl, view: Any, actor: str) -> None:
        self._buffer = buffer
        self.view = view
        self.actor = actor
        self.step = next(_steps)
        self.last: Any = None  # the newest history node of the current step
        self._active = True
        self.untrack: Callable[[], None] = lambda: None

    @property
    def active(self) -> bool:
        if self._active and (self._buffer.closed or getattr(self.view, "closed", False)):
            self.close()
        return self._active

    def split(self) -> None:
        if self.active:
            self.step = next(_steps)
            self.last = None

    def retract(self) -> bool:
        return self.active and self._buffer.retract(self)

    def close(self) -> None:
        if not self._active:
            return
        self._active = False
        self.untrack()
        if self._buffer.hold_ is self:
            self._buffer.hold_ = None


class MaskedStorage:
    """Storage for a secret prompt's input: the visible text is one ``*``
    per code point, and the plaintext is kept beside it on one line (a
    ``"\\n"`` becomes a space). Everything that reads the Buffer sees the mask.

    The plaintext is a plain Python ``str``, never a ``TextStorage`` from
    ``new_storage``, so a secret never enters native storage
    (``kelpye._native.RopeStorage``) or reaches its Rust consumers. Only the
    mask is made with ``new_storage``; it checks each batch, and as the
    plaintext has the mask's single line, a column is a ``str`` index.
    """

    def __init__(self, new_storage: Callable[..., TextStorage], text: str = "") -> None:
        self._plain = text.replace("\n", " ")
        self._mask = new_storage(text="*" * len(self._plain))

    def apply(self, batch: Batch) -> Batch:
        inverse = self._mask.apply(tuple(TextEdit(e.range, "*" * len(e.text)) for e in batch))
        out, at = [], 0
        for e in sorted(batch, key=lambda e: e.range.start):  # stable: same start keeps list order
            start, end = e.range.start.col, e.range.end.col
            out += [self._plain[at:start] if start > at else "", e.text.replace("\n", " ")]
            at = max(at, end)
        self._plain = "".join(out) + self._plain[at:]
        return inverse

    def snapshot(self) -> Text:
        return self._mask.snapshot()

    def plaintext(self) -> str:
        return self._plain

    def __getattr__(self, name: str) -> Any:
        return getattr(self._mask, name)


def _local_home() -> Location:
    """The local Host's ``home``, where a created Buffer belongs by default."""
    return Location(LOCAL, PurePosixPath(Path.home()))


class BufferImpl:
    """Implements ``Buffer``."""

    def __init__(
        self,
        core: Core,
        id: BufferId,
        name: str,
        *,
        owner: Owner | None,
        text: str = "",
        location: Location | None = None,
        directory: Location | None = None,
        listed: bool = True,
        read_only: bool = False,
        masked: bool = False,
        history: bool = True,
        codec: CodecInfo | None = None,
        disk_stat: FileStat | None = None,
        type: BufferType = TEXT,
        type_provenance: Provenance | None = None,
    ) -> None:
        self.core = core
        self.type_ = type
        self.type_provenance = type_provenance
        """Why it has its type (``BufferTypes.chosen``)."""
        self.type_explicit = False
        """Its type was given (``create(type=)``, ``open(type=)``, ``set_type``), so rules don't choose it."""
        self._id = id
        self.name_ = name
        self.owner_ = owner
        self.location_ = location
        self.directory_ = directory if directory is not None else _local_home()
        """The directory of a Buffer without a Location (``Buffer.directory``)."""
        self.binding_: WorkspaceBinding | None = None
        """``Buffer.workspace_binding``, kept by ``Buffers``."""
        self.listed = listed
        self._read_only = read_only
        self._editable_from: int | None = None
        self._undo_from: int | None = None  # the tail the undo history was made in
        self.masked = masked
        self.codec_ = codec
        self.disk_stat_ = disk_stat
        self.disk_text_: Text | None = None
        self.disk_changed_: ChangeKind | None = None
        self.closed = False
        self.user_closes = False
        """Only the user closes it, never an Agent Session (the Agent Log)."""
        self.edit_guard: Callable[[], None] | None = None
        """Called before each edit; raises to refuse it (the prompt's
        answerer, prompt.py). ``reset_text`` doesn't call it."""
        self.untrack_owner: Callable[[], None] = lambda: None
        self.stop_watching: Callable[[], object] = lambda: None  # see ``Buffers.watch``
        self.saving = False
        self.moving = False  # by ``Buffers.move``
        self._storage: TextStorage | MaskedStorage = (
            MaskedStorage(core.new_storage, text) if masked else core.new_storage(text=text)
        )
        self._keep_history = history and not masked
        self._history: Any = core.new_history() if self._keep_history else None
        self._version = 0
        self._edits: deque[tuple[int, Batch]] = deque(maxlen=EDITS_KEPT)
        self._listeners: dict[int, Callable[[Batch], None]] = {}
        self._listener_ids = count()
        self._pending: PendingGroup | None = None
        self.hold_: UndoHoldImpl | None = None
        # ``modified``: the history state, as (generation, node seq); a new
        # generation starts whenever the history is replaced or not kept.
        self._generation = 0
        self._state = self._saved = (0, 0)
        self._save_on_commit = False

    # --- identity --------------------------------------------------------------

    @property
    def id(self) -> BufferId:
        return self._id

    @property
    def name(self) -> str:
        return self.name_

    @property
    def location(self) -> Location | None:
        return self.location_

    @property
    def owner(self) -> str | None:
        return self.owner_.name if self.owner_ is not None else None

    @property
    def ref(self) -> ScopeRef:
        return ScopeRef(ScopeKind.BUFFER, self._id)

    @property
    def containing_workspace(self) -> Workspace | None:
        return self.core.workspaces.workspace_of(self.directory)

    @property
    def workspace_binding(self) -> WorkspaceBinding | None:
        return self.binding_

    @property
    def directory(self) -> Location:
        return self.location_.parent if self.location_ is not None else self.directory_

    @property
    def type(self) -> BufferType:
        """The registered value of its type's name; the value it was given
        while nothing of that name is registered."""
        return self.core.buffer_types.get(self.type_.name) or self.type_

    @property
    def scope(self) -> ScopePath:
        return (self.ref, *directories(self.directory), *(t.scope for t in self.type.lineage), GLOBAL)

    def __repr__(self) -> str:
        return f"<Buffer {self._id} {self.name_!r}>"

    # --- text --------------------------------------------------------------------

    @property
    def text(self) -> Text:
        return self._storage.snapshot()

    def shared_text(self) -> SharedText | None:
        return self._storage.shared_text() if isinstance(self._storage, RopeStorage) else None

    def plaintext(self) -> str:
        """The real input of a masked Buffer."""
        if not self.masked:
            raise ValueError(f"{self.name_} isn't masked")
        assert isinstance(self._storage, MaskedStorage)
        return self._storage.plaintext()

    @property
    def version(self) -> int:
        return self._version

    def edits_since(self, version: int) -> Sequence[Sequence[TextEdit]] | None:
        if version == self._version:
            return []
        if version > self._version or not self._edits or self._edits[0][0] > version + 1:
            return None
        return [batch for v, batch in self._edits if v > version]

    @property
    def modified(self) -> bool:
        return self.location_ is not None and self._state != self._saved

    def mark_saved(self) -> None:
        """The text now matches the file. With an Edit Group still open (the
        running command's), the state it commits to is the saved one.
        """
        if self._pending is not None and self._pending.batches:
            self._save_on_commit = True
        else:
            self._saved = self._state

    def mark_unsaved(self) -> None:
        """The text matches no state in the history (the file moved on)."""
        self._save_on_commit = False
        self._saved = (-1, -1)

    @property
    def read_only(self) -> bool:
        return self._read_only

    def set_read_only(self, value: bool) -> None:
        if self._read_only != value:
            self._read_only = value
            self.core.invalidate()

    def _tail(self) -> Position | None:
        """Where the editable tail starts, if there is one."""
        if self._editable_from is None:
            return None
        return self.text.position_at(self._editable_from)

    def editable_at(self, position: Position) -> bool:
        if not self._read_only:
            return True
        tail = self._tail()
        return tail is not None and position >= tail

    def set_editable_from(self, offset: int | None) -> None:
        if not self._owner_running():
            raise ReadOnlyError(self.name_, self.owner)
        if offset is not None:
            self.text.position_at(offset)  # raises ValueError outside the text
            if offset != self._undo_from:
                self._new_generation()  # undo must not reach what is now locked
                self._undo_from = offset
        self._editable_from = offset

    @property
    def codec(self) -> CodecInfo | None:
        return self.codec_

    @property
    def disk_stat(self) -> FileStat | None:
        return self.disk_stat_

    @property
    def disk_text(self) -> Text | None:
        return self.disk_text_

    @property
    def disk_changed(self) -> ChangeKind | None:
        return self.disk_changed_

    # --- listeners ----------------------------------------------------------------

    def add_listener(self, fn: Callable[[Batch], None]) -> Callable[[], None]:
        """``fn(batch)`` after each change, including undo and redo."""
        key = next(self._listener_ids)
        self._listeners[key] = fn

        def remove() -> None:
            self._listeners.pop(key, None)

        return remove

    # --- editing -------------------------------------------------------------------

    def _owner_running(self) -> bool:
        return self.owner_ is not None and running() is self.owner_

    def _check_writable(self, batch: Batch = ()) -> None:
        """``batch`` is empty for undo and redo, whose history holds only
        edits to the editable tail: any other change drops it."""
        if self.closed:
            raise ValueError(f"{self.name_} is closed")
        if self._read_only and not self._owner_running():
            tail = self._tail()
            if tail is None or any(e.range.start < tail for e in batch):
                raise ReadOnlyError(self.name_, self.owner)
        if self.edit_guard is not None:
            self.edit_guard()

    def _change(self, batch: Batch) -> Batch:
        with self.core.tracer.span("engine.storage.apply", **{"kelpye.edits": len(batch)}):
            inverse: Batch = self._storage.apply(batch)
        self._version += 1
        self._edits.append((self._version, batch))
        for fn in list(self._listeners.values()):
            fn(batch)
        self.core.invalidate()
        return inverse

    def apply(self, edits: Sequence[TextEdit]) -> None:
        batch = tuple(edits)
        self._check_writable(batch)
        self._apply(batch)

    def apply_as_own_group(self, edits: Sequence[TextEdit]) -> None:
        """Apply ``edits`` as one committed Edit Group of their own, past
        read-only and ``edit_guard`` (``Buffers.sync``).
        """
        if self.closed:
            raise ValueError(f"{self.name_} is closed")
        self.commit_pending()
        self._end_hold()
        self._apply(tuple(edits))
        self.commit_pending()

    def _apply(self, batch: Batch) -> None:
        scope = current_edit_scope()
        if self._pending is not None and self._pending.scope is not scope:
            self.commit_pending()
        selections_before = None
        if self._pending is None and scope is not None and scope.view is not None:
            view = scope.view
            if getattr(view, "buffer", None) is self:
                selections_before = view.selections
        inverse = self._change(batch)
        if self._pending is None:
            self._pending = PendingGroup(scope, selections_before=selections_before, actor=actor_name())
            if scope is not None:
                scope.pending[self] = self._pending
        self._pending.batches.append(batch)
        self._pending.inverses.append(inverse)
        self._pending.owner_edit |= self._owner_running()
        if scope is None:
            self.commit_pending()

    def group(self) -> AbstractContextManager[None]:
        return edit_scope()

    def commit_pending(self) -> None:
        group, self._pending = self._pending, None
        if group is None:
            return
        if group.scope is not None:
            group.scope.pending.pop(self, None)
        if not group.batches:
            return
        if group.owner_edit or not self._keep_history:
            self._end_hold()
            self._new_generation()
        else:
            hold = self.hold_
            step = None
            if hold is not None and hold.active:
                view = group.scope.view if group.scope is not None else None
                if view is hold.view and group.actor == hold.actor:
                    if hold.last is None or hold.last is not self._history.current:
                        hold.step = next(_steps)  # something else came between: a new step
                    step = hold.step
            node = self._history.commit(
                EditGroup(tuple(group.batches), tuple(reversed(group.inverses)), group.selections_before, step)
            )
            if step is not None:
                assert hold is not None
                hold.last = node
            self._state = (self._generation, node.seq)
        if self._save_on_commit:
            self._save_on_commit = False
            self._saved = self._state
        self._publish_changed(tuple(group.batches))

    def _new_generation(self) -> None:
        self._generation += 1
        if self._keep_history:
            self._history = self.core.new_history()
        self._state = (self._generation, 0)

    def _publish_changed(self, batches: tuple[Batch, ...]) -> None:
        if self.closed:
            return
        self.core.publish(BufferChanged(scope=self.scope, buffer=self._id, batches=batches, version=self._version))

    def undo(self) -> bool:
        return self._step(back=True)

    def redo(self) -> bool:
        return self._step(back=False)

    def _step(self, *, back: bool) -> bool:
        """One undo step: a run of groups sharing a ``step`` tag, or one group."""
        self.commit_pending()
        self._end_hold()
        if self._history is None:
            return False
        h = self._history
        current = h.current
        if (current.parent is None) if back else not current.children:
            return False
        self._check_writable()
        moved: list[tuple[EditGroup, bool]] = []
        while True:
            group: EditGroup | None = h.undo() if back else h.redo()
            if group is None:
                break
            moved.append((group, back))
            nxt = h.current if back else (h.current.children[-1] if h.current.children else None)
            nxt_group = nxt.group if nxt is not None else None
            if group.step is None or nxt_group is None or nxt_group.step != group.step:
                break
        self._apply_moves(moved)
        return True

    def travel(self, steps: int) -> bool:
        """Chronological undo (vim ``g-``/``g+``)."""
        self.commit_pending()
        self._end_hold()
        if self._history is None or not steps:
            return False
        self._check_writable()
        moved = list(self._history.travel(steps))
        if not moved:
            return False
        self._apply_moves(moved)
        return True

    def _apply_moves(self, moved: list[tuple[EditGroup, bool]]) -> None:
        applied: list[Batch] = []
        for group, back in moved:
            for batch in group.inverse if back else group.batches:
                self._change(batch)
                applied.append(batch)
        self._state = (self._generation, self._history.current.seq)
        self._publish_changed(tuple(applied))
        # Undoing restores the Selections from before the earliest group undone.
        restore = next((g.selections_before for g, back in reversed(moved) if back), None)
        if restore is not None:
            scope = current_edit_scope()
            view = scope.view if scope is not None else None
            if view is not None and getattr(view, "buffer", None) is self:
                view.set_selections_silently(restore)  # type: ignore[attr-defined]

    # --- undo holds ----------------------------------------------------------------

    def hold(self, view: Any) -> UndoHoldImpl:
        """See ``Buffer.hold``."""
        self.commit_pending()
        self._end_hold()
        who = actor_name()
        h = UndoHoldImpl(self, view, who)
        owner = running()
        if owner is not None:
            h.untrack = owner.track(h.close)
        if not self._keep_history:
            h._active = False
            return h
        self.hold_ = h
        return h

    def _end_hold(self) -> None:
        if self.hold_ is not None:
            self.hold_.close()

    def retract(self, hold: UndoHoldImpl) -> bool:
        """``UndoHold.retract``: take back the hold's newest group if it is the tip."""
        self.commit_pending()
        h = self._history
        if h is None or hold.last is None or h.current is not hold.last or h.current.children:
            return False
        self._check_writable()
        group = h.retract()
        if group is None:
            return False
        applied = list(group.inverse)
        for batch in applied:
            self._change(batch)
        parent = h.current
        hold.last = parent if parent.group is not None and parent.group.step == hold.step else None
        self._state = (self._generation, parent.seq)
        self._publish_changed(tuple(applied))
        return True

    # --- whole-content changes used by the core -------------------------------------

    def reset_text(self, text: str) -> None:
        """Replace the text without an undo step or ``BufferChanged``, and
        drop the history (the prompt's input between prompts).
        """
        self.commit_pending()
        snap = self.text
        last = snap.line_count - 1
        end = Position(last, len(snap.line(last)))
        if end != Position(0, 0) or text:
            self._change((TextEdit(Range(Position(0, 0), end), text),))
        self._end_hold()
        self._new_generation()

    def append_text(self, text: str) -> None:
        """Add ``text`` at the end without an undo step or ``BufferChanged``
        (the Agent Log, whose writes would otherwise fill Event Feeds)."""
        self.commit_pending()
        snap = self.text
        last = snap.line_count - 1
        end = Position(last, len(snap.line(last)))
        self._change((TextEdit(Range(end, end), text),))
        self._end_hold()
        self._new_generation()

    def replace_all(self, text: str) -> None:
        """Replace the whole text as one change (load, revert)."""
        snap = self.text
        last = snap.line_count - 1
        end = Position(last, len(snap.line(last)))
        self.apply([TextEdit(Range(Position(0, 0), end), text)])
