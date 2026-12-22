"""The assistant's Commands (``assistant/interfaces``). Every Command that
takes ``thread`` acts on the current Thread (``AssistantThreads.current``)
without it."""

from __future__ import annotations

import posixpath
import re
from pathlib import PurePosixPath
from typing import Annotated, Any

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.agent_threads import LaunchRefused, ThreadId, ThreadState, TurnId
from kelpye.interfaces.runtime.command import Ask, CommandContext, command
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.text import Position, Range
from kelpye.interfaces.ui.notification import Level
from kelpye.interfaces.ui.prompt import Candidate
from kelpye.interfaces.ui.view import View
from kelpye_core_plugins.annotations.interfaces.models import MAX_QUOTE
from kelpye_core_plugins.assistant.implementations import asking
from kelpye_core_plugins.assistant.implementations.asking import refusal
from kelpye_core_plugins.assistant.implementations.buffer import BUSY, Assistant, ThreadView
from kelpye_core_plugins.assistant.implementations.explain import Pending, selector_at
from kelpye_core_plugins.assistant.implementations.picker import ThreadsPicker
from kelpye_core_plugins.assistant.implementations.render import Link
from kelpye_core_plugins.assistant.interfaces import (
    ASK,
    ASSISTANT,
    CANCEL,
    CLOSE,
    DEFAULT_AGENT,
    DELETE,
    EXPLAIN,
    NEW,
    OPEN,
    OPEN_ENTRY,
    RESUME,
    RETURN,
    SET_OPTION,
    SUBMIT,
    THREADS,
    TOGGLE_ENTRY,
)
from kelpye_core_plugins.findandpick.interfaces import DEFAULT_LIMIT, Pickers, go_to
from kelpye_core_plugins.llmcontext.interfaces.models import Question

_WORD = re.compile(r"\w+")


def at_point(view: View) -> Range | None:
    """The main selection without the blanks around it, else the word at or just before the cursor."""
    sel = view.selections.main
    text = view.buffer.text
    if sel.anchor != sel.head:
        r = sel.range
        chosen = text.slice(r)
        if not chosen.strip():
            return None
        start, end = text.offset_of(r.start), text.offset_of(r.end)
        lead, trail = len(chosen) - len(chosen.lstrip()), len(chosen) - len(chosen.rstrip())
        return Range(text.position_at(start + lead), text.position_at(end - trail))
    head = sel.head
    found = next((m for m in _WORD.finditer(text.line(head.line)) if m.start() <= head.col <= m.end()), None)
    return Range(Position(head.line, found.start()), Position(head.line, found.end())) if found else None


