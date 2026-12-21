"""One Language Client (lsp/interfaces/client.py ``LanguageClient``):
spawn, ``initialize``, lsprotocol conversion, spans, shutdown. The run
loop around it (restarts, idle stops, the trust gate) is ``clients.py``.

Assumptions about lsprotocol (pinned to one minor version):
``converters.get_converter()`` structures and unstructures camelCase JSON,
unions included, and each ``*Response`` class types its ``result``. Its
union hooks pass any JSON primitive through unchecked, so every structured
value is checked against its type hints here (``_conforms``).

Assumptions about servers: they honour ``exit``; they pick a
``positionEncoding`` (LSP 3.17) or mean UTF-16; ``$/cancelRequest`` is
advisory; ``didChange``s apply in order; they may send requests before
``initialized``, so handlers are registered before ``initialize``.
"""

from __future__ import annotations

import asyncio
import contextvars
import enum
import functools
import logging
import os
import types
import typing
from collections.abc import Awaitable, Callable, Generator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from typing import Any, Literal, cast

import attrs
from lsprotocol import types as lsp
from lsprotocol.converters import get_converter

from kelpye.interfaces.hosts.host import Host, HostError, Process
from kelpye.interfaces.hosts.location import LOCAL
from kelpye.interfaces.runtime.events import Subscription
from kelpye.interfaces.runtime.extension import ChildRegistrar
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.trace import Label
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.text import PositionEncoding
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.lang.interfaces.edits import EditOutcome, EditReport
from kelpye_core_plugins.lsp.implementations.documents import Documents
from kelpye_core_plugins.lsp.implementations.features.capabilities import CLIENT_CAPABILITIES, OFFERED
from kelpye_core_plugins.lsp.implementations.log import ClientLog
from kelpye_core_plugins.lsp.implementations.registrations import matches
from kelpye_core_plugins.lsp.implementations.sync import uri_of
from kelpye_core_plugins.lsp.interfaces import MAX_MESSAGE_BYTES, TRACE, ServerSpec, Trace
from kelpye_core_plugins.lsp.interfaces.client import (
    EXIT_SECONDS,
    MAX_REGISTRATIONS,
    SHUTDOWN_SECONDS,
    ApplyEdit,
    ClientKey,
    ClientState,
    ClientStatus,
    Expected,
    LanguageClient,
    Method,
    Sent,
)
from kelpye_core_plugins.lsp.interfaces.jsonrpc import ConnectionLost, ErrorCode, Json, JsonRpc, RpcError, connect

log = logging.getLogger(__name__)
CONVERTER = get_converter()


def _command_or_action(value: Any, _: object) -> lsp.Command | lsp.CodeAction:
    """A Command has a string ``command``; a CodeAction's is a Command
    object (lsprotocol takes any ``command`` key for a Command)."""
    if isinstance(value, Mapping) and isinstance(value.get("command"), str):
        return CONVERTER.structure(value, lsp.Command)
    return CONVERTER.structure(value, lsp.CodeAction)


CONVERTER.register_structure_hook(lsp.Command | lsp.CodeAction, _command_or_action)

# lsprotocol hooks the notebook filter union but not its Optional form, which
# NotebookDocumentFilterWithCells.notebook uses (ruff's notebookDocumentSync).
_NOTEBOOK_FILTER = attrs.fields(lsp.NotebookCellTextDocumentFilter).notebook.type
CONVERTER.register_structure_hook(
    attrs.fields(lsp.NotebookDocumentFilterWithCells).notebook.type,
    lambda value, _: None if value is None else CONVERTER.structure(value, _NOTEBOOK_FILTER))
_OTHER = Label("other")

