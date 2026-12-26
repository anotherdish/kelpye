"""Commands, Command Middleware and the save Transform Point (CONTEXT.md)."""

from __future__ import annotations

import functools
import inspect
import types
import typing
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal, Protocol, overload

from kelpye.interfaces.runtime.activity import Activity
from kelpye.interfaces.runtime.declaration import (
    ASKED,
    AbstractCommand,
    CommandRef,
    Runnable,
    check_command_name,
    make_mark,
    source_of,
)
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.buffer_type import BufferType
from kelpye.interfaces.runtime.events import EventId
from kelpye.interfaces.hosts.location import HostId
from kelpye.interfaces.hosts.workspace import Workspace
from kelpye.interfaces.ui.keymap import ArgValue, Key, Keyboard, KeySequence
from kelpye.interfaces.ui.prompt import Prompt
from kelpye.interfaces.ui.notification import Ack, Body, Level, Notification
from kelpye.interfaces.config.scope import At, Provenance
from kelpye.interfaces.text.text import Position, TextEdit
from kelpye.interfaces.ui.view import Layout, View, ViewId

if TYPE_CHECKING:
    import asyncio

    from kelpye.interfaces.ui.client import ClientId, Frame


class NoClient(Exception):
    """A command needed a Client, but none is attached."""


class Unattended(Exception):
    """A command tried to ask the user for something during a run that
    whose caller chose to have nobody to ask: ``Commands.run(...,
    unattended=True)`` and the runs started inside it, except runs from
    user input.
    """


class UnavailableRule(StrEnum):
    """Why a Command is unavailable (``Commands.unavailable``)."""

    APPLIES_TO = "applies-to"
    """The Command applies to Buffer Types (``@command(applies_to=...)``)
    and the Buffer Type at hand is none of them, or there is none."""
    INACTIVE = "inactive"
    """The Command is for Activities (``@command(during=...)``) and none of
    them has a live run."""
    DISABLED = "disabled"
    """``commands.disabled`` names it there."""


@dataclass(frozen=True, slots=True)
class Unavailable:
    """Why ``command`` can't run somewhere (``Commands.unavailable``).

    ``provenance`` is what made it unavailable: for ``APPLIES_TO`` and
    ``INACTIVE`` the Command's own (``CommandSpec.provenance``), for
    ``DISABLED`` where
    the name in ``commands.disabled`` came from, its Scope and who set it
    (``Resolved.keys``).
    """

    command: str
    rule: UnavailableRule
    provenance: Provenance


class CommandUnavailable(Exception):
    """A run of a Command that isn't available where it would run
    (``Commands.run``): ``unavailable`` says why, ``view`` is the View it
    was checked at (None: with no View). The message names the Command,
    the rule and who set it.
    """

    def __init__(self, unavailable: Unavailable, view: ViewId | None) -> None:
        u = unavailable
        where = f" at View {view}" if view is not None else ""
        super().__init__(f"{u.command} is unavailable{where}: {u.rule}, set by {u.provenance.source}")
        self.unavailable = unavailable
        self.view = view


class MouseRegion(StrEnum):
    TEXT = "text"
    MODE_LINE = "mode-line"


@dataclass(frozen=True, slots=True)
class MouseTarget:
    """What a mouse key hit, as worked out by the core.

    ``pos`` is the nearest Buffer position: on Virtual Text or past the end
    of a line it is the closest real position, on an ``EmbedBlock`` the
    start of its line, and on the mode line None. ``row`` and ``col`` are
    cells relative to the View's area.
    """

    view: View
    region: MouseRegion
    pos: Position | None
    row: int
    col: int


class Tunnel(Protocol):
    """A loopback port on a Client's machine that leads to a TCP port on a
    Host (CONTEXT.md). Any local program on the Client's machine can
    connect to it, as with ``ssh -L``.
    """

    @property
    def local_port(self) -> int:
        """The port the Client listens on, at ``127.0.0.1``."""
        ...

    @property
    def host(self) -> HostId: ...

    @property
    def port(self) -> int:
        """The port on ``host`` that connections lead to."""
        ...

    @property
    def owner(self) -> str:
        """The name of the owner that opened it."""
        ...

    async def close(self) -> None:
        """Stop listening and reset its connections. Calling it twice does nothing."""
        ...


