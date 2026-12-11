"""Commands, Command Middleware and the save Transform Point (CONTEXT.md, ADR 0003)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from pye.interfaces.text.buffer import Buffer
from pye.interfaces.runtime.events import EventId
from pye.interfaces.hosts.location import HostId
from pye.interfaces.ui.embed import EmbedInstance
from pye.interfaces.ui.keymap import Key, Keyboard
from pye.interfaces.ui.prompt import Prompt
from pye.interfaces.ui.style import StyledRun
from pye.interfaces.config.scope import Provenance
from pye.interfaces.text.text import Position, TextEdit
from pye.interfaces.ui.view import Layout, View


class NoClient(Exception):
    """A command needed a Client, but none is attached."""


class Unattended(Exception):
    """A command tried to ask the user for something during a run that
    isn't allowed to: ``Commands.run(..., unattended=True)``, or code acting
    as a labelled owner (``Registrar.child``).
    """


class Region(StrEnum):
    TEXT = "text"
    GUTTER = "gutter"
    MODE_LINE = "mode-line"
    TITLE = "title"  # the View's tab or title row
    EMBED = "embed"


@dataclass(frozen=True, slots=True)
class MouseTarget:
    """What a mouse key hit, as worked out by the core.

    ``pos`` is the nearest Buffer position: on Virtual Text or past the end
    of a line it is the closest real position, and outside the text (mode
    line, title) it is None. ``row`` and ``col`` are cells relative to the
    View's area. ``embed`` is set when the region is EMBED; for an
    ``EmbedBlock``, ``pos`` is the start of its line.
    """

    view: View
    region: Region
    pos: Position | None
    row: int
    col: int
    embed: EmbedInstance | None = None


class Tunnel(Protocol):
    """A loopback port on a Client's machine that leads to a TCP port on a
    Host (CONTEXT.md). Any local program can connect to it.
    """

    @property
    def local_port(self) -> int: ...

    async def close(self) -> None:
        """Stop listening and close its connections. Calling it twice does nothing."""
        ...


class ClientContext(Protocol):
    """One attached Client and its active View."""

    @property
    def view(self) -> View: ...

    @property
    def layout(self) -> Layout: ...

    @property
    def prompt(self) -> Prompt: ...

    @property
    def keyboard(self) -> Keyboard: ...

    def message(self, text: str | Sequence[StyledRun]) -> None:
        """Show ``text`` in the Echo Area. It's cleared by the Client's next input."""
        ...

    @property
    def dark(self) -> bool | None:
        """Whether the Client's desktop prefers a dark appearance, or None if unknown."""
        ...

    def set_clipboard(self, text: str) -> None:
        """Ask the Client to put ``text`` on the system clipboard."""
        ...

    async def read_clipboard(self) -> str | None:
        """The system clipboard's text, or None if it holds no text or more
        than ``MAX_CLIPBOARD_BYTES``. Raises PermissionError when called by
        a labelled owner.
        """
        ...

    async def open_tunnel(self, host: HostId, port: int) -> Tunnel:
        """Open a Tunnel from this Client's machine to ``port`` on the
        loopback interface of ``host``, so a Browser can reach a server
        running there. Each connection to it is carried through the core
        and ``Host.connect_tcp``.

        The Tunnel is owned by the caller and closes when that owner goes
        away or the Client detaches. Raises HostUnavailable, or OSError if
        the Client can't listen.
        """
        ...

    def detach(self, reason: str) -> None:
        """Send ``Exit(reason)`` and end this Client's session. Buffers stay open."""
        ...


class CommandContext(ClientContext, Protocol):
    """One command run.

    It is injected into a parameter annotated ``CommandContext``. ``View``
    and ``Buffer`` parameters receive ``ctx.view`` and ``ctx.view.buffer``.
    """

    @property
    def key(self) -> Key | None:
        """The key that triggered this run, or None if called from code."""
        ...

    @property
    def mouse(self) -> MouseTarget | None:
        """What was clicked, when ``key`` is a mouse key. ``ctx.view`` is
        still the active View; the clicked one is ``mouse.view``.
        """
        ...

    @property
    def prefix(self) -> int | None:
        """The numeric prefix argument (C-u), if one was given."""
        ...

    @property
    def previous_command(self) -> str | None:
        """The last command this Client ran from a key, used by kill-append
        and yank-pop.
        """
        ...

    @property
    def invocation(self) -> EventId:
        """The id of this run's ``CommandInvoked``, which becomes the cause of
        every Event the run triggers.
        """
        ...


