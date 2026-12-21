"""Language Clients: one running language server each, and the registry
that starts, restarts and stops them.

lsprotocol types and their cattrs conversion live behind ``LanguageClient``;
callers pass and get lsprotocol values, never raw JSON.

Lifecycle (``ClientState``): STARTING (spawned, ``initialize`` in flight)
-> RUNNING -> STOPPING (``shutdown``, then ``exit``) -> STOPPED; a crash
restarts it per ``RestartPolicy`` and past that it is FAILED, with an ERROR
notification. A Host lost is FAILED without restarting; it starts again
when the Host reconnects, if it still has documents. A client with no
documents left stops after ``lsp.idle_seconds``. Every state change
publishes ``ClientStateChanged``, caused by what caused the change.

Owners: a client's owner is an unlabelled child of the Plugin, so its
Providers' edits aren't hidden as a labelled owner's
(``providers.labelled_edits``). What the server itself puts on screen
(``window/showMessage``, ``window/showMessageRequest``, progress) is raised
by a child of that owner labelled ``lsp:<server>``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from lsprotocol.types import ApplyWorkspaceEditParams, ServerCapabilities

from kelpye.interfaces.hosts.location import HostId, Location
from kelpye.interfaces.runtime.events import Event, Subscription
from kelpye.interfaces.runtime.extension import Registrar
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import PositionEncoding, Text
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.lang.interfaces.edits import EditReport

SHUTDOWN_SECONDS = 2.0
"""How long ``stop`` waits for the ``shutdown`` reply before sending ``exit``."""
EXIT_SECONDS = 1.0
"""How long after ``exit`` a server has to end before it is killed."""
PROGRESS_DELAY = 1.0
"""Progress shows only once it has lasted this long."""
PROGRESS_INTERVAL = 1.0
"""A progress notification is updated at most this often."""
MAX_REGISTRATIONS = 64
"""The most dynamic registrations a run keeps; more are refused."""
SENT_VERSIONS = 8
"""How many of a document's sent versions ``Sent.text_at`` can give."""


@dataclass(frozen=True)
class Method[P, R]:
    """A request type: its LSP ``name`` and the lsprotocol ``*Response``
    class whose ``result`` field types ``R``."""

    name: str
    response: type


@dataclass(frozen=True, slots=True)
class ClientKey:
    """``root`` comes from the Buffer's effective Workspace
    (``Buffer.workspace_binding``): the nearest root marker from its ``via``
    up to the Workspace's root, else that root, so a file adopted from a
    project shares the project's client. Without one, the Buffer's
    directory for a ``single_file`` server. A file adopted by an open, or
    chosen, whose own markers name an untrusted root outside the Workspace
    is keyed at that root instead. Trust is decided for ``root``."""

    host: HostId
    server: str
    root: Location


class ClientState(StrEnum):
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class ClientStatus:
    """A client as it is now. ``reason``: why it is STOPPED or FAILED.
    ``restarts``: since the last manual start. ``log``: its log Buffer's
    name. ``command``: the resolved argv, None before it was resolved.
    """

    key: ClientKey
    state: ClientState
    reason: str | None
    pid: int | None
    restarts: int
    documents: int
    log: str
    command: tuple[str, ...] | None


@dataclass(frozen=True, kw_only=True)
class ClientStateChanged(Event):
    """``scope`` is ``directory(key.root)``'s path."""

    status: ClientStatus


@dataclass(frozen=True, slots=True)
class Sent:
    """A Buffer as the server was last sent it: ``version`` and ``text``.
    ``earlier``: (version, text) sent before it, oldest first, at most
    ``SENT_VERSIONS - 1``."""

    version: int
    text: Text
    earlier: tuple[tuple[int, Text], ...] = ()

    def text_at(self, version: int) -> Text | None:
        """The text sent as ``version``; None if it is no longer kept."""
        if version == self.version:
            return self.text
        return next((t for v, t in self.earlier if v == version), None)


@dataclass(frozen=True, slots=True)
class Expected:
    """A command expects the server's edits: they are confirmed in ``view``."""

    view: View | None


type ApplyEdit = Callable[[ApplyWorkspaceEditParams, Expected | None], Awaitable[EditReport]]
"""Applies a server's ``workspace/applyEdit``; ``Expected`` None when no
command expects it."""


