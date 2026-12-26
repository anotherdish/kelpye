"""The command registry and command runs: middleware chain, Ask and
injection (WP2, commands and keys).

Runs from code and from input share one path. A run from input carries
the keys that ran it, its binding, the Pending Arguments it took and its
actor.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import types
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from kelpye.implementations.core.agent_permissions import Use, approval, consequence_line
from kelpye.implementations.core.edits import edit_scope
from kelpye.implementations.core.owners import (
    STACK_ORDER,
    Owner,
    actor,
    check_may_ask,
    command_body,
    command_function,
    in_command,
    is_unattended,
    run_as,
    running,
    unattended_ctx,
)
from kelpye.implementations.core.params import command_params, implementation_params
from kelpye.interfaces import core_settings
from kelpye.interfaces.config.scope import GLOBAL, GLOBAL_PATH, At, Provenance
from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.agent_permissions import ATTACH, PermissionInfo, PermissionKind
from kelpye.interfaces.runtime.command import (
    Command,
    CommandParam,
    CommandSpec,
    CommandUnavailable,
    Invocation,
    Middleware,
    NoClient,
    Unavailable,
    UnavailableRule,
)
from kelpye.interfaces.runtime.declaration import AbstractCommand, CommandRef, as_call, implemented_by
from kelpye.interfaces.runtime.events import CommandCompleted, CommandFailed, CommandInvoked, EventId
from kelpye.interfaces.text.buffer_type import BufferType
from kelpye.interfaces.ui.keymap import ArgValue, Bound, Key, KeySequence
from kelpye.interfaces.ui.notification import Ack, Body, Level, Notification
from kelpye.interfaces.ui.prompt import Candidate, PromptCancelled
from kelpye.interfaces.ui.view import View

if TYPE_CHECKING:
    from kelpye.implementations.core.clients import ClientState
    from kelpye.implementations.core.core import Core
    from kelpye.implementations.core.view import ViewImpl
    from kelpye.interfaces.runtime.command import MouseTarget
    from kelpye.interfaces.ui.client import ClientId, Frame

log = logging.getLogger("kelpye.commands")

KEYBOARD_QUIT = "kelpye: keyboard-quit"
"""The message of the CancelledError with which C-g cancels a command's task."""


@dataclass(eq=False, slots=True)
class _Entry:
    base: CommandSpec  # without ``shadows``
    owner: Owner
    signature: inspect.Signature


def _params(fn: Callable[..., Any], declaration: AbstractCommand[..., Any] | None
            ) -> tuple[inspect.Signature, tuple[CommandParam, ...]]:
    sig = inspect.signature(fn)
    for reserved in ("unattended", "chosen"):
        if reserved in sig.parameters:
            raise ValueError(f"a command can't have a parameter named {reserved!r}")
    params = command_params(fn) if declaration is None else implementation_params(declaration, fn)
    for p in params:
        if p.pending is not None and p.scalar is None:
            raise ValueError(f"a PendingArg parameter is str, int or bool, not {p.type!r}: {p.name!r}")
        if p.ask is not None and p.ask.using is None and p.type not in (str, bool, int):
            raise ValueError(f"can't ask for {p.name!r} of type {p.type!r} without using=")
        if p.root and (p.scalar is not str or not p.keyword):
            raise ValueError(f"a RootArg parameter is a str passed by name, not {p.type!r}: {p.name!r}")
    if sum(p.root for p in params) > 1:
        raise ValueError("a command has at most one RootArg parameter")
    return sig, params


