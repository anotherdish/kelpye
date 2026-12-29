"""Pickers over open Buffers: all of them, one Workspace's, and the lines of one."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import ClassVar

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.hosts.workspace import Workspace, WorkspaceReasonKind
from kelpye.interfaces.runtime.agent_sessions import HarnessState
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.runtime.terminal import LiveTerminal, TerminalState
from kelpye.interfaces.text.buffer import Buffer, BufferId
from kelpye.interfaces.text.buffer_type import HARNESS
from kelpye.interfaces.ui.view import Direction, View
from kelpye_core_plugins.evil.interfaces import INSERT, NORMAL
from kelpye_core_plugins.findandpick.implementations.search import MAX_TEXT, clean, shown
from kelpye_core_plugins.findandpick.interfaces import (
    OPEN_ACTIONS,
    Entry,
    FindContext,
    KeyTable,
    Picker,
    PickerConfig,
    Preview,
    go_to,
    keys_field,
)
from kelpye_core_plugins.findandpick.interfaces.commands import (
    findandpick_buffers,
    findandpick_lines,
    findandpick_workspace_buffers,
)


def _open(ctx: FindContext, action: str, buffer: Buffer) -> View:
    """Show ``buffer`` in ``ctx.view`` (``default``) or in a new View below
    (``split``) or beside it (``vsplit``)."""
    view = ctx.need_view()
    if ctx.command is not None and ctx.api.view(view.id) is None:  # it closed with a Buffer killed here
        view = ctx.command.layout.recent_view()
    if action == "default" or ctx.command is None:
        view.show(buffer)
        return view
    side = Direction.DOWN if action == "split" else Direction.RIGHT
    return ctx.command.layout.open(buffer, beside=view, side=side)


@dataclass(frozen=True)
class BuffersConfig(PickerConfig):
    keys: KeyTable = keys_field({NORMAL: {"d d": "kill"}, INSERT: {"M-d": "kill"}})


class BuffersPicker(Picker[BufferId]):
    """Listed Buffers, most recently shown first and the current one last.
    ``kill`` closes the picked Buffers, asking first with their close reasons."""

    command = findandpick_buffers
    short: ClassVar[str] = "buffers"
    Config: ClassVar[type[PickerConfig]] = BuffersConfig

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[BufferId]]:
        current = ctx.view.buffer if ctx.view is not None else None
        listed = [b for b in ctx.api.buffers.all() if self.lists(b, ctx)]
        for b in [b for b in listed if b is not current] + [b for b in listed if b is current]:
            yield self.entry(b, ctx)

    def lists(self, buffer: Buffer, ctx: FindContext) -> bool:
        return True

    def entry(self, buffer: Buffer, ctx: FindContext) -> Entry[BufferId]:
        where = str(buffer.location.path) if buffer.location is not None else ""
        return Entry(clean(buffer.name), buffer.id, detail=clean(("[+] " if buffer.modified else "") + where),
                     location=buffer.location)

    def open(self, buffer: Buffer, action: str, ctx: FindContext) -> None:
        """Do one of ``OPEN_ACTIONS``."""
        _open(ctx, action, buffer)

    def preview(self, entry: Entry[BufferId], ctx: FindContext) -> Preview | None:
        buffer = ctx.api.buffers.get(entry.value)
        return Preview(buffer=buffer) if buffer is not None else None

    async def act(self, action: str, entries: Sequence[Entry[BufferId]], ctx: FindContext) -> bool:
        buffers = [b for e in entries if (b := ctx.api.buffers.get(e.value)) is not None]
        if action == "kill":
            for b in buffers:
                if reasons := await ctx.api.buffers.close_reasons(b):
                    if ctx.command is None or not await ctx.command.prompt.confirm(
                            f"{'; '.join(reasons)}. Close {b.name} anyway? "):
                        continue
                ctx.api.buffers.close(b)
            return True
        if action not in OPEN_ACTIONS:
            raise ValueError(f"{self.name} can't {action}")
        for b in buffers:
            self.open(b, action, ctx)
        return False


def home_of(api: PluginApi, buffer: Buffer) -> Workspace | None:
    """The Workspace ``buffer`` is listed under: its Effective Workspace, but
    for a terminal the one it was started in, which a ``cd`` doesn't change.
    One chosen for the Buffer (``Buffers.set_workspace``) comes first."""
    binding = buffer.workspace_binding
    if binding is not None and binding.kind is WorkspaceReasonKind.CHOSEN:
        return binding.workspace
    if (terminal := api.terminals.get(buffer)) is not None:
        return api.workspaces.workspace_of(terminal.root or terminal.start)
    return binding.workspace if binding is not None else None


def _harness_state(api: PluginApi, terminal: LiveTerminal) -> HarnessState | None:
    sessions = api.agent_sessions
    return next((s.state for s in sessions.live() if sessions.terminal(s.id) is terminal), None)


def _doing(api: PluginApi, terminal: LiveTerminal) -> str:
    """What a terminal's row says: how it ended, an agent's state, or its program's title."""
    if terminal.state is TerminalState.ENDED:
        return "ended" if terminal.exit_code is None else f"exited {terminal.exit_code}"
    if terminal.buffer.type.is_a(HARNESS):
        state = _harness_state(api, terminal)
        return state.value.replace("-", " ") if state is not None else "running"
    return terminal.title


