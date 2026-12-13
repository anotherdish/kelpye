"""The command registry and command runs: middleware chain, Ask and
injection (WP2, commands and keys; ADR 0003).

Runs from code and from input share one path. A run from input carries
the keys that ran it, its binding, the Pending Arguments it took and its
actor (ADR 0015).
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import sys
import types
import typing
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Annotated, Any

from pye.implementations.core.edits import edit_scope
from pye.implementations.core.owners import (
    Owner,
    actor,
    check_may_ask,
    command_body,
    is_unattended,
    run_as,
    running,
    unattended_ctx,
)
from pye.interfaces.config.scope import DEFAULT, USER, Provenance
from pye.interfaces.runtime.command import (
    Ask,
    CommandContext,
    CommandSpec,
    Invocation,
    Middleware,
    NoClient,
    PendingArg,
    mark_of,
)
from pye.interfaces.runtime.events import CommandCompleted, CommandFailed, CommandInvoked, EventId
from pye.interfaces.text.buffer import Buffer
from pye.interfaces.ui.keymap import ArgValue, Bound, Key, KeySequence
from pye.interfaces.ui.prompt import Candidate, PromptCancelled
from pye.interfaces.ui.view import View

if TYPE_CHECKING:
    from pye.implementations.core.clients import ClientState
    from pye.implementations.core.core import Core
    from pye.implementations.core.view import ViewImpl
    from pye.interfaces.runtime.command import MouseTarget
    from pye.interfaces.ui.client import ClientId, Frame

log = logging.getLogger("pye.commands")

GLOBAL = (USER, DEFAULT)
KEYBOARD_QUIT = "pye: keyboard-quit"
"""The message of the CancelledError with which C-g cancels a command's task."""

_INJECTED: dict[Any, str] = {CommandContext: "ctx", View: "view", Buffer: "buffer"}


@dataclass(frozen=True, slots=True)
class _Param:
    name: str
    inject: str | None  # "ctx", "view" or "buffer"
    ask: Ask | None
    ask_type: Any
    pending: str | None = None  # the Pending Argument that fills it (PendingArg)


@dataclass(eq=False, slots=True)
class _Entry:
    base: CommandSpec  # without ``shadows``
    owner: Owner
    params: tuple[_Param, ...]
    signature: inspect.Signature


def _params(fn: Callable[..., Any]) -> tuple[inspect.Signature, tuple[_Param, ...]]:
    sig = inspect.signature(fn)
    if "unattended" in sig.parameters:
        raise ValueError("a command can't have a parameter named 'unattended'")
    hints = _hints(fn)
    out = []
    for p in sig.parameters.values():
        if hints is None:
            raw = p.annotation
            if isinstance(raw, str) and "Ask" in raw:
                raise ValueError(f"can't resolve the annotation of {p.name!r}: {raw}")
            hint: Any = raw if not isinstance(raw, str) else None
        else:
            hint = hints.get(p.name)
        ask = None
        pending = None
        base = hint
        if typing.get_origin(hint) is Annotated:
            base, *metadata = typing.get_args(hint)
            asks = [m for m in metadata if isinstance(m, Ask)]
            ask = asks[0] if asks else None
            marks = [m for m in metadata if isinstance(m, PendingArg)]
            if marks:
                pending = marks[0].name or p.name
                _pending_type(p.name, base)
        if ask is not None and ask.using is None and base not in (str, bool, int):
            raise ValueError(f"can't ask for {p.name!r} of type {base!r} without using=")
        out.append(_Param(p.name, _INJECTED.get(base), ask, base, pending))
    return sig, tuple(out)


def _pending_type(name: str, hint: Any) -> type:
    """The scalar type of a ``PendingArg`` parameter: str, int or bool, optionally ``| None``."""
    union = typing.get_origin(hint) in (typing.Union, types.UnionType)
    args = [a for a in typing.get_args(hint) if a is not type(None)] if union else [hint]
    if len(args) != 1 or args[0] not in (str, int, bool):
        raise ValueError(f"a PendingArg parameter is str, int or bool, not {hint!r}: {name!r}")
    return args[0]  # type: ignore[no-any-return]


def _matches(value: ArgValue, hint: Any) -> bool:
    want = _pending_type("", hint)
    return type(value) is want


def _hints(fn: Callable[..., Any]) -> dict[str, Any] | None:
    """``get_type_hints``, retried with the locals of the functions that
    define ``fn``, so an ``Ask(using=helper)`` naming a local function
    resolves. None if the annotations can't be resolved.
    """
    try:
        return typing.get_type_hints(fn, include_extras=True)
    except Exception:  # noqa: BLE001 - retried below
        pass
    try:
        return typing.get_type_hints(fn, localns=_enclosing_locals(fn), include_extras=True)
    except Exception:  # noqa: BLE001 - checked per parameter by the caller
        return None