class ClientContext(Protocol):
    """One attached Client and its active View."""

    @property
    def client_id(self) -> ClientId:
        """Raises NoClient without a Client."""
        ...

    @property
    def client_name(self) -> str:
        """``Hello.client_name``: self-reported, for display. Raises
        NoClient without a Client.
        """
        ...

    @property
    def window_focused(self) -> bool:
        """Whether this Client's window has the desktop's keyboard focus, as it
        last said; True until it says. Raises NoClient without a Client."""
        ...

    @property
    def frame(self) -> Frame | None:
        """The newest Frame built for this Client, before the Wire's
        text-safety rules. None before the first.
        """
        ...

    @overload
    async def submit[R](self, command: Runnable[R], *, view: View | None = None) -> asyncio.Future[R | None]: ...
    @overload
    async def submit(
        self, command: str, args: Mapping[str, ArgValue] | None = None, *, view: View | None = None
    ) -> asyncio.Future[Any]: ...
    async def submit(
        self, command: Any, args: Mapping[str, ArgValue] | None = None, *, view: View | None = None
    ) -> asyncio.Future[Any]:
        """Queue a run of ``command`` with ``args`` as this Client's input,
        after any input already waiting. It behaves like a key bound to
        ``command`` with those ``args``, attributed to the current actor as
        ``Keyboard.feed`` is:

        - It takes Pending Arguments only when this actor left them, and
          clears another actor's.
        - An ``Ask`` it needs asks on this Client, labelled with the
          actor's Owner Label; it isn't unattended.
        - The Cause in effect becomes its ``CommandInvoked``'s Cause.
        - ``view`` (default: the active View when its turn comes) is its
          target. Whether it is focused follows
          ``core_settings.AGENT_FOCUS`` for an Agent Session; otherwise it
          isn't.
        - It ends a Transient Keymap as a key that isn't its own does
          (``"other-key"``). It doesn't end Pass-through and isn't dropped
          by it, since it names a command, not a key.
        - While a prompt only the user's typing can answer is active, it is
          dropped and the Future is cancelled.

        Returns once the input has been handled: the run has finished or is
        waiting for the user. The Future has the run's result or exception;
        it is cancelled if the run was (its ``CommandFailed`` has
        ``cancelled`` set, as after C-g), and still pending while the run
        waits for the user. Cancelling ``submit`` before its run starts
        withdraws the input; once the run has started, cancelling
        ``submit`` or the Future doesn't affect the run. Called from a
        run started by this Client's input, it returns at once, as ``feed``
        does.

        Raises KeyError for an unknown command, ValueError for a View not
        in this Client's Layout, PermissionError while a secret prompt is
        active and the actor is an Agent Session, and RuntimeError when
        ``MAX_PENDING_INPUTS`` inputs are already queued on this Client or
        after it detaches.
        """
        ...

    @property
    def view(self) -> View:
        """The Client's active View, read live (``layout.active``)."""
        ...

    @property
    def workspace(self) -> Workspace | None:
        """The Client's Current Workspace: the project the user is working
        in, the default root of new terminals, Agent Sessions, annotation
        paths and searches that don't start at the Buffer's effective
        Workspace (``Workspaces.working_root``). It grants nothing,
        so it may be untrusted. Set as the Client attaches to
        ``Workspaces.discover(Hello.cwd)``; while None, the first file
        Buffer focused in the Client that lies in a Workspace fills
        it. Otherwise only ``set_workspace`` changes it: opening files,
        navigating and Visits never do. Each change publishes
        ``CurrentWorkspaceChanged``. Raises NoClient without a Client.
        """
        ...

    def set_workspace(self, workspace: Workspace) -> None:
        """Make ``workspace`` the Current Workspace (``CurrentReason.CHOSEN``)."""
        ...

    @property
    def layout(self) -> Layout: ...

    @property
    def prompt(self) -> Prompt: ...

    @property
    def keyboard(self) -> Keyboard: ...

    def notify(
        self,
        body: Body,
        level: Level = Level.INFO,
        *,
        title: str | None = None,
        key: str | None = None,
        ack: Ack | None = None,
    ) -> Notification:
        """``Notifications.notify`` with ``client`` this Client, so "Wrote x"
        from a command is an INFO in its Echo Area until its next input.
        Raises NoClient without a Client.
        """
        ...

    @property
    def dark(self) -> bool | None:
        """Whether the Client's desktop prefers a dark appearance, or None
        if unknown. It follows the desktop as it changes, each change
        publishing ``AppearanceChanged``.
        """
        ...

    def set_clipboard(self, text: str) -> None:
        """Ask the Client to put ``text`` on the system clipboard."""
        ...

    async def wait_for_user[T](self, waiting: Awaitable[T]) -> T:
        """Await ``waiting``, which the user will finish with later input
        (accepting a path they edit in a float, say), as a prompt's answer
        is awaited: this Client's input isn't held back until the run ends,
        and C-g cancels the run. Raises Unattended in an unattended run,
        and NoClient without a Client.
        """
        ...

    async def read_clipboard(self) -> str | None:
        """The system clipboard's text, its CRLFs as ``\\n``, or None if it
        holds no text or more than ``MAX_CLIPBOARD_BYTES``.
        """
        ...

    async def open_tunnel(self, host: HostId, port: int) -> Tunnel:
        """Open a Tunnel from this Client's machine to ``port`` on the
        loopback interface of ``host``, so a web browser can reach a server
        running there, typically at ``http://127.0.0.1:{local_port}``. Each
        connection to it is carried through the core and
        ``Host.connect_tcp`` (see ``ui/client.py``).

        Any program on the Client's machine, and a web page there through
        DNS rebinding, can reach the forwarded port while the Tunnel is
        open, so open one only for a server meant to be reached that way.

        The Tunnel is owned by the caller and closes when that owner goes
        away, the Client detaches or the Host closes. Raises ValueError for
        a port outside 1-65535, HostUnavailable, or OSError if the Client
        can't listen, doesn't answer within ``TUNNEL_LISTEN_SECONDS``, or
        already has ``MAX_TUNNELS``.
        """
        ...

    def detach(self, reason: str) -> None:
        """Send ``Exit(reason)`` and end this Client's session. Buffers stay open."""
        ...