class LanguageClient(Protocol):
    """Handlers and listeners registered while a run is RUNNING (by a
    Feature) end with that run."""

    key: ClientKey
    capabilities: ServerCapabilities | None
    encoding: PositionEncoding
    """The server's choice from what ``initialize`` offered (UTF-32, UTF-8,
    UTF-16); UTF-16 when it chose none."""

    @property
    def status(self) -> ClientStatus: ...

    async def request[P, R](self, method: Method[P, R], params: P, *, flush: Buffer | None) -> R:
        """Send ``params`` and return the converted result. With ``flush``,
        that Buffer's pending changes are sent first. Timed as an
        ``lsp.request`` span labelled with the method (``textDocument.hover``;
        ``other`` for a method lsprotocol doesn't know). Raises RpcError for
        an error response or a result that doesn't convert, ConnectionLost
        once the server is gone.
        """
        ...

    def notify(self, method: str, params: object) -> None:
        """Send a notification; ``params`` is an lsprotocol value or None."""
        ...

    def on_notification[T](self, method: str, params: type[T], fn: Callable[[T], None]) -> None:
        """Call ``fn`` with each ``method`` notification's params converted to
        ``T``; ones that don't convert are logged and dropped."""
        ...

    def on_request[T](self, method: str, params: type[T], fn: Callable[[T], Awaitable[object]]) -> None:
        """Answer the server's ``method`` requests: ``fn`` gets the params
        converted to ``T`` (InvalidParams when they don't) and returns an
        lsprotocol value or None."""
        ...

    def on_apply_edit(self, fn: ApplyEdit) -> None:
        """Apply the server's ``workspace/applyEdit`` requests with ``fn``,
        one at a time. One no command expects is refused while another
        such waits. A cancelled request doesn't stop an apply. Without
        one they aren't applied."""
        ...

    def options(self, method: str, buffer: Buffer | None = None) -> object | None:
        """The server's options for ``method``: its static capability (an
        lsprotocol ``*Options``, empty for ``true``), else a live dynamic
        registration's (``*RegistrationOptions``) whose selector covers
        ``buffer`` (None: any). None when unsupported."""
        ...

    def on_registrations(self, fn: Callable[[], None]) -> Subscription:
        """Call ``fn`` after this run's dynamic registrations change."""
        ...

    def sent(self, buffer: Buffer) -> Sent | None:
        """``buffer`` as last sent in this run; None when it isn't open with it."""
        ...

    def expecting_edits(self, view: View | None) -> AbstractContextManager[list[EditReport]]:
        """While open, the server's ``workspace/applyEdit`` requests belong to
        a command run in ``view``: they are applied in the context (Edit
        Group, provenance) of the code that opened it, and their reports
        are added to the list it gives."""
        ...


class NotStartedReason(StrEnum):
    NO_ROOT = "no-root"  # no marker, no Workspace, not single_file
    UNTRUSTED_DECLINED = "untrusted-declined"  # the user said don't (or cancelled) this session
    NO_CLIENT_TO_ASK = "no-client-to-ask"  # untrusted, and no Client shows the Buffer to ask in
    UNKNOWN_SERVER = "unknown-server"  # not in lsp.servers
    NOT_FOUND = "not-found"  # the program isn't on the Host
    EXCLUDED_TYPE = "excluded-type"  # not a file Buffer Type (an owned type)
    MASKED = "masked"  # a secret's Buffer
    NO_LOCATION = "no-location"  # not a file's Buffer
    LONE_CR = "lone-cr"  # holds a lone \r, which servers read as a line break


@dataclass(frozen=True, slots=True)
class NotStarted:
    """``root``: the client's root, once it was found."""

    server: str
    reason: NotStartedReason
    detail: str | None = None
    root: Location | None = None


type Feature = Callable[[LanguageClient, Registrar], None]
"""Called each time a client becomes RUNNING, with a Registrar at
``directory(key.root)`` owned by the client; it is closed when that run
ends, taking what the Feature registered (Providers, Subscriptions) with it.
"""


class Clients(ABC):
    """The ``Clients`` Service: every Language Client of this process."""

    @abstractmethod
    def all(self) -> Sequence[ClientStatus]:
        """Every client, STOPPED and FAILED ones included, oldest first."""

    @abstractmethod
    def explain(self, buffer: Buffer) -> Sequence[ClientKey | NotStarted]:
        """For each server ``lsp.language_servers`` names for ``buffer``, in
        that order: the client it is open with, or why it isn't."""

    @abstractmethod
    def for_buffer(self, buffer: Buffer) -> Sequence[LanguageClient]:
        """The RUNNING clients ``buffer`` is open with."""

    @abstractmethod
    async def start(self, server: str, buffer: Buffer, view: View | None) -> ClientKey | NotStarted:
        """Open ``buffer`` with ``server``, starting its client if needed. In
        an untrusted Workspace this asks the user in ``view``'s Client even
        if they declined before. Raises KeyError for a server not in
        ``lsp.servers``."""

    @abstractmethod
    async def stop(self, key: ClientKey) -> None:
        """``shutdown``, then ``exit`` after ``SHUTDOWN_SECONDS``, then kill
        after ``EXIT_SECONDS``. Its documents stay unopened until a restart."""

    @abstractmethod
    async def restart(self, key: ClientKey) -> None:
        """Stop if running, then start with its documents; resets the crash
        backoff."""

    @abstractmethod
    def add_feature(self, feature: Feature) -> Subscription:
        """Run ``feature`` for every client that is RUNNING now or later,
        until cancelled. Cancelling leaves current runs' registrations."""
