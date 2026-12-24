"""The Client registry, per-Client state and ``ClientContext`` (WP5, clients
and interaction).

Commands started from a Client's input run as tracked tasks
(``ClientState.runs``); the input loop waits for them to settle, that is to
finish or park on the user.
"""

from __future__ import annotations

import asyncio
from pathlib import PurePosixPath
from collections.abc import Awaitable, Coroutine
from collections.abc import Mapping
from itertools import count
from typing import TYPE_CHECKING, Any

from kelpye.implementations.core.keyboard import KeyboardImpl, check_not_secret
from kelpye.implementations.core.layout import LayoutImpl
from kelpye.implementations.core.owners import actor, check_may_ask
from kelpye.implementations.core.prompt import PromptImpl
from kelpye.interfaces.config.scope import GLOBAL_PATH
from kelpye.interfaces.hosts.location import LOCAL, HostId, Location
from kelpye.interfaces.hosts.workspace import CurrentReason, Workspace
from kelpye.interfaces.runtime.events import ClientAttached, CurrentWorkspaceChanged
from kelpye.interfaces.text.buffer_type import PROMPT
from kelpye.interfaces.ui import client as ui_client
from kelpye.interfaces.ui.client import (
    MAX_CLIPBOARD_BYTES,
    Clipboard,
    ClientId,
    ClipboardRead,
    EmbedCapture,
    EmbedCaptured,
    Exit,
    Frame,
    Hello,
)
from kelpye.interfaces.ui.embed import EmbedId
from kelpye.interfaces.runtime.declaration import as_call
from kelpye.interfaces.ui.keymap import ArgValue
from kelpye.interfaces.ui.notification import Ack, Body, Level, Notification
from kelpye.interfaces.ui.view import DOCKS, View, ViewId

if TYPE_CHECKING:
    from kelpye.implementations.core.buffer import BufferImpl
    from kelpye.implementations.core.core import Core
    from kelpye.implementations.core.session import SessionImpl
    from kelpye.implementations.core.view import ViewImpl

_ids = count(1)
SCRATCH = "*scratch*"