@dataclass(frozen=True, slots=True)
class Ask:
    """A marker that makes a parameter interactive, as in
    ``path: Annotated[str, Ask("Find file: ")]``.

    When the argument wasn't passed explicitly, the run asks for it, after
    middleware and just before the command function is called:

    - ``using`` given: ``await using(ctx, label)``.
    - Otherwise, by the parameter's type: ``str`` → ``Prompt.read_text``,
      ``bool`` → ``Prompt.confirm``, ``int`` → the prefix argument, or else
      ``read_text`` parsed as an int.

    ``secret=True`` reads with ``read_text(secret=True)``. The value never
    passes through middleware, events or traces. An explicit secret argument
    is set aside before middleware runs and restored by name afterwards.
    """

    label: str
    using: Callable[[CommandContext, str], Awaitable[Any]] | None = None
    secret: bool = False


@dataclass(frozen=True, slots=True)
class CommandSpec:
    """Built from a function marked with ``@command``.

    Arguments are filled in this order:
    1. Injected: ``CommandContext``, ``View`` and ``Buffer`` parameters.
    2. Explicit ``args``.
    3. ``Ask`` markers.
    4. Parameter defaults.

    A required parameter that is still missing raises TypeError.
    """

    name: str
    doc: str
    fn: Callable[..., Any]
    provenance: Provenance
    shadows: CommandSpec | None = None  # the command of the same name this one replaced


def command[F: Callable[..., Any]](
    name: str | None = None, *, doc: str | None = None
) -> Callable[[F], F]:
    """Mark ``fn`` as a command. The name defaults to ``fn.__name__`` with
    underscores turned into dashes, and the doc defaults to ``fn.__doc__``.

    Marking doesn't register anything; ``PluginApi.register_command`` does.
    """
    raise NotImplementedError


@dataclass(frozen=True, slots=True)
class Invocation:
    """One command run, as middleware sees it. ``args`` are the explicit,
    non-secret arguments. Ask prompting hasn't happened yet, so a
    middleware guard can refuse before the user is asked for anything.

    ``source`` lets a guard apply rules by who is asking, e.g. an allowlist
    for agent sessions. A middleware can't change ``source`` or
    ``unattended``; replacements keep the original values.
    """

    spec: CommandSpec
    args: Mapping[str, Any]
    ctx: CommandContext
    source: str  # the owner whose code started the run; "user" for a key press
    unattended: bool = False


type Next = Callable[[Invocation], Awaitable[Any]]
type Middleware = Callable[[Invocation, Next], Awaitable[Any]]
"""Middleware may inspect or replace the Invocation, refuse it by raising,
or skip ``next``. The last one registered is the outermost.
"""


class Commands(Protocol):
    def get(self, name: str) -> CommandSpec | None: ...

    def all(self) -> Sequence[CommandSpec]: ...

    async def run(
        self, name: str, ctx: CommandContext | None = None, /, *, unattended: bool = False, **args: Any
    ) -> Any:
        """Run the command through the middleware chain.

        - With ``unattended`` set, or when the caller is a labelled owner,
          the run never asks the user for anything: an ``Ask`` parameter
          with no explicit argument, and any ``Prompt`` or ``Keyboard``
          call the command makes, raises ``Unattended``. No command may
          have a parameter named ``unattended``.

        - Each Buffer the run edits gets one Edit Group (see ``Buffer.group``).
        - ``ctx`` defaults to a new run context on the most recently active
          Client. Raises NoClient if none is attached and the command has a
          ``CommandContext``, ``View`` or ``Buffer`` parameter; a command
          with none of these runs without a Client.
        - Publishes ``CommandFailed(cancelled=True)`` and returns None when a
          PromptCancelled ends the run.
        - The command's own exceptions are raised again after ``CommandFailed``
          is published.
        - Raises KeyError for an unknown name.
        """
        ...


type SaveTransform = Callable[[Buffer], Awaitable[Sequence[TextEdit]]]
"""A function for the ``save`` Transform Point. It returns one batch of edits,
which is applied before the Buffer is encoded and written.
"""