class CommandContext(ClientContext, Protocol):
    """One command run.

    It is injected into a parameter annotated ``CommandContext``. ``View``
    and ``Buffer`` parameters receive ``ctx.view`` and ``ctx.view.buffer``.
    Here ``view`` is fixed for the run: the View the run targets, even if
    focus moves while it runs. In a run without a Client (``has_client``
    False) the ``ClientContext`` members raise NoClient.
    """

    @property
    def has_client(self) -> bool:
        """Whether the run has a Client, and so a ``view``."""
        ...

    @property
    def key(self) -> Key | None:
        """The key that triggered this run, or None if called from code or
        from committed text."""
        ...

    @property
    def keys(self) -> KeySequence:
        """The whole key sequence that ran this, ``()`` from code."""
        ...

    @property
    def text(self) -> str | None:
        """What the input typed: ``key.text``, or committed text. This is
        what a Keymap default (self-insert) inserts."""
        ...

    @property
    def pending(self) -> Mapping[str, ArgValue]:
        """Every Pending Argument this run took as it started from input
        (see ``Keyboard.pend``), whether or not a ``PendingArg`` parameter
        used it. Empty for a run from code."""
        ...

    @property
    def mouse(self) -> MouseTarget | None:
        """What was clicked, when ``key`` is a mouse key. ``ctx.view`` is
        still the active View; the clicked one is ``mouse.view``.
        """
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

    @property
    def unattended(self) -> bool:
        """Nobody can be asked in this run (``Commands.run(unattended=True)``,
        or a run started from one): ``Prompt`` methods raise ``Unattended``.
        A command that would ask can return a result for its caller instead,
        e.g. a list of choices for an agent. ``Invocation.unattended`` is the
        same value.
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
      ``bool`` → ``Prompt.confirm``, ``int`` → ``read_text`` parsed as an
      int. Combine it with ``PendingArg`` to take a count when one is
      pending and ask otherwise.

    ``secret=True`` reads with ``read_text(secret=True)``. The value never
    passes through middleware, events or traces. An explicit secret argument
    is set aside before middleware runs and restored by name afterwards.

    ``register_command`` raises ValueError for an ``Ask`` on a parameter
    whose type it can't ask for without ``using``, or whose annotations
    ``typing.get_type_hints`` can't resolve. An answer to an ``int`` Ask
    that doesn't parse raises ValueError from the run.
    """

    label: str
    using: Callable[[CommandContext, str], Awaitable[Any]] | None = None
    secret: bool = False


