"""The assistant's Commands (``assistant/interfaces``). Every Command that
takes ``thread`` acts on the current Thread (``AssistantThreads.current``)
without it."""

from __future__ import annotations

import posixpath
from pathlib import PurePosixPath
from typing import Annotated, Any

from kelpye.interfaces.hosts.location import Location
from kelpye.interfaces.runtime.agent_threads import (
    LaunchRefusal,
    LaunchRefused,
    Prompt,
    ThreadBusy,
    ThreadId,
    ThreadState,
    TurnId,
)
from kelpye.interfaces.runtime.command import Ask, CommandContext, command
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.ui.notification import Level
from kelpye.interfaces.ui.prompt import Candidate
from kelpye.interfaces.ui.transcript import end_of
from kelpye.interfaces.ui.view import Cells, View
from kelpye_core_plugins.assistant.implementations.buffer import BUSY, Assistant, ThreadView
from kelpye_core_plugins.assistant.implementations.picker import ThreadsPicker
from kelpye_core_plugins.assistant.implementations.render import Link
from kelpye_core_plugins.assistant.interfaces import (
    ASK,
    ASSISTANT,
    CANCEL,
    CLOSE,
    DEFAULT_AGENT,
    DELETE,
    NEW,
    OPEN,
    OPEN_ENTRY,
    RESUME,
    RETURN,
    SET_OPTION,
    SIDE,
    SUBMIT,
    THREADS,
    TOGGLE_ENTRY,
    WIDTH,
)
from kelpye_core_plugins.findandpick.interfaces import DEFAULT_LIMIT, Pickers, go_to
from kelpye_core_plugins.llmcontext.interfaces.models import Inclusion, Question
from kelpye_core_plugins.llmcontext.interfaces.service import LLMContextBuilder


def refusal(server: str, e: LaunchRefused) -> str:
    """What to tell the user about a refused launch of ``server``."""
    match e.reason:
        case LaunchRefusal.UNKNOWN_SERVER:
            return f"{server!r} isn't in agent.servers: name it in init.py (the starter has examples)"
        case LaunchRefusal.AUTH_REQUIRED:
            return f"{server} needs you to log in first: {e.detail}"
        case LaunchRefusal.NO_SDK:
            return "launching agents needs the acp extra: install kelpye[acp] (uv sync --extra acp)"
        case LaunchRefusal.NOT_FOUND:
            return f"{server}'s program wasn't found: {e.detail}"
        case LaunchRefusal.ATTACH_DENIED:
            return f"{server} wasn't started: agent.permissions denies agent-attach"
        case _:
            return f"{server} couldn't be started: {e}"


def cwd_of(view: View) -> Location:
    """Where a Thread asked for from ``view`` runs: its Buffer's Workspace root, else its directory."""
    b = view.buffer
    return b.workspace.root if b.workspace is not None else b.directory


