"""Workspaces, Workspace Trust and directory config files (CONTEXT.md).

A directory's Workspace is its nearest ancestor (itself included) that
holds a ``workspace.markers`` entry, open or not, or that was opened
explicitly as a Workspace (``Workspaces.open``). Markers are looked for
again by ``Buffers.open`` (a Buffer already open included), ``discover``,
``config-reload`` and the Commands acting on a Buffer's Workspace: a
directory that lost its markers stops being a Workspace unless it was
opened explicitly, and the Buffers beneath are bound again. That never
gives or takes trust, nor moves a Client's Current Workspace. A Host's root
and any directory holding the Host's home (a dotfiles ``.git`` in ``~``)
are Workspaces only when opened explicitly, never by their markers.

Workspace Trust is Runtime state, saved per ``(host, root)`` in the state
directory (``start_core(state_dir=)``), and covers everything beneath the
root: a directory is trusted when a saved root is it or one of its
ancestors (``Workspaces.trust_of``), whatever Workspaces lie between. The
same record holds whether the root is a favorite and when it was last
visited (``WorkspaceRecord``); none of that grants anything.

Directory config files. A directory's ``.kelpye/settings.toml`` holds
values at that directory's Scope, read as untrusted data:

- Which directories: for a file Buffer, each ancestor of its
  ``directory`` (itself included) under ``scope.config_files="all"``
  (the default), or only the nearest one holding a file under
  ``"nearest"``. Values at the Host's root directory never come from a
  file on the Host, only from the user's config (``api.in_scope(directory(host))``).
- Trust: the directory's own (``trust_of``) decides whether values whose
  ``WorkspacePolicy`` needs it count.
- When: only ``Buffers.open``, ``Buffers.save(to=)``, ``Workspaces.open``
  and ``config-reload`` look for files, never ``Buffers.create`` or
  ``Buffers.set_directory``, so a Buffer moved by its owner (a terminal
  following its shell) never makes the core read a file.
- A file found is read once, then watched through its Host and read
  again when it changes; a directory where none was found is checked
  again by each later open or save beneath it. ``config-reload`` reads
  every directory's file again as ``scope.config_files`` now allows.
- Each read publishes ``ConfigFileLoaded``, and ``SettingChanged`` for
  each effective value it changes. A file that goes away takes its values
  with it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Protocol

from kelpye.interfaces.hosts.location import HostId, Location

if TYPE_CHECKING:
    from pathlib import Path

    from kelpye.interfaces.hosts.programs import ResolvedProgram
    from kelpye.interfaces.runtime.command import ClientContext
    from kelpye.interfaces.text.buffer import Buffer
    from kelpye.interfaces.ui.prompt import Prompt


@dataclass(frozen=True, slots=True)
class Workspace:
    """A project: a root directory on a Host, found by its markers. The
    root's Location is the Workspace's identity. Not a Scope: its config
    file's values are at ``directory(root)``.
    """

    root: Location


class WorkspaceReasonKind(StrEnum):
    """Why a Buffer's Workspace is the one whose tooling serves it."""

    CHOSEN = "chosen"  # Buffers.set_workspace
    OWN = "own"  # the Workspace it lies in (Workspaces.workspace_of)
    ADOPTED = "adopted"  # it lies in none: taken from what it was opened from


@dataclass(frozen=True, slots=True)
class WorkspaceBinding:
    """A Buffer's effective Workspace: the one whose tooling (language
    servers, Providers) serves it, and why. Providers are found along its
    directories and then ``via``'s, as are Settings declared ``tooling``
    (``Setting.tooling``). Never a trust input, nor other Settings': those
    ask ``Workspaces.workspace_of`` and ``trust_of`` about the file's own
    Location, or about the root a tool runs at.

    ``via`` is where tooling roots are looked up from, on the Buffer's
    Host: CHOSEN, the Workspace's root; OWN, the Buffer's directory;
    ADOPTED, what it was adopted from had (so a chain of references keeps
    the first one's). ``referrer`` is, for ADOPTED by reference, the file
    it was opened from (provenance only).
    """

    workspace: Workspace
    kind: WorkspaceReasonKind
    via: Location
    referrer: Location | None = None