def _enclosing_locals(fn: Callable[..., Any]) -> dict[str, Any]:
    """The locals of the functions lexically enclosing ``fn`` that are still
    running on the stack, innermost first: the scopes a string annotation
    (``from __future__ import annotations``) would be evaluated in.

    A frame encloses ``fn`` when its code object holds ``fn``'s code as a
    constant; the search then continues outwards from that frame's code.
    A name used only in an annotation isn't captured in ``fn``'s closure,
    so the defining frames are the only place it can be found. This
    resolves while the command is registered from where it is defined.
    """
    code = getattr(inspect.unwrap(fn), "__code__", None)
    out: dict[str, Any] = {}
    frame = sys._getframe(1)
    while frame is not None and code is not None:
        if code in frame.f_code.co_consts:
            for k, v in frame.f_locals.items():
                out.setdefault(k, v)
            code = frame.f_code
        frame = frame.f_back
    return out


class CommandRegistry:
    """Implements ``Commands``."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self._stacks: dict[str, list[_Entry]] = {}
        self._specs: dict[str, CommandSpec] = {}
        self._middleware: list[tuple[Middleware, Owner]] = []

    # --- registration ---------------------------------------------------------------

    def register(self, fn: Callable[..., Any], owner: Owner) -> None:
        mark = mark_of(fn)
        if mark is None:
            raise ValueError(f"{getattr(fn, '__name__', fn)!r} isn't marked with @command")
        sig, params = _params(fn)
        entry = _Entry(CommandSpec(mark.name, mark.doc, fn, Provenance(owner.name, USER), mark.label), owner, params, sig)
        stack = self._stacks.setdefault(mark.name, [])
        stack.append(entry)
        self._rebuild(mark.name)

        def release() -> None:
            stack.remove(entry)
            if not stack:
                del self._stacks[mark.name]
            self._rebuild(mark.name)

        self.core.scopes.own(owner, USER, release)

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
        self.core.scopes.own(owner, USER, lambda: self._middleware.remove(item))

    # --- Commands -----------------------------------------------------------------------

    def get(self, name: str) -> CommandSpec | None:
        return self._specs.get(name)

    def all(self) -> Sequence[CommandSpec]:
        return list(self._specs.values())

    async def run(self, name: str, /, *, view: View | None = None, unattended: bool = False, **args: Any) -> Any:
        return await self._run(name, view=view, unattended=unattended, args=args, client=None, input=None)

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
            client.message(f"{name} is undefined")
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
            client.message(str(e) or type(e).__name__)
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
        if v is None and any(p.inject in ("view", "buffer") for p in entry.params):
            raise NoClient(f"{name} needs a Client")

        source = input.actor if input is not None else actor()
        source_name = source.name if source is not None else "user"
        unattended = unattended or (is_unattended() and input is None)
        secrets = {p.name: args.pop(p.name) for p in entry.params if p.ask is not None and p.ask.secret and p.name in args}
        if secrets and source is not None and source.agent_session:
            raise ValueError(f"an Agent Session can't pass secret arguments: {', '.join(secrets)}")
        pending = input.pending if input is not None else {}
        for p in entry.params:
            if p.pending is not None and p.name not in args and p.name not in secrets and p.pending in pending:
                value = pending[p.pending]
                if _matches(value, p.ask_type):
                    args[p.name] = value

        scope = v.scope if v is not None else GLOBAL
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
                    result = await self._chain(inv, entry, secrets, source)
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
        for p in entry.params:
            if p.inject is not None and p.name in args:
                raise TypeError(f"{p.name!r} is injected and can't be passed explicitly")
        for p in entry.params:
            if p.ask is not None and p.name not in args:
                check_may_ask()
                with command_body(running(), source):  # asked on the source's behalf, with its Owner Label
                    args[p.name] = await self._ask(p, ctx)
        for p in entry.params:
            if p.inject == "ctx":
                args[p.name] = ctx
            elif p.inject == "view":
                args[p.name] = ctx.view
            elif p.inject == "buffer":
                args[p.name] = ctx.view.buffer
        bound = entry.signature.bind(**args)
        spec = inv.spec
        with command_body(entry.owner, source), self.core.tracer.span(
            "command", owner=entry.owner.name, event=ctx.invocation or None, **{"pye.command": spec.name}
        ):
            result = spec.fn(*bound.args, **bound.kwargs)
            if inspect.isawaitable(result):
                result = await result
        return result

    async def _ask(self, p: _Param, ctx: CommandContextImpl) -> Any:
        ask = p.ask
        assert ask is not None
        if ask.using is not None:
            return await ask.using(ctx, ask.label)
        if p.ask_type is bool:
            return await ctx.prompt.choose(ask.label, [Candidate("yes", True), Candidate("no", False)])
        if p.ask_type is int:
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

    def message(self, text: Any) -> None:
        self._need().context.message(text)

    @property
    def dark(self) -> bool | None:
        return self._need().context.dark

    def set_clipboard(self, text: str) -> None:
        self._need().context.set_clipboard(text)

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
    def frame(self) -> Frame | None:
        return self._need().context.frame

    async def submit(self, command: str, args: Mapping[str, ArgValue] | None = None, *,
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