class CommandRegistry:
    """Implements ``Commands``."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self._stacks: dict[str, list[_Entry]] = {}
        self._specs: dict[str, CommandSpec] = {}
        self._middleware: list[tuple[Middleware, Owner]] = []

    # --- registration ---------------------------------------------------------------

    def register(self, fn: Callable[..., Any], owner: Owner) -> None:
        command = fn if isinstance(fn, Command) else implemented_by(fn)
        if command is None:
            raise ValueError(f"{getattr(fn, '__name__', fn)!r} isn't an @command or marked with @implements")
        mark, declaration = command.mark, command if isinstance(command, AbstractCommand) else None
        fn = command.fn if declaration is None else fn
        if (mark.name == ATTACH.name
                or self.core.extensions.tool_provider(mark.name) is not None):
            raise ValueError(f"{mark.name!r} is an Agent Tool's or one of the core's own Permissions' name")
        for e in self._stacks.get(mark.name, []):
            if e.base.declaration != declaration or (declaration is None and e.owner is not owner):
                raise ValueError(f"{mark.name!r} is already a Command of {e.owner.name} "
                                 f"({e.base.declared_at or e.base.defined_at}); only an @abstract_command can be "
                                 "overridden, with @implements")
        sig, params = _params(fn, declaration)
        consequence = mark.consequence if mark.consequence is not None else consequence_line(mark.doc)
        spec = CommandSpec(mark.name, mark.doc, fn, Provenance(owner.name, GLOBAL), params, command, mark.label,
                           consequence=consequence, applies_to=mark.applies_to, jump=mark.jump, during=mark.during,
                           internal=mark.internal)
        entry = _Entry(spec, owner, sig)
        stack = self._stacks.setdefault(mark.name, [])
        stack.append(entry)
        stack.sort(key=lambda e: -STACK_ORDER[e.owner.layer])  # stable: the user's on top, then the newest
        self._rebuild(mark.name)

        def release() -> None:
            stack.remove(entry)
            if not stack:
                del self._stacks[mark.name]
            self._rebuild(mark.name)

        self.core.scopes.own(owner, GLOBAL, release)

    def _rebuild(self, name: str) -> None:
        spec: CommandSpec | None = None
        for entry in self._stacks.get(name, []):
            b = entry.base
            spec = replace(b, shadows=spec)
        if spec is None:
            self._specs.pop(name, None)
        else:
            self._specs[name] = spec

    def add_middleware(self, fn: Middleware, owner: Owner) -> None:
        item = (fn, owner)
        self._middleware.append(item)
        self.core.scopes.own(owner, GLOBAL, lambda: self._middleware.remove(item))

    # --- Commands -----------------------------------------------------------------------

    def get(self, name: str) -> CommandSpec | None:
        return self._specs.get(name)

    def all(self) -> Sequence[CommandSpec]:
        return list(self._specs.values())

    def find(self, command: str | CommandRef[..., Any]) -> CommandSpec | None:
        """The registered Command ``command`` names: for an object, None
        too when its name belongs to a different one."""
        if isinstance(command, str):
            return self._specs.get(command)
        spec = self._specs.get(command.name)
        return spec if spec is not None and spec.command == command else None

    def _named(self, command: str | CommandRef[..., Any]) -> str:
        """``command``'s name, once it is known to be registered; KeyError."""
        if isinstance(command, str):
            return command
        if self.find(command) is None:
            raise KeyError(f"{command.name}: no enabled Plugin implements it (declared at {command.defined_at})")
        return command.name

    def unavailable(self, name: str | CommandRef[..., Any], at: At = None) -> Unavailable | None:
        name = self._named(name)
        spec = self._specs.get(name)
        if spec is None:
            raise KeyError(name)
        if spec.applies_to:
            type = _buffer_type_of(at)
            names = {t.name for t in type.lineage} if type is not None else set()
            if not any(t.name in names for t in spec.applies_to):
                return Unavailable(name, UnavailableRule.APPLIES_TO, spec.provenance)
        if spec.during and not any(self.core.activities.is_running(a) for a in spec.during):
            return Unavailable(name, UnavailableRule.INACTIVE, spec.provenance)
        disabled = self.core.settings.resolve(core_settings.COMMANDS_DISABLED, at)
        if name in disabled.value:
            provenance = disabled.keys[name] if disabled.keys is not None else disabled.provenance
            return Unavailable(name, UnavailableRule.DISABLED, provenance)
        return None

    def available(self, name: str, at: At = None) -> bool:
        """For displays: False only for a registered Command unavailable at
        ``at``; a binding to an unknown name still shows (and fails when run)."""
        return name not in self._specs or self.unavailable(name, at) is None

    def names_owned_by(self, plugin: str, package: str) -> set[str]:
        """Names of the registered Commands that are ``plugin``'s own: the
        plain ones it registers and those declared in ``package``. One it
        only implements stays its declarer's."""
        def owns(e: _Entry) -> bool:
            if e.base.declaration is None:
                return e.owner.plugin == plugin
            return f"{e.base.declaration.module}.".startswith(f"{package}.")

        return {name for name, stack in self._stacks.items() if owns(stack[0])}

    def provider(self, name: str) -> object | None:
        """The registration that runs ``name`` now, which Agent Permission grants hold."""
        stack = self._stacks.get(name)
        return stack[-1] if stack else None

    async def run(self, command: Any, /, *, view: View | None = None, unattended: bool = False, chosen: bool = False,
                  **args: Any) -> Any:
        if isinstance(command, str):
            name = command
        else:
            if args:
                raise TypeError("give a Command's arguments with with_args")
            call = as_call(command)
            name, args = self._named(call.command), dict(call.args)
        return await self._run(name, view=view, unattended=unattended, args=args, client=None, input=None,
                               chosen=chosen)

    async def run_from_input(
        self,
        name: str,
        *,
        client: ClientState,
        view: ViewImpl,
        actor: Owner,
        key: Key | None = None,
        keys: KeySequence = (),
        text: str | None = None,
        mouse: MouseTarget | None = None,
        binding: Bound | None = None,
        pending: Mapping[str, ArgValue] = {},
        args: Mapping[str, Any] = {},
        outcome: asyncio.Future[Any] | None = None,
    ) -> bool:
        """A run started by a Client's input: ``actor`` is its source, a
        binding's arguments follow ``args``, ``pending`` fills ``PendingArg``
        parameters, and errors are reported in the Echo Area. Returns False
        if the run failed or was cancelled, which ends a ``Keyboard.feed``.
        ``outcome`` (``ClientContext.submit``) gets the run's result or
        exception, or is cancelled with it.
        """
        if name not in self._specs:
            client.notify(f"no enabled Plugin provides {name}", Level.ERROR, ack=Ack.TRANSIENT)
            _settle(outcome, error=KeyError(name))
            return False
        given = dict(binding.args) if binding is not None else {}
        given.update(args)
        inp = _FromInput(actor, key, tuple(keys), text, mouse, binding, dict(pending))
        try:
            result = await self._run(name, view=view, unattended=False, args=given, client=client, input=inp)
        except asyncio.CancelledError:
            _settle(outcome, cancelled=True)
            raise
        except Exception as e:  # noqa: BLE001 - reported to the user, not raised into the input loop
            client.notify(str(e) or type(e).__name__, Level.ERROR, ack=Ack.TRANSIENT)
            _settle(outcome, error=e)
            return False
        finally:
            client.previous_command = name
        _settle(outcome, cancelled=inp.cancelled, result=result)
        return not inp.cancelled

    async def _run(
        self,
        name: str,
        *,
        view: View | None,
        unattended: bool,
        args: dict[str, Any],
        client: ClientState | None,
        input: _FromInput | None,
        chosen: bool = False,
    ) -> Any:
        spec = self._specs.get(name)
        if spec is None:
            raise KeyError(name)
        entry = self._stacks[name][-1]
        clients = self.core.clients
        v: ViewImpl | None
        if view is not None:
            v = clients.view(view.id)
            if v is None or v is not view:
                raise ValueError(f"View {view.id} is closed")
            client = clients.client_of(view.id)
        else:
            if client is None:
                client = clients.active()
            v = client.layout.active if client is not None else None
        if v is None and any(p.inject in ("view", "buffer") for p in entry.base.params):
            raise NoClient(f"{name} needs a Client")

        source = input.actor if input is not None else actor()
        source_name = source.name if source is not None else "user"
        # Agent Permissions: an agent's run is checked unless a Command it runs hard-codes it.
        checked = source is not None and source.agent_session and (input is not None or chosen or not in_command())
        unattended = unattended or (is_unattended() and input is None)
        secrets = {p.name: args.pop(p.name) for p in entry.base.params if p.ask is not None and p.ask.secret and p.name in args}
        if secrets and source is not None and source.agent_session:
            raise ValueError(f"an Agent Session can't pass secret arguments: {', '.join(secrets)}")
        pending = input.pending if input is not None else {}
        for p in entry.base.params:
            if p.pending is not None and p.name not in args and p.name not in secrets and p.pending in pending:
                value = pending[p.pending]
                if type(value) is p.scalar:
                    args[p.name] = value

        if input is None and not in_command():
            # Subscribers have seen everything published before a run from code
            # (``Commands.run``); input is handled after the previous input's drain.
            await self.core.bus.drain()
        scope = v.scope_path if v is not None else GLOBAL_PATH
        explicit = tuple(args.items())
        keys = input.keys if input is not None else ()
        binding = input.binding if input is not None else None
        invocation = self.core.publish(
            lambda id: CommandInvoked(scope=scope, command=name, invocation=id, args=explicit, keys=keys,
                                      binding=binding),
            source=source_name,
        )
        inv_id = invocation if invocation is not None else EventId(0)
        ctx = CommandContextImpl(self.core, client, v, input, inv_id, unattended)
        inv = Invocation(spec, types.MappingProxyType(dict(args)), ctx, source_name, unattended)
        failure: BaseException | None = None
        result: Any = None
        bus = self.core.bus
        # The outcome is published inside ``handling`` too, so it takes the run's
        # depth from the context however many Events the run published.
        with bus.handling(invocation) if invocation is not None else nullcontext():
            try:
                with edit_scope(v), unattended_ctx(unattended):
                    if input is not None or chosen or not in_command():
                        at = input.mouse.view if input is not None and input.mouse is not None else v
                        why = self.unavailable(name, at)
                        if why is not None:
                            raise CommandUnavailable(why, at.id if at is not None else None)
                    approved = None
                    if checked:
                        assert source is not None
                        approved = await self._check(source, spec, entry, inv.args, client, unattended)
                    token = approval.set(approved)
                    try:
                        result = await self._chain(inv, entry, secrets, source)
                    finally:
                        approval.reset(token)
            except PromptCancelled:
                if input is not None:
                    input.cancelled = True
                self._finish(CommandFailed, scope, name, invocation, source_name, error="cancelled", cancelled=True)
                await bus.drain()
                return None
            except asyncio.CancelledError as e:
                if e.args and e.args[0] == KEYBOARD_QUIT:
                    if input is not None:
                        input.cancelled = True
                    task = asyncio.current_task()
                    if task is not None:
                        task.uncancel()
                    self._finish(CommandFailed, scope, name, invocation, source_name, error="cancelled", cancelled=True)
                    await bus.drain()
                    return None
                self._finish(CommandFailed, scope, name, invocation, source_name, error="cancelled", cancelled=True)
                raise
            except Exception as e:
                failure = e
                self._finish(CommandFailed, scope, name, invocation, source_name, error=str(e) or type(e).__name__)
            else:
                self._finish(CommandCompleted, scope, name, invocation, source_name)
        await bus.drain()
        if failure is not None:
            raise failure
        return result

    async def _check(self, source: Owner, spec: CommandSpec, entry: _Entry, args: Mapping[str, Any],
                     client: ClientState | None, unattended: bool) -> str:
        """The run's Agent Permission check (runtime/agent_permissions.py); raises PermissionDenied."""
        name = spec.name
        use = Use(PermissionInfo(name, spec.consequence, PermissionKind.COMMAND, spec.provenance), entry,
                  lambda: self.provider(name), args,
                  replaces=spec.shadows.provenance.source if spec.shadows is not None else None)
        ask_on = client if client is not None else self.core.clients.active()
        return await self.core.agent_permissions.check(source, use, client=ask_on, unattended=unattended)

    def _finish(self, cls: type[Any], scope: Any, name: str, invocation: EventId | None, source: str, **fields: Any) -> None:
        if invocation is None:
            return  # nothing was published for this run (secret input)
        self.core.publish(cls(scope=scope, command=name, invocation=invocation, **fields), source=source, cause=invocation)

    async def _chain(self, inv: Invocation, entry: _Entry, secrets: dict[str, Any], source: Owner | None) -> Any:
        middleware = list(self._middleware)
        tracer = self.core.tracer

        async def call(i: int, given: Invocation) -> Any:
            if (given.spec is not inv.spec or given.ctx is not inv.ctx or given.source != inv.source
                    or given.unattended != inv.unattended):
                raise ValueError("middleware may change only an Invocation's args")
            if i < 0:
                return await self._call(given, entry, secrets, source)
            fn, owner = middleware[i]
            with run_as(owner), tracer.span("middleware", owner=owner.name):
                return await fn(given, lambda nxt: call(i - 1, nxt))

        return await call(len(middleware) - 1, inv)

    async def _call(self, inv: Invocation, entry: _Entry, secrets: dict[str, Any], source: Owner | None) -> Any:
        args = dict(inv.args)
        args.update(secrets)
        ctx: CommandContextImpl = inv.ctx  # type: ignore[assignment]
        for p in entry.base.params:
            if p.inject is not None and p.name in args:
                raise TypeError(f"{p.name!r} is injected and can't be passed explicitly")
        for p in entry.base.params:
            if p.ask is not None and p.name not in args:
                check_may_ask()
                with command_body(running(), source):  # asked on the source's behalf, with its Owner Label
                    args[p.name] = await self._ask(p, ctx)
        for p in entry.base.params:
            if p.inject == "ctx":
                args[p.name] = ctx
            elif p.inject == "view":
                args[p.name] = ctx.view
            elif p.inject == "buffer":
                args[p.name] = ctx.view.buffer
        for p in entry.base.params:
            if p.has_default and p.name not in args:
                args[p.name] = p.default
        bound = entry.signature.bind(**args)
        spec = inv.spec
        with command_body(entry.owner, source), command_function(), self.core.tracer.span(
            "command", owner=entry.owner.name, event=ctx.invocation or None, **{"kelpye.command": spec.name}
        ):
            result = spec.fn(*bound.args, **bound.kwargs)
            if inspect.isawaitable(result):
                result = await result
        return result

    async def _ask(self, p: CommandParam, ctx: CommandContextImpl) -> Any:
        ask = p.ask
        assert ask is not None
        if ask.using is not None:
            return await ask.using(ctx, ask.label)
        if p.type is bool:
            return await ctx.prompt.choose(ask.label, [Candidate("yes", True), Candidate("no", False)])
        if p.type is int:
            text = await ctx.prompt.read_text(ask.label, secret=ask.secret)
            return int(text.strip())
        return await ctx.prompt.read_text(ask.label, secret=ask.secret)