def register(api: PluginApi, assistant: Assistant) -> None:
    def threads() -> Any:
        return api.agent_threads

    def thread_of(ctx: CommandContext, thread: str) -> ThreadId:
        if thread:
            if threads().get(ThreadId(thread)) is None:
                raise ValueError(f"no thread {thread!r:.40}")
            return ThreadId(thread)
        found = assistant.current(ctx.view) if ctx.has_client else None
        if found is None:
            raise ValueError(f"no assistant Thread here; {NEW} starts one")
        return found

    async def server_of(ctx: CommandContext, agent: str) -> str:
        if agent:
            return agent
        if default := api.settings.get(DEFAULT_AGENT):
            return default
        servers = list(threads().servers())
        if not servers:
            raise ValueError("no agent.servers are configured: name one in init.py (the starter has examples)")
        if len(servers) == 1:
            return servers[0]
        picked = await ctx.prompt.choose("Agent: ", [Candidate(s, s) for s in servers])
        return str(picked)

    async def start(ctx: CommandContext, server: str) -> ThreadId:
        try:
            info = await threads().start(server, cwd=cwd_of(ctx.view))
        except LaunchRefused as e:
            raise ValueError(refusal(server, e)) from None
        return info.id

    async def current_or_start(ctx: CommandContext, thread: str) -> ThreadId | None:
        """``thread``, the current Thread, or a new one the user agrees to start."""
        if thread or assistant.current(ctx.view) is not None:
            return thread_of(ctx, thread)
        server = await server_of(ctx, "")
        if not await ctx.prompt.confirm(f"No assistant Thread here. Start one with {server}? "):
            return None
        return await start(ctx, server)

    def show(ctx: CommandContext, id: ThreadId, *, focus: bool = True) -> View:
        """Show ``id``'s Buffer: where it is shown, else in an assistant View, else beside ``ctx.view``."""
        b = assistant.view(id).open()
        layout = ctx.layout
        tiled = layout.views()
        v = next((v for v in tiled if v.buffer.id == b.id), None)
        if v is None and ctx.view.buffer.type.is_a(ASSISTANT) and not ctx.view.prompt:
            v = ctx.view
            v.show(b)
        if v is None:
            beside = ctx.view if any(t.id == ctx.view.id for t in tiled) else None
            v = layout.open(b, beside=beside, side=api.settings.get(SIDE), size=Cells(api.settings.get(WIDTH)),
                            focus=focus)
            end = end_of(b.text)
            v.select(SelectionSet.cursor(end))
            v.reveal(end)
        elif focus:
            layout.focus(v)
        return v

    async def submit(ctx: CommandContext, id: ThreadId, text: str, about: View) -> TurnId:
        """Send ``text`` with the LLM Context of ``about``, built for the Thread's Agent Session."""
        tv = assistant.view(id)
        if tv.info.state in BUSY:
            raise ThreadBusy(f"{tv.label} is busy")
        with api.span("assistant.submit"):
            info = tv.info
            if info.session is None:
                try:
                    info = await threads().resume(id)
                except LaunchRefused as e:
                    raise ValueError(refusal(info.server, e)) from None
            session = next((s for s in api.agent_sessions() if s.owner == info.session), None)
            if session is None:
                raise ValueError(f"{tv.label}'s Agent Session ended; try again")
            question = Question(text, about, ctx if ctx.has_client else None, cause=ctx.invocation)
            context = await api.service(LLMContextBuilder).build(question, session, info.capabilities)
            titles = tuple(e.title for e in context.entries if e.inclusion is not Inclusion.EXCLUDED)
            prompt = Prompt(context.parts, text, context.id, titles)
            return await threads().submit(id, prompt, cause=ctx.invocation)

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
        one, else asks) in this View's Workspace, and show it beside this View. Returns its id."""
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
        try:
            await submit(ctx, id, question.strip(), assistant.asking_view(ctx.view))
        except ThreadBusy:
            raise ValueError(f"{assistant.view(id).label} is busy: {CANCEL} stops its turn") from None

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

    @command(RETURN, applies_to=ASSISTANT, label="send or open", jump=True)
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
    def assistant_cancel(ctx: CommandContext, thread: str = "") -> None:
        """Stop the current Thread's running turn."""
        if not threads().cancel(thread_of(ctx, thread)) and ctx.has_client:
            ctx.notify("No turn is running")

    @command(CLOSE, label="close thread")
    async def assistant_close(ctx: CommandContext, thread: str = "") -> None:
        """End the current Thread's Agent Session; its Buffer stays, and resuming continues it."""
        await threads().close(thread_of(ctx, thread))

    @command(RESUME, label="resume thread")
    async def assistant_resume(ctx: CommandContext, thread: str = "") -> None:
        """Open an ended Thread again with a new Agent Session, and show it."""
        id = thread_of(ctx, thread)
        info = assistant.view(id).info
        if info.state in (ThreadState.ENDED, ThreadState.FAILED):
            try:
                await threads().resume(id)
            except LaunchRefused as e:
                raise ValueError(refusal(info.server, e)) from None
        if ctx.has_client:
            show(ctx, id)

    @command(DELETE, label="delete thread")
    async def assistant_delete(ctx: CommandContext, thread: str = "") -> None:
        """After asking, close the current Thread and forget it: kelpye's record, its Buffer, and the agent's
        own session where the agent can delete it."""
        id = thread_of(ctx, thread)
        tv = assistant.view(id)
        name = tv.info.title or tv.label
        if not await ctx.prompt.confirm(f"Delete the thread {name}? "):
            return
        await threads().delete(id)

    @command(SET_OPTION, label="set thread option")
    async def assistant_set_option(ctx: CommandContext, option: str = "", value: str = "", thread: str = "") -> None:
        """Set one of the options the agent offers for the current Thread, such as its mode; asks which and
        to what unless given (on/off options: ``true`` or ``false``)."""
        id = thread_of(ctx, thread)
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
        await threads().set_option(id, chosen.id, new)

    @command(THREADS, label="assistant threads",
             doc=f"{ThreadsPicker.description}.\n\nThe {THREADS} picker: see ``findandpick``.")
    async def assistant_threads(ctx: CommandContext, query: str = "", cwd: str = "",
                                limit: int = DEFAULT_LIMIT) -> Any:
        return await api.service(Pickers).run(ctx, ThreadsPicker, query=query, cwd=cwd, limit=limit)

    for fn in (assistant_new, assistant_ask, assistant_submit, assistant_return, assistant_open_entry,
               assistant_toggle_entry, assistant_open, assistant_cancel, assistant_close, assistant_resume,
               assistant_delete, assistant_set_option, assistant_threads):
        api.register_command(fn)