def register(api: PluginApi, assistant: Assistant) -> None:
    threads = api.agent_threads

    async def thread_of(ctx: CommandContext, thread: str) -> ThreadId:
        if thread:
            if threads.get(ThreadId(thread)) is None:
                raise ValueError(f"no thread {thread!r:.40}")
            return ThreadId(thread)
        found = await assistant.current(ctx.view) if ctx.has_client else None
        if found is None:
            raise ValueError(f"no assistant Thread here; {NEW} starts one")
        return found

    async def server_of(ctx: CommandContext, agent: str) -> str:
        if agent:
            return agent
        if default := api.settings.get(DEFAULT_AGENT):
            return default
        servers = list(threads.servers())
        if not servers:
            raise ValueError("no agent.servers are configured: name one in init.py (the starter has examples)")
        if len(servers) == 1:
            return servers[0]
        picked = await ctx.prompt.choose("Agent: ", [Candidate(s, s) for s in servers])
        return picked

    async def start(ctx: CommandContext, server: str) -> ThreadId:
        try:
            cwd, _ = await api.workspaces.working_root(ctx if ctx.has_client else None)
            info = await threads.start(server, cwd=cwd)
        except LaunchRefused as e:
            raise ValueError(refusal(server, e)) from None
        return info.id

    async def current_or_start(ctx: CommandContext, thread: str) -> ThreadId | None:
        """``thread``, the current Thread, or a new one the user agrees to start."""
        if thread or await assistant.current(ctx.view) is not None:
            return await thread_of(ctx, thread)
        server = await server_of(ctx, "")
        if not await ctx.prompt.confirm(f"No assistant Thread here. Start one with {server}? "):
            return None
        return await start(ctx, server)

    def show(ctx: CommandContext, id: ThreadId, *, focus: bool = True) -> View:
        return asking.show(assistant, ctx, id, focus=focus)

    async def submit(ctx: CommandContext, id: ThreadId, text: str, view: View) -> TurnId:
        """Send ``text`` with the LLM Context of ``view``."""
        question = Question(text, view, ctx if ctx.has_client else None, cause=ctx.invocation)
        return await asking.submit(api, assistant, id, question)

    def here(ctx: CommandContext) -> ThreadView:
        tv = assistant.of(ctx.view.buffer)
        if tv is None or tv.transcript is None:
            raise ValueError("not an assistant Buffer")
        return tv

    async def jump(ctx: CommandContext, tv: ThreadView, link: Link) -> None:
        path = PurePosixPath(link.path)
        if not path.is_absolute():
            path = PurePosixPath(tv.info.cwd.path) / path
        location = Location(tv.info.cwd.host, PurePosixPath(posixpath.normpath(str(path))))
        b = await api.buffers.open(location, create=False)
        v = ctx.layout.show_buffer(b, view=assistant.asking_view(ctx.view))
        go_to(v, link.line - 1 if link.line is not None else None, 0)

    async def open_at_point(ctx: CommandContext, tv: ThreadView, *, links: bool = True) -> None:
        found = tv.at_line(ctx.view.selections.main.head.line)
        if found is None:
            return
        id, block, line = found
        if id is None:
            if tv.info.state in (ThreadState.ENDED, ThreadState.FAILED):
                await assistant_resume(ctx, tv.id)
            return
        link = dict(block.links).get(line)
        if links and link is not None:
            await jump(ctx, tv, link)
        elif block.foldable:
            tv.toggle(id)

    # --- Commands ---------------------------------------------------------------------------

    @command(NEW, label="new assistant thread")
    async def assistant_new(ctx: CommandContext, agent: str = "") -> str:
        """Start a Thread with ``agent`` (an agent.servers name; default: assistant.default_agent, the only
        one, else asks) in this View's Workspace, and show it (ui.region: the right dock by default). Returns its id."""
        id = await start(ctx, await server_of(ctx, agent))
        show(ctx, id)
        return id

    @command(ASK, label="ask assistant")
    async def assistant_ask(ctx: CommandContext, question: Annotated[str, Ask("Ask: ")], thread: str = "") -> None:
        """Ask the current Thread ``question``, sent with the LLM Context of this View; with no Thread here,
        offers to start one."""
        if not question.strip():
            return
        id = await current_or_start(ctx, thread)
        if id is None:
            return
        show(ctx, id, focus=False)
        await submit(ctx, id, question.strip(), assistant.asking_view(ctx.view))

    @command(EXPLAIN, label="explain at point")
    async def assistant_explain_at_point(ctx: CommandContext) -> None:
        """Ask the current Thread to explain the selection, else the word at point; its answer is placed as an
        annotation there once the turn ends. With no Thread here, offers to start one."""
        view = ctx.view
        if view.buffer.type.is_a(ASSISTANT):
            raise ValueError(f"{EXPLAIN} explains code, not an assistant Buffer")
        r = at_point(view)
        if r is None:
            raise ValueError("nothing to explain here: put the cursor on a word or select some text")
        symbol = view.buffer.text.slice(r)
        if len(symbol) > MAX_QUOTE:
            raise ValueError(f"select at most {MAX_QUOTE} characters to explain")
        selector = selector_at(view.buffer, r)
        id = await current_or_start(ctx, "")
        if id is None:
            return
        show(ctx, id, focus=False)
        explains = assistant.explains
        explains.expect(Pending(ctx.invocation, view.id, selector))
        try:
            await submit(ctx, id, f"Explain {symbol}", view)
        except BaseException:
            explains.forget(ctx.invocation)
            raise

    @command(SUBMIT, applies_to=ASSISTANT, label="send")
    async def assistant_submit(ctx: CommandContext) -> None:
        """Send the input to this Buffer's Thread with the LLM Context of the View you came from. While the
        Thread is busy the input stays."""
        tv = here(ctx)
        t = tv.transcript
        assert t is not None
        text = t.input_text()
        if not text.strip():
            return
        if tv.info.state in BUSY:
            ctx.notify(f"{tv.label} is busy: the input stays until its turn ends", Level.WARNING)
            return
        t.set_input("")
        try:
            await submit(ctx, tv.id, text.strip(), assistant.asking_view(ctx.view))
        except BaseException:
            if t.open and not t.input_text():
                t.set_input(text)
            raise

    @command(RETURN, applies_to=ASSISTANT, label="send or open", jump=True, internal=True)
    async def assistant_return(ctx: CommandContext) -> None:
        """In the input, send it; on an entry, open the file it points at, or fold or unfold it; on an
        ended Thread's last line, resume it."""
        tv = here(ctx)
        t = tv.transcript
        assert t is not None
        if t.in_input(ctx.view):
            await assistant_submit(ctx)
        else:
            await open_at_point(ctx, tv)

    @command(OPEN_ENTRY, applies_to=ASSISTANT, label="open entry", jump=True)
    async def assistant_open_entry(ctx: CommandContext) -> None:
        """Open the file the entry at point points at, or fold or unfold it."""
        await open_at_point(ctx, here(ctx))

    @command(TOGGLE_ENTRY, applies_to=ASSISTANT, label="fold entry")
    async def assistant_toggle_entry(ctx: CommandContext) -> None:
        """Fold or unfold the thought, tool call or context list at point."""
        await open_at_point(ctx, here(ctx), links=False)

    @command(OPEN, label="open assistant")
    async def assistant_open(ctx: CommandContext, thread: str = "") -> None:
        """Show the current Thread's Buffer (``thread``: that one's); with no Thread here, offers to start one."""
        id = await current_or_start(ctx, thread)
        if id is not None:
            show(ctx, id)

    @command(CANCEL, label="cancel turn")
    async def assistant_cancel(ctx: CommandContext, thread: str = "") -> None:
        """Stop the current Thread's running turn."""
        if not threads.cancel(await thread_of(ctx, thread)) and ctx.has_client:
            ctx.notify("No turn is running")

    @command(CLOSE, label="close thread")
    async def assistant_close(ctx: CommandContext, thread: str = "") -> None:
        """End the current Thread's Agent Session; its Buffer stays, and resuming continues it."""
        await threads.close(await thread_of(ctx, thread))

    @command(RESUME, label="resume thread")
    async def assistant_resume(ctx: CommandContext, thread: str = "") -> None:
        """Open an ended Thread again with a new Agent Session, and show it."""
        id = await thread_of(ctx, thread)
        info = assistant.view(id).info
        if info.state in (ThreadState.ENDED, ThreadState.FAILED):
            try:
                await threads.resume(id)
            except LaunchRefused as e:
                raise ValueError(refusal(info.server, e)) from None
        if ctx.has_client:
            show(ctx, id)

    @command(DELETE, label="delete thread")
    async def assistant_delete(ctx: CommandContext, thread: str = "") -> None:
        """After asking, close the current Thread and forget it: kelpye's record, its Buffer, and the agent's
        own session where the agent can delete it."""
        id = await thread_of(ctx, thread)
        tv = assistant.view(id)
        name = tv.info.title or tv.label
        if not await ctx.prompt.confirm(f"Delete the thread {name}? "):
            return
        await threads.delete(id)

    @command(SET_OPTION, label="set thread option")
    async def assistant_set_option(ctx: CommandContext, option: str = "", value: str = "", thread: str = "") -> None:
        """Set one of the options the agent offers for the current Thread, such as its mode; asks which and
        to what unless given (on/off options: ``true`` or ``false``)."""
        id = await thread_of(ctx, thread)
        options = assistant.view(id).info.options
        if not options:
            raise ValueError("the agent offers no options for this thread")
        if not option:
            option = await ctx.prompt.choose(
                "Option: ", [Candidate(o.name, o.id, f"now {o.value}") for o in options])
        chosen = next((o for o in options if o.id == option), None)
        if chosen is None:
            raise ValueError(f"no option {option!r:.40}")
        new: str | bool
        if chosen.choices:
            new = value or await ctx.prompt.choose(
                f"{chosen.name}: ", [Candidate(c.name, c.value, c.value) for c in chosen.choices])
        elif value:
            new = value.lower() in ("true", "on", "yes", "1")
        else:
            new = not chosen.value
        await threads.set_option(id, chosen.id, new)

    @command(THREADS, label="assistant threads",
             doc=f"{ThreadsPicker.description}.\n\nThe {THREADS} picker: see ``findandpick``.")
    async def assistant_threads(ctx: CommandContext, query: str = "", cwd: str = "",
                                limit: int = DEFAULT_LIMIT) -> Any:
        return await api.service(Pickers).run(ctx, ThreadsPicker, query=query, cwd=cwd, limit=limit)

    for fn in (assistant_new, assistant_ask, assistant_explain_at_point, assistant_submit, assistant_return, assistant_open_entry,
               assistant_toggle_entry, assistant_open, assistant_cancel, assistant_close, assistant_resume,
               assistant_delete, assistant_set_option, assistant_threads):
        api.register_command(fn)
