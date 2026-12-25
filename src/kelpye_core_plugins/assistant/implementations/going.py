"""Going to another Turn of a conversation: its conversation, its files, or both."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from enum import StrEnum

from kelpye.interfaces.runtime.agent_sessions import (
    CantGoBack,
    FileAction,
    FileChange,
    FilePlan,
    Restored,
    SessionId,
    TurnId,
    clean_title,
)
from kelpye.interfaces.runtime.command import CommandContext
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer
from kelpye.interfaces.text.buffer_type import SPECIAL
from kelpye.interfaces.text.text import Position, Range
from kelpye.interfaces.ui.decoration import Span
from kelpye.interfaces.ui.notification import Level
from kelpye.interfaces.ui.prompt import Candidate
from kelpye_core_plugins.assistant.implementations.buffer import BUSY, Assistant
from kelpye_core_plugins.file_sync.interfaces import DiskReviews
from kelpye_core_plugins.findandpick.interfaces import go_to

MAX_STYLED = 5000
_PLAN = "*files to put back*"
_VERBS = {FileAction.WRITE: "write", FileAction.DELETE: "delete", FileAction.MERGE: "merge with your changes",
          FileAction.REVIEW: "for you to review", FileAction.LEAVE: "leave"}


class Restore(StrEnum):
    ASK = "ask"
    BOTH = "both"
    CONVERSATION = "conversation"
    FILES = "files"


def counted(changes: Sequence[FileChange]) -> str:
    """``2 write, 1 leave``"""
    by = Counter(c.action for c in changes)
    return ", ".join(f"{by[a]} {verb}" for a, verb in _VERBS.items() if by[a])


def listed(plan: FilePlan) -> str:
    return "\n".join(f"{_VERBS[c.action]}: {clean_title(str(c.location.path), 1000)}{f' ({c.why})' if c.why else ''}"
                     for c in plan.changes)


async def _choose(api: PluginApi, ctx: CommandContext, plan: FilePlan, *, conversation: bool) -> Restore:
    """Ask what goes back, offering to show the files first."""
    files = counted(plan.changes)
    shown = False
    while True:
        offered: list[Candidate[Restore]] = []
        if conversation:
            offered += [Candidate("conversation and files", Restore.BOTH, files),
                        Candidate("conversation only", Restore.CONVERSATION)]
        offered.append(Candidate("files only", Restore.FILES, files))
        if not shown:
            offered.append(Candidate("list the files first", Restore.ASK))
        chosen = await ctx.prompt.choose("Go to that point: ", offered)
        if chosen != Restore.ASK:
            return Restore(chosen)
        show_text(api, ctx, _PLAN, listed(plan), focus=False)
        shown = True


async def go(api: PluginApi, assistant: Assistant, ctx: CommandContext, id: SessionId, to: TurnId | None,
             restore: Restore) -> Restore:
    """Go to after ``to``; returns what went. Raises ValueError saying why it can't."""
    sessions = api.agent_sessions
    if assistant.view(id).info.state in BUSY:
        raise ValueError("its turn is still running: cancel it first")
    plan: FilePlan | None = None
    try:
        if restore is not Restore.CONVERSATION:
            try:
                plan = await sessions.plan_files(id, to)
            except CantGoBack as e:
                if restore is not Restore.ASK:
                    raise
                if ctx.has_client:
                    ctx.notify(f"The files stay as they are: {e}")
        if restore is Restore.ASK:
            if plan is None or not plan.changes:
                restore = Restore.CONVERSATION
            elif not ctx.has_client:
                raise ValueError(f"say what goes back, as restore: both, conversation or files ({counted(plan.changes)})")
            else:
                restore = await _choose(api, ctx, plan, conversation=sessions.can_go(id, to))
                _close(api, _PLAN)
        if restore is not Restore.FILES:
            sessions.go(id, to)
        done = await sessions.restore_files(plan) if plan is not None and restore is not Restore.CONVERSATION else None
    except CantGoBack as e:
        raise ValueError(str(e)) from None
    except KeyError:
        raise ValueError(f"no turn {to!r:.40}") from None
    if done is not None:
        await report(api, assistant, ctx, done)
    return restore


async def undo(api: PluginApi, assistant: Assistant, ctx: CommandContext, id: SessionId) -> None:
    try:
        done = await api.agent_sessions.restore_files(await api.agent_sessions.plan_files(id, None, undo=True))
    except CantGoBack as e:
        raise ValueError(str(e)) from None
    await report(api, assistant, ctx, done)


async def report(api: PluginApi, assistant: Assistant, ctx: CommandContext, done: Restored) -> None:
    """Say what was done (the transcript lists it), and open the reviews it left."""
    if ctx.has_client:
        text = f"Files: {counted(done.changes) or 'nothing to change'}"
        if done.failed:
            text += f"; {len(done.failed)} failed, the first {done.failed[0][0].path.name}: {done.failed[0][1]}"
        ctx.notify(text, Level.WARNING if done.failed else Level.INFO)
    reviews = api.service(DiskReviews)
    for n, r in enumerate(done.reviews):
        b = await api.buffers.open(r.location, create=False)
        if n == 0 and ctx.has_client:
            view = ctx.layout.show_buffer(b, view=assistant.asking_view(ctx.view))
            go_to(view, None, 0)
            ctx.layout.focus(view)
        await reviews.review(b, r.base, r.theirs, title="goes back")


def show_text(api: PluginApi, ctx: CommandContext, name: str, text: str, *, focus: bool = True) -> Buffer:
    """``text`` in a read-only Buffer, a diff's lines styled."""
    _close(api, name)
    b = api.buffers.create(name, type=SPECIAL, text=text, read_only=True, listed=False)
    spans = [Span(Range(Position(n, 0), Position(n, len(line))), "diff-plus" if line[0] == "+" else "diff-minus")
             for n, line in enumerate(text.split("\n")[:MAX_STYLED]) if line[:1] in ("+", "-")]
    api.decoration_layer(b, "assistant").replace(spans, version=b.version)
    ctx.layout.open(b, focus=focus)
    return b


def _close(api: PluginApi, name: str) -> None:
    for b in api.buffers.all(unlisted=True):
        if b.name == name:
            api.buffers.close(b)


__all__ = ["Restore", "go", "report", "show_text", "undo"]