class CurrentReason(StrEnum):
    """Why a Client's Current Workspace changed (``CurrentWorkspaceChanged``)."""

    INITIAL = "initial"  # discovered from Hello.cwd as the Client attached
    FILLED = "filled"  # it had none: the first file Buffer focused lying in one
    CHOSEN = "chosen"  # ClientContext.set_workspace


class WorkingRootReason(StrEnum):
    """Which rule ``Workspaces.working_root`` took."""

    EFFECTIVE = "effective"  # the given Buffer's effective Workspace
    CURRENT = "current"  # the given Client's Current Workspace
    RECENT_CLIENT = "recent-client"  # no Client given: the most recently active Client's
    HOME = "home"  # no Current Workspace on the Host: its home


class TrustSource(StrEnum):
    """How a trust decision was made."""

    PROMPT = "prompt"  # answered in a prompt, such as the lsp trust ask
    COMMAND = "command"  # workspace-trust, or code calling Workspaces.trust
    FILE = "file"  # written into the state file by hand


class TrustChoice(StrEnum):
    """The answers to ``Workspaces.ask_trust``, in the order shown."""

    DONT = "don't start"
    START = "start"  # this time only
    TRUST = "trust workspace"  # shown naming its root; offered only with a Workspace that may be trusted


class TrustOffer(StrEnum):
    """The answers to ``Workspaces.offer_trust``, in the order shown."""

    NOT_NOW = "not now"  # programs still ask, each time they would start
    TRUST = "trust"


@dataclass(frozen=True, slots=True)
class TrustRecord:
    """A saved decision trusting ``root`` and everything beneath it."""

    root: Location
    since: datetime
    source: TrustSource


@dataclass(frozen=True, slots=True)
class WorkspaceRecord:
    """What is saved for one root (``Workspaces.records``); ``trust.root``
    is that root."""

    trust: TrustRecord | None = None
    favorite: bool = False
    last_visited: datetime | None = None

    @property
    def empty(self) -> bool:
        return self.trust is None and not self.favorite and self.last_visited is None


MAX_SCAN_FOUND = 2000
MAX_SCAN_DIRS = 20_000
SCAN_SKIPPED = frozenset({"node_modules"})
"""Directory names ``Workspaces.scan`` never descends into, besides hidden ones."""


def too_broad(path: PurePosixPath, home: PurePosixPath) -> bool:
    """A Host's root, or a directory holding the Host's ``home``: never
    trusted, and never a Workspace by its markers."""
    return path == path.parent or home.is_relative_to(path)


