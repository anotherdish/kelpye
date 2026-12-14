"""The edit scope: Edit Groups across Buffers for one task, and the View a
run edits from (WP3, text).

There is at most one scope per asyncio task. ``Buffer.group`` and
``Commands.run`` both enter ``edit_scope``; inside an open scope of the
same task they join it, so nested groups and nested runs commit once, as
one undo step per Buffer. A scope inherited by another task (through a
context copy) is ignored there.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.undo import Batch
from kelpye.interfaces.ui.view import View

if TYPE_CHECKING:
    from kelpye.implementations.core.buffer import BufferImpl

log = logging.getLogger("kelpye.core")


@dataclass(eq=False, slots=True)
class PendingGroup:
    """Edits made to one Buffer in one scope, not yet committed."""

    scope: EditScope | None
    batches: list[Batch] = field(default_factory=list)
    inverses: list[Batch] = field(default_factory=list)
    selections_before: SelectionSet | None = None
    owner_edit: bool = False
    actor: str = "user"


@dataclass(eq=False, slots=True)
class EditScope:
    task: asyncio.Task[Any] | None
    view: View | None
    pending: dict[BufferImpl, PendingGroup] = field(default_factory=dict)

    def commit(self) -> None:
        while self.pending:
            buffer = next(iter(self.pending))
            try:
                buffer.commit_pending()
            except Exception:  # noqa: BLE001 - one Buffer's commit must not lose the others
                log.exception("committing edits to %s failed", buffer.name)
                self.pending.pop(buffer, None)


_scope: ContextVar[EditScope | None] = ContextVar("kelpye.edit_scope", default=None)


def _task() -> asyncio.Task[Any] | None:
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


def current_edit_scope() -> EditScope | None:
    scope = _scope.get()
    return scope if scope is not None and scope.task is _task() else None


@contextmanager
def edit_scope(view: View | None = None) -> Generator[None]:
    """Open, or join, this task's edit scope. Leaving the outermost one
    commits each Buffer's group, also when leaving by an exception.
    """
    if current_edit_scope() is not None:
        yield
        return
    scope = EditScope(_task(), view)
    token = _scope.set(scope)
    try:
        yield
    finally:
        _scope.reset(token)
        scope.commit()