class WorkspaceBuffersPicker(BuffersPicker):
    """The listed Buffers of one Workspace (``home_of``): that of the Buffer it
    is opened from, else the Current one. Each row says what the Buffer is,
    which the query matches too. Picking a terminal already in the Layout goes
    to it, since a terminal has one size however many Views show it."""

    command = findandpick_workspace_buffers
    short: ClassVar[str] = "workspace-buffers"
    show_root: ClassVar[bool] = True

    def start(self, ctx: FindContext, *, given: bool) -> Location | None:
        workspace: Workspace | None = None
        if not given:
            workspace = (home_of(ctx.api, ctx.view.buffer) if ctx.view is not None else None) or ctx.workspace
        workspace = workspace or ctx.api.workspaces.workspace_of(Location(ctx.host.id, ctx.root))
        if workspace is None:
            raise ValueError("no Workspace here: choose one with workspace-list")
        return workspace.root

    def lists(self, buffer: Buffer, ctx: FindContext) -> bool:
        home = home_of(ctx.api, buffer)
        return home is not None and home.root == Location(ctx.host.id, ctx.root)

    def entry(self, buffer: Buffer, ctx: FindContext) -> Entry[BufferId]:
        terminal = ctx.api.terminals.get(buffer)
        if terminal is not None:
            about = _doing(ctx.api, terminal)
        else:
            about = _within(buffer.location, ctx) if buffer.location is not None else ""
        parts = (buffer.type.label, "[+]" if buffer.modified else "", about)
        return Entry(clean(buffer.name), buffer.id, detail=clean("  ".join(p for p in parts if p)),
                     location=buffer.location, match_detail=True)

    def open(self, buffer: Buffer, action: str, ctx: FindContext) -> None:
        if action == "default" and ctx.command is not None and ctx.api.terminals.get(buffer) is not None:
            layout = ctx.command.layout
            if any(v.buffer is buffer for v in layout.views()):
                layout.show_buffer(buffer)
                return
        super().open(buffer, action, ctx)


def _within(location: Location, ctx: FindContext) -> str:
    """``location`` from the listed Workspace's root, or whole for a file outside it."""
    if location.is_within(Location(ctx.host.id, ctx.root)):
        return str(location.path.relative_to(ctx.root))
    return shown(location, ctx.host.home)


class LinesPicker(Picker[int]):
    """The lines of the current Buffer; picking one moves the cursor there."""

    command = findandpick_lines
    short: ClassVar[str] = "lines"

    def available(self, ctx: FindContext) -> bool:
        return ctx.view is not None

    async def find(self, query: str, ctx: FindContext) -> AsyncIterator[Entry[int]]:
        buffer = ctx.need_view().buffer
        text = buffer.text
        for i in range(min(text.line_count, ctx.options.max_results)):
            line = text.line(i)
            if not line.strip():
                continue
            shown = clean(line[:MAX_TEXT])
            yield Entry(shown, i, detail=str(i + 1), location=buffer.location, line=i,
                        col=len(line) - len(line.lstrip()), text=shown)

    def preview(self, entry: Entry[int], ctx: FindContext) -> Preview | None:
        return Preview(buffer=ctx.need_view().buffer, line=entry.line)

    async def act(self, action: str, entries: Sequence[Entry[int]], ctx: FindContext) -> bool:
        if action not in OPEN_ACTIONS:
            raise ValueError(f"{self.name} can't {action}")
        if entries:
            entry = entries[-1]
            view = ctx.need_view()
            if action != "default" and ctx.command is not None:
                side = Direction.DOWN if action == "split" else Direction.RIGHT
                view = ctx.command.layout.split(view, side)
            go_to(view, entry.line, entry.col)
        return False