@dataclass(frozen=True, slots=True)
class PendingArg:
    """A marker that fills a parameter from the Pending Argument ``name``
    (default: the parameter's name) when the run starts from input, as in
    ``count: Annotated[int, PendingArg()] = 1``. A pending value of the
    wrong type is ignored (``bool`` doesn't count as ``int``).

    ``register_command`` raises ValueError unless the parameter's type is
    ``str``, ``int`` or ``bool``, optionally ``| None``.
    """

    name: str | None = None


@dataclass(frozen=True, slots=True)
class RootArg:
    """Marks the parameter naming the directory a run works in, an absolute
    path on the Current Workspace's Host: ``cwd: Annotated[str, RootArg()] = ""``.
    ``workspace-open`` passes the Workspace it opened to
    ``workspace.open_command`` there.

    ``register_command`` raises ValueError unless the parameter is a ``str``,
    optionally ``| None``, that can be passed by name, and the only one marked.
    """


@dataclass(frozen=True, slots=True)
class CommandSpec:
    """Built from a function marked with ``@command``, or an
    ``AbstractCommand`` and the function that ``@implements`` it.

    Arguments are filled in this order:
    1. Injected: ``CommandContext``, ``View`` and ``Buffer`` parameters.
    2. Explicit ``args``: those passed by the caller, then a binding's.
    3. ``PendingArg`` markers, for a run from input.
    4. ``Ask`` markers.
    5. Parameter defaults.

    An explicit argument for an injected parameter, or a required parameter
    that is still missing, raises TypeError.

    ``params`` is ``fn``'s parameters, classified once at registration:
    what runs fill and the arguments a Command advertises. Read them here,
    never from ``fn``'s annotations, which may name types that only resolve
    while the registering code runs.
    """

    name: str
    doc: str
    fn: Callable[..., Any]
    provenance: Provenance
    params: tuple[CommandParam, ...]
    command: CommandRef[..., Any]  # what a binding or a run names
    label: str | None = None  # a short name for which-key and key-describe
    shadows: CommandSpec | None = None  # the implementation this one overrides
    consequence: str = ""  # its Permission's line for an agent's ask (agent_permissions.HasPermission): the mark's, else doc's first line
    applies_to: tuple[BufferType, ...] = ()  # the mark's; () applies everywhere (Commands.unavailable)
    jump: bool = False  # the mark's
    during: tuple[Activity, ...] = ()  # the mark's; () is available whatever runs (Commands.unavailable)
    internal: bool = False  # the mark's

    @property
    def declaration(self) -> AbstractCommand[..., Any] | None:
        """What ``fn`` implements; None for a plain ``@command``."""
        return self.command if isinstance(self.command, AbstractCommand) else None

    @property
    def declared_at(self) -> str | None:
        """``file:line`` of the declaration ``fn`` implements, if any."""
        return self.declaration.defined_at if self.declaration is not None else None

    @property
    def defined_at(self) -> str | None:
        """``file:line`` of the command's function, or None when it has no source."""
        return source_of(self.fn)

    @property
    def source_lines(self) -> tuple[str, ...]:
        """For displays: where to read it, the declaration first."""
        found = ((("Declared at", self.declared_at), ("Implemented at", self.defined_at)) if self.declaration is not None
                 else (("Defined at", self.defined_at),))
        return tuple(f"{what} {where}" for what, where in found if where is not None)