_OPTIONS: Mapping[str, tuple[str, type, type]] = {
    lsp.TEXT_DOCUMENT_HOVER: ("hover_provider", lsp.HoverOptions, lsp.HoverRegistrationOptions),
    lsp.TEXT_DOCUMENT_DEFINITION: ("definition_provider", lsp.DefinitionOptions, lsp.DefinitionRegistrationOptions),
    lsp.TEXT_DOCUMENT_DECLARATION: ("declaration_provider", lsp.DeclarationOptions,
                                    lsp.DeclarationRegistrationOptions),
    lsp.TEXT_DOCUMENT_TYPE_DEFINITION: ("type_definition_provider", lsp.TypeDefinitionOptions,
                                        lsp.TypeDefinitionRegistrationOptions),
    lsp.TEXT_DOCUMENT_IMPLEMENTATION: ("implementation_provider", lsp.ImplementationOptions,
                                       lsp.ImplementationRegistrationOptions),
    lsp.TEXT_DOCUMENT_REFERENCES: ("references_provider", lsp.ReferenceOptions, lsp.ReferenceRegistrationOptions),
    lsp.TEXT_DOCUMENT_DOCUMENT_SYMBOL: ("document_symbol_provider", lsp.DocumentSymbolOptions,
                                        lsp.DocumentSymbolRegistrationOptions),
    lsp.WORKSPACE_SYMBOL: ("workspace_symbol_provider", lsp.WorkspaceSymbolOptions,
                           lsp.WorkspaceSymbolRegistrationOptions),
    lsp.TEXT_DOCUMENT_RENAME: ("rename_provider", lsp.RenameOptions, lsp.RenameRegistrationOptions),
    lsp.TEXT_DOCUMENT_CODE_ACTION: ("code_action_provider", lsp.CodeActionOptions, lsp.CodeActionRegistrationOptions),
    lsp.WORKSPACE_EXECUTE_COMMAND: ("execute_command_provider", lsp.ExecuteCommandOptions,
                                    lsp.ExecuteCommandRegistrationOptions),
    lsp.TEXT_DOCUMENT_FORMATTING: ("document_formatting_provider", lsp.DocumentFormattingOptions,
                                   lsp.DocumentFormattingRegistrationOptions),
    lsp.TEXT_DOCUMENT_RANGE_FORMATTING: ("document_range_formatting_provider", lsp.DocumentRangeFormattingOptions,
                                         lsp.DocumentRangeFormattingRegistrationOptions),
    lsp.TEXT_DOCUMENT_COMPLETION: ("completion_provider", lsp.CompletionOptions, lsp.CompletionRegistrationOptions),
}
"""Per honoured method: its ``ServerCapabilities`` field, the options a
``true`` there stands for, and its registration options. Keyed by ``HONOURED``."""


@dataclass(eq=False)
class _Expecting:
    expected: Expected
    context: contextvars.Context
    reports: list[EditReport]


class _Listening:
    def __init__(self, listeners: list[Callable[[], None]], fn: Callable[[], None]) -> None:
        self._listeners, self._fn = listeners, fn

    def cancel(self) -> None:
        if self._fn in self._listeners:
            self._listeners.remove(self._fn)