class Workspaces(Protocol):
    async def open(self, root: Location) -> Workspace:
        """Open the Workspace explicitly, so it stays one whatever markers
        its root holds, read its root's ``.kelpye/settings.toml`` if
        not read yet (see the module docstring), and publish
        ``WorkspaceOpened``. The file's values land at ``directory(root)``.

        Values the file sets are subject to each Setting's ``WorkspacePolicy``:
        most stay inactive until the root is trusted
        (``ConfigFileLoaded.pending``), and it can't bind keys. Opening an
        open Workspace returns the existing one.
        """
        ...

    async def discover(self, location: Location) -> Workspace | None:
        """Look on disk for the root markers (Setting ``workspace.markers``)
        of ``location`` and its ancestors, and open the Workspace it lies in
        by them, for as long as it holds one. None if there is none. A Host's root and directories
        holding its home never count.
        """
        ...

    def workspace_of(self, location: Location) -> Workspace | None:
        """The Workspace ``location`` lies in on disk: its nearest ancestor
        (itself included) that was opened explicitly or held a marker when
        last looked at (see the module docstring), open or not. Ask this, not a Buffer, which Workspace a file belongs to
        for a trust decision."""
        ...

    def all(self) -> Sequence[Workspace]: ...

    async def working_root(self, client: ClientContext | None, host: HostId | None = None, *,
                           buffer: Buffer | None = None) -> tuple[Location, WorkingRootReason]:
        """The directory work started without a root of its own (a new
        terminal, an Agent Session, a search) runs in on ``host``: with
        ``buffer``, its effective Workspace's root, its markers looked for
        again first; else ``client``'s
        Current Workspace root (``ClientContext.workspace``); each only when it is on
        ``host``; else ``host``'s home. With no ``client`` (an agent's
        unattended run), the most recently active Client's. ``host`` None:
        the Current Workspace's Host, else, with a ``client``, its View's
        Buffer's, else the local Host. Raises HostUnavailable as
        ``PluginApi.host`` does.
        """
        ...

    def trust_of(self, location: Location) -> TrustRecord | None:
        """The saved trust covering ``location``: the nearest saved root
        that is ``location`` or one of its ancestors. None when untrusted."""
        ...

    def is_trusted(self, workspace: Workspace) -> bool:
        """Whether ``trust_of(workspace.root)`` holds a record."""
        ...

    async def trust(self, root: Location, source: TrustSource) -> TrustRecord:
        """Trust ``root`` and everything beneath it, save the decision,
        re-resolve the affected Settings (which may rebuild Extensions) and
        publish ``WorkspaceTrustChanged``. A root already saved keeps its
        record. Raises ValueError for a Host's root or a directory holding
        its home, OSError when the decision can't be saved.
        """
        ...

    async def ask_trust(self, prompt: Prompt, subject: str, root: Location, program: ResolvedProgram,
                        workspace: Workspace | None) -> TrustChoice | None:
        """Ask the user (only the user answers) whether to start ``subject``
        (such as "the language server pyright") running ``program`` for the
        untrusted ``root``, warning when ``program.inside``. TRUST, offered
        only with a ``workspace`` that isn't ``too_broad`` and naming its root
        (which may lie above ``root``), saves
        ``trust(workspace.root, PROMPT)`` (if that fails, the user is told
        and it starts this time). C-g is DONT; None when ``prompt`` can't
        ask (unattended). One trust question is asked at a time.
        """
        ...

    async def offer_trust(self, prompt: Prompt, workspace: Workspace) -> TrustOffer | None:
        """Ask the user (only the user answers), as a Workspace is made
        Current, whether to trust the untrusted ``workspace``; TRUST saves
        ``trust(root, PROMPT)``. NOT_NOW (also C-g) leaves each program's
        own ask (``ask_trust``) in place. None, asking nothing, when it is
        trusted already, is ``too_broad``, or ``prompt`` can't ask.
        Raises OSError when TRUST can't be saved.
        """
        ...

    def records(self) -> Mapping[Location, WorkspaceRecord]:
        """Every saved record, as read at start or ``config-reload`` and
        changed by this core since; another kelpye process's changes show
        after a restart or Reload."""
        ...

    @property
    def records_file(self) -> Path | None:
        """Where the records are saved; None when kept in memory only."""
        ...

    async def set_favorite(self, root: Location, favorite: bool) -> WorkspaceRecord:
        """Save whether ``root`` is a favorite. Raises OSError when it can't be saved."""
        ...

    async def visited(self, root: Location) -> WorkspaceRecord:
        """Save now as ``root``'s last visit (the user made it Current). Raises
        OSError when it can't be saved."""
        ...

    def scan(self, roots: Sequence[Location], depth: int) -> AsyncIterator[Location]:
        """Stream the roots of Workspaces found by their markers
        (``workspace.markers``) at or beneath each of ``roots``, at most
        ``depth`` directories down. One listing per directory; it never
        descends into a Workspace it found, a hidden directory,
        ``node_modules`` or a symlink, skips ``too_broad`` directories as
        Workspaces (still descending), and stops after ``MAX_SCAN_FOUND``
        roots or ``MAX_SCAN_DIRS`` listings, or when closed. Unreadable
        directories are skipped. Timed as the span ``workspace.scan``.
        """
        ...

    async def untrust(self, root: Location) -> TrustRecord | None:
        """Remove ``root``'s own saved trust and re-resolve as ``trust``
        does; ``WorkspaceTrustChanged`` is published when ``root`` is no
        longer trusted. Returns the ancestor's record that still covers it
        (untrust that one instead), else None.
        """
        ...