type Injected = Literal["ctx", "view", "buffer"]


@dataclass(frozen=True, slots=True)
class CommandParam:
    """One parameter of a Command function, as runs fill it (``CommandSpec``).

    ``type`` is the annotation without ``Annotated``: None when there is
    none, or when ``typing.get_type_hints`` can't resolve it. ``inject`` is
    set for a ``CommandContext``, ``View`` or ``Buffer`` annotation. ``ask``
    and ``pending`` come from the first ``Ask`` and ``PendingArg`` markers,
    ``pending`` holding the Pending Argument's name; ``root`` is whether it
    has a ``RootArg`` marker. ``keyword`` is False for
    a parameter that can't be passed by name (positional-only, ``*args``,
    ``**kwargs``).
    """

    name: str
    type: Any
    inject: Injected | None = None
    ask: Ask | None = None
    pending: str | None = None
    has_default: bool = False
    keyword: bool = True
    root: bool = False
    default: Any = None  # with ``has_default``

    @property
    def optional(self) -> bool:
        """A run can start without it: it has a default, an Ask or a PendingArg."""
        return self.has_default or self.ask is not None or self.pending is not None

    @property
    def scalar(self) -> type | None:
        """``str``, ``int`` or ``bool`` when ``type`` is one of them,
        optionally ``| None``; else None."""
        hint = self.type
        if typing.get_origin(hint) in (typing.Union, types.UnionType):
            args = [a for a in typing.get_args(hint) if a is not type(None)]
            hint = args[0] if len(args) == 1 else None
        return hint if hint in (str, int, bool) else None


class Command[R](CommandRef[..., R]):
    """A Command declared and implemented in one function, what ``@command``
    returns: bind it, run it or register it. Calling it calls the function.
    It can't be overridden; an ``AbstractCommand`` can."""

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self.fn(*args, **kwargs)

    def __get__(self, instance: object, owner: type | None = None) -> Command[R]:
        """As a method: the Command of the bound method."""
        return self if instance is None else Command(self.mark, self.fn.__get__(instance, owner))

    @functools.cached_property
    def signature(self) -> inspect.Signature:
        """The arguments a caller may give, by name: not the injected ones,
        and those a run can fill itself may be left out."""
        from kelpye.implementations.core.params import command_params

        return inspect.Signature([
            inspect.Parameter(p.name, inspect.Parameter.KEYWORD_ONLY, annotation=Any if p.type is None else p.type,
                              default=p.default if p.has_default else ASKED if p.optional else inspect.Parameter.empty)
            for p in command_params(self.fn) if p.inject is None and p.keyword])


class _Make(Protocol):
    @overload
    def __call__[R](self, fn: Callable[..., Coroutine[Any, Any, R]], /) -> Command[R]: ...
    @overload
    def __call__[R](self, fn: Callable[..., R], /) -> Command[R]: ...