class LspClient(LanguageClient):
    """A client keeps its key, log, documents and handlers across runs;
    ``launch`` .. ``end`` is one run of the server process."""

    def __init__(self, api: PluginApi, key: ClientKey, spec: ServerSpec, *, owner: ChildRegistrar,
                 ui: ChildRegistrar, log: ClientLog, single_file: bool) -> None:
        self.api = api
        self.key = key
        self.spec = spec
        self.owner = owner
        self.ui = ui
        self.log = log
        self.single_file = single_file
        self.command: tuple[str, ...] | None = None
        self.state = ClientState.STOPPED
        self.reason: str | None = None
        self.restarts = 0
        self.capabilities: lsp.ServerCapabilities | None = None
        self.encoding = PositionEncoding.UTF16
        self.documents = Documents(self)
        self._expecting: list[_Expecting] = []
        self._applying: set[asyncio.Task[EditReport]] = set()
        self._apply_lock = asyncio.Lock()
        self._unsolicited = False  # an unsolicited applyEdit is waiting or being applied
        self._requests: dict[str, Callable[[Json], Awaitable[Json]]] = {}
        self._notifications: dict[str, Callable[[Json], None]] = {}
        self._own: tuple[dict[str, Callable[[Json], Awaitable[Json]]], dict[str, Callable[[Json], None]]] | None = None
        # this run's: dynamic registrations by id, their listeners, the edit applier
        self._registrations: dict[str, tuple[str, object]] = {}
        self._listeners: list[Callable[[], None]] = []
        self._applier: ApplyEdit | None = None
        self._process: Process | None = None
        self._rpc: JsonRpc | None = None
        self._tasks: list[asyncio.Task[Any]] = []

    @property
    def status(self) -> ClientStatus:
        live = self._process is not None and self.state in (ClientState.STARTING, ClientState.RUNNING,
                                                             ClientState.STOPPING)
        return ClientStatus(self.key, self.state, self.reason, self._process.pid if live and self._process else None,
                            self.restarts, len(self.documents), self.log.name, self.command)

    # --- LanguageClient -----------------------------------------------------------------------------

    async def request[P, R](self, method: Method[P, R], params: P, *, flush: Buffer | None) -> R:
        rpc = self._rpc
        if rpc is None or self.state is not ClientState.RUNNING:
            raise ConnectionLost(f"{self.key.server} isn't running")
        if flush is not None:
            self.documents.flush(flush)
        known = method.name in lsp.METHOD_TO_TYPES
        label = (Label.parse(method.name.replace("/", ".")) if known else None) or _OTHER
        with self.api.span("lsp.request", method=label):
            raw = await rpc.request(method.name, CONVERTER.unstructure(params))
        try:
            return cast("R", self.structure(raw, _result_type(method.response)))
        except ValueError:
            raise RpcError(ErrorCode.INTERNAL_ERROR, f"the server's {method.name} result is malformed") from None

    def notify(self, method: str, params: object) -> None:
        if self._rpc is not None:
            self._rpc.notify(method, CONVERTER.unstructure(params))

    def on_notification[T](self, method: str, params: type[T], fn: Callable[[T], None]) -> None:
        def handle(raw: Json) -> None:
            try:
                value = self.structure(raw, params)
            except ValueError:
                self.log.line(f"dropped a malformed {method} notification")
                return
            fn(value)

        self._notifications[method] = handle
        if self._rpc is not None:
            self._rpc.on_notification(method, handle)

    def on_request[T](self, method: str, params: type[T], fn: Callable[[T], Awaitable[object]]) -> None:
        """Answer the server's ``method`` requests: ``fn`` gets the params
        converted to ``T`` and returns an lsprotocol value (or None)."""

        async def handle(raw: Json) -> Json:
            try:
                value = self.structure(raw, params)
            except ValueError:
                raise RpcError(ErrorCode.INVALID_PARAMS, f"malformed {method} params") from None
            return CONVERTER.unstructure(await fn(value))

        self._requests[method] = handle
        if self._rpc is not None:
            self._rpc.on_request(method, handle)

    def on_apply_edit(self, fn: ApplyEdit) -> None:
        self._applier = fn

    def options(self, method: str, buffer: Buffer | None = None) -> object | None:
        known = _OPTIONS.get(method)
        if known is not None and self.capabilities is not None:
            field, empty, _ = known
            static = getattr(self.capabilities, field)
            if static is True:
                return empty()
            if static is not None and static is not False:
                return static
        for registered, options in self._registrations.values():
            if registered == method and (buffer is None or self._covers(options, buffer)):
                return options
        return None

    def on_registrations(self, fn: Callable[[], None]) -> Subscription:
        self._listeners.append(fn)
        return _Listening(self._listeners, fn)

    def sent(self, buffer: Buffer) -> Sent | None:
        return self.documents.sent(buffer)

    @contextmanager
    def expecting_edits(self, view: View | None) -> Generator[list[EditReport]]:
        expecting = _Expecting(Expected(view), contextvars.copy_context(), [])
        self._expecting.append(expecting)
        try:
            yield expecting.reports
        finally:
            self._expecting.remove(expecting)

    # --- the server's registrations and edits -----------------------------------------------------

    def register(self, params: lsp.RegistrationParams) -> None:
        """Keep the honoured registrations; all or none. InvalidParams for an
        id in use, malformed options, or past ``MAX_REGISTRATIONS``."""
        added: dict[str, tuple[str, object]] = {}
        for r in params.registrations:
            if r.id in self._registrations or r.id in added:
                raise RpcError(ErrorCode.INVALID_PARAMS, f"registration id {r.id!r} is in use")
            known = _OPTIONS.get(r.method)
            if known is None:
                self.log.line(f"ignored a registration for {r.method}")
                continue
            try:
                options = self.structure(r.register_options if r.register_options is not None else {}, known[2])
            except ValueError:
                raise RpcError(ErrorCode.INVALID_PARAMS, f"malformed {r.method} registration options") from None
            added[r.id] = (r.method, options)
        if len(self._registrations) + len(added) > MAX_REGISTRATIONS:
            raise RpcError(ErrorCode.INVALID_PARAMS, f"more than {MAX_REGISTRATIONS} registrations")
        if added:
            self._registrations.update(added)
            self._registrations_changed()

    def unregister(self, params: lsp.UnregistrationParams) -> None:
        removed = [self._registrations.pop(u.id, None) for u in params.unregisterations]
        if any(r is not None for r in removed):
            self._registrations_changed()

    async def apply_edit(self, params: lsp.ApplyWorkspaceEditParams) -> lsp.ApplyWorkspaceEditResult:
        """Apply with this run's applier, one at a time, in the context of the
        innermost ``expecting_edits`` (its report added to its list). An
        unsolicited one is refused while another waits. A cancelled request
        leaves the apply running."""
        applier = self._applier
        if applier is None:
            return lsp.ApplyWorkspaceEditResult(applied=False, failure_reason="edits from this server aren't applied")
        expecting = self._expecting[-1] if self._expecting else None
        if expecting is None and self._unsolicited:
            return lsp.ApplyWorkspaceEditResult(applied=False, failure_reason="another edit from this server waits")

        async def apply() -> EditReport:
            async with self._apply_lock:
                return await applier(params, expecting.expected if expecting is not None else None)

        task = asyncio.get_running_loop().create_task(
            apply(), name=f"lsp {self.key.server} applyEdit",
            context=expecting.context if expecting is not None else None)
        self._applying.add(task)
        task.add_done_callback(self._applying.discard)
        if expecting is None:
            self._unsolicited = True
            task.add_done_callback(lambda _: setattr(self, "_unsolicited", False))
        if expecting is not None:
            reports = expecting.reports
            task.add_done_callback(lambda t: reports.append(t.result())
                                   if not t.cancelled() and t.exception() is None else None)
        report = await asyncio.shield(task)
        return lsp.ApplyWorkspaceEditResult(applied=report.outcome is EditOutcome.APPLIED, failure_reason=report.reason)

    def _covers(self, options: object, buffer: Buffer) -> bool:
        if buffer.location is None:
            return False
        selector = getattr(options, "document_selector", None)
        return matches(selector, buffer.location, self.spec.language_id(buffer.type))

    def _registrations_changed(self) -> None:
        for fn in list(self._listeners):
            try:
                fn()
            except Exception:
                log.exception("an lsp registrations listener failed for %s", self.key.server)

    def structure[T](self, raw: Json, type_: type[T]) -> T:
        """``raw`` as ``type_``; ValueError when it isn't one."""
        if type_ is type(None):
            if raw is not None:
                raise ValueError("expected null")
            return cast("T", None)
        try:
            value = CONVERTER.structure(raw, type_)
        except Exception as e:
            raise ValueError(f"doesn't convert to {type_}") from e
        if not _conforms(value, type_):
            raise ValueError(f"doesn't match {type_}")
        return value

    # --- a run --------------------------------------------------------------------------------------

    async def launch(self, host: Host) -> None:
        """Spawn the server and initialize it. Raises OSError or HostError
        when it can't be spawned, ConnectionLost, RpcError or ValueError when
        ``initialize`` fails."""
        assert self.command is not None
        self._own = (dict(self._requests), dict(self._notifications))  # what is registered from here is the run's
        process = self._process = await host.spawn(self.command, cwd=self.key.root.path, env=self.spec.env)
        rpc = self._rpc = connect(process.stdout(), process.write_stdin,
                                  max_message_bytes=self.api.settings.get(MAX_MESSAGE_BYTES), trace=self._trace)
        for method, handler in self._requests.items():
            rpc.on_request(method, handler)
        for method, notified in self._notifications.items():
            rpc.on_notification(method, notified)
        self._tasks = [asyncio.ensure_future(rpc.run()), asyncio.ensure_future(process.wait()),
                       asyncio.ensure_future(self._drain_stderr(process))]
        self.log.line(f"started {' '.join(self.command)} (pid {process.pid})")
        try:
            result = self.structure(await rpc.request("initialize", self._initialize_params()), lsp.InitializeResult)
        except ValueError:
            raise RpcError(ErrorCode.INTERNAL_ERROR, "the server's initialize result is malformed") from None
        self.capabilities = result.capabilities
        chosen = result.capabilities.position_encoding
        self.encoding = next((e for e in OFFERED if e.value == chosen), PositionEncoding.UTF16)
        rpc.notify("initialized", {})

    async def finished(self) -> str:
        """Wait for this run to end, and say why. A server that breaks the
        protocol is killed; one that closes its output gets ``EXIT_SECONDS``
        to exit."""
        reading, waiting, _ = self._tasks
        await asyncio.wait((reading, waiting), return_when=asyncio.FIRST_COMPLETED)
        if not waiting.done():
            violation = reading.exception() if not reading.cancelled() else None
            if violation is None:
                await asyncio.wait((waiting,), timeout=EXIT_SECONDS)
            if not waiting.done():
                await self.kill()
            if violation is not None:
                return f"protocol violation: {violation}"
        if waiting.cancelled():
            return "lost"
        if (error := waiting.exception()) is not None:
            return f"lost: {error}"
        status = waiting.result()
        return f"killed by signal {-status}" if status < 0 else f"exited with status {status}"

    async def shutdown(self) -> None:
        """``shutdown``, then ``exit`` after at most ``SHUTDOWN_SECONDS``,
        then kill after ``EXIT_SECONDS``."""
        rpc, process = self._rpc, self._process
        if rpc is None or process is None:
            return
        with suppress(TimeoutError, RpcError, ConnectionLost):
            await asyncio.wait_for(rpc.request("shutdown", None), SHUTDOWN_SECONDS)
        rpc.notify("exit", None)
        waiting = self._tasks[1]
        await asyncio.wait((waiting,), timeout=EXIT_SECONDS)
        if not waiting.done():
            await self.kill()

    async def kill(self) -> None:
        if self._process is not None:
            with suppress(OSError, HostError):
                await self._process.kill()

    async def end(self) -> None:
        """Close this run: the process killed unless it has exited, the
        connection closed, its tasks stopped."""
        if self._process is not None and not (self._tasks and self._tasks[1].done()):
            await asyncio.shield(self.kill())
        if self._rpc is not None:
            self._rpc.close("the client stopped")
        for task in self._tasks:
            if not task.done():
                task.cancel()
            elif not task.cancelled():
                task.exception()  # retrieved: a failure here is reported by ``finished``
        self._process, self._rpc, self._tasks, self.capabilities = None, None, [], None
        if self._own is not None:
            self._requests, self._notifications = dict(self._own[0]), dict(self._own[1])
        self._registrations.clear()
        self._listeners.clear()
        self._applier = None

    # --- helpers ------------------------------------------------------------------------------------

    def workspace_folders(self) -> list[lsp.WorkspaceFolder] | None:
        if self.single_file:
            return None
        return [lsp.WorkspaceFolder(uri=uri_of(self.key.root), name=self.key.root.path.name or "/")]

    def _initialize_params(self) -> Json:
        folders = self.workspace_folders()
        return {
            "processId": os.getpid() if self.key.host == LOCAL else None,
            "clientInfo": {"name": "kelpye"},
            "rootUri": None if folders is None else uri_of(self.key.root),
            "workspaceFolders": CONVERTER.unstructure(folders),
            "initializationOptions": self.spec.init_options,
            "capabilities": CONVERTER.unstructure(CLIENT_CAPABILITIES),
        }

    def _trace(self, direction: str, message: Json) -> None:
        if self.api.settings.get(TRACE) == Trace.MESSAGES:
            self.log.traffic(direction, message)

    async def _drain_stderr(self, process: Process) -> None:
        with suppress(OSError, HostError):
            async for chunk in process.stderr():
                self.log.stderr(chunk)


