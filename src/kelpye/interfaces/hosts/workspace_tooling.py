"""``WorkspaceTooling``: which tools run for a Workspace or serve a Buffer,
asked of Providers so the core can describe them (``workspaces-show``,
``buffer-workspace-describe``) without knowing any tool. The lsp Plugin
answers with its Language Clients."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.provider import Request
from kelpye.interfaces.text.buffer import Buffer


@dataclass(frozen=True, slots=True)
class ToolStatus:
    """One tool process: ``name`` (a server's), the ``root`` it runs at,
    its ``state`` in its Provider's words (``running``, ``not started:
    declined this session``) and, for a Buffer, why it serves that Buffer
    when it isn't the Buffer's own Workspace's (``adopted from /ws/a.py``)."""

    name: str
    root: Location | None
    state: str
    serves: str | None = None


@dataclass(frozen=True, kw_only=True)
class WorkspaceTooling(Request[tuple[ToolStatus, ...]]):
    """The tools running at or beneath ``root``; with ``buffer``, instead
    the ones ``buffer`` is (or would be) served by. Asked at ``buffer``,
    else GLOBAL."""

    name: ClassVar[str] = "workspace-tooling"
    root: Location
    buffer: Buffer | None = None