def command(
    name: str | None = None, *, doc: str | None = None, label: str | None = None, consequence: str | None = None,
    applies_to: BufferType | Sequence[BufferType] = (), jump: bool = False,
    during: Activity | Sequence[Activity] = (), internal: bool = False,
) -> _Make:
    """Make ``fn`` a ``Command``, used as ``@command()`` or ``@command("name")``.

    The name defaults to ``fn.__name__`` with underscores turned into
    dashes, and must match ``[a-z0-9][a-z0-9.-]*`` (ValueError otherwise).
    The doc defaults to ``inspect.getdoc(fn) or ""``. ``label`` is a short
    name shown for the command's keys in which-key and key-describe (at
    most ``MAX_LABEL`` characters, no control characters, else
    ValueError); without one they show the doc's first line. Bindings have
    no label of their own. ``consequence`` is the one line an
    agent's ask shows for the command's Permission (``runtime/agent_permissions.py``), at
    most ``agent_permissions.MAX_CONSEQUENCE`` characters with no control characters,
    else ValueError; without one the ask shows the doc's first line.
    ``applies_to`` is the Buffer Types the command is for, one or a
    sequence, kept as a tuple: it is available only on a View whose
    Buffer's type is one of them or descends from one
    (``Commands.unavailable``), e.g. a tab bar's click command. Anything
    but Buffer Types raises TypeError. A name that is an Agent Tool's
    refuses ``register_command`` (ValueError). A non-str ``name``, as from
    a bare ``@command``, raises TypeError. ``jump``: running it may move the
    cursor far (e.g. go to a definition), so a jump list records where the
    View was before it if its Buffer or cursor changed. ``during`` is the
    Activities the command is for, one or a sequence: it is available only
    while one of them has a live run (``Commands.unavailable``), e.g. a
    walkthrough's next step; anything but Activities raises TypeError.
    ``internal`` marks plumbing a binding runs (a click handler, a key
    dispatcher): it is left out of ``command-execute``'s and the commands
    picker's candidates and of ``agent-commands-list``, yet runs by name and
    shows in key-describe, which-key and ``command-describe``. Its name has
    ``--`` after its prefix (``bufferline--click``); ``internal`` and a
    ``--`` in the name disagreeing raises ValueError.

    This doesn't register anything; ``PluginApi.register_command`` does.
    """
    make = make_mark(name, label, consequence, applies_to, jump, during, internal)

    def to_command(fn: Callable[..., Any]) -> Command[Any]:
        cmd_name = check_command_name(name if name is not None else fn.__name__.replace("_", "-"))
        return Command(make(cmd_name, doc if doc is not None else inspect.getdoc(fn) or ""), fn)

    return to_command


@dataclass(frozen=True, slots=True)
class Invocation:
    """One command run, as middleware sees it. ``args`` are the explicit,
    non-secret arguments. Ask prompting hasn't happened yet, so a
    middleware guard can refuse before the user is asked for anything.

    ``source`` lets a guard apply rules by who is asking, e.g. an allowlist
    for agent sessions. A middleware may replace the Invocation to change
    ``args`` only: ``next`` raises ValueError if ``spec``, ``ctx``,
    ``source`` or ``unattended`` differ from the original, so middleware
    can't redirect a run, or its restored secret arguments, to another
    function.
    """

    spec: CommandSpec
    args: Mapping[str, Any]
    ctx: CommandContext
    source: str  # the actor that started the run; for input, the input's actor ("user" when typed)
    unattended: bool = False  # as the caller chose (Commands.run)


type Next = Callable[[Invocation], Awaitable[Any]]
type Middleware = Callable[[Invocation, Next], Awaitable[Any]]
"""Middleware may inspect or replace the Invocation, refuse it by raising,
or skip ``next``. The last one registered is the outermost.
"""