# --- checking structured values ------------------------------------------------------------------------


@functools.cache
def _result_type(response: type) -> Any:
    return typing.get_type_hints(response)["result"]


@functools.cache
def _hints(cls: type) -> Mapping[str, Any]:
    return typing.get_type_hints(cls)


def _conforms(value: object, tp: Any) -> bool:
    """``value`` (as cattrs structured it) has the type ``tp``."""
    if tp is Any or tp is object:
        return True
    if tp is None or tp is type(None):
        return value is None
    origin = typing.get_origin(tp)
    args = typing.get_args(tp)
    if origin is typing.Union or origin is types.UnionType:
        return any(_conforms(value, a) for a in args)
    if origin is Literal:
        return value in args
    if origin in (list, tuple, Sequence):
        if not isinstance(value, (list, tuple)):
            return False
        if origin is tuple and args and not (len(args) == 2 and args[1] is ...):
            return len(value) == len(args) and all(_conforms(v, a) for v, a in zip(value, args, strict=True))
        return not args or all(_conforms(v, args[0]) for v in value)
    if origin in (dict, Mapping):
        return isinstance(value, Mapping) and (len(args) != 2 or all(
            _conforms(k, args[0]) and _conforms(v, args[1]) for k, v in value.items()))
    if isinstance(tp, typing.TypeAliasType):
        return _conforms(value, tp.__value__)
    if not isinstance(tp, type):
        return True  # a typing construct lsprotocol doesn't use for values
    if tp is bool:
        return type(value) is bool
    if tp is int:
        return type(value) is int
    if tp is float:
        return type(value) in (int, float)
    if issubclass(tp, enum.Enum):  # lsprotocol keeps values of open enums as plain ints and strings
        return isinstance(value, tp) or type(value) is (int if issubclass(tp, int) else str)
    if attrs.has(tp):
        return isinstance(value, tp) and all(_conforms(getattr(value, f.name), _hints(tp)[f.name])
                                             for f in attrs.fields(tp))
    return isinstance(value, tp)