def _settle(outcome: asyncio.Future[Any] | None, *, cancelled: bool = False, error: BaseException | None = None,
            result: Any = None) -> None:
    if outcome is None or outcome.done():
        return
    if cancelled:
        outcome.cancel()
    elif error is not None:
        outcome.set_exception(error)
    else:
        outcome.set_result(result)


@dataclass(slots=True)
class _FromInput:
    """What a run started from input knows about that input; ``cancelled``
    is set when the run ends by PromptCancelled or C-g."""

    actor: Owner
    key: Key | None
    keys: KeySequence
    text: str | None
    mouse: MouseTarget | None
    binding: Bound | None
    pending: dict[str, ArgValue]
    cancelled: bool = False


class CommandContextImpl:
    """Implements ``CommandContext``: one run's Client, fixed View and inputs."""

    def __init__(
        self,
        core: Core,
        client: ClientState | None,
        view: ViewImpl | None,
        input: _FromInput | None,
        invocation: EventId,
        unattended: bool = False,
    ) -> None:
        self._core = core
        self._unattended = unattended
        self._client = client
        self._view = view
        self._input = input
        self._invocation = invocation

    def _need(self) -> ClientState:
        if self._client is None:
            raise NoClient("this run has no Client")
        return self._client

    @property
    def has_client(self) -> bool:
        return self._view is not None

    @property
    def view(self) -> ViewImpl:
        if self._view is None:
            raise NoClient("this run has no Client")
        return self._view

    @property
    def layout(self) -> Any:
        return self._need().context.layout

    @property
    def prompt(self) -> Any:
        return self._need().context.prompt

    @property
    def keyboard(self) -> Any:
        return self._need().context.keyboard

    def notify(self, body: Body, level: Level = Level.INFO, *, title: str | None = None, key: str | None = None,
               ack: Ack | None = None) -> Notification:
        return self._need().context.notify(body, level, title=title, key=key, ack=ack)

    @property
    def workspace(self) -> Any:
        return self._need().context.workspace

    def set_workspace(self, workspace: Any) -> None:
        self._need().context.set_workspace(workspace)

    @property
    def dark(self) -> bool | None:
        return self._need().context.dark

    def set_clipboard(self, text: str) -> None:
        self._need().context.set_clipboard(text)

    async def wait_for_user[T](self, waiting: Awaitable[T]) -> T:
        return await self._need().context.wait_for_user(waiting)

    async def read_clipboard(self) -> str | None:
        return await self._need().context.read_clipboard()

    async def open_tunnel(self, host: Any, port: int) -> Any:
        return await self._need().context.open_tunnel(host, port)

    def detach(self, reason: str) -> None:
        self._need().context.detach(reason)

    @property
    def client_id(self) -> ClientId:
        return self._need().context.client_id

    @property
    def client_name(self) -> str:
        return self._need().context.client_name

    @property
    def window_focused(self) -> bool:
        return self._need().context.window_focused

    @property
    def frame(self) -> Frame | None:
        return self._need().context.frame

    async def submit(self, command: Any, args: Mapping[str, ArgValue] | None = None, *,
                     view: View | None = None) -> asyncio.Future[Any]:
        return await self._need().context.submit(command, args, view=view)

    @property
    def key(self) -> Key | None:
        return self._input.key if self._input is not None else None

    @property
    def keys(self) -> KeySequence:
        return self._input.keys if self._input is not None else ()

    @property
    def text(self) -> str | None:
        return self._input.text if self._input is not None else None

    @property
    def mouse(self) -> MouseTarget | None:
        return self._input.mouse if self._input is not None else None

    @property
    def pending(self) -> Mapping[str, ArgValue]:
        return types.MappingProxyType(self._input.pending if self._input is not None else {})

    @property
    def previous_command(self) -> str | None:
        return self._client.previous_command if self._client is not None else None

    @property
    def invocation(self) -> EventId:
        return self._invocation

    @property
    def unattended(self) -> bool:
        return self._unattended


def _buffer_type_of(at: At) -> BufferType | None:
    """The Buffer Type ``Commands.unavailable`` judges ``applies_to`` by."""
    if isinstance(at, BufferType):
        return at
    if at is None or isinstance(at, Location):
        return None
    buffer: Any = getattr(at, "buffer", at)  # a View's Buffer, or the Buffer itself
    return buffer.type