class Commands(Protocol):
    def get(self, name: str) -> CommandSpec | None: ...

    def all(self) -> Sequence[CommandSpec]: ...

    def unavailable(self, name: str | CommandRef[..., Any], at: At = None) -> Unavailable | None:
        """Why ``name`` can't run at ``at`` (see ``At``), or None when it
        can. Checked in this order:

        1. ``APPLIES_TO``: the Command has ``applies_to`` and the Buffer
           Type at ``at`` ``is_a`` none of them. That type is a View's or
           Buffer's Buffer's type, or a BufferType itself; a Location or
           None has none, so such a Command is unavailable there.
        2. ``INACTIVE``: the Command has ``during`` and none of those
           Activities has a live run, wherever ``at`` is.
        3. ``DISABLED``: ``commands.disabled`` at ``at`` (a merged
           Setting) names it; the provenance is
           ``resolve(COMMANDS_DISABLED, at).keys[name]``.

        Displays hide unavailable Commands (M-x, which-key through
        ``KeyResolver.describe``, ``agent-commands-list``), and running one
        raises ``CommandUnavailable`` (``run``). Displays check at the
        run's target View (``ctx.view``), never a prompt View. Bindings are
        unaffected: a key bound to one still wins its layer and fails when
        run. Raises KeyError for an unknown name.
        """
        ...

    @overload
    async def run[R](
        self, command: Runnable[R], /, *, view: View | None = None, unattended: bool = False, chosen: bool = False,
    ) -> R | None: ...
    @overload
    async def run(
        self, name: str, /, *, view: View | None = None, unattended: bool = False, chosen: bool = False,
        **args: Any
    ) -> Any: ...
    async def run(self, command: Any, /, *, view: View | None = None, unattended: bool = False,
                  chosen: bool = False, **args: Any) -> Any:
        """Run the command through the middleware chain.

        Who runs it:

        - The function runs as the Plugin that registered it: what it
          creates is owned by that Plugin, it may change that Plugin's
          read-only Buffers, and its Span is that Plugin's cost.
        - The run's ``source`` is the actor that asked (see
          ``runtime/extension.py``), the input's actor for a key press
          (``"user"`` when typed, see ``Keyboard.feed``), and is the
          ``source`` of the run's Events. A labelled source's Owner Label
          prefixes the messages and prompts the run shows (see
          ``Registrar.child``).
        - With ``unattended`` set, the run, and any run started inside it
          except from user input, never asks the user for anything: an
          ``Ask`` parameter with no explicit argument, and any ``Prompt`` or
          ``Keyboard`` asking call the command makes, raises ``Unattended``.
          This is the caller's choice, e.g. a caller with nobody to ask
          that has to fail fast instead of waiting. No command may have a parameter
          named ``unattended`` or ``chosen``.

        Agent Permissions (``runtime/agent_permissions.py``): when the source is an Agent
        Session, a run not nested in another run is checked against its
        Permission before middleware runs, and so is a nested run with ``chosen``
        set. A dispatcher (M-x, ex commands, command pickers, repeat) sets
        ``chosen`` for a Command it didn't hard-code, and asks for that
        Command with ``answerer`` set to its own run's source. A refusal
        raises ``PermissionDenied`` after ``CommandFailed`` is published.

        Availability (``unavailable``): the same runs, whatever their
        source, are checked for availability after ``CommandInvoked`` and
        before the Permission check, so an unavailable Command never asks
        the user. It is checked at the View under the pointer for a mouse
        key, else at the run's target ``view``, else with no View (a run
        without a Client). An unavailable one raises ``CommandUnavailable``
        after ``CommandFailed`` is published, and its function and
        middleware don't run.

        Where it runs: ``view`` is the View the run targets, on the Client
        whose Layout holds it; by default the most recently active Client's
        active View. Raises NoClient if no Client is attached and the
        command has a ``View`` or ``Buffer`` parameter; a command with
        neither runs without a Client. A ``CommandContext`` parameter is
        always given: with no Client, reading its ``view``, ``layout``,
        ``prompt`` or ``keyboard`` (or ``message`` ...) raises NoClient, so a
        command can check ``ctx.has_client`` and answer an agent without
        one. Raises ValueError for a closed ``view``.

        Order and results:

        - A run from code not nested in another starts once the Events
          published before it have been delivered to sync callbacks, so
          state a Plugin keeps from Events is current when the command
          reads it (input runs after the previous input's drain).
        - ``CommandInvoked`` is published before middleware runs. A nested
          run's ``CommandInvoked`` has the outer run's as its cause.
        - The run edits each Buffer in at most one Edit Group (see
          ``Buffer.group``); nested runs in the same task join it. Edits made
          before a failure or cancel are kept as that group.
        - A PromptCancelled, or C-g cancelling the run's task, publishes
          ``CommandFailed(cancelled=True)`` and returns None.
        - Any other exception, including a middleware refusal, is raised
          again after ``CommandFailed`` is published.
        - Returns after the run's Events have been delivered to sync
          callbacks, unless called during a drain (see runtime/events.py).
        - Raises KeyError for an unknown name.
        """
        ...


type SaveTransform = Callable[[Buffer], Awaitable[Sequence[TextEdit]]]
"""A function for the ``save`` Transform Point. It returns one batch of edits,
which is applied before the Buffer is encoded and written.
"""