class ClientState:
    """One attached Client: its Layout, Keyboard, Prompt and input state."""

    def __init__(self, core: Core, hello: Hello, current: Workspace | None = None) -> None:
        self.core = core
        self.id = ClientId(f"c{next(_ids)}")
        self.hello = hello
        self.current = current
        """The Current Workspace (``ClientContext.workspace``)."""
        self.current_reason: CurrentReason | None = CurrentReason.INITIAL if current is not None else None
        """Why ``current`` is what it is."""
        self.size = (hello.width, hello.height)
        self.dark = hello.dark
        self.previous_command: str | None = None
        self.handled_seq = 0
        self.closed = False
        self.session: SessionImpl | None = None
        self.runs: list[asyncio.Task[Any]] = []  # commands started from input, newest last
        self._parks: dict[asyncio.Future[Any], asyncio.Task[Any] | None] = {}
        self._signal = asyncio.Event()
        self._clipboard_ids = count(1)
        self._clipboard_reads: dict[int, asyncio.Future[str | None]] = {}
        self._capture_ids = count(1)
        self._captures: dict[int, asyncio.Future[EmbedCaptured | None]] = {}
        self.frame: Frame | None = None
        """The newest Frame built for this Client (``ClientContext.frame``)."""
        self.layout = LayoutImpl(core, self)
        self.keyboard = KeyboardImpl(core, self)
        self.prompt = PromptImpl(core, self)
        self.context = ClientContextImpl(self)
        self.prompt_buffer: BufferImpl = core.buffers.create_unowned("*prompt*", listed=False, silent=True,
                                                                         type=PROMPT)

    # --- the Current Workspace --------------------------------------------------------

    def set_current(self, workspace: Workspace, reason: CurrentReason) -> None:
        previous = self.current
        if workspace == previous:
            return
        self.current, self.current_reason = workspace, reason
        self.core.publish(CurrentWorkspaceChanged(scope=GLOBAL_PATH, client=self.id, workspace=workspace,
                                                  previous=previous, reason=reason))
        self.core.invalidate()  # the mode line names it

    def focused(self, buffer: BufferImpl) -> None:
        """``buffer`` is now in the focused View: it fills a missing Current
        Workspace with the one its file lies in, trusted or not."""
        if self.current is None and buffer.location is not None:
            workspace = buffer.containing_workspace
            if workspace is not None:
                self.set_current(workspace, CurrentReason.FILLED)

    # --- notifications ----------------------------------------------------------------

    def notify(self, body: Body, level: Level = Level.INFO, *, ack: Ack | None = None) -> None:
        """A notification from the core itself to this Client, if it is still attached."""
        if self.core.clients.get(self.id) is not None:
            self.core.notifications.notify(self.core.owner, body, level, ack=ack, client=self.id)

    @property
    def secret_active(self) -> bool:
        return self.prompt.secret

    # --- running commands from input ------------------------------------------------

    async def park(self, waiting: Awaitable[Any]) -> Any:
        """Wait for the user (a prompt, read_key) while letting this
        Client's later inputs through. Parked until ``waiting`` is done.
        """
        fut = asyncio.ensure_future(waiting)
        self._parks[fut] = asyncio.current_task()
        self._signal.set()
        try:
            return await fut
        finally:
            self._parks.pop(fut, None)
            self._signal.set()

    def _parked(self, task: asyncio.Task[Any]) -> bool:
        return any(not f.done() and t is task for f, t in self._parks.items())

    @property
    def parked(self) -> bool:
        """A command run from input is waiting for the user."""
        return any(self._parked(t) for t in self.runs if not t.done())

    def start_run(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        """Run a command from input as a tracked task."""
        task = asyncio.get_running_loop().create_task(coro, name=f"input command of {self.id}")
        self.runs.append(task)

        def done(t: asyncio.Task[Any]) -> None:
            if t in self.runs:
                self.runs.remove(t)
            self._signal.set()

        task.add_done_callback(done)
        return task

    def running(self) -> asyncio.Task[Any] | None:
        """The newest tracked run that is running, not waiting for the user."""
        for t in reversed(self.runs):
            if not t.done() and not self._parked(t):
                return t
        return None

    async def settle(self) -> None:
        """Wait until every tracked run has finished or is waiting for the user."""
        while True:
            busy = {t for t in self.runs if not t.done() and not self._parked(t)}
            if not busy:
                return
            self._signal.clear()
            waiter = asyncio.ensure_future(self._signal.wait())
            try:
                await asyncio.wait({*busy, waiter}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                waiter.cancel()

    def quit(self) -> None:
        """C-g with nothing pending: cancel the prompt, else the newest run."""
        from kelpye.implementations.core.commands import KEYBOARD_QUIT

        if self.prompt.active is not None:
            self.prompt.quit()
            return
        for t in reversed(self.runs):
            if not t.done():
                t.cancel(KEYBOARD_QUIT)
                return
        self.notify("Quit")

    # --- Views -------------------------------------------------------------------------

    def show_other(self, view: ViewImpl, *, excluding: BufferImpl | None) -> None:
        """Show the most recently shown other listed Buffer that isn't in a
        dock in ``view``, or a new ``*scratch*``.
        """
        docked = {v.buffer for v in self.layout.views() if self.layout.region_of(v) in DOCKS}
        for b in self.core.buffers.all():
            if b is not excluding and b is not view.buffer and b not in docked:
                view.switch(b)
                return
        view.switch(self.core.buffers.create_unowned(SCRATCH))

    # --- clipboard ---------------------------------------------------------------------

    def clipboard_answer(self, request: int, text: str | None) -> None:
        fut = self._clipboard_reads.pop(request, None)
        if fut is not None and not fut.done():
            fits = text is not None and len(text.encode("utf-8", "surrogatepass")) <= MAX_CLIPBOARD_BYTES
            fut.set_result(text.replace("\r\n", "\n") if text is not None and fits else None)

    async def read_clipboard(self) -> str | None:
        request = next(self._clipboard_ids)
        fut: asyncio.Future[str | None] = asyncio.get_running_loop().create_future()
        self._clipboard_reads[request] = fut
        self.output(ClipboardRead(request))
        return await fut

    # --- Browser capture -------------------------------------------------------------

    async def capture(self, embed: EmbedId, view: ViewId) -> EmbedCaptured | None:
        """Ask the Client what one Browser instance shows; None without an
        answer within ``CAPTURE_SECONDS``."""
        if self.closed:
            return None
        request = next(self._capture_ids)
        fut: asyncio.Future[EmbedCaptured | None] = asyncio.get_running_loop().create_future()
        self._captures[request] = fut
        self.output(EmbedCapture(request, embed, view))
        try:
            return await asyncio.wait_for(fut, ui_client.CAPTURE_SECONDS)
        except TimeoutError:
            return None
        finally:
            self._captures.pop(request, None)

    def capture_answer(self, report: EmbedCaptured) -> None:
        fut = self._captures.pop(report.request, None) if isinstance(report.request, int) else None
        if fut is not None and not fut.done():
            fut.set_result(report)

    def output(self, message: Any) -> None:
        if self.session is not None:
            self.session.queue(message)

    def close(self) -> None:
        self.closed = True
        for fut in [*self._clipboard_reads.values(), *self._captures.values()]:
            if not fut.done():
                fut.set_result(None)
        self._clipboard_reads.clear()
        self._captures.clear()
        self.keyboard.close_all()
        self.prompt.quit()
        for t in self.runs:
            t.cancel()
        self.layout.close_all()
        self.core.buffers.close_silently(self.prompt_buffer)


class ClientContextImpl:
    """Implements ``ClientContext``."""

    def __init__(self, client: ClientState) -> None:
        self._client = client

    @property
    def client_id(self) -> ClientId:
        return self._client.id

    @property
    def client_name(self) -> str:
        return self._client.hello.client_name

    @property
    def frame(self) -> Frame | None:
        return self._client.frame

    async def submit(
        self, command: Any, args: Mapping[str, ArgValue] | None = None, *, view: View | None = None
    ) -> asyncio.Future[Any]:
        from kelpye.implementations.core.session import _Submit

        client = self._client
        session = client.session
        if session is None or client.closed:
            raise RuntimeError("the Client is detached")
        if not isinstance(command, str):
            if args:
                raise TypeError("give a Command's arguments with with_args")
            call = as_call(command)
            command, args = call.command, dict(call.args)
        if client.core.commands.find(command) is None:
            raise KeyError(command if isinstance(command, str) else command.name)
        command = command if isinstance(command, str) else command.name
        target: ViewImpl | None = None
        if view is not None:
            target = client.core.clients.view(view.id)
            if target is None or target is not view or not client.layout.contains(target):
                raise ValueError(f"View {view.id} isn't in this Client's Layout")
        who = actor()
        check_not_secret(client, who or client.core.user)
        outcome: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        # The run's error is shown in the Echo Area; a caller that drops the Future isn't warned again.
        outcome.add_done_callback(lambda f: f.cancelled() or f.exception())
        await session.submit(_Submit(command, dict(args or {}), target, outcome), who)
        return outcome

    @property
    def view(self) -> ViewImpl:
        return self._client.layout.active

    @property
    def layout(self) -> LayoutImpl:
        return self._client.layout

    @property
    def prompt(self) -> PromptImpl:
        return self._client.prompt

    @property
    def keyboard(self) -> KeyboardImpl:
        return self._client.keyboard

    def notify(self, body: Body, level: Level = Level.INFO, *, title: str | None = None, key: str | None = None,
               ack: Ack | None = None) -> Notification:
        core = self._client.core
        return core.notifications.notify(actor() or core.user, body, level, title=title, key=key, ack=ack,
                                         client=self._client.id)

    @property
    def workspace(self) -> Workspace | None:
        return self._client.current

    def set_workspace(self, workspace: Workspace) -> None:
        self._client.set_current(workspace, CurrentReason.CHOSEN)

    @property
    def dark(self) -> bool | None:
        return self._client.dark

    def set_clipboard(self, text: str) -> None:
        if len(text.encode("utf-8", "surrogatepass")) > MAX_CLIPBOARD_BYTES:
            raise ValueError("clipboard text is larger than MAX_CLIPBOARD_BYTES")
        self._client.output(Clipboard(text))

    async def wait_for_user[T](self, waiting: Awaitable[T]) -> T:
        check_may_ask()
        return await self._client.park(waiting)

    async def read_clipboard(self) -> str | None:
        return await self._client.read_clipboard()

    async def open_tunnel(self, host: HostId, port: int) -> Any:
        return await self._client.core.tunnels.open(self._client, host, port)

    def detach(self, reason: str) -> None:
        self._client.output(Exit(reason))
        session = self._client.session
        if session is not None:
            self._client.core.spawn_detached(session.close("detached"), name=f"detach {self._client.id}")


class ClientRegistry:
    def __init__(self, core: Core) -> None:
        self.core = core
        self._clients: list[ClientState] = []  # most recently active first
        self._attached: list[ClientState] = []  # attach order

    async def attach(self, hello: Hello) -> SessionImpl:
        from kelpye.implementations.core.session import SessionImpl

        initial = await self._discover(hello.cwd)
        client = ClientState(self.core, hello, initial)
        report = self.core.plugins.report_buffer  # shown in a float when there is news (``plugins.attached``)
        listed = [b for b in self.core.buffers.all() if b is not report]
        first = listed[0] if listed else self.core.buffers.create_unowned(SCRATCH)
        client.layout.init(first, client.prompt_buffer)
        self._clients.append(client)
        self._attached.append(client)
        self.core.plugins.attached(client)
        self.core.agents.client_attached(client)
        self.core.publish(ClientAttached(scope=GLOBAL_PATH, client=client.id, name=hello.client_name))
        if initial is not None:
            self.core.publish(CurrentWorkspaceChanged(scope=GLOBAL_PATH, client=client.id, workspace=initial,
                                                      previous=None, reason=CurrentReason.INITIAL))
        session = SessionImpl(self.core, client)
        client.session = session
        session.start()
        await self.core.bus.drain()
        return session

    async def _discover(self, cwd: str) -> Workspace | None:
        """The Workspace the Client's working directory lies in, if any."""
        if not cwd.startswith("/"):
            return None
        try:
            return await self.core.workspaces.discover(Location(LOCAL, PurePosixPath(cwd)))
        except OSError:
            return None

    def detached(self, client: ClientState) -> None:
        self.core.visits.detached(client)
        if client in self._clients:
            self._clients.remove(client)
        if client in self._attached:
            self._attached.remove(client)

    def mark_active(self, client: ClientState) -> None:
        if client in self._clients:
            self._clients.remove(client)
            self._clients.insert(0, client)

    def active(self) -> ClientState | None:
        return self._clients[0] if self._clients else None

    def all(self) -> list[ClientState]:
        return list(self._clients)

    def in_attach_order(self) -> list[ClientState]:
        return list(self._attached)

    def get(self, id: ClientId) -> ClientState | None:
        return next((c for c in self._clients if c.id == id), None)

    def secret_active(self) -> bool:
        """A secret Prompt is active on some Client."""
        return any(c.secret_active for c in self._clients)

    def view(self, id: ViewId) -> ViewImpl | None:
        for c in self._clients:
            for v in c.layout.all_views():
                if v.id == id and not v.closed:
                    return v
        return None

    def client_of(self, view_id: ViewId) -> ClientState | None:
        v = self.view(view_id)
        return v.client if v is not None else None

    def views_showing(self, buffer: Any) -> list[ViewImpl]:
        return [v for c in self._clients for v in c.layout.all_views() if v.buffer is buffer]

    def buffer_closing(self, buffer: BufferImpl) -> None:
        for c in self._clients:
            c.layout.buffer_closing(buffer)

    def invalidate(self) -> bool:
        """Mark every session's Frame dirty; False when there is none."""
        sessions = [c.session for c in self._clients if c.session is not None]
        for session in sessions:
            session.mark_dirty()
        return bool(sessions)

    async def close_all(self) -> None:
        for c in list(self._clients):
            if c.session is not None:
                await c.session.close("core-closed")
